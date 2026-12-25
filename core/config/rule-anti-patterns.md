# Anti-pattern examples of the always-loaded rules

Referenced from the always-loaded rules in `.claude/rules/`. Loaded on demand — never in the hot path.
Each bullet below stood in the rule's `## Anti-patterns` list and moved word for word on 2026-12-24, so
that examples of a rule stop loading on every model call. Only a bullet that shows a duty the rule states
elsewhere moved; a bullet that carried a duty of its own stayed in the rule.

`Held by:` quotes the sentence of the rule that still carries the duty.
`core/scripts/tests/test_rule_anti_patterns.py` fails when a rule loses the sentence quoted here. Then put
the duty back into the rule, or move its example back.

## archive-before-delete.md

- Deleting first and verifying the recovery layer afterward (the exact
  ordering failure the canonical incident demonstrates)
  Held by: "**Verify recovery layers BEFORE the destructive step — read the config, don't assume.**"
- "The store is versioned, so it's safe" without reading its retention rules
  Held by: ""Versioned" is not "archived" until the retention config says so"
- Treating user authorization ("go ahead and purge") as waiving the archive
  step — authorization sets the GOAL; this protocol sets the METHOD
  Held by: "Authorization to delete is not permission to delete-first"
- Archiving by moving (a move is a delete of the original)
  Held by: "COPY (never move)"
- Verifying by sample instead of full count+bytes+checksum
  Held by: "A sampled spot-check is not verification."
- No receipt: an archive nobody can find or restore from is not an archive
  Held by: "Write a RECEIPT stored WITH the archive"

## check-team-state-before-silent.md

- "<partner> hasn't posted in a while, must be silent" — without reading
  `agent_status.<partner>.last_active`
  Held by: "Run the canonical probe before any sentence"
- "<partner> is unresponsive, taking back the goal" — when the team-state
  probe would have shown the partner mid-execution at phase 4
  Held by: "Backoff escalation, take-back triggers, "partner is dead, change strategy" branches, and casual narrative diagnostics all route through the same probe."
- Backoff escalation that ramps "because the partner is silent" without
  checking the team-state field that would falsify the premise
  Held by: "Backoff escalation, take-back triggers, "partner is dead, change strategy" branches, and casual narrative diagnostics all route through the same probe."
- Treating session-start as the last evidence of partner activity — the
  team-state file outlives sessions
  Held by: "is not evidence of silence when the team-state file already records"
- Concluding a partner is dead from a stale `last_active` alone — a broken
  heartbeat writer and an idle agent are indistinguishable at that field
  (rule 6)
  Held by: "never conclude silence from stale alone."
- Probing the partner's execution-diary on the LOCAL filesystem — under
  own-cloud the local tree is a read-through cache (`Path.exists()` on the
  own-cloud mirror proves nothing; guard-980@ayoai-mind, and the
  `owncloud-local-cache-staleness` tree node)
  Held by: "under own-cloud the partner's files in your own checkout, its execution-diary too, ARE that cache"

## communication-clarity.md

- "This could potentially be related to..." when the log file is readable
  Held by: "Do not say "this might be caused by" or "perhaps the issue is" when you can read the file, run the command, or check the log."
- Silently implementing the complex approach because that is what was described
  Held by: "propose the alternative and state WHY it is simpler"
- Creating fallback chains that mask the real source of a failure
  Held by: "Prefer failing visibly over silently falling back to a stale or inconsistent source."
- Duplicating configuration across files instead of referencing a single source
  Held by: "Every piece of data or configuration should live in exactly one place."
- Hedging on infrastructure status without running the diagnostic commands
  Held by: "Verify first, then state what you found."
- "Possibly X might Y" in a verify summary after an execution that produced Y
  Held by: "Do NOT use "possibly X might Y""
- "I think the goal succeeded" when the verification artifact is in hand
  Held by: "or "I think X is Y" when evidence was gathered during execution."

## consolidate-before-expand.md

- Creating new aspirations because existing ones feel "stuck" (investigate first)
  Held by: "When learning velocity drops or an aspiration feels stuck, first investigate root causes"
- Switching aspirations every iteration for "variety" (variety is not progress)
  Held by: "switching only when the ranking says so."
- Treating 1/15 goals complete the same as 14/15 (completion matters)
  Held by: "Goals in near-complete aspirations score higher than goals in new aspirations."
