# Aspirations-Precheck Digest — the bodies of the phases the entry battery runs

Loaded by `core/scripts/load-precheck-digest.sh`. Holds the PROSE of the
deferrable-tier precheck phases: measured markers, parse-shape warnings,
incident traces. Extracted by g-115-6583.

**The chain skeleton did NOT move.** Every `## Phase` header, every budget
`meter check`, and every `IF decision == "drop" ... continue to Phase Y`
line stays in the SKILL.md, because those are control flow — moving them
breaks the drop-branch chain that `test_precheck_phase_chain.py` pins (and
did break it, in this goal's first attempt). The always-run and medium lanes
the entry battery runs came later; the cadence battery and the
completed-not-closed drain still stay inline.

**Three parts, each under one Read.** At 118,952 bytes the single file was
larger than one Read returns (~65 KB), and a paged read never counts as
loaded, so the loader kept printing its path. It is split in file order:
this part (Phases 0.5b.6 through 0.5c), `aspirations-precheck-digest-2.md`
(0.5g through 0.5k) and `aspirations-precheck-digest-3.md` (the entry
battery's always-run and medium lanes). Every `▸ Body` line in the skill is
the call that prints its section. `test_precheck_digest_fits_one_read.py`
fails if any part grows past one Read.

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
Bash: bash core/scripts/audit-deferred-defers.sh --surface --post-routing --output json
Parse stale_structured[] + narrative_only[] (each row has age_days and owner).
IF both lists are empty:
    continue silently to Phase 0.5b.14   # the clean, common case
ELSE:
    FOR EACH e in stale_structured[:5]:
        Output: "▸ ⚠ STALE DEFER: {e.goal_id} ({e.src}) [{e.asp_id}] frozen {e.age_days}d — well-formed prefix, but re-derive BOTH axes (premise still true? reason still valid?): {e.title}"
    FOR EACH e in narrative_only[:3]:
        Output: "▸ ⚠ NARRATIVE DEFER: {e.goal_id} ({e.src}) — defer reads as excuse, not structural block: {e.title}"
    # The script posted each row another agent owns to its lane (routing_*,
    # 0.5b.12's cooldown): never hand-post. Re-derive and clear only a row whose
    # owner is you or null, and only on fresh evidence.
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
Bash: bash core/scripts/human-blocked-defer-join.sh --post-routing --output json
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
    # The script posted each hit another agent owns to its lane (routing_*):
    # never hand-post. Re-derive only your own or an `either` hit, and only after
    # reading the cited pq or post — never on the join alone.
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
Bash: bash core/scripts/dependency-cycle-check.sh --post-routing --output json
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
    # The script posted each goal another agent owns to its lane (routing_*):
    # never hand-post, and do NOT edit another agent's edges (guard-1007 family).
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
Bash: bash core/scripts/hypothesis-terminal-goal-check.sh --post-routing --output json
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
        Output: "▸ HYPOTHESIS TERMINAL (not my lane — {e.lane}, claimed_by={e.claimed_by}, intended={e.intended_agent}): {e.goal_id} — routed by the script (routing_*); never close (guard-1007)"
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
Bash: bash core/scripts/locus-sweep.sh --post-routing --output json
Parse population + bracket + this_box.counts + this_box.candidates.
IF the command exits 2:
    Output: "▸ ⚠ LOCUS SWEEP CONTROL REGRESSED — the classifier is broken; the census is NOT a clean read (guard-2421)"
ELIF this_box.counts.candidate == 0:
    continue silently to Phase 0.5b.19   # the common case on most boxes
ELSE:
    Output: "▸ LOCUS: {population} deferred, locus-bound between {bracket.floor} and {bracket.ceiling}; {counts.candidate} name a locus THIS box satisfies"
    FOR EACH c in this_box.candidates[:5]:
        Output: "    {c.goal_id} ({c.band}) — {c.why}: {c.title}"
    # Read the row before acting; the script posted each candidate another
    # agent owns to its lane (routing_*): never hand-post or re-route.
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
Bash: bash core/scripts/abandoned-claim-check.sh --apply --post-routing --json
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
   the script routed it to the holder's lane (routing_*, guard-1007), or file
   ONE Investigate naming the ids; a held dead holder is a LEAD (corroborate,
   then body-claims-release.py). Report dead_holder_examined, _unread and
   _releasable BESIDE the count; unread means "not judged", never "alive". Why:
   rationale/claim-hold-evidence.md.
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
