---
name: worker-loop
description: >-
  The simplified per-Body execution loop a forked WORKER Body runs (Mind/Body
  convergence Phase 2, asp-306). select -> claim -> execute -> RE-ENTER for the
  next work unit; parks (resumable) when work or the reducer is gone, closes
  only when a park expires.
  Verifies and closes the ONE unit it just executed (Phase 4a: /aspirations-verify
  scope=own-unit, then the shared close writer), then SKIPS the reducer-only
  phases (the cross-Body verify residue / encode / reflect / state-update /
  learning-gate); the single reducer applies those to all Bodies' merged state
  at generalize-down.
user-invocable: false
minimum_mode: autonomous
companion_scripts:
  - core/scripts/worker_execute.py
  - core/scripts/worker-cycle-preamble.sh
  - core/scripts/worker_reducer_liveness.py
  - core/scripts/goal-selector.sh
  - core/scripts/aspirations-claim.sh
  - core/scripts/runner-claim.sh
conventions:
  - session-state
  - goal-selection
---

# /worker-loop — Worker-Body Simplified Execution Loop (Phase 2A)

A **worker Body** is a forked Mind instance that is NOT the reducer. It runs **select -> claim ->
execute -> re-enter**, one work unit per pass, and parks (resumable) when work or its reducer is gone.
It verifies ONLY the unit it just executed. Everything else is **reducer-only**: the one Body holding
`running-session-id` applies it to the MERGED state of every Body at generalize-down.

**Keep this file to what a worker DOES: every Body carries it in context.** WHY each phase is shaped
as it is: core/config/rationale/worker-loop-phase-notes.md. Read that when changing this loop or when
a step surprises you, not on a normal pass.

## The phase split (authoritative: `worker_execute.py`)

A worker runs ONLY the phases `py -3 core/scripts/worker_execute.py phases` lists; `should-run-phase
<p>` exits 0 for those and 1 for the reducer-only ones. `lifecycle` prints the table.

**The no-transcription rule (guard-2676).** A worker capability is a scoped **CALL** into the shared
component, never its steps transcribed into this file: a copy drifts silently. Need a reducer
capability? Add the mode to the component and call it.

## The loop

