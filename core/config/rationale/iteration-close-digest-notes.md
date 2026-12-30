# Rationale: the iteration-close digest notes

Referenced from `core/config/iteration-close-digest.md`. Holds the history and the WHY that used to sit inline in four of its items, moved VERBATIM (list indentation removed) so that the once-per-context read of the digest pays for the actions only.

The text under each heading keeps its original wording, including dates and ids that were true when written. Source for every section: `core/config/iteration-close-digest.md` at commit 7144433c44 (16631 bytes). The digest keeps each action beside a pointer to this file; Items 5 and 8 are moved whole; the digest states Item 5's action in its own short paragraph, and no longer lists Item 8, which asks for no action.

## Item 7 — why the dispatch stamp is load-bearing, and the dispatch seam

From § STATE-UPDATE item 7 (Fresh-eyes dispatch, Step 8.78). The digest keeps the dispatch, the one-call stamp-then-clear and "Stamp on ANY clear, dispatch or justified-no-dispatch."

The stamp is
load-bearing (g-115-1553): `stale-sentinel-canary.py` keys on
`fresh_eyes_last_dispatch` ADVANCING to tell "consumer kept up" from
"consumer bypassed" — without it the canary false-fires because this
sentinel is re-armed on every substantive deep close.

Dispatch is LLM-only because Skill invocations cannot run from bash.
Gate owner: guard-343 (threshold spec); caller-wiring: g-248-17 (rb-428
pattern — same drift class as experience-archival). The bash enforces the
threshold; the Skill dispatch stays LLM-only — keep this seam.

## Item 8 — the outcome-observation hook

From § STATE-UPDATE item 8, moved whole: the hook has no LLM residue.

8. **Outcome-observation hook (deep outcomes only — bash-only, no LLM action)** —
`iteration-close.sh do_state_update` invokes
`$WORLD_DIR/scripts/outcome-metrics-collect.sh` at the end of every deep close,
gated on the convention file `$WORLD_DIR/conventions/outcome-observation.md`
existing (fail-open on fresh agents). Parallel to Step 8.12 (cold-path inside
aspirations-state-update SKILL.md) — the hot-path block ensures
outcome-metrics.yaml advances regardless of whether the state-update phase
was invoked via the SKILL.md sub-skill or directly via iteration-close.sh
(which is the common path: /aspirations loop, recurring-close.sh, hand-rolled
Phase 4 short-circuits, etc.). No LLM residue — listed here only so digest
readers see the full hook set. Per g-115-747 (Apply) / g-115-742
(Investigate); 20+ days stale incident traced to hot-path bypass.

## Slow filesystem — the 2026-06-07 incident and validation

From § STATE-UPDATE "Slow-filesystem backgrounding". The first passage closed rule 2 ("NEVER wrap the state-update call in `timeout`"); the second opened the paragraph that ends "Same applies to `recurring-close.sh` deep closes (same commit path)." Both rules and that sentence stay in the digest.

(Observed
2026-06-07: `timeout 25 bash iteration-close.sh --phase state-update` killed
the commit mid-way; re-run without `timeout` fixed it.)

Validated 3x on 2026-06-07: launch state-update,
proceed inline through learning-gate + productivity-check, let the commit land
async - zero orphaning, zero stop-hook re-entry.

## Item 5 — experience archival history

From § LEARNING-GATE item 5, moved whole, both paragraphs.

5. **Experience archival (deep outcomes only — Phase 4.25)** — primary
enforcement has moved to `experience-archive-goal.sh` called from
Phase 4.25 of `aspirations-execute/SKILL.md` (see
`phase-bash-enforcement-digest.md` § PHASE 4.25 for the full LLM
residue: reasoning-trace content, verbatim anchors, one-line
summary). This bullet remains as the retroactive safety net:
if Phase 4.25 was skipped entirely, `experience-staleness-check.sh`
(default 12h threshold) fires at productivity-check time, and you
compose the record here instead. The cross-agent fresh-eyes review
gate (`cross-agent-recent-changes.sh`) depends on this signal to
attribute recent changes to the reviewee agent — without it the gate
silently returns empty and reviews close routine on no evidence.
Drift pattern documented in rb-428; primary fix shipped via
g-248-16 (staleness canary); wrapper follow-up extends the pattern
to proactive enforcement.

**Compliance gate (rb-428 follow-up)**: when staleness is detected,
`experience-staleness-check.sh` writes the `force_experience_archival` WM
sentinel. Precheck Phase 0-pre2 reads the sentinel and blocks goal
selection in the next iteration until the missed record is composed
retroactively. Drift is self-correcting within one iteration — compose
the record in-place (here) to avoid the retro-compose tax, not because
the canary is optional.

## Cross-references

- `core/config/iteration-close-digest.md` § STATE-UPDATE item 7, "Slow-filesystem backgrounding", § LEARNING-GATE item 5 — the consumers of this file (Item 8 is no longer listed there)
- `core/config/phase-bash-enforcement-digest.md` § PHASE 4.25 — the experience-record residue
- `core/scripts/stale-sentinel-canary.py` — the consumption-aware canary that reads the item 7 stamp
