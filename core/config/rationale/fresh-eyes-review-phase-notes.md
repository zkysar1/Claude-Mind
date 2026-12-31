# Rationale: fresh-eyes-review phase notes

Referenced from `.claude/skills/fresh-eyes-review/SKILL.md`. The explanations for
the skill's other phases, moved word for word (g-393-45) so the text re-sent
after every compaction keeps only what a pass does.

## Why the user is not asked (intro)

```text
The user reviews changes via git log and tracked signals at their own pace.
This follows the same pattern as Self evolution (guard-380, 2026-04-22):
the agent acts, the user reviews retroactively and reverts if they disagree.
```

## Why Step 0's check runs at Phase 2.2 (Step 0)

```text
Step 0's convention check rides Phase 2.2's `fresh-eyes-briefing-reads.sh --from
2.2 --conventions` call (LLM-reduction item 543) instead of a separate
`load-conventions.sh` call before Phase 1. Nothing before 2.2 uses the
`aspirations`, `session-state` or `working-memory` conventions: Phase 1 runs the
cadence script, 2.0 reads the series shard and 2.1 reads self.md. A `--cadence`
pass that stops at the gate no longer spends the call. If a step before 2.2
comes to need one of them, move the check back to Step 0.
```

## Why completion comes from progress (2.2)

```text
non-terminal goals here: asp-335 read 0/122 from it against 989/1106 from
`progress`, and the derived `completion_health` read 0.0000 (guard-3410).
```

## Why a standing directive outranks the internal gate (2.2b)

```text
# The Phase 3 "are we working on the right problems" verdict is an assessment
# of the work mix against what SHOULD be worked on. The agent's own gate (e.g.
# self.md's PM-First Gate) is only half that standard: a standing user
# directive in team-state OUTRANKS it, and an internal gate can pass cleanly
# while the mix violates the directive — because the gate does not know the
# directive exists. That is a vacuous pass, not sanction.
```

## Why pending-question signals are classified this way (2.3)

```text
# The old sq-012/tags filter matched nothing fleet-wide (retired protocol; guard-1922,
# guard-1419). WHY:
```

```text
records outside the window and questions whose `status` is closed (a consumed
    signal is not change-pressure, g-115-2486), and counts `type: scope-decision` or
    text naming `agents/<agent>/self.md` as a pq_signal even when a product repo
    occasioned it (23 false P=0 readings came from reading it the other way:
    guard-5433).
```

## Why the findings board is read too (2.3b)

```text
# Pending questions are not the only self-evolution surface. A self-drift
# or self_evolution finding posted to world/board/findings — by a partner
# agent, or by this agent's own strategic-scan / fresh-eyes-followup — is
# ALSO a self-evolution signal that Phase 2.3 above never read (rb-1279).
```

## Why the board filters run in this order (2.3b)

```text
states for directives). Taking
    (a)'s prose disjunct before (b)'s exclusion is what inflates the count:
    ⚠ **DIRECTION IS ONE-SIGNED FOR EVERY FILTER BELOW, WHICH IS WHY NO MISS HERE
    IS HARMLESS:** every post that escapes any of them INFLATES
    `self_evolution_signals_count`, which Phase 5.5 reads as change-pressure, so
    each failure pushes toward a false `act_later` and never toward a missed one.
    Five near-misses in this step have shared that sign (guard-2019, the
    guard-1877 tag-form family, guard-6056).
```

```text
A tag
           says who should READ a post, never whose identity it is EVIDENCE about.
           So when
```

```text
**The test lives INSIDE (a0): do NOT move (a0) below (b) or make it
           fall through** — (a0)'s precedence is load-bearing (guard-1877) and (b)
           is reachable only for untagged posts, so that trade swaps this defect
           for the one guard-1877 was written against.
           Two of its fixtures share a tag SHAPE and have OPPOSITE verdicts, so no
           tag-count rule can work: rationale § "The subject test and its three
           fixtures".
```

## Why partner beliefs are weighted hypotheses (2.6b)

```text
# Each agent is the SOLE writer of agent_status.<self>.beliefs, so a partner's
# sublist holds what THAT partner believes — including beliefs directed at THIS
# agent. A fresh-eyes self-audit treats those external perspectives as
# confidence- AND staleness-weighted HYPOTHESES about this agent's identity /
# drift — NEVER as ground truth, and never substituting a partner's self.md or
# aspirations for an observed belief. Canonical signal: bravo's "cross-domain
# stretch" belief about alpha, which the 2026-06-18 briefing otherwise saw only
# from alpha's OWN prior review — the team's external read was invisible until
# this step.
```

```text
An answered belief is discharged: without this
  # filter it re-counts every fire until its holder's next review, one-signed toward
  # a false act_later.
```

## Why each belief is read to full length (2.6b)

```text
→ **READ EACH BELIEF TO FULL LENGTH BEFORE CLASSIFYING IT.** A partner belief
    states the OBSERVATION first and its QUALIFYING INTERPRETATION last, so a
    fixed-width display slice reliably shows a drift claim and cuts the clause
    retracting it. This is `guard-1421`'s rule ("a truncated entry is UNREAD — do
    not tune the slice") on a third store, with `guard-2043`'s mechanism (what you
    cut is what matters, because qualifiers accumulate at the END).
    Measured case (every qualifier past char 245): core/config/rationale/
    fresh-eyes-review-signal-history.md § 2.6b measured case.
  → **The stake is arithmetic, not presentation.** This classification becomes
    `confirming_signal_fraction` below, so a truncated read is laundered into a
    number the Phase 5.5 helper cannot audit. Measured here on one unchanged
    signal set: 0.5 → `act_later`; 0.75 and 1.0 → `no_change`. Note the DIRECTION
    — a belief's head states what CHANGED (that is why the partner wrote it), so
    truncation is biased toward reading change-pressure the author explicitly
    disclaimed: always toward a false `act_later`, the same direction as the Phase
    2.3b receipt leak above. When a belief carries no explicit disclaimer, say the
    classification is a judgment and report the fraction BOTH ways.
```

## How the belief writer supersedes, and what --domain enables (2.6c)

```text
(one-per-partner, hard cap 10 —
# no unbounded growth) and is lock-safe via the daemon.
```

```text
It makes the belief
  # contradiction-checkable: aspirations-precheck Phase 0-pre.0a later compares
  # the partner's FRESH current_focus against this recorded domain and, on a
  # sustained mismatch, forces a belief revision.
```

## Why the observations are encoded (5.6)

```text
Phase 5.5 routes at most ONE finding to a durable home (a Self edit via
`act_now`, or an Idea goal via `act_later`). Every OTHER observation in the
Phase 3 briefing — category-distribution evidence, completion-health
patterns, partner-activity signals, self-evolution-signal aggregations,
candidate-rebalance rationale — otherwise lands ONLY in the transient `temp/`
staging file, which is invisible to `/prime` and `retrieve.sh` and is drained
away over time. This step encodes the observations that have no other durable
home, so the briefing's knowledge survives after the staging file is drained.
Modeled on
`/felt-sense-checkin` Phase 1.
```

## Why the briefing is staged in temp/ (4)

```text
archives it to `temp/drained/`, so it
never enters the `/drain-temp` queue as already-encoded slush (g-115-1838,
`core/config/conventions/temp-store.md`). HH-MM-SS keeps same-day fires apart.
```
