# Completion Check Runners (Phase 0)

Run BEFORE goal selection to auto-detect completed goals.
Checks `verification.checks` (new) or `completion_check` (legacy).

## File Existence Checks
`bash core/scripts/completion-candidates.sh` (read-only) lists open,
non-recurring goals whose `file_check` checks ALL pass. If `degraded` is true a
queue was unread: act on what is listed, never read the lists as a clean queue.
```
For each entry in file_candidates:
    if not entry.file_only:     # the goal has other check types too
        Bash: verify-check-eval.sh --goal <goal_id>
        if exit != 0: skip
    Bash: aspirations-update-goal.sh --source <source> <goal_id> outcome_note "<Closure Evidence Table rows citing the matched paths (goal-schemas.md)>"
    Bash: dependent-unblock.sh --source <source> --goal <goal_id> --summary "<what completed>"
    Bash: aspirations-complete-by.sh <goal_id> $MIND_AGENT --source <source> --key-finding "<matched paths>"
    if the close is refused: leave the goal to selection
```
Never close with `aspirations-update-goal.sh <id> status completed`: it can
silently not take (guard-5066). Leave `file_unevaluable` goals open.

## Pipeline Count, Config State and Readiness Gate Checks (retired)
Retired 2026-12-20: no data source. `predicate.PREDICATE_TYPES` has no
pipeline-count or config-field type: a `pipeline_count` or `config_check`
check is `unknown predicate type`, and Phase 5 owes it Q1/Q2/Q3
(`checks_unevaluatable`). No script or skill acts on a `readiness_gates` value.

## Recurring Goal Safety Net
`aspirations-recover-recurring.sh --source world` and `--source agent` (precheck
Phase 0) reset a recurring goal stuck at `completed`. Never reset one by hand.

## Hypothesis Expiration Checks
The same call lists open goals with a `hypothesis_id` past `resolves_by`.
```
For each entry in expiry_candidates (most overdue first):
    Bash: pipeline-read.sh --id <hypothesis_id>
    if its stage is resolved or archived:
        skip    # answered, not expired: Phase 0.5b.17 surfaces the goal
    Bash: aspirations-update-goal.sh --source <source> <goal_id> status expired
    if the record is not yet archived:
        Bash: pipeline-move.sh <hypothesis_id> archived
```
Leave `expiry_unparseable` goals (a `resolves_by` that is not a date) alone.
