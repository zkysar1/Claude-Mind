# Spark Phase 6.5: Lesson Creation Digest

Referenced from `.claude/skills/aspirations-spark/SKILL.md` → Phase 6.5, at the
four points where a lesson is written: the reusable-reasoning-pattern block, the
safety-hazard block, and the two creation branches of Operational Gotcha
Auto-Detection. Loaded on demand — never in the hot path. Each section is read
only after the skill's own gate held and its `lesson-dedup-probe.sh` call found
no existing entry to strengthen; most spark runs write no lesson and never open
this file.

Moved word for word from the skill on 2026-12-22 (LLM-reduction item 413), so
every spark run reads about 4 KB less. The gates, the gotcha signal list, the
PLACEMENT CHECK, every dedup probe and the strengthen and retire branches stay
in the skill, so whether a lesson is written is still decided there. The words
"reusable-reasoning-pattern block above" in § gotcha reasoning-bank mean
§ reasoning-bank in this file, which carries the 1-10 poignancy rubric.

## § reasoning-bank

```
        Create reasoning bank entry via reasoning-bank-add.sh:
          # `id` and `created` auto-set by the script inside the file lock.
          # Omit both — capture the assigned id from stdout's full-record JSON.
          title: concise name for the insight
          type: success | failure   # success if from a working approach; failure if from debugging/fixing
          category: goal's category
          # Differentiated extraction prompt by type (g-306-23, ReasoningBank §3:
          # success and failure carry different reusable signal, so prompt them apart):
          #   type==success → EXTRACT-VALIDATED-STRATEGIES: name the reusable
          #     strategy/heuristic that WORKED, the preconditions under which it
          #     applies, and WHY it succeeded — framed as a pattern to REPEAT.
          #     ("What is the validated, transferable approach here?")
          #   type==failure → EXTRACT-COUNTERFACTUAL-PITFALLS: name the specific
          #     pitfall to AVOID, what went wrong, and the counterfactual — the
          #     corrective action that SHOULD have been taken instead.
          #     ("What is the avoidable pitfall, and what should have happened?")
          content: per the type-matched prompt above — a validated strategy to repeat
                   (success) OR a counterfactual pitfall + its correction (failure)
          applies_to: <any|framework|domain|specific>  # REQUIRED. any=cross-cutting methodology; framework=this framework's skills/scripts/gates; domain=this agent's deployment domain (the specific services, products, workflows the agent is deployed into); specific=single-incident
          when_to_use: {conditions: [<trigger>]}
          source_goal: goal.id
          source_reflection_id: "ref-{goal.id}-{timestamp}"  # MR-Search: enables reflection quality tracking
          poignancy: <1-10>   # g-306-26 producer (BRD Gap 1a / Generative Agents 2304.03442):
                              # LLM-rated importance at write so the field populates (else the
                              # g-306-08 retrieve blend stays a permanent no-op on an all-null corpus).
                              # 1-3 routine/expected · 4-6 useful · 7-8 pivotal/surprising · 9-10 mission-altering.
                              # Rate how durable + impactful this lesson is for FUTURE retrieval.
        Log in journal: "Immediate learning: created {rb-id from stdout} from {goal.id}"
```

## § guardrail

```
        Create guardrail via guardrails-add.sh:
          # `id` and `created` auto-set by the script — omit both; capture
          # assigned id from stdout's full-record JSON.
          rule: what to check or avoid
          category: goal's category
          trigger_condition: when this guardrail applies
          source: goal.id
          source_reflection_id: "ref-{goal.id}-{timestamp}"  # MR-Search: enables reflection quality tracking
        Log in journal: "Immediate guardrail: created {guard-id from stdout} from {goal.id}"
```

## § gotcha guardrail

```
                Create guardrail via guardrails-add.sh:
                  # `id` and `created` auto-set — omit both; capture from stdout.
                  rule: the prescriptive lesson
                  category: goal's category
                  trigger_condition: when this gotcha applies
                  source: goal.id
                  tags: ["ops-gotcha"]
                Log: "OPS GOTCHA (guardrail): {rule} from {goal.id}"
```

## § gotcha reasoning-bank

```
                Create reasoning bank entry via reasoning-bank-add.sh:
                  # `id` and `created` auto-set — omit both; capture from stdout.
                  title: "Gotcha: {concise description}"
                  type: failure
                  category: goal's category
                  content: what happened, why, and how it was fixed
                  applies_to: <any|framework|domain|specific>  # REQUIRED. ops gotchas about external services / domain infra → domain; framework-internal gotchas → framework; cross-cutting → any
                  when_to_use: {conditions: ["{error pattern or symptom}"], category: "{goal.category}"}
                  source_goal: goal.id
                  tags: ["ops-gotcha"]
                  poignancy: <1-10>   # g-306-26 producer — see the 1-10 rubric in the
                                      # reusable-reasoning-pattern block above. Ops gotchas
                                      # are typically 5-8 (a reusable pitfall worth retrieving).
                Log: "OPS GOTCHA (reasoning bank): {title} from {goal.id}"
```
