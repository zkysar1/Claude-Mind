# Rationale: batch-micro apply and micro-settle

Referenced from `core/scripts/reflect-bookkeeping.py` (section "Batch micro --apply and
micro-settle") and `.claude/skills/reflect-on-outcome/SKILL.md` (Step 1.5 settles, Step 4
applies). WHY the micro-hypothesis bookkeeping that used to be a hand procedure is two
script commands, and why they are ordered, fenced and tokened the way they are.

## Why an extension of reflect-bookkeeping and not a forged skill (gap-248)

Skill gap gap-248 asked for a skill that settles auto-resolved micro-hypotheses at a reflect
close. Its eight recorded encounters were all one hand procedure: mark outcome and surprise
in the slot, run the batch, carry the batch's stats_delta into pipeline meta, write the
pending-only slot back, read both back. That is a fixed-order script action, not a judgment
procedure, and the batch computation it needs already lived in `batch-micro`, which stopped
one step short of applying its own result. The forge checklist asks for the extension first,
and the extension was available, so the gap is recorded as satisfied-by-extension: no
SKILL.md, no forged-skills.yaml row. Deferring the gap to a goal would have pointed at the
goal that was deciding it.

## Why the counters go in first, and are read back, before anything leaves the slot

guard-5959: the old caller read the batch payload, wrote the stats, then wrote the
pending-only slot. A delegate that stopped after batch-micro left counted micros in the
slot, and the next pass counted them again. The settled micros ARE the record of what has
been counted, so removing them is what makes a count final. The removal therefore comes
last, and only after the counters are written and read back equal to what was written.
A failure anywhere before the prune leaves the micros in the slot, which is the safe
direction: the same command run again finds them and counts nothing twice (next section).
A prune before the counters are durable would be the unsafe direction, because the counts
could be lost together with the evidence of them.

## Why the idempotency token lives inside micro_hypothesis_stats, per agent, per micro

Counting once needs a memory of what was counted. A field on each micro lives in the slot,
a different store from the counters, so a crash between the two writes leaves them
disagreeing: counted but unmarked, or marked but uncounted. A separate store has the same
problem and adds a file. The stats object is replaced whole in one request, so a token
inside it makes "counted" and "recorded as counted" one write that cannot half happen.

The token is per agent because the slot is per agent: agent A's digests say nothing about
agent B's slot, and one agent's write must not erase another's. Unknown keys and other
agents' tokens are preserved verbatim.

It is a list of 12-hex digests, one per settled micro in the slot at apply time, and not a
fingerprint of the whole set. A whole-set fingerprint calls a retry that arrives with one
more settled micro "new" and counts the earlier ones again; per-micro digests count exactly
the new one. The list keeps duplicates and each recorded digest excuses ONE entry, the way
the prune removes one entry per count, so a third identical entry that settles after a
half-finished apply is counted once.

A micro's identity is its claim, its _item_ts and its outcome. The outcome is part of it
because 7 of the 30 entries in a measured live slot shared a (claim, _item_ts) pair, so
claim plus timestamp cannot tell a settled micro from its still-pending twin.

## Why total_all_time is derived, and sessions_with_micros is keyed by --cycle-id

g-115-2439: total_all_time = confirmed_all_time + corrected_all_time + pending_now,
recomputed on every apply. `total += batch total` counts a carried pending micro again on
every pass that re-batches it. merge_pipeline_meta keeps the maximum of a numeric key across
boxes, so a derived total that falls (the pending count shrank) can be pulled back up by an
older copy until the next apply recomputes it. That is how the stats were merged before this
change, not a new behavior.

sessions_with_micros counts reflect cycles that had micros. A cycle can run the batch twice
(a settle at its close is followed by a second pass), so counting passes would count the
cycle twice. The caller names the cycle with --cycle-id, the stored token remembers the last
cycle id this agent applied, and the counter rises only when the id differs. The id is
required with --apply because a default (the date, a counter) would silently change what
"one cycle" means: the caller knows its cycle, the script does not. last_session_stats
describes the latest pass, as it did when the caller wrote it by hand.

A recurring goal passes <goal-id>-occ<N>, because its occurrence is the cycle. Any other
reflect passes reflect-<agent>-<UTC date>T<HHMM>, fixed at the first pass of the cycle and
reused on its second. The script takes 1-80 characters from A-Z a-z 0-9 . _ : - and refuses
anything else before it reads a store.

## Why the prune re-reads the slot and is compare-and-set fenced

