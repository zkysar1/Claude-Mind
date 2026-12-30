# Worker Loop: The Rare Branches

Read this when `.claude/skills/worker-loop/SKILL.md` sends you here with a `Read:` step. The skill
keeps the steps a worker runs on most cycles; the branches below run on few (a preamble the script
could not finish, a park, a merge escalation, a claim lost mid-unit, a hypothesis-evidence capture), so they live here, one `Read:` away, instead of in the
text every Body loads on every cycle (g-375-264). Run the section the skill named, as written, then
go on from where the skill sent you. Each section is the skill's own text, moved, not rewritten:
its phase numbers are the skill's, and THE PARK PROMPT stayed in the skill's Phase 0.5, because a
parked Body re-arms it on every re-entry. WHY each step is shaped as it is:
core/config/rationale/worker-park.md and core/config/rationale/worker-loop-phase-notes.md.

## The preamble by hand (PREAMBLE_NEXT=MANUAL)

`worker-cycle-preamble.sh` printed PREAMBLE_NEXT=MANUAL: it stopped before its last phase. Run the
phases yourself, below, in this order, then go back to the skill's Phase -0.5 and Phase 1. This is
the skill's own text from before the script, moved, not rewritten: the script runs these commands in
this order, and core/scripts/tests/test_worker_cycle_preamble.py pins the two lists together. Where a
step below says to Read this file, go to that section here.

```
# Phase -0-stop: USER STOP STANDS DOWN — FIRST, before role, closure and the park orbit (g-115-9461).
Bash: test -n "$MIND_SID" && test -f "agents/$MIND_AGENT/sessions/$MIND_SID/stop-requested" && echo "user-stop" || echo "no-stop-or-unreadable:sid=${MIND_SID:-EMPTY}"
IF `user-stop`: END THE TURN on a Bash echo naming the file read. Do NOT re-arm
  the net, do NOT poll, do NOT SELECT, do NOT run a work unit. stop-hook.sh
  ALLOWs it (gate=worker-net-stop-requested-session), so it is not trapped.
IF `no-stop-or-unreadable`: continue below — but `sid=EMPTY` means the predicate
  COULD NOT EVALUATE, not that no stop exists (guard-6178@ayoai-mind). Continuing is still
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
# the ESCALATION directives:
IF stdout contains "— ESCALATION REQUIRED (g-":
    Read: core/config/conventions/worker-loop-rare-branches.md   # run its "Merge escalation" section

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
# shared firings store: an unmoved destination mtime is not evidence (guard-4040@ayoai-mind).
Bash: bash core/scripts/gate-firings-flush.sh
Bash: bash core/scripts/trigger-firings-flush.sh
# Lands the script evolution rows the edit hook spooled (g-115-10832). Same rule: fail-open.
Bash: bash core/scripts/evolution-spool-flush.sh

# Phase -0.1 — WORLD JOBS TICK (g-370-12088). Starts the jobs this world registered in
# world/config/tick-jobs.yaml that are due on this box, each detached. Fail-open; never branch on the rc.
# It prints one JSON line when it spawned a job, found one failing, or found a bad registry entry: read it.
Bash: py -3 core/scripts/world-jobs-tick.py --tick --source worker-preamble

# Phase 0.5 — REDUCER-LIVENESS POLL (g-306-125). Top of EVERY select cycle, before any claim: work
# claimed under a dead reducer is never merged and the goals are held from the fleet.
Bash: py -3 core/scripts/worker_reducer_liveness.py
# rc 0 = CONTINUE to SELECT — even when this Body is PARKED. The poll does NOT resume it; a CLAIM
#   does (Phase 2; guard-4184@ayoai-mind). A restart seen while parked returns rc 0 on the spot.
# rc 1 = PARK, which is a WIND-DOWN AND NOT A CLOSE (g-306-291).
# Rationale (WHY park rather than close, the terminal shapes): core/config/rationale/worker-park.md
IF rc 1: Read: core/config/conventions/worker-loop-rare-branches.md   # run its THE PARK SEQUENCE
  RETURN: it ENDS THE TURN on its wakeup (an expired park takes Phase 1's close instead).
```

## Merge escalation (Phase -0.3)

`iteration-push.sh --no-push` printed "— ESCALATION REQUIRED (g-" (ONCE per streak), or the preamble
printed "phase -0.3 integrate streak:" or "phase -0.3 open merge:" (EVERY cycle while one lasts): a
repeating CONFLICT (g-306-315), an integrate DEFER (g-115-6934) or an unfinished merge never clears
by retrying, and until it clears no framework fix reaches this checkout.
At entry: the output you branched on. Do not re-run `iteration-push.sh` here, except as below.

