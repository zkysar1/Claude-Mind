# Rationale: The Completed-Not-Closed Drain

Referenced from `.claude/skills/aspirations-precheck/SKILL.md` Phase 0.5g.7. Why the
drain's CLOSE runs through `iteration-close.sh --phase verify --drain`, why the drainer
writes the evidence rows, and the history of the `--hold` ledger.

## Why the drain closes through verify (g-375-146)

Until g-375-146 the drain closed a row with `aspirations-complete-by.sh --key-finding`
plus an `outcome_class` write. complete-by runs no gate, so every check in `do_verify`
(the domain-suite gate, the closure-evidence gate, close-review checks A and B, the
candidate refusal, the uncommitted-work gate on the status write) skipped every drained
close. Measured 2026-10-06 on a fleet box (rb-12914's method, the gate-firing log in
the 60 s before each close): the reducer's closes of goals other sessions executed
carried zero do_verify firings. A close-review gate switched on for the minds' own
sessions would therefore have left the drain as a way around it, so the drain now closes
the way every other close does, and `verify` stays the only writer of a close
(guard-7587).

`do_verify` was written for the session that ran the unit. With `--drain` the steps that
assume so take a drain branch, and every gate still runs:

- **Checkpoint writes** are skipped. The checkpoint is the drainer's own iteration's,
  anchored to its own goal or absent mid-precheck, so the writes were refused with a WARN
  prescribing `init --goal-id <drained goal>`, which would re-anchor the drainer to a goal
  it never ran.
- **The uncommitted-work gate** reads this box's working tree, which is the drainer's
  work, not the unit's. The auto-override says so, for both outcomes. Its audit row is
  written only when something is dirty.
- **The domain-suite gate** counts only the claim's sessions as the unit's (`--drain`).
  Counting the closer charged the drainer's own recent domain writes to the drained close
  and ran the suite for them. Those writes are checked at the closes of the drainer's own
  units.
- **The NEXT line** says to run no spark, state-update or learning-gate phase for the
  goal. The reducer's imperative would have run state-update for a goal the drainer never
  executed.
- **A refusal** prints the drain's remedy, not a retry or a revert, when the live
  status shows the write did not land. A write that landed is a close, even when an
  interruption ended the call after it, and an unreadable status is probed first.
  A malformed call (rc 2) gets the corrected retry.
- **The key finding** lands on the record and as the team-state `recent_completions`
  row, as complete-by's did. No state-update phase runs for a drained goal, and the
  goal-duplication gate matches new filings against those rows.

## Why the drainer writes the evidence rows

The closure-evidence gate (g-375-05) refuses a completed close unless the note carries
one `OUTCOME <n>: MET — <value>. Source: ...` row per verification outcome. Census of
the drain population in the world queue, 2026-10-06 on a fleet box, with each gate's
verdict function called directly (no gate firing logged):

| Population | Closure evidence | Check B | Close-risk tier |
|---|---|---|---|
| 99 rows | 75 refused (69 have no evidence table), 23 have no outcomes, 1 passes | 0 refused | 87 tier 2, 12 tier 1 |

Most backlog notes predate the table. The drain's own rule already asks the drainer
to judge each outcome on the evidence the note cites, so the drainer writes that
judgment down: the rows go on a copy of the note, passed as `--outcome-note-file`.
The rows must cite a source that resolves from the drainer's box. An outcome it cannot
source from there is a HOLD, because evidence only a dead Body holds cannot be reviewed
(guard-7485).

## Why a refusal is counted, and held

A refused close leaves the row open. The conservation line names it, with its gate, so
`consumed = closed + released + held + refused + skipped-moved` still adds up. A refused
row is held, so the next iteration does not meet the same gate at once. The exception is
a CLOSE REVIEW refusal: the gate has already requested the review, and the slate's review
hold keeps the row out until a verdict answers. An extra 24 h hold would only delay the
re-offer.

Once check A is on, each tier-2 drained close needs a peer verdict like any other. With
87 tier-2 rows in the 2026-10-06 backlog, switching check A on before the backlog drains
would queue them all for review at once.

## History: whose ledger a hold writes

The PEER LEG paragraph once said a peer's `--hold` writes to THAT peer's ledger and that
the hold belongs to the goal's holder. That was never true of the command it prescribed.
That `--hold` carries no `--agent`, so it always landed in the acting agent's ledger,
while the peer slate read the peer's. The hold suppressed nothing on any lane but your
own, silently, while still incrementing hold_count toward the third-hold Investigate
escalation (fixed by g-115-6494).

Passing `--agent` to `--hold` no longer changes the ledger. On the `(unattributed)` lane
it used to create `agents/(unattributed)/session/`, a directory for a bucket key that is
not an agent (path-resolution.md L1 cruft).

## Moved from Phase 0.5g.7

The WHY prose below was moved word for word from the Phase 0.5g.7 body of
`.claude/skills/aspirations-precheck/SKILL.md`, which keeps every step and command and
points at these sections.

