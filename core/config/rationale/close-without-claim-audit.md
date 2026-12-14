# Rationale: Close Without Claim Audit

Referenced from `core/scripts/iteration-close.sh` (`_audit_cross_lane_close`) and `core/scripts/goal-store-resolve.py`
(`--cross-lane-close`). Why a verify close of a goal routed to another agent, which the closing session never
claimed, is permitted and logged rather than refused.

## Why the gap existed (g-115-8442)
A claim of a goal routed to another agent is refused (`cross_lane_refused`), and an override is audited at the
claim as a `capability-route-gate` row in `override-bypass-ledger.jsonl`. Three other doors guard the lane after
that, and none of them is the verify close: the takeover guard on `update-goal` covers only `status in-progress`
and `claimed_by` writes (its own comment says a completed write is unaffected, to keep rb-428 sweeps working),
`_nonholder_claim_warning` is called from `complete_by` and `release` only, and `claim()` is the only refuser.
`iteration-close.sh --phase verify` writes `status completed` through `update-goal`, so a session whose claim was
refused for lane could still work the goal and close it, and nothing recorded that. The filing (2026-08-31)
measured exactly that sequence on one goal.

## Why permit and log, not refuse
The only live instance found (2026-12-14) was legitimate. The live queue held 682 completed goals (completed_at
2026-11-24 to 2026-12-14). 673 carry `completed_by`; 12 of those carry no executor stamp, and 1 of the 12 was
routed away from its closer: a unit that read a second laptop's disk, which only the closing agent's box could
reach. A refusal would have stranded work no other agent could finish. The other closers that never claim are
also sanctioned: the `--drain` completed-not-closed drain, a partner finishing another agent's abandoned unit
(rb-7150), and the sweeps that mutate foreign-lane goals by design. The takeover guard's comment records the same
trap as the g-115-744 over-fix. A row costs one append and a refusal costs the work, so the close stays permitted
and becomes visible.

## Why this predicate: never touched AND routed away
"Never touched" is neither `claimed_by_sid` nor `executed_by_sid` naming the closing session. The executor stamp
is what shows a claim after the close, because the terminal transition pops the claim pair (guard-151) and the
stamp survives (g-115-5365). The Mind/Body split is NOT a signal: a worker executes and a reducer closes in the
correct steady state, and both are the same agent name. "Routed away" is `aspirations.routes_away_from`, the
claim gate's own predicate, so `either`, the agent itself and an off-roster sentinel never count. Together they
select 1 close in 673 over 20 days, where "any close with no claim" selects 12, mostly hand and assistant closes.

## Why the same ledger row, and why after the write
The row is the cross-lane claim row (`gate: capability-route-gate`, `context.agent_claiming`, `context.intended_agent`)
with `context.via: "iteration-close verify"`. The ledger held 214 such rows on 2026-12-14, and
`override-ledger-consume.py` already clusters them as cross-lane coordination, so the routing-table reading
("this agent keeps doing that agent's work") covers both doors with no new gate id and no consumer change. The
call sits after the status write: a write that fails aborts `do_verify` under `set -e` first, so only a close
that landed is logged.

## What it does not cover
It audits the verify door only (guard-6129: two doors, one audit row, so zero rows is the expected reading for
the unaudited door). A hand `update-goal status completed` (guard-7587 forbids it), a `complete-by` from the
completion script, a sweep or a daemon-direct post writes no row. It records who closed what; it says nothing
about whether the close was right.

## Cross-references
- g-115-8442 — the Investigate goal; g-115-5365 — the executor stamp; g-115-3176 — `_nonholder_claim_warning`
- rb-7150 — verify-and-close of a partner's abandoned goal; guard-6129 — one audit row for two doors
- `core/config/conventions/gate-overrides.md` — the ledger sources list
- `core/scripts/tests/test_cross_lane_close_audit.py` — the pin