batch-micro reads the slot once, at the start. Between that read and the prune a concurrent
writer can append a micro. Writing back "the first read minus the counted micros" would
erase that append. So the prune reads the slot again and removes each counted identity at
most as often as it was counted (a multiset: two identical entries do not both vanish for
one count). It writes only if the slot's write counter, read BEFORE the slot, is unchanged:
wm-set.sh --expect-update-count answers a stale token with rc 9 and writes nothing. A
refused write repeats the read-compute-write, three times, then fails as slot_busy without
touching the counters, which are already counted, so the same command run again finishes.
The read-back asks only that the slot BEGINS with the entries written: an append that lands
after the write is not a mismatch, a dropped, reordered or re-valued entry is.

micro-settle uses the same fence for the same reason, one write for any number of decisions.

## Why a missing stats object is refused and an empty one needs --init-stats

guard-1641: an absent count is not a zero count. If pipeline meta has no
micro_hypothesis_stats object (stats_key_absent), or a stored counter is not a non-negative
integer (stats_counter_unreadable), starting from zero would write a plausible lifetime
total over a lost one. The empty object is the one honest "first apply in this world", and
it is accepted only with --init-stats, so the first apply is a stated act.

## Why unrecognised outcomes stay in the slot

rb-7837 and guard-4695: batch-micro partitions micros into confirmed, corrected and
unresolved, and a partition with no residual drops an outcome outside that set (EXPIRED, a
typo, a value some other writer invented) from every count. The old pending-only writeback
then deleted it. The batch now reports the residual (unrecognised, flag
unrecognised_outcomes) and the writeback keeps it, because deleting a record nobody counted
is the one irreversible choice in this flow. Outcome comparison is case-insensitive on both
sides of every comparison (guard-4695).

## Why micro-settle exists

Step 1.5 (settle micros whose resolves_when signal has been observed) used to end with a
whole-array write of the slot from the caller's memory of it: the lost-append race above,
taken by every settle. micro-settle changes only the entries a decision names. A claim
prefix must match exactly one unsettled micro (ambiguous, no_match and already_settled are
refusals that write nothing), an empty evidence string is refused (a settlement with no
evidence is a guess), surprise is stamped by the same function the batch uses, and every
other entry and every _item_ts stays as it was.

## What it deliberately does not do

- No role check. It reaches what the hand procedure reached. Which Body runs a reflect
  cycle is the loop's phase split (`worker_execute.py phases`), not this script's decision.
- No Python CLI fallback. Pipeline meta and the working-memory slot are daemon-only stores;
  the script reaches them through their wrappers by subprocess, with the bash resolver
  guard-580 requires, and the tests replace those seams
  (`.claude/rules/no-python-cli-fallback.md`).
- Without `--enqueue` and `--journal` it touches neither the encoding queue (Step 3) nor the
  journal (Step 5); Step 4's command passes both. The queue items go first, while the micros
  they are made from are still in the slot, so a failed append loses none: the re-run queues
  the rest and then applies. The journal block goes last, once the counts are durable.

## Residual risks

- Pipeline meta is replaced whole, one flat key per request. The daemon serializes requests,
  not the read-then-write pair, so two agents applying within about a second can lose one
  update. The stats read-back narrows the window and a mismatch fails before the prune, but
  a write landing after the read-back is not seen. Closing it needs a conditional update in
  the daemon's meta endpoint.
- merge_pipeline_meta keeps the content-larger of two dicts when boxes disagree on a
  non-numeric key, so last_apply_by_agent can keep the larger copy and not the newer, and can
  drop another agent's token. The cost is one recount of a half-finished apply, only when
  boxes diverged and an apply was interrupted.
- wm prune drops any micro whose outcome is not null once its _item_ts is older than
  item_stale_minutes.micro_hypotheses (180 minutes in core/config/memory-pipeline.yaml on
  2026-12-17), counted or not, and _item_ts is the filing time, not the settling time. A
  settled micro that is old enough is therefore exposed between the settle and the apply, the
  same window the hand procedure had, so the apply follows the settle in the same cycle. A
  micro kept for an unrecognised outcome is exposed the same way: the flag is the signal to
  correct its outcome first.
- merge_pipeline_meta merges the counters by numeric maximum (g-115-2433), not by sum. Two
  boxes that count different micros between syncs keep the larger count. The apply assumes
  one counting box per sync interval, as the hand procedure did.

## Cross-references

- guard-5959 - the old caller's order and the double count it produced
- guard-1641 - an absent count is not a zero count
- guard-4695, rb-7837 - outcome case, and the partition with no residual
- guard-580 - never a bare "bash" argv[0] from Python
- g-115-2439 - the counted-once contract (derived total, counted-once)
- g-378-18801 - the goal that closed gap-248 with this extension
- `core/config/rationale/reflect-on-outcome.md` - sibling rationale for the Batch Micro mode
- `core/scripts/tests/test_reflect_bookkeeping_apply.py` - the flow against an in-memory model
- `mind_api/tests/test_wrapper_reflect_bookkeeping_apply.py` - the flow through the real
  wrappers and an in-process daemon
