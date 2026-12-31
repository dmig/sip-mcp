import asyncio
import base64
import json
import sqlite3
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client

from sip_mcp.calls import Calls
from sip_mcp.config import Settings
from sip_mcp.pbx import PBX
from sip_mcp.server import make_server

NUMBER = "+12025550123"
pytestmark = pytest.mark.asyncio


@pytest.fixture
def calls(tmp_path):
    cfg = Settings(_env_file=None, state=tmp_path, destinations={NUMBER}, live=False)
    return Calls(cfg)


def plan(calls):
    return calls.prepare(NUMBER, "Ask opening hours", "en", "No booking")["plan_id"]


async def test_mcp(calls):
    async with Client(make_server(calls, None)) as client:
        tools = await client.list_tools()
        assert len(tools) == 7
        r = await client.call_tool(
            "prepare_call", {"destination": NUMBER, "objective": "Ask hours"}
        )
        cid = r.data["plan_id"]
        assert calls.get(cid)["state"] == "prepared"
        assert (
            await client.call_tool("start_call", {"plan_id": cid}, raise_on_error=False)
        ).is_error
        assert (await client.call_tool("end_call", {"call_id": cid})).data[
            "state"
        ] == "ended"


async def test_approval(calls):
    calls.online = True
    with pytest.raises(ValueError):
        calls.prepare("invalid", "ask", "en", "")
    cid = plan(calls)
    with pytest.raises(ValueError):
        calls.approve(cid)
    assert calls.start(cid)["state"] == "awaiting_approval"
    calls.approve(cid)
    assert calls.start(cid)["state"] == "ready"
    other = plan(calls)
    calls.start(other)
    with pytest.raises(sqlite3.IntegrityError):
        calls.approve(other)
    calls.end(cid)
    assert calls.start(cid)["state"] == "ended"
    assert not calls.get(cid)["brief"]
    calls.db.execute("UPDATE calls SET created=0 WHERE id=?", (other,))
    with pytest.raises(ValueError):
        calls.approve(other)


async def test_incoming(calls):
    pbx = PBX(calls)
    pbx.request = AsyncMock()
    e = {
        "type": "StasisStart",
        "args": ["incoming"],
        "channel": {"id": "in1", "caller": {"number": NUMBER}},
    }
    await pbx.event(e)
    pbx.request.assert_awaited_once_with("DELETE", "channels/in1")
    calls.cfg.inbound_brief = "Take a message"
    await pbx.event(e)
    (incoming,) = calls.incoming()
    assert incoming["caller_id"] == NUMBER
    cid = incoming["id"]
    assert calls.answer(cid)["state"] == "ready"
    with pytest.raises(ValueError):
        calls.answer(cid)
    await pbx.event({"type": "StasisEnd", "channel": {"id": "in1"}})
    assert calls.status(cid)["state"] == "ending"
    await pbx.http.aclose()


class Socket:
    def __init__(self, initial):
        self.queue = asyncio.Queue()
        self.queue.put_nowait(json.dumps(initial))
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def recv(self):
        return await self.queue.get()

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.recv()

    async def send(self, value):
        self.sent.append(value if isinstance(value, bytes) else json.loads(value))


@pytest.mark.parametrize("fail", [True, False])
async def test_supervisor(calls, monkeypatch, fail):
    ai = Socket({"type": "session.updated"})
    media = Socket(
        {"event": "MEDIA_START", "format": "alaw", "optimal_frame_size": 160}
    )
    monkeypatch.setattr(
        "sip_mcp.pbx.connect",
        lambda url, **kw: ai if url.startswith("wss://api.openai.com") else media,
    )
    pbx = PBX(calls)
    calls.online = True
    cid = plan(calls)
    calls.start(cid)
    calls.approve(cid)
    requests = []

    async def request(method, path, **params):
        requests.append((method, path))
        if path == "channels/externalMedia":
            await pbx.event(
                {"type": "StasisStart", "channel": {"id": params["channelId"]}}
            )
            return {"channelvars": {"MEDIA_WEBSOCKET_CONNECTION_ID": "media-key"}}
        if path.endswith("/variable"):
            return {"value": "media-key"}
        if path == "channels":
            assert params["endpoint"] == "PJSIP/" + NUMBER + "@provider"
            if fail:
                raise TimeoutError
            await pbx.event(
                {
                    "type": "StasisStart",
                    "channel": {"id": "phone-" + cid, "state": "Up"},
                }
            )

    pbx.request = request
    task = asyncio.create_task(pbx.dispatch())

    async def wait_for(condition):
        async with asyncio.timeout(3):
            while not condition():
                await asyncio.sleep(0.01)

    try:
        if not fail:
            await wait_for(lambda: calls.status(cid)["state"] == "active")
            assert calls.start(cid)["state"] == "active"
            frame = b"\xd5" * 160
            media.queue.put_nowait(frame)
            ai.queue.put_nowait(
                json.dumps(
                    {
                        "type": "response.output_audio.delta",
                        "item_id": "a",
                        "delta": base64.b64encode(frame).decode(),
                    }
                )
            )
            await wait_for(
                lambda: (
                    frame in media.sent
                    and ai.sent[-1]["type"] == "input_audio_buffer.append"
                )
            )
            ai.queue.put_nowait(
                json.dumps({"type": "input_audio_buffer.speech_started"})
            )
            await wait_for(lambda: ai.sent[-1]["type"] == "conversation.item.truncate")
            calls.end(cid)
        await wait_for(
            lambda: calls.status(cid)["state"] == ("failed" if fail else "ended")
        )
        assert requests.count(("POST", "channels")) == 1
        assert len([r for r in requests if r[0] == "DELETE"]) == 3
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await pbx.http.aclose()


async def test_restart(calls, monkeypatch):
    calls.online = True
    cid = plan(calls)
    calls.start(cid)
    calls.approve(cid)
    calls.transition(cid, "ready", "dialing")
    recovered = Calls(calls.cfg)
    pbx = PBX(recovered)
    pbx.request = AsyncMock()
    events = Socket({"type": "ApplicationRegistered"})
    monkeypatch.setattr("sip_mcp.pbx.connect", lambda *a, **kw: events)
    worker = asyncio.create_task(pbx.run())
    try:
        async with asyncio.timeout(2):
            while not recovered.online:
                await asyncio.sleep(0.01)
        assert recovered.start(cid)["state"] == "interrupted"
        assert pbx.request.await_count == 3
        assert all(c.args[0] == "DELETE" for c in pbx.request.await_args_list)
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


async def test_example_disabled(tmp_path):
    cfg = Settings(_env_file="examples/server.env", state=tmp_path, live=False)
    assert not cfg.destinations and not cfg.inbound_brief
    assert cfg.ari_url.startswith("https://")
