# Rationale: Why a Worker's `precondition_unmet:` Prefix Is Not Enough

Referenced from `.claude/skills/worker-loop/SKILL.md` Phase 4a (the release-path
defer). Explains why that step demands a structured predicate *in addition to*
the prose defer it already required.

## Why the prefix reads as sufficient (and is not)

The instruction has always said "write the **structured** defer in the SAME
step". `structured` there names the `precondition_unmet:` PREFIX — the token
that routes the goal through `STRUCTURED_DEFER_PREFIXES` and suppresses it from
the selector. A reader who writes that prefix has satisfied the sentence and
reasonably believes the structure requirement is met.

It is not. The prefix governs SUPPRESSION. Nothing about it governs CLEARING.

`precondition-defer-recheck.py` — Phase 0.5b.3, the only sweep that clears this
class — evaluates `goal.verification.preconditions` through
`predicate.evaluate_all`. It reads **nothing** in `defer_reason`. A goal with
zero structured predicates is counted `skipped_free_form` with the reason "no
structured preconditions to evaluate — defer is free-form, LLM judgment
required". That skip is CORRECT: the script's explicit vacuous-truth guard
refuses to read "zero predicates" as "all predicates pass", which would clear
every prose defer in the queue.

So the machinery is sound and simply starved of input.

## The two liveness requirements (guard-5155)

A stored re-probe needs BOTH, and satisfying one is worth nothing alone:

- **L1 — a sweep that is INVOKED.** Phase 0.5b.3 is a *medium*-tier lane; it
  runs only when the reducer's precheck continues past the always-run battery.
- **L2 — a predicate that sweep can EVALUATE.** Only `verification.preconditions`
  qualifies.

Measured, twice, on two boxes nine days apart:

| box | date | scanned | eligible | evaluated | skipped_free_form | cleared |
|---|---|---:|---:|---:|---:|---:|
| box A | 2026-08-26 | — | 104 | 3 | 101 | 0 |
| box B | 2026-09-04 | 2880 | 84 | 3 | 81 | 0 |

**Exactly three evaluable defers both times.** ~96% of the lane's own eligible
population fails L2, so the sweep can act on 3–4% of it no matter how often it
runs. The gap is fleet-wide and stable, not one box's artifact.

The three that DO carry a predicate were genuinely evaluated and correctly
reported "still failing" (`command_succeeds` exit 1/exit 2, `file_check` found
0 need 1). End-to-end the mechanism works — which is why fixing the WRITE side
is the whole fix.

## Why this is the write side, not a new worker phase

The obvious reading of "a worker can set a defer but nothing clears it" is to
give the worker a clearing phase. Two measurements argue against it:

1. **The scoping the goal asks for is not expressible.** The schema carries
   `defer_reason` and `defer_reason_set_at` — there is no `defer_reason_set_by`
   or SID. "Clear the defers IT set" cannot be scoped without a schema addition,
   and `precondition-defer-recheck.sh` has no agent/SID flag (`--max-age-hours`,
   `--apply`, `--output`, `--metrics-log`).
2. **Unscoped, it is the Nth-reducer defect in a new place.** A worker running
   the sweep with `--apply` clears defers fleet-wide from its own unmerged
   state — a new authority the convergence forbids, to fix a problem the write
   side removes at the source.

Fixing L2 instead means the EXISTING reducer sweep clears the defer with no new
phase, no new field, no new lane and no new authority. The goal record is
already a covered carrier class (`worker_execute.py carriers` → `goal-record`),
so the pending re-probe reaches the reducer by the channel that already exists.

The residual limitation is real and deliberate: a worker still cannot clear its
own defer mid-session. It hands the re-probe up instead.

## Why "evaluable on ANY box"

guard-4306's corollary: state the clearing condition so it can be evaluated
WITHOUT the box that wrote it, or only the party who cannot see the goal can
clear it. This is not hypothetical — of the three live structured predicates,
two are Windows-specific (`platform-windows`, `native-windows-directwrite`) and
evaluate as "still failing" on every Linux box forever. A box-specific predicate
read on the wrong box returns a confident FALSE that is indistinguishable from a
genuinely unmet precondition.

The same failure reached the prose side the morning this was written: a worker's
own `precondition_unmet:` defer on g-115-8280 named a re-probe against a sweep
journal that `scheduler.py` pins box-locally, so it was re-derivable from
exactly one machine.

## What a not-due release has to name (g-353-13854)

