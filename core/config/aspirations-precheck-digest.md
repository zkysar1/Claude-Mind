# Aspirations-Precheck Digest — the bodies of the phases the entry battery runs

Loaded by `core/scripts/load-precheck-digest.sh`. Holds the PROSE of the
deferrable-tier precheck phases: measured markers, parse-shape warnings,
incident traces. Extracted by g-115-6583.

**The chain skeleton did NOT move.** Every `## Phase` header, every budget
`meter check`, and every `IF decision == "drop" ... continue to Phase Y`
line stays in the SKILL.md, because those are control flow — moving them
breaks the drop-branch chain that `test_precheck_phase_chain.py` pins (and
did break it, in this goal's first attempt). The always-run and medium lanes
the entry battery runs came later (second part, below); the cadence battery and
the completed-not-closed drain still stay inline.

---


## Phase 0.5b.6


Rationale (WHY parent-supersession sweep): `core/config/rationale/precheck-gates.md` (g-268-10, rb-842)

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check parent-supersession-sweep)
Bash: bash core/scripts/parent-supersession-sweep.sh --max-age-hours 24 --min-siblings 2 --apply
# Iterates world + agent queues. For each Apply:-parent with reference
# timestamp + ≥2 superseding Design/Apply siblings (sprint-scope only),
# marks parent status=completed with outcome_note "superseded by sibling
# decomposition". Single-writer, idempotent, fail-quiet — same pattern as
# defer-recheck.sh.
# Metrics log: <WORLD_PATH>/parent-supersession-sweep-metrics.jsonl
```


## Phase 0.5b.7


Rationale (WHY unblock-parent-status sweep): `core/config/rationale/precheck-gates.md` (g-250-73, rb-908)

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check unblock-parent-status-sweep)
Bash: bash core/scripts/unblock-parent-status-sweep.sh --apply
# (engine: core/scripts/unblock-parent-status-sweep.py behind the wrapper)
# Iterates world + agent queues. Each open "Unblock:" with a terminal parent
# is marked skipped: "parent resolved without action needed", or "parent
# resolved; this Unblock was worked" when it has execution history (g-306-510).
# Single-writer, idempotent (outcome_note prefix check), fail-quiet —
# same rb-428 pattern as defer-recheck.sh /
# parent-supersession-sweep.sh.
# Metrics log: <WORLD_PATH>/unblock-parent-status-sweep-metrics.jsonl
```


## Phase 0.5b.8


Rationale (WHY routing-audit target-status sweep): `core/config/rationale/precheck-gates.md` (rb-1478)

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check routing-audit-target-status-sweep)
Bash: bash core/scripts/routing-audit-target-status-sweep.sh --apply
# Iterates world + agent queues. For each pending/in-progress routing-audit goal
# (discovered_by=post-decompose-routing-audit OR origin_signal/title routing-*)
# with a parseable TARGET id whose target.status is terminal, marks the audit
# goal status=skipped with outcome_note "routing-audit target resolved without
# action needed (target_id=<X>, target.status=<Y>)". Single-writer, idempotent
# (outcome_note prefix check), fail-quiet — same rb-428 pattern as
# unblock-parent-status-sweep.sh / parent-supersession-sweep.sh.
# Metrics log: <WORLD_PATH>/routing-audit-target-status-sweep-metrics.jsonl
```


## Phase 0.5b.9


Rationale (WHY credential-defer conservative guard): `core/config/rationale/precheck-gates.md`

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check credential-defer-recheck)
Bash: bash core/scripts/credential-defer-recheck.sh --apply
# Scans world + agent queues. For each pending/in-progress goal with
# defer_reason starting "human_blocked:" that is older than max_age_hours (2h):
#   1. Extract env-var key from defer text using conservative pattern set
#      (explicit env-read.sh has KEY > credential KEY > env var/key KEY > fallback)
#   2. If no key extractable → skipped_no_key (human-only defer, never cleared)
#   3. Run: bash core/scripts/env-read.sh has <KEY> → exit 0 means present
#   4. If key still absent → skipped_probe_fail (defer stays)
#   5. If key now present → clears defer_reason via aspirations.py update-goal
# Also re-probes expired credentials-required blocker_refs (g-115-3172; goal-schemas.md).
# Metrics log: <WORLD_PATH>/credential-defer-recheck-metrics.jsonl
# JSON output: {"scanned":N, "eligible":N, "skipped_no_key":N,
#               "skipped_probe_fail":N, "cleared":N, "would_clear":[...],
#               "details":[...]}  (+ blockers_* keys: see script)
```


## Phase 0.5b.10


Rationale (WHY defer-drift detective): `core/config/rationale/precheck-gates.md` (2026-06-12 asp-304 incident)

SELF-CONTAINED --apply (rb-428 family, g-115-11720): the SCRIPT files at most
ONE re-gate Investigate naming the drifted ids no open audit names, and closes
moot audits (every listed goal quiet; g-378-15802). The LLM only surfaces the
output. Dedup and retirement rules: the defer-drift-check.py docstring.

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check defer-drift-check)
Bash: bash core/scripts/defer-drift-check.sh --apply --output json
Parse drift_count + drifted[] + uncovered_ids + investigate_filed + audits_retired.
IF audits_retired: Output: "▸ defer-drift: closed {len(audits_retired)} moot audit goal(s)"
IF drift_count == 0:
    continue silently to Phase 0.5b.11   # the clean, common case
ELSE:
    Output: "▸ ⚠ DEFER-DRIFT: {drift_count} goal(s) with a PAST deferred_until + structured-defer marker (deferred_readiness pollution risk)"
    FOR EACH d in drifted[:5]:
        Output: "    {d.goal_id} ({d.source}): deferred_until={d.deferred_until} {d.hours_past}h past | {d.defer_prefix} | pc={d.precondition_status}"
    IF investigate_filed:
        Output: "    → filed re-gate Investigate {investigate_filed} (uncovered={len(uncovered_ids)}) — re-gate each by judgment, each pc= status has its action in that Investigate (route lane-owned goals to their owner, do NOT appropriate)"
    ELIF uncovered_ids is empty:
        Output: "    → all drifted goals already named by an open re-gate audit (per-member dedup — no duplicate filed)"
    # No LLM filing here — the --apply flag already filed-or-deduped bash-side
    # (drift-proof, the whole point of g-115-2595). Continue to Phase 0.5b.11.
```


## Phase 0.5b.11


Rationale (WHY reason-less-blocked sweep): a `status=blocked` goal with an EMPTY
Blocker Reference Schema — `blocker_ref` None, `blocked_by` [], `defer_reason`
None — escapes EVERY existing guard. `gates/blocker_ref.py` validates a
blocker_ref's structure only when it is paired with a defer_reason;
`blocker-create-gate.py` fires at CREATE time (these goals flip to blocked LATER
via a direct status update); `blocker-recheck.py` only re-probes goals that HAVE
a blocker. So when a peer-dependency blocker completes, nothing auto-unblocks the
dependent — it strands invisibly (canonical: g-115-2198-b / g-115-2200 stranded
~2 days until felt-sense RAW-read the queue; surfaced by g-115-2591).

SELF-CONTAINED --apply (rb-428 family; sibling of 0.5b.10 — both moved to
script-owned filing in g-115-11720). The SCRIPT files ONE deduplicated reconcile
Investigate itself (dedup by the SAME active read that finds the blocked goals
— guard-487 fail-closed, guard-383 fatal-on-read-error so it can never file
blindly) when reason-less goals exist and at least one is UNCOVERED. Dedup is
PER MEMBER (audit_open_coverage — the shared naming-surface rule): an open
audit suppresses a filing for a flagged id only if it NAMES that id in its
title or description; the old any-open-audit suppression was the same
class-keyed latch the defer-drift lane had (g-115-5132). The LLM's ONLY job
here is to surface the WARN — do NOT compose or file the Investigate (the
`--apply` flag already did, bash-side). This is deliberate: the exact failure
g-115-2595 fixes is LLM-discretionary steps drifting (guard-616/rb-616), so the
filing must be bash-enforced, not left to LLM memory.

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check reason-less-blocked-check)
Bash: bash core/scripts/reason-less-blocked-check.sh --apply --output json
Parse reason_less_count + reason_less[] + uncovered_ids + investigate_filed + open_audit_goal_id.
IF reason_less_count == 0:
    continue silently to Phase 0.5b.12   # the clean, common case
ELSE:
    Output: "▸ ⚠ REASON-LESS-BLOCKED: {reason_less_count} status=blocked goal(s) with an EMPTY Blocker Reference Schema (no blocker_ref / blocked_by / defer_reason) — invisible to selection, blocker-recheck, AND quiescence"
    FOR EACH e in reason_less[:5]:
        Output: "    {e.goal_id} ({e.source}) [{e.aspiration_id}] intended={e.intended_agent}: {e.title}"
    IF investigate_filed:
        Output: "    → filed reconcile Investigate {investigate_filed} (uncovered={len(uncovered_ids)}) — reconstruct each real blocker into blocked_by/blocker_ref, OR unblock to pending if the premise is gone (route lane-owned goals to their owner, do NOT appropriate)"
    ELIF uncovered_ids is empty:
        Output: "    → all flagged goals already named by an open reconcile audit {open_audit_goal_id} (per-member dedup — no duplicate filed)"
    # No LLM filing here — the --apply flag already filed-or-deduped bash-side
    # (drift-proof, the whole point of g-115-2595). Continue to Phase 0.5b.12.
```


## Phase 0.5b.12


The exact COMPLEMENT of 0.5b.11 above. That sweep finds blocked goals carrying NO
block signal; this one finds blocked goals whose signals are all PRESENT and all
SATISFIED — a goal is in exactly one of the two populations, never both. Together
they close the `blocked_by`/`blocker_ref` half of the block surface, which the
whole `defer_reason` sweep family (0.5b.3/0.5b.4/0.5b.9/0.5b.10) cannot see.
Canonical cost: g-335-144 sat blocked 7 days after its dependency completed,
found by hand via felt-sense; measured again at first run — g-350-36 had sat
blocked 6.7 days while its only block signal completed ~1.5h after the block was
set.

DETECTIVE ONLY — no `--apply`, unlike 0.5b.11 (deliberate, not an omission).
Three reasons: the population is tiny (2 eligible fleet-wide at first run) so
automation buys little while a wrong auto-unblock is expensive; most hits are
lane-owned by another agent, and unblocking their goal appropriates their queue;
and a passed `expires_at` means the block record FAIL-OPENED per the TTL, which
is NOT proof the premise cleared. Escalate to `--apply` only if the population
grows. Read `resolution_basis` before acting: `referent_terminal` is strong
evidence, `ttl_expired` only means the record aged out.

ROUTING IS NOW MECHANICAL (g-115-3414) — do NOT hand-post the lane routing.
`--post-routing` makes the SCRIPT drop the coordination-board breadcrumb for each
non-suppressed hit, and scan the board first so a hit another agent already
routed inside `--cooldown-hours` (default 24) is skipped. This is the same
shared+durable board-breadcrumb cooldown the siblings 0.5b.1b
(inbox-alert-age-check, g-115-1533) and 0.5b.2b (handoff-aging-check,
g-115-1531) use — not a new mechanism.

Why it was needed: this phase is detective-only, so the routing decision — and
therefore the dedup burden — sat with the LLM. Every agent runs precheck every
iteration and a hit stays surfaced until its LANE OWNER acts, so the same
unchanged goals were routed once per agent per round. Measured: 7 posts from
3 agents over ~29h on goals that never changed; g-250-03-c alone accumulated 35
board mentions. Every post was individually CORRECT under the lane rule — the
rule is right, the missing piece was the cooldown.

`--post-routing` does NOT weaken the detective-only posture. It posts a
breadcrumb and mutates no goal; that is why the flag is not called `--apply`,
which everywhere else in this sweep family means "mutate goals".

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check blocked-signal-resolution-check)
Bash: bash core/scripts/blocked-signal-resolution-check.sh --post-routing --output json
Parse all_resolved[] + disagreement[] + dangling_ref[] + undecidable[],
plus routing_suppressed_count / routing_eligible_count / routing_posted[] /
routing_post_failed[] / routing_cooldown_degraded.
IF routing_cooldown_degraded is true:
    Output: "▸ ⚠ ROUTING COOLDOWN DEGRADED — the board read failed, so the sweep fails OPEN and may re-route a hit a partner already routed. The suppression count below is not a measurement."
    # Fail-open is deliberate: a cooldown that failed CLOSED would silence
    # routing on a transient board fault, turning a plumbing error into
    # invisible blocked work — the exact failure this phase exists to surface.
IF all four lists are empty:
    continue silently to Phase 0.5b.13   # the clean, common case
ELSE:
    # SURFACING IS UNCONDITIONAL — the cooldown gates the outbound BOARD POST
    # only, never these lines. The stdout line is how the RUNNING agent learns
    # the state, and suppressing it would hide the finding from the one agent
    # positioned to act on it.
    FOR EACH e in all_resolved[:5]:
        Output: "▸ ⚠ UNBLOCK-ELIGIBLE: {e.goal_id} ({e.source}, intended={e.intended_agent}) blocked {e.days_blocked}d — every block signal resolved [{e.resolution_basis}]: {e.blocker_ref_why}"
    FOR EACH e in disagreement[:3]:
        Output: "▸ SIGNAL DISAGREEMENT: {e.goal_id} blocked {e.days_blocked}d — blocked_by resolved={e.blocked_by_resolved} but blocker_ref resolved={e.blocker_ref_resolved}. Do NOT unblock; reconcile the stale half instead."
    FOR EACH e in dangling_ref[:3]:
        Output: "▸ DANGLING BLOCK REF: {e.goal_id} blocked {e.days_blocked}d — {e.blocker_ref_why}. Confirm ABSENT in its home world before removing."
    IF routing_suppressed_count > 0:
        Output: "▸ routing: {routing_suppressed_count} hit(s) already routed by an agent within {routing_cooldown_hours}h — breadcrumb suppressed, not re-posted"
    IF routing_post_failed is non-empty:
        Output: "▸ ⚠ routing breadcrumb FAILED for {routing_post_failed} — those hits will re-route next iteration (no cooldown record was written)"
    # Route by lane, do NOT appropriate (guard-1007 family): a hit whose
    # intended_agent is another agent is now routed by the SCRIPT's breadcrumb —
    # do not also hand-post it, that is the duplication this fix removed. Only
    # an `either`/self-routed hit may be unblocked by this agent, and only after
    # re-probing a `ttl_expired` basis.
