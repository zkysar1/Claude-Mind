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
keeps only a record stamped in this iteration. spark-record.sh finds it itself
(`--floor auto`, the default; LLM-reduction item 388), from the first source
that names this goal:
- the `pending_phase_6_spark` slot (written by recurring-close.sh and
  iteration-close.sh) and its `occurrence_started_at`, the closing occurrence's
  claim time (the sentinel path; an empty value falls to the next source);
- the iteration checkpoint's `selected_at`, the anchor iteration-close.sh
  already uses for its auto-derived counts (the normal path);
- the newest `phase_start phase-4-execute` diary marker for the goal.
All three are naive-UTC ISO times, the same form as the record's `created`
(stamped by `_stamp_now` in experience.py), so both parse with
`datetime.fromisoformat` and compare directly. With none, no record is trusted:
the answers are logged as not kept (`no floor`, naming any source whose read
failed) rather than written onto a past run's record, and no floor is guessed.
Before item 388 the normal path's floor was `phase_4_started_at`, an epoch that
aspirations-execute had the model note with `date +%s` and carry in context to
Phase 6, where a compaction in between lost it. An explicit `--floor` (an ISO
time or epoch seconds, read as UTC) still wins. Fixes two notes from PR 23's
review; item 301 moved the comparison into the script.

## Why spark records pattern outcomes, and why it skips on a foreign manifest [Pattern-Outcome Recording]

Closes the loop the utilization-feedback path deliberately skips
(pattern_signatures have NO utilization increment path --
utilization-feedback.py:187 "pattern_signatures don't have utilization
increment paths") and that reflect-on-outcome covers ONLY for
hypothesis-linked patterns (its CONFIRMED/CORRECTED calls fire from ABC
chains). Without this step a pattern RETRIEVED and APPLIED during ordinary
goal execution -- never tied to a resolving hypothesis -- accrues
retrieval_count while outcome_stats.total stays 0 forever, so calibration
measures tracking-presence, not pattern value (g-115-1441 finding: 14/19
active patterns unwired; this is the g-115-1442 fix). The recording API
(pattern-signatures-record-outcome.sh) already exists; this is the missing
AUTOMATIC TRIGGER for the non-hypothesis path. Record VALUE, not presence
(rb-1554): a retrieved pattern you did NOT apply records NOTHING.

The script reads the BODY-AWARE manifest (_paths.retrieval_session_path, g-115-6653):
on a worker the agent-wide file holds only commons_patterns and no goal_id. It
applies guard-3968 (other-goal = treat the manifest as ABSENT, never as this goal's;
an untied call still carries the daemon-stamped in-flight id unless it ran
--read-only, guard-7420), and the no-retrieval stub has no sig_ids because its
populations are empty. Skipping beats failing loud here: a misattributed outcome in
pattern-signatures.jsonl is durable (g-115-5278). On a diagnostic goal with no tied
retrieval, retrieve BEFORE diagnosing (rb-10745, g-115-8751).

A pattern retrieved but NOT applied records nothing -- not-applicable is
not CORRECTED, and recording it would inflate outcome_stats.total with
noise (the exact failure mode g-115-1441 warned against).
