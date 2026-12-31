import asyncio
import base64
import json
import logging
import re
import sqlite3
import ssl
import time
from urllib.parse import quote

import httpx
from websockets.asyncio.client import connect

from .audio import configure, relay

log = logging.getLogger(__name__)
APP = "sip-mcp"


class PBX:
    def __init__(self, calls):
        self.calls = calls
        cfg = calls.cfg
        password = cfg.ari_password.get_secret_value()
        tls = (
            ssl.create_default_context(cafile=cfg.ari_ca)
            if cfg.ari_url.startswith("https:")
            else None
        )
        self.ws_options = {"ssl": tls} if tls else {}
        self.http = httpx.AsyncClient(
            verify=tls or True,
            base_url=cfg.ari_url + "/ari/",
            auth=(cfg.ari_user, password),
            trust_env=False,
            timeout=5,
        )
        self.ws = cfg.ari_url.replace("http", "ws", 1)
        self.headers = {
            "Authorization": "Basic "
            + base64.b64encode(f"{cfg.ari_user}:{password}".encode()).decode()
        }
        self.answered = asyncio.Event()
        self.media_ready = asyncio.Event()
        self.media_id = None
        self.current = None

    async def request(self, method, path, **params):
        body = None
        if method == "POST" and path == "channels":
            # Have Asterisk enforce a hard limit even if the controller dies.
            body = {
                "variables": {"TIMEOUT(absolute)": str(self.calls.cfg.max_seconds + 60)}
            }
        response = await self.http.request(method, path, params=params, json=body)
        if method == "DELETE" and response.status_code == 404:
            return
        response.raise_for_status()
        if response.content:
            return response.json()

    async def cleanup(self, row):
        paths = [
            "channels/" + quote(row["channel"], safe=""),
            "channels/media-" + row["id"],
            "bridges/" + row["id"],
        ]
        results = await asyncio.gather(
            *(self.request("DELETE", path) for path in paths), return_exceptions=True
        )
        if any(isinstance(r, Exception) for r in results):
            raise RuntimeError("PBX cleanup incomplete")

    async def event(self, e):
        c = e.get("channel", {})
        channel = c.get("id")
        kind = e["type"]
        if kind == "ApplicationReplaced":
            raise RuntimeError("Another ARI controller connected")
        if kind == "StasisStart" and e.get("args") == ["incoming"]:
            brief = self.calls.cfg.inbound_brief
            if brief:
                number = c.get("caller", {}).get("number", "")
                if not re.fullmatch(r"\+?[0-9]{3,15}", number):
                    number = "unknown"
                try:
                    self.calls.add(number, brief, channel)
                    self.calls.wake.set()
                    return
                except sqlite3.IntegrityError:
                    pass
            await self.request("DELETE", "channels/" + quote(channel, safe=""))
            return
        if not channel:
            return
        if kind == "StasisStart" and channel == self.media_id:
            self.media_ready.set()
        if kind in ("ChannelDestroyed", "StasisEnd"):
            for row in self.active():
                if channel in (row["channel"], "media-" + row["id"]):
                    self.calls.transition(
                        row["id"], row["state"], "ending", "disconnected"
                    )
        elif (
            channel == self.current and kind == "StasisStart" and c.get("state") == "Up"
        ):
            self.answered.set()

    def active(self):
        return [
            dict(row)
            for row in self.calls.db.execute(
                "SELECT * FROM calls WHERE state IN ('ready','connecting','dialing','ringing','active','ending')"
            )
        ]

    async def listen(self, events):
        async for message in events:
            await self.event(json.loads(message))
        raise RuntimeError("ARI disconnected")

    async def voice(self, row):
        cid = row["id"]
        cfg = self.calls.cfg
        phone = quote(row["channel"], safe="")
        media = "media-" + cid
        self.current = row["channel"]
        self.answered.clear()
        self.media_ready.clear()
        self.media_id = media
        async with connect(
            "wss://api.openai.com/v1/realtime?model=" + cfg.model,
            additional_headers={
                "Authorization": "Bearer " + cfg.openai_api_key.get_secret_value()
            },
            proxy=None,
            close_timeout=1,
        ) as ai:
            async with asyncio.timeout(20):
                await configure(ai, row["brief"])
                await self.request("POST", "bridges/" + cid, type="mixing,proxy_media")
                result = await self.request(
                    "POST",
                    "channels/externalMedia",
                    app=APP,
                    channelId=media,
                    transport="websocket",
                    encapsulation="none",
                    external_host="INCOMING",
                    connection_type="server",
                    format="alaw",
                    transport_data="f(json)",
                )
                key = (result or {}).get("channelvars", {}).get(
                    "MEDIA_WEBSOCKET_CONNECTION_ID"
                ) or (
                    await self.request(
                        "GET",
                        f"channels/{media}/variable",
                        variable="MEDIA_WEBSOCKET_CONNECTION_ID",
                    )
                )["value"]
            async with connect(
                self.ws + "/media/" + quote(key, safe=""),
                subprotocols=["media"],
                additional_headers=self.headers,
                **self.ws_options,
                proxy=None,
                close_timeout=1,
            ) as audio:
                async with asyncio.timeout(55):
                    start = json.loads(await audio.recv())
                    if (
                        start["event"] != "MEDIA_START"
                        or start["format"] != "alaw"
                        or start["optimal_frame_size"] != 160
                    ):
                        raise RuntimeError("Unexpected media format")
                    await self.media_ready.wait()
                    await self.request(
                        "POST", f"bridges/{cid}/addChannel", channel=media
                    )
                    if not self.calls.transition(cid, "connecting", "dialing"):
                        return
                    if row["direction"] == "outbound":
                        if (
                            row["number"] not in cfg.destinations
                            or time.time() >= row["created"] + 300
                        ):
                            raise ValueError("Approval expired")
                        await self.request(
                            "POST",
                            "channels",
                            endpoint="PJSIP/" + row["number"] + "@provider",
                            channelId=phone,
                            app=APP,
                            timeout=40,
                        )
                        await self.answered.wait()
                    else:
                        if time.time() >= row["created"] + 25:
                            raise TimeoutError
                        await self.request("POST", f"channels/{phone}/answer")
                    await self.request(
                        "POST", f"bridges/{cid}/addChannel", channel=row["channel"]
                    )
                if self.calls.transition(cid, "dialing", "active"):
                    async with asyncio.timeout(cfg.max_seconds):
                        await relay(audio, ai)

    async def supervise(self, row):
        cid = row["id"]
        task = asyncio.create_task(self.voice(row))
        final = "ended"
        try:
            while not task.done() and self.calls.get(cid)["state"] != "ending":
                await asyncio.wait([task], timeout=0.2)
            if task.done():
                task.result()
        except asyncio.CancelledError:
            final = "interrupted"
            raise
        except Exception as exc:  # noqa: BLE001 - supervise and redact vendor errors
            final = "failed"
            log.warning("Call stopped (%s)", type(exc).__name__)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.current = None
            self.media_id = None
            await self.cleanup(row)
            latest = self.calls.get(cid)
            self.calls.transition(
                cid,
                latest["state"],
                final,
                latest["reason"]
                or ("voice_or_pbx_error" if final == "failed" else None),
            )

    async def dispatch(self):
        while True:
            self.calls.wake.clear()
            self.calls.expire()
            for row in self.active():
                cid = row["id"]
                if row["owner"] != self.calls.cfg.user:
                    await self.cleanup(row)
                    self.calls.transition(cid, row["state"], "interrupted")
                elif row["state"] == "ready":
                    if (
                        row["direction"] == "inbound"
                        and time.time() >= row["created"] + 25
                    ):
                        self.calls.transition(cid, "ready", "ending")
                    elif self.calls.transition(cid, "ready", "connecting"):
                        await self.supervise(row)
                elif row["state"] == "ending" or (
                    row["state"] == "ringing" and time.time() >= row["created"] + 25
                ):
                    await self.cleanup(row)
                    self.calls.transition(cid, row["state"], "ended")
            try:
                await asyncio.wait_for(self.calls.wake.wait(), 0.5)
            except TimeoutError:
                pass

    async def run(self):
        try:
            while True:
                try:
                    async with connect(
                        self.ws + "/ari/events?app=" + APP,
                        additional_headers=self.headers,
                        **self.ws_options,
                        proxy=None,
                        close_timeout=1,
                    ) as events:
                        # Reconcile uncertain calls before accepting new work. Never redial.
                        for row in self.active():
                            await self.cleanup(row)
                            self.calls.transition(
                                row["id"], row["state"], "interrupted"
                            )
                        self.calls.online = True
                        async with asyncio.TaskGroup() as group:
                            group.create_task(self.listen(events))
                            group.create_task(self.dispatch())
                except Exception as exc:  # noqa: BLE001 - supervise and redact vendor errors
                    log.warning("PBX unavailable (%s), retrying", type(exc).__name__)
                finally:
                    self.calls.online = False
                await asyncio.sleep(3)
        finally:
            await self.http.aclose()
