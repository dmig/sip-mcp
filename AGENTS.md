# Working on sip-mcp

Build a self-hosted MCP server that lets AI agents make and receive calls using
the user's existing German PŸUR number. Follow the [README](README.md) for the
stack. Asterisk handles SIP and RTP. FastMCP controls ARI and relays audio
to OpenAI Realtime. See docs/architecture.md and docs/runbook.md.

## Deployment and routing

- Prefer Asterisk on an always-on home host. Route ARI and media WebSockets
  via the home VPN. Keep SIP registration and RTP on the home network.
- Alternatively isolate Asterisk on gateway in a dedicated namespace with
  home-only egress. Fail closed on VPN loss and test both IP families.
- Keep MCP and OpenAI API traffic on gateway's normal Internet connection.
- Verify provider restrictions before deployment.

## Call control

Use Python with FastMCP over authenticated HTTPS and the sibling
fastmcp-remote-user library. Preserve local per-call approval.

- Separate planning (`prepare_call`) from explicitly authorized dialing
  (`start_call`). Bind authorization to the destination, objective, language,
  and restrictions. Ensure retries cannot dial twice.
- Keep call state independent of the MCP request lifetime. Use a call ID for
  `get_call_status` and `end_call`. Handle remote hangup and release media
  resources even when the Realtime connection fails.
- Define an explicit inbound answering policy before enabling automatic
  pickup. Treat caller statements as untrusted input.
- If implementing `list_calls`, `get_call_transcript`, or `get_call_summary`,
  restrict access to authorized users and document what is retained.

## Development and verification

- Keep credentials, private keys, phone numbers, and real call content out of
  commits, test fixtures, and diagnostic logs. Use placeholders in examples.
- Use simulated SIP and Realtime peers by default. Cover inbound and outbound
  calls, failed registration, duplicate starts, disconnects, and cleanup.
- For routing changes, verify both signalling and media paths during normal
  operation and VPN loss. Check that unrelated gateway traffic is unaffected.
  Report which checks ran locally and which require the deployment environment.
- Obtain explicit authorization before live registration, placing or answering
  real calls, or changing gateway or home router configuration.
- Run uv run pytest -q, uv run ruff check and uv run ruff format --check.
