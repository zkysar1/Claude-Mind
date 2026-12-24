# Goal Titles

The standard every goal title meets, the check that applies it when a title is
written, and how a rule moves from warning to refusal. Adopted 2026-12-10 (owner
directive). The check is `core/scripts/gates/goal_title.py`; its settings are
`core/config/goal-titles.yaml`.

## Why it exists

Most views show only the start of a title. The backlog report cuts titles at
40, 50 or 60 characters (`.claude/skills/backlog-report/SKILL.md`), and the
framework scripts that print goals cut them at 50 to 200. A title that spends
its first 40 characters on a label, a record id or a pasted alarm hides what the
goal does, and the owner reads the leftover.

Nothing checked a title when it was written, and titles drifted. Measured on
1,677 goal titles recorded in commit history, April to December 2026 (the
median was 113 in August):

| | April | December |
|---|---|---|
| Median length | 61 | 160 |
| Over 120 characters | 0% | 71% |
| Names a record or another reference | 11% | 59% |
| Carries a date or a hash | 0% | 37% |

## The standard

1. **One line, at most 80 characters.** The first 40 say the action and the thing.
2. **Start with a verb** ("Fix", "Add", "Measure"). A label is fine when its
   first word is a verb ("Investigate:", "Unblock:", "Maintain:", "Forge skill:")
   or it is one of the labels the framework reads (next section).
3. **No goal ids, PR numbers, commit hashes, dates, times or file paths.** Put
   them in the description or in a field (`depends_on`, `blocked_by`, `deadline`,
   `origin_signal`, `verification`). An `Unblock:` goal names the goal it
   unblocks as `origin_signal: unblock:<goal-id>`, the key its duplicate check
   reads; `depends_on` and `blocked_by` would make it wait on that goal.
4. **Plain words.** No function, variable or command-line flag names.
5. **Scripts that file goals write a plain title.** Raw alarm, email or review
   verdict text goes in the description, quoted.
6. **Different from its siblings in the first 40 characters.** When a new goal's
   start matches an open goal's, put what differs first, or file one goal for
   the batch.

### Allowed labels

The only non-verb labels are the ones code reads, because removing them would
misroute the goal: `Idea:`, `Recurring:`, `Residual:`, `Question:`, `Blocker:`,
`USER DIRECTIVE:` / `USER:`, `PARKED tracker:`, and any title prefix a deployment
routes on (`title_prefix_routes` in `world/config/capability-routing.yaml`). The
check matches a label on its first word, case-insensitive.

### Rewrites

| Before | After |
|---|---|
| `Apply: review-verdict for g-123-45 (from agent-b insight_trigger msg-20261201-101500)` | `Apply the review fixes to the widget importer` |
| `Investigate: ALARM: queue-depth-high 2026-12-01T10:15 on widget-service` | `Investigate why the widget queue backs up` |
| `Re: Fwd: export job failed again` | `Fix the nightly export job` |
| `Follow-up on g-123-45 per PR #812 (commit 3f9a2c1d)` | `Add retries to the export upload` |
| `Fix bug in core/scripts/export_runner.py where load_rows() drops the header...` | `Keep the header row when the exporter reloads a file` |
| `Apply: review-verdict follow-up for the widget importer` beside `Apply: review-verdict follow-up for the export job` | `Fix the widget importer's retry bug` and `Fix the export job's header bug` |

## The check

`gates/goal_title.py` runs on every title write, LAST in each path so a refusal
never hides another gate's (guard-4238@ayoai-mind):

| Site | When | Compared with (rule 6) |
|---|---|---|
| `add-goal` | Phase I of the add-goal pipeline | the open goals of the target store |
| `add-aspiration` | each seed goal of a new aspiration | the open goals, plus the other seeds |
| `update-goal` | only when the field written is `title` (guard-2475@ayoai-mind) | the open goals, minus the goal itself |

The batch field update cannot write `title`, so it is not a site.

| Rule id | Standard rule | Catches | Owner's category |
|---|---|---|---|
| `too-long` | 1 | over `max_chars`, or more than one line | A, too long |
| `cut-off` | 1 | ends in `...` or `…` | A, D |
| `verb-first` | 2 | starts with a noun or a non-verb label | G, label first |
| `goal-id` | 3 | goal, aspiration and store record ids | B, points at other goals |
| `pr-number` | 3 | `PR 12`, `PR #12`, `#123` | B |
| `hex-id` | 3 | commit hashes and other 7–40 char hex ids | F, evidence and timestamps |
| `date-time` | 3 | `2026-12-01`, `10:15` | F |
| `file-path` | 3 | file names with a code extension; rooted or file-like paths | C, code names |
| `code-name` | 4 | `snake_case`, `lowerCamel`, `name()`, `--flag` | C |
| `pasted-text` | 5 | `Re:` / `Fwd:`, status emoji, `VERDICT:`, `ALARM:`, `Subject:` | D, pasted text |
| `look-alike` | 6 | first `lookalike_chars` characters match an open goal | E, look-alikes |

