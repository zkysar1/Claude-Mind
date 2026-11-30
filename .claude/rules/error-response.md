---
description: "In a goal, run infra-health.sh error-check once, at Phase 4.1, after its deploys or remote calls; never mid-goal. Re-reading is no check."
alwaysApply: true
---

# Error Response Imperative

After a deploy or a remote service call, run
`bash core/scripts/infra-health.sh error-check` once. In a goal that run is at Phase
4.1, success or failure; mid-goal, go on with your step. Never trust superficial
success. Store reads, claims, closes and local errors need no check; re-reading is
no check.

Fix inline once, else CREATE_BLOCKER (blocker + unblocking goal, atomic). Enforced
at Phase 4.1 and Phase 0.5a.

**Detail:** `core/config/conventions/infrastructure.md`.