```
    IF core/scripts/history-purge-check.sh is missing here but
            `git cat-file -e origin/main:core/scripts/history-purge-check.sh` succeeds:
        # This checkout last synced before the purge scripts landed, and origin's history was
        # rewritten since (history-purge.md). Any merge, own-merge included, joins the old line to
        # the new one, so migrate first, from copies (history-purge.md, Limits; g-378-19402):
        # git show origin/main:core/scripts/history-purge-check.sh, and the same for
        # git-history-purge.sh and git-history-purge.py, into a fresh directory under
        # agents/<agent>/temp/scratch/<SID>/; each copy's git hash-object must equal
        # git rev-parse origin/main:<its path>. Add this checkout's core/scripts/_python_launcher.sh.
        Bash: bash <that dir>/history-purge-check.sh --repo "$(git rev-parse --show-toplevel)" --dry-run
        # It must say "A real run would migrate it"; then the same call without --dry-run
        # prints "migrated", and Bash: bash core/scripts/iteration-push.sh --no-push integrates.
        # Migrated: this escalation is done, skip the rest of this section. Anything else
        # (nothing to migrate, or PENDING, exit 10) changed nothing: go on below.
    IF the preamble printed "phase -0.3 open merge:" (MERGE_HEAD present; start refuses it):
        # This checkout's own merge: nothing commits or pulls until it closes, so FINISH it.
        # Resolve each unmerged path (keep both sides' tests; it must still parse), git add,
        # then worker-own-merge.sh continue (opened by hand = no recorded paths, so it tests
        # every staged path: run it in the background). abort REFUSES while a path the merge
        # staged has new unstaged rows (a store write since): finishing is then the only exit.
    ELSE IF headline "g-306-315", or shape=conflict-abort (content CONFLICT), or the carrier push was
            refused "(fetch first)" / "(non-fast-forward)" (the slot holds a commit this checkout lacks):
        Bash: bash core/scripts/worker-own-merge.sh start
        # rc=0 CLEAN → continue. rc=1 REFUSED: "tree-lock" = another session holds the tree, so
        # retry on the next cycle, never git-merge by hand. "uncommitted local changes overlap" = a
        # dirty-tree overlap, not a conflict (g-115-14936): git refuses the merge itself while an edit or
        # an untracked file sits on a path the incoming range changes, so start needs those paths clean,
        # and under a streak nothing else clears them (iteration-push's dirty-tree heal never runs once
        # its merge-tree finds the conflict). It merged nothing; follow the remedy it printed, by path
        # class, the split of shape=dirty-defer below: a shared store (agents/**, .mind-data/**) with a
        # merge driver wired is committed pathspec-limited, in the self-heal subject it prints (the
        # git-drift probe counts that subject as no work); a shared store with no driver wired is
        # escalated, never committed or cleared; any other path is committed with its unit or goes to
        # clear-leftovers. Then run start again. Any other refusal posts (below).
        # rc=2 RESOLVE → follow its output, git add, then
        # worker-own-merge.sh continue (rc=0 DONE; rc=3 fix+retry once; rc=1 resolve+retry).
        # A refused push: start counts the append-only rows, FOLDS the slot's tip into HEAD, then
        # merges origin/main and pushes (g-378-18853). A fold that conflicts is the same rc=2 round;
        # its continue goes on to origin/main and can exit 2 once more: follow that output the same
        # way. Never force the slot and never git-merge it by hand.
        IF own-merge not fully resolved:
            Bash: bash core/scripts/worker-own-merge.sh abort
    IF headline "g-115-16944" (UNTRACK-AHEAD RESTORE FAILED; the merge LANDED, so own-merge does not apply):
        # It took files off the disk that upstream untracks, and putting them back failed. The bytes are in the
        # commit named by pre= on line 1 of .git/iteration-push-untrack-lost, the paths below it. From the repo
        # root, per path: git show <pre>:<path> > <path>. Then delete that list file, and post + sq-013 below.
    IF shape=dirty-defer (uncommitted changes in THIS checkout; headline "g-115-6934"):
        # Only this Body can clear its own checkout: the reducer cannot reach it (g-115-16338).
        # The preamble printed "phase -0.3 way out:"? It names the paths this branch is about and ends on the command
        # below with them filled in: decide as it says. Once the pull merged, stop here: no post, no sq-013 (g-378-19924).
        A blocked-on path the unit you hold changed: commit it with that unit.
        Every other blocked-on path is an earlier unit's leftover. Split it by class:
        # agents/* and .mind-data/* are SHARED STORES. worker-own-merge.sh clear-leftovers
        # REFUSES the whole call on any such path ("escalate it, never clear it",
        # _is_shared_store_path in worker-own-merge.sh) and clears NOTHING, so one
        # agents/ path in the list blocks the entire call. Route them to the pathspec-
        # limited commit remedy that start's dirty-overlap arm already prints (g-115-15910):
        #   commit exactly those paths, then run start again
        # (the msg-20261212-185724-zeta-1586 route). A partner's own ledger that the pull's
        # self-heal already commits needs no action here.
        # Non-store leftover paths (core/**, .claude/**, …):
        Bash: bash core/scripts/worker-own-merge.sh clear-leftovers <those non-store paths>
        # archives each (RECEIPT.md, SHA256SUMS) under agents/<agent>/temp/, restores it to HEAD
        Bash: bash core/scripts/iteration-push.sh --no-push    # the pull, now unblocked
    IF not resolved above, or shape=durable-crossagent-defer — on the cycle the headline printed:
        board-post.sh … escalation merge-wedge,<g-id> body=paths,behind=N,host (guard-997@ayoai-mind)
        sq-013 → spark_capture WM; reducer Unblock.
        # WHO ANSWERS, AND BY WHEN: the reducer of your agent. Left 2 h with no reply and no Unblock
        # naming the post, it is filed by the reducer's precheck (board-ask-age-check, Phase 0.5b.2c)
        # as a HIGH Unblock, with a reply on your post (g-378-18896). Write `box <host>` and the
        # blocked paths in the body: the goal carries them.
        # WHEN IT CLEARS: reply to your escalation (--reply-to its id, tag merge-wedge), opening
        # "RESOLVED:". The precheck then files nothing for it (g-378-19839).
    Never git-merge or clear files by hand outside own-merge, /reconcile-fleet-fork included (it is
    for whole boxes: a hand merge here has no recorded paths and nothing in the loop finishes it).
    Do NOT stop the loop; post and sq-013 once per streak.
```

