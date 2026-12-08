# Rationale: aspirations-spark Phase Notes (the WHY that moved out of the skill)

Referenced from `.claude/skills/aspirations-spark/SKILL.md`. Spark is loaded on every deep goal, so
history and incident text that sat inline next to an imperative moves here, as g-374-707 did for the
select, precheck and loop skills; the skill keeps the imperative in condensed form and points here.
Text moved verbatim, so a reader who is surprised by a step can still read what its author wrote.
The bracketed lead-in names the step it came from.

## Why sq-018's scope filter never uses a reflog-relative range [sq-018 step 1]

NEVER scope on a reflog-relative range (guard-2001). `HEAD@{1}..HEAD` and
`HEAD~1..HEAD` answer "what moved since the previous reflog position", which
is not this goal under EITHER of the two conditions that dominate the loop:
after iteration-push.sh's `merge --no-edit` the range spans the merge and
reports a PARTNER's framework files (a FALSE POSITIVE — it invites a
check-goal for code this goal never touched, and severity scales with how far
behind the branch was); before this goal's own commit exists it reports the
PREVIOUS goal's files. Four independent reproductions across two agents; the
two framings were filed separately as g-115-3265 and g-115-3806 and are one
defect (g-115-3539).

## Why the boost probe reads with --json [Program-Alignment Response]

CRITICAL: --json mode is load-bearing. The writer in aspirations-select
stores a JSON bool (`echo 'true' | wm-set.sh ...`). Non-JSON wm-read.sh
would serialize that as Python's `True` (capital T) while --json emits
lowercase `true`. Comparing to the string "true" ONLY works in JSON mode.
wm-read.sh prints `null` + exit 0 on missing slot — no fallback needed;
`"null" != "true"` is the intended pass-through when the probe hasn't fired.
