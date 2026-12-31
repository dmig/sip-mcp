# Deployment and acceptance

## 1. Prepare an isolated lab

Use a test PBX and synthetic peers first. The examples describe a dedicated
Asterisk installation. Merge carefully on an existing PBX. Loading a real
registration can displace an existing phone even with SIP_MCP_LIVE=false.
Obtain explicit permission for live registration and real calls.

Use a patched Asterisk 22 LTS, at least 22.8 for JSON media control.
Enable res_pjsip, outbound registration, res_http_websocket, ARI events,
channels and bridges, Stasis, chan_websocket and the A-law codec. Check
`module show like websocket`, `http show status` and `ari show users`.
Review [Asterisk WebSocket options](https://docs.asterisk.org/Configuration/Channel-Drivers/WebSocket/).

## 2. Select the SIP network

**Recommended home host.** Give the PBX a stable LAN address. Replace
192.168.50.10 in pjsip.conf and http.conf. Bind SIP to that LAN address.
Ensure provider DNS, signaling and all negotiated RTP destinations use
the home WAN. Route pbx.home.example from gateway over WireGuard only.
Allow TCP 8089 exclusively from the controller over the private path.
Block public access and fallback via the gateway WAN. Use a server
certificate whose SAN matches the configured PBX hostname. Install its
CA on gateway. ARI, events and media share the same verified TLS endpoint.
No inbound port from the PBX to gateway is needed.

**Alternative gateway namespace.** Provision a persistent sip-home namespace
before Asterisk starts. Substitute its veth address in both configs and
use the example systemd drop-in. Set namespace DNS and a default route via
the veth. On the host use a dedicated routing table for forwarded worker
traffic with a VPN route and unreachable fallback. Restrict forwarding to
WireGuard, cover IPv6 or disable it, and verify home NAT and return routes.
Do not change the default route for the rest of gateway. The drop-in
selects a preconfigured namespace and does not create routes.

## 3. Configure the dedicated PBX

Use [the configuration examples](../examples/asterisk/). Keep real secrets
outside Git and restrict permissions. Set registration username, password,
registrar host and port, identity domain, contact and transport from the
provider. The UDP example assumes A-law and E.164 dialing. Verify those
assumptions and the provider's registration policy. Restrict inbound
signaling to confirmed sources and RTP to the appropriate media networks.
Verify private addresses in Contact and SDP do not cause one-way media.
Set a unique strong ARI password and keep all management interfaces private.

After authorized registration inspect `pjsip show registrations` and
`pjsip show endpoint provider`. Confirm existing household phones still
work. Set PBX and provider spending limits independently of the app.
Check the absolute channel timeout with a simulated controller outage.

## 4. Configure gateway

1. Follow the README setup. Copy examples/server.env to a private .env
   (0600). Create /var/lib/sip-mcp owned by the service account with a
   dedicated nginx group and mode 0710. Only those two accounts may reach
   server.sock. Run one instance with `uv run sip-mcp serve` from the
   project root. Do not expose a parallel TCP listener.
2. Set the public HTTPS origin, exact ChatGPT callback and operator name.
   Obtain the OpenAI Connectors intermediate from the
   [OpenAI authentication guide](https://developers.openai.com/plugins/build/auth).
   Set SIP_MCP_CONNECTORS_CA to that intermediate PEM. nginx needs the
   trusted personal and OpenAI certificate chains. Replace the sample
   issuer and serial mapping with your verified personal identity mapping.
   Configure certificate revocation checks according to your PKI.
3. Include the nginx sample under http, check `nginx -t`, and verify
   discovery, personal certificate selection at /consent, and refusal of
   /mcp without a connector certificate. Ensure nginx overwrites identity
   headers. Test OAuth registration, consent, refresh and revocation before
   enabling calls. Revoking a personal certificate alone leaves OAuth grants
   active. Revoke those separately with the OAuth library.
4. Set the ARI credentials, CA path, OpenAI API key and a narrow JSON
   destination list. Check the configured model supports Realtime WebSocket
   audio/pcma. Enable live mode only for the authorized test and restart.
   Check phone_status and follow the README call workflow.

## 5. Acceptance and rollback

Verify both directions of speech, interruption, remote hangup, repeated
start, approval expiry, timeout, lost ARI, and restart without redial.
Measure the home-to-gateway round trip. Test VPN loss in the lab. Confirm
no public fallback and check cleanup after reconnect. During outages use
the PBX console to confirm that channels are gone.

Incoming calls are optional. Set SIP_MCP_INBOUND_BRIEF, then enable the
commented Stasis dialplan in extensions.conf in place of the rejection
rule. Test hidden caller ID, missed calls, busy handling and answer within
25 seconds including setup. No proactive ChatGPT notification is assumed.

To roll back, stop starts, end calls, check `core show channels`, stop the
controller and restore the previous PBX configuration and registration.
Restore proxy configuration and remove only project-owned network rules.
