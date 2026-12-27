# Rationale: Felt-sense Phase 3 Gates 2, 3 and 3.5 (the three block signals), and Step 3.0's and Gate 1's history

Referenced from `.claude/skills/felt-sense-checkin/SKILL.md` Phase 3 (Gates 2, 3 and 3.5) and
`core/scripts/felt-sense-ownership.py` (`signal_verdict`). Since LLM-reduction item 387 the
`--signals` lane of `felt-sense-ownership.sh --phase 3` reads each mutable row's three block
signals through `blocked-signal-resolution-check.py`'s own normalizers and goal index, and prints
the gate each row settles. The skill keeps one paragraph per gate; the measured cases that shaped
each predicate are kept here, verbatim from the skill as of that move, so the reason for each
branch stays findable.

What the lane decides and what it leaves: it reads `blocked_by`, `blocker_ref` and `defer_reason`
and prints `KEEP BLOCKED (Gate 2)`, `UNREADABLE, skip (Gate 3)`, `RE-PROBE PREMISE (Gate 3.5:
ttl_expired)`, `RE-PROBE PREMISE (defer_reason)`, `NO SIGNAL` or `CANDIDATE`. It adds one reading on
top of the checker (a non-empty `blocker_ref` dict with no `type` is UNREADABLE whatever the checker
concluded) and never turns a checker verdict toward clear. One reading changed with the move: a
bare-string `blocker_ref` is resolved the way the checker resolves it (lookup first, so it reads
`CANDIDATE` when its referent is terminal), where the skill's old `isinstance(br, dict) and
br.get('type')` recipe skipped every string as LIVE. The `g-335-902` case under Gate 3 below is the
measurement behind that: the string shape is supported and auto-clears. The canonical re-probe,
re-stating a block, choosing `expires_at` and the unblock writes stay with the model.

## Gate 2 — one resolved signal does not authorize an unblock

A blocked goal can carry THREE independent block signals: `blocked_by` (a
dependency edge on another goal), `blocker_ref` (a structural blocker with
its own `type` / `expires_at`), and `defer_reason` (a narrative defer). They
are ANDed, not ORed. Resolving one leaves the others live, so confirm ALL
THREE are clear before flipping status — and prefer clearing the single
stale signal over unblocking the goal.

⚠ `blocked_by` IS POLYMORPHIC (list | bare str) — isinstance-check it before
iterating, exactly as Gate 3 below mandates for `blocker_ref`. Iterating a bare
string yields per-character pseudo-ids that resolve to nothing, so an
"every dependency is terminal" test is silently TRUE and releases a
correctly-blocked goal. Full measurement + the normalizer: **guard-5479**,
whose trigger names THIS phase. Written here because the guard predicted its
own recurrence "one field over" and it recurred here on 2026-09-01 (zeta)
— the guard was read only afterward, at pre-apply consult.

Measured the same window: `g-250-03-c` had `blocked_by: ['g-250-127']` where
g-250-127 was `completed` — a genuinely stale dependency edge — while its
`blocker_ref` (resource-contention, two named unmet conditions, `expires_at`
2026-07-28) was still live. "Dependency resolved → set pending" would have
released a correctly-blocked goal into the selection pool. Same shape as
guard-1540: a check watching a SUB-PART of what the block constrains returns
a false all-clear.

## Gate 3 — an UNREADABLE block signal is not a CLEAR one

Gate 2 says confirm all three signals are clear. A signal read through a
canonical accessor can come back `None` for two completely different reasons:
the block genuinely is not there, or the stored record predates the validator
and spells its keys differently. Both present as `None`, and Gate 2 as written
authorizes the unblock in both cases.

So `blocker_ref` is CLEAR only when it is absent or empty. A `blocker_ref` that
is present and non-empty but yields no recognized `type` is UNREADABLE — treat
it as a LIVE block and skip the goal. Failing closed here is the same posture
`quiescence-gate.py` C3 already takes on a missing `expires_at` (guard-487:
absent is not "not yet expired"), and the read-side twin of guard-961, which
requires `blocker_ref` to be a dict before any block-classification branch acts
on it.

Measured this window: `g-335-262` (echo's, `credentials-required`, a live IAM
`CreateTable` denial with `blocking_goal: g-115-3452`) read as
`blocked_by=None, blocker_ref→type=None, defer_reason=None` — all three
signals clear, an unblock candidate by Gate 2. The accessor was right; the
RECORD is non-canonical. `goal-schemas.md` closed the `blocker_ref` key
vocabulary in g-115-3532 and REFUSES `blocker_type` / `blocking_goal` /
`denied_action`, but only on the WRITE path — stored refs are never
re-validated on read, and this one predates the fix. It is already itemized in
**g-115-3543** ("g-335-262 has NO `type` key at all, plus 8 unrecognized
keys"), so a hit here needs no new goal — confirm it is on that list and move
on.

UNREADABLE HAS TWO SUB-SHAPES AND THEY HAVE DIFFERENT TRACKERS. "Confirm it is
on that list" is right, but the list above is scoped to `blocker_ref` DICTS. The
other sub-shape is a bare STRING where a dict belongs, and it is tracked
separately by **g-115-3843**, whose own text says it sits OUTSIDE g-115-3543's
dict-scoped enumeration. So a reader who meets a string ref, follows the single
pointer above, and finds only dict work can go wrong in either direction — file
a duplicate, or read g-115-3543's eventual close as having covered a record it
never enumerated.

Measured 2026-07-29 (bravo): of 12 blocked goals, `blocker_ref` types were 9
dict / 1 str / 2 None. The lone string was `g-335-228` carrying
`'pq-fox-vinheim-chardef-authoring'` — a pointer to a partner's private
pending-question. Note the detector shape that makes this visible at all:
`isinstance(br, dict) and br.get('type')` correctly returns `None` for a string,
so Gate 3 fires and the goal is skipped as LIVE, which is the safe outcome. But
a naive `br.get('type')` raises `AttributeError` on a string and a naive
`br.get('type') if br else None` inside a try/except reads it as absent — both
of which convert a fail-closed skip into a crash or a false all-clear. Keep the
`isinstance` form.

A STRING REF IS NOT A WEDGE, AND UNREADABLE-HERE IS NOT MALFORMED-IN-THE-STORE.
This gate's verdict describes THIS lane's reading, not the record's validity —
and because the posture is deliberately pessimistic, promoting it into a defect
claim manufactures false-POSITIVE repair work. Measured 2026-08-07 (alpha,
`uname -r` 6.8.0-136-generic): `g-335-902` carried
`blocker_ref: 'g-335-935'` — a bare string duplicating its own `blocked_by[0]`.
Gate 3 correctly skipped it. The next three inferences were all FALSE, and one
probe killed all three: `blocked-signal-resolution-check.py` declares the field
`dict | bare str | absent` in its module docstring, `_norm_blocker_ref` returns
`kind='str'` as a first-class case, and `_classify_ref` resolves the bare id
against the goal index LOOKUP-FIRST — so the ref auto-clears when its referent
goes terminal. It is a supported polymorphic shape, `guard-961` (a WRITE-path
rule for `goal-selector.collect_blocked`) is not violated by it, and nothing is
permanently blocked. The tell was already on screen and unread: that same sweep
had scanned this goal (`blocked_with_signal: 1`) and reported `dangling_ref: []`,
`undecidable: []`, `naive_would_unblock: []` — a purpose-built auditor calling
the record clean. Before filing a repair goal off ANY gate verdict, read the
normalizer in the module that OWNS the field, not the lane that merely consumes
it. (`guard-3010`; inverse error-direction of `guard-2345`.)

## Gate 3.5 — an EXPIRED block signal is not a RESOLVED one

Gate 2 covers a signal that is partly clear; Gate 3 covers one that is present
but unreadable. The third shape is a signal that is present, readable, and
simply **expired** — and it is the only one of the three whose false all-clear
is manufactured by an automated sweep *reporting success*, so it arrives
pre-endorsed and reads as diligence rather than as a claim needing a probe.

When precheck 0.5b.12 (`blocked-signal-resolution-check`) reports
`all_resolved` with basis `ttl_expired`, that basis establishes only that the
RECORD aged out. It says nothing about whether the premise cleared. So:

1. **Re-probe the premise with the canonical script before flipping status**,
   and frame the probe FORWARD from the previous probe's timestamp —
   `--since <prior-probe>`, not "newest N". Those are different sampling
   frames and only the first answers *has anything changed since* (rb-5170).
2. **If the premise still holds, do not unblock and do not merely re-gate the
   TTL.** RE-STATE the block in terms that are still true
   (`reclaim-routed-work.md` rule 5). A lapsed `external_id` usually names a
   condition one level DOWNSTREAM of the real wall, because it was written when
   its author assumed a nearer obstacle — the re-statement is where the finding
   is, not the re-gate.
3. **Set the new `expires_at` from the PREMISE's expected lifetime**, never a
   reflex window (guard-2427): a short re-gate schedules the next false
   positive rather than resolving anything.

Measured 2026-08-04 (zeta): `g-250-124` carried `blocked_by: []` and
`defer_reason: None`, so its infrastructure `blocker_ref` was the SOLE signal;
it expired at 12:27 and precheck reported `all_resolved / ttl_expired` ten
minutes later. The canonical re-probe returned 12 of 12 sessions non-clean
(`normal: 0`, `control_failed: 0`) — premise measurably still true five days
on, and the real wall one level upstream of what the `external_id` named. Under
Gates 1-3 alone this goal was an unblock candidate. Encoded as `guard-2620`;
`guard-2427` covers the narrower case where the expiry conflicts with a
`human_blocked:` defer.

FOLLOW-UP, same goal, 7 days on (2026-08-11, echo, `uname -r`
**6.8.0-137-generic**, own-cloud) — folded here rather than given its own block,
because a reader who meets the goal today will not find the shape described
above. As of that date **`g-250-124` carried `blocked_by: ['g-250-345']`**, with
`g-250-345` at `status=in-progress` (claimed by alpha) — so the sole-signal
`blocked_by: []` condition was GONE and rule 2's re-statement is what replaced
it. The block was re-stated in terms that are still true, not re-gated, which is
the remedy this section prescribes observed landing on the case that motivated it.

⚠ **THIS BLOCK CALLED THAT READING THE "END STATE" UNTIL 2026-08-30, AND IT WAS
NOT ONE.** Re-measured that day (bravo, `uname -r` 6.8.0-137-generic) with
the canonical reader (`aspirations-query.sh --goal-field id g-250-124 --full`,
guard-5460): `blocked_by: []`, `blocker_ref: None`, and a single
`precondition_unmet:` defer set 2026-08-29T23:27:06 naming a checkable premise
(outcome 2 needs a session with R>0 reaction opportunities). So the goal has now
cycled through THREE shapes — `blocker_ref`-only → `blocked_by` edge → defer-only
— and the 08-11 reading was a waypoint that this block asserted in the PRESENT
TENSE, which is the rb-5818 expired-reason class this very file corrects twice
elsewhere (the health-regression header, and the cadence-battery count). A worked
example is a dated reading like any other; never label one an end state.
Two things survive the correction, and they are the load-bearing ones. The
section's own warning — *do not read this as the defect class being retired* — is
now doubly earned: the instance did not stay repaired, it kept moving. And rule
2's argument is UNCHANGED, because the current shape is also a re-statement onto
a cheaper signal: a `precondition_unmet:` defer is re-probed every 2h by precheck
0.5b.3, whereas the original expired-`external_id` shape had no sweep that could
check it at all.

Two things that changes for a successor. **Do not read this as the defect class
being retired** — one instance was repaired by hand; nothing structural stops the
next `blocker_ref`-only goal from reaching `ttl_expired` the same way, which is
why `guard-2620` stays live. And **the re-stated form is CHEAPER to audit than the
original**, which is the practical argument for rule 2: a `blocked_by` edge to a
live goal is falsifiable in one query (probe the dependency's status), whereas the
expired-`external_id` shape required running the domain's canonical session probe
to learn anything at all. Re-stating a block does not merely make it honest — it
moves the premise onto a signal the next sweep can check in one call.

## Step 3.0 and Gate 1: the g-250-03-c case and Gate 1's origin

Moved verbatim from the skill's Phase 3 by LLM-reduction item 523 (main at be739d395d): the
measured case behind Step 3.0 (the RULE axis) and the Origin note under Gate 1. The skill keeps
Step 3.0's instructions, every Gate 1 clause, and Gate 1's reason for writing them out (a guard
carried by reference keeps going missing; both phases now call the same script). The "table
above" in the second paragraph is the sibling-scan audit table, now in
`core/config/rationale/felt-sense-phase2-readings.md` § Multi-Agent Safety Rule.

Measured 2026-07-29, and the reason this step exists: `g-250-03-c` was re-blocked
by **this very lane** on 2026-07-28T15:55, citing "DEV env-server is DOWN (0
running)" measured correctly with the canonical script — three days after
grant-009 (2026-07-25) retired that exact sentence as a valid reason. The probe
was right and the conclusion was wrong. Its other two conditions were left
explicitly "inconclusive, not negative", so after the retired one is dropped the
block rests on zero measured conditions. This is the canonical failure named in
`.claude/rules/reclaim-routed-work.md`, occurring inside the lane whose job is to
catch it — because the lane had a premise step and no rule step. guard-1783's
`times_active` was 0 until this firing.

Origin (g-335-315 window, 2026-07-27): the g-115-687 sibling-scan audit swept
sibling SKILLS (`/reflect-maintain` et al., table above) and missed the sibling
PHASE inside the very skill that carries the rule — this Phase 3 had no
claimed_by guard at all while Phase 2, forty lines up, had a full one with an
incident behind it. A guard on one scan and absent from its twin reads as
covered, which is why it survived two audits. **That is also why the clauses
above are written out instead of inheriting Phase 2 "verbatim": a guard carried
by REFERENCE is precisely the shape that keeps going missing in this file**
(g-115-5147, 2026-08-07). Since 2026-12-18 both phases call the same script, so
the predicate itself can no longer be present in one phase and absent in its twin.