## THE PARK SEQUENCE (Phase 0.5 rc=1; Phase 1 re-enters it)

The poll's JSON on stdout carries {verdict, reason, rc, consecutive_errors}: quote `reason` in the
stop message. At entry: that JSON (Phase 0.5) or your select-walk rows (Phase 1). Do not re-run the
poll, unless the park step below prints `reducer-live`.

```
# THE PARK SEQUENCE: one call parks, posts, gives back, records and checks for a yank, each
# with its first-park-only rule in code (the script's docstring has the reasons):
#   Bash: bash core/scripts/worker-park.sh reducer-gone --reason "<the poll's reason field>"
#     It runs body-manifest.py park --sid "$MIND_SID" --agent "$MIND_AGENT" --cause reducer-gone;
#     on a first park (`parked`) the board post and py -3 core/scripts/body-claims-release.py --agent "$MIND_AGENT" --sid "$MIND_SID" --standing-only
#     (goal claims stay); then stop-reason-record.py --path worker-body-parked (NOT optional:
#     without it the fleet sweeper emails the user this box is DEAD), then
#     recovery_yank.py check --agent "$MIND_AGENT". Fail-open: a failed post never blocks the park.
#   Exit 6 (`reducer-live`): the reducer is back and NOTHING was parked: post, record and arm
#     nothing; do what its printed line says (re-run the preamble).
#   "escalate": true = RECOVERY-YANK (recovery-gate.sh demoted the reducer, no user did;
#     g-357-51), once per yank: post the finding (tags recovery-yank,escalation), then
#     Notify the user about the recovery yank. (Check world/forged-skills.yaml
#     for a skill whose triggers match "notify the user" and invoke it with a
#     short subject and message. If no matching skill is registered, fall back
#     to a `participants: [agent, user]` goal via aspirations-add-goal.sh. Never
#     block on notification failure.) Then recovery_yank.py check --mark-escalated.
#   "waiter_cmd" (Phase 0.5's FIRST park only): Bash, run_in_background, timeout 7200000 (the
#     30-min default kills it), nothing appended (guard-1150@ayoai-mind), so the reducer's
#     return wakes this Body (g-375-103):
#     py -3 core/scripts/body-manifest.py rejoin-wait --sid "$MIND_SID" --agent "$MIND_AGENT"
#   Tool (not Bash): ScheduleWakeup(prompt=<THE PARK PROMPT, in the skill's Phase 0.5>,
#     delaySeconds=3600, noop=false, reason="park re-poll")
# and NOTHING after it — that wakeup IS the auto-resume; a park turn that forgets to arm is
# indistinguishable from a close. DO NOT STAGE THE WM. Say PARKED, not "winding down". ON
# RE-ENTRY Phase -0 owns it: park-due, then the Phase 0.5 poll. THE PARK IS CAPPED at
# body-manifest.PARK_MAX_HOURS (60h), whichever trigger parked it (see Park awaiting supply).
```