```


## Phase 0.5b.13


Lane B of the reclaim duty (`.claude/rules/reclaim-routed-work.md`). The sweeps
above all test the PREMISE axis — is the blocking condition still true? This
phase tests the population those sweeps keep returning "still true" on, and asks
the question none of them ask: has this been frozen so long that the ROUTING
itself deserves re-derivation?

Why it exists: `audit-deferred-defers.py` shipped with no bash wrapper and NO
call site in any loop phase — built, verified-to-exist by a presence-only
`/verify-learning` check, and never once invoked. A sweep with no call site is
indistinguishable from a sweep that always returns clean. Both were fixed
2026-07-29: the wrapper landed, and its classifier stopped stamping every
structured-prefix defer "genuine" unconditionally (72.5% of the live queue took
that early return, hiding defers frozen 83 and 95 days).

DETECTIVE ONLY — no `--apply` (same reasoning as 0.5b.12): most hits are
lane-owned by another agent, and clearing their defer appropriates their queue.
Read the `stale-structured` evidence as a TRIGGER to re-derive, never as a
verdict that the defer is wrong (rule 3 — age selects what to re-check first,
it never by itself justifies closing anything).

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check reclaim-defer-audit)
Bash: bash core/scripts/audit-deferred-defers.sh --output json
Parse records[]; select those whose evidence contains "stale-structured", plus
all category=="c" (narrative-only) records.
IF both selections are empty:
    continue silently to Phase 0.5b.14   # the clean, common case
ELSE:
    FOR EACH e in stale_structured[:5]:
        Output: "▸ ⚠ STALE DEFER: {e.goal_id} ({e.src}) [{e.asp_id}] frozen {age} — well-formed prefix, but re-derive BOTH axes (premise still true? reason still valid?): {e.title}"
    FOR EACH e in narrative_only[:3]:
        Output: "▸ ⚠ NARRATIVE DEFER: {e.goal_id} ({e.src}) — defer reads as excuse, not structural block: {e.title}"
    # Route by lane exactly as 0.5b.12: another agent's hit gets a coordination
    # board post naming the goal id + evidence; only an `either`/self-routed hit
    # may be re-derived and cleared by this agent, and only on fresh evidence.
```


## Phase 0.5b.14


Lane P of the reclaim duty. The largest SILENT accumulator in the queue: a goal
carrying `participants: [agent, user]` still looks like agent work and never
appears in any blocked tally, so no existing sweep or dashboard surfaces it as
routed-away. Measured 2026-07-28: 29 non-terminal goals carried `user`, the
oldest 73 days, with zero sweep covering the population.

`audit-user-to-agent.py` is the lane-P tool. It had the same orphan shape as
lane B — its only live references were a doc and a presence-only verification
check — AND it was blind to the population it existed to drain: the
`participants == ["user"]` EXACT-match predicate had a live candidate set of
**zero** (one goal in the fleet matched, and that goal was a deliberate park
the audit correctly refuses to touch). Correct routing caused the blindness:
`capability-before-user.md` tells the fleet to file `[agent, user]` whenever
both legs are real, so the creation-time gate working as designed produced
exactly the population the audit-time tool could not see. Widened 2026-07-29
to `"user" in participants`, matching what the creation-time advisory
(`gates/user_leg_scope.py`) always tested.

Two lanes now run, and they ask OPPOSITE questions:

- **PROMOTE** (`participants == ["user"]`) — "should the AGENT be involved?"
  Answered by the capability gate. `--apply` mutates. Safe: it only widens
  participants, never removes one.
- **DROP** (`user` alongside others) — "is the USER still needed?" The gate
  CANNOT answer this: agent capability says nothing about whether the human
  leg is discharged. Decidable only when the leg was declared, via
  `user_leg_scope` joined against the `## Standing User Grants` table. **Reports
  only, never mutates** — removing the human is a one-way door inside the loop,
  and the field is populated on a minority of goals.

Read `undeclared` and `scope-unrecognized` as the lane's findings: no grant can
match either, and the remedies differ (backfill, or reconcile the vocabulary;
`core/config/rationale/user-leg-scope-verdict-split.md`). `grants no goal can key
to` is the mirror. Both are `.claude/rules/reclaim-routed-work.md` rule 4 at the
two tables that must converge.

DETECTIVE ONLY here — `--apply` stays a deliberate operator action because it
mutates goals across every agent's queue, not a per-iteration automatic one.

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check reclaim-user-participant-audit)
Bash: bash core/scripts/audit-user-to-agent.sh --output json
# JSON, not the text report, because the branches below address named fields:
# promote_lane.reclassified / drop_lane.verdicts / drop_lane.counts /
# grants.unkeyed. Reading fields the output does not name is how pseudocode
# rots into decoration.
# Never treat an empty PROMOTE plan as a clean sweep — on the live queue that
# lane is legitimately empty while the drop lane has 28 goals to report.
FOR EACH v in drop_lane verdicts where verdict == "grant-covered" (max 5):
    Output: "▸ ⚠ DROP `user`: {v.goal_id} — {v.grants} already covers scope '{v.user_leg_scope}': {v.title}"
    Output: "    → drop `user` from participants; close outright if the agent leg is also done"
FOR EACH e in promote plan[:5]:
    Output: "▸ ⚠ RECLAIMABLE [user]-only goal: {e.goal_id} ({e.source}) — capability gate matched '{e.matched_capability}': {e.title}"
IF promote plan non-empty:
    Output: "    → run `bash core/scripts/audit-user-to-agent.sh --apply` to promote"
IF undeclared count > 0:
    Output: "▸ {N} [agent, user] goal(s) never declared a user_leg_scope — they cannot be re-derived until backfilled"
IF scope-unrecognized count > 0:
    Output: "▸ {N} [agent, user] goal(s) declare a user_leg_scope outside the vocabulary — reconcile it, do NOT backfill"
IF grants.unkeyed non-empty:
    Output: "▸ {N} standing grant(s) no goal can key to — reword the scope head to use the user_leg_scope vocabulary"
IF nothing in any of the five buckets:
    continue silently to Phase 0.5b.15
```


## Phase 0.5b.15


The defer-recheck family clears a defer by RE-RUNNING something (0.5b.4 a capability's
canonical script, 0.5b.9 the credential class, 0.5b.3 a structured precondition). A
`human_blocked` defer has no script to run — a HUMAN MESSAGE satisfies it — so it falls
through all of them.

Rationale (WHY the lane exists, why 0.5b.9 does not cover it, why a partial read is never "clean"): `core/config/rationale/precheck-gates.md` (g-115-4265)

DETECTIVE ONLY — no `--apply`, by design. guard-1249: "match the probe to the DEFER'S
PREMISE, not to the resource it names ... never batch-clear several defers naming the
same external resource on a single probe." A keyword join proves a message MENTIONS a
goal, never that it GRANTS the blocking condition (3 of 8 defers once named one host).

Read `confidence`, never mere presence. The seven signals demand DIFFERENT actions,
and the two deterministic ones demand OPPOSITE ones:

| signal | confidence | what it means | action |
|---|---|---|---|
| `pq_answered` | deterministic | the pq cited by `blocker_ref` or `pq:` (not prose) reads answered/resolved, closed by a non-agent | re-derive; per-CITATION, not per-LEG: one answer does not discharge several legs (g-326-191) |
| `pq_closed_by_agent` | none | as `pq_answered`, but an agent closed it | NOT a human grant (g-115-11645) |
| `pq_retired` | deterministic | the cited question was WITHDRAWN | the OPPOSITE: the clearing path is dead, so the defer cannot be satisfied as written. Re-premise or re-file; never a grant |
| `board_directive` | heuristic | a board post newer than the defer names this goal | a human SPOKE about it. Open the post; never act on this alone |
| `pq_missing` | none | the cited `pq-` id is in no store (complete map) and the defer is younger than the eviction window | nothing arrived; the citation is broken. Confirm the block is filed (guard-1197) |
| `pq_evicted_or_missing` | none | as `pq_missing`, but the defer is older than the goal-eviction window (72h) | NOT a broken citation: a closed question goal is evicted after the window. Read the decisions channel (`board-read.sh --channel decisions --since 720h`) first (g-115-13149) |
| `pq_unverifiable` | none | the cited `pq-` id is absent from what was read, and the pending-question map is INCOMPLETE (`errors` names the failed read) | NOT a finding: the sweep could not look. Re-run when the source is back (g-115-4265) |

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check human-blocked-defer-join)
Bash: bash core/scripts/human-blocked-defer-join.sh --output json
Parse verdict + errors[] + records[] + shared_premise_clusters.
# `errors` is read on EVERY branch: verdict "partial" = a source failed, so what it held is unknown, never absent.
# `records` < `human_blocked_defers` is NORMAL (a defer with no signal has no record), not a lost row.
IF verdict == "unreadable":
    Output: "▸ ⚠ HUMAN-BLOCKED JOIN UNREADABLE: {errors} — this is NOT a clean sweep (rb-245)"
ELIF verdict == "clean":
    continue silently to Phase 0.5b.16   # the common case
ELSE:   # "hits" or "partial"
    IF verdict == "partial":
        Output: "▸ ⚠ HUMAN-BLOCKED JOIN PARTIAL: {errors} — the records below are what the readable sources showed; the failed source is NOT reported as empty"
    FOR EACH k, v in shared_premise_clusters.items():
        Output: "▸ SHARED PREMISE: {v} defers name '{k}' — guard-1249: probe each premise separately, never batch-clear the cluster"
    FOR EACH r in records where best_confidence == "deterministic" (max 5):
        Output: "▸ ⚠ DEFER SIGNAL ARRIVED: {r.goal_id} ({r.source}, intended={r.intended_agent}) — {signal names}: {r.title}"
    FOR EACH r in records where best_confidence == "heuristic" (max 3):
        Output: "▸ defer mentioned on the board: {r.goal_id} — open the post before concluding anything: {r.title}"
    FOR EACH r in records where best_confidence == "none" (max 3):
        IF "pq_missing" in the signal names:
            Output: "▸ BROKEN CITATION: {r.goal_id} — its defer cites a pq that exists in no agent's file; nothing arrived. Confirm the block is really filed (guard-1197)"
        ELSE:   # pq_unverifiable or pq_evicted_or_missing
            Output: "▸ citation unverified: {r.goal_id} — its defer cites a pq the sweep could not find or look for (see errors; or the defer outlived the goal-eviction window, so the answer may be evicted — read the decisions channel); NOT a broken citation"
    # Say what each bucket IS: a `none` record must not wear the heuristic line.
    # Route by lane exactly as 0.5b.12/0.5b.13: a hit whose intended_agent is
    # another agent gets a coordination board post naming the goal id + the
    # evidence. Only an `either`/self-routed hit may be re-derived by this agent,
    # and only after reading the cited pq or post — never on the join alone.
```


## Phase 0.5b.16


Walks the `blocked_by` GRAPH. Every sweep above it inspects a single EDGE, so a
two-goal ring (X blocked_by Y, Y blocked_by X) passes all of them at once —
each edge is individually well formed and nothing looks at the shape they make
together. Filed from ZDS-Mind off a live incident that froze one aspiration at
71.8% and was found only by dumping every blocked goal beside its `blocked_by`
and reading the list by hand.

Why it is NOT folded into 0.5b.12, which already loads exactly these records:
that sweep scans `status=blocked`, and **guard-1690 names that filter as a DEAD
ZONE** — a goal left `pending` or set `skipped` while holding a live
`blocked_by` is invisible to 0.5b.11 and 0.5b.12 both. This sweep scans EVERY
non-terminal goal regardless of status. Measured at first run (2026-08-09):
8,809 goals scanned, 26 carry live edges, of which only a minority are
`status=blocked` — folding it in would have inherited a filter hiding most of
the population.

DETECTIVE ONLY — no `--apply`, and this one is not a "grow the population
later" call like 0.5b.12's. Breaking a cycle means deciding WHICH edge is
wrong, which is a judgment about intent rather than shape: in the founding
incident the goal made to wait opened its description with the words
"PREREQUISITE for", recoverable only by reading the goals. An automatic break
would pick a victim arbitrarily *and look like a normal unblock while doing
it* — the same failure mode as the 48h dependency fail-open this sweep exists
to pre-empt.

READ THE POPULATION, NOT JUST THE VERDICT. `cycles_found: 0` beside
`goals_scanned: 0` is a sweep that scanned nothing, not a clean queue — the
payload always carries `goals_scanned` / `goals_with_edges` / `edges_total` so
the zero is falsifiable (rb-245, guard-1922). `archive_degraded: true` means
the archive read failed, so treat `dangling_edges` as unreliable that run
(guard-1890: a COMPLETED-then-ARCHIVED dependency is otherwise
indistinguishable from one that never existed).

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check dependency-cycle-check)
Bash: bash core/scripts/dependency-cycle-check.sh --output json
Parse cycles[] + dangling_edges[] + goals_scanned + archive_degraded.
IF goals_scanned == 0:
    Output: "▸ ⚠ DEPENDENCY-CYCLE SWEEP SCANNED ZERO GOALS — this is a read failure, not a clean queue"
ELIF cycles[] and dangling_edges[] are both empty:
    continue silently to Phase 0.5b.17   # the clean, common case
