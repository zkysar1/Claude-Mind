# Lesson Regression Check

Loaded on demand by `.claude/skills/reflect-on-outcome/SKILL.md` Step 2.5,
before each lesson write. The skill keeps only the call sites, because it is
already over the on-demand injection ceiling (`core/config/hot-path-budget.yaml`).

A lesson used to go into the stores the moment it was extracted. A lesson that
would have changed a goal which already worked is over-general, and it will do
the same to the next such goal. Falsification-Gated Self-Evolution (FGSE, arXiv
2611.14326) measured this on four agent benchmarks: ungated lessons
overgeneralized and broke solved tasks, while testing each lesson on archived
solved cases before committing it held regression damage to 1.3%. GUARD
(2611.23476), RuHarness (2610.36826) and SKILLPLUMBER (2611.25429) gate the same
way. This check is the cheap form: at most five past goals and one narrowing pass.

Scope: the lesson writes in Step 2.5 (the confirmed strategy, including the
lucky-confirmed low-priority entry, and the corrected guardrail with its failure
entry). Contrastive (2.6) and simulated (2.6c) entries
are not covered yet.

## Procedure

1. **Probe set.** Read recent goal executions in the lesson's category:
   ```bash
   bash core/scripts/experience-read.sh --category "{hypothesis.category}" --type goal_execution --recent 8 --summary
   ```
   Drop the goal this lesson came from. Keep up to five whose summary shows the
   goal reached its outcome. These are the cases the lesson must not break. If
   the read fails, skip the check: write the lesson without `regression_check`
   and say in the Step 3 reflection that the check could not run. A failed read
   is not `no_cases`.
2. **Neighbour case.** Write, for yourself, one short case close to the lesson's
   situation in which following the lesson would be the wrong call.
3. **Judge each kept goal, and the neighbour case.** Would the lesson's trigger
   as worded (`when_to_use.conditions`; for a guardrail, `trigger_condition`)
   fire there? For a kept goal: if it fires, would following it have removed or
   blocked the step that made that goal work? Mark the goal HARMED only then.
   When the summary does not show the decisive step, read the record
   (`experience-read.sh --id <exp-id>`). When you still cannot tell, it is not
   HARMED, and say so in the Step 3 reflection. The neighbour case counts
   against the lesson when the trigger fires on it.
4. **Decide.**
   - No HARMED goal, and the trigger does not fire on the neighbour case:
     verdict `pass`.
   - Otherwise, narrow the lesson once, by adding the precondition that
     separates them to the trigger (and to the rule or content text where it
     states the scope). Judge the HARMED goals and the neighbour case again.
     The verdict is `narrowed`, with `narrowed_for` listing the HARMED
     experience ids, plus `falsification` when the neighbour case forced the
     narrowing. If only the neighbour case still fires afterwards, the lesson is
     still written as `narrowed`; say in the Step 3 reflection that it does.
   - A real past goal still HARMED after the one pass: withhold the lesson. A
     made-up case never withholds one. For a confirmed lesson, write nothing to
     the stores for it. For a corrected one, withhold only the guardrail: still
     write the failure entry, without `regression_check` and without
     `preventive_guardrail`. Either way, add this line to the Step 6 journal
     entry, which is the durable record of a withhold and how withholds are
     counted: `**Lesson withheld**: it would have broken {exp ids}`. A withheld
     lesson also skips Step 2.5b.
   - The probe set is empty (a new category): verdict `no_cases`, `checked: 0`,
     and write as before. If the neighbour case forced a narrowing, keep
     `no_cases` and add `narrowed_for: ["falsification"]`; `narrowed` needs at
     least one past goal checked.
5. **Record it.** Add to the write JSON:
   ```json
   "regression_check": {"verdict": "pass|narrowed|no_cases", "checked": N,
                        "cases": ["exp-..."], "narrowed_for": ["exp-..."]}
   ```
   A corrected hypothesis runs the check once, and its guardrail and its failure
   entry carry the same result (a withhold is the exception above). `checked` is the number of past goals judged; `cases` and `narrowed_for` are
   optional lists. Both stores validate the shape (`_validate_regression_check`
   in `core/scripts/reasoning-bank.py` and `mind_api/src/store_registry.py`),
   and a record without the field still validates.
