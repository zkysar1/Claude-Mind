# Rationale: the full-cycle reflection census (/reflect --full-cycle Phase A step 2)

Referenced from `core/config/reflect-modes/full-cycle.md` Phase A step 2. LLM-reduction
inventory item 316, 2026-12-20.

## What changed and why

Step 2 used to have the model run three reads by hand: `pipeline-read.sh --unreflected`, then
`--stage archived` and `--stage resolved`. On each it computed the reflectable-unreflected
predicate itself, ran the rb-245 one-record schema probe, and kept the three as separate calls
because one pipe over all three truncated (2026-09-13, below). The block's own text named the
fix: "the durable fix is a count-only flag in the reader, not a wider pipe."

`hypothesis-corpus.sh --reflection` is that flag. It already owned the live+archive union with
the live copy winning, the same precedence as the daemon's `--unreflected` branch. It reads the
store files in-process, so the multi-megabyte stdout never exists. Per stage it prints records,
`reflected` present n/N, scoreable and reflectable-unreflected. Its `unreflected_reconcile`
control checks that total against `_reflectable.count_reflectable(pipeline-read.sh --unreflected)`,
a second code path, and exits 4 with empty stdout on a mismatch. `--out FILE` writes the counted
records as the array `reflection-ownership-split.py --stdin` reads, so the owner split runs on
exactly what was counted.

What stays with the model: reading the counts, the owner split's verdict, the ABC chains (step 3),
and whether a large reading is work at all.

## The readings, as they stood in step 2

Moved verbatim (comment markers removed). Each count is a dated observation, never a standing
fact; several paragraphs correct the expectation an earlier one wrote. Agent names are the
deployment's own and are kept as recorded.