### What the drain consumes

```text
Phase 0.5g.6 REPORTS the backlog on a cadence; this phase CONSUMES it, a few
goals per iteration, as an obligation the reducer discharges before selecting new
work. Worker-loop Phase 4a now closes each unit at end of unit (so steady-state
inflow is ~0), and THIS phase drains what still lands here (crashed Bodies,
pre-fix backlog, Phase 3.7 STRANDED holds).
```

### Why the drain is always-run

```text
Tier is **always-run**: it is bounded (default 3 rows, `completed_not_closed_drain
.per_iteration` in `core/config/aspirations.yaml`), costs one ~1s daemon read,
and it is an obligation, not a sweep — the tight zone is exactly when a backlog
would otherwise be deferred forever.
```

### The slate's population

```text
# Report-only (no --apply exists, and none must be added — see the 0.5g.6 note
# above for the two measured-rejected remedies). Prints the FULL population beside
# the bounded slate (guard-3830: a batch bound is never a scan result), the OLDEST
# eligible rows first, each with the note's OWN first line and any other goal
# ids the note names. Rows younger than `min_claim_age_hours` are held back
# (a live Body closes its own unit at Phase 4a; a fresh open+noted row is a Body
# mid-close, not backlog) and the reducer's own SID is excluded.
#
# POPULATION (widened 2026-08-16, zeta msg-20260816-195023-zeta-5111): OPEN
# (in-progress OR pending), non-recurring, `outcome_note` set, NO `defer_reason`.
# "Yours" = claimed_by you, OR unclaimed with `executed_by` you (a released
# claim keeps the note and the executor stamp, loses the holder). The first cut
# read only in-progress+claimed and reported ~clean while 220 pending goals
# carried a note (guard-1802: predicate narrower than the creating path).
# Each slate row prints `<status>/via-<claim|executed_by>`: a `pending/via-
# executed_by` row is one you executed and released — dispose it the same way;
# the close needs no live claim. Deferred rows are deliberately absent: the
# defer/precondition lanes own and re-probe them.
```

### Why the drain reads through --show

```text
Do NOT use
       `aspirations-query.sh --goal-field id … --full` here: that is 10k+ chars
       per goal, three per iteration, twice each, and a triage agent following
       exactly that instruction died of autocompact thrash on 2026-08-16.
```

### Why a hold is recorded

```text
RECORD it — a HOLD that writes nothing
                 is re-served next iteration, and because the slate is
                 oldest-first and bounded, three permanent holds starve every
                 row behind them forever (found by the 2026-08-16 review):
```

### Why the peer leg exists

```text
PEER LEG — "completions across agents" (2026-08-16). The slate is
holder-scoped by design (the HOLDER's reducer judges its own units), which
leaves one population with no drainer at all: a DORMANT or RETIRED holder's
finished work. stranded-claim-sweep KEEPs noted claims (never a close),
SKIP_STATUSES hides them from every selector, and no peer's slate enumerates
them — so they sit at in-progress until the holder returns, which for a
retired agent is never.
```

Since LLM-reduction item 369 the leg runs in code (`completed-not-closed-slate.sh
--peers`, module docstring "THE PEER LEG"): one store read, the canonical
`liveness-check.sh` call per stale peer, one shared `per_iteration` bound, exit 3
on an unread verdict. It drains on `dormant` or `retired`, as the prose did
(`_PEER_DRAIN_VERDICTS`): a retired holder's finished work is the case this leg exists
for, and draining it routes no new work to that holder.

### The hold-ledger rule as the phase stated it

```text
`--hold` writes to YOUR OWN ledger
        (`agents/<you>/session/cnc-drain-holds.jsonl`) on EVERY lane including
        this one, and the slate reads the file it wrote (g-115-6494). A hold is
        a decision YOU made about a row, not a property of the row's holder.
        Do NOT pass `--agent` to `--hold` to "match" the read (history:
        core/config/rationale/completed-not-closed-drain.md). Consequence to
        expect: a hold you take on a peer lane suppresses that row for YOU only;
        another agent draining the same lane holds it independently.
```

### The drain and g-115-6337

```text
**Relationship to the recurring drain goal g-115-6337.** That goal is the DEEP
pass (batch 10, full population census + trend, findings post) on a 12h cadence
and stays. This phase is the trickle that runs whether or not the selector ever
picks that goal, so a backlog can no longer accumulate merely because fresher
work outranked it. Both use the same canonical writers, so there is nothing to
reconcile between them; the only shared rule is: never bulk, always by evidence.
```

## Cross-references

- guard-7587: verify is the only writer of a close
- rb-12914: telling from the gate-firing log whether a close ran do_verify
- `core/config/rationale/domain-suite-gate-own-writes.md`: the own-writes narrowing the
  drained close's session set feeds
- `core/scripts/completed-not-closed-slate.py`: the population, the holds, the review hold
- `.claude/skills/aspirations-precheck/SKILL.md` Phase 0.5g.7: the consumer
