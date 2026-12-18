---
name: agent-completion-report
description: "Produces an agent completion report showing what changed since the last status marker: completed goals, new tree encodings, emitted findings, resolved hypotheses, and in-flight work. Use whenever the user asks \"what have you done\", \"what's the status\", \"give me a recap\", or requests a dashboard; also use when the agent needs to summarize progress before a handoff, stop, or consolidation checkpoint. Writes {agent}/COMPLETION-REPORT.md (its git history is the permanent archive; the reports/ directory is abolished)."
user-invocable: true
triggers:
  - "/agent-completion-report"
tools_used: [Bash, Read, Write]
companion_scripts: [core/scripts/completion-digest.sh, core/scripts/notify-user.sh]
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
1. Determine "since" timestamp (first match wins):
   a. If --since argument provided: use that timestamp
   b. Read agents/<agent>/session/last-report-timestamp → use if present
   c. Read agents/<agent>/session/handoff.yaml → use session_start if present
   d. If none found:
      since = null → show lifetime totals only, skip deltas
      Label report as "Lifetime" instead of delta window

1.5. Positive-state audit (verify-before-assuming.md Positive File-State Claims):
   Any narrative reference in the generated report to a specific framework file
   (`handoff.yaml`, `aspirations.jsonl`, `self.md`, `program.md`, etc.) that
   describes its current state or contents MUST be preceded by an in-turn Read
   of that file. Do not narrate from prior-session memory or from the
   aspirations-compact index — read the actual file before stating what it says.
   Recommended probe at report-generation time, for each referenced file:
   ```bash
   py core/scripts/positive-state-gate.py --claim "<narrative sentence>" --evidence "<concatenated Read outputs from this turn>"
   ```
   Exit 1 = re-read the file and re-state the claim from fresh evidence.
```

## Phase 2: Gather Delta Data

All data comes from framework scripts — no direct JSONL reads.

```
1. Journal entries since last report
   Bash: bash core/scripts/journal-read.sh --recent 10
   → Filter entries where date >= since date
   → Extract goals_completed, goals_attempted, key_events

2. Aspirations completed since last report
   Bash: bash core/scripts/aspirations-read.sh --archive    # again with --source agent
   Bash: bash core/scripts/aspirations-read.sh --summary    # live rows, any status (= step 3); again with --source agent
   → UNION with the live rows the archive has not received (it lags): each `[COMPLETED]` line of that
     `--summary`, read via `--id <asp-id>` — `--active` is status=active ONLY.
     Four stores (rb-9964); the archive row wins a duplicate id (rb-8064). Keep rows whose `status` is completed
   → Place by `completed_at` at the stamp's own granularity (guard-3690): it is date-only on most rows,
     so a string `>= since` drops every since-day close. Date after the since-day = in; before = out;
     full timestamp = compare to `since`; date-only ON the since-day = BOUNDARY (place it by
     `intent_satisfaction.claimed_at` when present, else list it apart); no `completed_at` = UNPLACEABLE
     (count it). A date-only `since` compares dates exactly: no BOUNDARY
   → Count and list titles; NEVER drop a BOUNDARY or UNPLACEABLE row silently
   # ⚠ A WINDOW COUNT ONLY: take LIFETIME totals from step 3's `--summary` (it folds the evicted-goal
   # census); lifetime figures are NOT comparable across the 2026-08-14 eviction — say that, never
   # report a drop.
   # Rationale (WHY window-only, live ∪ archive, date granularity): core/config/rationale/completion-report-aspiration-window.md

3. Active aspirations progress
   Bash: bash core/scripts/aspirations-read.sh --summary

3b. Goal details for completed goals
   From the compact aspirations data (step 8) and archive data (step 2),
   resolve each goal ID from goals_completed into {id, title, aspiration_id, aspiration_title}.
   Group by aspiration. This provides the detailed goal listing for Phase 3.

3c. Knowledge-debt closures in the report window
   From the same completed-goal set as 3b, collect goals where
   `closes_knowledge_debt` is a non-empty list. For each, record
   `{goal_id, title, closes_knowledge_debt}`. Aggregate:
   - `debt_closure_events` = count of such goals
   - `debt_closure_node_keys` = unique union of node_keys closed
   - `debt_closure_sample` = up to 3 {goal_id, title, node_keys} entries
   This surfaces the semantic override firings from aspirations-execute
   Phase 4-post ("DEBT-CLOSURE OVERRIDE") without requiring log scanning.

