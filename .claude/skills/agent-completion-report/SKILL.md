---
name: agent-completion-report
description: "Produces an agent completion report showing what changed since the last status marker: completed goals, new tree encodings, emitted findings, resolved hypotheses, and in-flight work. Use whenever the user asks \"what have you done\", \"what's the status\", \"give me a recap\", or requests a dashboard; also use when the agent needs to summarize progress before a handoff, stop, or consolidation checkpoint. Writes {agent}/COMPLETION-REPORT.md (its git history is the permanent archive; the reports/ directory is abolished)."
user-invocable: true
triggers:
  - "/agent-completion-report"
tools_used: [Bash, Read, Write]
companion_scripts: [core/scripts/completion-report.sh, core/scripts/completion-digest.sh, core/scripts/notify-user.sh, core/scripts/system-health-metrics.sh]
conventions: [aspirations, pipeline, tree-retrieval, reasoning-guardrails, board]
minimum_mode: reader
revision_id: "skill-bootstrap-agent-completion-report-ca45dd"
previous_revision_id: null
---

# Agent Completion Report

Displays a delta summary of what changed since the last status report.

Valid from ANY state. User-invocable AND agent-callable. Writes the single latest-pointer file `agents/<agent>/COMPLETION-REPORT.md` (its git history is the permanent archive — there is no timestamped `reports/` archive; that directory was abolished by the file-model normalization).

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Phase 1: Determine Report Window

```
1. Resolve the window (first match wins: --since, agents/<agent>/session/last-report-timestamp,
   handoff.yaml session_start, else none):
   Bash: bash core/scripts/completion-report.sh window [--since <ISO>]
   → carry `since` (null = "Lifetime": show lifetime totals only, skip deltas) and `read_start`,
     the moment the report began reading, which Phase 5 stamps (guard-7460)

1.5. Positive-state audit (verify-before-assuming.md Positive File-State Claims):
   Any narrative reference in the generated report to a specific framework file
   (`handoff.yaml`, `aspirations.jsonl`, `self.md`, `program.md`, etc.) that
   describes its current state or contents MUST be preceded by an in-turn Read
   of that file. Do not narrate from prior-session memory or from the
   aspirations-compact index — read the actual file before stating what it says.
   Recommended probe at report-generation time, for each referenced file:
   ```bash
   py core/scripts/positive-state-gate.py --claim "<narrative sentence>" --evidence "$(grep -HF -e '<words it rests on>' <file>)"
   ```
   Exit 1 = re-read the file and re-state the claim from fresh evidence. The evidence has to name
   the file: `grep -H` and `ls -l` print its path, the file's own text (a Read) does not.
```

## Phase 2: Gather Delta Data

All data comes from framework scripts — no direct JSONL reads. One call runs every read below, in
order, each with its own timeout; give it a Bash timeout of 600000 ms (it starts no read after 540 s).