```
# Rationale (WHY each phase is shaped as it is): core/config/rationale/worker-loop-phase-notes.md
# THE PREAMBLE: Phases -0-stop, -0, -0.4 to -0.1 and 0.5 in ONE call. Each runs as its
# own script, in that order, under its own fail-open contract, and the script keeps each one's output.
# Never run them one by one and never skip one: this script is their one list (rb-8106, guard-1867).
# Phase -0's role half stays yours. No forked WM file (sessions/<unitKey>/working-memory.yaml) = the
# reducer/observer: do NOT run this loop.
Bash: bash core/scripts/worker-cycle-preamble.sh
Its LAST line is the directive, PREAMBLE_NEXT=<label>. Follow it as written:
IF the last line carries escalation=yes: FIRST
    Read: core/config/conventions/worker-loop-rare-branches.md   # run its "Merge escalation" section
IF END_TURN: a user stop, or this Body already CLOSED. End the turn on a Bash echo naming what it
  read. Do NOT re-arm the net, poll, SELECT or run a work unit.
IF PARK_WAIT: parked, and the re-poll is not due. Do what the line says; it ends the turn. No SELECT.
IF PARK: the reducer is gone. A PARK is a WIND-DOWN AND NOT A CLOSE (g-306-291):
    Read: core/config/conventions/worker-loop-rare-branches.md   # run its THE PARK SEQUENCE
  RETURN: it ENDS THE TURN on its wakeup (an expired park takes Phase 1's close instead).
IF MANUAL: the script stopped early.
    Read: core/config/conventions/worker-loop-rare-branches.md   # run its "The preamble by hand" section
IF SELECT: Phase -0.5 below, then Phase 1.
# Its Phase -0.3 pull MOVES HEAD, so it VOIDS any full-suite run still executing: A SUITE MUST FINISH
# INSIDE THE UNIT THAT LAUNCHED IT. Read the product-pull lines it echoes: a checkout on a feature
# branch is not fixed by that pull, so confirm a negative about that repo against its default branch.
# Its watchdog line is box-level only: NEVER read it as stall detection.
# Rationale (WHY park rather than close, the terminal shapes): core/config/rationale/worker-park.md
# THE PARK PROMPT: "Parked worker Body: re-enter /worker-loop at Phase -0 (manifest: parked =
#   RESUMABLE), re-run the Phase 0.5 poll; SELECT on rc 0 (a claim resumes); rc 1 re-parks."
# NEVER-PROMOTE: no directive yields "become the reducer".

# Phase -0.5 — LIGHT PRIME (g-306-211). The RECENCY half runs on EVERY re-entry, BEFORE the
# sentinel test: moving it below re-creates the bypass. One read call (rb recency window +
# guardrail index): whole once a session, then only what is new, naming what it left out.
# Add no counter-bumping flag and no store write. /prime never runs for a worker.
Bash: bash core/scripts/light-prime-recency.sh   # expand a rule via --id/--category before acting (guard-1421)
# IDENTITY half — once per SESSION; the guard is a sentinel in the per-session dir.
Bash: test -f "agents/$MIND_AGENT/sessions/$MIND_SID/light-prime-done" && echo "light-prime: identity half already done this session"
IF the sentinel EXISTS: skip to Phase 1 (the recency slice above ALREADY RAN).
ELSE (first pass this session):
    Read: agents/$MIND_AGENT/self.md          # identity + Decision Authority
    Bash: bash core/scripts/world-cat.sh program.md   # The Program — shared purpose
    Bash: touch "agents/$MIND_AGENT/sessions/$MIND_SID/light-prime-done"
# Fail-open: if any read errors, note it out loud and continue. Never let the prime stop the cycle.

# Phase 1 — SELECT + CLAIM in ONE call (reducer's scorer, g-375-06; claim-top, g-375-213)
Bash: py -3 core/scripts/worker_execute.py claim-top --top 10    # foreground, timeout 600000
It runs `worker_execute.py select-walk`, then Phase 2 on the kept rows in rank order. LAST line:
  CLAIMED <id>: the record above it is your claim -> Phase 2.9.  HELD <ids>: work that unit.
  NO-CLAIM the walk kept no row: IF no goal below. Any other NO-CLAIM names its reason: follow it.
# Kept rows: eligible (judged) or undetermined: THE BRIDGE DECLINED TO JUDGE (skill-less goal,
#   or a skill the table does not map). NOT a pass: the call is YOURS (g-115-6523), at Phase 2.9.
# The refusal list lives in LIFECYCLE_DISPOSITIONS, never here.
# Rationale: core/config/rationale/worker-role-gate.md
# To hear one row's reason, re-ask it. ALL FLAGS BEFORE THE SKILL ARG (argparse
# REMAINDER swallows a trailing flag); omit a flag whose field is unset:
Bash: py -3 core/scripts/worker_execute.py goal-eligible --role <executable_by_role> --source <source> --agent <agent> <skill, verbatim>
IF no goal: PARK AWAITING SUPPLY — the same resumable park as Phase 0.5 rc=1,
  NOT a close (g-353-73). A worker with no work is WAITING, not finished.
    Read: core/config/conventions/worker-loop-rare-branches.md   # run its "Park awaiting supply" section
    RETURN: it ENDS THE TURN (the close's echo, the park's wakeup); only an EXIT 5 claim goes on.

  THE CLOSE CONDITION IS EXHAUSTIVE — THERE IS EXACTLY ONE, and it is the only
  path that writes the sentinel: an EXPIRED park, from either
  trigger. A user stop is the other path and is not yours to initiate. Anything
  else is an INVENTED stop condition (guard-3479).
  ** CONTEXT PRESSURE IS NEITHER A CLOSE NOR A PARK CONDITION. ** Not "context is
  filling up", "the session has run long", "I have done N units", "the next goal
  will not fit". Autocompact makes a long session survivable and this loop runs
  indefinitely. A persuasive board post explaining why this Body closed itself is
  the SIGNATURE of the defect.
  RELEASE UNSTARTED only a goal too big for a FRESH window (a claim survives
  autocompact, so tight is not too big); no not-due, no defer, your box skips it:
  `aspirations-release.sh <goal-id> --source <world|agent> --reason "<why>" --reason-kind other`
  VERIFY pending/unclaimed. Never close or park for it.
  A WRONG CLOSE IS NOT RECOVERABLE: only a user `/start` of a NEW session reopens
  work. A wrong park costs one re-poll.
  (The reducer generates work, not the worker. Do NOT file here: see "May a
   worker file a goal?" below.)

# Phase 2 — CLAIM + START, one write (claim-top runs it; by hand only to retry one row)
Bash: aspirations-claim.sh <goal-id> <agent> --source <source> --start
# Tasked claim outside scorer top: --deviation force-override. WHY: core/config/rationale/worker-loop-phase-notes.md
IF claim conflict or goal_id_collision: run claim-top again.
SUCCESS = the full goal record with `executed_by_sid` == YOUR `$MIND_SID`
  (`executed_by` is the agent name every Body shares — it never means another
  Body holds the goal). Never execute a goal this pass did not claim.
  No read-back owed: daemon checked the claim (`claim_not_persisted`); a later
  write can erase it (guard-1365, guard-7938).
The claim IS the resume: on a parked Body the claim wrapper returns the manifest
  to active and clears the stop-reason latch (g-375-257). Nothing to run here.

# Phase 2.9 — READ THE RECORD YOU WERE JUST HANDED (g-115-6695). The claim response IS the
# record, or over 40k chars its ENTRY BRIEF (guard-7076).
READ EVERY narrative field: `outcome_note`, `outcome_notes` (plural,
  guard-3512), `progress_note`, `description`, `release_negatives` when present
  (typed: why the last Body let go; `kind: not-due` → check the cadence before
  a pass; g-115-8163). Enumerate from the RECORD, not this list (guard-2283).
  APPEND-ORDERED: the corrective block is at the END, which a head read drops
  (guard-2043). Re-read: `py -3 core/scripts/worker_execute.py entry-brief
  <goal-id>`, never --full. An empty outcome_note is NOT an untouched goal:
  prior work hides in progress_note (g-364-54). VERIFY it, not repeat; if it
  landed, close or release per Phase 4a.
THEN JUDGE THE ROLE from this record, no second read (WHY:
  worker-role-gate.md). On `undetermined`, or a named skill that looks like
  loop-phase encoding over YOUR OWN unmerged experience, SIX acts are REDUCER-ONLY:
  ENCODES to tree/reasoning-bank/guardrails (store-write), RESOLVES a hypothesis
  (hypothesis), drains a capture lane (capture-drain), consumes worker refs
  (worker-refs), pushes the Mind repo's main (push-main), writes the agent-wide
  working-memory.yaml (agent-memory). But a write whose target the goal's
  `verification.outcomes` NAMES is its deliverable (g-115-5582): a FIELD test, never
  your call. Per STORE write:
  Bash: py -3 core/scripts/worker_execute.py deliverable-write --goal <goal-id> --target <path>
  `deliverable` (rc 0): write it. Else skip that ONE write; if the goal has no other
  work, release it unstarted, check it is pending, claim the NEXT row of the same walk:
  Bash: aspirations-release.sh <goal-id> --source <source> --reason "<why>" --reason-kind role --role-act <act>
  <act> = the bracketed word; none fits = not a role release.
# Rationale: core/config/rationale/worker-claim-outcome-note-read.md
# Phase 2.95 — UNIT CLAIM (g-306-322). A goal whose own text says one unit per pass is NON-TERMINAL:
# each Body claims it, does ONE unit, and RELEASES.
IF the goal's text instructs one-unit-per-pass ("one at a time", "one PR each",
  multi-unit) — BEFORE writing any code, name your unit and claim it:
  Bash: bash core/scripts/unit-claim.sh acquire <goal-id> <unit-token>
  rc=1 REFUSED — another Body holds that unit. Pick a DIFFERENT unit; if none is
  free, release the goal claim. Never --force past a live holder. Release your
  unit when the unit ends (either close edge) at Phase 4a:
  Bash: bash core/scripts/unit-claim.sh release <goal-id> <unit-token>

# Phase 3 — EXECUTE (the existing execute protocol; the worker DOES the work)
Bash: load-execute-protocol.sh -> Read -> follow Phase 3.9 .. 4.5 ONLY.
# The worker writes ONLY its own forked Body WM (wm-*.sh route there). Do NOT touch the agent-wide WM.

# Phase 3.4 — STILL YOURS? (g-115-12671, g-115-12828). Before any capture lane, at each pause in a long
# unit (after an autocompact resume, after a wait over ~30 min), and at each MILESTONE of a unit that can
# outrun the 120 min grace, with a diary line (execution-diary.sh append, entry_type observation): the
# stranded-claim sweep frees a claim with none.
Bash: py -3 core/scripts/goal-store-resolve.py --goal <goal-id> --source <source> --sid "$MIND_SID" --still-mine
# rc 1 or 2: continue; 4a's close asks again and refuses a proven double close.
IF rc 0 (NOT YOURS ANY MORE: never close, release or write on it until the section says how):
    Read: core/config/conventions/worker-loop-rare-branches.md   # run its "Claim lost mid-unit" section
# Rationale (WHY): core/config/conventions/aspirations.md § "The age of a hold is not a condition"

# CAPTURE LANES (3.5-3.66): the worker RECORDS; the reducer RUNS the handlers at generalize-down, so no
# lane creates the rb/guardrail/tree/journal artifact (a goal-named write is Phase 2.9's). worker-capture.sh fills
# goal_id (body-merge unions by CONTENT HASH) and category, refusing unknown keys. Entries route to the Body WM, never agent-wide.
# Rationale (WHY four capture lanes, measured): core/config/rationale/worker-capture-lanes.md
#
# Phase 3.5 — SPARK CAPTURE (g-306-176): a LESSON about HOW TO WORK. A routine goal with no new
# insight captures NOTHING; an empty slot is the correct output. Same judgment as aspirations-spark
# Phase 6.5: a reusable reasoning pattern, a safety lesson, a gotcha, a capability gap.
FOR EACH spark-worthy observation from this work unit (usually 0 or 1, rarely >2):
    Bash: bash core/scripts/worker-capture.sh --lane spark --goal <goal-id> --fields-file <f.json>   # {"observation":"<what was learned, in enough detail for the reducer to encode from without this session>","sq_trigger":"<sq-NNN or null>","premise_carry":"<origin-goal-id or null>"}
# sq_trigger is the ROUTING KEY:
#   "sq-013" — this observation is WORK someone must own (a defect, a follow-up, a capability gap, a dependency): the
#              Case-B relay of the filing ruling below; the reducer FILES the goal. Shape it as a
#              filing: what is wrong / needed, where (path:line, script, store), the evidence you
#              measured, and a one-line suggested title.
#   null / another sq — a lesson: the learning handlers encode it; no goal is filed from it.
# A finding that is BOTH a lesson and work gets TWO entries with the two triggers.

# Phase 3.6 — EXPERIENCE CAPTURE (g-306-199): the execution NARRATIVE. NOT CONDITIONAL: EVERY
# executed goal, routine ones included. You MAY also write the experience .md for THIS goal:
# experience-add.sh takes a worker write SCOPED to a goal this Body holds, rc=3 otherwise; OFF the
# claim-holding box it returns no_claim: relayed, no retry.
Bash: bash core/scripts/worker-capture.sh --lane exp --goal <goal-id> --fields-file <f.json>   # {"execution_summary":"<2-3 sentences: what was done and what it produced>","outcome_class":"<deep|routine>","key_decisions":["<decision + why, one per entry>"],"surprise_level":<0-10>,"verbatim_anchors":["<exact error codes / paths / hashes / commit shas — the strings a future reader would grep for>"]}
# verbatim_anchors matters most: exact strings die with the session that saw them.

# Phase 3.65 — HYPOTHESIS-EVIDENCE CAPTURE (g-306-200). CONDITIONAL: ONLY when execution surfaced
# evidence bearing on a hypothesis that ALREADY EXISTS in world/pipeline.jsonl. THE WORKER DOES NOT RESOLVE.
IF it did: Read: core/config/conventions/worker-loop-rare-branches.md   # run its "Hypothesis-evidence capture" section

# Phase 3.66 — ENCODING CAPTURE (g-306-202): a FACT about THE WORLD (3.5 is a lesson about how to
# work). "The producer's count is not the consumer's enumeration" is a spark. "InboxWatch counts one
# bucket, so agentInboxCount under-reports by 41" is an encoding. One unit may yield one, both or
# neither.
FOR EACH tree-worthy domain fact this unit established (usually 0):
    Bash: bash core/scripts/worker-capture.sh --lane encoding --goal <goal-id> --fields-file <f.json>   # {"fact":"<what is now known to be TRUE about the world, stated so a reader who was not here can act on it>","evidence":"<the measurement that establishes it — command, output, count, or path>","suggested_node":"<tree path if you know one, else null — NON-binding, the reducer decides placement>","supersedes":"<node/claim this corrects, or null>"}

# `load_bearing` — the ONE optional field all four lanes share (g-306-293). Add `"load_bearing": true`
# when an entry SUPERSEDES or CONTRADICTS an encoded conclusion, or unblocks a queued decision. It
# buys a priority merge and an eviction exemption. DO NOT FLAG EVERYTHING; omit it otherwise.

# Phase 3.7 — CARRIER CHECK (g-306-263). The Phase 4 hand-off carries the worker's WM and its goal
# record and NOTHING ELSE. Name the output classes this unit produced (`worker_execute.py carriers`
# lists them; do NOT guess a name).
# Rationale (WHY, measured): core/config/rationale/worker-carrier-and-closure-evidence.md
Bash: py -3 core/scripts/worker_execute.py carry-check --goal <goal-id> <class> [<class>...]
# Runs check-outputs, check-side-commits, worker_execute.py check-capture-carrier; reads the tree lock.
# Exit = their first non-zero rc:
# rc 1 from the first two = an output or commit is STRANDED. Do NOT mark the goal completed:
#        record the stranding in the goal's outcome_note (the class and the tracking goal
#        it printed) and leave the goal in-progress. rc 2 = an unknown class: add a row first.
# Capture rc 1 undelivered, any 3 unchecked: act on what it prints, never hold the goal (g-115-9852).
# Rationale (WHY a store content read, not an mtime): core/config/rationale/capture-carrier-delivery-check.md

# Phase 3.8 — CARRIER PUSH (g-306-264). Run it whenever this unit touched core/**, .claude/** or
# CLAUDE.md, or made any local commit you want the reducer to see. Harmless otherwise.
# COMMIT FIRST, unless carry-check's JSON says "commit": "defer" (a PEER holds the tree lock,
# g-115-8957: your commit and this fetch+integrate would void its running full-suite): then
# leave it uncommitted, note it in Phase 3.9, carry it next cycle. Your OWN lock proceeds.
# Rationale (WHY + rc table): core/config/rationale/suite-run-voided-by-loop-merge.md
# The ref carries HEAD, so uncommitted work is NOT carried.
Bash: bash core/scripts/iteration-push.sh --push-worker-ref
# Pushes HEAD to refs/workers/<agent>/<sid>, then STOPS. Fail-soft: never branch on the rc. A worker
# does NOT run the consumer (worker-ref-consume.sh): that is a reducer act.

# Phase 3.9 — CLOSURE NARRATIVE (g-115-5158, g-374-495). Write the narrative to a FILE under
# agents/<agent>/temp/ and make NO store write here: 4a's --narrative-file has do_verify call the
# SAME producer, closure-evidence-write.sh --stage-file, never a worker-local write (guard-2676). A
# file, never an inline text: $(...) and backticks are mangled in transit. Pass the file to the verify
# pre-flight as --summary-file. AFTER 3.7/3.8 ON PURPOSE: the producer never clobbers a stranding note.
# Rationale (WHY, measured): core/config/rationale/worker-carrier-and-closure-evidence.md
#
# THE NARRATIVE OPENS WITH THE EVIDENCE TABLE (g-375-05): one row per
# verification outcome, and a blank line ends a row. Write what you MEASURED:
#   OUTCOME <n>: MET — <measured value>. Source: <command + output | path | sha | the two timestamps>
#   OUTCOME <n>: NOT MET — <what is missing>; deferred to <goal-id>
# Phase 4a's close refuses a MET row whose path or store key does not exist, or
# whose interval ("~5s") cites fewer than two timestamps.
# Spec: core/config/conventions/goal-schemas.md § Closure Evidence Table.

# Phase 4 — CLOSE THE WORK UNIT: record the outcome on the goal, then hand off.
#
# 4a. JUDGE, THEN WRITE — two calls, one step (g-306-417).
#     FIRST the LLM judgement, for the ONE unit you just executed. INVOKE the
#     skill; never transcribe its steps (guard-1867). A pass means the criteria
#     were met on THIS Body — NEVER that the code landed on main (guard-4638), and
#     an outside-world reading it rests on is a timestamped observation, not a
#     settled fact (guard-3034). Its verdict is what you pass as --status below;
#     under own-unit `aspiration_complete` is REPORTED only, since closing the
#     parent stays reducer-side.
Skill(aspirations-verify) with: goal, result, scope="own-unit"
#     RE-EVALUATE any precondition you wrote before trusting the judge:
Bash: py -3 core/scripts/predicate.py --goal <goal-id>
#     If it blocks on a command it cannot evaluate, REWRITE/drop it BEFORE
#     closing. WHY: core/config/rationale/precondition-command-allowlist.md
#     THEN the mechanical status write, through the SHARED close writer, as its
#     own separate call (guard-470): do_verify is the ONLY writer of that
#     transition (guard-2523). Rationale (WHY two calls): core/config/rationale/worker-verify-own-unit.md
Bash: bash core/scripts/iteration-close.sh --phase verify --goal <goal-id> \
        --status <completed|blocked|skipped> --source <world|agent> \
        --outcome <deep|routine> --summary "<one line: what this unit did>" \
        --narrative-file <the 3.9 file>
#     LONG CALL (g-375-02): up to 25 min when its domain-suite gate fires (it
#     says so first). Give it your Bash tool's longest timeout; if the harness
#     moves it to the background, wait as the result says; if it kills it,
#     re-run ONCE with run_in_background and wait. Never write the status.
#     The close is checked against the store the same way before it returns.
#     A close that reads undone on a LATER pass was erased after it landed,
#     not refused (guard-1365).
#     --status is YOUR judgement. Two of the three are TERMINAL: a wrong pick loses work:
#       completed — the goal's verification outcomes are met by evidence your
#                   Phase 3.9 note cites. The ONLY status that means "done".
#       blocked   — the unit hit an unfixable external blocker AND CREATE_BLOCKER
#                   (execute protocol Phase 4.0/4.1e) already put blocker evidence
#                   on the record. Without a blocker_ref / blocked_by the daemon
#                   REFUSES the write: file the blocker first, or take the release path.
#       skipped   — the goal is MOOT (premise false, already done elsewhere,
#                   superseded). It is NOT the status for "I did not finish".
#     DID NOT FINISH, GOAL STILL VALID (a partial unit, a precondition that
#     failed mid-way, a gate you found but cannot pass): do NOT call 4a at all.
#     GATE FIRST, RELEASE SECOND: a not-due gate is stored BEFORE the release call —
#     goal-precondition-set.sh on ANY box (guard-4306), even with no verification —
#     so the stored release carries the kind you meant. Release before any gate is
#     stored records kind other even when you asked not-due (g-378-19436),
#     the next Body loses the not-due cadence hint, and a defer you wrote around the
#     wrong shape has to be cleared before the gate can wake the goal.
#     Then RELEASE the claim so the next Body starts from your note, in ONE call that also
#     writes the defer shape the kind needs (a bare not-due release re-arms finished work
#     at rank 1, g-115-5177):
#       Bash: bash core/scripts/worker-release.sh --goal <goal-id> --source <world|agent> --reason "<why>" \
#               --kind <progress|other>
#             | --kind role --role-act <act>
#             | --kind not-due --gate "<the condition>" [--waits-on <goal-id> | --predicate-file <entry.json>] [--window short|long]
#             | --kind locus --capability <token> [--intended-agent <agent>]
#     not-due = a NAMED gate remains (elapsed time, a deploy, a partner's leg) and the call says
#     what ENDS it; words alone are refused. In this order: do the missing step yourself now;
#     --waits-on the open goal that does it (none? file it first); a check (--predicate-file);
#     a moment to look again ("net <date>T<time>" in --gate; a time alone is today's). Only a
#     person can act: ask, then --gate "human_blocked: <the question, and where it was put>".
#     A wait that holds the goal now is stored ALONE (deferred_until = release time, no
#     defer_reason): the first select-walk after it passes offers the goal. Under 2 h to act (a
#     peer post, SLOT OPEN, TURN): a check, never a date. --window short|long forces a shape.
#     Rationale: core/config/rationale/worker-defer-predicate.md, worker-defer-short-window.md;
#     tree node defer-time-gate-pair-ownership.
#     locus = a KIND OF BOX this Body is not (a session, a GPU), not a time: no defer; token in
#     KNOWN_CAPABILITIES (guard-7022). The stamp widens a one-seat intended_agent to either
#     (guard-2980); --intended-agent sets a holder.
#     A release alone stores NO gate, so the goal is re-offered to every Body. WORK BOUND TO ONE
#     MACHINE'S DATA OR STATE, any kind: --predicate-file with file_check on the data the work needs,
#     host_is only when the remedy IS the machine's own state (predicate.py is the SSOT); never a
#     platform token alone. The writer defaults box_local=true for file_check/host_is so the release
#     retire never drops them (g-378-20014; rationale: core/config/rationale/box-local-default-machine-bound-waits.md). A FUTURE date in --gate must read "net <date>" or "by <date>" (a bare one
#     auto-pairs into deferred_until; a defer text refuses it). Rationale: worker-defer-predicate.md,
#     § The two traps and § Work bound to one machine (g-115-16129).
#     And if Phase 3.7 returned rc 1 (STRANDED): leave the goal in-progress and SKIP 4a.
#     --outcome: routine ONLY for a recurring goal's occurrence that found nothing to
#     act on (filed, fixed or learned nothing new); every other close is deep, and
#     verify refuses routine on a one-off goal (g-115-16497).
#     --summary is one line for the board post + diary breadcrumb; the full
#     narrative rides the status write via --narrative-file; do_verify's own
#     one-line note write passes --no-supersede on this path and declines.
#     Daemon-side close gates still apply. Pass a matching --override-* flag ONLY with
#     a real justification, never to get past it.
#     If do_verify's last stdout line says "Phase 6 spark REQUIRED", BODY_ROLE was not in
#     your env; still do not run the spark phase (4c below).
#
# 4b. HAND-OFF ROW: the 4a close writes it and says so. ONLY on "Hand-off row NOT
#     written", run (keys fixed; omit work_class if none):
Bash: echo '{"goal_id":"<goal-id>","aspiration_id":"<aspiration-id>","recurring":<true|false>[,"work_class":"<class>"]}' | bash core/scripts/wm-append.sh goals_completed_this_session
#
# 4c. Do NOT run spark / state-update / learning-gate / productivity-check. The worker's WM + the
#     now-CLOSED goal record are the hand-off.
#
# team-state in_flight: 4a's --if-goal clear is the ONLY clear you perform. Do NOT add an
# unconditional clear (g-306-132-d): the row is AGENT-keyed, so it would blank a live reducer's row.
# Do NOT write the body-closing sentinel here — finishing ONE work-unit is NOT a genuine close
# (g-306-70). The sentinel is written ONLY by Phase 1's expired-park close.
# Rationale (WHY): core/config/rationale/worker-carrier-and-closure-evidence.md

# Phase 5 — CONTINUE. No driver exists: the loop re-invokes ITSELF. End the turn as the Return
# Protocol table below says for what you just finished.
```

