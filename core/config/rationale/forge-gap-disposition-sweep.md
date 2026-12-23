# Forge-gap disposition sweep (g-378-18129)

## The pile-up

forge-gate-check decides WHETHER a gap is forge-ready; it never asks whether
the decision was ever RECORDED. A gap that passes the gate, is estimated
high-value, and has no open forge goal stays `registered` forever — it
re-qualifies every pass and nobody decides it.

Measured at declaration (2026-12-22, 608 gaps): 209 PASS, 16 high-value PASS.
6 carried a forge goal; 10 carried no disposition at all. After a fresh
goal-store probe the live count was 13 decided (7 more forge goals had been
filed since the measurement) and 3 undecided (gap-103, gap-392, gap-589).

## The rule

SSOT: `core/config/skill-gaps.yaml` → `disposition_sweep` block (the same
file the gate reads; guard-426: readers reference, never re-copy). A gap in
sweep scope (PASS|WAIVED, leading-`high` estimated_value, status `registered`)
is DECIDED when either:

- (a) an open forge goal tracks it — the gap names a tracker
  (`resolution_tracked_by` / `forge_goal`) that resolves to a pending /
  in-progress / blocked / candidate goal, or a live forge-ready goal whose
  `origin_signal` names the gap (`idea:forge-ready-{gap.id}`);
- (b) the gap carries a `suppresses_forge` status (forged, dismissed,
  satisfied-by-extension, deferred-to-goal). A suppression is itself a
  recorded decision: the vocabulary declares them, so they count.

Otherwise the gap is UNDECIDED and must be surfaced: file a forge goal
(`forge-ready-file.sh`) or record a disposition.

## The sweep

`core/scripts/skill-gap-disposition-sweep.py` (+ `.sh` wrapper) reads the
gate's OWN verdicts (`forge-gate-check.sh --all --json`) so the scope is
derived from ONE source, never re-derived (guard-399). It probes the goal
store for both tracker channels, emits the undecided set, and exits:
0 = none undecided, 1 = undecided remain (a caller may gate on it),
2 = could not evaluate. It NEVER writes the gap store — the write lane is
reducer-only encoding (probe-verified 2026-12-22); dispositions go through
the reducer's encoding capture.

## Consumers

- `aspirations-evolve` Step 9, step 4 (after the forge-ready filing loop).
- `aspirations-consolidate` Step 7 (after the gate run).

Both reference the SSOT block; neither re-copies the criteria.

## Why not a new status

No new gap status was coined (guard-426/guard-334: a new value needs a real
writer, and the sweep adds none). Both decided arms use the existing
vocabulary: an open forge goal is tracked by the goal store itself, and a
suppression is the declared `suppresses_forge` set.

## Merge handler

`coordination_merge.py::merge_skill_gaps` preserves disposition fields
(`dismissed_reason` / `dismissed_date`) and terminal status across a
cross-box merge via the three-tier `_gap_status_rank` (terminal > deferred >
registered). Tested: a `dismissed` side merged against a `registered` side
keeps `dismissed`.