```
0. Bash: bash core/scripts/completion-report.sh gather --since <Phase-1 since, or lifetime>
   → steps.<key>, keyed by step number (7 and 8: one key per call): cmd, status (ok / failed /
     skipped + reason), rc; stdout whole as `out` (parsed when JSON, up to 4,096 bytes) or
     `out_file` (Read it); stderr as `err` / `err_file`. It makes each step's skip below and feeds
     12 and 13 from step 1. A `failed` step (non-zero rc, timeout, not reached, non-JSON where the
     step reads JSON) is never zero or empty: apply its step's failure rule, and re-run its own
     Bash: line only for a failed step. Exit 1 = a step failed; write the report anyway.

1. Goals completed since last report (one call feeds 3b and 3c; since null: skip 1, 3b, 3c)
   Bash: bash core/scripts/recent-completions-packet.sh --journal --include-recurring --since <since>
   → Reads every journal record from the since-day to today and joins each goal id to the
     live queues, placing it by its own stamp. goals_completed = the window's ids;
     `excluded` = closed before since; `unresolved` = not in the live queue (kept, listed
     apart). Exit 2 = a reader failed: report the step unavailable, never zero goals.

2. Aspirations completed since last report
   Bash: bash core/scripts/aspiration-window.sh [--since <since>]   # omit for lifetime
   → Reads all four stores (world and agent, archive and live; rb-9964), looks up live
     `[COMPLETED]` rows the archive has not received, lets the archive row win a duplicate
     id (rb-8064), selects on `status`, and places each row by its own stamp (guard-3690)
   → in_window = the rows to count and list; boundary = date-only closes ON the since-day
     with no timed claim, list them apart; counts.unplaceable = completed rows with no
     `completed_at`; NEVER drop a BOUNDARY or UNPLACEABLE row silently; report `errors`
   # ⚠ A WINDOW COUNT ONLY: take LIFETIME totals from step 3's `--summary` (it folds the evicted-goal
   # census); lifetime figures are NOT comparable across the 2026-08-14 eviction — say that, never
   # report a drop.
   # Rationale (WHY window-only, live ∪ archive, date granularity): core/config/rationale/completion-report-aspiration-window.md

3. Active aspirations progress
   Bash: bash core/scripts/aspirations-read.sh --summary

3b. Goal details for completed goals
   Step 1's `by_aspiration`: {asp_id, asp_title, source, goals: [{id, title, recurring}]},
   largest first. This provides the detailed goal listing for Phase 3.

3c. Knowledge-debt closures in the report window
   Step 1's `debt_closures`, from goals whose `closes_knowledge_debt` is non-empty:
   debt_closure_events = events, debt_closure_node_keys = node_keys (unique),
   debt_closure_sample = sample (up to 3 {goal_id, title, node_keys}).
   This surfaces the semantic override firings from aspirations-execute
   Phase 4-post ("DEBT-CLOSURE OVERRIDE") without requiring log scanning.

4. Hypotheses resolved since last report
   # ONE window read over the live+archive union: a record archived inside the window still
   # counts, and a resolved-only fetch undercounts by however much archival has swept
   # (g-115-4866). The window rule (resolved_at, outcome_date as the date-only fallback, never
   # widened) is core/scripts/_hyp_window.py, shared with the completion digest. Why both stages
   # and the coverage measurements: core/config/rationale/completion-report-hypothesis-window.md
   Bash: bash core/scripts/pipeline-read.sh --resolved-since {since}
   → counts.by_outcome gives confirmed vs corrected; counts.scoreable is CONFIRMED + CORRECTED
   → counts.placed_by.outcome_date = rows placed by the date-only fallback; report it when > 0
   → counts.unplaceable = rows the window cannot place (a date-only key on the since-day, or no
     date at all); NEVER fold them into either side, list the count
   → records = one compact row per in-window hypothesis (id, stage, outcome, title); a coverage
     reading for the ledger is the share of scoreable rows whose stage is still `resolved`
   → since is null (lifetime): skip this step; step 5 gives the lifetime figures

5. Overall pipeline accuracy
   Bash: bash core/scripts/pipeline-read.sh --accuracy

6. Knowledge tree stats
   Bash: bash core/scripts/tree-read.sh --stats

7. Guardrails / reasoning bank / pattern signatures counts
   Bash: bash core/scripts/guardrails-read.sh --count
   Bash: bash core/scripts/reasoning-bank-read.sh --count
   Bash: bash core/scripts/pattern-signatures-read.sh --count
   → Each returns {"count": N} — a RECORD count. 56 bytes for all three.
     They feed exactly one line of the report (## Knowledge); the CONTENT
     of these stores is never used here.
   # Do NOT reintroduce a line count (why, g-115-6742: completion-report.py, at the gather's step 7).

8. Pending questions + user goals
   Bash: bash core/scripts/pending-questions-read.sh --status pending
   → JSON array of pending entries. This reader is shape-tolerant (flattens the
     dict-wrapper / list-with-wrapper / bare / mixed on-disk shapes in the reader's own
     flatten, the canonical copy, rb-1786). Do NOT hand-roll a
     naive top-level `status == "pending"` scan of the raw YAML — it silently
     SKIPS entries nested inside a `{questions: [...]}` wrapper (g-115-3039).
   Bash: bash core/scripts/recent-completions-packet.sh --user-goals [--since <since>]
   → user_goals.goals = open goals with "user" in participants, world queue and this
     agent's, by the predicate the emailed digest shares; `count` leaves out question
     goals (listed above), `new_in_window` marks goals filed since `since`. Exit 2 =
     unreadable: say so, never "None".

9. Blocked goals analysis
   Bash: bash core/scripts/goal-selector.sh blocked
   → Parse JSON → store as blocked_data
   → blocked_data.bottlenecks = root bottlenecks with downstream counts
   → blocked_data.summary.total_blocked, blocked_data.summary.bottleneck_count

10. Message board activity since last report
    Bash: bash core/scripts/board-window.sh [--since <since>]   # omit --since for lifetime
    → One JSON object. Per channel in [general, findings, coordination, decisions]:
      `status` (ok / absent / unreadable), `total`, `shown` (the 10 newest, oldest
      first), `earlier` (how many more), `bad_lines` (records that did not parse).
    → The window is passed as an absolute timestamp, so no hour rounding; the
      script parses line by line and never turns a failed parse into 0.
    → A zero in a window carries `control` (a --last 1 re-read): `window_empty`
      true means the zero is real. Anything in `errors` (an unreadable channel, a
      control that found posts inside the window) is reported, not read as silence.
    Store channels as board_messages; render "... and {earlier} earlier messages"
    when earlier > 0. Omit absent channels and channels with zero messages.

11. System Health Metrics
    # Structural health indicators surfaced for meta-awareness. One script
    # takes all six readings and applies the System Health verdict:
    #   11a decompose candidates (tree.py read --decompose-candidates)
    #   11b encoding drift (loop_state.signals.goals_since_last_tree_update,
    #       "N/A (between sessions)" when WM has no loop_state)
    #   11c reflection ROI (last 5 roi_history entries, or "not initialized")
    #   11d routine ratio: routine_count_total / goals_completed_this_session,
    #       the per-close ratio from productivity_gate_ratios (g-115-11414:
    #       loop_state.goals_completed counts DISTINCT goals and inflates it)
    #   11e knowledge debt: open entries only (resolved: true is paid), the
    #       HIGH count, oldest age, top 5 by sessions_deferred then age
    #   11f pipeline flow from precheck-eval's hypothesis-health classifier
    #       (honours resolves_no_earlier_than, g-115-5301)
    Bash: bash core/scripts/system-health-metrics.sh
    → health = parsed JSON. Use its fields as named below in the template:
      decompose_candidate_count, encoding_drift, reflection_roi, routine_ratio,
      knowledge_debt_count, knowledge_debt_high, knowledge_debt_oldest_age_days,
      knowledge_debt_entries, flowing = pipeline_flowing,
      time_gated = pipeline_time_gated, health.concerns, health.overall.
    → A reading listed in health.errors renders as "unavailable".

12. Outcome Delta (Tranche C — rb-390)
    # Reads the outcome-metrics snapshot populated by the outcome-observation
    # hook in aspirations-state-update Step 8.12 (Pattern B hook slot — see
    # core/config/conventions/domain-hooks.md). Fail-open: missing snapshot
    # means outcome_delta_available = false and the section shows
    # "no outcome signal configured" — never an error.
    goals_completed_count = len(goals_completed)  # from step 1 (list of ids)
    Bash: source core/scripts/_paths.sh && test -f "$WORLD_DIR/outcome-metrics.yaml" && echo "exists"
    IF exists:
        outcome_delta_available = true
        # The baseline is agents/<agent>/session/last-outcome-snapshot.yaml, copied at the
        # last report (Phase 4 step 3), never the live file, which the hook rewrites every goal.
        # The script decides per source `moved`, `substantive` (a real event, not a collection
        # artifact: guard-2306, guard-3461) and `comparable`, the baseline check (snapshot mtime
        # more than 30 minutes before `since`: g-001-04) and `divergence`; the measured cases
        # behind each are in its docstring. The baseline check cannot see a STALE `since` (a
        # prior run that wrote the report and skipped the timestamp makes `since` earlier, and
        # the check passes harder), so confirm `since` against the last report file's mtime
        # and git log before trusting the window.
        Bash: source core/scripts/_paths.sh && py -3 core/scripts/outcome_source_delta.py --now "$WORLD_DIR/outcome-metrics.yaml" [--prior agents/<agent>/session/last-outcome-snapshot.yaml] [--since <since>] --goals-completed <goals_completed_count>
        # --prior only when the snapshot exists (a first report reads every source as "initial");
        # --since only when since is not null. The interval comes from the snapshot's mtime.
        # Exit 2 prints no JSON: delta = {"sources": {}, "notes": [<its stderr line>]},
        # any_substantive_move = false, divergence = false.
        delta = the JSON it printed
        git_delta       = delta["sources"].get("git", {})
        merges_delta    = delta["sources"].get("merges", {})   # empty when the producer has no merge source
        ci_delta        = delta["sources"].get("ci", {})
        operator_delta  = delta["sources"].get("operator", {})
        any_substantive_move = delta["any_substantive_move"]  # never bare `moved` (guard-2306)
        divergence = delta["divergence"]   # "UNMEASURABLE", true or false
        interval_hours = delta["timing"]["interval_hours"]
        # A baseline-check note is delta["notes"][0]; Phase 3 prints every note
        # verbatim (guard-2841: a dropped row reads like a source never read).
    ELSE:
        outcome_delta_available = false
        divergence = false

13. Recurring-goal lifetime substantive-hit data (FW-5/R1 -- g-317-16)
    # Feeds the "Contribution" recognition section (Phase 3), which frames
    # recurring/sweep goals that returned routine THIS window. g-317-02 shipped a
    # lifetime substantive-hit tally WRITTEN by recurring-close.sh onto each
    # recurring goal record:
    #   substantive_runs    = denominator, advances on EVERY close
    #   substantive_hits    = numerator, GENUINE-deep closes only (a forced
    #                         anti-drift flip is NOT a real catch, so it is excluded)
    #   last_substantive_at = date of the most recent genuine catch
    # The slim aspirations-compact index (step 8) does NOT carry these fields, so
    # gather them from the goal records for the recurring goals completed this
    # window (the set the report already lists).
    # The script reads each goal's record, defaults absent fields to 0 / 0 / null
    # (legacy goals, or goals never closed via recurring-close.sh since g-317-02)
    # and computes rate = round(hits / runs, 3), or null when runs is 0.
    Bash: bash core/scripts/recurring-hit-rates.sh {recurring goal_ids completed this window, from step 1}
    substantive_data = its output   # goal_id -> {hits, runs, last, rate}
    # ALTERNATIVE aggregate/chronic view (ALL recurring goals, not just this
    # window): `py -3 core/scripts/cargo-cult-detector.py --audit-all --dry-run`
    # computes the same per-goal lifetime_hit_rate across world+agent queues and
    # flags chronic-low-rate rows. Use it when the report wants the full upkeep
    # track record rather than only this-window goals; parse its markdown table
    # (--dry-run suppresses the Idea-goal filing side effect).
    # Fail-open: a read error for any goal defaults that goal to runs=0 (graceful
    # omit in Phase 3) -- never error the report on missing substantive data.

14. Grant uses since last report
    Bash: bash core/scripts/grant-use.sh report --since {since}   # omit --since when null
    # Print verbatim in Phase 3. "none recorded" is a floor, not a census. Fail-open:
    # on a script error, say so in the section.
```

