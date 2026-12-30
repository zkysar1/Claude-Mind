# Rationale: Residual-Work Carrier Check

Referenced from `.claude/skills/aspirations-state-update/SKILL.md` Step 8.55. Why a deep close must answer for every residual, why a parked goal can hold one, and what "carries" means.

## Why the step exists

Origin: g-335-1176 (2026-08-12). A goal was completed as analyst scope — premises validated, verification criteria written, "no product code was written" — and the implementation had NO pending carrier anywhere: the spec sat on a completed record, which is a TERMINAL store nothing selects or executes. Step 8.5 could not catch it: its input is the tree-insight text and its keyword scan targets discovered problems, not deliberate scope narrowing. This step's input is the OUTCOME narrative, and its unit is the gap between FILED scope and EXECUTED scope.

## Why the first answers are "do it" and "nobody needs it"

Until 2026-12-26 this step said "when in doubt, file the goal", after an owner directive of 2026-08-13 ("we need to be a goal generator"). The carrier had to be pending or in-progress, the refusal printed a filing command that copied the finished goal's priority, and the residual-work gate filed a goal itself when the closer named none. In the 72 hours before that date closes produced 134 `residual:` goals, 69 of them HIGH. The gate's own word match filed 29 of them: 17 were dropped and 5 finished.

The owner's rule of 2026-12-26 replaced it: commit only to what is needed now, and park the ideas. So the step first asks whether the rest can be done in the goal at hand, then whether anyone needs it, and only then which goal holds it. A parked goal keeps it on the record without promising to do it, and raising that goal to HIGH commits it. Two leftovers need a committed goal. What is left of a goal the owner asked for is still the owner's ask, so the door commits a goal filed for it, and the residual gate refuses a close that leaves it with a parked one. And an outcome that was handed on once already may not be answered `re-deferred` to a parked goal: it is done, answered `not-met` with its evidence, or given to a committed goal (`gates/deferred_outcomes.py`).

## Why the owner's mark travels, and nothing else does

A leftover's own record says `residual:<goal>`, so the first form of the rule (strict when THIS goal carries the owner's label) protected the ask for one step: the leftover closed as the fleet's own work, and its rest could park. So the goal that takes a piece over is marked (`owner_ask_provenance` kind `inherited`, `_goal_source.inherit_owner_ask`): a part or a leftover when it is filed, and at a completed close each committed goal that takes the rest over (`gates/residual_work.hand_over`). Every later close reads the mark and hands it on.

Who takes the rest over is read from the closer's own words, "deferred to <goal>" and "carried by <goal>", with or without a residual marker, and the rule has one home (`gates/residual_work.py`). Earlier drafts asked other questions, and independent readers found a way past each before anything landed (2026-12-27): one looked only at the goal a NOT MET row named, the next at every goal the note cites near a carrier word, but only once a marker had fired, so "Done A. Residual carried by <parked goal>." asked nobody. Measured on the 218 finished goals of the owner's then in the live store: their notes name a parked goal 29 times, 7 of those times as the holder of the rest, all 7 in these words and none of the other 22. A list in the same sentence is read on ("carried by A (server half), the client half by B"): an earlier pattern stopped at the bracket, and a reader closed a goal of the owner's on the second one. The next pattern took any goal after a comma, "found by B" too, so now only the forms closers write count, and a list in bullets or parted by ";" is read to its first goal. A holder named in other words, in a note without a marker, is not seen: that is the closer's word, and the way out for a goal that holds nothing of the ask.

The simpler rule, strict at any second step whoever asked, was measured and dropped. Of 408 stored leftovers 106 were leftovers of leftovers or deeper, and in the 72 hours before 2026-12-27 they were 89 of the 240 filed. Committing those again is the growth this step was changed to stop. The fleet's own rest may park at any step, and a groomer may drop it for a reason, seeing first what the goal owes (`owes` in the bite).

## Why "carries" is a property of the carrier's own record

A close that says a residual is "carried by <goal>" makes a claim about another goal's record, and the claim fails in two quiet ways. The named goal holds the check only in prose (its description, or a progress_note line), so it completes on its literal outcomes with the check unread. Or the named goal is a prerequisite that builds what the check needs, so the check starts only after it closes. Four goals hit this (g-326-188, g-374-1419, g-374-2190, g-374-2892); guard-7753@ayoai-mind holds the record and sig-295@ayoai-mind the pattern.

The carrier's own verification.outcomes are what the verifier of that goal reads at its close, so a check that lives there gets answered. When the carrier's outcomes are not yours to edit, a deferred_outcomes entry does the same job from outside: `core/scripts/goal-deferred-outcome-append.sh` adds it under the goal lock, and the carrier's record then refuses status completed until the entry is answered met, not-met or re-deferred. A progress_note line has neither property, so it is a pointer for a reader, not a carrier.

## Cross-references
- guard-7753@ayoai-mind — the carrier definition, the four instances, the remedy
- sig-295@ayoai-mind — the pattern signature and its separation markers
- `core/config/conventions/goal-schemas.md` § Deferred Outcomes — entry schema, completion gate, liveness of a re-deferral
- `.claude/skills/aspirations-state-update/SKILL.md` Step 8.55 — consumer of this rationale
