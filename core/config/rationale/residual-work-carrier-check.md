# Rationale: Residual-Work Carrier Check

Referenced from `.claude/skills/aspirations-state-update/SKILL.md` Step 8.55. Why a deep close must put every residual on a live carrier, and what "carries" means.

## Why the step exists

Origin: g-335-1176 (2026-08-12) + owner directive 2026-08-13 ("we need to be a goal generator"). A goal was completed as analyst scope — premises validated, verification criteria written, "no product code was written" — and the implementation had NO pending carrier anywhere: the spec sat on a completed record, which is a TERMINAL store nothing selects or executes. Step 8.5 could not catch it: its input is the tree-insight text and its keyword scan targets discovered problems, not deliberate scope narrowing. This step's input is the OUTCOME narrative, and its unit is the gap between FILED scope and EXECUTED scope.

## Why "carries" is a property of the carrier's own record

A close that says a residual is "carried by <goal>" makes a claim about another goal's record, and the claim fails in two quiet ways. The named goal holds the check only in prose (its description, or a progress_note line), so it completes on its literal outcomes with the check unread. Or the named goal is a prerequisite that builds what the check needs, so the check starts only after it closes. Four goals hit this (g-326-188, g-374-1419, g-374-2190, g-374-2892); guard-7753@ayoai-mind holds the record and sig-295@ayoai-mind the pattern.

The carrier's own verification.outcomes are what the verifier of that goal reads at its close, so a check that lives there gets answered. When the carrier's outcomes are not yours to edit, a deferred_outcomes entry does the same job from outside: `core/scripts/goal-deferred-outcome-append.sh` adds it under the goal lock, and the carrier's record then refuses status completed until the entry is answered met, not-met or re-deferred. A progress_note line has neither property, so it is a pointer for a reader, not a carrier.

## Cross-references
- guard-7753@ayoai-mind — the carrier definition, the four instances, the remedy
- sig-295@ayoai-mind — the pattern signature and its separation markers
- `core/config/conventions/goal-schemas.md` § Deferred Outcomes — entry schema, completion gate, liveness of a re-deferral
- `.claude/skills/aspirations-state-update/SKILL.md` Step 8.55 — consumer of this rationale