## Phase 3: Display Console Summary

```
Output the following format:

═══ COMPLETION REPORT ═════════════════════════
Since: {since_timestamp} ({hours}h {min}m ago)

## Completed ({N} goals across {M} aspirations)
  Aspirations completed: {list titles, or "none"}
  {Step 2 BOUNDARY rows, when any: "Closed on the since-day, time unrecorded: {titles}"; UNPLACEABLE, when >0: "{n} completed rows carry no completed_at"}

  {For each aspiration that had goals completed, grouped:}
  **{asp_id}: {asp_title}** ({count} goals)
    {goal_id}: {goal_title}
    {goal_id}: {goal_title}
    ...

## Hypotheses
  - {N} resolved since last report ({X} confirmed, {Y} corrected)
  - Overall accuracy: {Z}% ({total} lifetime)

## Knowledge
  - {N} tree nodes ({interior} interior, {leaf} leaf)
  - {N} guardrails, {N} reasoning entries, {N} pattern signatures

## Knowledge Debt
  Outstanding: {knowledge_debt_count} items ({knowledge_debt_high} HIGH, oldest {knowledge_debt_oldest_age_days}d)
  {For each entry in knowledge_debt_entries (max 5):}
    - {node_key} [{priority}] — from {source_goal}, deferred {sessions_deferred}× ({age_days}d old)

  Closures this window: {debt_closure_events} goal(s)
  {IF debt_closure_events > 0:}
    {For each entry in debt_closure_sample (max 3):}
    - {goal_id}: {title (60 chars)} → closes [{comma-join node_keys}]
    {IF debt_closure_events > 3:} + {remaining} more

  If knowledge_debt_count == 0 AND debt_closure_events == 0: omit entire section.

## Message Board — {total messages} in {hours}h (or "lifetime")
  # Renders board_messages, collected in Phase 2 Step 10.
  {For each channel in board_messages that has at least one message:}
    - {channel} ({N}): {For each message, max 10, most recent first:}
        {timestamp} {author}: {text, 120 chars}
      {IF N > 10:} ... and {N - 10} earlier messages
  {IF every channel is empty:}
    Do NOT write an unqualified "board quiet". Name the control that
    established the zero (e.g. "0 at 24h AND 0 at a 720h re-read").
  (Channels with zero messages are omitted.)

## Outcome Delta
  {IF outcome_delta_available is false:}
    No outcome signal configured.
    (To enable: create world/conventions/outcome-observation.md per
    core/config/conventions/domain-hooks.md → Pattern B hook slots.)
  {ELSE:}
    Git:      {git_delta.delta_summary}
    {IF merges_delta:} Merges:   {merges_delta.delta_summary}
    CI:       {ci_delta.delta_summary}
    Service:  {operator_delta.delta_summary}
    {For each delta["notes"]:} Note: {line}
    {IF divergence is "UNMEASURABLE":}
      Outcome Delta: UNMEASURABLE — no source is comparable on this interval
      (interval {interval_hours}h exceeds window_hours). The divergence flag
      cannot be acted on: a warning that cannot be acted on is how a detector
      becomes noise (guard-3863).
    {ELIF divergence is true:}
      ⚠ Process-vs-outcome divergence: {goals_completed_count} goals completed
      this window but no observed outcome signal moved. Read each source's
      Scope: clause before concluding the work did not land — either the work
      did not move a measurable outcome, or the hook is reading the wrong
      sources. Investigate before declaring progress.

  If outcome_delta_available is false AND this is a fresh world: omit
  the divergence warning but keep the "no outcome signal configured"
  hint.

## Active Work
  {aspiration summary lines with progress fractions}

## Blocked ({blocked_data.summary.total_blocked} goals, {blocked_data.summary.bottleneck_count} bottlenecks)
  {For each blocked_data.bottlenecks, max 8:}
  - {b.goal_id}: {b.title (50 chars)} → {b.downstream_count} downstream [{b.cause}]
  {If > 8:} + {remaining} more bottlenecks
  Largest: {bottlenecks[0].goal_id} — {bottlenecks[0].downstream_count} goals across {bottlenecks[0].affected_aspirations}

  If total_blocked == 0: omit entire section.

## System Health
  Decompose candidates: {decompose_candidate_count} nodes over threshold
  Encoding drift: {encoding_drift} goals since last tree update{" ⚠" if >= 3 else ""}
  Reflection ROI: {reflection_roi entries as "session N: ROI X.XX" lines, or "not initialized"}
  Routine ratio: {routine_ratio formatted as percentage}{" ⚠ high" if > 0.70 else ""}
  Knowledge debt: {knowledge_debt_count} items ({knowledge_debt_high} HIGH priority)
  Pipeline flow: {flowing} flowing / {time_gated} time-gated

  Overall: {health.overall}{" — " + "; ".join(health.concerns) if health.concerns}

## Grant uses since last report
  {step 14's output, verbatim}

## Needs Attention
  {pending questions count, user goals count — or "None"}

{Contribution section (FW-5 / reward layer): print VERBATIM what
   echo '<Phase 2 values JSON>' | bash core/scripts/completion-contribution.sh
   prints, and nothing when it prints nothing (recognition must be earned). It
   reuses Phase 2's numbers, do NOT recompute: goals_completed_count,
   routine_ratio, confirmed, corrected, debt_closure_events,
   debt_closure_node_keys, outcome_delta_available, any_substantive_move,
   divergence, a one-line outcome_summary, and step 13's substantive_data.
   It never prints a "0/0" tally and never spins flat outcomes as movement.
   Rules: the script's docstring. Fleet census behind the upkeep rows:
   core/config/rationale/completion-contribution.md.}

Full report saved to: agents/<agent>/COMPLETION-REPORT.md
═══════════════════════════════════════════════
```

