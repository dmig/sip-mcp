# Asterisk feasibility and decision gate

> Historical design comparison. The first implementation uses ExternalMedia and embedded OAuth. See [current architecture](architecture.md).

**Recommendation pending a lab test.** Build only the Python MCP service
and deployment configuration. Use stock Asterisk with res_pjsip for the
single provider account. Keep the existing worker design as a fallback
until the bridge test passes. This changes the README's PJSUA2 choice.

## Control-only candidate

```text
ChatGPT -> gateway HTTPS /mcp -> MCP service -> private ARI REST + events
                                    |                     |
                             OpenAI session API       Asterisk
                                    |                  /     \
                             OpenAI SIP service <-----+       +-- home VPN -> PŸUR
```

Asterisk owns registration, NAT handling, SDP, codecs, timers and media.
The service owns authorization, plans, deadlines, idempotency, call IDs
and session instructions. Keep ARI private and use fixed dialplan contexts,
never arbitrary endpoint strings from MCP. AMI Originate plus a dialplan
could start a fixed call, but ARI gives the controller explicit ownership
of both channels, bridge membership and hangup events.

1. Configure one PJSIP registration, auth, endpoint and AOR for PŸUR.
   Map host/port to registrar and contact, username/password to auth.
   Verify identity and proxy requirements. Disable direct media so
   Asterisk anchors both legs. The AI peer requires no second residential
   account.
2. Subscribe to Stasis before dialing. For a lab call originate a channel
   from Asterisk to the OpenAI project SIP URI over TLS. From OpenAI's
   perspective this is an incoming call. Verify the signed webhook on
   a separate route, match a single pending attempt using a tested
   correlation value and reject unknown, expired or duplicate work.
   Confirm header propagation and peer authentication in the lab.
   Never use caller ID alone to authorize a session or trigger dialing.
3. Accept the AI session with the approved brief. Test that greeting
   can be deferred. Only once ready, originate the approved provider
   channel and join answered channels in an ARI mixing bridge. Start
   the greeting via sideband control. Measure idle AI cost and delay.
   Do not assume OpenAI can register directly with the residential account.
4. On failure, timeout or either hangup, clear the other channel, bridge
   and AI session. Set a PBX-side hard duration limit independent of
   controller health. Test restart reconciliation without redial.
5. Later, route inbound INVITEs to Stasis, expose caller ID to authorized
   queries and bridge only after answer policy permits. No idle chat
   notification is assumed.

**Routing tradeoff.** Asterisk in the proposed namespace sends both SIP
legs through home, including OpenAI media. This is the simplest control-only
test but changes the original routing objective and adds latency. Keep
MCP and API requests on gateway. Bind ARI to a private management link
with firewall access only from the controller. If home transit for AI
media is unacceptable, prefer the following fallback over broadening
the namespace's public routes.

## Fallback with one custom service

Keep only PŸUR in Asterisk. Use ARI ExternalMedia with chan_websocket
over the management link to the same Python service. Bridge binary G.711
A-law frames to Realtime WebSocket audio/pcma after verifying support,
or convert to the agreed PCM format. Handle buffering, interruption and
disconnects. Asterisk handles RTP and pacing. Target a patched Asterisk
22 LTS release at least 22.8 with JSON control enabled. This removes
custom PJSUA2 bindings and the public webhook, but Python now handles
audio and the service is no longer control-only.

## Gateway authentication for either design

- At the reverse proxy validate ChatGPT's OpenAI-managed client certificate
  using OpenAI's documented chain and identity checks. Block direct backend
  access. This authenticates the client infrastructure, not an individual.
- Reuse the Paperless MCP OIDC pattern. Configure Keycloak for a dedicated
  SIP audience, verify signature, issuer, audience and expiry on each
  request, and allowlist the operator by issuer and stable subject. Reject
  other subjects even with valid mTLS. A client ID alone cannot distinguish
  users. No Paperless token exchange is needed.
- ChatGPT cannot supply an arbitrary API key. A proxy-to-backend secret
  can authenticate that hop only. Strip externally supplied identity
  headers. Keep discovery accessible as required by the OAuth flow.
- Test missing certificate, wrong audience, unlisted subject, expired
  token and an allowed user. Ensure the separate webhook uses its own
  signature verification and replay protection, never an exception on /mcp.

## Decision test

Run against synthetic peers first. Confirm the installed modules, VPN
failure isolation, ARI event ordering and cleanup. Then verify project
SIP availability, TLS and media encryption compatibility, webhook
correlation, delayed greeting, two-way audio and interruption with a
controlled AI session before any residential call. Compare latency and
cost against ExternalMedia. Adopt control-only if these pass and home
transit is acceptable. Otherwise use ExternalMedia. Revisit the custom
worker only if Asterisk deployment or media constraints rule out both.

## Source material

- [Asterisk ARI bridges](https://docs.asterisk.org/Configuration/Interfaces/Asterisk-REST-Interface-ARI/Introduction-to-ARI-and-Bridges/)
- [Asterisk media WebSocket](https://docs.asterisk.org/Configuration/Channel-Drivers/WebSocket/)
- [OpenAI SIP integration](https://developers.openai.com/api/docs/guides/voice-sip?voice-api=realtime)
- [ChatGPT authentication and mTLS](https://developers.openai.com/plugins/build/auth)
- Local reference reviewed in sibling repository paperless-mcp, README Auth modes.