## Park awaiting supply (Phase 1, no eligible goal)

At entry: your latest select-walk rows; the `--decline` rows below come from them.

```
    Bash: bash core/scripts/precheck-eval.sh pipeline-depth --apply \
            --worker-census "agents/$MIND_AGENT/sessions/$MIND_SID/select-census.json" \
            --agent "$MIND_AGENT"
  THE PARK-TIME SUPPLY PROMOTE (g-353-13743, g-378-18628): before parking, the
  parking Body drives the section-4 starvation fail-safe from its OWN select
  census. `promoted` non-empty -> do NOT park: run claim-top again (Phase 1). The
  fail-safe just promoted candidates your walk can see (parks otherwise waited
  hours for an 8-hourly sweep while candidates sat). It takes ONE goal per call, all a
  Body can work on, however deep the fleet's queue is. anything else (healthy,
  thin_pipeline, worker_census_error) -> continue below.
  THE SUPPLY PULL (g-353-13772, owner 2026-12-18): when no ready candidate names a
  need (HIGH, waited on, closing tail), it promotes ONE anyway, citing this Body's
  own park post (`NECESSITY supply cites <msg-id>`): the post the park recorded
  beside the census (below), at most 6 h old, spent on that one pull. `supply_pull`
  names the post, or why nothing was pulled, so a first park pulls at its re-poll,
  once its post exists.
    Bash: bash core/scripts/worker-park.sh supply-gap --reason "<the walk's census line>" \
            --decline <goal-id>=<why> ...
  It first asks body-manifest.py park-expired: parked past the cap → the GENUINE close (it
  records --path worker-park-expired and runs
  touch "agents/$MIND_AGENT/sessions/$MIND_SID/body-closing", so the stop hook marks
  this Body closed-pending-merge for the reducer to merge at generalize-down; exit 3):
  then STOP on a Bash echo. Otherwise it runs THE PARK SEQUENCE as `park --supply-gap`,
  with one decline for each row of your latest view, released ones too. EXIT 5 = REFUSED,
  nothing parked: it prints every open row — claim one, or decline it with a reason.
  A LIMIT SOMEONE POSTED (a login end, a freeze) as the reason: name the post's id in the
  decline, and right before you park read the board for a later post that lifts it.
  THE DEPTH THE GATE ENFORCES (g-115-16537): the census must come from a walk of
  at least `--top 40`, or one that came back short, with every row claimed or
  declined. For a lane-pinned agent it also covers every row the pin judges
  in-lane anywhere in the ranked list: select-walk names those below the cut, and
  the park is refused while one is neither claimed nor declined.
  THE PARK WRITES ITS OWN POST (g-353-13735): on `parked` it posts the reason, the
  census line and a count per decline reason (tags `supply-gap,body-parked`) and
  prints `park-post: <msg-id>`, so SKIP THE SEQUENCE'S POST STEP here (the script does).
  One reason over 10 or more rows opens the post as a limit, not as a shortage of goals.
  On `park-post: FAILED (...)` post the line it prints after that, once, by hand;
  `already-parked` posts nothing. Candidate grooming cites that post to promote
  rows for this Body, and the park records its id in `park-post.json` beside the
  census for the supply pull above (a failed post clears the record). Escalate a
  yank as above. Then the same 3600s wakeup as the LAST call.
  A CUE OF YOUR OWN (a post or holder tag you wait for, such as the lift of a posted limit you
  parked on; g-378-18286): launch its watcher with run_in_background and timeout 7200000,
  chaining the signal, so its exit re-polls at once instead of at the next wakeup (`park-due`
  answers DUE for it once):
    <watch command> && py -3 core/scripts/body-manifest.py cue-fired --sid "$MIND_SID" \
      --agent "$MIND_AGENT" --what "<the cue>"
```

## Claim lost mid-unit (Phase 3.4 rc 0)

