# Liveness Peer-Name Collision (g-115-15222)

When liveness-check.sh returns `retired` for a name that is ALSO a registered peer
deployment's author, that is a NAME COLLISION with a retired local roster entry,
not a decommission of the peer.

**Resolution**: The liveness check now consults the shared peer registry
(`_peer_registry.classify_agent_name`). When classification returns `"peer"`, the
local tombstone is suppressed and the verdict reflects freshness only. The JSON
output surfaces `peer_collision` with the reason string naming the peer environment.

**Why this matters**: Without this fix, partner-silent checks would skip live peers
because a local entry retired under the same name. Measured on `omni` (peer deployment
author, 459 board posts) — read `retired` because a local entry retired 2026-09-14
shared the name.

**Fail-open**: When the peer registry is unreadable, classification returns
`("unknown", None)`, which keeps the tombstone verdict — the safe direction.
