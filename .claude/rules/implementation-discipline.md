---
description: "Change only what the goal requires: no speculative features, no single-use abstractions, match existing style; adjacent ideas become goals."
---

# Implementation Discipline

## Principle

When executing a goal, change only what the goal requires. The aspiration loop
decides WHAT to improve; this rule constrains HOW each improvement is implemented.
Broad improvement is the loop's job. Surgical implementation is the goal's job.

## Scope

Applies during Phase 4 (goal execution) and any code/config changes made to
fulfill a specific goal. Does NOT constrain goal selection, aspiration generation,
spark questions, or evolution — those systems are designed to pursue broad improvement.

## Rules

1. **Touch only what the goal requires**: If the goal says "fix the retry logic
   in deploy.sh," do not also refactor the logging format, rename variables for
   clarity, or add error handling to adjacent functions.
2. **No speculative features**: Do not add capabilities "in case we need them
   later," or error handling for cases that have never occurred. If the goal
   does not require it, do not build it. The loop will create a goal for it
   when the need is real.
3. **No single-use abstractions**: Do not extract a helper, utility, or wrapper
   unless it will be called from at least two call sites that exist today.
   "Might be useful later" is not a second call site.
4. **Match existing style**: When modifying a file, follow the conventions
   already present in that file — naming, indentation, comment style, structure.
   Do not introduce a new convention as part of an unrelated goal.
5. **Clean up only your own mess**: If this goal created dead code, unused imports,
   or orphaned files, remove them. If they existed before this goal, leave them
   for a dedicated cleanup goal.
6. **Adjacent improvements stay out**: park one worth having as an Idea goal
   (`primitive-goal-file.sh idea`) and go on. What this change needs (read,
   fixes, merge) is done here, never filed.

More examples: `core/config/rule-anti-patterns.md`.
