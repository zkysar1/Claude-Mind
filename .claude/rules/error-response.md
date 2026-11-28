---
description: "After a deploy or remote service call, run infra-health.sh error-check; fix inline, else CREATE_BLOCKER. Re-reading this is no check."
alwaysApply: true
---

# Error Response Imperative

After a deploy or a remote service call (success or failure), run
`bash core/scripts/infra-health.sh error-check`. Never trust superficial success. Store
reads, claims, closes and local/tooling errors need no alert check, and re-reading
this rule is not a check.

Fix inline once, else CREATE_BLOCKER (blocker + unblocking goal, atomic): Unblock (HIGH),
Investigate (MEDIUM), Idea (MEDIUM). Enforced at Phase 4.1 and Phase 0.5a.

**Detail:** `core/config/conventions/infrastructure.md`.
