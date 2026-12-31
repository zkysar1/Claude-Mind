# Rationale: what an EXPIRED hypothesis leaves behind

Referenced from `core/config/review-hypotheses-modes/resolve.md` Mode 1 Step 2.6
and from `core/scripts/hypothesis-resolve-move.py` (`--expire`, Steps 2.6a and
4.0). An EXPIRED record lands in `archived`, never `resolved`, so it is excluded
from accuracy stats (compute_meta counts only CONFIRMED/CORRECTED) and carries no
ABC input for Mode 2. The rule that decides "resolves_by has passed" is
`past_resolves_by` in `core/scripts/hypothesis-due-list.py`; why it is that rule
is in that function's docstring.

## How Mode 2's `--unreflected` count reads expired records

Moved word for word from resolve.md Step 2.6 (LLM-reduction item 438). It is
about how Mode 2's `--unreflected` count reads, not about Mode 1's flow.

**BUT THE STAGE FILTER THAT USED TO SAY THIS IS GONE.** This line read
"`--unreflected` = stage==resolved AND not reflected" until 2026-08-30, and that
mechanism was superseded on 2026-08-08 by g-115-5358, which widened the branch
(`mind_api/src/world/pipeline.py`, `flag(q, "unreflected")`) to union live+archive
and to ADMIT `stage: archived` alongside `resolved` -- deliberately, so records
that aged out at ARCHIVE_AGE_DAYS=3 stopped being permanently invisible to the very
backlog meant to catch them (a measured 7.9x under-report). So EXPIRED/UNRESOLVABLE
records ARE returned by `--unreflected` now, and they DOMINATE it. Measured
2026-08-30 (bravo): 443 records -- 441 `stage: archived`, 2
`resolved`; by outcome EXPIRED 199, UNRESOLVABLE 194, none 48, CONFIRMED 2.
NEVER read the `--unreflected` count as a reflection backlog. The only number that
means anything is the SCOREABLE one -- `outcome in {CONFIRMED,CORRECTED,REFUTED}
AND not reflected` -- which was 2 of 443 on that pass. (Stale mechanism, not wrong
conclusion: the conclusion "EXPIRED records are not reflected on" still holds, so
this was RE-DATED, not re-derived.)

## Why measurement-pending has a hard expiry (moved from resolve.md Step 2.6)

Without it the measurement-pending stage was a one-way shelf with no auto-expiry:
it grew unbounded (g-001-02 had to hand-archive 35 past-deadline records). The
data model already documents this transition as intended (`pipeline.py`
VALID_STAGES note: "measurement-pending→archived (at resolves_by absolute
deadline)"); Step 2.6a wires the trigger. Expiry is symmetric to Step 4.0's
active-record expiry: compute_meta counts only CONFIRMED/CORRECTED, and an
EXPIRED record aged out unmeasured, so there is no prediction-that-met-reality
to chain.
