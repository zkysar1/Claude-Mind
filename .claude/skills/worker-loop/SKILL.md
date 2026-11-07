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
component, never a transcription of its steps into this file: a copy drifts silently and nothing
fails when it does. When this skill needs a reducer capability, add the mode to the component and
call it.

## The loop

```
# Rationale (WHY each phase is shaped as it is): core/config/rationale/worker-loop-phase-notes.md
# Phase -0-stop: USER STOP STANDS DOWN — FIRST, before role, closure and the park orbit (g-115-9461).
Bash: test -n "$MIND_SID" && test -f "agents/$MIND_AGENT/sessions/$MIND_SID/stop-requested" && echo "user-stop" || echo "no-stop-or-unreadable:sid=${MIND_SID:-EMPTY}"
IF `user-stop`: END THE TURN on a Bash echo naming the file read. Do NOT re-arm
  the net, do NOT poll, do NOT SELECT, do NOT run a work unit. stop-hook.sh:387
  ALLOWs it (gate=worker-net-stop-requested-session), so it is not trapped.
IF `no-stop-or-unreadable`: continue below — but `sid=EMPTY` means the predicate
  COULD NOT EVALUATE, not that no stop exists (guard-6178). Continuing is still
  right (CLOSED-SET: an unrecognised state resolves toward RUNNING).

# Phase -0: confirm this Body is a worker, not the reducer — AND still OPEN.
# No forked WM file (sessions/<unitKey>/working-memory.yaml) = the reducer/observer:
# do NOT run this loop. Role alone is not enough: a closed Body that runs another
# unit LOSES that work, and only the manifest's body_state tells open from closed.
Bash: grep "^body_state:" "agents/$MIND_AGENT/sessions/$MIND_SID/body-manifest.yaml"
IF the value is in the CLOSED SET — 'closed-pending-merge' / 'merged' /
  'closed-stale': this Body already CLOSED. Do NOT run a work unit, do NOT
  re-arm the net; end the turn with a Bash echo naming the body_state read.
IF the value is 'parked': this Body is RESUMABLE and did NOT close (g-306-291).
  Do NOT end the turn here. FIRST ask if the full re-poll is DUE:
  Bash: py -3 core/scripts/body-manifest.py park-due --sid "$MIND_SID" --agent "$MIND_AGENT"
  rc=1 (not due; last stdout line = seconds left): a `park-waiter:` line above it
  is the waiter's start command: run it first (run_in_background, timeout 7200000).
  Then re-arm ScheduleWakeup(<the
  Phase 0.5 park prompt>, delaySeconds=min(remaining,3600), noop=false, reason="park re-poll") and END the turn on
  a Bash echo — no preamble, no poll, no SELECT. rc=0 (due, or any error — fail
  toward polling): skip the closure exit, continue through the preamble: Phase
  0.5 re-polls the reducer and SELECT decides — a claim RESUMES (Phase 2), no
  goal re-parks (Phase 1).
  TEST THE CLOSED SET, NEVER 'not active': `parked` is non-active and alive. Any
  state this gate does not recognise resolves toward RUNNING.
IF the manifest is MISSING while the fork WM exists: treat as OPEN (never
  invent a close from an absent record) and continue.

# Phase -0.5 — LIGHT PRIME (g-306-211). The RECENCY half runs on EVERY re-entry, BEFORE the
# sentinel test: moving these two calls below it re-creates the bypass they remove. Both are
# read wrappers; add no counter-bumping flag and no write. /prime never runs for a worker.
Bash: bash core/scripts/reasoning-bank-read.sh --recent   # rb recency window — EVERY re-entry
Bash: bash core/scripts/guardrail-manifest.sh   # whole-corpus id manifest (100% coverage, no rule text), EVERY re-entry; expand via --id/--category before acting (guard-1421)
# IDENTITY half — once per SESSION; the guard is a sentinel in the per-session dir.
Bash: test -f "agents/$MIND_AGENT/sessions/$MIND_SID/light-prime-done" && echo "light-prime: identity half already done this session"
IF the sentinel EXISTS: skip to Phase -0.4 (the recency slice above ALREADY RAN).
ELSE (first pass this session):
    Read: agents/$MIND_AGENT/self.md          # identity + Decision Authority
    Bash: bash core/scripts/world-cat.sh program.md   # The Program — shared purpose
    Bash: touch "agents/$MIND_AGENT/sessions/$MIND_SID/light-prime-done"
# Fail-open: if any read errors, note it out loud and continue. Never let the prime stop the cycle.

# Phase -0.4 — LIVENESS TICK (g-306-227). Top of EVERY cycle, before the poll and any claim: the
# reducer's stranded-claim sweep pops a claim whose Body shows no heartbeat.
Bash: bash core/scripts/heartbeat-tick.sh
# EXPECT rc=2 ON A WORKER AND DO NOT TREAT IT AS FAILURE: it refuses the agent-wide work AFTER
# writing both per-Body heartbeats, which is the point of the call. Never branch on this rc.

# Phase -0.3 — PULL LATEST FRAMEWORK (g-306-233). TOP of the cycle, before any claim. --no-push is
# deliberate: pushing the shared tree stays the reducer's job. No commit step first: it self-heals.
# THIS MOVES HEAD, so it VOIDS any full-suite run still executing: A SUITE MUST FINISH INSIDE THE
# UNIT THAT LAUNCHED IT. --no-push suppresses the PUSH, never the merge.
Bash: bash core/scripts/iteration-push.sh --no-push
# Fail-soft by contract (exits 0, logs loudly): never branch on this rc. BRANCH ON ITS STDOUT for
# the ESCALATION directives: a repeating CONFLICT (g-306-315) or integrate DEFER on a dirty shared
# file (g-115-6934) never clears by retrying. It prints ONCE per streak.
IF stdout contains "— ESCALATION REQUIRED (g-":
    IF headline "g-306-315" (content CONFLICT):
        Bash: bash core/scripts/worker-own-merge.sh start
        # rc=0 CLEAN → continue. rc=1 REFUSED. rc=2 RESOLVE → follow its output, git add, then
        # worker-own-merge.sh continue (rc=0 DONE; rc=3 fix+retry once; rc=1 resolve+retry).
        IF own-merge not fully resolved:
            Bash: bash core/scripts/worker-own-merge.sh abort
    IF not resolved by own-merge above, or headline "g-115-6934":
        board-post.sh … escalation merge-wedge,<g-id> body=paths,behind=N,host (guard-997)
        sq-013 → spark_capture WM; reducer Unblock.
    Never git-merge or clear files by hand outside own-merge.
    Do NOT stop the loop or re-escalate; once per streak.

# Phase -0.25 — PULL LATEST PRODUCT REPOS (g-306-370).
Bash: py -3 core/scripts/product-repo-freshness.py --pull
# Fail-open: never branch on this rc. rc=2 `unrecognized arguments: --pull` = this box predates the
# flag: say so in one line and continue; do NOT hand-roll a substitute pull.
# READ THE OFF-DEFAULT LINES: a checkout on a feature branch is not fixed by this pull, so confirm
# any negative about such a repo's contents against its default branch before asserting it.

# Phase -0.2 — WATCHDOG TICK (g-306-240). Box-level probes only: NEVER read agent-watchdog.py --tick
# as stall detection. This Body's own stall is watched by the reducer from the Phase -0.4 heartbeat.
Bash: py -3 core/scripts/agent-watchdog.py --tick
# Fail-open, advisory only. Never branch on this rc.

# Phase -0.15 — GATE-FIRINGS SPOOL FLUSH (g-306-432). Self-throttling, so call it EVERY cycle and
# never hand-roll a cadence. Fail-open; never branch on the rc. VERIFY IN THE SPOOL, never in the
# shared firings store: an unmoved destination mtime is not evidence (guard-4040).
Bash: bash core/scripts/gate-firings-flush.sh
Bash: bash core/scripts/trigger-firings-flush.sh

# Phase 0.5 — REDUCER-LIVENESS POLL (g-306-125). Top of EVERY select cycle, before any claim: work
# claimed under a dead reducer is never merged and the goals are held from the fleet.
Bash: py -3 core/scripts/worker_reducer_liveness.py
# rc 0 = CONTINUE to SELECT — even when this Body is PARKED. The poll does NOT resume it; a CLAIM
#   does (Phase 2; guard-4184). A restart seen while parked returns rc 0 on the spot.
# rc 1 = PARK, which is a WIND-DOWN AND NOT A CLOSE (g-306-291). The JSON on stdout carries
#   {verdict, reason, rc, consecutive_errors}: quote `reason` in the stop message.
# Rationale (WHY park rather than close, the terminal shapes): core/config/rationale/worker-park.md
#
# THE PARK SEQUENCE (rc=1 here; Phase 1 re-enters it on no eligible goal with its own reason and
# tags). Post FIRST, then park, record, arm, STOP:
#   Bash: py -3 core/scripts/body-manifest.py park --sid "$MIND_SID" --agent "$MIND_AGENT" --cause reducer-gone
#     `parked` = first park; `already-parked` = idempotent re-park, ORIGINAL parked_at preserved.
#     POST ON THE FIRST PARK ONLY (`already-parked` is the tell):
#   Bash: echo "<reason>, this Body PARKED awaiting reducer (re-poll on the park orbit)" \
#           | bash core/scripts/board-post.sh \
#           --channel coordination --type finding --tags reducer-stall,body-parked
#   Bash: python3 core/scripts/stop-reason-record.py --path worker-body-parked \
#           --reason "<the poll's reason field>" --agent "$MIND_AGENT"
#     NOT optional: without it the fleet sweeper emails the user this box is DEAD.
#   Bash: py -3 core/scripts/recovery_yank.py check --agent "$MIND_AGENT"
#     rc=0 = RECOVERY-YANK: recovery-gate.sh demoted the reducer, no user did
#     (g-357-51 part 3). ESCALATE ONCE per yank (escalated_before=false): post
#     the finding (tags recovery-yank,escalation), then
#     Notify the user about the recovery yank. (Check world/forged-skills.yaml
#     for a skill whose triggers match "notify the user" and invoke it with a
#     short subject and message. If no matching skill is registered, fall back
#     to a `participants: [agent, user]` goal via aspirations-add-goal.sh. Never
#     block on notification failure.) Then `--mark-escalated`. rc=1 (user-stop)
#     / rc=2 (none): park quietly.
#   Phase 0.5's FIRST park only (`parked`; never Phase 1's): Bash, run_in_background,
#     timeout 7200000 (the 30-min default kills it), nothing appended
#     (guard-1150), so the reducer's return wakes this Body (g-375-103):
#     py -3 core/scripts/body-manifest.py rejoin-wait --sid "$MIND_SID" --agent "$MIND_AGENT"
#   Tool (not Bash): ScheduleWakeup(prompt="Parked worker Body: re-enter
#     /worker-loop at Phase -0 (manifest: parked = RESUMABLE), re-run the
#     Phase 0.5 poll; SELECT on rc 0 (a claim resumes); rc 1 re-parks.",
#     delaySeconds=3600, noop=false, reason="park re-poll")
# and NOTHING after it — that wakeup IS the auto-resume; a park turn that forgets to arm is
# indistinguishable from a close. DO NOT STAGE THE WM. Say PARKED, not "winding down". Fail-open: a
# failed post must never block the park. ON RE-ENTRY Phase -0 owns it: park-due, then this poll.
# THE PARK IS CAPPED at body-manifest.PARK_MAX_HOURS (60h), whichever trigger parked it: when
# `py -3 core/scripts/body-manifest.py park-expired --sid ... --agent ...` exits 0, stop re-parking
# and take the GENUINE close in Phase 1. NEVER-PROMOTE: no rc yields "become the reducer".

# Phase 1 — SELECT (reducer's scorer, g-375-06; one-call walk, g-375-53)
Bash: py -3 core/scripts/worker_execute.py select-walk --top 10
Pick the first unclaimed row you can take (none? --top 40); drop any in a
partner's in_flight OR in_flight_bodies — a WORKER is in the LATTER ONLY (g-306-276).
# The walk has already filtered on ROLE and SKILL and stamped each kept row's `verdict`:
#   eligible -> a real judgment was made. Proceed to CLAIM.
#   undetermined -> THE BRIDGE DECLINED TO JUDGE (skill-less goal, or a skill
#     the table does not map). NOT a pass: the call is YOURS (g-115-6523), and
#     you make it UNDER THE CLAIM at Phase 2.9: claim now, read nothing first.
# The refusal list lives in LIFECYCLE_DISPOSITIONS, never here.
# Rationale: core/config/rationale/worker-role-gate.md
# To hear one row's reason, re-ask it. ALL FLAGS BEFORE THE SKILL ARG (argparse
# REMAINDER swallows a trailing flag); omit a flag whose field is unset:
Bash: py -3 core/scripts/worker_execute.py goal-eligible --role <executable_by_role> --source <source> --agent <agent> <skill, verbatim>
IF no goal: PARK AWAITING SUPPLY — the same resumable park as Phase 0.5 rc=1,
  NOT a close (g-353-73). A worker with no work is WAITING, not finished.
    Bash: py -3 core/scripts/body-manifest.py park-expired --sid "$MIND_SID" --agent "$MIND_AGENT"
  rc=0 (parked past the cap) -> GENUINE close. Record it, write the body-closing
  sentinel so the stop-hook (Phase-2B producer) marks this Body
  closed-pending-merge for the reducer to merge at generalize-down, then STOP on
  a Bash echo:
    Bash: python3 core/scripts/stop-reason-record.py --path worker-park-expired \
            --reason "parked <N>h (no reducer / no supply); cap reached" --agent "$MIND_AGENT"
    Bash: touch "agents/$MIND_AGENT/sessions/$MIND_SID/body-closing"
  rc=1 (not parked, or parked under the cap) -> run THE PARK SEQUENCE of Phase
  0.5, its park call as `park --supply-gap` plus `--decline <goal-id>=<why>`
  for each row of your latest view, released ones too. EXIT 5 = REFUSED, nothing
  parked: stderr names every open row — claim one, or decline it with a reason.
  Reason "SELECT returned no eligible goal; parked awaiting supply" plus the
  census line park prints, board tags `supply-gap,body-parked` (first park
  only), and the same 3600s wakeup as the LAST call.

  THE CLOSE CONDITION IS EXHAUSTIVE — THERE IS EXACTLY ONE, and it is the only
  place in this file that writes the sentinel: an EXPIRED park, from either
  trigger. A user stop is the other path and is not yours to initiate. Anything
  else is an INVENTED stop condition (guard-3479).
  ** CONTEXT PRESSURE IS NEITHER A CLOSE NOR A PARK CONDITION. ** Not "context is
  filling up", "the session has run long", "I have done N units", "the next goal
  will not fit". Autocompact makes a long session survivable and this loop runs
  indefinitely. A persuasive board post explaining why this Body closed itself is
  the SIGNATURE of the defect.
  IF A SPECIFIC GOAL WILL NOT FIT, RELEASE THE CLAIM UNSTARTED and keep looping —
  `aspirations-release.sh <goal-id> --source <world|agent> --reason "<why>" --reason-kind other`,
  then VERIFY the record reads status=pending / claimed_by=None (the release
  echo is not proof). Never close or park the Body for it.
  A WRONG CLOSE IS NOT RECOVERABLE: only a user `/start` of a NEW session reopens
  work. A wrong park costs one re-poll.
  (The reducer generates work, not the worker. Do NOT file here: see "May a
   worker file a goal?" below.)

# Phase 2 — CLAIM + START, one write (<source> = the queue SELECT printed)
Bash: aspirations-claim.sh <goal-id> <agent> --source <source> --start
IF claim conflict or goal_id_collision: abort this goal, loop to SELECT.
SUCCESS = the full goal record with `executed_by_sid` == YOUR `$MIND_SID`
  (`executed_by` is the agent name every Body shares — it never means another
  Body holds the goal). A refusal is a JSON `error`. Never execute a goal this
  pass did not claim.
The claim IS the resume: on a parked Body the claim wrapper itself returns the
  manifest to active and clears the stop-reason latch (g-375-257). Nothing to run here.

# Phase 2.9 — READ THE RECORD YOU WERE JUST HANDED (g-115-6695). The claim response IS the full
# goal record.
READ EVERY narrative field, WHOLE: `outcome_note`, `outcome_notes` (plural,
  guard-3512), `progress_note`, `description`, `release_negatives` when present
  (typed: why the last Body let go; `kind: not-due` → check the cadence before
  spending a pass; g-115-8163). Enumerate from the RECORD, not from this list —
  it goes stale silently (guard-2283). They are APPEND-ORDERED — print
  len() first and read to it; the corrective block sits at the END, which is what
  a head read drops (guard-2043). An empty outcome_note is NOT an untouched goal
  — prior work hides in progress_note (g-364-54). Treat it as a measurement to
  VERIFY, not repeat; if it landed, close or release per Phase 4a.
THEN JUDGE THE ROLE from this record, no second read (g-375-110; WHY:
  worker-role-gate.md). On `undetermined`, or a named skill that looks like
  loop-phase encoding over YOUR OWN unmerged experience: work that ENCODES to
  tree/reasoning-bank/guardrails, RESOLVES a hypothesis, drains a capture
  lane, consumes worker refs, pushes main, or writes the agent-wide
  working-memory.yaml is REDUCER-ONLY. Release it unstarted, check it reads
  pending, and claim the NEXT row of the same walk:
  Bash: aspirations-release.sh <goal-id> --source <source> --reason "<why>" --reason-kind role
  SKILL_LIFECYCLE_STAGE is the remedy for a NAMED skill only. The line:
  loop-phase encoding (forbidden) vs goal-directed artifact creation from
  content supplied in the goal (`/tree` is pinned for that reason).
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

# Phase 3.4 — STILL YOURS? (g-115-12671). Before any capture lane, and at each pause in a long
# unit (after an autocompact resume, after a wait over ~30 min).
Bash: py -3 core/scripts/goal-store-resolve.py --goal <goal-id> --source <source> --sid "$MIND_SID" --completed-elsewhere
# rc 0 = another session COMPLETED it: STOP. Skip 3.5-4a. Write nothing on that record: status,
#   outcome_note and progress_note writes REPLACE the field (guard-5228). Diary one line
#   (execution-diary.sh append, entry_type decision), put what is worth keeping on its own goal,
#   release a Phase 2.95 unit claim, then Phase 1 SELECT. rc 1 or 2: continue; 4a's close asks
#   again and refuses a proven double close.
# Rationale (WHY): core/config/conventions/aspirations.md § "The age of a hold is not a condition"

# CAPTURE LANES: the worker RECORDS; the reducer RUNS the handlers at generalize-down. Do NOT create
# the rb/guardrail/tree artifact here: a worker that encodes is an Nth reducer. goal_id is REQUIRED
# on every entry (body-merge unions by CONTENT HASH). Entries route to the Body WM, never agent-wide.
# Rationale (WHY four capture lanes, measured): core/config/rationale/worker-capture-lanes.md
#
# Phase 3.5 — SPARK CAPTURE (g-306-176): a LESSON about HOW TO WORK. A routine goal with no new
# insight captures NOTHING; an empty slot is the correct output. Same judgment as aspirations-spark
# Phase 6.5: a reusable reasoning pattern, a safety lesson, a gotcha, a capability gap.
FOR EACH spark-worthy observation from this work unit (usually 0 or 1, rarely >2):
    Bash: echo '{"goal_id":"<goal-id>","category":"<goal.category>","observation":"<what was learned, in enough detail for the reducer to encode from without this session>","sq_trigger":"<sq-NNN or null>"}' | bash core/scripts/wm-append.sh spark_capture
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
# claim-holding box it returns no_claim: relay, never retry. Tree/rb/guardrail/journal stay reducer-only.
Bash: echo '{"goal_id":"<goal-id>","category":"<goal.category>","execution_summary":"<2-3 sentences: what was done and what it produced>","outcome_class":"<deep|routine>","key_decisions":["<decision + why, one per entry>"],"surprise_level":<0-10>,"verbatim_anchors":["<exact error codes / paths / hashes / commit shas — the strings a future reader would grep for>"]}' | bash core/scripts/wm-append.sh exp_capture
# verbatim_anchors matters most: exact strings die with the session that saw them.

# Phase 3.65 — HYPOTHESIS-EVIDENCE CAPTURE (g-306-200). CONDITIONAL: ONLY when execution surfaced
# evidence bearing on a hypothesis that ALREADY EXISTS in world/pipeline.jsonl. Never invent one to
# fill the slot. THE WORKER DOES NOT RESOLVE. hypothesis_id MUST name a real pipeline.jsonl record:
# check before writing.
Bash: echo '{"goal_id":"<goal-id>","hypothesis_id":"<YYYY-MM-DD_slug from world/pipeline.jsonl>","evidence_summary":"<what execution actually showed, in enough detail for the reducer to resolve from without this session>","surprise_level":<0-10>,"confirms_or_contradicts":"<confirms|contradicts|partial>","suggested_resolution":"<your read, explicitly NON-binding — the reducer runs the full protocol>"}' | bash core/scripts/wm-append.sh hyp_capture

# Phase 3.66 — ENCODING CAPTURE (g-306-202): a FACT about THE WORLD (3.5 is a lesson about how to
# work). "The producer's count is not the consumer's enumeration" is a spark. "InboxWatch counts one
# bucket, so agentInboxCount under-reports by 41" is an encoding. One unit may yield one, both or
# neither. Do NOT write the tree node here and do not reach for /tree: tree encoding is
# reducer-only-by-design; /tree's worker pin covers content supplied IN THE GOAL only.
FOR EACH tree-worthy domain fact this unit established (usually 0):
    Bash: echo '{"goal_id":"<goal-id>","category":"<goal.category>","fact":"<what is now known to be TRUE about the world, stated so a reader who was not here can act on it>","evidence":"<the measurement that establishes it — command, output, count, or path>","suggested_node":"<tree path if you know one, else null — NON-binding, the reducer decides placement>","supersedes":"<node/claim this corrects, or null>"}' | bash core/scripts/wm-append.sh encoding_capture

# `load_bearing` — the ONE optional field all four lanes share (g-306-293). Add `"load_bearing": true`
# when an entry SUPERSEDES or CONTRADICTS an encoded conclusion, or unblocks a queued decision. It
# buys a priority merge and an eviction exemption. DO NOT FLAG EVERYTHING; omit it otherwise.

# Phase 3.7 — CARRIER CHECK (g-306-263). The Phase 4 hand-off carries the worker's WM and its goal
# record and NOTHING ELSE. Name the output classes this unit produced (`worker_execute.py carriers`
# lists them; do NOT guess a name).
# Rationale (WHY, measured): core/config/rationale/worker-carrier-and-closure-evidence.md
Bash: py -3 core/scripts/worker_execute.py check-outputs <class> [<class>...]
# rc 0 = every named output reaches the reducer -> continue to Phase 4.
# rc 1 = at least one is STRANDED. Do NOT mark the goal completed. Record the
#        stranding in the goal's outcome_note (name the class and the tracking
#        goal the command printed) and leave the goal in-progress.
# rc 2 = you named a class the table does not know -> add a row before closing.
Bash: py -3 core/scripts/worker_execute.py check-capture-carrier
# rc 1 undelivered / 3 unchecked: act on what it prints, never hold the goal (g-115-9852).
# Rationale (WHY a store content read, not an mtime): core/config/rationale/capture-carrier-delivery-check.md

# Phase 3.8 — CARRIER PUSH (g-306-264). Run it whenever this unit touched core/**, .claude/** or
# CLAUDE.md, or made any local commit you want the reducer to see. Harmless otherwise.
# COMMIT FIRST — BUT CONSULT THE LOCK FIRST (g-115-8957): your commit and this call's
# fetch+integrate both move HEAD and void a co-resident Body's running full-suite.
Bash: bash core/scripts/tree-lock.sh check --project-root "$(git rev-parse --show-toplevel)"
# rc=1 (a PEER holds) is the ONLY defer: leave it uncommitted, note it in Phase
# 3.9, carry it next cycle. Every other rc proceeds — including your OWN lock.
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
#     RELEASE the claim so the next Body starts from your note —
#       Bash: bash core/scripts/aspirations-release.sh <goal-id> --source <world|agent> --reason "<why>" --reason-kind <progress|not-due|role|other>
#     and when a NAMED gate remains (elapsed time, a deploy, a partner's leg),
#     write the structured defer in the SAME step, never a release alone —
#     g-115-5177: it re-arms finished work at rank 1 on fresh metadata:
#       Bash: bash core/scripts/aspirations-update-goal.sh --source <world|agent> <goal-id> defer_reason "precondition_unmet: <the gate, short>"
#     THE PREFIX IS NOT THE STRUCTURE: ALSO write a machine-evaluable predicate into
#     verification.preconditions (predicate.py owns the types; after_time for an elapsed
#     window), evaluable on ANY box (guard-4306). If the gate is not machine-checkable,
#     SAY SO in the defer text. Rationale: core/config/rationale/worker-defer-predicate.md
#     And if Phase 3.7 returned rc 1 (STRANDED): leave the goal in-progress and SKIP 4a.
#     --outcome: routine for a presence-check / cadence unit, deep for anything
#     that changed code, framework or knowledge.
#     --summary is one line for the board post + diary breadcrumb; the full
#     narrative rides the status write via --narrative-file; do_verify's own
#     one-line note write passes --no-supersede on this path and declines.
#     Daemon-side close gates still apply. Pass a matching --override-* flag ONLY with
#     a real justification, never to get past it.
#     If do_verify's last stdout line says "Phase 6 spark REQUIRED", BODY_ROLE was not in
#     your env; still do not run the spark phase (4c below).
#
# 4b. HAND-OFF ROW, status=completed only (goal-selector reads these keys, do not rename;
#     omit work_class when the goal record has none):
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

## May a worker file a goal? (RULED 2026-08-06, g-306-250)

Default: do NOT file. New scope any Body could observe (a framework defect, a stale predicate) is
RELAYED: `wm-append.sh spark_capture` with `sq_trigger: "sq-013"` (Phase 3.5). A worker files only the
unfinished remainder of the goal it is closing (case A) or a fact ONLY this box can observe (case C).
MUST Read core/config/conventions/worker-goal-filing.md BEFORE filing. The reducer files freely.
Never type your host or sid in a note or filing; scripts add them (g-375-111).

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