ELSE:
    FOR EACH c in cycles[:5]:
        Output: "▸ ⚠ DEPENDENCY CYCLE ({c.length}-goal{' SELF-LOOP' if c.self_loop else ' ring'}): " + " -> ".join(g.goal_id for g in c.goals) + " -> {c.goals[0].goal_id} — every goal in this ring is frozen and invisible to the selector AND to its blocked-work reporting."
        FOR EACH g in c.goals:
            Output: "      {g.goal_id} [{g.status}] {g.aspiration_id}: {g.title}"
    FOR EACH d in dangling_edges[:3]:
        Output: "▸ DANGLING DEPENDENCY: {d.goal_id} -> {d.missing_target} (absent from live AND archived queues) — can never auto-clear; repoint or remove."
    # Resolve by READING the goals, never by breaking the cheapest edge. The
    # direction is usually recoverable from the goals' own descriptions (a
    # goal calling itself a PREREQUISITE cannot depend on its dependent).
    # Route by lane exactly as 0.5b.12: a ring whose goals are intended for
    # another agent gets a coordination board post naming the goal ids and the
    # evidence — do NOT edit another agent's edges (guard-1007 family).
```


## Phase 0.5b.17


Surfaces OPEN goals whose backing hypothesis already reached a terminal pipeline
stage. Nothing else closes them: `hypothesis-discovered-overdue-sweep.py` handles
the INVERSE case (records orphaned in `discovered`) and never looks at goals; no
close logic anywhere keys on `stage==resolved`; and `goal-selector.py` reads
`hypothesis_id` for SCORING ONLY — so a goal whose question is already answered
keeps competing for selector attention, and its `priority` keeps working in its
favour. Measured: g-115-3668 sat 5 days after its hypothesis resolved and then
scored **rank 1 of 584**. The precheck Hypothesis Expiration Check does not cover
this — it fires on DATE (`now > resolves_by`), which is both later and wrong:
g-115-1983's `resolves_by` was three weeks out, and `expired` is exempt from
accuracy stats, so the mislabel is silently lossy.

DETECTIVE ONLY — no `--apply`, same as 0.5b.12, and for one reason stronger than
population size: closing on hypothesis stage ALONE would drop real work.
g-115-3668 carried a second obligation ("the other two open register rows should
be re-read in that light") that was satisfied by a DIFFERENT goal — verifying it
meant reading a register, not the hypothesis record. Read
`residual_scope_suspected` as a PROMPT TO READ, never a determination
(guard-2028).

READ `claimed_by` BEFORE ACTING ON ANY HIT. `intended_agent` is the routing
preference; `claimed_by` is who is executing it right now. At first run 27 of 31
hits were `intended_agent: either` (reads as "mine") while claimed by a LIVE
partner — so an intended-only reading points this agent at a partner's entire
working set. The script routes those to `board-post` for you; do not re-derive
the lane by hand from `intended_agent`.

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check hypothesis-terminal-goal-check)
Bash: bash core/scripts/hypothesis-terminal-goal-check.sh --output json
Parse hypothesis_terminal[] + hypothesis_dangling[] + scanned + degraded.
IF degraded is true:
    Output: "▸ ⚠ HYPOTHESIS-TERMINAL SWEEP DEGRADED (pipeline={pipeline_read_failed} goals={goal_read_failed}) — the counts below are a FLOOR, not a measurement"
IF scanned == 0:
    Output: "▸ ⚠ HYPOTHESIS-TERMINAL SWEEP SCANNED ZERO GOALS — this is a read failure, not a clean queue"
ELIF both lists are empty:
    continue silently to Phase 0.5b.18   # the clean, common case
ELSE:
    FOR EACH e in hypothesis_terminal WHERE e.action == "review-and-close" [:5]:
        Output: "▸ ⚠ HYPOTHESIS ALREADY {e.outcome}: {e.goal_id} ({e.source}, {e.priority}) still {e.status} {e.days_since_outcome}d after {e.hypothesis_id} reached {e.hypothesis_stage} (reflected={e.reflected}) — {e.title}"
        IF e.residual_scope_suspected: Output: "      residual scope suspected ({e.verification_outcome_count} outcomes, markers {e.residual_markers}) — READ the goal; the hypothesis may settle only part of it"
        IF e.reflected is false: Output: "      NOT reflected — closing may still owe reflection work"
    FOR EACH e in hypothesis_terminal WHERE e.action == "board-post" [:3]:
        Output: "▸ HYPOTHESIS TERMINAL (not my lane — {e.lane}, claimed_by={e.claimed_by}, intended={e.intended_agent}): {e.goal_id} — board post, never close (guard-1007)"
    FOR EACH e in hypothesis_dangling[:3]:
        Output: "▸ DANGLING HYPOTHESIS REF: {e.goal_id} -> {e.hypothesis_id} (absent from every stage) — can never auto-clear; repoint or remove."
    # This sweep is STATELESS (guard-1826): it re-surfaces the same hits every
    # iteration until the underlying goal changes. A hit is evidence the
    # condition HOLDS, never that it is UNREPORTED — before filing any goal or
    # board post about one, query by the goal id first (guard-2177).
```


## Phase 0.5b.18


The only lane that asks WHERE rather than WHEN: which frozen rows name a place,
and whether THIS box is it. Read the BRACKET, never a percentage — the share is
not regex-derivable (proved both directions; script docstring has the evidence).
`candidates` are rows to READ, not work to claim: a hostname can name the
blocker, a probe site, an exclusion, or spare capacity, and only a reader tells
which.

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check locus-sweep)
Bash: bash core/scripts/locus-sweep.sh --output json
Parse population + bracket + this_box.counts + this_box.candidates.
IF the command exits 2:
    Output: "▸ ⚠ LOCUS SWEEP CONTROL REGRESSED — the classifier is broken; the census is NOT a clean read (guard-2421)"
ELIF this_box.counts.candidate == 0:
    continue silently to Phase 0.5b.19   # the common case on most boxes
ELSE:
    Output: "▸ LOCUS: {population} deferred, locus-bound between {bracket.floor} and {bracket.ceiling}; {counts.candidate} name a locus THIS box satisfies"
    FOR EACH c in this_box.candidates[:5]:
        Output: "    {c.goal_id} ({c.band}) — {c.why}: {c.title}"
    # Route exactly as 0.5b.12: read the row before acting, and a candidate
    # claimed by another agent gets a coordination post, never a re-route.
```

## Phases 0.5b.19-0.5b.21: Three Detective Lanes (g-115-7871)

Same deferrable shape as 0.5b.10-0.5b.18 — meter-check, run, surface, route by
lane (guard-1007), never mutate another agent's goal. All three are DETECTIVE
ONLY. A finding is a stimulus, not a verdict (guard-4794). An empty or non-zero
result is a FAILED run, not a clean queue (guard-2298).
# Rationale (WHY each exists, the measured invocation mismatches, first-run counts):
#   core/config/rationale/precheck-orphaned-detectors.md

**The invocations below are measured, not inferred.** All three reject the
`--output json` their neighbours use; one has no `--json` flag at all (rb-538 —
verify at the parser whitelist, never by analogy with a sibling).

```
# 0.5b.19 self-blocked-defer-sweep — the PREMISE-axis lane the defer family lacks:
# 0.5b.3-0.5b.15 all re-probe an EXTERNAL condition, none asks whether the defer
# waits on anything external at all (reclaim-routed-work.md's RULE axis).
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check self-blocked-defer-sweep)
Bash: py -3 core/scripts/self-blocked-defer-sweep.py --json      # `--json`, NOT `--output json`
Parse band_counts + self_blocked_candidates[] (that IS the key — NOT `candidates`,
which the sibling lanes use; rows carry goal_id/src/asp_id/status/defer_set_at/
title/defer_reason and have NO intended_agent or why field. Verified against the
emitter 2026-08-26 — the rb-538 parser-whitelist check has an OUTPUT-SHAPE twin,
and naming sibling-lane keys here surfaces zero rows beside a non-zero count).
Only `self_blocked_candidate` is actionable; a large `exogenous:*` band is the
classifier working, not a backlog.
IF it is 0: continue silently to Phase 0.5b.20
ELSE: surface up to 5 as "{goal_id} ({src}, {asp_id}, deferred {defer_set_at}): {title}"
      plus the head of {defer_reason}; read the goal to learn its lane (no
      intended_agent here), and re-run probe-before-defer.md rule 1 before touching
      one (the classifier matched TEXT; that is not a probe).

# 0.5b.20 phantom-goal-audit — all-null-provenance records, invisible to every
# age-keyed sweep here (they cannot be aged) yet still in the candidate pool.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check phantom-goal-audit)
Bash: py -3 core/scripts/phantom-goal-audit.py audit    # positional REQUIRED; emits JSON, has NO --json
Parse scanned + schema_verified + live_phantoms + already_filed_open_investigate.
IF schema_verified is not true OR scanned == 0: surface UNRELIABLE — the zero is
   not a measurement (rb-245). ELIF live_phantoms == 0: continue silently to 0.5b.21.
ELSE: surface them; file ONE consolidated Investigate unless already_filed_open_investigate.
Report-only here — `--apply` is deliberately withheld (see rationale).

# 0.5b.21 hardcoded-scope-audit — scope literals that should resolve through a
# helper (CLAUDE.md Agent-dir Resolution family).
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check hardcoded-scope-audit)
Bash: source core/scripts/_paths.sh && py -3 core/scripts/hardcoded-scope-audit.py --json \
        | py -3 -c "import sys,json; d=json.load(sys.stdin); print(json.dumps({k:d.get(k) for k in ('verdict','files_scanned','roots','roots_skipped','tier_counts')}))"
# BOTH halves are load-bearing: without `source` $WORLD_PATH is unset, world/conventions
# is dropped, and it returns SCANNED_PARTIAL — a real number over a corpus missing its
# domain half. Without the projection the body is ~144KB.
IF verdict == "SCANNED_PARTIAL" AND roots_skipped: surface it — counts are a FLOOR.
IF files_scanned == 0: surface READ FAILURE. ELIF tier_counts["active-scope"] == 0:
   continue silently to Phase 0.5b.23.
ELSE: surface the count; pull rows with `--tier active-scope --json`, route by lane.
```


## Phase 0.5b.23

Rationale (WHY a separate lane, the three-tool coverage table, the five
keep-safe release conditions, holder-liveness independence):
`core/config/rationale/abandoned-claim-lane.md`

```
# 0.5b.23 abandoned-claim-check — a goal status=in-progress with claimed_by set
# while NO in-flight row of EITHER shape names it. clear-stale-claims,
# claim-liveness-check and claim-integrity-check cannot see it (guard-6002).
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check abandoned-claim-check)
Bash: bash core/scripts/abandoned-claim-check.sh --apply --json
# THE `.sh` IS LOAD-BEARING (guard-3864, g-115-6188): only the wrapper reads
# team-state authoritatively and passes --authoritative. A bare `py -3` of the
# .py reads a mirror (guard-980), shows ZERO in-flight rows, and reads the whole
# fleet as abandoned.
IF the wrapper failed OR scanned_goals == 0: surface UNRELIABLE and STOP — a
   zero over an unread population is not a measurement (rb-245, guard-2298).
ALWAYS report claimed_in_progress and in_flight_rows BESIDE abandoned_count:
   "1 of 1 scanned" and "1 of 400 scanned" are different findings (guard-3830).
IF authoritative is false: report, release NOTHING — the read was a mirror.
ELIF abandoned_count == 0 AND dead_holder_count == 0: continue silently to Phase 0.5c.
ELSE: surface each row with claimed_by, age_minutes and hold_reasons.
   `--apply` releases ONLY rows marked RELEASABLE (claim take-back change 2):
   an abandoned claim under the five keep-safe conditions (guard-4000), or a
   dead holder (g-115-10920) whose OWN carrier reads stale in the store of
   record past the 180m row-reap bound, its row removed too. Each is re-read
   first; only a landed release is announced. Every other row is REPORT-ONLY:
   route by lane (guard-1007), or file ONE Investigate naming the ids; a held
   dead holder is a LEAD (corroborate, then body-claims-release.py). Report
   dead_holder_examined, _unread and _releasable BESIDE the count; unread
   means "not judged", never "alive". Why: rationale/claim-hold-evidence.md.
# Holder liveness is INPUT TO DISPOSITION, NEVER TO DETECTION (a 62h-old
# abandoned claim, its holder alive 4m earlier): `--apply` honours it
# (g-115-12932), a fresh carrier makes the row `hold`, never RELEASABLE.
```

## Phase 0.5c


Rationale (WHY shape-recurring-trap sweep): `core/config/rationale/precheck-gates.md`

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check recurring-precondition-sweep)
Bash: py core/scripts/recurring-precondition-sweep.py
# Iterates world + agent queues. For each recurring goal past its time
# gate with a failing structured precondition, advances lastAchievedAt
# to now via aspirations.py update-goal. Does NOT increment
# consecutive_routine (the goal was shelved, not closed).
# Fail-open: always exits 0. Output is one line per advance.
```

Companion to cargo-cult auto-extend in core/scripts/cargo-cult-detector.py:
auto-extend fixes the "detector fires too often" symptom; this sweep fixes
one of the root causes for precondition-gated goals.


## Phase 0.5g


Periodic passive observability check. Every 50 completed goals (configured
in `core/config/aspirations.yaml` → `l1_skew_check.goal_cadence`), compute
per-L1 distribution (structural mass, retrieval volume, mature capability
mass) and post a coordination-board `findings` message on a taxonomy-shape
defect: dominance (one L1 >= 90% of a metric's mass), share_creep (dominant
L1 grew >= 3pp since last fire), or empty_l1. Max/min ratios ride along as
evidence but no longer gate the post (g-115-2455 — a tiny-but-healthy
min-denominator L1 made the ratio unsatisfiable by any taxonomy action).

NOT a user-facing ritual — no email, no pending-question. The board post
gives partner agents and /fresh-eyes-tree (S5) cross-session visibility
into when the L1 boundaries look wrong. Quiet on balanced state.