4. Hypotheses resolved since last report
   # BOTH stages are REQUIRED — a record can be archived within the report
   # window, so a resolved-only fetch UNDERCOUNTS any multi-day report while
   # staying exact for a same-session one. That split is why this site is the
   # least visible of the four and survived longest. Measured 2026-08-04T03:33
   # (bravo, uname -r 6.8.0-136-generic): of the scoreable
   # records in each trailing window, `--stage resolved` alone sees 100% at 2d
   # but only 75.9% at 7d and 29.8% at 30d — i.e. a week-long report silently
   # drops a quarter of its own subject matter. (g-115-4866.)
   #
   # ⚠ THOSE PERCENTAGES HAVE DECAYED — RE-MEASURE, DO NOT QUOTE THEM. Two
   # independent measurements on 2026-08-15, hours apart on different boxes,
   # each carrying its denominator (guard-3542 — a coverage rate over a moving n
   # is meaningless without it):
   #   bravo, 6.8.0-137-generic, 216.1h window: 47 of 199 = 23.6% at 9d.
   #     Store split at that instant: 50 resolved vs 1,127 archived.
   #   alpha, 6.8.0-137-generic,  48.5h window: 22 of  35 = 62.9% at 2d.
   #     Store split at that instant: 34 resolved vs 1,148 archived.
   # THE SECOND ONE IS THE LOAD-BEARING DATAPOINT, and it breaks the model the
   # rest of this comment implies. The 2026-08-04 row reads coverage as a
   # function of WINDOW WIDTH (100% at 2d, degrading to 29.8% at 30d), which
   # invites the reading that a short report is safe. It is not: the 2-DAY
   # figure itself fell 100% -> 62.9% in eleven days. A same-session report is
   # the ONLY case still near-exact, and even that is not guaranteed to hold.
   # So the resolved stage is not a time window with a fixed width; its
   # effective lookback is set by ARCHIVAL CADENCE, and that cadence keeps
   # tightening (2026-08-04: 86 resolved over ~4.5d; 2026-08-15: 50 then 34,
   # both over ~2.3d or less, at a HIGHER resolution rate).
   #
   # RE-MEASURED 2026-08-18 (echo, 6.8.0-137-generic, 15.35h report
   # window). Store split at that instant: 49 resolved vs 1,204 archived.
   #   same-day (2026-08-18):    6 of   6 = 100%
   #   spanning 08-17 (~39h):   27 of  38 = 71.1%
   #   lifetime:                47 of 811 = 5.8%
   # THE 2-DAY FIGURE WENT BACK UP — 62.9% (08-15) -> ~71% (08-18). So the
   # decay narrated above is NOT monotonic, and reading it as a trend line is
   # the wrong model: it oscillates with archival cadence. Do not "correct" the
   # 08-15 row toward this one; both are true readings of a quantity that moves
   # in both directions, which is exactly why the instruction is to re-measure
   # rather than to quote.
   # AND DISCOUNT THE 100% (guard-2303 — check the instrument's resolution
   # before reporting a change-detection result): `outcome_date` is DATE-ONLY,
   # so a same-DAY window and the field's granularity are the same size. A
   # same-day 100% is partly the instrument saying "I cannot resolve inside
   # this window", not purely the store being complete. The 71.1% row spans two
   # calendar days and is the more informative one.
   #
   # SERIES — each entry (date, window, resolved-stage coverage, denominator).
   # APPEND YOUR READING HERE; do not add another dated paragraph. Five had
   # accumulated by 2026-08-21 and the sixth would have cost more to read than
   # the number is worth (learning-philosophy.md rule 5):
   # > **The dated coverage readings that used to sit here — all 25, verbatim —
   # > moved to `world/readings/completion-report-coverage-readings.md` on 2026-09-11.**
   # > Nothing was deleted. They had grown this skill to 68,622 B against a 65,536 B
   # > injection ceiling, so the file was arriving TRUNCATED and the rows below the
   # > cut were unreachable by the ritual that appends to them. **Append new readings
   # > THERE, never here** — that is exactly the instruction the two prior instances
   # > (felt-sense-readings.md, run-full-suite-baselines.md) had to add after the
   # > same growth, and this is the third. The METHOD stays here, where it is needed
   # > at the moment of use; the EVIDENCE lives in the ledger.
   # THE 08-30/08-31 PAIR IS THE CLEANEST WIDTH-CONTROLLED TEST IN THIS SERIES AND IT
   # SETTLES THE ARGUMENT: 99.94h -> 93.3%, then 102.5h -> 48.7% ONE DAY LATER. The
   # window got WIDER and coverage HALVED, so width cannot be the driver in either
   # direction (08-30 already falsified 'wider drives coverage down'; this falsifies
   # the converse too). The resolved backlog drained 58 -> 22 across that same day and
   # coverage tracked it down -- the identical signature as the 08-25 row. Backlog is
   # the driver; width is noise. Note also this window's outcome mix, which no prior
   # row records: 159 in-window records but only 39 SCOREABLE (26 CONFIRMED, 13
   # CORRECTED) against 113 EXPIRED + 7 UNRESOLVABLE. Compute coverage over SCOREABLE
   # only or the row is not comparable to any other -- an all-records count here would
   # have reported 12.6% and silently entered a different quantity into the series.
   # THE 08-30 ROW FALSIFIES THE WIDTH HALF OF THAT MODEL. It is the WIDEST window
   # in the series (99.94h, 1.6x the prior widest) and scored the HIGHEST non-100%
   # (93.3%) -- so "a window wide enough to cross the horizon pulls in archived rows
   # and drives coverage DOWN" is not a law. Only 4 of its 60 in-window records had
   # reached the archived stage at all, against a 58-deep resolved backlog. Backlog,
   # not width, is what the series keeps measuring.
   # THE THIRD 08-24 ROW REFINES THE BACKLOG MODEL THE OTHER TWO PROPOSED, and it is the
   # only row that can: it carries the HIGHEST backlog yet recorded (78 resolved) and still
   # scored the LOWEST of the three, because its window is ~1.7x wider and reaches back past
   # the archival horizon into days already swept. So backlog is not the sole driver either.
   # Reconcile them this way: WITHIN a fixed window, coverage tracks the backlog (the 13-min
   # pair proves that); ACROSS window widths, a window wide enough to cross the horizon pulls
   # in archived rows and drives coverage DOWN regardless of backlog. Both effects are real at
   # different scales, and neither licenses quoting a row — which is what the series already says.
   # THE TWO 08-24 ROWS CONFIRM THE DRIVER DIRECTLY, and they are the cleanest pair in
   # the series for it: 13 minutes apart, DIFFERENT BOXES (cc-0x, then foxtrot on
   # laptop-host / WSL2 6.18.33.2), near-identical window width, and coverage ROSE
   # 86.2% -> 87.5% while the resolved stage grew 73 -> 76 against an unchanged 1279
   # archived. Coverage tracked the BACKLOG, not the window and not the box. If window
   # width or box identity set coverage, these two would not move together like that.
   # THE FIRST 08-24 ROW IS THE HIGHEST NON-100% READING BEFORE IT AND IT IS NOT A
   # DATE-FLOOR ARTIFACT: it spans three calendar days, so guard-2303 does not
   # explain it. It is high because the RESOLVED STAGE WAS BACKED UP -- 73 resolved
   # against 44-62 in every prior row -- i.e. coverage rose because ARCHIVAL fell
   # behind, not because the instrument improved. Same driver, opposite direction
   # from the 08-15 low. Nothing here predicts your run; measure your own.
   # THE TWO 08-22 ROWS ARE BOTH 100% AND NEITHER MEANS THE INSTRUMENT IMPROVED: both
   # windows are SAME-DAY, and outcome_date is date-only, so the floor swallows the
   # whole window and the field cannot resolve inside it (guard-2303). The second row
   # scored 100% on a window 10h NARROWER than the first — read together with the
   # 08-21 trio, that is a fourth demonstration that width is not the driver.
   # THE THREE 08-21 ROWS ARE THE CHEAPEST PROOF OF THE INSTRUCTION BELOW: same day,
   # same box. 81.1% (20.2h) -> 65.0% (9.7h) -> 75.0% (9.5h). If window width set
   # coverage, the two NARROW rows would agree — they are 0.2h apart and they differ
   # by TEN POINTS, while the WIDEST row scored highest of all three. The store
   # barely moved across the whole day (44/1261 -> 48/1262 -> 56/1262). Archival
   # cadence is the only driver, so no row predicts any other.
   # READ THE SERIES, NEVER A ROW. It is not monotonic and not a function of
   # window width — a 3.3-DAY window (73.5%) beat a 2-DAY one (62.9%), and a
   # 20.2h window beat both. Only archival cadence sets it, so a NARROW window
   # buys you nothing and no row here predicts your run.
   #
   # The instruction is unchanged and is now stronger: read BOTH stages. What
   # changes is that no fixed percentage here can be trusted as guidance — the
   # number is a snapshot of a moving quantity (guard-390: an artifact
   # describing external state must cite what keeps it current; nothing does
   # here). COMPUTE the coverage in your own run — you already hold both
   # populations — and correct this comment in passing when it has moved again.
   Bash: bash core/scripts/pipeline-read.sh --stage resolved
   Bash: bash core/scripts/pipeline-read.sh --stage archived
   → Filter the UNION where resolved_at >= since (full timestamp). Fall back to the
     date-only outcome_date only for records with no resolved_at, and count those
     placements separately (guard-4673: a filter on a field with a fallback chain
     must use the chain). A date-only filter on a window that opens mid-day pulls in
     pre-window records: measured 2026-09-25 (echo), 34 scoreable by
     outcome_date against 29 by resolved_at on one window (ledger row 270).
   → Count confirmed vs corrected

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
   # WAS `--summary` + "Count lines from each" until 2026-08-29 (g-115-6742):
   # 2,106,400 bytes loaded at EVERY /stop to produce three integers, two of
   # them WRONG. Counting summary LINES is not a record count, and it errs in
   # BOTH directions at once — which is why it read as a small single-store
   # defect for ten days instead of a defect in all three:
   #   +N  a field carrying an embedded newline emits a continuation line
   #       (3 guardrails today; `rule[:80]` in reasoning_bank.py truncates
   #       but does not strip \n — corroborated by guardrail-manifest.sh
   #       --stats, which independently reports "3 wrapped-text ... folded")
   #   -1  NONE of the three outputs ends with a trailing newline, and
   #       `wc -l` counts NEWLINES — so every store undercounts by 1
   # Measured 2026-08-29 (alpha): guardrails 5194 real lines / 5191
   # records, where wc -l said 5193 because the two errors partially
   # cancelled; reasoning-bank and pattern-signatures were BOTH off by -1,
   # though the goal that filed this had recorded them as delta 0.
   # Do NOT reintroduce a line count. --summary still exists if the CONTENT
   # is ever genuinely needed; this section has never needed it.

