# Rationale: The Completion Report's Hypothesis Window (Phase 2 step 4)

Moved here from `.claude/skills/agent-completion-report/SKILL.md` (Phase 2 Step 4) on 2026-12-18, word for word, when that step switched from fetching `pipeline-read.sh --stage resolved` and `--stage archived` and filtering the union by hand to one `pipeline-read.sh --resolved-since <since>` call (LLM-reduction item 66 of the research repo, framework PR "Count the completion report's window hypotheses in one compact read"). The selector reads the same live+archive union server-side, so the resolved-only undercount this comment documents cannot recur at that site; the measurements stay here as the record of why the union is required. The step's old filter instruction is kept at the end.

New coverage readings still go to `world/readings/completion-report-coverage-readings.md`, never here.

```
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

   # The step's former calls and filter, replaced by --resolved-since:
   Bash: bash core/scripts/pipeline-read.sh --stage resolved
   Bash: bash core/scripts/pipeline-read.sh --stage archived
   → Filter the UNION where resolved_at >= since (full timestamp). Fall back to the
     date-only outcome_date only for records with no resolved_at, and count those
     placements separately (guard-4673: a filter on a field with a fallback chain
     must use the chain). A date-only filter on a window that opens mid-day pulls in
     pre-window records: measured 2026-09-25 (echo), 34 scoreable by
     outcome_date against 29 by resolved_at on one window (ledger row 270).
   → Count confirmed vs corrected

```
