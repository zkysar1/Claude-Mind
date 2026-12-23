# Precheck Phase 0: the medium-lane bodies

Read from `.claude/skills/aspirations-precheck/SKILL.md` Phase 0 when iteration-open's medium
battery did not run this entry (`wrapper_failed` or a BLIND lane), as Phase 0.5b's fallback note
says, and you run the Recurring Goal Safety Net or the Monitor Stale Check by hand. Moved here word
for word from the skill on 2026-12-22 (LLM-reduction item 448), so an iteration whose battery ran
does not load it. The two commands stay in the skill. "The script" below is
`aspirations-recover-recurring.sh` in the first section and `monitor-stale-check.sh` in the second.

## Recurring Goal Safety Net

Bash-enforced (g-001-160, rb-295): the script recovers both (a) `recurring=true
AND status=completed` and (b) shape-recurring corrupted goals (`recurring=false
AND status=completed AND interval_hours AND lastAchievedAt`). Idempotent — safe
to call every iteration. Prints JSON `{recovered: N, goals: [...]}`.

Previously an LLM-executed pseudocode step with archive-sweep as the only
bash backstop; drift across iterations let corrupted goals persist for days
(g-226-22 went 6 days before iter-51 of bravo session 51 caught it manually).
The bash command is now the primary path; the archive-sweep recovery branch
remains as a full-cycle fallback.

## Monitor Stale Check (g-240-37)

Bash-enforced: for each pending/in-progress Monitor goal whose title contains
`proc-NNNNNNNNNN`, compares the embedded proc-ID against the current run_dir
reported by `processor-run.sh check-complete`. If the goal's ID is older AND
its age exceeds 48h, the script auto-completes it with `outcome_note:
superseded-by-newer-run`. Fails open: if processor-run.sh returns no run_dir
(fresh install, no completed runs yet), the sweep skips entirely. Prevents
Monitor goals from lingering as permanent pipeline debris after their target
runs complete.

