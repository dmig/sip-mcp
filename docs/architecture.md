# Architecture

```text
ChatGPT -- mTLS + OAuth --> nginx -- Unix socket --> FastMCP on gateway
Operator browser -- personal mTLS --^                  |    |     |
                                             SQLite <--+    |     +-- WSS --> OpenAI Realtime
                                                            |
                      WireGuard home route, ARI HTTPS + events WSS + media WSS
                                                            |
PŸUR <---- SIP + RTP over home connection ---- Asterisk on home LAN
```

## Placement decision

An always-on home Asterisk host keeps provider registration, DNS and RTP
on the home network. Only gateway needs a route to the PBX management
address. A VPN outage interrupts control and AI audio. Local SIP registration
can continue. The provider password never needs to leave home.

For gateway-only deployment, use the [namespace override](../examples/asterisk/sip-home.conf)
and a dedicated namespace with home-only egress. The Python process stays
on gateway's normal routes. Keep ARI reachable over a private management link.

The [original assessment](asterisk.md) compared a direct OpenAI SIP bridge
and ARI ExternalMedia. This version implements ExternalMedia. One Python
process controls [ARI](https://docs.asterisk.org/Configuration/Interfaces/Asterisk-REST-Interface-ARI/Introduction-to-ARI-and-Bridges/)
and connects to [chan_websocket](https://docs.asterisk.org/Configuration/Channel-Drivers/WebSocket/).
This avoids a second SIP trunk and public webhook. It adds a media relay and
requires the gateway to remain online. A direct SIP bridge remains an option
if audio latency proves unacceptable.

## State and limits

One operator, one line, one process. A SQLite unique index reserves one
call slot and a process lock prevents duplicate supervisors. Preparation
stores a fixed brief. The separate CLI changes an awaiting plan to ready.
Asterisk receives a single originate request after Realtime accepts the
session configuration and media is ready. ARI StasisStart signals answer.
After reconnect the controller removes known channels and bridges for
uncertain calls, marks them interrupted and never redials them.

The relay paces 160-byte A-law frames at 20 ms, clears playback on speech
and estimates truncation from frames sent. There is no recording,
transcription archive or voice-session access to MCP tools. Audio and the
brief go to OpenAI. Terminal transitions clear numbers and briefs in the
logical database. Status rows expire after a day. SQLite backups and PBX
logs require separate retention controls.

The [OAuth library](https://github.com/dmig/fastmcp-remote-user) handles
consent and tokens. nginx authenticates the browser and verifies TLS chains.
Python checks the connector certificate issuer, client usage and SAN on
/mcp. Keep the Unix socket private. OAuth supports public dynamic
registration with S256 PKCE. ChatGPT compatibility needs a deployed test.
