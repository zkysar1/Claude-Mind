# Spark handler: Program-Alignment Boost Handler

Read by `/aspirations-spark` only when `boost-sparks-consume.sh` prints `BOOST: consumed`; its Program-Alignment Response step points here. The script has already read `boost_generative_sparks` and cleared it, so the flag does not re-fire on the next iteration even if a step below errors (otherwise a single misalignment escalation loops forever).

The `aspirations-select` Program-alignment probe (see `aspirations-select/SKILL.md`
§ Self-Alignment Check, Program-alignment probe) reads `world/program.md` every
`check_interval_goals` iterations, asks the LLM whether the top-ranked goal
materially serves The Program, and increments `program_misalignment_streak`
in working memory on misalignment. When the streak reaches 3, the probe sets
`boost_generative_sparks = true`. This phase is the consumer for that flag —
without it, the probe's terminal action is a dead signal and the framework-vs-
domain self-correction mechanism never fires.

```
Log: "▸ Program-alignment misalignment streak triggered — forcing aspiration_generation spark with product-domain bias"

# Fire sq-007 (aspiration_generation) unconditionally — bypasses the
# routine-spark filter's escalation gate. The bias toward product-domain is
# communicated through the in-turn LLM question prompt below; the
# Extended layer (E1 in the aspiration-management plan) will formalize
# the bias via aspiration-generation-strategy.yaml domain_class_targets.

Ask sq-007: "The Program-alignment probe detected a misalignment streak
  of 3 — my recent goals have drifted from The Program's primary
  product focus (read world/program.md for the current domain) toward
  framework-meta work. What new PRODUCT-DOMAIN aspiration would
  materially serve The Program right now? Consider domain-specific
  quality improvements, end-user-facing pipeline work, integration
  work, or competitive-landscape response — whatever The Program
  identifies as its primary value surface. Do NOT propose framework-
  meta, agent-health, or cognitive-core aspirations — those are what
  triggered the streak."
Bash: spark-questions-increment.sh sq-007 times_asked
IF sq-007 produces a concrete aspiration candidate:
    Bash: spark-questions-increment.sh sq-007 sparks_generated
    Invoke /create-aspiration from-self --plan with the candidate
    description and explicit product-domain framing. The LLM passes the
    product-domain preference through the candidate text; Phase B of
    create-aspiration evaluates it normally.

# Log the causal chain so future reflection can attribute outcomes to
# the alignment intervention. Posted as a finding so correlations
# between probe firing and spark-generated aspirations are discoverable
# cross-agent. (journal-add.sh takes stdin JSON with a journal_file key
# — it is not a free-form telemetry sink; board-post fits this one-line
# event better.)
Bash: echo "Misalignment streak consumed: sq-007 fired with product-domain bias; outcome={candidate_created|no_candidate}" | board-post.sh --channel findings --type finding --tags "program-alignment,spark,sq-007"
```