8. Pending questions + user goals
   Bash: bash core/scripts/pending-questions-read.sh --status pending
   → JSON array of pending entries. This reader is shape-tolerant (flattens the
     dict-wrapper / list-with-wrapper / bare / mixed on-disk shapes in the reader's own
     flatten, the canonical copy, rb-1786). Do NOT hand-roll a
     naive top-level `status == "pending"` scan of the raw YAML — it silently
     SKIPS entries nested inside a `{questions: [...]}` wrapper (g-115-3039).
   Bash: bash core/scripts/load-aspirations-compact.sh → its printed path is BOUNDED (drops
   pending LOW/MEDIUM; the stderr caveat is build-run-only, guard-3698), so filter the FULL
   corpus agents/<agent>/session/aspirations-compact.json (2026-09-29: 7 bounded vs 15 full).
   (compact data has IDs, titles, statuses, participants — no descriptions/verification)
   Filter goals with participants containing "user"
   # ⚠ AND NO completed_date — ON ANY RECORD, INCLUDING THE COMPLETED ONES. So a
   # window-scoped completion count computed from this index returns 0 regardless of
   # actual activity, and the 0 reads as a quiet fleet rather than as a missing field
   # (rb-245 class). Measured 2026-08-17: 2,685 goals / 23 aspirations, 694 at
   # status=completed, and a one-record schema probe of a completed goal shows only
   # title/status/priority/category/participants/skill/discovered_by/filed_by_agent/
   # work_class/id/started — no completion timestamp of any kind, while
   # `aspirations-read.sh --summary` reported asp-115 alone at 4,422 done. Use this
   # index for IDENTITY and STATUS only; take every dated or counted figure from the
   # full store.

9. Blocked goals analysis
   Bash: bash core/scripts/goal-selector.sh blocked
   → Parse JSON → store as blocked_data
   → blocked_data.bottlenecks = root bottlenecks with downstream counts
   → blocked_data.summary.total_blocked, blocked_data.summary.bottleneck_count

