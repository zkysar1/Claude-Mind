---
name: reflect-on-outcome
description: "Reflects on a just-resolved hypothesis or goal outcome: builds the Antecedent-Behavior-Consequence (ABC) chain, captures execution pattern signatures, and processes batched micro-hypotheses. Use whenever a hypothesis resolves in the pipeline and reflection depth is \"outcome\" (not full self-model reflection), or /reflect dispatches with --on-hypothesis / --on-execution / --batch-micro. Produces reasoning-bank entries and new pattern signatures."
user-invocable: false
parent-skill: reflect
triggers:
  - "/reflect-on-outcome"
  - "/reflect --on-hypothesis"
  - "/reflect --on-execution"
  - "/reflect --batch-micro"
conventions: [pipeline, experience, tree-retrieval, reasoning-guardrails, pattern-signatures, spark-questions, aspirations, handoff-working-memory]
minimum_mode: autonomous
revision_id: "skill-bootstrap-reflect-on-outcome-8d5cd4"
previous_revision_id: null
---

# /reflect-on-outcome — Outcome-Based Reflection

This sub-skill implements all outcome-based reflection modes for `/reflect`. It is invoked
by the parent router for three modes:

- **Hypothesis mode** (`--on-hypothesis <id>`): Full single-hypothesis reflection pipeline
- **Execution mode** (`--on-execution`): Lightweight execution outcome reflection
- **Batch micro mode** (`--batch-micro`): Batch micro-hypothesis processing

## Mode Dispatch

Each mode's steps live in their own file under `core/config/reflect-modes/`, so a run
loads only the mode it was invoked for. Before Step 0, Read the file(s) for your mode in
full and follow them as this skill's body. Each keeps its own step numbering, and every
step, order and gate in it applies exactly as written there.

| Mode | Flag | Read and follow, in order |
|------|------|---------------------------|
| Hypothesis | `--on-hypothesis <id>` | `core/config/reflect-modes/outcome-hypothesis-1.md`, then `core/config/reflect-modes/outcome-hypothesis-2.md` |
| Execution | `--on-execution` | `core/config/reflect-modes/outcome-execution.md` |
| Batch micro | `--batch-micro` | `core/config/reflect-modes/outcome-batch-micro.md` |

## Chaining Map (All Modes)

| Direction | Skill/Script | Modes | How |
|-----------|-------------|-------|-----|
| Called by | `/reflect --on-hypothesis` | Hypothesis | Mode routing from parent |
| Called by | `/reflect --on-execution` | Execution | Mode routing from parent |
| Called by | `/reflect --batch-micro` | Batch Micro | Mode routing from parent |
| Called by | `/aspirations-state-update` | Execution | Step 8.75 after productive goals |
| Calls | `/reflect-tree-update` | Hypothesis | Propagate tree changes upward |
| Calls | `pattern-signatures-*.sh` | Hypothesis, Execution | Pattern signature operations |
| Calls | `experience-add.sh` | Hypothesis, Execution | Archive reflections |
| Calls | `reasoning-bank-add.sh` | Hypothesis | Strategy extraction (confirmed) |
| Calls | `guardrails-add.sh` | Hypothesis | Preventive guardrails (corrected) |
| Calls | `aspirations-add-goal.sh` | Execution | Investigation/unblock/idea goals |
| Calls | `pipeline-meta-update.sh` | Batch Micro | Aggregate stats |
| Updates | Tree nodes, beliefs, transitions | Hypothesis | Knowledge encoding |
| Updates | `agents/<agent>/journal/` | All | Reflection entries |

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is `reasoning-bank-add.sh`, `guardrails-add.sh`,
`aspirations-add-goal.sh`, or `pipeline-meta-update.sh`. Never end with a text summary.