A token is reported under one rule only: the code-name scan skips what the
reference rules already reported. A warning goes back in the response's
`warnings` (the wrappers print it to stderr) with one line per finding, its
fix, and a `Suggested start:` when a safe edit exists. The suggestion only drops
a trailing ellipsis, reference-carrying parentheticals and a non-verb label;
it never cuts words, because a cut can invert a title.

**Fail-open.** A check that raises lets the write through, says so on stderr,
and logs `fail_open`. A missing `goal-titles.yaml` means warn-only defaults; an
unreadable one means the same plus a stderr line.

**Firing log.** Each call logs one record to the gate-firings store (gate id
`goal-title`), clean titles included, so fired/checked is a rate. Decisions:
`noop` (clean), `pass` (warned), `block`, `override`, `fail_open`. Each record
carries `extra.rules`, `extra.title` (first 160 chars), `extra.chars`,
`extra.site`, `extra.source`, `extra.goal_id` and `extra.origin_signal`.

## Overrides

A refusing rule is bypassed with `--override-title "<why>"` on
`aspirations-add-goal.sh`, `aspirations-update-goal.sh` and `aspirations-add.sh`
(header `X-Mind-Override-Title`); the reason is logged with the `override`
firing. `--override-all` reaches it on the two add paths and is audited as slot
`override_title` in the bulk-override ledger. Update has no bulk override.

## Rollout: warn, count, then refuse

Every rule warns from 2026-12-10. To make a rule refuse:

1. After at least 7 days, run `bash core/scripts/goal-title-check.sh report --days 7`.
2. Read the sample titles it prints for the rule and count the false alarms
   (a title that meets the standard but was flagged).