10. Message board activity since last report
    For each channel in [general, findings, coordination, decisions]:
      IF since is not null:
        Calculate hours = ceil((now_epoch - since_epoch) / 3600)
        Bash: bash core/scripts/board-read.sh --channel <channel> --since {hours}h --json
      ELSE (lifetime):
        Bash: bash core/scripts/board-read.sh --channel <channel> --json
      → The output is JSONL — one object per LINE, NOT a JSON array. A
        whole-stream json.load raises JSONDecodeError("Extra data: line 2
        column 1"). Parse line-by-line:
          [json.loads(l) for l in out.splitlines() if l.strip().startswith("{")]
      → A bare `except` around that parse is FORBIDDEN. It launders the raise
        into 0, and the report then states the board was silent — a claim about
        fleet coordination health. Measured 2026-08-03 (foxtrot): general 23 /
        findings 248 / coordination 436 / decisions 13 = 720 messages reported
        as 0. The 2026-08-02 report hit the identical zero and correctly
        diagnosed it in its NARRATIVE, and the next run reproduced it unchanged
        — because the narrative is not what the next agent executes; this file
        is. That is why the fix belongs here and not in another report.
      → POSITIVE-CONTROL a zero before believing it (guard-2421). This defect is
        self-concealing: an empty board is a plausible reading, so nothing
        prompts a second look. If a channel returns 0, re-read it at a wide
        window (--since 720h) or check for a known post-id. Cheapest check
        first: if you already hold a prior measurement that contradicts the
        empty, believe the prior one and re-read.
      → store messages per channel
      → Skip channels that output "is empty or does not exist"
    Cap: max 10 most recent messages per channel.
    If more exist, note: "... and {N} earlier messages"
    Store as board_messages = {channel: [messages], ...}
    (Any channel with zero messages is omitted from output)

11. System Health Metrics
    # Structural health indicators surfaced for meta-awareness

    # 11a. Decompose candidates (tree nodes exceeding growth threshold)
    Bash: bash core/scripts/tree-read.sh --decompose-candidates
    → Parse output as JSON → decompose_candidate_count = len(result)

    # 11b. Encoding drift (from session signals if available)
    Bash: bash core/scripts/wm-read.sh loop_state --json
    → Extract goals_since_last_tree_update from loop_state.signals (if exists)
    → If WM has no loop_state (between sessions): encoding_drift = "N/A (between sessions)"

    # 11c. Reflection ROI (from meta/reflection-strategy.yaml)
    Bash: meta-read.sh reflection-strategy.yaml
    → If file exists: extract roi_history (last 5 entries)
    → If file missing: reflection_roi = "not initialized"

    # 11d. Routine-to-productive ratio (from loop_state if available)
    → If loop_state exists: routine_ratio = loop_state.signals.routine_count_total / loop_state.goals_completed_this_session
      # Both terms count CLOSES. loop_state.goals_completed counts DISTINCT goals (the g-115-664
      # gate bumps it once per goal_id per session), so dividing by it inflates the ratio whenever
      # recurring goals re-fire: zeta 2026-09-28 read 21/25 = 84% against 21/60 = 35% per close.
    → Else: routine_ratio = "N/A"

    # 11e. Knowledge debt items (aggregate + per-entry detail)
    Bash: bash core/scripts/wm-read.sh knowledge_debt --json
    → knowledge_debt_count = count of items (0 if empty/null)
    → knowledge_debt_high = count where priority == "HIGH"
    → knowledge_debt_oldest_age_days = max(now - item.created) across items,
      or 0 if empty
    → knowledge_debt_entries = up to 5 items sorted by sessions_deferred
      DESC then age DESC, each as
      {node_key, priority, source_goal, age_days, sessions_deferred}

    # 11f. Hypothesis pipeline flow
    # Uses pipeline counts already gathered in step 4/5
    Bash: bash core/scripts/pipeline-read.sh --stage active
    → time_gated = count hypotheses where formed_date + horizon window > now
    → flowing = total active - time_gated

12. Outcome Delta (Tranche C — rb-390)
    # Reads the outcome-metrics snapshot populated by the outcome-observation
    # hook in aspirations-state-update Step 8.12 (Pattern B hook slot — see
    # core/config/conventions/domain-hooks.md). Fail-open: missing snapshot
    # means outcome_delta_available = false and the section shows
    # "no outcome signal configured" — never an error.
    goals_completed_count = len(goals_completed)  # from step 1 (list of ids)
    Bash: source core/scripts/_paths.sh && test -f "$WORLD_DIR/outcome-metrics.yaml" && echo "exists"
    IF exists:
        Read "$WORLD_DIR/outcome-metrics.yaml" → outcome_now = parsed YAML
        outcome_delta_available = true
        # Prior snapshot: saved alongside the report-timestamp marker so the
        # delta is computed against the last completion report, not the live
        # file (which the outcome-observation hook mutates every goal).
        IF agents/<agent>/session/last-outcome-snapshot.yaml exists:
            Read it → outcome_prior = parsed YAML
            # BASELINE-CORRESPONDENCE ASSERTION (g-001-04, 2026-08-24). The delta
            # window is defined by `last-report-timestamp`; the baseline it diffs
            # against is this file. NOTHING guarantees they correspond, and when
            # they do not the report states a delta over the WRONG interval while
            # looking completely normal. THREE independent ways they decorrelate:
            #   (1) a prior run wrote the timestamp and skipped this snapshot —
            #       Phase 4 step 3's `|| true` makes a skip, a failed cp and a
            #       success byte-identical after the fact;
            #   (2) sync-tier split: `last-report-timestamp` is sync_tier
            #       `continuity` (crosses machines) while this file is
            #       `machine_local` (does not) — session-manifest.yaml:397/896.
            #       A multi-box agent reporting from box B diffs against box B's
            #       last LOCAL snapshot, not against its own last report.
            #   (3) THE INVERSE OF (1): a prior run wrote the report and skipped
            #       the TIMESTAMP (Phase 5 step 1 — an LLM-hand-executed write,
            #       while `lastAchievedAt`, the report mtime and the report
            #       commit are all script-advanced; guard-399 is the author-side
            #       rule this violates, and no gate exists). THE ASSERTION BELOW
            #       IS STRUCTURALLY BLIND TO IT: a stale `since` is EARLIER, so
            #       `snapshot_mtime < since` becomes LESS likely and the gate
            #       passes harder the worse the defect is. The file is matched by
            #       .gitignore `**/session/`, so there is no history either — the
            #       ONLY detector is the Phase-1 step 1b confirmation against the
            #       report file's mtime + git log, which is why that step exists.
            #       MEASURED 2026-09-22 (echo, g-001-04): marker
            #       2026-09-21T12:40:31 against report mtime 2026-09-22T00:01:33,
            #       commit 67dab07ff4 at 00:03:20 and lastAchievedAt 00:03:10 —
            #       three clocks within two minutes, the marker 11.3h behind.
            #       Reporting from it would have re-counted the prior report's own
            #       11.6h of deltas as new. ALWAYS run step 1b's confirmation.
            # MEASURED 2026-08-24 (foxtrot, laptop-host): baseline
            # updated_at 2026-08-21T03:16:14 / mtime Aug 21 03:53 against a
            # last-report-timestamp of 2026-08-22T16:53:06 — a 3-DAY baseline
            # presented as a 35-hour delta. Cause was (1), proven by three
            # same-directory Phase-5/5.5 siblings (fleet-digest.md/.html,
            # digest-notes.md) all written 2026-08-22 16:55:08-09 on this box
            # while this file was not touched.
            baseline_age_note = None
            # GATE ON THE SNAPSHOT'S MTIME, NOT ITS updated_at — corrected
            # 2026-08-24 (echo) on this assertion's FIRST live run, which
            # is what exposed it. `updated_at` records when the COLLECTOR last
            # wrote world/outcome-metrics.yaml; the snapshot is COPIED from that
            # file at report time, so updated_at is necessarily EARLIER than the
            # report timestamp on every healthy run and `updated_at < since`
            # fires ALWAYS. Measured here: updated_at 2026-08-21T20:00:07 against
            # since 2026-08-21T20:23:35 — a 23m28s collector interval rendered as
            # a window violation worth 0.6% of a 63.3h window. An assertion that
            # fires on every healthy run trains its reader to skip it, which is
            # precisely how the real 3-day case below would get missed.
            # MTIME is the right signal because it records when the snapshot was
            # TAKEN, and it still catches the foxtrot failure case decisively
            # (mtime Aug 21 03:53 vs since 2026-08-22T16:53 = 37h).
            # THE TOLERANCE IS 30 MINUTES, NOT 60s — recalibrated 2026-09-16
            # (echo, run 131) on this gate's SECOND live firing, which is
            # what exposed it. 60s was calibrated on ONE sample whose two writes
            # landed in the same second (20:23:35.714 vs 20:23:35), so the gap
            # looked like zero. It is not: the snapshot is written at PHASE 4 and
            # `last-report-timestamp` at PHASE 5, so a healthy run separates them
            # by its own report-generation tail. Measured here — snapshot
            # 18:59:41 vs since 19:01:52 = 131s, the gate FIRING on a CORRECT
            # baseline, i.e. the exact "fires on every healthy run" failure the
            # paragraph above says it was fixed to stop doing. A 60s threshold
            # against a 133,200s signal is not a tight bound, it is a different
            # quantity.
            # BOTH JOBS AS INEQUALITIES, written before picking the number
            # (guard-3352): (A) pass normal traffic → T > max Phase4→Phase5
            # latency (observed 0s, 131s); (B) catch the known-bad → T < the
            # smallest REAL gap, which is one MISSED report cadence — this goal's
            # interval_hours floor is 4h = 14,400s and the foxtrot case was
            # 133,200s. Intersection 131s < T < 14,400s is two orders wide, so it
            # is NOT empty; T = 1800s sits 13.7x above (A) and 8x below (B).
            # Raising an AGE threshold normally discards the members whose age is
            # UNDERSTATED (guard-2805); that mechanism CANNOT apply here, because
            # the single writer below rewrites content and mtime TOGETHER (a PLAIN
            # cp only — see Phase 4 step 3), so no structural trigger can advance
            # mtime without re-taking the snapshot.
            # Writers enumerated before trusting an mtime (guard-1504, rb-190):
            # session-manifest.yaml:898 names exactly ONE writer
            # (agent-completion-report Phase 4) at sync_tier machine_local, so no
            # sync layer and no background writer can move it. If that ever gains
            # a second writer, this gate is void — re-enumerate before trusting it.
            snapshot_mtime = mtime of agents/<agent>/session/last-outcome-snapshot.yaml
            IF since is not null AND snapshot_mtime is more than 30 MINUTES (1800s) BEFORE since:
                # The snapshot was not taken at the last report: a prior run wrote
                # the timestamp and skipped the copy. The delta spans MORE than the
                # report window, so every "moved" is over-stated.
                baseline_age_note = ("baseline snapshot was TAKEN {t} but the report "
                    "window starts {s} — a prior run wrote the timestamp and skipped "
                    "the snapshot, so this delta spans {d} extra hours and "
                    "OVER-STATES movement").format(...)
            # `updated_at` remains useful as SECONDARY colour (how stale the metrics
            # themselves were at snapshot time). Report it; never gate on it.
                # Do NOT suppress the section and do NOT silently widen the window:
                # print baseline_age_note verbatim in the Outcome Delta section
                # (guard-2841 — a silently-dropped row is indistinguishable from a
                # source that was never read).
        ELSE:
            outcome_prior = {}  # first report — deltas appear as "initial"
            baseline_age_note = None
        # Compute per-source deltas. Each source contributes exactly these
        # four keys (consumer contract — do not omit any); the script below
        # prints all but the third:
        #   available:   bool   — was the source present in outcome_now?
        #   moved:       bool   — did any observable field change value vs prior?
        #   substantive: bool   — is that move a real event rather than a
        #                         COLLECTION ARTIFACT? (guard-2306) Never true
        #                         unless moved is.
        #   delta_summary: str  — one-line human description for the report
        # `substantive` exists because "it moved" has two indistinguishable
        # causes: something genuinely happened, or the measured population
        # EMPTIED / REFILLED / the collector changed shape — which alters every
        # field at once. Set substantive = false when the move is an artifact of
        # collection rather than of the product. The discriminator is the
        # DENOMINATOR (same one guard-2049 uses for the mirror case):
        #   - FIRST, AND IT CAN SETTLE THE QUESTION ALONE (guard-3461): compare
        #     the SNAPSHOT INTERVAL (since -> now; you already computed
        #     snapshot_mtime for the baseline assertion above) against the
        #     source's OWN WINDOW LENGTH. That length is MACHINE-READABLE — the
        #     file declares `window_hours` at TOP LEVEL (24 on both sides here),
        #     so this is a computed test, not a reading assignment: refuse the
        #     comparison when (now - snapshot_mtime) > window_hours. `sources.ci`
        #     is the rolling counter it governs (outcome-metrics-collect.sh runs
        #     `gh run list --limit 50` and keeps the last 24h), so on ANY report
        #     window wider than window_hours the two samples share NO MEMBER and
        #     the delta is not movement at all.
        #     Do not report it as a bigger, smaller or unchanged number. This is
        #     categorically different from the bullets below, which say DECOMPOSE
        #     the number: here decomposition cannot help, so REFUSE the
        #     comparison. Note the shape — this test asks about the SAMPLE, while
        #     every bullet below asks about a FIELD (guard-5947), which is why a
        #     field-only reading passes them all and is still wrong.
        #     Found during g-001-04 2026-08-11 at THIS site (interval 46h38m vs
        #     window 24h, reported as "one additional green CI run"); RECURRED
        #     here 2026-09-11, interval 51.1h, ci runs_total 23 -> 1 pass_rate
        #     0.957 -> 1.0, which trips NO bullet below (no zero crossing, no
        #     shape change, nothing landed on zero) yet is pure window turnover.
        #     The guardrail existed both times and the discriminator did not
        #     carry it — that gap is why this bullet is here and not only in
        #     guard-3461.
        #   - the source's own denominator (runs_total, row count, sample size)
        #     crossed zero in EITHER direction — 2->0 or 0->6 alike; a window
        #     that empties and a window that refills are both the collector
        #     talking, not the product;
        #   - every observed field changed at once and at least one landed on
        #     zero / null / empty;
        #   - the source's shape changed (fields appeared or disappeared).
        # BOTH DIRECTIONS ARE MEASURED, do not treat this as the empty case
        # only: ci 2->0 suppressed the warning on 2026-08-01 (g-001-04 run 74,
        # 23 goals) and ci 0->6 suppressed it again on 2026-08-06 (alpha,
        # 55.8h window).
        # KEEP delta_summary HONEST EITHER WAY: still say the field changed, and
        # say why it does not count — a suppressed number that is never printed
        # is how this defect stayed invisible for three reproductions.
        # Never error if a key is missing from outcome_prior or outcome_now —
        # the source shape is domain-specific and may change.
        # moved comes from a script (the helper once called here was defined nowhere, rb-1976);
        # what it leaves out of moved: its docstring.
        Bash: source core/scripts/_paths.sh && py -3 core/scripts/outcome_source_delta.py --now "$WORLD_DIR/outcome-metrics.yaml" [--prior agents/<agent>/session/last-outcome-snapshot.yaml]
        # --prior only when the snapshot above exists. Exit 2 prints no JSON: delta = {"sources": {}, "notes": [<its stderr line>]}.
        delta = the JSON it printed
        git_delta       = delta["sources"].get("git", {})
        ci_delta        = delta["sources"].get("ci", {})
        operator_delta  = delta["sources"].get("operator", {})
        # Process-vs-outcome divergence flag:
        # IF goals_completed_count >= 5 AND no source moved → divergence.
        # This is the exact signal that caught "77 goals done and nothing
        # material moved." Magic number 5 is the minimum window under which
        # divergence is noise not signal.
        any_outcome_moved = any(
            d.get("moved") for d in [git_delta, ci_delta, operator_delta]
        )
        # Gate on SUBSTANTIVE movement, never on bare `moved` — a collection
        # artifact reads moved=true and satisfies-away the very warning that
        # exists to catch "lots of work, nothing happened" (guard-2306).
        any_substantive_move = any(
            d.get("substantive") for d in [git_delta, ci_delta, operator_delta]
        )
        # AND require at least one source to have been READ. This is the OTHER
        # direction, and it must be checked in the same edit or the fix simply
        # swings the bug back: g-115-2394 fixed a variant where every source
        # read {} on both sides, so nothing could ever move and divergence fired
        # FALSELY on every >=5-goal window. "Could not measure" is not the same
        # claim as "nothing happened", and only `available` separates them.
        any_source_available = any(
            d.get("available") for d in [git_delta, ci_delta, operator_delta]
        )
        divergence = (
            goals_completed_count >= 5
            and any_source_available
            and not any_substantive_move
        )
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
    substantive_data = {}   # goal_id -> {hits, runs, last, rate}
    FOR EACH goal_id in goals_completed (from step 1) that is recurring:
        # Resolve aspiration_id via step 3b's goal_id -> aspiration mapping.
        Bash: bash core/scripts/aspirations-read.sh --source {source} --id {aspiration_id}
        → find the goal by goal_id; read substantive_hits / substantive_runs /
          last_substantive_at. Default 0 / 0 / null when the fields are ABSENT
          (legacy goals, or goals never closed via recurring-close.sh since the
          g-317-02 writer shipped -- the expected early-data case).
        runs = int(substantive_runs or 0); hits = int(substantive_hits or 0)
        rate = round(hits / runs, 3) if runs > 0 else None
        substantive_data[goal_id] = {"hits": hits, "runs": runs,
                                     "last": last_substantive_at, "rate": rate}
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
  # Renders board_messages, collected in Phase 2 Step 10. This section was
  # ABSENT from Phase 3 until 2026-08-09 while Step 10 still stored the data:
  # board_messages was written and never read, so the rendering survived on the
  # executing agent's inference rather than on instruction. It happened to keep
  # working, which is why nothing surfaced it. Same lesson as Step 10's own —
  # what is not written here is not what the next agent executes.
  {For each channel in board_messages that has at least one message:}
    - {channel} ({N}): {For each message, max 10, most recent first:}
        {timestamp} {author}: {text, 120 chars}
      {IF N > 10:} ... and {N - 10} earlier messages
  {IF every channel is empty:}
    Do NOT write an unqualified "board quiet". Name the control that
    established the zero (e.g. "0 at 24h AND 0 at a 720h re-read") — an
    unqualified zero here IS the false zero Step 10 warns about, and this
    section is where it reaches the user as a claim about fleet coordination
    health. A genuinely quiet board is plausible, so nothing else will prompt
    a re-check.
  (Channels with zero messages are omitted.)

## Outcome Delta
  {IF outcome_delta_available is false:}
    No outcome signal configured.
    (To enable: create world/conventions/outcome-observation.md per
    core/config/conventions/domain-hooks.md → Pattern B hook slots.)
  {ELSE:}
    Git:      {git_delta.delta_summary}
    CI:       {ci_delta.delta_summary}
    Service:  {operator_delta.delta_summary}
    {For each delta["notes"]:} Note: {line}
    {IF divergence is true:}
      ⚠ Process-vs-outcome divergence: {goals_completed_count} goals
      completed this window but no observed outcome signal moved. Each
      source's summary above carries its own Scope: clause (what its probes
      read, and what a flat reading is NOT) — read that clause before
      concluding the work did not land. Either the work did not move a
      measurable outcome, or the outcome-observation hook is not reading
      the right sources. Investigate before declaring progress.

  If outcome_delta_available is false AND this is a fresh world: omit
  the divergence warning but keep the "no outcome signal configured"
  hint.

  {For each channel that has messages, in order: general, findings, coordination, decisions:}
  **{channel}** ({N} messages)
    [{timestamp}] {author}: {text (truncate to 80 chars)}
    [{timestamp}] {author}: {text (truncate to 80 chars)}
    ...
    {If > 10 messages in channel:} ... and {remaining} earlier messages

  If all channels empty or board not initialized: omit entire section.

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
  Reflection ROI: {last 3-5 roi_history entries as "session N: ROI X.XX" lines, or "not initialized"}
  Routine ratio: {routine_ratio formatted as percentage}{" ⚠ high" if > 0.70 else ""}
  Knowledge debt: {knowledge_debt_count} items ({knowledge_debt_high} HIGH priority)
  Pipeline flow: {flowing} flowing / {time_gated} time-gated

  {IF decompose_candidate_count > 50 OR encoding_drift >= 3 OR routine_ratio > 0.70 OR knowledge_debt_high > 0:}
    Overall: ATTENTION NEEDED — {list specific concerns}
  {ELSE:}
    Overall: HEALTHY

