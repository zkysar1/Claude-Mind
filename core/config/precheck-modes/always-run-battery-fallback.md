# Precheck Phase 0-pre.0e: reading the always-run battery's output

Read from `.claude/skills/aspirations-precheck/SKILL.md` Phase 0-pre.0e when you ran
`precheck-always-run-battery.sh --apply` there yourself and it printed anything other than
`all 5 lanes clean`. Moved here word for word from the skill on 2026-12-25 (LLM-reduction item
502), so an iteration that runs iteration-open's `always-run-battery` stage, and so never makes
this call, does not load it. The call, its `--apply` warning and the `all 5 lanes clean` line
(SKIP the per-lane bodies; 0.5g.7's drain is satisfied-empty) stay in the skill. "Below"
in the moved text means the skill's phase sections after 0-pre.0e.

```
IF "NO FINDINGS REACHED — N of 5 lanes blind" → NOT clean. Do not read it as
    clean (guard-4093). Run the named blind lanes' per-phase bodies below.

FOR EACH "▸ FINDING: <lane> (phase <phase>) <detail>" → go to that NAMED phase
    section and do its work. The battery already RAN the lane with --apply, so
    do NOT re-run the four notification lanes; the finding line IS the dispatch.
    0.5g.7 is the exception — it re-runs its slate, because `slate=N` is a count
    and its obligation is a per-item disposition of the rows.

IF wrapper_failed or error=... → fall back to the per-lane invocations in the
    phase sections below. The battery must never block the loop.
```