If `since` is null, replace the "Since:" line with "Lifetime totals (no prior report found)".

## Phase 4: Save Report to File

```
1. Build the full report as a markdown document:
   - Header: "# Agent Completion Report" + "Generated: {timestamp}" + "Since: {since}"
   - Include all sections from Phase 3 as markdown (same content, formatted for file)
   - Include the "## System Health" section (decompose candidates, encoding drift, reflection ROI,
     routine ratio, knowledge debt, pipeline flow, and overall verdict)

2. Write the report (overwrite the latest-pointer file):
   Write: agents/<agent>/COMPLETION-REPORT.md
   # This is the ONLY report file written. Its git history (COMPLETION-REPORT.md
   # is committed every iteration) IS the permanent archive — there is no
   # separate timestamped archive under reports/. The reports/ directory was
   # abolished by the file-model normalization (see
   # core/config/conventions/temp-store.md); writing there is denied by the
   # L1 allowlist gate.

3. Save outcome-metrics snapshot for next report's delta baseline
   # Tranche C — rb-390. If the current outcome-metrics.yaml exists, copy
   # it to agents/<agent>/session/last-outcome-snapshot.yaml so the NEXT completion
   # report computes "delta since last report" against this snapshot rather
   # than against the live file (which mutates every goal). Fail-open: if
   # the live file is missing, skip silently. session/ is machine-local and the
   # baseline is regenerable — losing it on a machine move just makes the next
   # report show "initial" deltas (benign).
   # One command copies it (a plain copy, so the snapshot's mtime is when the
   # baseline was TAKEN, which Phase 3 reads: rb-9037) and reads it BACK,
   # comparing `updated_at`: a write's echo is not evidence (g-001-04, a 35h-old
   # baseline went unnoticed).
   Bash: bash core/scripts/outcome-snapshot-save.sh
   # OK = saved. SKIP = no live file (fail-open). MISMATCH (exit 1) = the
   # baseline did not land: say so in the report rather than proceeding
   # silently; the next report's Outcome Delta depends on it.
```

