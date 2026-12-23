---
name: reflect-maintain
description: "Performs maintenance reflection: curates memory (reasoning-bank entries, tree nodes, pattern signatures), applies active forgetting to low-utility items, grooms aspirations, and detects stuck goals that may need unblock conversion or archival. Use whenever the loop hits the maintenance cadence, the reasoning bank exceeds healthy size, the knowledge tree accumulates low-confidence nodes, or goals have stalled without progress. Invoked via /reflect --curate-memory or /reflect --curate-aspirations."
user-invocable: false
parent-skill: reflect
triggers:
  - "/reflect-maintain"
  - "/reflect --curate-memory"
  - "/reflect --curate-aspirations"
conventions: [aspirations, experience, tree-retrieval, reasoning-guardrails, pattern-signatures, goal-schemas]
minimum_mode: autonomous
revision_id: "skill-bootstrap-reflect-maintain-369223"
previous_revision_id: null
---

# /reflect-maintain — Maintenance Reflection

This sub-skill implements all maintenance reflection modes for `/reflect`. It is invoked
by the parent router for two modes:

- **Memory curation mode** (`--curate-memory`): Retire stale/low-utilization artifacts + active forgetting
- **Aspiration grooming mode** (`--curate-aspirations`): Detect stuck goals whose evidence has converged

Each mode section below is self-contained with its own step numbering.

---

## Mode: Curate Memory (--curate-memory)

Read `core/config/reflect-maintain-modes/curate-memory.md` in full, then follow it from its Step 0:
Steps 0 to 4 and the Active Forgetting section. It is moved verbatim so `--curate-aspirations` no
longer loads it.

---

## Mode: Curate Aspirations (--curate-aspirations)

Read `core/config/reflect-maintain-modes/curate-aspirations.md` in full, then follow it from its
Step 0: Steps 0 to 4, including the multi-agent safety pre-check. It is moved verbatim so
`--curate-memory` no longer loads it.

---

## Chaining Map (All Modes)

| Direction | Skill/Script | Modes | How |
|-----------|-------------|-------|-----|
| Called by | `/reflect --curate-memory` | Memory | Mode routing from parent |
| Called by | `/reflect --curate-aspirations` | Aspirations | Mode routing from parent |
| Called by | `/aspirations-spark` (sq-c03) | Memory | Scoped to category |
| Calls | `guardrails-read.sh`, `guardrails-add.sh` | Memory | Read candidates, promote rules |
| Calls | `reasoning-bank-read.sh` | Memory | Read candidates |
| Calls | `pattern-signatures-read.sh` | Memory | Read candidates |
| Calls | `experience-archive.sh`, `experience-read.sh` | Memory | Archive curation |
| Calls | `tree-read.sh` | Memory | Decision rule promotion, utility curation |
| Calls | `evolution-log-append.sh` | Both | Audit trail |
| Calls | `load-aspirations-compact.sh` | Aspirations | Load goal data |
| Calls | `aspirations-update-goal.sh` | Aspirations | Execute decisions |
| Calls | `aspirations-complete.sh` | Aspirations | Auto-close finished aspirations |
| Calls | `retrieve.sh` | Aspirations | Evidence cross-reference |
| Calls | `journal-merge.sh` | Both | Activity logging |
| Does NOT call | `/aspirations`, `/reflect`, `/boot` | — | No recursive skill invocations |
| Does NOT modify | agent-state, session signals, working memory | — | Clean boundaries |

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is the last `aspirations-update-goal.sh`, `aspirations-complete.sh`,
or `journal-merge.sh` call. Never end with a text summary of maintenance decisions.
