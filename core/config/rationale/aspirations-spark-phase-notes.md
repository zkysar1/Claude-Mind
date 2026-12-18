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

## Why spark answers go on the experience record, and how the floor is read [record spark answers]

One labelled row per goal: the increment call above has no goal, so its
counters cannot say which goal a question fired on. Spark runs only on
productive goals, and Phase 4.25 has already written that goal's experience
record, so the answers ride on that record (PR 23).

The floor. `experience-read.sh --goal` also returns a recurring goal's
earlier runs, so the newest record can belong to a past iteration. The floor
keeps only a record stamped in this iteration. Two sources, by path:
- the sentinel path (`pending_phase_6_spark`, written by recurring-close.sh
  and iteration-close.sh) carries `occurrence_started_at`, a naive-UTC ISO
  claim time, the same form as the record's `created`, so both parse with `datetime.fromisoformat` and compare directly (an empty value falls to the next source);
- the normal path has only `phase_4_started_at`, which aspirations-execute
  writes with `date +%s` (epoch seconds), so `created` is converted first:
  `date -u -d "<created>" +%s` (TZ=UTC; `created` is stamped by `_stamp_now`
  in experience.py).
With neither, no record is trusted: the answers are logged as not kept rather
than written onto a past run's record. Fixes two notes from PR 23's review.