Note: `agents/<agent>/COMPLETION-REPORT.md` is the single latest-pointer report, overwritten each cycle. Its git history (committed every iteration) is the permanent archive — there is no separate timestamped archive directory. Do NOT recreate a `reports/` directory; the file-model normalization abolished it and the L1 allowlist gate denies writes there (see `core/config/conventions/temp-store.md`). `last-outcome-snapshot.yaml` lives under `session/` and is overwritten each report (delta baseline only, machine-local, regenerable).

## Phase 5: Save Report Timestamp

Phase 5.5's `close` writes Phase 1's `read_start` to `agents/<agent>/session/last-report-timestamp`,
AFTER it builds the digest and even when the build fails (guard-7460: the read start, NOT `date`).

## Phase 5.5: Notify the User — send the FLEET DIGEST, not the report

The completion report is a primary user-visibility event — the user should
receive it, not just find it on disk. But the file written in Phase 4 is BY an
agent FOR agents (forensic, trap-numbered, no goal listed by name); the user's
2026-08-17 direction is: "I do like receiving what goals are blocked or
assigned to me through the completion report email — make them easier to
read, be sure everything I need to quickly understand how it has been going is
in there — as long as I receive one every day or two that is good." So the
EMAIL is the deterministic user-facing digest, and the on-disk report stays
the agents' forensic record.