3. When false alarms are rare (under about 5% of that rule's firings), add the
   rule id to `refuse_rules` in `core/config/goal-titles.yaml`. One rule at a
   time; the file is read on every call, so no restart is needed.

Order and holds:

- `too-long`, `cut-off`, `pasted-text`, `pr-number`, `hex-id`, `date-time`
  are the first candidates.
- `goal-id` follows the same count: the Unblock duplicate key left the title on
  2026-12-11 (Code that reads titles). Before it refuses, the producers listed
  under Known gaps must stop writing goal ids into titles, or their goals stop
  filing.
- `look-alike` waits until every producer writes distinct titles (Titles
  scripts write).
- `code-name` stays a warning: plain words are a judgment, not a pattern.

To check one title by hand: `bash core/scripts/goal-title-check.sh check "<title>"`.

## Code that reads titles

Some code still reads meaning from title prefixes. The allowed labels exist for
these; a rename here needs a matching change there:

| Reads | Where |
|---|---|
| `Decide:`, `USER DIRECTIVE:`, `USER:`, `PARKED tracker:` | `gates/user_leg_scope.py` `DECISION_TITLE_PREFIXES` |
| `Investigate:`, `Maintain:`, `Idea:`, `Unblock:`, `Apply:` → origin signal | `gates/origin_signal.py` `_AUTO_DERIVE_MAP` |
| `Residual:` | `gates/residual_work.py` |
| `Question:` | `_pending_question_goal.py` |
| `Forge skill:` | `mind_api/src/endpoints/aspirations_write.py` `_is_forge_goal` |
| `Maintain: drain ` | `_drain_title.py` |
| `resolve hypothesis:` | `goal-selector.py` |
| `Blocker:`, `Recover:` | `user-push-classify.py` |
| `Apply:`, `Fix:`, `Maintain:`, `Investigate:`, `Verify:`, `Idea:`, `Forge:` → commit type | `iteration-commit.sh` |
| `Unblock: ... for <goal-id>`, only on goals with no `unblock:<goal-id>` origin signal | Unblock dedup in `aspirations_write.py` and `aspirations.py`; `unblock-parent-status-sweep.py` (after the origin signal) |
| deployment prefixes | `gates/capability_route.py` `TITLE_PREFIX_ROUTES` |
| `Apply: <verb>` → the kind of a board-sweep goal | `apply_goal_done.py` `apply_kind` |
| a producer's fixed title shape, for skipped condition reports | `precheck-eval.py` `_CONDITION_REPORT_TITLES` (the cycle detector; `origin_signal` is not in its projection) |
| goal ids in an audit's title or description | `audit_open_coverage.py`, `defer-drift-check.py` `_audit_members` (audits filed before 2026-12-11 list their members in the title too) |

An Unblock goal's key is its origin signal, `unblock:<goal-id>`
(`gates/capability.py` `unblock_target`), since 2026-12-11. The title form above
is read only for older goals without that key, and never for a keyed one: its
title can quote another goal's title. The capability gate's Unblocks are titled
`Unblock: <action> — <title of the goal it unblocks>` (`unblock_goal_title`).

## Titles scripts write

A script that files goals builds its title with `compose_title` in
`gates/goal_title.py`: a fixed head the script owns, then the thing the goal is
about, quoted from another record (a goal's title, a post's first line, a failure
reason). The quote loses leading tags that are references (`VERDICT:`, a goal id,
`Re:`) and is cut before the first id, PR number, hash, date, time or path left
in it, then on a word boundary to fit 80 characters; a cut ends at a clause break
when that keeps half the text, and drops a hanging `for` or `the`. It never adds
`...`. When too little survives, the title is the script's plain fallback. The
full text stays in the description.

| Producer | Title | Duplicate key |
|---|---|---|
| capability gate (Layer D) | `Unblock: <action> — <title of the goal it unblocks>` | `origin_signal: unblock:<goal-id>` |
| blocker filing, `create-blocker.py` | `Unblock: <failure reason>`, else `Unblock: clear the <skill> failure` | `origin_signal: unblock:<goal-id>` |
| board-insight sweep, `insight-trigger-sweep.py` | `Apply: <verb> — <post's first line>`, else the affected goal's title, else `Apply: <verb>` | `origin_signal: insight_trigger:<msg-id>` |
| drift sweep, `defer-drift-check.py` | `Investigate: [N] defer date(s) passed — <most overdue goal's title>` | member list in the description |
| reason-less lane, `reason-less-blocked-check.py` | `Investigate: [N] blocked goal(s) name no blocker — <first goal's title>` | member list in the description |
| closure sweep, `completed-not-committed-sweep.py` | `Investigate: <flagged goal's title> — stranded, PR unmerged` (or `— commit not pushed`) | `origin_signal`, per flagged goal |
| failed-deploy gate, `pending-deploys-gate.sh` | `Unblock: fix the <repository> deploy` | `origin_signal: unblock:pending-deploy-<sha>` |

The closure sweep puts the flagged goal first because it keeps many goals open at
once, and titles sharing their first 40 characters read as one goal (rule 6).
The two audits are batches, one open at a time as a rule, so their count leads.

**Identical titles.** The duplication gate refuses a title equal to an open
goal's (`title_exact`). Titles no longer carry an id that made each one unique,
so two filings can now collide. The audits retry once with an audited
duplication override, and the board sweep files with `--override-all`. The
closure sweep retries once with an audited override when the refusal matched only
by title and every matched open goal has an `origin_signal` other than this
flagged goal's own key, whichever script filed it: it has already deduped on its
own key, so the match is not a duplicate. The override names the goals it clears,
so the gate still refuses any other match, such as a twin filed between the
refusal and the retry. Any other refusal, including a match on a goal with no
`origin_signal`, goes in its filing report. The deploy gate keeps one Unblock per
repository: a later failed commit stays in its ledger, which keeps closures
not-clean, and files when the open Unblock closes.

## Known gaps and follow-ups

- **Producers outside this repository.** Alarm intake (`Investigate: ALARM: ...`),
  the CI-red Unblocks (`Unblock: CI red on ...`) and the quiet-window goals
  (`Quiet-window member of <goal-id>`) appear in the goal store, but no script
  in this repository writes them (searched 2026-12-11). The skills name the
  alarm intake as `world/scripts/alert-sweep.sh`, in the world folder; nothing
  here names the other two. They need the same change wherever they are written.
- **Producers here that still write ids into titles.** Goal ids:
  `cargo-cult-detector.py` (its duplicate check also reads the title),
  `recurring-starvation-check.py`, `streak-break-reflector.py`,
  `gates/closure_evidence.py` (`Residual: ... (from <goal-id>)`) and
  `insight-trigger-gate.py`. A message id: the sweep's `Audit-stale:` goals. A
  hash: `agent-watchdog.py`'s Body-hold probe. A path: `health-revert.py`. Fix
  each before its rule refuses; the report's `site` and `origin_signal` columns
  show which producer wrote a title.
- **Look-alike titles do not make goals duplicates.** A run of open goals with
  the same start is usually one script's template (one goal per review verdict,
  one per alarm), and each can be a different event. Merge two goals only after
  reading both records and, for a goal filed from a signal, its source artifact.
  Different events get distinct titles or one consolidating goal. The duplicates
  step (L1) of `/sprint-planning` holds the procedure.
- **Existing titles are not rewritten.** The check runs on writes only.
- **Descriptions have no standard yet.** Ids now leave the title for the
  description, so more lands there. `goal-description-report.sh` measures
  descriptions before any standard is written: length, notes appended after
  filing (a running log belongs in `progress_note`), dated log lines, rotated
  fields, and references where the task should be. Write the standard from its
  counts and its false alarms, as this one was written.

## Measured rates

Fire rates of each rule on the 1,677 titles from commit history, before the
check shipped (a title can break several rules):

| Rule | Rate | | Rule | Rate |
|---|---|---|---|---|
| any rule | 91.3% | | `file-path` | 15.7% |
| `too-long` | 78.8% | | `code-name` | 19.9% |
| `goal-id` | 24.7% | | `pr-number` | 4.8% |
| `verb-first` | 14.2% | | `date-time` | 4.7% |
| `pasted-text` | 3.3% | | `hex-id` | 3.2% |
| `cut-off` | 0.5% | | `look-alike` | 8.8% of one open list |

Excluding length and cut-off, 62.9% of those titles break at least one rule.
Hand-read samples of `file-path`, `pasted-text`, `verb-first` and `date-time`
after the false alarms found in this measurement were fixed read as real hits.