`goal-store-resolve.py --still-mine` exited 0: this goal is not your session's any more. The deadman wake
text sends a Body here too, from `--stranded-unit`, which prints the same line; there "carry on" means
resume the unit directly and "Phase 1 SELECT" means call Skill(worker-loop). At entry: that one JSON line,
`{verdict, branch, status, claimed_by, claimed_by_sid, executed_by_sid, claimed_at}`, plus `confirmed` on a
`cleared`, `overwritten` or `taken` verdict: a reverse lookup on your claim stamp agreed, so the loss was
read twice (an answer it contradicts prints `unknown` and exits 2, which is not this section). The line's
`branch` picks the block below. WHY these verdicts, and the five measured cases behind them:
core/config/rationale/worker-claim-lost-mid-unit.md.

```
# ON EVERY BRANCH: never close the goal, never release it, and write nothing on it (status, outcome_note
# and progress_note writes REPLACE the field, guard-5228@ayoai-mind) but the one append salvage names: a close or a
# release would land on another session's record.
# branch=stop (verdict completed-elsewhere: another session COMPLETED it): STOP. Skip 3.5-4a. Write nothing
#   on that record: status, outcome_note and progress_note writes REPLACE the field (guard-5228@ayoai-mind). Diary one
#   line (execution-diary.sh append, entry_type decision), put what is worth keeping on its own goal,
#   release a Phase 2.95 unit claim, then Phase 1 SELECT.
# branch=re-assert (verdict cleared: no claim stamp, nobody has started the goal since and you are still
#   its executor, so a sweep or a release took the claim): take it back with Phase 2's own call:
Bash: aspirations-claim.sh <goal-id> <agent> --source <source> --start
#   Success: diary one line (entry_type decision: re-asserted, with the lost claim's claimed_at from the
#   line), run Phase 3.4 again (it must read held) and carry on from where you paused. Refused: someone
#   claimed it between the two calls, so take branch=salvage.
# branch=contest (verdict overwritten: another session's claim stamp sits over a goal you still execute, a
#   claim write that landed late over a live executor; a stamp OLDER than your own claim means you lost
#   first-claim-wins and is salvage, not this, even if the line says contest): the work stays yours. Post ONCE for the stamp's
#   holder, then carry on with a diary line at each milestone:
#     echo "<goal-id>: executed here since <started>; claim stamp <claimed_by_sid from the line> landed over it; please release it" | bash core/scripts/board-post.sh --channel coordination --type handoff --tags affects:<goal-id>,claim-conflict,requires_action_by:<claimed_by from the line>
#   Run Phase 3.4 at each pause: cleared -> take branch=re-assert; held -> carry on; taken -> take
#   branch=salvage. At 4a a stamp that is still not yours is branch=salvage too.
# branch=salvage (verdict taken: another session holds the claim or has started the goal since; verdict
#   closed: skipped, expired, superseded or decomposed): hand the work over, never to the close.
#   1. Run 3.5-3.8 for what the unit produced: the learning and the push are yours, and a product repo's
#      work goes out on its own branch and PR.
#   2. Append ONE handoff block to the goal's progress_note, which the next holder reads at Phase 2.9 (an
#      append never replaces): what is done, where it lives (sha, branch, PR, worker ref), what remains,
#      the evidence paths.
#        goal-field-append.sh --source <source> <goal-id> progress_note <marker> --value-file <file>
#   3. ONE board post, as in contest, with tags affects:<goal-id>,claim-lost,requires_action_by:<claimed_by
#      from the line> (a closed goal has no holder: tag the goal that absorbed it instead).
#   4. Diary one line (entry_type decision), release a Phase 2.95 unit claim, skip 3.9-4b (no closure
#      narrative, no close, no hand-off row), then Phase 1 SELECT.
```

## Hypothesis-evidence capture (Phase 3.65)

At entry: the goal you executed and the evidence it surfaced. Never invent a hypothesis to fill the
slot. hypothesis_id MUST name a real pipeline.jsonl record: check before writing.

```
Bash: echo '{"goal_id":"<goal-id>","hypothesis_id":"<YYYY-MM-DD_slug from world/pipeline.jsonl>","evidence_summary":"<what execution actually showed, in enough detail for the reducer to resolve from without this session>","surprise_level":<0-10>,"confirms_or_contradicts":"<confirms|contradicts|partial>","suggested_resolution":"<your read, explicitly NON-binding — the reducer runs the full protocol>"}' | bash core/scripts/wm-append.sh hyp_capture
```