```
1. Build, stamp and send in one call, in that order:
   Bash: bash core/scripts/completion-report.sh close --since <Phase-1 since, or lifetime> \
           --read-start <Phase-1 read_start> [--notes-file agents/<agent>/session/digest-notes.md]
   # runs core/scripts/completion-digest.sh, then core/scripts/notify-user.sh --category user-digest
   # The digest gets an EXPLICIT --since (lifetime = read_start - 48h), so it never re-reads the
   # stamp: a re-read after the stamp write collapsed the window to 0h and SENT a "Done: 0 goals"
   # digest (2026-09-02, zeta). Both twins are written (fleet-digest.md for the gates, ledger and
   # dedup; fleet-digest.html, what the user opens). The builder-authored digest carries the
   # disproof waiver; never use that waiver for anything you wrote yourself.
   --notes-file is OPTIONAL and bounded (<=12 lines): write it ONLY when you
   have something the reader needs that the stores cannot say -- a decision
   you took that he might override, a risk you see. Never restate the numbers.

2. Read `notify_rc` and `meaning`:
   rc 0 = sent.  rc 4 = another agent (or world) already sent a digest inside
   the 20h window -- CORRECT, not a failure: the user asked for one every day
   or two, not one per agent per cadence. Do NOT --allow-duplicate a digest to
   get YOUR mail sent -- that is the failure mode, and it is the common one.
   DO re-run `close` with --allow-duplicate "<what is new>" when this digest carries
   something the prior send could not have: a finding measured AFTER it. Answer
   "does this ADD anything he has not been told" with the fleet-wide prior-outreach
   ledger scan the standing directive requires, positive-controlled so a zero is
   real, then log the override as a reversible pending question. A prior send is
   DATED EVIDENCE, NOT COVERAGE (guard-3438), and a do-not-re-relay note guards the
   content while saying nothing about the address (guard-3944).
   rc 3/5/6 = see /notify-user Step 2; never block on it, the report is on disk.
Bash: echo "agent-completion-report phase complete"
```