The cadence gate and the check itself are both inside `l1-skew-check.py`
— a single script, one bash call from this phase. Fail-open: any error
prints to stderr and the loop continues. Exit code 1 on noop is silent.

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check l1-skew-cadence)
# Successor is 0.5g.5, NOT Phase 1 (g-115-3830; successor updated g-115-3222
# when 0.5g.5 was inserted). Both pointers here once read "Phase 1", which skips
# the intervening sweeps entirely. Every successor phase carries its OWN budget
# meter, so handing control to one under a tight budget costs nothing — it gates
# itself and continues onward on its own drop. That is the whole point of the
# immediate-successor rule: every phase must get its own budget decision rather
# than inherit a neighbour's. When inserting a phase here, update these pointers
# to the NEW immediate successor — a stale pointer silently skips it forever,
# which is the orphan class g-115-3222 exists to close.
Bash: core/scripts/l1-skew-check.sh --cadence --post-board
IF exit 0 (fire — cadence crossed, check ran):
    # Script printed its JSON verdict to stdout (LLM context). Board post
    # already fired if any_flagged. Continue silently to Phase 0.5g.5.
    continue
IF exit 1 (noop — cadence not crossed):
    continue
IF exit 2 (stats read error):
    # Stderr already noted. Fail-open. Continue.
    continue
Bash: echo "aspirations-precheck phase documented"
```

Distinct from `/tree stats` (one-shot, depth-only) and `/reflect` Step 7
Tree Health Lint (per-node staleness + cross-refs + width). Those check
NODE health; this checks TAXONOMY shape. The output feeds the /fresh-eyes-tree
ritual (S5) which assembles the briefing when the cadence-300-goal ritual
fires — board posts make the L1 skew visible BEFORE that joint review,
so partners (alpha/bravo) have signal to interpret on their own iterations.
See `core/scripts/l1-skew-check.py` and `core/scripts/tree.py
_compute_by_l1_stats`.


## Phase 0.5g.5


Periodic passive observability check, sibling to 0.5g. Every 100 completed goals
(`core/config/aspirations.yaml` → `scar_tissue_check.goal_cadence`) it measures the
framework's complexity surface and posts a `findings` board message when there is
signal. It is the periodic caller `complexity_budget.py` was written for and never
had: that script's docstring says it exists to give "the scar-tissue review cadence
an objective number to move", but measured 2026-08-01 it had ZERO callers, so the
additive ratchet ran both unopposed and unmeasured (g-115-3222).

Reports two DIFFERENT corpora side by side — they are not interchangeable, and the
originating goal conflated them:

- **half A — FILE surface**: gates, rules, skills, scripts, conventions, plus the
  orchestrator and aspirations.yaml line counts, appended to
  `meta/complexity-ledger.jsonl` so the TREND is visible rather than a spot value.
- **half B — STORE corpus**: guardrail + reasoning-bank active:retired ratio, the
  never-marked-helpful population, and a BOUNDED retirement slate.

**Proposal only, structurally.** The script has no `--apply` path and imports no
mutation helper, so it cannot retire anything even if invoked wrongly. The slate is
input to agent judgment; acting on it stays a deliberate
`bulk-retire-dead-entries.py --apply` run by an agent that has read it. Retirement
is reversible (`update-field <id> status active`), but automating it would replace
one unopposed ratchet with another pointing the other way.

Not in the Phase 0.5e cadence battery, by that registry's own documented scope: the
battery is for cadences "whose fire-action is a single LLM SKILL INVOCATION", and
this one is SELF-ACTING (it posts to the board inside the script) with no
`/scar-tissue-review` skill to invoke. Same exclusion `l1-skew` carries.

Quiet on a clean bill of health: a flat surface with an empty slate posts nothing,
because an instrument that posts on every fire trains its readers to skip it. A
`shrinking` surface is likewise not signal — subtraction is the goal, not an alarm
(`learning-philosophy.md` rule 5).

```
# Budget meter — deferrable cadence sweep (sibling to 0.5e/0.5f/0.5g).
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check scar-tissue-cadence)
# Immediate successor is 0.5g.6, which carries its own meter (see the note in 0.5g).
# Repointed from 0.5h when 0.5g.6 was inserted (g-115-6260) — a drop must skip ONE
# phase, never a span, or it silently disables everything in between.
Bash: core/scripts/scar-tissue-check.sh --cadence --post-board
IF exit 0:
    # Either the cadence had not crossed (noop — silent) or the check ran and
    # printed its report to stdout, having already posted to the board if there
    # was signal. Both are healthy. Continue to Phase 0.5h.
    continue
IF exit 2 (measurement FAILED — could not run):
    # NOT a clean bill of health. An instrument that fails silently manufactures
    # the confidence it should withhold: "no growth reported" would otherwise be
    # indistinguishable from a crash. Stderr carries the cause. Fail-open —
    # continue to Phase 0.5h; the next cadence retries.
    continue
Bash: echo "aspirations-precheck phase documented"
```

Distinct from 0.5g, which checks knowledge-TREE taxonomy shape. This checks the
FRAMEWORK's own carrying cost — the defense portfolio (gates/rules/guardrails) and
the memory stores. See `core/scripts/scar-tissue-check.py`,
`core/scripts/complexity_budget.py`, and `.claude/rules/learning-philosophy.md`
rule 5.


## Phase 0.5g.6


Surfaces goals that are FINISHED but still held at `in-progress` by a worker Body
whose liveness carrier is DEAD. Nothing else closes them: the reducer that would
verify them is gone, and `goal-selector` deliberately refuses to re-execute a goal
claimed by the same mind from another Body. So the work is paid for and unbanked.

**Why this phase exists even though the population is already printed every
iteration.** `stranded-claim-sweep.py` emits the count on every loop entry and it
reads as HEALTH, because its headline is `scanned=346 / kept=346 / released=0` — a
100%-kept sweep looks *cleaner* than a partial one. Measured 2026-08-15 (zeta,
`uname -r` 6.8.0-137-generic): **338 completed-not-closed, up
from 305 the previous day**, with that reassuring line printed the whole time. The
triage script had existed since 14:22 that day with **zero call sites** anywhere
in `core/`, `.claude/`, the cadence registry or `aspirations.yaml` — its only
reference was a suggestion string inside the sweep's own stderr, addressed to a
human who happened to be reading. Producer shipped, consumer absent: `rb-7741`,
reproduced in the very reporter built to fix it. This phase is the consumer half.

```
# Budget meter — deferrable cadence sweep (sibling to 0.5e/0.5f/0.5g/0.5g.5).
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check completed-not-closed-cadence)
# (repointed from 0.5h when 0.5g.7 was inserted, 2026-08-16 — a drop must skip
#  ONE phase, never a span; 0.5g.7 is always-run and must not be skipped here.)
Bash: core/scripts/completed-not-closed-triage.sh --cadence --post-board
IF exit 0:
    # Either the cadence had not crossed (noop — one cheap WM read, no sweep
    # subprocess) or the lane ran, printed the oldest N and posted to the board
    # if a backlog existed. Both are healthy. Continue to Phase 0.5g.7.
    continue
IF exit non-zero:
    # Fail-open — this is an observability instrument, not a gate. Stderr carries
    # the cause; the next cadence retries. Continue to Phase 0.5g.7.
    continue
Bash: echo "aspirations-precheck phase documented"
```

**This lane has no `--apply` and must never be given one.** Both obvious remedies
are measured-rejected, so do not re-derive them. RELEASE converts "held for the
reducer" into "available to anyone", and the scorer then ranks finished work FIRST
on its fresh metadata (`g-115-5177`). BLIND-CLOSE by classifying `outcome_note`
was measured on this exact corpus: a 58% false-positive rate flagging not-done
(the tokens match TOPIC words — a note reading "DONE. … 0 failed" flags on
"failed"), and **22 of 423 notes whose head carries a positive verdict word also
say in that same head that they are NOT finished** (`g-115-6138`: "DIAGNOSIS
COMPLETE, FIX NOT DONE"). Closing those buries open work under a false verdict,
and a wrong predicate applied across 338 goals is unrecoverable at that scale.
The lane therefore reports the note's own first line VERBATIM and computes no
verdict — `guard-2852c` ("LENGTH IS NOT VERDICT") applied to the tooling rather
than only to the reader. Same posture as `scar-tissue-check`, for the same reason.


## Phase 0.5h


Periodic self-health regression check + (Phase-3) tiered revert. Spec:
`core/config/conventions/health-ledger.md` §8–§11. Reads the per-agent health
ledger (`agents/<agent>/health/<date>.jsonl`, appended each iteration by
iteration-close.sh) and evaluates the triple-condition gate (negative composite
trend AND composite below floor AND below_baseline) plus a
consecutive-below-baseline counter (one-off bad iterations do not trip). On a
trip it identifies the most-degraded component signal, attributes the regression
to recent in-window file changes (ranked + constitutional-ring-classified), files
an `Investigate:` goal, and — when revert-eligible — routes the top candidate to
a tiered revert.

**LIVE** — `health_regression.mode: full` (`core/config/aspirations.yaml:1921`) and calibrated, since 2026-07-14 under explicit user authorization. Measured 2026-07-30 (bravo): `health-regression-check.sh --json` returns `mode:"full", calibrated:true`, and a non-trip reports `reason:"interval not elapsed (N/10)"` — never `reason:"mode=collect-only"`.

This header asserted **DORMANT (launch default `collect-only`)** in the present tense until 2026-07-30: the launch default, never re-read after the mode advanced. Nothing failed, so nothing surfaced it — the rb-5818 expired-reason class, and the SECOND occurrence of it in this file. The sibling in the cadence-battery note (~L1622) was corrected earlier the same day and deliberately QUOTES the old wording in order to retract it; do NOT "fix" that one, and anchor any check on a LIVE claim rather than a bare `grep -q DORMANT` (guard-1685 referent trap — the token survives its own correction).

The mode gate itself is unchanged and still governs: `collect-only` → `tripped:false reason:"mode=collect-only"`; `detect-and-report` (Phase 2) adds Investigate reports but never reverts; `full` (Phase 3) additionally grants tiered revert.
Rationale (WHY the mode gate): `core/config/rationale/precheck-gates.md`

```
# Budget meter — deferrable cadence sweep (sibling to 0.5e/0.5f/0.5g).
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check health-regression-cadence)

# (Phase 3) Verify any pending reverts from prior iterations FIRST — keep or
# undo+dead-end each whose verification window has elapsed. No-op unless
# mode==full + calibrated + a pending entry exists. Cheap; runs every iteration.
Bash: bash core/scripts/health-revert.sh verify --json   # outcomes logged to context

Bash: verdict=$(bash core/scripts/health-regression-check.sh --json)
Parse verdict JSON.

# Calibration-complete edge (fires ONCE, in ANY mode incl. collect-only). When
# the 30-day/50-record AND-gate is first satisfied, revert authority (Phase 3)
# becomes mathematically eligible. File a one-time goal so the agent proactively
# advances `health_regression.mode` along the rollout rather than silently
# waiting. health-regression-check.py writes a per-agent `.calibrated` marker so
# the edge never re-fires; the dedup query (incl. completed) makes it team-wide
# idempotent — the first agent to calibrate files the single goal.
IF verdict.calibration_just_completed == true:
    # --goal-field origin_signal (EXACT match on the FIXED team-wide key), NOT
    # --title-contains (title is prose; a substring search on the hyphenated key
    # would be VACUOUS and re-file per agent). Includes completed so a finished
    # calibration goal still dedups — "the first agent to calibrate files the
    # single goal" (g-115-2196). Proven: this query matches the live g-001-318.
    Bash: existing=$(bash core/scripts/aspirations-query.sh --goal-status pending,in-progress,completed --goal-field origin_signal "idea:health-ledger-calibration-complete")
    IF existing is empty:
        # Goal fields go in the JSON body via stdin -- NOT as CLI flags.
        # aspirations-add-goal.sh hard-rejects --title/--priority/--participants/
        # --category/--status/--description with exit 2 (script lines 97-105).
        # --source agent: asp-001 here is the AGENT maintenance queue; the world
        # queue ALSO has an asp-001 ("Explore and Learn") — omitting --source
        # mis-files this per-agent health goal there (g-115-2304).
        Bash: cat <<'JSON' | bash core/scripts/aspirations-add-goal.sh asp-001 --source agent
        {
          "title": "health-ledger calibration complete -- advance health_regression.mode when ready",
          "priority": "MEDIUM",
          "participants": ["agent", "user"],
          "category": "framework-architecture",
          "status": "pending",
          "origin_signal": "idea:health-ledger-calibration-complete",
          "description": "The health-ledger calibration AND-gate is now satisfied (<verdict.calibration.days> days / <verdict.calibration.records> records). Revert authority (Phase 3) is mathematically eligible. The rollout advances by editing health_regression.mode in core/config/aspirations.yaml; each step is reversible. (1) collect-only -> detect-and-report is LOW risk (adds Investigate reports, NEVER reverts) -- agent-judgable. (2) detect-and-report -> full GRANTS the agent authority to auto-revert its own Ring-3 framework changes (Ring 1.5/2 route to agent/user Unblocks, Ring 1 to the user) -- this is a deliberate, user-paced authority grant: leave at detect-and-report and let the user advance to full. Spec: core/config/conventions/health-ledger.md section 10. dedup:<verdict.calibration_dedup_key>"
        }
        JSON

IF verdict.tripped != true:
    # collect-only no-op, interval not elapsed, or gate not tripped — all silent.
    continue to Phase 1

# TRIPPED (only reachable in detect-and-report / full mode). Dedup, then file.
# --goal-field origin_signal (EXACT match on the per-signal key), NOT
# --title-contains: the dedup_key (health-regression:<signal>:<date>) lives in
# the DESCRIPTION and the title is prose, so a title-substring search would be
# VACUOUS and fail open into a duplicate Investigate per trip (g-115-2196).
# origin_signal dedups per-signal regardless of date — the intended posture
# ("an open Investigate for this regression already exists").
Bash: existing=$(bash core/scripts/aspirations-query.sh --goal-status pending,in-progress --goal-field origin_signal "investigate:health-regression-<verdict.signal>")
IF existing is non-empty:
    # An open Investigate for this regression already exists — do not double-file.
    continue to Phase 1

