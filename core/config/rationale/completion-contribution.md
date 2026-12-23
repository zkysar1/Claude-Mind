# Completion report: the Contribution section

`agent-completion-report` Phase 3 prints the Contribution (recognition) section
from `core/scripts/completion-contribution.py`, which holds the rules. This file
keeps the reasoning and the dated measurements that used to sit inline in the
skill, so the history is not lost (moved verbatim by the LLM-reduction item 263).

## The section as it stood in the skill before the script

```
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
```