```text
2. Bash: pipeline-read.sh --unreflected → get unreflected resolved hypotheses
⛔ EXPECT ZERO REFLECTABLE, AND DO NOT RE-DERIVE WHY — the zero is CORRECT.
Recorded as a bare count for five consecutive fires of g-001-01 (#100-#104,
population 390 -> 404 -> 405), each pass re-deriving it as new because
nothing here said it was known (rb-7613; guard-1984 — a guardrail cannot
outvote the instrument it guards, which is why this lives HERE).

MEASURED 2026-08-22 (echo, uname -r 6.8.0-137-generic), on
the live payload — 418 records, 1,232,091 bytes:
  by STAGE   : archived 417, resolved 1
  by OUTCOME : UNRESOLVABLE 187, EXPIRED 183, none 47, CONFIRMED 1
               (conservation: 370 + 47 + 1 = 418)
(prior reading 2026-08-19: 405 records, archived 404, EXPIRED 173 /
 UNRESOLVABLE 185 / none 47 — the population only grows, so a count here is
 a dated observation, never a standing fact. guard-1818.)
The EXPIRED + UNRESOLVABLE + none mass carries no ABC input: a chain needs a
prediction that MET REALITY; an EXPIRED hypothesis aged out unmeasured and an
UNRESOLVABLE one hit a denominator floor, so neither ever produced one.
There is nothing to chain in that mass — this step is not broken.
But do NOT read that as "the whole payload is inert" — run the control below.

⚠ THE WORD "resolved" IN THIS STEP'S OWN TEXT IS THE TRAP. It invites a
filter on `status`, and pipeline records have NO `status` field — the
discriminator is `stage` (guard-2869: status is null on 709 of 733 rows,
and `pipeline-read.sh` has no `--status` flag, so a status-keyed filter
returns a confident structural zero). guard-2869 did NOT prevent this on
the 2026-08-19 pass: the wrong count was computed first and caught only by
the rb-245 one-record schema probe afterwards.

POSITIVE CONTROL — the ONLY number that should ever alarm:
  [r for r in payload if r.get("outcome") in _reflectable.REFLECTABLE_OUTCOMES
                      and not r.get("reflected")]
RUN IT. Do not read a number off this comment — it was 0 on 2026-08-19,
1 on 2026-08-22 (2026-08-09_prose-mandate-rate-generalizes, CONFIRMED,
stage=resolved, resolved_by zeta 6 min before that pass reached this step),
and 0 again on 2026-08-23 (echo; payload 418, all stage=archived,
UNRESOLVABLE 188 / EXPIRED 183 / none 47, conservation 418),
and 1 again on 2026-09-11 (echo; payload 581, archived 578 /
resolved 3, UNRESOLVABLE 204 / EXPIRED 328 / none 48 / CONFIRMED 1 —
2026-08-12_deploy-identity-can-create-lambda-functions, resolved_by bravo
23 min before that pass reached this step).
AND 11 ON 2026-09-16 (echo, fire #134) — AN ORDER OF MAGNITUDE
ABOVE EVERY PRIOR READING, AND ABOVE THE 0-1 THIS BLOCK TEACHES YOU TO
EXPECT. Reconciled against an INDEPENDENT instrument in the same
iteration: after that pass reflected the 2 CORRECTED, iteration-close's
learning-gate reported "9 reflectable unreflected hypothesis/es" at
04:58 — 11 minus 2, exactly. Two different code paths, one arithmetic
identity, so the 11 is MEASURED, not a mis-parse of the kind this block
warns about twice above. The 9 were resolved by bravo and foxtrot,
landing 2026-09-15T21:0x..2026-09-16T01:07.
THE TWO-NONZERO PATTERN BELOW DOES NOT COVER THAT READING. Those were ONE
peer resolution each, minutes old; 09-16 was NINE, across TWO peers, over
four hours. Do not budget a single ABC chain here on a busy fleet; size the
step against the control you just ran. And when the count is large, the
ownership paragraph two below is the binding one, not this one: on 09-16 all
9 were owned five times over (g-115-4335, g-115-4558, g-115-6338,
g-115-6543, g-001-08), so the correct action was to chain NOTHING further
and file NO tenth goal. A large control reading is not automatically a
large amount of work.

⚠ AND 0 ON 2026-09-17 (echo, fire #137) — WHICH FALSIFIED THE REGIME
CLAIM THIS PARAGRAPH USED TO MAKE, ON A PRE-REGISTERED FALSIFIER. The 09-16
edit read "the fleet resolves in BATCHES, so a quiet-box expect-zero and a
busy-fleet expect-one BOTH under-predict it" — a standing regime inferred
from one high reading. It was filed the same iteration as micro sq-009
(g-001-01, conf 0.62): "at the next fire the control will read >= 2 ... a
0-1 reading means 2026-09-16 was an outlier and the paragraph must be
softened". The next fire read 0 on all three surfaces (634 / 68 / 1757
records; 2,313,978 / 543,864 / 9,483,159 B; `reflected` present on all of
each; scoreable 0 / 56 / 1049), so the prediction is CORRECTED and this is
the softening it pre-authorised.
BATCHING ITSELF IS NOT REFUTED — the inference from ONE READING TO A REGIME
is. Batches are real and independently visible (09-16's 9 came from two
peers over four hours). What is false is that the CONTROL still shows them,
because DRAINAGE is as fast as batching: alpha drained all 11 at fire #135
the same morning, and foxtrot's fire earlier on 09-17 read 1 and reflected
it on the spot. So THIS CONTROL IS A RACE between peer resolution and peer
drainage, and one reading tells you which side of that race your pass landed
on — never the regime. That cuts BOTH ways, which is the whole lesson: the
11 no more established a standing expectation than the 0 refutes one. Read
the number, size the step to it, and do not rewrite the expectation for the
next pass from it (guard-5609 — a series carrying a model in its prose must
test each new row against that model; guard-5815 — never narrate a
single-step delta as a direction).
READ THE 08-22 AND 09-11 NONZEROS TOGETHER: both were a PEER's resolution landing
minutes earlier (zeta 6 min, bravo 23 min). That is not coincidence — on a
live multi-agent fleet the control is nonzero precisely when a partner has
just resolved something, which is most of the time. So "expect zero" is a
QUIET-BOX expectation; on a busy fleet expect a peer's fresh resolution and
budget for an ABC chain here. The instruction is unchanged either way: RUN
THE CONTROL. The expectation is what this paragraph is correcting, not the
procedure.
A nonzero value means genuine ABC input is going unreflected and IS the
work; a large `--unreflected` count means nothing on its own. The two
numbers move independently — the mass above grew 405 -> 418 across the same
window in which the control went 0 -> 1, so neither predicts the other.
WHEN IT IS NONZERO, CHECK OWNERSHIP BEFORE CHAINING (g-001-08's shared target):
RUN `py -3 core/scripts/reflection-ownership-split.py` (the door review-hypotheses
Step 1.6 uses, guard-2676), chain ONLY
split.mine + split.unowned + split.reclaimable; split.held is an ABSTENTION,
never chained: a live owner's record reflected anyway races a conflicting chain.

THAT ABSTENTION IS NOW MEASURED, NOT JUST PRESCRIBED (2026-08-23, echo).
The 08-22 pass abstained on the CONFIRMED record above because zeta was
alive and held g-001-08. Read back one day later: that record is
`reflected: True`, `resolved_by: zeta`, `resolved_at: 2026-08-22T12:40` —
the owner did the work, and the control returned to 0 by that record
LEAVING the payload (the count held at 418 because a new archived
UNRESOLVABLE arrived, 187 -> 188). So "abstain on `alive`" costs nothing
and loses nothing; it is not merely the safe choice. Most abstentions are
never checked — check yours, the read is one `pipeline-read.sh --id`.

⚠ THE CONTROL ABOVE IS NECESSARY AND NOT SUFFICIENT — guard-2236's MIRROR
DIRECTION. A zero here is ambiguous in the direction that reads as
all-clear, because `archive_sweep` flips resolved -> archived on
outcome_date age alone (>= 3d) WITHOUT consulting `reflected`, so a record
left unreflected for three days can leave the queryable window while the
count keeps reading 0. ALSO RUN, and REPORT even when zero (guard-1760 — a
completeness tool must not report what it declined to look at as coverage):
  pipeline-read.sh --stage archived   -> outcome in {CONFIRMED,CORRECTED} AND not reflected
  pipeline-read.sh --stage resolved   -> same predicate
Measured 2026-08-23 (echo), with the rb-245 schema probe FIRST so the
zeros are genuine absences and not misspelled-field artifacts:
  archived: 1279 records, `reflected` present 1279/1279, 823 scoreable
            (CONFIRMED 463 + CORRECTED 360) -> 0 unreflected
  resolved:   67 records, `reflected` present   67/67,  57 scoreable
            (CONFIRMED 41 + CORRECTED 16)   -> 0 unreflected

RUN THE THREE SURFACES AS THREE SEPARATE CALLS, EACH AGGREGATED IN-PROCESS.
Piping all three into one parser TRUNCATES and dies as a JSON error that is
one read away from being scored as a clean zero. Measured 2026-09-13 (echo,
uname -r 6.8.0-139-generic, fire #131): `--stage archived` alone is
8,892,028 bytes of stdout for 1678 records; the 3-in-1 pipe cut off at
3,376,687 bytes and raised `Unterminated string starting at line 41572`.
That is guard-2236's mirror arriving through a NEW door — output SIZE rather
than predicate scope — so the existing fix does not cover it. Re-run alone:
archived 1678 records, `reflected` present 1678/1678, 1026 scoreable
(CONFIRMED 586 + CORRECTED 440), 0 unreflected, conservation 1026+652=1678.
NEVER report a parse failure as a surface count (rb-9627 is the same class at
a different layer: an output cap yields unparseable JSON, not a small number).
The store only grows — archived was 1279 records on 2026-08-23 and is 1678
now — so the durable fix is a count-only flag in the reader, not a wider pipe.
Clean on both stages. Note WHY the primary control cannot substitute: all
418 rows it returned are the NON-scoreable mass, so on a healthy box it
never sees the 823 records that carry ABC input at all.

AND DO NOT INFER THE PREDICATE FROM guard-2236's LINE NUMBERS — MEASURE IT.
That guardrail describes `--unreflected` as filtering `stage=="resolved"`
on the live file only (mind_api/src/world/pipeline.py:119-123). Its
CONCLUSION (run the archived scan explicitly) stands and is why this block
exists. Its MECHANISM was accurate when written (2026-08-01) and was
SUPERSEDED a week later: g-115-5358 (2026-08-08) widened the branch to
union live+archive with a live-wins dedup and to admit `stage: archived`
alongside `resolved` — age-driven archiving (ARCHIVE_AGE_DAYS=3) had made
every record left unreflected for 3+ days permanently invisible to the very
backlog meant to catch it, a 7.9x under-report. READ THE BRANCH AT :272.

FIRE #111 (2026-08-23) recorded "returned 418 rows ALL stage=archived" and
read it as the guardrail misdescribing the code. The OBSERVATION was right;
the DIAGNOSIS was wrong — the code had changed under it. A stale mechanism
and a wrong mechanism call for opposite responses (re-date vs re-derive),
so name which one you found. That reading also described the PAYLOAD, not
the PREDICATE: fire #112 (2026-08-24, echo) got 419 rows from the
same predicate — 418 archived + 1 resolved, the resolved row closed that
morning and not yet 3 days old. A stage histogram tells you what is IN the
store; only the source tells you what the predicate COVERS. Print the
histogram (it is what caught this), then read the branch before claiming
coverage.

THE LANE IS HEALTHY, which inverts the severity every open owner implies:
precheck-eval the same hour counted 51 resolved hypotheses in the pipeline
and exactly ONE was unreflected (2026-08-11_move-desync-classifies-as-stale-path,
itself UNRESOLVABLE). So 50 of 51 were reflected promptly. The defect is only
that terminal-outcome records are never MARKED reflected, so they accumulate
here permanently and the count grows monotonically — a drain/marking problem
with no correctness impact on learning.

⚠ THE SENTENCE ABOVE IS DEPLOYMENT-SCOPED, NOT UNIVERSAL — it describes the
lane measured on echo's box, and it is MEASURED FALSE on at least one peer.
A PEER DEPLOYMENT (msg-20260921-114220-omni-3317 §B7) reports 197 of 197
terminal-outcome records carrying `reflected` there, with --unreflected a
genuine []. Not reproduced here; the figures above stay correct for the box
they name. The point is the READING: a clean --unreflected lane on some
deployment is the healthy state, not a broken reader, so do not open an
investigation into "why is the count not growing".

ROUTE NOTHING. Owned FIVE times over: g-115-4335, g-115-4558, g-115-6338,
g-115-6543, g-001-08. Attach a fresh measurement to the newest rather than
filing #6 (their counts are stale by construction — rb-5818).
```