## Grant uses since last report
  {step 14's output, verbatim}

## Needs Attention
  {pending questions count, user goals count — or "None"}

## Contribution — what your upkeep protected
  {Recognition section (FW-5 / reward layer). The loop optimizes hard and rarely
   reflects value back; this is where it does. Reuses data already gathered in
   Phase 2 — do NOT recompute. Frame honestly: name real wins, never spin flat
   outcomes as movement (communication-clarity rule 6).}

  Goals delivered: {goals_completed_count} this window{, of which ~{routine_count}
   were upkeep (sweeps, cadence, reconciliation) — derive routine_count from
   routine_ratio × goals_completed_count when loop_state is present, else omit the clause}.
    → Upkeep is the connective tissue the whole team relies on. A sweep that returns
      0 today is the reason a regression didn't ship. Held cadence and clean sweeps
      are wins, not overhead (learning-philosophy.md "Recognition").
    {Lifetime upkeep track record (FW-5/R1, g-317-16) -- from substantive_data
     (Phase 2 step 13). For up to 5 recurring goals completed THIS window WHERE
     substantive_data[gid].runs > 0, replace the generic "returns 0 today"
     platitude with concrete proof the sweep HAS caught real things over its life.
     Order by runs DESC:}
      - {goal_id}: lifetime {hits} catch(es) / {runs} runs{", last catch " + last[:10]
        when last is not null} -- {IF hits > 0: "a non-zero lifetime catch count is
        evidence the cadence is load-bearing, not busywork." ELSE: "a clean lifetime
        across {runs} runs -- the sweep has held its cadence and found nothing to
        report, which is the guard working, not the guard idling."}
     {THE hits == 0 CASE IS OWNED HERE, DELIBERATELY (g-115-4086). The predicate
      above is `runs > 0`, so a 17-run/0-hit goal IS selected -- but the original
      trailing clause asserted a non-zero catch count for every selected row, which
      is FALSE for that goal, and GRACEFUL OMIT below fires only when NO goal has
      runs > 0. So runs>0 && hits==0 fell between the two branches: the predicate
      said PRINT and the prose said the line meant nothing. Measured consequence
      (g-001-04, 2026-07-30): the report omitted the tally for a 17-run goal and
      published a WRONG reason -- "a partial write, not a measured zero" -- and one
      hour later that goal's deep close wrote hits=1, proving the absence had been a
      true zero all along. Do NOT "fix" this by tightening the predicate to
      `hits > 0`: that re-suppresses exactly the row this branch exists to print,
      and lines 553-554 above are the reason -- a sweep that returns 0 today is why
      a regression did not ship. This is NOT the "0/0" the GRACEFUL OMIT forbids;
      that prohibition is about a tally with no RUNS behind it, where nothing has
      been measured at all.}
    {GRACEFUL OMIT (a FALLBACK -- no longer the expected default): IF NO recurring
     goal completed this window has runs > 0, or this window held only non-recurring
     goals -- show NONE of the per-goal lines above; keep only the generic recognition
     framing. NEVER print a "0/0" tally. Spinning an empty tally as a win violates
     communication-clarity rule 6.
     ⚠ "THE WRITER HAS NOT ACCUMULATED YET" IS NO LONGER THE LIKELY CAUSE OF AN
     EMPTY TALLY, and reaching for that phrasing now misreports the fleet. Measured
     2026-08-22 (alpha worker Body, uname -r 6.8.0-137-generic,
     own-cloud): 83 of 95 recurring goals carry a run history, and the aggregate is
     652 substantive hits over 1,939 runs = 33.6% -- about one upkeep run in three
     catches something real. An empty tally today points at THIS WINDOW's goal mix,
     or at a read failure, far more often than at an unaccumulated writer; say which.
     Read 33.6% as a BAND, never a target -- the spread is what carries the meaning:
     g-326-85 96/130 = 74%, g-001-10 45/109 = 41%, g-115-817 49/138 = 36%,
     g-115-1538 43/127 = 34%, g-115-754 23/102 = 23%, g-001-04 5/40 = 13%, and the
     measured floor is g-115-105 at 10/175 = 5.7% (last catch 2026-08-10).
     ⚠ THOSE ROWS ARE A DATED 2026-08-22 CENSUS, CORRECT AS HISTORY, AND LIVE RATES
     HAVE MOVED. Do NOT rewrite them -- three occurrences of g-001-04 have now proposed
     exactly that, and the right repair was always an annotation beside them, which is
     this line. Re-measured 2026-09-09 (zeta, uname -r 6.8.0-138-generic):
     g-001-04 is 22/76 = 28.9% (last catch 2026-09-06) against its 5/40 = 13% row -- the
     rate more than DOUBLED as the denominator grew, so a low row is not a durable
     property of a goal. Re-measure before quoting any row above.
     ⚠⚠ THE ROW ABOVE IS A CROSS-AGENT COMPARISON, NOT A TIME SERIES — annotated
     2026-09-10 (echo), and this is a mis-ATTRIBUTION from the start, not a figure
     that went stale (guard-6138: measure WHEN it went wrong before writing the
     correction). `g-001-04` is a PER-AGENT goal id: five agents each carry their own
     under their own `asp-001` with independent counters. All five dirs read at ONE
     instant: agents/echo 40/100 = 40.0% (ac=125) · agents/zeta 23/77 = 29.9% (ac=95) ·
     agents/alpha 9/47 = 19.1% (ac=115) · agents/bravo 3/20 = 15.0% (ac=134) ·
     agents/foxtrot 9/71 = 12.7% (ac=76). So the `22/76 = 28.9%` above is ZETA's row
     (23/77 today, +1/+1 after one firing) and the `5/40 = 13%` it is compared against is
     a DIFFERENT agent's; echo's own row was already 39/99 = 39.4% two days before this
     annotation and is 40/100 now, i.e. FLAT. The instruction "re-measure before quoting"
     is correct and is exactly what caught this; the evidence offered for it was a
     12.7%-40.0% spread at one moment read as one goal's history. **ALWAYS PRINT THE
     OWNING AGENT DIR BESIDE ANY PER-AGENT RATE, AND NEVER COMPARE TWO DATED READINGS
     UNLESS BOTH NAME THE SAME DIR.** (Echo's g-001-04 trap (28) carries the same
     correction from the report side.)
     ⚠⚠ FLEET BAND RE-MEASURED 2026-09-10 (echo): **1,129 hits / 2,878 runs =
     39.2%** across 107 recurring rows, 103 carrying a run history — against the
     2026-08-22 census's 652/1,939 = 33.6%. Two of that census's named landmarks have
     MOVED and the replacements are measured, not inferred: the recorded FLOOR
     (g-115-105 at 10/175 = 5.7%) is superseded by **g-115-151 at 3/59 = 5.1%**, and the
     recorded CEILING (g-326-85 at 96/130 = 74%) by **g-306-284 at 128/146 = 87.7%**.
     The spread is the meaning; the aggregate is a BAND, never a target.
     ⚠ AND TREAT IT AS AN UPPER BOUND, NOT A POINT ESTIMATE (guard-3232). A
     recurring close killed mid-sequence lands lastAchievedAt/achievedCount inside
     do_verify but never reaches recurring-close.sh's own counter heredoc, so
     substantive_runs -- the DENOMINATOR -- freezes although the close happened;
     legacy closes predating the g-317-02 writer are frozen the same way. Both errors
     shrink the denominator, which INFLATES the rate. Do not quote this figure as a
     baseline any individual goal must beat.}
    → The journal's per-goal `Value:` line is the canonical one-line framing for each
      recorded outcome (DERIVED from outcome_class + work_class by
      `core/scripts/_value_framing.py`, value-framing-mapping.yaml). This
      session-level Recognition section is the aggregate of those same per-goal
      affirmations — keep the two surfaces consistent when either is edited (FW-5/R2,
      g-317-15).
  Learning banked: {confirmed} hypotheses confirmed + {corrected} corrected.
    → A corrected prediction is a belief fixed before it cost the team — count it
      equal to a confirmation, not as a miss.
  {IF debt_closure_events > 0:}
  Debt retired: {debt_closure_events} knowledge-debt item(s) closed across
   {len(debt_closure_node_keys)} node(s) — every future retrieval is cleaner for it.
  {IF outcome_delta_available AND any_substantive_move:}
  Outcomes moved: {one-line summary from the substantive source delta(s)} — the
   work reached the product.
  {# `any_substantive_move`, NOT `any_outcome_moved`: this line asserts the work
     REACHED THE PRODUCT, which a source that merely emptied or refilled does
     not evidence. Printing it on a collection artifact is the recognition
     section telling the agent a comforting falsehood in exactly the window
     where the divergence warning below is the thing it needed to read.#}
  {ELIF outcome_delta_available AND divergence:}
  Outcomes flat this window — and that is stated honestly in Outcome Delta above.
   The counterweight: maintenance that prevents decay is value even when the needle
   doesn't move. The foundation held because of this window's upkeep.

  {IF nothing above produced a line (no goals, no hypotheses, no debt): omit the
   whole section — recognition must be earned to mean anything.}
  These wins are real. Carry them into the next session.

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
   # VERIFY THE WRITE (g-001-04, 2026-08-24). The previous form ended in
   # `|| true`, so "cp succeeded", "cp failed" and "step never ran" read alike
   # (verify-before-assuming.md rule 4) and the NEXT report diffed a stale
   # snapshot unknowingly: the 2026-08-22 run left the 2026-08-21 one, found 35h
   # later. Read the copy BACK and compare `updated_at` — a write's echo is not
   # evidence the content is on disk.
   # PLAIN cp, never -p/-a/rsync -t: Phase 3 reads THIS file's mtime as the time
   # the baseline was TAKEN (rb-9037). A copy that keeps the live file's mtime
   # prints a false "OVER-STATES movement" note (g-001-04 occurrence 138: 2631s
   # against the 1800s gate). Tell: `stat -c '%w %y'` shows birth later than mtime.
   Bash: source core/scripts/_paths.sh && \
         if [ -f "$WORLD_DIR/outcome-metrics.yaml" ]; then \
           cp "$WORLD_DIR/outcome-metrics.yaml" \
              "agents/<agent>/session/last-outcome-snapshot.yaml" && \
           echo "live:  $(grep -m1 '^updated_at:' "$WORLD_DIR/outcome-metrics.yaml")" && \
           echo "saved: $(grep -m1 '^updated_at:' agents/<agent>/session/last-outcome-snapshot.yaml)"; \
         else echo "SKIP: no live outcome-metrics.yaml (fail-open, expected on a fresh world)"; fi
   # The two `updated_at` lines MUST match. If they differ, or either is empty,
   # the baseline did not land — say so in the report rather than proceeding
   # silently; the next report's Outcome Delta depends on it.
```

Note: `agents/<agent>/COMPLETION-REPORT.md` is the single latest-pointer report, overwritten each cycle. Its git history (committed every iteration) is the permanent archive — there is no separate timestamped archive directory. Do NOT recreate a `reports/` directory; the file-model normalization abolished it and the L1 allowlist gate denies writes there (see `core/config/conventions/temp-store.md`). `last-outcome-snapshot.yaml` lives under `session/` and is overwritten each report (delta baseline only, machine-local, regenerable).

## Phase 5: Save Report Timestamp

```
1. Write the Phase-2 READ START (carried from context), NOT `date` (guard-7460):
   Bash: echo "<read-start ISO>" > agents/<agent>/session/last-report-timestamp
```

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
1. Build the digest (framework script reads the stores; do not hand-write it):
   Bash: bash core/scripts/completion-digest.sh --agent <agent> \
           --since <the since-timestamp Phase 1 resolved> \
   # PASS THE PHASE-1 VALUE FROM CONTEXT — NEVER re-read last-report-timestamp
   # here. Phase 5 has ALREADY overwritten it, so a re-read returns NOW, the window
   # collapses to 0h and a "Done: 0 goals" digest goes out. Measured 2026-09-02
   # (zeta, 6.8.0-138-generic): the timestamp write and a digest call that
   # re-derived `since` from the file were batched as "independent" — they share
   # disk state, so they were not — and the 0h digest was SENT before the defect
   # was noticed; the corrected send needed --allow-duplicate. Same class as the
   # cwd-persists-across-batched-calls trap (guard-1012): a call that READS a file
   # another call in the batch WRITES is sequential, whatever the tool ordering.
           [--notes-file agents/<agent>/session/digest-notes.md] \
           --out agents/<agent>/session/fleet-digest.md \
           --html-out agents/<agent>/session/fleet-digest.html
   Both files carry the same data: the .md is the plain text the gates, ledger
   and dedup read; the .html is what the user actually opens (cards, tables,
   real bold — the 2026-08-17 "all text, hard to read, weird line breaks"
   feedback).
   --notes-file is OPTIONAL and bounded (<=12 lines): write it ONLY when you
   have something the reader needs that the stores cannot say -- a decision
   you took that he might override, a risk you see. Never restate the numbers.

2. Send it through the framework chokepoint (routing gate + fleet-wide
   prior-outreach dedup + sent ledger; the domain transport is the
   world/scripts/notify-transport.sh slot):
   Bash: bash core/scripts/notify-user.sh --agent <agent> --category user-digest \
           --subject "Fleet digest — $(date +%Y-%m-%d)" \
           --message-file agents/<agent>/session/fleet-digest.md \
           --builder-arg=--html-file --builder-arg=agents/<agent>/session/fleet-digest.html \
           --builder-arg=--disproof-waived \
           --builder-arg="deterministic store-derived digest (completion-digest.sh); goal titles and question text are quoted verbatim from the records, whose claims were gated when filed"
   The waiver is REQUIRED, not optional: the finding-disproof gate in
   notify-build-payload.py matches universal/causal wording, and a digest
   quoting 50 goal titles will always contain some. The digest is not an
   agent-authored finding — the builder is the author and it makes no claims of
   its own. Do NOT use this waiver for anything you wrote yourself.
   rc 0 = sent.  rc 4 = another agent (or world) already sent a digest inside
   the 20h window -- CORRECT, not a failure: the user asked for one every day
   or two, not one per agent per cadence. Do NOT --allow-duplicate a digest to
   get YOUR mail sent -- that is the failure mode, and it is the common one.
   DO override, with --allow-duplicate and the reason, when this digest carries
   something the prior send could not have: a finding measured AFTER it. The
   gate's own message names the operative test ("does this ADD anything he has
   not been told") -- answer it with the fleet-wide prior-outreach ledger scan
   the standing directive requires, positive-controlled so a zero is real, then
   log the override as a reversible pending question. A prior send is DATED
   EVIDENCE, NOT COVERAGE (guard-3438), and a do-not-re-relay note guards the
   content while saying nothing about the address (guard-3944). Measured
   2026-08-22 (zeta, g-001-04): 58 ledger rows, ZERO on the topic against a
   positive control of 21 -- the refusal was correct and the override was too.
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

If `core/scripts/notify-user.sh` reports rc 5 (no transport slot in this
world), fall back to a `participants: [agent, user]` goal via
`aspirations-add-goal.sh` with title `"User Notice: Fleet digest available"`
and `origin_signal: "idea:completion-report-available"`. Never block
completion-report generation on notification failure.

The skill ends here. Goal status management (if any) is the caller's responsibility.

## Chaining

- **Called by**: User directly, OR by other skills (e.g., status report wrappers)
- **Calls**: `core/scripts/completion-digest.sh` (digest builder) then `core/scripts/notify-user.sh --category user-digest` (framework dispatcher → domain transport slot) in Phase 5.5
- **Modifies**: `agents/<agent>/session/last-report-timestamp`, `agents/<agent>/COMPLETION-REPORT.md`, `agents/<agent>/session/last-outcome-snapshot.yaml`, `agents/<agent>/session/fleet-digest.md`

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is Phase 5.5's `notify-user.sh` invocation (or its
`aspirations-add-goal.sh` fallback). The report files on disk are the
deliverable; do not append a text summary.