Compose the Investigate description from the verdict:
  - degraded signal, window [after → before]
  - composite vs baseline, composite_trend, consecutive count
  - top attribution candidates: each "<score> ring=<ring> <authority> <path> (<commit>)"
  - evolution_change_in_window (if true: "NOTE: a meta-strategy change occurred
    in this window — the dip may be an intended evolution experiment, not a bug")
  - calibration status + revert_eligible (so the reader knows whether Phase-3
    reverts are active yet)
  - the dedup_key (for the next sweep's dedup query)

# Goal fields go in the JSON body via stdin -- NOT as CLI flags (script rejects
# --title/--priority/--participants/--category/--description with exit 2).
# --source agent: per-agent health goal belongs in the AGENT asp-001, not the
# world queue's identically-numbered "Explore and Learn" (g-115-2304).
Bash: cat <<'JSON' | bash core/scripts/aspirations-add-goal.sh asp-001 --source agent
{
  "title": "Investigate: health regression on <verdict.signal>",
  "priority": "MEDIUM",
  "participants": ["agent"],
  "category": "framework-architecture",
  "origin_signal": "investigate:health-regression-<verdict.signal>",
  "description": "<composed description above>"
}
JSON

# (Phase 3) Tiered revert — only acts when verdict.revert_eligible (mode==full
# AND calibrated). The route command re-checks the gate internally, so passing a
# non-eligible verdict is a safe no-op.
IF verdict.revert_eligible == true:
    # OD-7 courtesy: if the top candidate's file was last committed by ANOTHER
    # agent (git log -1 --format=%an <path>), post a coordination-board courtesy
    # note BEFORE routing, so the partner sees the revert. (Mirror goal deferred.)
    Bash: action=$(bash core/scripts/health-revert.sh route --verdict "$verdict" --json)
    Parse action JSON:
      - decision == "auto-revert": the file was reverted + tracked as pending
        (the verify sweep above will keep/undo it later). Note action.revert.commit.
      - decision in ("agent-unblock","user-unblock"): file the action.unblock spec
        via aspirations-add-goal.sh (participants from action.unblock.participants;
        for user-unblock, also notify the user via the forged notification skill
        per .claude/rules/forged-skill-resolution.md).
      - decision in ("not-eligible","skip-ring0"): no-op.

continue to Phase 1
Bash: echo "aspirations-precheck phase documented"
```

## Folded 0.5i + 0.5j: Curriculum and Evolution cadences, now in the Phase 0.5e Cadence Battery (g-115-2984)

The curriculum-cadence (24h, g-115-1801) and evolution-cadence (g-115-2240)
CHECKS now run in the **Phase 0.5e Skill-Invocation Cadence Battery** above,
alongside the four fresh-eyes/felt-sense cadences — ONE un-skippable call for all
six, checked at the 0.5e position (before 0.5g/0.5h; no ordering dependency —
both are idempotent via their own stamps). Their FIRE dispatch lives in that
battery phase's dispatch loop:
- **curriculum** — guard-33 invariant preserved (NEVER call `curriculum-promote.sh`
  directly): read-only `curriculum-evaluate.sh` → stamp `last_curriculum_eval` →
  route to `/curriculum-gates` ONLY when all gates pass (the SOLE guard-33
  promotion chokepoint; register+defer, non-blocking, deduped). Precheck remains
  a caller of that chokepoint alongside consolidation + evolution.
- **evolution** — precheck-side net so recurring-heavy sessions (which bypass
  Phase 8.8) don't starve evolution; `/aspirations-evolve`'s mandatory final write
  stamps `last_evolution_at_time` + bumps `evolutions_this_session`
  (loop-state-bump-counters --evolution-fired), keeping it idempotent with Phase
  8.8 and respecting `global.max_evolutions_per_session`.

This collapse eliminated the six abbreviate-able per-phase gate calls that let
felt-sense starve 3 days / 581 goals (g-115-2982). The rituals themselves are
unchanged; only the CHECK moved into the battery. Distinct from Phase 8.8
(non-recurring close path evolution check) — the battery is the precheck-side net
that survives recurring-heavy sessions.


## Phase 0.5k

The 0.5k lanes (0.5k.1–0.5k.22 in the SKILL.md tier table) are the deferrable
audit + ratchet sweeps. Each table row is the whole phase: invocation, cost
note, and (where it exists) a parse-shape warning. This section is the
**shared body** for the ratchets' re-fire disposal (g-115-11721); the other
lanes have no prose body and none is created here.

### 0.5k re-fire disposal: owned finding, open unclaimed owner (g-115-11721)

**WHY THIS EXISTS.** Measured 2026-09-30 (omni) and 2026-10-02 (alpha): a 0.5k detector re-firing on a finding whose
owner goal was already open drew a new reading paragraph into the owner's `progress_note` from every agent's
precheck — g-115-10165 took 35 appends / 27,242 chars from five agents in ~2 weeks and was never claimed
(g-115-8734: 16; g-115-5132: 9), and goal-field-append.py rotates a note past 32,768 bytes (g-115-5920, 09-23).
Detection was fast; action did not follow, because NOTHING converted the repeats into work: no goal-selector
criterion counts appends, and the ratchets had no stated disposal for the "REGRESSED and an owner is open" state.

**THE DISPOSAL.** When a 0.5k detector (the ratchets 0.5k.12 / .14 / .20 /
.21 / .22, or any 0.5k lane) reports a finding whose owner goal is **open and
unclaimed**:

1. Re-derive the number yourself (the reading's own value is the re-measure —
   a stale detector number must never be propagated forward).
2. If the re-measure is the same as (or adds nothing new to) what the owner's
   `progress_note` already records: append **ONE short line**, never a
   paragraph, via the sanctioned append path (its idempotency sentinel caps
   it at one line per agent per day):

   ```
   Bash: goal-field-append.sh --source <src> <owner-goal-id> progress_note recheck-<agent>-<YYYYMMDD> "<lane> re-fired [recheck:<agent> <YYYY-MM-DD>]: <one clause>"
   ```

3. The `[recheck:<agent> <YYYY-MM-DD>]` marker line is the **selection
   signal**: `recheck_marker.lift_for` (SSOT, `core/scripts/recheck_marker.py`)
   reads the owner's `progress_note` at selection time, and once ≥2 DISTINCT
   agents carry a marker within 7 days while the owner stays unclaimed, the
   goal-selector **owned-redetection floor** hoists a PENDING owner to the top
   selection slot (yielding to the drain-lane and strategic-focus hoists;
   outranked by the reducer-only floor) and emits a stderr banner recorded on
   the verdict sidecar; the claim path is then ordinary. The floor reads
   pending goals only, so a CANDIDATE owner is read by the groomer instead
   (g-115-12442): `groom.py bite` leads with it (`recheck_lift` on the row)
   and its non-HIGH promote passes the intake-pressure cap (`lift_relief`;
   `--necessity` still required, the firing's own cap still binds). Config:
   `owned_redetection` in `core/config/aspirations.yaml` (min_agents=2,
   window_days=7), read by both.

**WHY A MARKER LINE AND NOT A PARAGRAPH.** The line is ~60 bytes, so the note's
rotation cap bounds the pile. The store is append-only under own-cloud
commutative merge (deletion cannot be encoded), so "update one counter line"
means append one SHORT line; the predicate reads the LATEST date per agent,
which makes older lines inert. A paragraph re-measures the same census number
and re-derives the same strays list — the information is the date and the
delta, which the clause carries.

**"SOMETHING NEW" MEANS** one of: the re-measured number moved (census count
changed, a new stray name appeared, a new stalled goal crossed a threshold);
a new cause or bypass door was identified; or the owner goal's claim/status
state changed. When any of those hold, append the line anyway but make the
clause say WHAT is new — the clause is the bounded delta, and a later reader
of the owner must not have to diff two paragraphs to find it.

**WHAT IS NOT COVERED.** A finding with NO open owner goal is a normal filing
decision (file the goal) — this disposal only governs the owned + open +
unclaimed state. A CLAIMED owner is out of scope by construction: the floor's
predicate requires the owner unclaimed, and a claimed goal's precheck appends
continue as today (the claimer reads its own note). Ratchet scripts
stay READ-ONLY reporters: no ratchet writes a marker line itself, because the
re-measure in step 1 is the agent's job (a script re-measure without the
agent's comparison to what the note already records could append a "new"
delta that is not new — the whole point of the one-line clause is the agent's
judgment, bounded to a line).

---

# Lanes the entry battery runs: their bodies

Moved here from the SKILL.md (Ayoai-research item 46): the always-run and medium lanes that `iteration-open.sh` dispatches before the skill loads, and the seven sentinel-consumer phases that `precheck-sentinel-battery.sh` reports. The skill loads for its residue (the partner snapshot, the Phase 0 hygiene, the aspiration-health write and the rest), so these bodies rode along unread on every load. Each phase keeps its header, its meter check and its drop line inline; the cadence battery (0.5e) and the completed-not-closed drain (0.5g.7) stay inline too.

## Phase 0-pre: Tree-Debt Critical Gate (g-115-81, source-dispatch g-115-721)

Runs BEFORE Phase 0 completion checks. Consumes the `force_tree_maintain` WM
signal set by:
  - iteration-close.sh learning-gate when tree debt exceeds
    `tree_debt_check.debt_threshold * 3` (default 60). Heavy: invoke
    /tree maintain --backlog.
  - tree-encoding-drift-gate.py dual-write (g-115-700) when encoding-drift
    threshold crossed (default 3). Lightweight: drift acknowledged via
    log-and-clear; no /tree maintain invocation. Without source-based
    dispatch, encoding-drift fires /tree maintain --backlog every 3 closes
    regardless of actual tree-debt (witnessed iter-19/21/23 of bravo session,
    backlog 145 stays static, 0-action passes accumulate). g-115-721 fix.

Prevents the LLM-abbreviation drift that grew backlog 85→151 over sessions
48-50 — the obligation is now bash-emitted and mandatory, not an advisory
INFO line that gets skipped under context pressure.

```
signal = Phase 0-pre.0d battery payload for force_tree_maintain
         (fallback only if battery errored: Bash: wm-read.sh force_tree_maintain --json)
IF signal is not null:
    source = signal.get("source", "tree-debt-critical")
    IF source == "encoding-drift":
        Output: "▸ TREE-ENCODING-DRIFT GATE: force_tree_maintain source=encoding-drift threshold={threshold} — drift acknowledged, no /tree maintain invocation (lightweight path, g-115-721)"
        # No /tree maintain. The encoding work was supposed to fire via
        # aspirations-state-update Step 8 force_tree_encoding consumer but
        # the routing path bypassed it. The dual-write (g-115-700) was meant
        # as a backstop but /tree maintain --backlog is the wrong action for
        # encoding-drift (it does decompose/distill backlog drain, not
        # missing-encoding catch-up). Acknowledging the drift via clear-only
        # path lets the agent continue without 0-action heavy maintenance.
        # When tree-debt actually becomes critical (debt > threshold * 3 = 60),
        # iteration-close.sh learning-gate writes the signal with
        # source=tree-debt-critical (or missing), routing to the heavy path.
    ELSE:
        # source=tree-debt-critical or missing (legacy/learning-gate path)
        Output: "▸ TREE-DEBT GATE: force_tree_maintain set (source={source}, count > threshold)"
        invoke /tree maintain --backlog
    # Stamp consumer-dispatch timestamp BEFORE clearing — consumption-aware canary
    # requires this; stamp FIRST so interrupts leave the safe direction.
    # Rationale (WHY consumption-aware stamp): core/config/rationale/precheck-gates.md
    printf '"%s"' "$(date +%Y-%m-%dT%H:%M:%S)" | Bash: wm-set.sh force_tree_maintain_last_dispatch
    # Clear signal after handling (one-shot; next iteration's drift gate or
    # learning-gate re-sets if still indicated).
    # Routed through verified-wm-set.sh (write -> read-back -> assert -> retry once,
    # loud on failure) rather than a bare wm-set (g-115-3698); the same applies to every
    # clear in this file.
    # Rationale (WHY every sentinel clear is read back): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre verified clears
    echo 'null' | Bash: verified-wm-set.sh force_tree_maintain
    # Continue to Phase 0 (compact data may now be stale — Phase 0.5 re-reads it).
```

## Phase 0-pre2: Experience Archival Gate (rb-428)

Runs AFTER tree-debt gate, BEFORE Phase 0 completion checks. Consumes the
`force_experience_archival` WM signal set by `experience-staleness-check.sh`
when `experience.jsonl` is stale beyond the configured threshold (default 12h,
tunable via `EXPERIENCE_STALENESS_HOURS` or `experience_archival_gate.staleness_hours`
in `core/config/aspirations.yaml`). Forces the LLM to compose and submit the
missed experience record before goal selection proceeds. Prevents the 30–76h
drift that g-248-07 surfaced — the bash canary (g-248-16) detects it, this
gate forces action.

Pattern mirrors the tree-debt gate above verbatim — wm-read → if non-null →
action → wm-set 'null'. One-shot retry: if composition fails, the sentinel
persists and the gate fires again next iteration until the LLM succeeds.

```
signal = Phase 0-pre.0d battery payload for force_experience_archival
         (fallback only if battery errored: Bash: wm-read.sh force_experience_archival)
IF signal is not null:
    Output: "▸ EXPERIENCE-ARCHIVAL GATE: force_experience_archival set (last entry {last_entry_id}, {age_hours}h stale)"
    # Compose the missed experience record per Phase 4.25 instructions
    # (execute-protocol-digest.md §4.25). Use the most-recent deep goal's
    # context reconstructible from:
    #   - working memory: wm-read.sh goals_completed_this_session
    #   - prior iteration's journal entry: agents/<agent>/journal/YYYY/MM/YYYY-MM-DD.md
    #   - retrieval-session.json (tree_nodes_loaded)
    # If no deep goal is reconstructible (e.g., routine-only streak), write a
    # minimal placeholder record with a short `note` explaining the gap, AND
    # clear the sentinel — do not loop.
    # FORCED-FLIP GUARD (g-xw-20260717T220413-01): a "deep" close whose
    # last_outcome_origin is forced (Block C anti-drift streak flip) carries
    # ROUTINE content — its deep label is streak mechanics, not substance.
    # Treat forced-flip closes like routine for THIS gate: if every deep close
    # since the last experience entry was a forced flip, do NOT compose a full
    # experience record from its routine content (that manufactures a
    # contentless filler entry). Take the placeholder path instead (note:
    # "window contained only forced-flip deep closes — no genuine deep content
    # to archive") and clear the sentinel. Genuineness check: the goal record's
    # last_outcome_origin field ("genuine" vs "forced"), or the close output's
    # outcome_in=routine/outcome_out=deep line.
    <compose experience-add.sh JSON payload>
    # WRITE + CLEAR AS ONE GUARDED STEP (g-115-4177). Do NOT hand-compose
    # `experience-add.sh ... ; wm-set.sh <slot>` — that shape is the defect, and
    # `&&` does not fix it: experience-add.sh can exit **rc=0 while REFUSING the
    # payload**, so exit status is not proof the record landed. The primitive owns
    # the read-back: it runs the write, re-reads it, and clears ONLY if BOTH pass;
    # on any failure it leaves the sentinel SET with a diagnostic naming which
    # check failed, so the obligation re-surfaces next iteration (fail-CLOSED).
    # The clear is issued as its own invocation, never sharing a Bash call with
    # the write it gates (guard-1870).
    # `.raw`, NOT `.json` — the extension is the bulk-junk marker (temp-store.md);
    # a bare `.json` here is prohibited (guard-1101 / guard-1034 / guard-3260).
    # Rationale (WHY hand-composed write+clear lands nothing; .json payloads pile up): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre2 guarded write-and-clear
    Bash: printf '%s' '<payload-json>' > agents/<agent>/temp/exp-payload.raw
    Bash: bash core/scripts/sentinel-clear-guarded.sh \
            --slot force_experience_archival \
            --verify "bash core/scripts/experience-read.sh --id <experience_id>" \
            --expect "<experience_id>" \
            -- bash -c 'bash core/scripts/experience-add.sh < agents/<agent>/temp/exp-payload.raw'
    # rc=0 cleared · rc=1 the write failed · rc=2 the write did not land (read-back
    # empty or id mismatch) · rc=3 usage/clear error. On 1 or 2 do NOT narrate
    # "experience archived" — read the diagnostic, fix the payload; the sentinel
    # re-fires.
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — it blocks goal
selection via the precheck pattern (LLM sees sentinel, acts, clears it) rather
than terminating the loop.

## Phase 0-pre2.5: Evolution-Stub Finalize Gate (g-115-2180, rb-428 family)

Runs AFTER the experience-archival gate, BEFORE the fresh-eyes-code gate.
Consumes the `force_evolution_finalize` WM sentinel set by
`evolution-stub-pending-check.sh` (wired into `iteration-close.sh`'s
productivity-check maintenance tick, beside `evolution-stub-expiry.py`).

**Why this gate exists.** `evolution-record.py` writes an `awaiting_completion`
stub on every `self.md` / `program.md` edit. The LLM is then supposed to call
`evolution-complete.sh`, which records the WHY and — for a MATERIAL `agent_self`
change — fires the **guard-380 user notification**. *Nothing ever prompted that
call.* This gate is the missing PROMPT; the expiry sweep remains the honest fallback.
Rationale (WHY 11 of 65 material Self edits reached the user): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre2.5 evolution-stub gate

Every sibling obligation in the rb-428 family (tree-debt 0-pre, experience-archival
0-pre2, fresh-eyes-code 0-pre3, metric-encoding 0-pre4) already had a forcing
consumer. Self-evolution finalization was the one that did not.

Pattern mirrors Phase 0-pre2 verbatim — wm-read → if non-null → action → clear.
One-shot with retry: the producer re-fires the sentinel every iteration until the
stub is finalized, so a failed completion is never lost.

```
signal = Phase 0-pre.0d battery payload for force_evolution_finalize
         (fallback only if battery errored: Bash: wm-read.sh force_evolution_finalize --json)
IF signal is not null AND signal.count > 0:
    Output: "▸ EVOLUTION-FINALIZE GATE: {signal.count} awaiting_completion stub(s) ({signal.material_count} MATERIAL) past {signal.threshold_minutes}min — finalizing before goal selection"
    FOR EACH stub in signal.stubs:
        # Reconstruct the WHY from the session's own record — the journal entry,
        # the goal that motivated the edit, the .history snapshot named in the
        # stub, or the diff_excerpt carried on the stub itself.
        #
        # NEVER FABRICATE. If the rationale genuinely cannot be reconstructed
        # (e.g. the edit was made by a prior session whose context is gone), do
        # NOT invent one — leave the stub and let evolution-stub-expiry.py record
        # `expired` honestly at 24h. A fabricated reasoning string is worse than
        # an absent one (verify-before-assuming.md; and it is exactly what the
        # expiry script's docstring refuses to do). Log the skip and move on.
        Bash: bash core/scripts/evolution-complete.sh \
                --revision-id {stub.revision_id} \
                --reasoning "<>=80-char rationale, reconstructed from real evidence>" \
                --signal-source {sq-012 | fresh-eyes-review | user-directive | ...} \
                --signal-evidence '[{"type":"goal","id":"<goal-id>"}, ...]'
        # For change_class=material + file_kind=agent_self, evolution-complete's
        # Phase 5 AUTO-posts the decisions board AND AUTO-emails the user
        # (guard-380). No manual notification call is needed here.
    # Stamp consumer-dispatch timestamp BEFORE clearing — this sentinel is
    # CONSUMPTION-AWARE in the canary (g-115-3678). Its producer re-arms every
    # iteration while any stub is pending, so a bare presence-count would fire
    # on the legitimate never-fabricate path above (a stub left for the 24h
    # expiry). The canary's discriminator is dispatch ADVANCEMENT, so stamp on
    # ANY handling — finalized, OR a justified skip because the rationale was
    # genuinely unreconstructable. Stamp FIRST so an interrupt leaves the safe
    # direction. (Mirrors Phase 0-pre / 0-pre3 / 0-pre4.)
    printf '"%s"' "$(date +%Y-%m-%dT%H:%M:%S)" | Bash: wm-set.sh force_evolution_finalize_last_dispatch
    # Clear after the pass. If a completion failed, the producer re-sets the
    # sentinel next iteration — do not hand-retry in a loop here.
    Bash: `echo 'null' | verified-wm-set.sh force_evolution_finalize`
    # Continue to Phase 0-pre3.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as its siblings. Reversibility: raise `--threshold-minutes` in `iteration-close.sh`
to an unreachable value (or remove the one-line call) to stop sentinel writes
without touching this consumer.

**Scope note.** The producer covers the `self` + `program` streams ONLY — the two
carrying the guard-380 promise. It deliberately does NOT cover script/skill/rule:
`script-evolution.jsonl` measured 152 pending / 1992 expired vs 23 final (a **99%
expiry rate**) on 2026-07-14, so widening the gate there would fire every iteration
forever and train the agent to ignore the sentinel. That backlog is a separate
finding with its own goal.

## Phase 0-pre3: Fresh-Eyes-Code Dispatch Gate (g-115-281)

Runs AFTER experience-archival gate, BEFORE Phase 0 completion checks. Consumes
the `fresh_eyes_dispatch_pending` WM signal set by `iteration-close.sh
do_state_update` when `post-state-update-gate.sh` fires (default thresholds:
≥3 core files changed OR ≥150 LOC OR new script under `core/scripts/`).
Forces /fresh-eyes-code dispatch before goal selection so the deferred review
backlog cannot accumulate across iterations the way it did before this gate
existed (33 core files / 605 LOC silently buffered when no consumer was wired).

Pattern mirrors Phase 0-pre and Phase 0-pre2 — wm-read → if non-null → action →
stamp `fresh_eyes_last_dispatch` → **emit the dispatch-observation firing** →
wm-set 'null'. It is no longer verbatim: this phase alone carries the extra
telemetry step (g-115-5323), because this sentinel is the only one whose payload
can MERGE, and `merged_payloads` had no durable store to reach. The signal payload is
the full gate JSON
(`{"fired":true,"core_count":N,"loc_changed":N,"reason":"...","files":[...],"set_at":"..."}`),
so the dispatcher has the file list + reason without re-running the gate.
Rationale (WHY fresh_eyes_last_dispatch stamp): `core/config/rationale/precheck-gates.md`

```
signal = Phase 0-pre.0d battery payload for fresh_eyes_dispatch_pending
         (battery omits fired!=true payloads — a printed line IS actionable;
          fallback only if battery errored: Bash: wm-read.sh fresh_eyes_dispatch_pending --json)
IF signal is not null AND signal.fired == true:
    Output: "▸ FRESH-EYES-CODE GATE: fresh_eyes_dispatch_pending set ({signal.core_count} core files, {signal.loc_changed} LOC, reason={signal.reason}) — invoking /fresh-eyes-code before goal selection"
    invoke /fresh-eyes-code with files = signal.files
    # EPHEMERAL TARGET — sanctioned non-dispatch branch: this sentinel snapshots a
    # PATH, not content. VALIDATE with `ls` first; if none exists, publish the
    # `informs` finding naming the absent target (that post IS the record) and fall
    # through to the stamp/gate-log/clear below — never leave it set, never force
    # the skill onto a proven-absent target. Sibling of 0-pre4's guard-655 clause;
    # measured trace: `core/config/rationale/precheck-gates.md` § Ephemeral fresh-eyes target.
    # Stamp consumer-dispatch timestamp BEFORE clearing — canary requires advancing
    # timestamp to detect bypass vs. keeping-up. Stamp FIRST for interrupt safety.
    # Rationale (WHY fresh_eyes_last_dispatch stamp): core/config/rationale/precheck-gates.md
    printf '"%s"' "$(date +%Y-%m-%dT%H:%M:%S)" | Bash: wm-set.sh fresh_eyes_last_dispatch
    # (g-115-5323) Durable, cross-agent record of THIS dispatch.
    # merged_payloads absent or 1 = unmerged; >=2 = merged (fresh-eyes-sentinel-merge.py).
    # Pass null when the key is absent — absence IS the unmerged reading, and the
    # sample needs it as the baseline, so do not omit the row for lack of a value.
    # EMITTED BEFORE THE CLEAR on purpose: an interrupt after this line costs one
    # duplicate row, which is self-describing and harmless.
    # Rationale (WHY merged_payloads reached no durable store): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre3 dispatch record
    Bash: bash core/scripts/gate-log.sh fresh-eyes-dispatch-observation pass \
        --caller "aspirations-precheck/SKILL.md:Phase 0-pre3" \
        --trigger "{signal.reason}" \
        --extra-json '{"merged_payloads": {signal.merged_payloads or null}, "core_count": {signal.core_count}, "loc_changed": {signal.loc_changed}}'
    # Clear signal after dispatch.
    echo 'null' | Bash: verified-wm-set.sh fresh_eyes_dispatch_pending
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as Phase 0-pre and Phase 0-pre2. Reversibility: post-state-update-gate.sh has
its own cooldown logic (compares current file set against last-fire snapshot in
WM); flipping its threshold envs (`CORE_FILE_THRESHOLD`, `LOC_THRESHOLD`) to
unreachable values stops sentinel writes without touching this consumer.

## Phase 0-pre4: Metric-Encoding Dispatch Gate (g-115-724, rb-917)

Runs AFTER fresh-eyes-code dispatch gate, BEFORE Phase 0 completion checks.
Consumes the `force_metric_encoding_pending` WM signal set by
`iteration-close.sh do_state_update` when `post-state-update-metric-gate.sh`
fires on deep-outcome closures. Content-gate sibling to the rb-428 counter-gate
family (tree-debt, experience-archival, fresh-eyes-code, tree-encoding-drift)
— catches "LLM did the encoding step on the wrong content" rather than
"LLM skipped the encoding step entirely."

Rationale (WHY metric-encoding gate): `core/config/rationale/precheck-gates.md` (canonical incident g-115-707)

Pattern mirrors Phase 0-pre/0-pre2/0-pre3 verbatim — wm-read → if non-null →
action → wm-set 'null'. The signal payload includes `candidates`,
`candidate_node_key`, `candidate_node_file`, `distinct_count`, `reason`,
so the LLM has the extracted findings + recommended target node without
re-running the gate or re-scanning prose.

```
signal = Phase 0-pre.0d battery payload for force_metric_encoding_pending
         (battery omits fired!=true payloads;
          fallback only if battery errored: Bash: wm-read.sh force_metric_encoding_pending --json)
IF signal is not null AND signal.fired == true:
    Output: "▸ METRIC-ENCODING GATE: force_metric_encoding_pending set ({signal.distinct_count} distinct findings, target node={signal.candidate_node_key}, reason={signal.reason}) — encoding into tree before goal selection"
    # LLM action: encode the extracted findings as Verified Values into the
    # recommended tree node (candidate_node_file). Use the candidates list
    # (each entry "value :: context") to assemble the Verified Values block.
    # If the recommended node feels wrong for the findings (e.g., category
    # match was weak), pick a better-fit node — the gate's suggestion is
    # advisory, not authoritative. tree-edit-since.py probes mtimes, so any
    # in-iteration tree edit clears the gate's preconditions for next time.
    Edit {signal.candidate_node_file} OR /tree edit {better-fit-key}:
        Add a Verified Values entry naming each candidate
        Include the source goal-id + completion timestamp
        Cross-reference rb-917 / g-115-707 for the pattern lineage
    # Stamp the consumer-dispatch timestamp BEFORE clearing (force_metric_encoding_last_dispatch):
    # advance it on ANY handling (encode-and-clear, OR a guard-655 justified no-dispatch
    # clear). Stamp FIRST for interrupt safety (mirrors Phase 0-pre / Phase 0-pre3).
    # Rationale (WHY the stale-sentinel canary is consumption-aware): core/config/rationale/aspirations-precheck-phase-notes.md § 0-pre4 dispatch stamp
    printf '"%s"' "$(date +%Y-%m-%dT%H:%M:%S)" | Bash: wm-set.sh force_metric_encoding_last_dispatch
    # Clear signal after encoding (one-shot; next iteration's iteration-close
    # re-fires the gate if state-update produces new substantive metrics).
    echo 'null' | Bash: verified-wm-set.sh force_metric_encoding_pending
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as Phase 0-pre/0-pre2/0-pre3. Reversibility: edit `post-state-update-metric-
gate.sh`'s `DISTINCT_COUNT_THRESHOLD` to a high value (e.g. 999) to stop
sentinel writes without touching this consumer.

## Phase 0-pre5: Pipeline-Reconcile Gate (rb-428 family)

Runs AFTER the metric-encoding gate, BEFORE Phase 0 completion checks. Consumes
the `pipeline_reconcile_pending` WM sentinel set by `iteration-close.sh
do_state_update` (Step 8.79b domain-overlay seam) when the just-closed goal was
**pipeline-affecting** — a goal that touched the domain's external lead/outreach/
contact pipeline. Forces a reconcile before goal selection so external pipeline
state (e.g. a remote CRM or external pipeline store) is never left stale after a
relevant goal closes — the freshness guarantee the hook exists to provide.

Domain-agnostic by construction: the sentinel JSON NAMES the skill to invoke
(`signal.skill`, set by the domain gate at
`$WORLD_DIR/scripts/pipeline-reconcile-gate.sh`). This phase invokes whatever
skill the domain named — core hardcodes no domain skill. A fresh world that
never sets the sentinel makes this a one-`wm-read` no-op.

Pattern mirrors Phase 0-pre/0-pre2/0-pre3/0-pre4 verbatim — wm-read -> if non-null
-> act -> wm-set 'null'. One-shot with retry: leave the sentinel set if the
reconcile fails so the next iteration retries.

```
signal = Phase 0-pre.0d battery payload for pipeline_reconcile_pending
         (battery omits fired!=true payloads;
          fallback only if battery errored: Bash: wm-read.sh pipeline_reconcile_pending --json)
IF signal is not null AND signal.fired == true:
    skill = signal.skill            # domain-named consumer; core stays agnostic
    goals = signal.goals            # the just-closed pipeline-affecting goal id(s)
    Output: "▸ PIPELINE-RECONCILE GATE: {goals} was pipeline-affecting ({signal.reason}) — invoking {skill} reconcile before goal selection"
    invoke {skill} with args "reconcile --goals {comma-joined goals}"
    # Clear ONLY after the reconcile ran (one-shot; on failure leave the
    # sentinel so the next iteration retries — same fail-open contract as the
    # sibling gates).
    echo 'null' | Bash: verified-wm-set.sh pipeline_reconcile_pending
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as the sibling sentinel gates. Reversibility: the domain gate's
`PIPELINE_HOOK_ENABLED=0` stops sentinel writes upstream; removing or renaming
`$WORLD_DIR/scripts/pipeline-reconcile-gate.sh` makes the core seam a no-op.
Either disables the feature without touching this consumer.

## Phase 0-pre6: Pre-Apply-Consult Drift Gate (g-115-2201)

Runs AFTER the pipeline-reconcile gate, BEFORE Phase 0 completion checks.
Consumes the `force_pre_apply_consult` WM sentinel set by
`iteration-close.sh do_learning_gate` (via `pre-apply-consult-drift-gate.py`)
when N consecutive framework-touching **deep** closes logged
`retrieval-summary: performed=false` (default N=2, `--threshold`).
`.claude/rules/code-review-protocol.md` step 4 — the pre-apply consultation
(`retrieve.sh` before editing any framework file) — is honor-system and drifted
to a 100% miss rate on framework deep goals (g-115-2194 / g-115-2195 / g-115-2179,
2026-07-14; measured cost ~1h re-deriving a guardrail one `retrieve.sh` would
have surfaced). An advisory cannot fix a 3/3 miss — advisory is what step 4
already is — so this ENFORCES it. Complementary to the per-goal advisory
`pre-apply-consult-gate.py` (g-115-826), which fires BEFORE the edit on any goal
naming a framework file — own-authored included since g-115-2201, which closed the
authorship gap those three misses fell through. This one keys on
`work_class == framework` at CLOSE time, so it still covers framework goals whose
prose never names a file at all.

Pattern mirrors the sibling gates verbatim — wm-read → if non-null → action →
wm-set 'null'. Dormant unless the sentinel is set (only on actual drift), so it
is NOT a tax on every close. Does NOT hard-block the Edit tool (a fail-closed
per-edit gate can wedge the loop, spec WORK item 3) — same non-wedging precheck
pattern as 0-pre..0-pre5.

```
signal = Phase 0-pre.0d battery payload for force_pre_apply_consult
         (fallback only if battery errored: Bash: wm-read.sh force_pre_apply_consult --json)
IF signal is not null:
    Output: "▸ PRE-APPLY-CONSULT DRIFT GATE: force_pre_apply_consult set ({signal.streak} consecutive framework-deep closes with retrieval performed=false, last={signal.goal_id}) — code-review-protocol step 4 skipped {signal.streak}× on framework work."
    # ACT before goal selection — satisfy ONE branch:
    #  (a) DEFAULT: run the pre-apply consult NOW to re-ground in the discipline
    #      and surface guardrails / reasoning-bank entries that constrain
    #      framework edits (this IS the step the drift skipped):
    #        Bash: retrieve.sh --category "code-review-protocol pre-apply consultation framework edit guardrails" --depth shallow
    #      Read the returned reasoning_bank + guardrails. THEN, when THIS
    #      iteration's selected goal touches a framework file (core/, .claude/,
    #      core/config/, world/conventions/), run retrieve.sh again scoped to
    #      that specific fix BEFORE the first Edit (code-review-protocol step 4).
    #  (b) If this iteration's work provably touches NO framework file, log one
    #      line in the journal instead: "PRE-APPLY-CONSULT GATE: not applicable —
    #      no framework edit this iteration" (the ACCEPTANCE "explicitly logging
    #      why it is not applicable" branch).
    # Clear the sentinel after acting (one-shot; iteration-close re-sets it on
    # continued drift — a single framework-deep close that DID consult resets
    # the streak upstream so it never re-fires).
    echo 'null' | Bash: verified-wm-set.sh force_pre_apply_consult
    # Continue to Phase 0.
```

The gate does NOT write `stop-requested` or `stop-loop` — same precheck pattern
as the sibling sentinel gates. Reversibility: raise the drift threshold at the
`pre-apply-consult-drift-gate.py` call site in `iteration-close.sh`
do_learning_gate (`--threshold`, default 2) to an unreachable value to stop
sentinel writes without touching this consumer.

## Phase 0.5.0: Scripted Precheck

A single Python invocation performs the entire precheck sweep (zombies,
pipeline depth, hypothesis health, accuracy, consolidation, unproductive
cycles, user-goal reclassification). Read the JSON summary, act on each
flag, then SKIP directly to Phase 0.5a.

This is the ONLY path. The previous toggle + LLM-fallback pseudocode was
removed 2026-04-20 — the script is the single source of truth. Any bug in
`precheck-eval.py` MUST be fixed in the script, not patched around by
reintroducing a shadow LLM path here.

```
Bash: bash core/scripts/execution-diary.sh phase-start phase-0.5.0-scripted
Bash: bash core/scripts/precheck-eval.sh run-all --apply
Bash: bash core/scripts/execution-diary.sh phase-end phase-0.5.0-scripted
# Parse the JSON. `flags[]` entries are prefixed with their subcommand
# (e.g. `zombies:needs_complete_review`) because run-all merges sub-reports.
# Action data lives in `results.<subcommand>.*` — the flag signals which
# action block to enter; the payload lives with the subcommand's result.
#
#   zombies:needs_complete_review      → for each entry in results.zombies.zombies[]:
#                                        FIRST, before any write (rb-8064, g-115-13424): the flag
#                                        can be a union-merge RESURRECTION that other agents are
#                                        already coordinating on, and aspirations-complete.sh
#                                        upserts the archive row but restamps its completed_at
#                                        with the day it runs. Read the coordination channel and
#                                        the owner goals for the aspiration id and follow any ask
#                                        found there:
#                                        `board-read.sh --channel coordination --last 60 | grep -F <asp-id>`
#                                        `aspirations-query.sh --title-contains <asp-id> --goal-status "$(py -3 core/scripts/sq013-dedup-probe.py --corpus-statuses)"`
#                                        route by entry.kind (rb-4906 — the asp-352 mis-route):
#                                        · all_terminal (every non-recurring goal already
#                                          terminal; unfinished EMPTY) → invoke
#                                          /aspirations-complete-review (NOT "Phase 7.4"). The
#                                          skill self-discriminates: no-recurring falls through
#                                          7.4's empty-unfinished fast-path to the Phase 7
#                                          fully-complete gate → aspirations-complete.sh
#                                          (all-terminal; a supply_evidence.needle record is
#                                          REFUSED without --needle-satisfied proof, g-357-86);
#                                          has_recurring → Phase 7's functionally-complete
#                                          stamp. Do NOT attempt complete-intent.sh — its
#                                          evidence gate is unsatisfiable with no open goals
#                                          (asp-352).
#                                        · blocked_stale (high completion, only blocked-and-
#                                          stale trailing goals, AND a usable `motivation`)
#                                          → invoke /aspirations-complete-review Phase 7.4
#                                          (intent-satisfaction), reason="zombie-scan" —
#                                          trailing blocked goals need intent-supersession.
#   zombies:needs_retire_or_normal_close → for each entry in results.zombies.zombies[] with
#                                        kind == blocked_stale_no_motivation (g-115-4164):
#                                        the blocked_stale profile on an aspiration whose
#                                        `motivation` yields no usable tokens. Do NOT send it
#                                        to Phase 7.4 — complete-intent.sh validates the
#                                        rationale by quoting that motivation, so with none
#                                        the flag can never be discharged and re-fires every
#                                        pass (measured: 3+ consecutive passes, ZDS asp-008).
#                                        Do NOT backfill a motivation to satisfy the gate that
#                                        validates against it, and do NOT stop detecting these.
#                                        Two paths actually discharge it — choose by judgment
#                                        against the aspiration's TITLE and goal history, since
#                                        there is no motivation text to reason from:
#                                        · intent abandoned / superseded → aspirations-retire.sh
#                                        · intent satisfied, only trailing blocked goals remain
#                                          → close those goals with a reason (skipped), which
#                                          makes the aspiration all-terminal, then
#                                          aspirations-complete.sh (no evidence gate). Next
#                                          pass re-detects it as all_terminal if you stop early.
#   pipeline-depth:thin_pipeline       → invoke /create-aspiration from-self
#   pipeline-depth:starvation_promoted → do NOT generate (§4 fail-safe already promoted)
#   hypothesis-health:stalled_pipeline → /review-hypotheses --resolve
#   accuracy:accuracy_low              → file Investigate goal targeting
#                                        results.accuracy.worst_strategies
#   consolidation:shallow_portfolio    → consolidation pressure — state-update
#                                        scoring handles it (no direct action)
#   consolidation:stalled_aspirations  → surface results.consolidation.stalled[]
#                                        in output for user visibility
#   cycles:cycles_detected             → for each entry in results.cycles.cycles[]:
#                                        file Investigate goal, using entry.reason
#                                        ("repeated_failure" or "zero_learning_velocity")
#                                        to shape the goal description
#   user-goals:reclassifiable_user_goals → for each entry in
#                                        results.user-goals.candidates[]: invoke
#                                        aspirations-update-goal.sh participants '["agent"]'
#   temp-pressure:temp_drain_needed    → file results.temp-pressure.suggested_goal via
#                                        aspirations-add-goal.sh into asp-001 --source
#                                        agent (BOTH queues have an asp-001, ~L2663;
#                                        world's is often RETIRED, g-115-7347). Pass ALL
#                                        fields incl. intended_agent verbatim: it names
#                                        the temp OWNER, and /drain-temp is bound-agent-
#                                        scoped, so dropping either re-routes the goal or
#                                        no-ops the drain (g-115-2979, rb-3876). Dedup:
#                                        suppressed while an open drain goal exists (emits
#                                        temp_drain_pending); +temp_pressure_warn: info.
#   temp-pressure:temp_drain_stalled   → the open drain goal (escalation.goal_id) outlived
#                                        drain_goal_max_age_hours at pressure >= threshold
#                                        (g-115-3774). ACTION: /drain-temp THIS
#                                        iteration — no second goal, no scorer wait.
```

## Phase 0.5b.1b: Inbox-Alert Age Escalation (g-115-848 — closes g-115-822 finding 2)

Sibling to Phase 0.5b.1 — but the surface scanned is the GOAL QUEUE
(asp-115) instead of the working-memory `known_blockers` slot. When
`world/scripts/alert-sweep.sh` files an Unblock goal for an inbound alert
email it stamps `origin_signal=f"alert-email:{s3_key}"`. If no agent claims
that Unblock within a few hours, the alert silently ages — no upstream
escalation existed before this phase. The bash gate consolidates the
scan + cooldown + notify logic into a single script call (rb-428 pattern).

Rationale (WHY severity ladder and shared cooldown): `core/config/rationale/precheck-gates.md`

Fail-open at every layer: missing config, daemon unreachable, missing
asp-115, a failed board scan (-> empty cooldown set, everything eligible
fires), and per-goal email-send failures all log to stderr and continue.
`inbox-alert-age-check.py` posts the `inbox-alert-aged` board breadcrumb it
reads back as the shared cooldown; the SKILL.md call is the single invoker.

```
# Always-run safety gate (g-115-1526) — NOT meter-gated. This gate escalates
# aged unclaimed alert-derived Unblock goals to the user (external party), so it
# must fire reliably even in the tight zone; the cost is one daemon read +
# cooldown check. Sibling of the always-run handoff-aging-check (Phase 0.5b.2b);
# both notification-age safety gates always run. (Medium tier never dropped it
# anyway — zone_drops=[deferrable] only — but the prior `meter check` call
# emitted a spurious unknown-sweep WARN every iteration; sweep_tier() now
# registers it always-run.)
Bash: bash core/scripts/inbox-alert-age-check.sh --apply
# Iterates asp-115 (the alert-sweep target queue). For each UNCLAIMED Unblock
# goal — status `pending` AND no `claimed_by` (since 2026-08-16, g-115-5929:
# the prior pending/in-progress predicate never read claimed_by, so a goal
# claimed 9h after filing was still escalated as "no agent has claimed it" 7
# days later; a stale claim on a dead session is released by the stranded-claim
# sweep and re-enters this population) — with origin_signal=alert-email:*
# whose age >= threshold:
#   - Scans the coordination board for a recent `inbox-alert-aged` breadcrumb
#     for this goal_id from ANY agent (shared+durable cooldown, g-115-1533).
#   - On miss: routes the escalation through notification_routing_gate.decide
#     (category `blocker`, g-115-5825 user directive) — SUPPRESSED (no user
#     email; the board breadcrumb below IS the fleet-side destination) unless
#     the alert text names a human-only class, in which case it fires the
#     email-send.sh notification as before (subject "Unclaimed alert >Nh:
#     <goal title>", body includes goal_id + classifier subject + age + severity).
#   - Posts an `inbox-alert-aged,<goal_id>,severity:<sev>` board breadcrumb
#     regardless of email/routing outcome (prevents retry storm on transient email
#     failures — the breadcrumb IS the shared cooldown the next sweep reads).
# JSON output includes `applied`, `skipped_cooldown`, and `failed`. Failure
# counts are stderr-noted only — they do NOT block precheck.
```

## Phase 0.5b.1c: User-Blocker Digest Escalation (g-115-3926)

The DELIVERY-CHANNEL sibling of 0.5b.1 / 0.5b.1b / 0.5b.2 / 0.5b.2b. Those four
are each individually correct and **all of them post to the coordination board**,
which is agent-to-agent. That is structurally incapable of discharging a goal
whose blocking condition is a HUMAN action: no agent reading the board can
perform it.

Rationale (WHY g-326-70 reached the user through no sibling sweep): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.1c why it exists

First live run measured **29 user-participant goals, 14 aged past 48h with no
escalation ever sent, oldest 186h (7.75 days).** Re-measured 2026-08-08 under the
fixed cadence: **50 scanned, 36 eligible (14 deliberate, correctly excluded),
ages 8h-463h** — the age filter's removal accounts for 5 of those 36; the other
31 would have qualified under the old 48h threshold too.

Tier is **always-run**, matching its four notification-age siblings — it
notifies an EXTERNAL party, so it must fire even in the tight zone.

```
Bash: bash core/scripts/user-blocker-escalation-check.sh --apply
# Population is IMPORTED from audit-user-to-agent.py's `_find_user_participant_goals`
# (non-terminal + `user` in participants) — never re-derived here (guard-1802).
#
# ONE DIGEST, NOT N EMAILS (reclaim-routed-work.md rule 5). All eligible goals
# produce ONE email, oldest first.
#
# THE TRIGGER IS A FIXED 72h SCHEDULE, NOT AN AGE CROSSING (D2, g-115-4963).
# It fires when `cadence_hours` has elapsed since the LAST DIGEST — goal age
# decides nothing and there is no per-goal cooldown, so anything still waiting
# on the user is on every digest until it is discharged. Never add an age predicate.
#
# AN EMPTY LIST STILL SENDS — the short all-clear (D3). Silence is the regression,
# and it is invisible: a skipped send and a quiet week look the same.
#
# Category is `blocker` for a populated digest (it selects the SendErrorAlert
# transport). The all-clear sends as `info` instead.
#
# Goals whose origin_signal marks deliberate user routing (asp-314's park) are
# REPORTED with reason=deliberate_user_routing, never emailed.
#
# No schedule marker is recorded when delivery FAILS.
#
# Fail-open at every layer EXCEPT the schedule gate, which fails CLOSED: this
# phase runs on every loop iteration, so an unreadable clock failing open to
# "send now" would mail the user on every iteration. Always exits 0.
#
# JSON output carries scanned/eligible/applied/all_clear/unknown_age,
# schedule{due,reason,read_ok,hours_since_last_digest,hours_until_next} and
# delivery{attempted,shape,ok,...}. Read `delivery`, not `applied`, to tell
# whether anything was sent — on a sent all-clear `applied` is legitimately 0.
# Cadence: core/config/aspirations.yaml → user_blocker_escalation.cadence_hours (72).
# Rationale (WHY the schedule, all-clear and fail-closed gate): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.1c digest contract
```

## Phase 0.5b.2: Dependency Timeout Escalation

Proactive escalation for dependency-blocked goals approaching
`multi_agent.dependency_timeout_hours`. Bash-enforced by
`dependency-timeout-check.sh` (g-115-3124).

Rationale (WHY the one escalation phase missing from the table never fired): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5b.2 phase-table row

Tier is **always-run**, matching its two always-run siblings (0.5b.1b, 0.5b.2b)
-- do NOT `meter check` it. An escalation that fires only when budget permits is
precisely the defect being fixed.

```
Bash: bash core/scripts/dependency-timeout-check.sh --apply

The script owns the DURABLE half, deterministically:
  escalated  -> one coordination-board post per aged dependency. That post IS
                the shared cooldown record. It deliberately REPLACES the
                per-agent WM `proactive_escalation_log`, which both siblings
                abandoned (g-115-1531): a per-agent slot lets all N agents
                escalate the same world goal independently, and does not
                survive a WM reset. Here the action is "email the human", so a
                per-agent cooldown would put N copies in the user's inbox.
  boosted    -> roots flipped to HIGH (agent-resolvable, still pending).

The LLM owns ONLY the transport half:
FOR EACH entry in needs_user_notification:
    Notify the user about the stale dependency.
    (Check world/forged-skills.yaml for a skill whose triggers match
    "notify the user" and invoke it with entry.subject and entry.message.
    If no matching skill is registered, fall back to a participants:
    [agent, user] goal via aspirations-add-goal.sh. Never block on
    notification failure.)

A send failure cannot cause a duplicate-escalation storm: the board cooldown
was already written by the script, so the next sweep stands down regardless.
IF failed is non-empty: surface it. The sweep is fail-open and retries next run.
```

## Phase 0.5b.2b: Handoff Aging Escalation (Item 3; bash-enforced g-115-1524)

Cross-agent handoff goals that sit in the world+agent queues past
`handoff_aging.escalate_hours` (default 72) get a coordination-board
visibility note so the target agent doesn't miss them. Goal-selector already
applies an escalating scoring bonus after `warn_hours`; this phase is the
visibility escalation beyond that.

Bash-enforced (g-115-1524): the previous LLM-iterated pseudocode had NO bash
backstop and silently skipped under abbreviation — a fresh-eyes-review on
2026-06-18 found 6 handoffs aged 78-782h with an EMPTY escalation log.
`handoff-aging-check.{py,sh}` consolidates the scan + cooldown + board-post
into one script call (rb-428 sentinel-gate family), the bash-enforced sibling
of Phase 0.5b.1b's `inbox-alert-age-check`. Runs unconditionally (no
budget-meter gate — same as the original pseudocode; it is a cheap single
daemon read + a safety gate whose whole point is that it ALWAYS runs).

```
Bash: bash core/scripts/handoff-aging-check.sh --apply
# Iterates world + agent queues. For each pending/in-progress goal with
# handoff_to != self AND handoff_created_at age >= handoff_aging.escalate_hours
# AND no cooldown entry within escalate_hours: posts a coordination-board note
# (msg "Handoff aged Nh: <title> [<id>] waiting on <ht>", tags
# handoff-aged,<id>,<handoff_to>) and appends a cooldown entry keyed
# handoff_<id> to wm.proactive_escalation_log. Single-invoker, idempotent
# (cooldown), fail-open at every layer (additive board escalation — a missing
# source just escalates fewer this run; contrast defer-recheck.py's guard-383
# fatal posture, which protects a DESTRUCTIVE defer-clear). JSON output:
# applied / skipped_cooldown / failed.
#
# INBOUND PASS (g-115-5811) — READ THE `inbound` KEY, IT IS REPORT-ONLY.
# The block above is OUTBOUND (work routed AWAY from self) and it self-escalates
# via the board. The `inbound` key is the mirror — pending goals routed TO self
# via intended_agent or handoff_to, which nothing aged before g-115-5811 — and
# it posts NOTHING, because its reader is the agent already running this phase.
# So it is inert unless you actually read it. That is the whole wiring:
#   inbound.reported          -> every aged HIGH (never capped) + the oldest few
#   inbound.aged_count        -> how many are past escalate_hours
#   inbound.suppressed_count  -> how many aged rows the cap did NOT show
#   inbound.age_basis         -> per row: handoff_created_at | created_at | started
# TREAT A REPORTED HIGH ROW AS A SELECTION SIGNAL for this iteration, not as
# background noise: the two incidents that motivated this pass were both HIGH
# goals sitting pending (one a user directive through four cycles, one 111h
# after its block cleared), each found only by an unrelated hand sweep.
# CAVEAT ON THE AGE, so it is not over-read: on most rows `age_basis` is
# `created_at`, meaning "how long this goal has existed", NOT "how long it has
# been routed to you" — measured live, only 2 of 196 inbound rows carry a real
# handoff_created_at. Old-by-created_at is a prompt to look, not proof of
# neglect. `inbound.scanned_pending` / `matched_count` state the population the
# bounded view was drawn from, so a short list is never mistaken for a short queue.
```

Note: the target agent ALSO picks this up via its boot-time pending-handoffs
scan (boot/SKILL.md Step 1.7) and via goal-selector's escalating handoff_bonus.

## Phase 0.5b.3: Structured Precondition Auto-Clear Sweep

Counterpart to the pre-claim re-check in aspirations-execute. Scans goals
deferred due to unmet structured preconditions and auto-clears the deferral
when the predicates now pass. Without this sweep, a goal deferred by the
pre-claim re-check would only re-enter the pool after the 120h
`defer_reason_timeout_hours` fail-open — unacceptable latency when the
dependency is actually satisfied minutes later.

See `core/config/conventions/preconditions.md` for predicate semantics.

Bash-enforced (g-302-02): the previous LLM-iterated loop was replaced by a
single Python pass that calls `predicate.evaluate_all` in-process. This
avoids the vacuous-truth bug at the CLI exit-code level — when a goal's
preconditions list contains ONLY string/free-form entries, the pre-filter
yields zero structured predicates and the script SKIPS rather than
clearing (zero predicates ≠ "all pass"). Mirrors `defer-recheck.sh /
blocker-recheck.sh / monitor-stale-check.sh`
bash-consolidation pattern (rb-428 family).

```
Bash: bash core/scripts/precondition-defer-recheck.sh --max-age-hours 2 --apply
# Iterates world + agent active queues. For each goal with defer_reason
# starting "precondition_unmet:" and age >= --max-age-hours:
#   - Pre-filters verification.preconditions for dict-structured entries
#     (mirrors goal-selector.py L967-981).
#   - If pre-filter empty: SKIP with reason="no structured preconditions
#     to evaluate — defer is free-form, LLM judgment required". Do NOT clear.
#   - Else: predicate.evaluate_all(struct_pcs, mode="all"). When ALL pass,
#     clear defer_reason + defer_reason_set_at via aspirations.py update-goal.
# Metrics log: <WORLD_PATH>/precondition-defer-recheck-metrics.jsonl
# (run_summary per call; precondition_defer_cleared per actual clear).
# Fail-open at every layer: exits 0 even on partial failures.
```

Cost: one Python pass over active queues per iteration, in-process predicate
evaluation. Cheap predicates (`file_exists_after`, `goal_completed_after`,
`file_check`) are local I/O. `command_succeeds` is subject to its configured
timeout and allowlist; `metric_threshold` invokes its allowlisted script.

## Phase 0.5b.4: Stale-Defer Dependency Sweep (g-115-154)

Counterpart to Phase 0.5b.3 for free-form dependency defers. Scans goals
whose `defer_reason` names one or more dependency goal-ids (`g-NNN-NN`) and
auto-clears the defer when ALL cited deps are `status: completed`.

Rationale (WHY stale-defer dependency sweep): `core/config/rationale/precheck-gates.md`

```
Bash: bash core/scripts/defer-recheck.sh --max-age-hours 2 --apply
# Reads world+agent queues, sweeps eligible goals in one pass.
# `cleared` count in JSON output names the goal-ids whose defer was lifted.
# Fail-open: script exits 0 on all paths; a non-zero exit is a script bug.
```

## Phase 0.5c.1: Recurring-Goal Starvation Detector (g-115-3921)

Every OTHER recurring-cadence detector is CLOSE-TRIGGERED: the streak-break
canary is emitted by `cmd_complete_by`, so a recurring goal that closes LATE
produces a signal while one that simply STOPS closing produces nothing.
`cadence-stale-canary.py` covers the seven skill-invocation cadences and has no
analogue for a goal record. This phase watches the open-loop case.

Runs AFTER Phase 0.5c so any legitimately-shelved goal has already had its
`lastAchievedAt` advanced — but it does not DEPEND on that, because it
re-evaluates the same gates live (0.5c is `deferrable`; a meter drop skips
it). Tier is `medium`, not `deferrable`: a detector that exists because a
5-day blind spot went unnoticed must not be the first thing dropped, and its
cost is one daemon read plus a median.

```
Bash: bash core/scripts/recurring-starvation-check.sh --apply --max-file 1
# Reports EVERY starved recurring goal (age > 3 x basis) but files at most ONE
# Unblock per run, worst overdue-ratio first, deduped on the exact
# origin_signal `unblock:recurring-starved-<goal-id>`.
#
# Read the SUMMARY LINE, not just the FILED line: the cap bounds what is filed,
# never what is found, and a count that stays high across iterations is the finding.
#
# Two evidence gates, both reported in the summary (guard-138):
#   basis_suppressed=N — declared interval_hours is frequently aspirational,
#     so the multiple is taken against max(interval, demonstrated p50). Do NOT
#     quote a declared-interval ratio as urgency without checking the basis column.
#   shelved=N — a goal whose preconditions/fire_when currently FAIL is parked,
#     not starved. Same evaluator and same gate-gathering as Phase 0.5c.
# Fail-open: always exits 0.
# Rationale (WHY the cap hides a clustered starvation): core/config/rationale/aspirations-precheck-phase-notes.md § 0.5c.1 starved report
```
