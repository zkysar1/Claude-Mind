# Rationale: Initial Level and Confidence for New Tree Nodes

Referenced from `.claude/skills/tree/SKILL.md` (`/tree add` step 3) and
`core/config/tree-modes/maintain.md` (`/tree maintain` SPROUT step 5). Why a new node gets an explicit `capability_level` + `confidence` pair
instead of inheriting its parent's level.

## Why never inherit

`add-child` copies the parent's `capability_level` when the child names none
(`core/scripts/tree.py` `cmd_add_child`, and the same branch in the batch path). Both
`_graduate_node_level` and the parent's propagated mean (`_propagate_in_memory`) skip a
node whose `confidence` is null. So a new node under an EXPLOIT parent stays EXPLOIT
forever, although nothing about it has been verified, and EXPLOIT makes System 1
available on it (`core/config/knowledge-conventions.md`, Capability Levels). guard-780 is
the rule. guard-6593 is the same null-confidence mechanism seen from the parent: a parent
promoted above every one of its children.

## Why a pair, and why these two values

A level without a confidence is never re-graduated and drops out of the parent's mean, so
both are set. The pair must agree with `core/config/tree.yaml`
`domain_health.competence_mapping` (EXPLORE 0.25, CALIBRATE 0.50, EXPLOIT 0.75, MASTER 1.0
when this was written, 2026-10-21); otherwise the next propagate through the node quietly
re-levels it.

| Pair | When |
|---|---|
| EXPLORE 0.30 | New or unverified knowledge. The default when unsure. |
| CALIBRATE 0.55 | Verified this session against a primary source, a measurement, or the code itself. |

Nothing is created above CALIBRATE. Higher levels are earned through use and
verification, which raise the confidence and graduate the node.

A real confidence pulls the parent's mean down when the parent sits higher. That is
propagation working as designed: the subtree now holds less-proven knowledge.

## Why decompose and grouping nodes are exempt

`/tree decompose` and the maintain step that inserts intermediate grouping nodes re-home
EXISTING content under new keys. Inheriting the parent's level there describes the same
knowledge, so those paths keep their payloads.

## Index-only fields

Both fields live in `_tree.yaml` only. Never write them into a node's .md front matter
(guard-1195).

## Cross-references

- guard-780 — the rule; its action_hint records this change (2026-10-21)
- guard-6593 — the parent-side twin
- guard-1195 — `_tree.yaml` is the single source for level and confidence
- `core/scripts/tree.py` — `cmd_add_child`, `_graduate_node_level`, `_propagate_in_memory`
- `.claude/skills/tree/SKILL.md` — `/tree add` step 3; `core/config/tree-modes/maintain.md` — `/tree maintain` SPROUT step 5