A predicate was demanded and never enforced: words alone still went through, marked "(not
machine-checkable)". Such a wait asks nobody to end it. Counted on 2026-12-28 over the seven days before:
842 releases asked for `not-due`, and 134 of them, on 116 goals, left the goal with no hold but a sentence
(the daemon records those as `other`). 33 open goals still stood behind such a sentence. 11 named a later
moment. The other 22 were read one by one, and none had to be words: 2 waited for a person, 1 for an open
goal, 1 for a parked one, 7 for something a check can see, 3 for a date, 4 for a step of another seat that
no goal asked for, and 4 for a next step of their own.

So `worker-release.py` refuses a not-due gate that does not say what ends the wait. In the order to try:

1. **Do the missing step yourself**, now, and go on with the goal.
2. **`--waits-on <goal id>`**: the open goal that does it. Stored as `goal_completed_after`, which holds
   for as long as that goal is open. A parked goal is refused with the way back into the queue, because
   nobody is offered it; a finished one because nothing is left to wait for. When no goal does the step,
   file one first (guard-6734).
3. **`--predicate-file`**: a check that sees the event (the rest of this page). When the writer refuses the
   check, the hand-back ends there (rc 2): nothing is written, and the goal stays with this session.
4. **A moment to look again** in the words of `--gate`: `net`, `by`, `until` or `not before`, then
   `<date>`, `<date>T<time>` or a time alone, which is today's. Stored as an `after_time` wait, and never
   sooner than the net backoff allows: the output says when the goal comes back.
5. **A person**: `--gate "human_blocked: <the question, and where it was put to them>"`, once it was asked.

A goal whose record already carries a hold (`blocked_by`, `fire_when`, a `deferred_until` ahead, a stored
wait on an event or a clock that is still ahead) passes with words, since that hold ends the wait. A test
of the box or the agent does not count: it says where, not when.

A recurring goal is asked the same. Its interval would offer it again, but the words hold it back past that:
in the same week 18 hand-backs of 11 recurring goals were `not-due`, and three stood behind words alone, for
a count, for the goal's own next firing and for a post. A check or a time says each of them.

Until this change a time was lost too: "net 19:30Z" was not read at all, and "net 2026-12-27T21:00" was
stored as midnight, 21 hours early.

## The two traps in the defer write itself (g-115-16129)

Storing the predicate correctly is necessary but not sufficient: the SAME write
carries two measured traps that can undo the wake the predicate exists to create.

### Trap 1 — a date in the defer text becomes a hard time gate

Any FUTURE date in `defer_reason` is auto-extracted into `deferred_until` by
`core/scripts/gates/defer_date.py` (`regate`), through both writers
(`aspirations.py` cmd_update_goal and the daemon `update-goal`). A future
`deferred_until` is then a hard time gate: `goal-selector` `collect_candidates`
honours it via `_deferred_until.has_future_deferred_until`, and it SUPERSEDES
both the defer text and the stored predicate — `precondition-defer-recheck.py`
skips the goal while the date stands. The wake the predicate was stored to
create cannot end the hide early.

Measured four times: g-374-2590 (twice), g-374-2020, g-374-2842 — a "fallback
date <ISO>" safety net written minutes before a release became a not-before
gate; and g-374-1994 / g-374-2365 (2026-12-01, both `precondition_unmet`
defers auto-paired to 2026-12-03T00:00:00).

The extractor has two working escape hatches, both wording-level:

- **"net <date>"** (g-378-17293): a date the text NAMES as the safety net is
  skipped — the word "net" just before or after it.
- **"by <date>"** (g-115-1783, due-by guard): a date governed by due-by
  language ("by", "due by", "X deadline") is a due date, not start-after, and
  is skipped. Measured 2026-12-01: the same text with "or by <date>" returned
  matched False; "or its <date> net" matched True.

A plain "fallback date <ISO>" names neither marker and pairs.

### Trap 2 — a defer slows a wake to the 2-hour sweep cadence

`precondition-defer-recheck.py` re-probes a defer only once it is older than
`--max-age-hours` (default 2.0 h). So a defer delays a wake to the sweep
cadence, while the FAILING STORED PREDICATE ALONE hides the goal
(selector `blocked_goals` row, block_reason `precondition_unmet`) and returns
it at the next selection after `cache_ttl_minutes`. Measured on g-378-18900:
660 clears in 14 days, 30% of them at age 2.0–2.5 h (live case g-391-210,
2026-12-16). Where the gate is machine-checkable, the predicate is the faster
wake; the defer text is the fallback, not the primary.

