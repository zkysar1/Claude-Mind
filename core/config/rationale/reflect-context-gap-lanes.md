# Rationale: Where A Context Gap Is Recorded, And What The Candidate List Cannot See

Referenced from `core/config/reflect-modes/outcome-hypothesis-2.md` (Step 7.7, Step B). Explains why a missed guardrail is written into the record's own manifest list, and why the candidate script is blind to guardrails.

## Why the gap goes into the record's own context_consulted list
The per-type count in `core/scripts/_context_quality_rollup.py` (function `_gaps`) takes `context_consulted.context_gaps_identified` first and reads the flat top-level `context_gaps_identified` only when the manifest list is empty (code read 2026-12-20). A record whose manifest list already holds one free-text note therefore never counts a flat `missed_guardrail` entry. On 2026-12-20 two reflected records carried such a note and a flat-only entry; after each record's manifest list was extended (a whole-object `context_consulted` write, read back with the other keys unchanged) the recomputed index counted the entries under `missed_guardrail`. Writing the entry in the manifest list costs one line; writing it only in the flat list can look recorded and count as nothing.

## Why a guardrail lane is needed beside the candidate list
The `context-gap` subcommand of `core/scripts/reflect-bookkeeping.sh` names tree nodes and pattern signatures only. A guardrail or reasoning-bank entry filed under another category can never appear in its missed list, so `context_gap_count: 0` means "a category-keyed lookup found none", not "the formation context was complete". The same run can also raise a gap signal on tree-node candidates that are noise while the governing guardrail stays invisible. The shape-keyed check in the mode file (one free-text retrieve on the claim's shape, each guardrail read whole) is the manual stand-in until the script grows a guardrail lane.

## Open items
- g-115-10782 owned the script half and was auto-skipped when its aspiration retired; a skipped goal is not reopened, so the tool-half Idea is g-001-479.
- g-378-19481 records the inline correction of the mode file (a Maintain goal, completed).

## Cross-references
- `core/config/reflect-modes/outcome-hypothesis-2.md` Step 7.7: the consumer of this rationale
- `core/scripts/_context_quality_rollup.py`: the per-type count that reads the manifest list first
