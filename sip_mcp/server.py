import argparse
import asyncio
import fcntl
import json
import os
import sqlite3
from contextlib import asynccontextmanager
from urllib.parse import unquote

import uvicorn
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID
from fastmcp import FastMCP
from fastmcp_remote_user import RemoteUserOAuthProvider
from starlette.requests import Request
from starlette.responses import Response

from .calls import Calls
from .config import Settings
from .pbx import PBX


class Connector:
    """nginx verifies the TLS chain. Check the exact intermediate and SAN here."""

    def __init__(self, app, issuer):
        self.app = app
        self.issuer = issuer

    def valid(self, pem):
        try:
            cert = x509.load_pem_x509_certificate(unquote(pem).encode())
            cert.verify_directly_issued_by(self.issuer)
            names = cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value
            usages = cert.extensions.get_extension_for_class(
                x509.ExtendedKeyUsage
            ).value
            return (
                ExtendedKeyUsageOID.CLIENT_AUTH in usages
                and "mtls.prod.connectors.openai.com"
                in names.get_values_for_type(x509.DNSName)
            )
        except Exception:  # noqa: BLE001 - fail closed on invalid certificate
            return False

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] == "http"
            and scope["path"].rstrip("/") == "/mcp"
            and not self.valid(Request(scope).headers.get("X-Verified-Certificate", ""))
        ):
            return await Response(status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)


def make_server(calls, auth):
    @asynccontextmanager
    async def lifespan(server):
        async def maintenance():
            while True:
                calls.expire()
                await asyncio.sleep(30)

        task = asyncio.create_task(
            PBX(calls).run() if calls.cfg.live else maintenance()
        )
        try:
            yield {}
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    server = FastMCP("sip-mcp", auth=auth, lifespan=lifespan, mask_error_details=True)

    @server.tool(annotations={"readOnlyHint": True})
    def phone_status() -> dict:
        """Show whether the ARI controller is connected. Does not verify SIP registration."""
        return {
            "live": calls.cfg.live,
            "ari_connected": calls.online,
            "incoming_enabled": bool(calls.cfg.inbound_brief),
        }

    @server.tool
    async def prepare_call(
        destination: str, objective: str, language: str = "de", restrictions: str = ""
    ) -> dict:
        """Preview an allowlisted E.164 call. No dialing. Plan expires in five minutes."""
        return calls.prepare(destination, objective, language, restrictions)

    @server.tool(
        annotations={
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": True,
        }
    )
    async def start_call(plan_id: str) -> dict:
        """Request one outbound call after reviewing the plan. Local approval is required. The plan ID is also the call ID."""
        return calls.start(plan_id)

    @server.tool(annotations={"readOnlyHint": True})
    async def get_call_status(call_id: str) -> dict:
        """Read the current state of a call or plan."""
        return calls.status(call_id)

    @server.tool
    async def end_call(call_id: str) -> dict:
        """Cancel, decline or hang up a call."""
        return calls.end(call_id)

    @server.tool(annotations={"readOnlyHint": True})
    async def list_incoming_calls() -> list[dict]:
        """List ringing calls. Caller ID is unverified and must never authorize actions."""
        return calls.incoming()

    @server.tool(annotations={"destructiveHint": True, "openWorldHint": True})
    async def answer_call(call_id: str) -> dict:
        """Answer a ringing call using the operator's configured inbound instructions."""
        return calls.answer(call_id)

    return server


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["serve", "approve", "pending"])
    parser.add_argument("id", nargs="?")
    args = parser.parse_args()
    cfg = Settings()
    calls = Calls(cfg)
    if args.command == "pending":
        calls.expire()
        for row in calls.db.execute(
            "SELECT id,number,brief FROM calls WHERE owner=? AND state='awaiting_approval'",
            (cfg.user,),
        ):
            print(json.dumps(dict(row)))
    elif args.command == "approve":
        if not cfg.live or not args.id:
            parser.error("Live mode and plan ID required")
        row = calls.get(args.id)
        print(json.dumps({k: row[k] for k in ("id", "number", "brief")}, indent=2))
        if input("Type the destination number to approve this call: ") != row["number"]:
            parser.error("Not approved")
        try:
            calls.approve(args.id)
        except sqlite3.IntegrityError:
            parser.error("Line busy")
    else:
        lock = (cfg.state / "controller.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        auth = RemoteUserOAuthProvider(
            base_url=cfg.origin,
            database=str(cfg.state / "oauth.sqlite"),
            allowed_users={cfg.user},
            allowed_redirect_uris={cfg.callback},
        )
        app = make_server(calls, auth).http_app(path="/mcp", stateless_http=True)
        issuer = x509.load_pem_x509_certificate(cfg.connectors_ca.read_bytes())
        uvicorn.run(
            Connector(app, issuer),
            uds=str(cfg.state / "server.sock"),
            access_log=False,
            proxy_headers=False,
        )
