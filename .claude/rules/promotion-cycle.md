---
description: "Framework changes flow Ayoai-Mind to Claude-Mind to ZDS-Mind (dev, staging, prod), never skipping a stage; promotion-preflight.sh first."
paths:
  - ".claude/skills/promotion-day/**"
  - ".claude/skills/update-framework/**"
  - ".claude/skills/seed/**"
  - "core/config/conventions/promotion-*.md"
  - "core/config/conventions/pull-promotion.md"
  - "core/config/rationale/promotion-drift-gate.md"
  - "core/config/environments/**"
  - "core/scripts/promot*"
  - "core/scripts/release.sh"
  - "core/scripts/seed-transplant.sh"
  - "core/scripts/framework-pull.sh"
  - "core/scripts/framework_pull.py"
  - "core/scripts/tests/test_promot*"
  - "core/scripts/_framework_origin.py"
  - "core/scripts/check-framework-origin-writes.py"
  - "core/scripts/cross-world-inject-goal.sh"
  - "core/scripts/sync-casualty-detect.py"
---

<!-- domain-leak-exempt: This rule governs the ZDS deployment topology; repo names (Ayoai-Mind, Claude-Mind, ZDS-Mind) are necessary for the rule to be operationally actionable — a generic placeholder would make the rule unenforceable. -->

# Promotion Cycle (ZDS-Mind is Production)

## THE RULE

**ZDS-Mind is PRODUCTION. Omni is the production operator, not a developer.**

Framework changes follow a MANDATORY promotion chain:

```
Ayoai-Mind (dev)  →  Claude-Mind (staging)  →  ZDS-Mind (prod)
```

## Enforcement

1. **Any change to a framework file goes to Ayoai-Mind** — implementation,
   feature, code change, capability, or a FOLLOW-UP an install leaves behind;
   NEVER in ZDS-Mind's world. The framework file, not the word "development",
   is the boundary (g-360-38; ZDS's `framework_origin` field enforces it).

2. **Omni refuses dev work.** If omni picks up a goal that is framework development (not
   domain operations), it must SKIP the goal immediately and log the routing error.

3. **Stages are never skipped.** Ayoai-Mind → Claude-Mind is validated before Claude-Mind →
   ZDS-Mind. "It works in dev, I'll just apply it directly to prod" is the failure mode.

4. **Promotion type determines who signs off:**
   - **Framework file promotions** (skills, scripts, rules, gates, conventions, CLAUDE.md, settings.json): **agent-doable** — run promotion-preflight.sh, reconcile drift, copy files. No user approval required. Git is the safety net.
   - **Infrastructure changes** (S3 backends, schema migrations, new daemon endpoints, .env credential changes, jar-keys vault edits, IAM policies, networking/VPC within already-authorized accounts): **agent-autonomous** — NO sign-off (the owner 2026-07-01: "ungate me from signing off on things"; reversible technical infra is not protected by gating). The ONLY retained gate is **net-new recurring spend / new paid cloud accounts / billing-impact**, and even that is a *heads-up*, not a block.

5. **Promotions are live-compatible.** No stop/start bracket; residents consume at their next iteration boundary. Fallback (user restarts residents) only for `settings.json` hook-DEFINITION changes or box runtime upgrades. Detail: `promotion-runbook.md` Phase 6, guard-5497@ayoai-mind, rb-9674@ayoai-mind.

6. **No one-off "promote X" goals.** The versioned `promote/vX.Y.Z` train delivers; verify the payload at target HEAD and close. The recurring g-360-12 sweep reconciles delivered-but-open promotion goals.

## Operator Runbook

Dev→staging is a PUSH: the run procedure (worktree-at-tag, plan-verdict
triage, force-past-plan ledger, post-plant verification, handoff) is
`core/config/conventions/promotion-runbook.md`. When a --plan verdict blocks,
`bash core/scripts/promotion-plan-triage.sh` classifies every flagged file and
emits the evidence ledger — only AUTHORED residue needs hand-forensics.
Staging→downstream is a PULL, adopted by the downstream Mind in its own
idle window: `core/config/conventions/pull-promotion.md`.

## Pre-Overwrite Drift Gate (MANDATORY)

Promotion is a **RECONCILE, not a MIRROR.** Run `promotion-preflight.sh
--source <repo> --target <repo>` before promoting. Exit 0 = safe; exit 2 =
DRIFT (back-port or discard each target-ahead file first). Never promote
past exit 2. Detail, the 2026-06-24 measured drift, and the gate's scope/exclusion
rules: `core/config/rationale/promotion-drift-gate.md`.

## What "Production" Means Here

ZDS-Mind world aspirations are omni's live work queue: a dev goal filed there
can execute in production and break state or regress the framework for every
future loop. Canonical incident 2026-06-18: 8 dev goals filed straight into
ZDS-Mind, emergency-skipped, re-filed as Ayoai-Mind asp-328.

## Cross-References

- guardrails: guard-97@ayoai-mind, guard-98@ayoai-mind (ZDS-Mind world), guard-813@ayoai-mind (Ayoai-Mind world)
- world/conventions/own-cloud-storage-refactor.md (example of a feature requiring full cycle)