- Responding to plateaus with new directions instead of deeper investigation
  Held by: "only pivot to new directions as a last resort."
- Letting interestingness filters reject improvement work as "too similar"
  Held by: "must not be penalized by interestingness or novelty filters."

## implementation-discipline.md

- Refactoring a file "while you're in there" for a goal that only needed a one-line change
  Held by: "do not also refactor the logging format, rename variables for clarity, or add error handling to adjacent functions."
- Adding error handling for scenarios that have never occurred and are not part of the goal
  Held by: "or error handling for cases that have never occurred."
- Extracting a function used exactly once "for readability"
  Held by: "unless it will be called from at least two call sites that exist today."
- Changing variable names or formatting in lines you did not need to touch
  Held by: "**Touch only what the goal requires**"
- Building a general solution when a specific one satisfies the goal's verification criteria
  Held by: "If the goal does not require it, do not build it."

## pre-completion-review.md

- Declaring completion based on "I wrote the code, so it should work"
  Held by: "Compare the current state to each item in `verification.outcomes` and `verification.checks`."
- Skipping re-read because the change was "simple" or "obvious"
  Held by: "After making changes, read the modified files."
- Proceeding to Phase 5 with known gaps, hoping the verification will pass anyway
  Held by: "If any outcome is not met, fix it before proceeding to Phase 5."
- Adding "bonus" improvements during the review step (that is scope creep —
  Rule 6 of implementation-discipline.md)
  Held by: "and add no "bonus" improvements in this step."

## probe-before-defer.md

- Writing `defer_reason: "blocked on user-initiated <service> session"`
  without checking whether the canonical sub-command can start it headlessly.
  Held by: "("blocked on user-initiated X", "waiting for user to run Y", "user must approve Z") almost always fails rule 1."
- Writing `defer_reason: "awaiting user approval to commit and push"` —
  `world/conventions/post-execution.md` Step 2 makes commit-and-push the
  agent's responsibility.
  Held by: "A defer that names an agent-provisionable action (commit-and-push,"
- Writing `defer_reason: "<remote store> unreachable"` after one failed raw
  shell command, without invoking the canonical wrapper script.
  Held by: "run its canonical companion script with a trivial-success argument"
- Re-using a defer narrative across iterations without re-probing.
  Held by: "never write the old reason again without a new probe."
- Deleting the probe citation from a defer_reason to get past the gate.
  Held by: "never delete the probe citation."

## read-before-edit.md

- Editing a SKILL.md from memory of "what I wrote last session" without re-reading
  Held by: "verify that you have Read that specific file in the current session."
- Applying a fix to a script based on a stale-context line number that has drifted
  Held by: "A line number from an earlier read, a goal or a review may have drifted: find the text again."
- Writing to a config file based on a summary's claim about its current contents
  Held by: "Treat every carried-forward claim about file contents as a hypothesis requiring fresh evidence"
- Using Write to overwrite a file whose current contents you have not verified
  Held by: "Before invoking Edit, MultiEdit, or overwriting Write on a file"

## reclaim-routed-work.md

- Re-probing the premise, finding it still true, and re-deferring — without
  ever asking whether the reason is still a valid reason (the canonical
  incident)
  Held by: "**Both axes must be checked.**"
- Treating `participants: [agent, user]` as agent work that needs no review,
  because it does not show up in any blocked tally
  Held by: "still *looks* like agent work and never appears in a blocked tally."
- Closing a stale item on age alone, with no evidence probe
  Held by: "It never by itself justifies closing something. Close on evidence."
- Letting a structured prefix or schema-valid field stand in for a validity
  check (rule 2)
  Held by: "Never let the presence of a structured marker short-circuit the re-check"

## retrieve-before-deciding.md

- Verifying a goal's outcome by re-reading the artifact only
  Held by: "retrieve verification-related guardrails before deciding whether to escalate or accept"
- Responding to an inbound board post by acting on its text alone
  Held by: "retrieve the relevant context BEFORE routing, responding, or filing."
- Re-probing a blocker by running the canonical script alone
  Held by: "retrieve diagnostic-context RB about prior probes BEFORE running the canonical companion script"
- Prescribing a fix in a goal, note or post, having retrieved against
  the problem but never the remedy
  Held by: "retrieve against the *remedy*, not just the diagnosis"