Category is `user-digest` (ALWAYS_SEND in `notification_routing_gate.py`) —
NOT `completion`, which is the status-blurb category the routing gate
suppresses fleet-wide (processor runs, rollbacks, per-goal closes). The digest
is the batched "what needs you / what is blocked / how it is going" list that
suppression re-routes INTO, so it is the one email the policy exists to keep.

The digest builder consumes the stores directly (`--message-file` semantics
preserved: the file on disk IS the deliverable, never a re-summarised prose
blurb — the 2026-05-20 blank-email incident). `notify-build-payload.py`
refuses a too-short body with rc=2, so a missing digest fails loud.

If `close` prints `fallback_needed: true` (rc 5: no transport slot in this
world), fall back to a `participants: [agent, user]` goal via
`aspirations-add-goal.sh` with title `"User Notice: Fleet digest available"`
and `origin_signal: "idea:completion-report-available"`. `false` beside rc 5:
an earlier report's goal is still open, file none. Never block
completion-report generation on notification failure.

The skill ends here. Goal status management (if any) is the caller's responsibility.

## Chaining

- **Called by**: User directly, OR by other skills (e.g., status report wrappers)
- **Calls**: `core/scripts/completion-report.sh` (window in Phase 1; gather in Phase 2 runs each step's script; close in Phase 5.5 runs `core/scripts/completion-digest.sh` (digest builder) then `core/scripts/notify-user.sh --category user-digest` (framework dispatcher → domain transport slot))
- **Modifies**: `agents/<agent>/session/last-report-timestamp`, `agents/<agent>/COMPLETION-REPORT.md`, `agents/<agent>/session/last-outcome-snapshot.yaml`, `agents/<agent>/session/fleet-digest.md`, the gather's `agents/<agent>/temp/scratch/<SID>/completion-gather-*/`

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is Phase 5.5's `notify-user.sh` invocation (or its
`aspirations-add-goal.sh` fallback). The report files on disk are the
deliverable; do not append a text summary.