What the release script does about it (g-115-14563). The selector defer arm
(`goal-selector.py`, `collect_candidates`) skips a goal that carries a
`defer_reason` and no future `deferred_until` until that defer is older than
`defer_reason_timeout_hours` (120 in production), and it never reads
`verification.preconditions`. A goal released as the pair (defer text plus a
structured wait) therefore stays out of every walk after its probe passes, until
the reducer sweep clears the defer or the timeout does. Measured on 2026-12-21
over `precondition-defer-recheck-metrics.jsonl` (2028 records, 550 clears, every
clear reason `all_structured_predicates_passed`): since the 10-minute floor of
g-378-18900 landed (2026-12-17T04:08:16), 67 clears on 57 goals had a median defer
age of 23.3 h and a p90 of 230 h, and the 250 apply runs since were 16.9 minutes
apart at the median (p90 48.7, longest 110.9). The age at clear includes the
legitimate wait, so it is not the lag. The lag the pair adds is the age floor (10
minutes for a wait that was unmet when stored, 2 h otherwise) plus the gap to the
next sweep run, and, when no sweep runs, up to 120 h then and mostly 24 to 96 h
since g-353-13847. A census of 945 open goals the
same day found 96 of them in the pair shape.

So `worker-release.py` picks the shape itself for a not-due release that has
`--predicate-file` and no `--window`. It asks the writer's own `--dry-run` whether
the wait holds the goal now (`holds_now`: the wait fails now and is not
`selector_skip`). If it does, the wait is stored alone and `deferred_until` is set
to the time that step runs: the failing wait hides the goal, and the first
select-walk after the probe passes offers it. A probe that already passes keeps the
pair (the goal is finished work, and a bare wait would re-offer it at rank 1: the
g-115-5177 case), and so do a `selector_skip` wait and a dry run that could not
answer. With no predicate, words are written only beside a hold that the goal already
carries (see above). `--window short` or `--window long` forces either shape.

## Work bound to one machine's data or state (g-115-16129)

A locus release alone stores NO gate — `aspirations-release.sh` types the
reason but changes nothing about the next selection ("Consumers MUST fail
open: kind is absent ... absent means UNMEASURED" is its own header rule).
Measured: g-115-13710 (work needing patch files on ONE box's data) claimed
three times in four days across three fleet boxes; g-378-13965 (remedy named
on a desktop box) re-claimed 85 minutes after a locus release.

`predicate.py` already owns the two exact shapes, and neither name was in the
worker guidance before this goal (host_is: 0 hits; file_check: 1 hit, a result
shape only):

- **`file_check`** (`_eval_file_check`) — a glob under `world/` with
  `min_count`/`exists`: store it on the DATA the work needs. Evaluable on any
  box (guard-4306's requirement); measured passed false / matches 0 on a box
  without the data, true on one with it.
- **`host_is`** (`_eval_host_is`, g-115-14043) — the box's own machine name:
  use ONLY when the remedy IS the machine's own state (a git or disk repair).
  `intended_agent` cannot do this: it names the AGENT, and one agent runs
  Bodies on many boxes.

NEVER a platform token alone: `requires_capability` with a shared-OS token
(win32) matches every box of that OS, not the one that holds the data — the
g-378-13965 releaser left `requires_capability` unset for exactly this reason
("win32 would also match the foxtrot laptop").

## Cross-references

- `guard-5155` — L1/L2, and the box A measurement
- `guard-4306` — a structured defer SUPPRESSES; the author owns re-probing it
- `guard-2676` — worker capabilities are scoped CALLs into the shared component
- `core/scripts/predicate.py` — the predicate vocabulary (SSOT): `file_check`
  (`_eval_file_check`) for data-bound work, `host_is` (`_eval_host_is`,
  g-115-14043) for machine-state-bound work
- `core/scripts/gates/defer_date.py` — the `regate` extractor behind trap 1
  (due-by guard g-115-1783, net guard g-378-17293)
- `core/scripts/_deferred_until.py` — the shared hard-gate precedence (trap 1)
- `core/scripts/precondition-defer-recheck.py` — the sweep and its vacuous-truth guard
- `core/scripts/tests/test_worker_set_defer_clears.py` — the worker-set → cleared path
- `g-306-434` — the goal this landed under
- `g-115-16129` — the traps and the single-box shapes above
- `core/scripts/worker-release.py` and its tests: the shape is picked from the writer dry run (g-115-14563)