## What a worker MUST NOT do

- Run any reducer-only phase (the gate above returns `skip` for all of them).
- Write the agent-wide working memory (`session/working-memory.yaml`) — a worker
  writes ONLY `sessions/<unitKey>/working-memory.yaml`.
- Set/clear `running-session-id` or claim the reducer role.
- Run consolidation — that is the reducer's job.
- Generate new aspirations. Goals are NOT a flat prohibition — see the ruling below.

## May a worker file a goal? (g-306-250)

Default: do NOT file. New scope any Body could observe (a framework defect) is RELAYED:
`wm-append.sh spark_capture` with `sq_trigger: "sq-013"` (Phase 3.5). A worker files only the rest of
the goal it is closing (case A, including a Fix or Idea its outcome asks for) or a fact ONLY this box
can observe (case C). MUST Read core/config/conventions/worker-goal-filing.md BEFORE filing. The
reducer files freely. Never type your host or sid in a note or filing; scripts add them (g-375-111).

## Return Protocol

See `.claude/rules/return-protocol.md` — the last action of any turn MUST be a tool call, not a text
summary. This skill re-enters ITSELF. The reducer's `<<autonomous-loop-dynamic>>` sentinel is forbidden
here (guard-517/guard-463). Rationale: core/config/rationale/worker-deadman-net.md

