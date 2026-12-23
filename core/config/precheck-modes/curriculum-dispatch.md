# Precheck Phase 0.5e: the curriculum cadence dispatch

Read from `.claude/skills/aspirations-precheck/SKILL.md` Phase 0.5e when the cadence battery
prints a `CADENCE FIRE: curriculum` line and the meter does not drop it. Moved here word for
word from the skill on 2026-12-18 (LLM-reduction item 70), so an iteration where curriculum does
not fire does not load it. guard-33 still holds: promotion routes ONLY through
`/curriculum-gates`, never `curriculum-promote.sh`.

```
    curriculum         → # guard-33 invariant: NEVER call curriculum-promote.sh directly;
                         # promotion routes ONLY through /curriculum-gates.
                         Bash: bash core/scripts/curriculum-cadence.sh
                         # Runs curriculum-evaluate.sh, stamps last_curriculum_eval on a
                         # zero exit (a failed eval re-fires next iteration), and prints
                         # one ▸ CURRICULUM line covering evaluate's four response
                         # shapes (g-115-3607; the shape notes live in
                         # curriculum-cadence.py's docstring).
                         IF that line contains "routing to /curriculum-gates":
                             invoke /curriculum-gates   # non-blocking, deduped
```
