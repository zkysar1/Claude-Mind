# Rationale: fresh-eyes-review SIGNALS_JSON Field Derivations

Referenced from `.claude/skills/fresh-eyes-review/SKILL.md` Phase 5.5. The measured
evidence behind two field specs. The second is stated inline at the call site. The first
left `SIGNALS_JSON` on 2026-12-22: `self-assess-and-decide.sh` never used it.

## Why `completion_health` excludes single-goal `asp-xw-` imports

Measured 2026-08-06 (bravo): 27 active world aspirations, 9 of
them single-goal `asp-xw-` cross-world imports -> raw mean **0.5025** vs filtered
**0.7537**, a 0.25 swing from records that represent no completable work. Each
such import is one goal wearing an aspiration's clothes: it contributes a hard 0.0
carrying the same weight as an 897-goal aspiration, so it does not measure
portfolio health, it dilutes it.

WHY THE EXCLUSION WAS STATED INLINE AND NOT LEFT TO THE GUARDRAIL, before the script
below applied it (guard-1984):
guard-2829 names this exact field verbatim and is retrievable, and two consecutive
bravo passes (N=20, N=21) still passed the RAW figure, each catching it only
afterwards by reading the prior pass's handoff. A guardrail cannot outvote the
instrument it guards — it fires when a reader happens to retrieve it, while the
inline spec was read by everyone who ran the ritual. Same shape guard-1877 /
Phase 2.3b already demonstrated one phase up.

Since 2026-12-18 neither ritual computes the figure: `consolidation-health.sh`
prints `completion_health` (this exclusion applied, `completion_health_excluded`
counting what it left out) beside its unchanged `avg_completion`. A review's series
point that records the figure takes it from there (fresh-eyes-review Phase 2.0), so
one point compares with the next.

## Why an affirming partner-belief counts as CONFIRMING

`confirming_signal_fraction` exists so the `act_later` gate fires on NET-DIVERGENT
signal rather than gross volume — it PULLS the g-115-1680 lever
`self-assess-and-decide.sh` already had but that Phase 5.5 was leaving at the 0.0
default.

WHY (g-115-1742, alpha 2026-07-03): an affirming partner-belief — a correct
external read of a stable, in-lane Self — is STABILITY evidence, not
change-pressure; counting it toward `act_later` was a false-positive treadmill.
Measured: evo=5 (3 fresh-affirming + 2 stale), self 2d fresh, portfolio in-lane →
wrongly returned `act_later`, re-filing a follow-up Idea every review for the sole
reason that partners correctly read this agent.

A STALE belief (staleness_days > 14) is likewise confirming: an aged partner read
is not current drift-pressure.

## Cross-references

- guard-2829, guard-2804 — the `asp-xw-` exclusion
- guard-1877 — the Phase 2.3b instance of the same inline-vs-guardrail shape
- guard-1984 — a guardrail cannot outvote the instrument it guards
- g-115-1680 — the lever; g-115-1742 — the treadmill incident
- `.claude/skills/fresh-eyes-review/SKILL.md` Phase 5.5 — consumer
- `core/config/rationale/fresh-eyes-self-assess-axes.md` — sibling extraction

## Why ANSWERED is a CONFIRMING disjunct, and why its absence cost three fires

Relocated from `.claude/skills/fresh-eyes-review/SKILL.md`'s signals envelope
under the on-demand-skill injection ceiling (g-115-6690, 2026-09-10) — nothing
deleted; the envelope keeps the rule, this keeps the history.

An **ANSWERED** belief (`answered_by` non-null, carrying a durable answering
record dated after `last_observed`) is CONFIRMING. That disjunct was stated only
in `guard-5863` for three consecutive fires while this instrument kept counting
the belief as divergent — the guard-1984 class: a guardrail cannot outvote the
instrument it guards, so the operative half must live in the envelope spec, which
is where the counting happens.

An AFFIRMING partner-belief is **stability evidence, not change-pressure**.
Counting it toward `act_later` was a measured false-positive treadmill
(g-115-1742): the ritual re-filed a follow-up Idea every review on signals that
said the agent was on-lane.