| Just finished | Terminal tool call |
|---|---|
| A work unit (Phase 4 done, no close condition) | **The deadman PAIR** — run `bash core/scripts/deadman-directive.sh --role worker` and emit exactly the two batched calls it prints: `ScheduleWakeup(<natural-language resurrection prompt>, 600, noop=false, reason="deadman resurrection net")` THEN `Skill(worker-loop)` as the LAST call. NEVER `Skill(aspirations)` (reducer-only) and never a bare Bash echo. |
| **Mid-unit**, claim held, waiting on a run past the 600s Bash cap | Register the wait (`EXTERNAL_WAIT=1 bash core/scripts/interruptible-sleep.sh <s>`, `run_in_background`) and end the turn on that call: the worker-net ALLOWs it only with a live wait for THIS sid AND your claim (`gate=worker-net-awaiting-runner`); nothing registered is a text-death, still BLOCKed. The wait's exit re-invokes you: resume the unit, NOT Phase -0.3 (`iteration-push.sh` moves HEAD and voids a suite). |
| A **PARK** — Phase 0.5 rc=1 (g-306-291) or Phase 1 no eligible goal (g-353-73), park not expired | **`ScheduleWakeup(<park-resume prompt>, 3600, noop=false, reason="park re-poll")` ALONE, as the last call, with NO `Skill(worker-loop)` after it.** No 600s net: the park poll IS the net. |
| A close path — an EXPIRED park (the Phase 1 sentinel just touched) or a user stop | Bash echo stating the close reason. **Do NOT arm the net here**. |
| Consulted for the phase split only (no work unit ran) | The `worker_execute.py` Bash call whose output answered the question. |
