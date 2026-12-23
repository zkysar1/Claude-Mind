# Rationale: the sq-009 calibration gate population and field

Referenced from `core/config/spark-handlers/sq-009.md` Step 0.5a. Why the gate reads the
resolved and archived union and counts the `outcome` field, moved verbatim from the handler
on 2026-12-22 (g-378-18246) so the handler stays within its size budget.

## Why both stages, and why the cap is still not a per-band ceiling

- `--stage resolved` ALONE is a SURVIVORSHIP FILTER. `resolved` is the
  small live holding area; records migrate to `archived` as they age, so
  most scoreable records sit in `archived`. Measured 2026-08-04T03:33
  (bravo, uname -r 6.8.0-136-generic): resolved 86 vs
  archived 829 — resolved is 9.4% of the 915-record store. Coverage of
  scoreable records decays with the window: 100% at 2d, 75.9% at 7d,
  29.8% at 30d, 21.5% at 90d. That is why the narrowing is invisible to
  a same-session check and material by ~5 days.
- THE CEILING MOVES A FULL BAND, which is the actual harm here. Same
  instant, same store: resolved-only scores 53/85 = 62.4% → cap 0.80;
  the union scores 304/548 = 55.5% → cap 0.65. Identical magnitude to
  the `resolution`-vs-`outcome` field bug recorded just below, from an
  entirely different cause — a wrong POPULATION and a wrong FIELD break
  this gate the same way.
- DO NOT READ "cap 0.65" AS THE CORRECT ANSWER. Fixing the population
  fixes ONE of two independent live defects: this gate now reads the
  corpus it is documented to read. It does NOT fix the second, which is
  that an AGGREGATE accuracy over any corpus cannot denominate a
  PER-BAND ceiling — a ceiling asserts a realized frequency AT a
  confidence level, the input averages across all levels, and they
  coincide only if accuracy is flat across bands (it is not). Treating
  the union figure as the right input is a known error shape; both
  defects are tracked at g-115-4715, and the measured detail lives in
  the tree at performance/agent-performance/hypothesis-calibration.md
  ("The Cap's Input and Its Output Are in Different Units" + "Resolved
  Is Overloaded, and the Two Senses Set Different Caps").
- The two populations are TEMPORALLY DISJOINT, not subset-and-superset:
  measured 2026-08-04, archived scoreable spans 2026-03-27..07-30 and
  stage-resolved 07-31..08-04, with ZERO overlap. So `--stage resolved`
  is not a sample of the corpus — it is an undeclared recency window
  whose WIDTH is set by archival cadence rather than any time constant.
  Whenever archival runs, this gate's lookback silently changes.
- CHEAPEST CROSS-CHECK: `pipeline-read.sh --meta` carries an `accuracy`
  block already computed over the union (read total_resolved 548 /
  confirmed 304 / accuracy_pct 55.5 — matching the hand count exactly).
  Use it to confirm the OVERALL arm. It has no by-category breakdown, so
  the per-category arm still needs the records.
  (g-115-4866; template at review-hypotheses Mode 3 Step 1, g-115-3594.)

## Why the outcome field, exact-match

- COUNT THE `outcome` FIELD, exact-match. There is no `resolution` key
  on a resolved record (schema: pipeline.md), and a `resolution`-keyed
  count does NOT return zero — which is what makes it dangerous: a few
  records carry that key from an older shape, so it reads as a real
  track record. Measured 2026-08-01 (g-115-4005): the wrong field
  silently tightened the ceiling by a full band. Exclude `UNRESOLVABLE`
  (a third value) from the denominator — neither a hit nor a miss. The
  rb-245 class landing inside the gate whose own job is calibration.
