# sip-mcp

Self-hosted FastMCP server for a single SIP account. Asterisk handles
telephony and the Python server relays G.711 A-law audio between Asterisk
and OpenAI Realtime. ChatGPT controls the call through authenticated MCP.

**Live calling is disabled by default.** The current implementation has
been tested with simulated peers. Use the [deployment runbook](docs/runbook.md)
before connecting a telephone line.

## Development

Requires Linux, Python 3.12+, uv and access to the private OAuth library.
Clone it beside this repository if it is not already present.

```sh
gh repo clone dmig/fastmcp-remote-user ../fastmcp-remote-user
uv sync --locked
uv run pytest -q
uv run ruff check
uv run ruff format --check
uv build
```

See the [architecture](docs/architecture.md), [server environment](examples/server.env),
[nginx example](examples/nginx/sip-mcp.conf) and [Asterisk files](examples/asterisk/).

## Call workflow

1. Check `phone_status`. It reports ARI connectivity, not registration.
2. Use `prepare_call(destination, objective, language, restrictions)` with
   an allowlisted E.164 number. Review the resulting plan.
3. Request `start_call(plan_id)`. The same ID identifies this call for
   its entire lifetime. Retrying start does not create another call.
4. Within five minutes of preparation, run `uv run sip-mcp pending` and
   `uv run sip-mcp approve PLAN_ID` as the service user with the same
   configuration. Verify the brief and type the destination to authorize.
5. Query `get_call_status(call_id)` or use `end_call(call_id)` to cancel
   or hang up. A call can outlive the initiating ChatGPT interaction.

Optional inbound tools are `list_incoming_calls()` and `answer_call(call_id)`.
Use `end_call` to decline. ChatGPT must actively query while the phone rings.
