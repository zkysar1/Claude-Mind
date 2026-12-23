# Rationale: Read the fresh-eyes cadence gate only before the briefing is staged

Referenced from `.claude/skills/fresh-eyes-review/SKILL.md` Phase 1. Why no cadence-gate read may fall between staging the
briefing and the Phase 8 tick.

## Why a read after staging is not harmless

`core/scripts/fresh-eyes-cadence-check.sh` is not read-only once the briefing is staged. When the gate would otherwise fire
(completed goals since the stamp have reached `goal_cadence`) and a report newer than the `last_fresh_eyes_review` stamp exists,
the script RECONCILES by re-stamping the slot from that report (`auto_reconciled: true`, rb-1432). That reconcile exists for a
stamp lost to autocompact. A gate read made between staging the briefing (Phase 4) and the Phase 8 tick therefore stamps the
slot before Phases 5.5 and 5.6 have finished, so the cadence counter restarts while the ritual is still encoding. Below
`goal_cadence` the same read is a plain noop and writes nothing.

## Measured case

Series N=256, 2026-11-02 (observed): the gate was read at 11:18 and the stamp was rewritten cleanly at 11:24:33. Plausible hazard
(inferred, not observed): a compaction or a stop inside that window would leave the slot stamped for a ritual that never
finished encoding.

## What to do

Read the gate before the briefing is staged and carry what it printed. The skill makes at most two such reads, Phase 1 (the fire
decision) and Phase 2.7 (`--verbose`, the goal-count context, only when Phase 1's fire line is no longer in context); both
precede staging, so neither can reconcile from this pass's own report. Make no gate read from Phase 4 until the Phase 8 tick, and do not re-run it to "check" the cadence. After
`fresh-eyes-record-tick.sh` has written the stamp, the confirming re-run that guard-3494 prescribes is a different read
(the gate then reports noop) and stays.

## Why this lives here and not in the skill

The skill was 94 bytes under its injection ceiling when the warning was written; an 8-line paragraph pushed it 456 bytes over,
and the hot-path size gate refused the commit (g-115-6690). A skill above the ceiling reaches the model truncated, and the
truncated tail is its Return Protocol. The skill keeps a one-line pointer; the explanation stays here.

## Cross-references

- guard-7830 — the retrieval-layer record of this lesson (alpha N=256, 2026-11-02): run no cadence check between Phase 4 and the Phase 8 tick
- guard-3494 — the post-stamp confirming re-run; it happens after the stamp is written, so it does not conflict with this file
- rb-9608 — the pattern behind the extraction: the imperative stays inline, the evidence moves to rationale
- rb-1432 — the auto-reconcile for a stamp lost to autocompact
- `core/scripts/fresh-eyes-cadence-check.sh` — the gate
- `.claude/skills/fresh-eyes-review/SKILL.md` Phase 8 — the `fresh-eyes-finish.sh finish` call, whose first step writes the stamp
- `core/config/conventions/hot-path-size-budget.md` — the ceiling that forced the extraction
