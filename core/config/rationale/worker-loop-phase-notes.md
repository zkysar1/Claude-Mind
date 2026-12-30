# Rationale: Worker Loop Phase Notes

Referenced from `.claude/skills/worker-loop/SKILL.md`. The WHY behind each phase of the worker loop,
moved verbatim out of that file so a Body carries only what it must do (g-375-264). Read this when
changing the loop or when a step surprises you. Each section holds the lines as they stood in the
skill, in file order, so a line here may run on from a line that stayed in the skill.

## Why the worker loop is this thin

```text
A **worker Body** is a forked instance of a Mind (keyed by `unitKey` = its
session SID) that is NOT the reducer. It runs a deliberately thin loop —
**select -> claim -> execute -> re-enter** — one work unit per pass, parking
(resumable, park-orbit re-poll, 1h→2h→4h capped) when work or its reducer is gone, leaving its
divergent working-memory for the single reducer to merge later. It verifies ONLY
the unit it just executed (Phase 4a, `scope=own-unit`); it does NOT encode,
reflect, update state, run the learning gate, evolve, or do completion review.
Those are **reducer-only**: the one Body holding `running-session-id`
(the reducer) applies them to the MERGED state of every Body at generalize-down
(Phase 1C `body-merge.py`, run from `aspirations-consolidate` Step -1). Running
encode/reflect per-worker would create N reducers — the defect the convergence
forbids.
**Activation status:** ACTIVATION IS LANDED (a live worker executed a real goal
via this loop). Dated history, and the multi-body items still open as of
2026-08-05: core/config/rationale/worker-loop-contract.md. Design SSOT: the
`mind-engine-identity-bridge` tree node (Phase 2).
```

## Why: The phase split

```text
The phase contract is owned by `core/scripts/worker_execute.py`, NOT duplicated
here, so the worker and its tests agree on one source of truth:
Bash: py -3 core/scripts/worker_execute.py phases               # the phases this loop RUNS
Bash: py -3 core/scripts/worker_execute.py reducer-only-phases  # the phases this loop SKIPS
Bash: py -3 core/scripts/worker_execute.py should-run-phase <p> # exit 0 = run, exit 1 = skip
A worker runs ONLY those. `verify-own-unit` is WIRED as of g-306-417: Phase 4a
invokes `/aspirations-verify` with `scope=own-unit` for the goal it just
executed, then closes it. Every reducer-only phase (`verify`, `spark`,
`complete-review`, `state-update`, `evolution`, `learning-gate`,
`productivity-check`) still returns `skip` — `verify` there is the CROSS-BODY
residue (streaks, the sampled review of these self-graded closures): a
different scope, not a contradiction.
Rationale: core/config/rationale/worker-verify-own-unit.md
```

## Why: The lifecycle split + the no-transcription rule

````text
## The lifecycle split + the no-transcription rule (g-306-212)
The phase split above answers "which PHASES does a worker run"; this answers
"what does a worker do at each session LIFECYCLE stage". The defect class it
prevents is a reducer lifecycle stage with **no declared worker disposition**,
found one surprise at a time (history: core/config/rationale/worker-loop-contract.md).
`worker_execute.py` now owns `LIFECYCLE_DISPOSITIONS` — every session stage
mapped to exactly one of `shared-component` / `scoped-call` / `worker-only` /
`reducer-only-by-design`. An undeclared stage is refused at import, so the
asymmetry surfaces while someone is editing the file rather than at 3am.
```
Bash: py -3 core/scripts/worker_execute.py lifecycle        # the table, one row per stage
Bash: py -3 core/scripts/worker_execute.py lifecycle-gaps   # exit 0 = complete, 1 = undeclared
```
**The no-transcription rule.** A worker capability is a scoped **CALL** into the
shared component — a mode or flag *inside* that component — **never a
transcription of its steps into this file**. Two loops is a measured necessity
(`wf_ea3e054b`, 50:1 unification cost); two *copies of a capability* is not. A
transcription is a second implementation that drifts silently when the component
evolves, and **nothing fails when it does** — which is exactly why the rule has
to be written down rather than left to notice. So when this skill needs a
reducer capability, add the mode to the component and call it; do not restate
its steps here. That is why `## The phase split` above points at
`worker_execute.py` instead of listing the phases, and why Phase 3 enters the
existing execute protocol through `load-execute-protocol.sh` rather than
reproducing Phases 3.9–4.5.
````

## Why Phase -0-stop runs first

```text
# Phase -0-stop: USER STOP STANDS DOWN — FIRST, before role, closure and the
# park orbit (g-115-9461). A worker /stop arms sessions/<SID>/stop-requested;
# nothing on the RE-ENTRY path read it, so an armed wakeup resumed a stopped
# Body. Incident, measurements, and why park-due needs no second copy:
# core/config/rationale/worker-stop-standdown.md
  COULD NOT EVALUATE, not that no stop exists (guard-6178); the two labels differ
  so an un-evaluatable check can never read as an all-clear. Continuing is still
```

## Why Phase -0 is shaped this way

```text
# A worker has a forked body-WM-file (sessions/<unitKey>/working-memory.yaml);
# the reducer does not (it stays on the agent-wide WM). If this Body has no
# forked WM file it is the reducer/observer -> do NOT run the worker loop; the
# full /aspirations loop is the reducer's path.
# CLOSURE GATE: role alone is NOT enough — the fork file SURVIVES a genuine close
# and the sentinel is consumed at close, so only the manifest's body_state (the
# DURABLE record) tells an open worker from a closed one; a closed Body that runs
# another unit LOSES that work at generalize-down. Why: core/config/rationale/worker-cycle-preamble.md
  (The stop-hook worker-net stands down on the same manifest read —
  gate=worker-net-body-closed — so this turn-end is ALLOWed, not trapped.)
  Do NOT end the turn here. FIRST ask if the full re-poll is DUE — the park orbit
  backs off on consecutive parks (g-357-51 part 4):
  goal re-parks (Phase 1). This gate never re-derives that.
  TEST THE CLOSED SET, NEVER 'not active': `parked` is non-active and alive
  (why: core/config/rationale/worker-cycle-preamble.md). Any state this gate
  does not recognise resolves toward RUNNING, because a wrong close is the
  unrecoverable direction and a wrong continue is not.
```

## Why Phase -0.5 is shaped this way

```text
# Phase -0.5 — LIGHT PRIME (g-306-211). TWO TIERS, and the split is the point:
# the IDENTITY half runs once per worker session, the RECENCY half runs on EVERY
# re-entry. /prime never runs for a worker, and per-goal CATEGORY retrieval
# structurally misses cross-cutting MECHANISM-indexed guardrails and Self's
# Decision Authority. This phase closes exactly that gap and nothing more.
# Scoped CALLs to the SAME surfaces /prime reads (no-transcription contract,
# guard-2676): Read + world-cat.sh + guardrails-read.sh + reasoning-bank-read.sh.
# Do NOT transcribe /prime's other steps here — board sweeps, insights,
# peer-surface, and category loading are deliberately SKIPPED (per-goal retrieval
# covers that terrain); the worker stays thin.
# THE RECENCY HALF IS UNCONDITIONAL (g-306-298, a USER DIRECTIVE: no multi-hour
# sessions on entry-time rails, against measured unit gaps of 15-92 min), and it
# costs ~0.15s per unit.
# Rationale (WHY, measured): core/config/rationale/worker-cycle-preamble.md
# ORDERING IS LOAD-BEARING: the recency slice runs BEFORE the sentinel test, not
# inside its else-branch. Phase 5 re-invokes this skill after every work unit and
# the deadman/autocompact paths re-enter it too, so every entry path passes this
# point and therefore gets the refresh (guard-3448: a gate is only as broad as its
# entry points). Moving these two calls below the test re-creates the exact bypass
# this change exists to remove.
# READ-ONLY BY CONTRACT: both calls are read wrappers — no counter-bumping flags,
# no reducer-side writes, no WM mutation. Do not add any. The one file they write
# is each read's per-session seen ledger (2026-12-01, light-prime-recency.sh: the whole
# read once per session, then only what is new), a session file like the sentinel.
# Why, measured: core/config/rationale/worker-cycle-preamble.md "BYTES, NOT SECONDS".
# IDENTITY half — once per SESSION. The guard is a sentinel in the per-session dir
# (the L1-sanctioned sessions/<SID>/, path-resolution.md).
IF the sentinel EXISTS: skip to Phase -0.4 (the recency slice above ALREADY RAN —
  re-reading identity every unit would pay the cost the session-scoping exists to
  avoid).
    Bash: bash core/scripts/world-cat.sh program.md   # The Program — shared purpose; the directive's fourth named input, and the one the once-per-session half was missing
# Fail-open: if any read errors, note it out loud and continue — a worker that
# cannot prime still executes (per-goal retrieval remains), it just loses the
# cross-cutting index this phase exists to load. Never let the prime stop the
# cycle.
```

## Why Phase -0.4 is shaped this way

```text
# Phase -0.4 — LIVENESS TICK (g-306-227). A scoped CALL to the SHARED heartbeat
# writer — never a worker-local reimplementation (no-transcription contract,
# guard-2676 / g-306-212). Runs at the top of EVERY cycle, before the liveness
# poll and before any claim, so a Body that is alive but between units still
# reports fresh.
# WHY IT EXISTS: heartbeat-tick.sh writes BOTH the same-box
# sessions/<SID>/body-heartbeat AND the syncable session/body-heartbeat-<SID>.json
# carrier — the only signals that let the reducer's stranded-claim sweep tell
# "worker alive, mid-unit" from "claim abandoned". Without them a claim held past
# the sweep's 120-minute foreign-SID grace is popped mid-execution.
# Rationale (WHY, measured): core/config/rationale/worker-cycle-preamble.md
# EXPECT rc=2 ON A WORKER AND DO NOT TREAT IT AS FAILURE: a worker box is IDLE by
# design, and the tick refuses the agent-wide RUNNING-only work with exit 2 —
# AFTER writing both per-Body heartbeats, which is the whole point of the call.
# Fail-open by contract: never branch on this rc, never let it stop the cycle.
```

## Why Phase -0.3 is shaped this way

```text
# Phase -0.3 — PULL LATEST FRAMEWORK (g-306-233). A scoped CALL to the SAME
# component the reducer uses, in its pull-only mode — never a hand-rolled
# git sequence (no-transcription contract, guard-2676 / g-306-212).
# WHY IT EXISTS: without it a WORKER never pulls, so no framework fix reaches it.
# Rationale (WHY, measured): core/config/rationale/worker-cycle-preamble.md
#
# TOP of the cycle, before any claim. Between units, while no claim is held, the
# cron tick runs this same integrate (g-375-96). Merges still land mid-unit
# (carrier push, cron fast-forward): measured low-harm, accepted (g-375-94).
#
# --no-push is deliberate and is the whole difference from the reducer's call:
# "fetch + integrate, then STOP before the push decision". A worker pulls so it
# is never behind; pushing the shared tree stays the reducer's job, so two Bodies
# of one agent never contend on the same store files.
#
# No commit step is needed first: iteration-push.sh self-heals a dirty tree
# (g-115-2249) and throttles its own fetch, so calling it every cycle is cheap.
# THIS MOVES HEAD, so it VOIDS any full-suite run still executing (tree-moved
# outranks every verdict; the detector is HEAD-MOVEMENT, not merge — Phase 3.8's
# own COMMIT FIRST voids it too, g-115-7943). A SUITE MUST FINISH INSIDE THE UNIT
# THAT LAUNCHED IT. --no-push suppresses the PUSH, never the merge.
# Rationale (WHY a suite must finish inside its unit): core/config/rationale/suite-run-voided-by-loop-merge.md
# Fail-soft BY CONTRACT: it exits 0 without --strict, so a network blip, a dirty
# core/ file, or a true cross-machine conflict degrades to "resume on local code"
# and is logged LOUDLY rather than stopping the cycle. Never branch on this rc.
# BRANCH ON ITS STDOUT for the ESCALATION directives. TWO shapes reach here and
# retrying can NEVER clear either, so "resume on local code" becomes PERMANENT
# staleness: a repeating content CONFLICT (g-306-315) and a repeating integrate
# DEFER on a dirty shared file (g-115-6934). Detection is bash-owned (guard-399)
# and prints ONCE per streak; this branch owns the RESPONSE, same for both.
        # rc=0 CLEAN → continue. rc=2 RESOLVE → follow script's output
        # (merge-base diffs, guards 3739/6512/2457/4273), git add, then
        # worker-own-merge.sh continue (rc=0 DONE; rc=3 fix+retry once;
        # rc=1 resolve+retry; else abort+escalate below).
        # rc=1 from start → REFUSED. Non-zero final → abort FIRST:
    # BOTH lanes — conflict after abort AND defer "g-115-6934" — escalate:
    IF not resolved by own-merge above:
        board-post.sh … escalation merge-wedge,<g-id>
          body=paths,behind=N,host (guard-997)
```

## Why Phase -0.25 is shaped this way

```text
# Phase -0.25 — PULL LATEST PRODUCT REPOS (g-306-370). A scoped CALL to the
# SAME estate pull the reducer path already mandates in the domain's
# pre-execution convention — never a hand-rolled fetch loop (no-transcription
# contract, guard-2676). That convention step is NOT removed; this is a SECOND
# entry point, because a gate is only as broad as its entry points (guard-3448).
#
# WHY IT EXISTS: a prose chain through the execute protocol is READ, not run; a
# literal Bash call here runs every unit. Stale checkouts have returned pre-fix
# source to a grep.
# Rationale (WHY, measured): core/config/rationale/worker-cycle-preamble.md
# Fail-open, and never branch on this rc. The network fetch is throttled per
# repo (stateless via FETCH_HEAD mtime), so the steady state is a rev-list per
# repo and nothing else. rc=2 `unrecognized arguments: --pull` means this box
# predates the flag: say so in one line and continue — do NOT hand-roll a
# substitute pull.
# READ THE OFF-DEFAULT LINES. A checkout parked on a feature branch is the one
# class this pull deliberately does NOT fix (fast-forwarding it advances the
# feature branch while the tree still lacks the default branch's content), so
# confirm any negative about such a repo's contents against its default branch
# before asserting it.
```

## Why Phase -0.2 is shaped this way

```text
# Phase -0.2 — WATCHDOG TICK (g-306-240). A scoped CALL to the SAME probe engine
# the reducer uses, in its role-filtered mode — never a worker-local detector
# (no-transcription contract, guard-2676 / g-306-212).
#
# WHY IT EXISTS: agent-watchdog.py --tick ran only from iteration-close.sh, which
# this loop skips, so no watchdog probe had ever run on a worker box.
#
# COVERAGE IS PARTIAL — never read this tick as stall detection. It runs only the
# BOX-LEVEL probes in WORKER_SAFE_PROBES (its banner prints the live set); the
# reducer-shaped probes are FILTERED OUT; this Body's OWN stall is watched by
# WorkerStallProbe on the REDUCER from the Phase -0.4 heartbeat carrier (skip that
# tick and this Body is invisible); no diary-staleness threshold can replace it.
# Rationale (WHY, measured, and the duplicate-phase collision): core/config/rationale/worker-cycle-preamble.md
# Fail-open: advisory only. It announces the role filter on stderr every run so a
# filtered tick is never mistaken for a full one. Never branch on this rc.
```

## Why Phase -0.15 is shaped this way

```text
# Phase -0.15 — GATE-FIRINGS SPOOL FLUSH (g-306-432). A scoped CALL to the SAME
# flusher the reducer uses (guard-2676). Its ONLY caller was iteration-close's
# reducer-only do_productivity_check, so under own-cloud EVERY worker gate firing
# stayed stranded in the machine-local spool and invisible fleet-wide.
# Self-throttling BY CONTRACT (--min-interval-seconds 300, --burst-records 200),
# so call it EVERY cycle and never hand-roll a cadence — a caller-side interval
# check would be a second, drifting copy of a bound the script already owns.
# Rationale + measurements: core/config/rationale/worker-gate-firings-flush.md
# Fail-open; never branch on this rc. VERIFY IN THE SPOOL, never in the shared
# firings store — an unmoved destination mtime is not evidence (guard-4040).
# SIBLING LANE, same defect, same contract (g-358-79). Wired at BOTH
# orchestrators because productivity-check is reducer-only, so a flush wired
# there alone is dead on every worker box (guard-3448: assert reachability).
```

## Why Phase 0.5 is shaped this way

```text
# Phase 0.5 — REDUCER-LIVENESS POLL (g-306-125 mechanism 2). Runs at the top of
# EVERY select cycle, before any claim. A worker whose reducer has died keeps
# claiming and executing goals whose results nobody will ever merge — the
# reducer is the only Body that runs generalize-down — so the work is silently
# discarded and the goals are held from the rest of the fleet.
# rc 0 = CONTINUE to SELECT — even when this Body is PARKED. The poll does NOT
#   resume it; a CLAIM does (Phase 2; guard-4184). Since g-306-503: a restart
#   seen while parked returns rc 0 on the spot (fp adopted).
# rc 1 = PARK, which is a WIND-DOWN AND NOT A CLOSE (g-306-291).
# The JSON on stdout carries {verdict, reason, rc, consecutive_errors} — quote
# `reason` in the stop message so the wind-down cause is legible.
# Rationale (WHY park rather than close, why no staging, why the recorder call,
#   why resume-at-claim, why --cause, the terminal shapes): core/config/rationale/worker-park.md
#
# THE PARK SEQUENCE (rc=1 here; Phase 1 re-enters it on no eligible goal with its
# own reason and tags). Post FIRST — the terminal is about to end and this line is
# the one place a live process holds the fact — then park, record, arm, STOP:
#     `parked` = first park; `already-parked` = idempotent re-park, ORIGINAL
#     parked_at preserved. POST ON THE FIRST PARK ONLY (`already-parked` is the
#     tell — an unconditional post buries the signal under ~24 copies a day):
# and NOTHING after it — that wakeup IS the auto-resume; a park turn that forgets
# to arm is indistinguishable from a close. DO NOT STAGE THE WM (`park` never
# stages, only a real close does). Say PARKED, not "winding down". Fail-open: a
# failed post must never block the park.
#
# ON RE-ENTRY (the wakeup fires, or the waiter exits): Phase -0 owns it — park-due,
# then this poll.
#
# THE PARK IS CAPPED at body-manifest.PARK_MAX_HOURS (60h), whichever trigger
# parked it: when `py -3 core/scripts/body-manifest.py park-expired --sid ...
# --agent ...` exits 0, stop re-parking and take the GENUINE close in Phase 1
# (a REAL stop that DOES email — from a closed Body `/start` is user-only).
# NEVER-PROMOTE: no rc yields "become the reducer"; every ambiguous signal
# resolves toward wind-down (transients, takeovers: worker-park.md).
```

## Why Phase 1 is shaped this way

````text
#
# ROLE + SKILL ELIGIBILITY (g-115-5664, g-306-440). "Eligible" includes the
# goal's ROLE and its SKILL, and the scorer knows neither.
# Rationale (WHY role-first, why `undetermined` is a WORD not an rc, why the
# walk filters BEFORE the cut, the source gate's claim-holding rule, why the
# banner branch keeps the selector role-blind): core/config/rationale/worker-role-gate.md
#
# THE WALK HAS ALREADY ASKED THE CONTRACT (g-375-53). select-walk takes the
# scorer's ranking (goal-selector.sh select, role-blind, unchanged) and runs
# goal-eligible on every row in rank order, drops reducer-only rows — incl. an
# 'agent'-source row this box cannot claim (no_claim is STRUCTURAL, g-306-524) —
# BEFORE the cut, and stamps each kept row's `verdict`; stderr carries the
# census. The refusal list lives in LIFECYCLE_DISPOSITIONS, never here.
  NOT a close (g-353-73). Exhaustion is TRANSIENT on a multi-Body fleet
  (measured: core/config/rationale/worker-park.md). A worker with no work is
  WAITING, not finished.
  only), and the same 3600s wakeup as the LAST call. The Body re-enters on the park orbit (g-357-51 part 4):
  reducer poll -> SELECT -> a claim resumes it (Phase 2), no goal re-parks it (here).
  place in this file that writes the sentinel: an EXPIRED park, reached from
  either trigger (reducer gone, Phase 0.5; supply gone, here). A user stop is the
  other path and is not yours to initiate. Anything else is an INVENTED stop
  condition (guard-3479), and parking must never acquire a soft edge for
  anything else.
  indefinitely: nearly-out-of-context is a reason to enter the next unit
  (stop-hook-compliance.md rules 3-4). A persuasive board post explaining why
  this Body closed itself is the SIGNATURE of the defect (measured: worker-park.md).
  A WRONG CLOSE IS NOT RECOVERABLE: the sentinel stages this Body's WM, Phase -0
  then refuses every unit on this SID, and only a user `/start` of a NEW session
  reopens work. A wrong park costs one re-poll.
  (The reducer generates work, not the worker. Do NOT file here: SELECT finding
   nothing is the park edge, not a moment to manufacture work — see "May a
# Phase 1 no eligible goal) is not a close and takes the third shape: it ends on
# `ScheduleWakeup(<park-resume prompt>, 3600, noop=false, reason="park re-poll")` and nothing after it.
# Rationale (WHY): core/config/rationale/worker-deadman-net.md
```
````

## Why Phase 2 is shaped this way

```text
  pass did not claim: measured 2026-08-29, one Body re-selected past its own
  successful claim and a sibling executed an unclaimed goal.
  manifest to active and clears the stop-reason latch (g-375-257,
  `core/config/rationale/worker-park.md`). Nothing to run here.
```

**Why the deviation code and the diary cite live here (g-115-15040).** A claim
that a directive or a sequencer TURN tasks, for a goal OUTSIDE the scorer's
top, passes `--deviation force-override` and cites the directive id in the
execution diary. The gate (`scorer-verdict-gate.py`, Phase 2.94) checks only
that the code is in `VALID_DEVIATION_CODES`, so an "approximately right" code
passes and leaves the audit trail wrong; `force-override` is the audited code
for a tasked claim ("explicit force escape hatch — audited, last resort").
The one-line pointer stays in the skill's Phase 2; the full rule lives here
because the skill is a hot-path file (the size gate refuses growth on it) and
this is WHY-narrative behind the `aspirations-claim.sh` invocation.

## Why Phase 2.9 is shaped this way

```text
# Phase 2.9 — READ THE RECORD YOU WERE JUST HANDED (g-115-6695). The claim
# response IS the full goal record. The loop's only OTHER prompt to touch
# these fields is the one that WRITES them (3.9), so skipping it puts the read
# after work it would prevent. Workers are MOST claims.
```

## Why Phase 2.95 is shaped this way

```text
# Phase 2.95 — UNIT CLAIM (g-306-322). The machine-checkable half of 2.9: a goal whose
# own text says one unit per pass is NON-TERMINAL, so each Body claims it, does
# ONE unit, and RELEASES. The GOAL claim is free between units and nothing
# records which UNIT is in flight — two Bodies built the same template and one
# full unit was wasted. A better handoff note cannot fix this (it is a MAGNET:
# it steers every reader to the same unit).
```

## Why Phase 3 is shaped this way

```text
# The worker writes ONLY its own forked Body WM. wm-*.sh already route to the
# Body WM when BODY_WM_PATH is injected (Phase 1A); worker_execute.worker_wm_path
# is the matching CLI resolver. Do NOT touch the agent-wide WM.
```

## Why Phase 3.4 is shaped this way

```text
# unit (after an autocompact resume, after a wait over ~30 min). A scoped CALL, never a
# worker-local status read (guard-2676). g-369-369: a taker worked 4h+ past the original holder's
# completion, then closed on top of that record.
```

## Why Phase 3.5 is shaped this way

```text
# Phase 3.5 — SPARK CAPTURE (g-306-176). The one learning act a worker performs.
# The reducer's learning handlers need the EXECUTING session's experience, which
# the reducer never had. This step is the hand-off: the worker RECORDS the
# observation; the reducer RUNS the handlers over it at generalize-down.
#
# Apply the SAME judgment aspirations-spark Phase 6.5 applies — a reusable
# reasoning pattern, a safety lesson, an operational gotcha, a capability gap.
# A routine goal with no new insight captures NOTHING; an empty slot is the
# correct output of an unremarkable work unit, not a failure.
#
# No capture lane creates the rb/guardrail/tree artifact: "here" means Phases
# 3.5-3.66, which RECORD. A worker that encodes is an Nth reducer, which is the
# invariant the convergence forbids. A write the goal's own verification.outcomes
# NAMES is not a capture; it is the goal's deliverable (Phase 2.9; worker-role-gate.md,
# g-115-5582).
# sq_trigger is the ROUTING KEY on the reducer side, not decoration. Two values
# matter most:
#   "sq-013" — this observation is WORK someone must own (a defect, a follow-up,
#              a capability gap, a dependency): the Case-B relay of the filing
#              ruling below. The reducer's Worker Spark Replay runs the sq-013
#              work-discovery handler over sq-013 relays and FILES the goal
#              (dedup first). Shape the observation as a filing, not a musing:
#              what is wrong / needed, where (path:line, script, store), the
#              evidence you measured, and a one-line suggested title.
#   null / another sq — a lesson (how to work, a gotcha, a pattern): the
#              learning handlers encode it; no goal is filed from it.
# A finding that is BOTH a lesson and work gets TWO entries with the two
# triggers; the reducer routes each. One entry cannot carry both.
# goal_id is REQUIRED: body-merge unions array slots by CONTENT HASH, so two
# identical observations would collapse into one and the second goal's learning
# would vanish. The write routes to the Body WM via BODY_WM_PATH, never agent-wide.
```

## Why Phase 3.6 is shaped this way

```text
# Phase 3.6 — EXPERIENCE CAPTURE (g-306-199). Sibling of 3.5: a spark is a
# reusable LESSON; this is the execution NARRATIVE the reducer encodes an
# experience .md from.
#
# UNLIKE 3.5, THIS IS NOT CONDITIONAL: write an exp_capture entry for EVERY
# executed goal, routine ones included. Capturing only interesting units would
# bias the archive toward drama and lose the baseline it is measured against.
#
# You MAY also write the experience .md for THIS goal: experience-add.sh takes
# a worker write SCOPED to a goal this Body holds, rc=3 otherwise (g-306-418;
# partition in digest 4.25). Tree/rb/guardrail/journal stay reducer-only. OFF
# the claim-holding box it returns no_claim and relays the record to the holder.
# verbatim_anchors matters most: exact strings die with the session that saw
# them. goal_id is REQUIRED for the same content-hash reason as 3.5.
```

## Why Phase 3.65 is shaped this way

```text
# Phase 3.65 — HYPOTHESIS-EVIDENCE CAPTURE (g-306-200). Third capture lane, and
# the one with the narrowest trigger.
#
# CONDITIONAL, like 3.5 and unlike 3.6. Write an entry ONLY when execution
# surfaced evidence bearing on a hypothesis that ALREADY EXISTS in
# world/pipeline.jsonl — a prediction this unit confirmed, contradicted, or
# sharpened. Most units surface none; an empty lane is the correct output of a
# unit that touched no hypothesis, and inventing one to fill the slot is worse
# than silence because it manufactures evidence the reducer will act on.
#
# This is EVIDENCE INPUT to the reducer's /review-hypotheses protocol, keyed to a
# hypothesis_id. THE WORKER DOES NOT RESOLVE, AND THAT IS THE WHOLE DESIGN:
# supplying evidence and resolving are different acts, and only the first is
# yours (a worker resolving from its own unmerged state is the Nth-reducer defect).
#
# hypothesis_id MUST name a real pipeline.jsonl record — check before writing.
# An id that matches nothing survives the merge and reads as a broken protocol.
# goal_id is REQUIRED for the same content-hash reason as 3.5/3.6 (two units on
# the SAME hypothesis_id would otherwise collapse into one entry).
# suggested_resolution is a READ, not a verdict: if it is ever applied as-is, this
# lane has become a second resolver.
```

## Why Phase 3.66 is shaped this way

```text
# Phase 3.66 — ENCODING CAPTURE (g-306-202). Fourth and last capture lane, and
# the hardest to tell apart from 3.5 — so lead with the discriminator rather than
# the rationale. The axis is learning-routing.md's, not a stylistic one:
#   3.5  spark_capture     = a LESSON about HOW TO WORK    -> reducer routes to rb / guardrail
#   3.66 encoding_capture  = a FACT about THE WORLD        -> reducer routes to a tree node
# "The producer's count is not the consumer's enumeration" is a spark. "InboxWatch
# counts one bucket, so agentInboxCount under-reports by 41" is an encoding. The
# same work unit routinely yields one, both, or neither.
#
# CONDITIONAL, like 3.5 and 3.65 — but do NOT expect it to be usually empty.
# (Its measured yield, and when this lane should be RETIRED instead of defended:
# core/config/rationale/worker-capture-lanes.md.)
#
# This lane never writes the tree node, and do not reach for /tree to encode your
# own findings: tree encoding is reducer-only-by-design. /tree's worker-eligible pin
# (SKILL_ELIGIBLE_DESPITE_ENCODING) covers a goal's own deliverable (content supplied
# IN THE GOAL, or a node its verification.outcomes NAME; g-115-5582), never
# encoding your own session's findings.
# goal_id is REQUIRED for the same content-hash reason as 3.5/3.6/3.65.
# `evidence` makes this worth more than an assertion: the reducer cannot
# re-measure what it never observed. `supersedes` earns this lane its keep: a
# fact that CORRECTS an encoded belief is the highest-value thing a worker can
# hand up.
# ADDING A LANE? Register it in ARRAY_SLOTS in BOTH core/scripts/wm.py AND
# mind_api/src/endpoints/wm_write.py (the daemon copy is the live one). An
# unregistered slot is silently NULLED, not refused.
# Rationale (WHY): core/config/rationale/worker-capture-lanes.md
# ---- `load_bearing` — the ONE optional field all four capture lanes share ----
# (g-306-293.) Add `"load_bearing": true` to ANY capture entry in 3.5/3.6/3.65/3.66
# when it SUPERSEDES or CONTRADICTS an existing encoded conclusion, or unblocks a
# queued decision. Omit it otherwise — the default is false and most entries are.
#
# It buys two things: a PRIORITY MERGE (capture_fast_lane.py copies flagged
# entries into the reducer WM every iteration, from ACTIVE Bodies too) and an
# EVICTION EXEMPTION (at cap, wm append FIFO-drops the oldest entry, and flagged
# entries are popped last). Unflagged captures are routinely destroyed at cap.
#
# DO NOT FLAG EVERYTHING. A cap a writer can defeat is not a cap: blanket-
# flagging restores FIFO among the flagged and kills the triage signal. No
# density target exists — a capped lane pins at 80% (the unflagged floor)
# whatever writers do (g-115-10021). A mis-flag costs priority, nothing else.
# Flag honestly even at saturation (a known, accepted cost: g-306-361).
# Rationale (WHY, measured): core/config/rationale/worker-capture-lanes.md
```

## Why Phase 3.7 is shaped this way

```text
# Phase 3.7 — CARRIER CHECK (g-306-263). The Phase 4 hand-off carries the
# worker's WM and its goal record and NOTHING ELSE: a framework edit made on a
# worker box reaches the reducer via no channel unless a carrier exists.
#
# Name the output classes this work unit actually produced and ask the table.
# `worker_execute.py carriers` lists the classes; do NOT guess a name — an
# unknown class exits 2 rather than reassuring you, because an unlisted class is
# exactly how the original defect hid.
#        goal the command printed) and leave the goal in-progress, so the work
#        is visibly unfinished rather than falsely closed on a box nobody reads.
#
# The check is a scoped CALL into the shared component, never a transcription of
# its logic (guard-2676): the table lives in worker_execute.py, and a copy of its
# contents here would drift the first time a carrier lands.
```

## Why Phase 3.8 is shaped this way

```text
# Phase 3.8 — CARRIER PUSH (g-306-264). Phase 3.7 asks whether this unit's output
# can reach the reducer; this is the step that MAKES it reach for the two classes
# git carries. Run it whenever this unit touched core/**, .claude/** or CLAUDE.md,
# or made any local commit you want the reducer to see. Harmless otherwise — it
# pushes the same HEAD the previous unit pushed.
#
# COMMIT FIRST — BUT CONSULT THE LOCK FIRST (g-115-8957). Your commit and this
# call's fetch+integrate BOTH move HEAD, voiding a co-resident Body's running
# full-suite as Phase -0.3 does (flags differ on PUSH, never MERGE); iteration-push
# guarded its own push, never the commit it orders.
# The ref carries HEAD, so uncommitted work is NOT carried — this carrier's one
# residual failure mode, and why local-git-commit keeps its own row in
# OUTPUT_CLASS_CARRIERS rather than being folded into framework-file-edit.
# Pushes HEAD to refs/workers/<agent>/<sid>, then STOPS — it never touches the
# shared branch (a per-sid ref has ONE writer, so Phase -0.3's --no-push
# rationale does not reach it). Fail-soft like every other iteration-push call —
# never branch on the rc, and never let a failed push stop the cycle.
# A worker does NOT run the consumer (worker-ref-consume.sh): merging another
# Body's framework edits into the shared tree is a reducer act.
```

## Why Phase 3.9 is shaped this way

```text
# Phase 3.9 — CLOSURE NARRATIVE (g-115-5158, g-374-495). Closure evidence is the
# `outcome_note` field. Write the narrative to a FILE under agents/<agent>/temp/ and
# make NO store write here: 4a's --narrative-file has do_verify call the SAME
# producer, closure-evidence-write.sh --stage-file (never-clobber, stale-source gate,
# signing; never a worker-local write: guard-2676 / g-306-212), and the status write
# carries the result, one rewrite where a separate note write made two. The note is
# not on the record until that close: pass the file to the verify pre-flight as
# --summary-file.
#
# AFTER 3.7/3.8 ON PURPOSE. Phase 3.7's STRANDED branch also writes outcome_note,
# and the producer never clobbers: an earlier write would make a stranding
# unrecordable.
#
#                   REFUSES the write (400 blocker_ref_required_for_blocked_status)
#                   and do_verify aborts loudly — that refusal is correct; file the
#                   blocker first, or take the release path below.
#                   superseded) and should never be executed. Terminal. It is
#                   NOT the status for "I did not finish".
#     THE PREFIX IS NOT THE STRUCTURE: the only sweep that clears this class SKIPS that prose.
#     So ALSO write a machine-evaluable predicate into verification.preconditions
#     — the ONLY field precondition-defer-recheck reads (predicate.py owns the
#     types; after_time for an elapsed window) — and make it evaluable on ANY
#     box, never only yours (guard-4306). Write it with goal-precondition-set.sh
#     (g-115-12846): update-goal replaces the whole verification object, so a
#     hand-built write drops what it did not rebuild. If the gate is not machine-checkable,
#     SAY SO in the defer text: then no sweep owns it and a reader must.
#     Rationale: core/config/rationale/worker-defer-predicate.md
#     And if Phase 3.7 returned rc 1 (STRANDED) it has ALREADY told you to leave
#     the goal in-progress with the stranding recorded: obey it and SKIP 4a.
#     that changed code, framework or knowledge — the reducer's own rule.
#     Daemon-side close gates still apply to the status write (uncommitted-work /
#     missing-artifact / residual). Pass the matching --override-* flag ONLY with
#     a real justification, exactly as the reducer would — never to get past it.
#     do_verify's terminal stdout line is body-aware: as a worker you get
#     "NEXT (worker Body): ... do NOT invoke Skill(aspirations-spark)" — your
#     spark obligation was Phase 3.5 spark_capture. If you ever see the
#     reducer's "Phase 6 spark REQUIRED" wording instead, BODY_ROLE was not in
#     your env for that call; still do not run the spark phase (4c below).
#
# 4b. HAND-OFF ROW. Append the completion row body-merge.py reads
#     (`_completed_goal_ids` -> `merged_goal_ids` -> worker_retrospective.py);
#     without it the consolidate Step -0.9 retrospective has nothing to run over.
#     Same row shape as aspirations-state-update Step 3 (goal-selector reads
#     these keys — do not rename); omit work_class when the goal record has none.
#     Only for status=completed. Routes to the Body WM (BODY_WM_PATH), never
#     agent-wide.
#
# 4c. Do NOT run spark / state-update / learning-gate / productivity-check. The
#     worker's divergent WM + the now-CLOSED goal record are the hand-off; the
#     reducer merges the WM at generalize-down and runs the encode/reflect/
#     consolidate phases over the merged result.
#
# team-state in_flight: 4a's --if-goal clear is the ONLY clear you perform. Do
# NOT add an unconditional clear (g-306-132-d): in_flight is AGENT-keyed with no
# sid, so a worker and its reducer share one row and an unconditional clear would
# blank a live reducer's row. (The stop-hook's worker_close_in_flight_clear.py
# clears after a genuine close ONLY when the row's goal carries THIS Body's
# claimed_by_sid; a hand-rolled clear here would defeat that ownership test.)
# Do NOT write the body-closing sentinel here — finishing ONE work-unit is NOT a
# genuine close (g-306-70). The sentinel is written ONLY by Phase 1's
# expired-park close. A worker that ends abruptly leaves no sentinel;
# cleanup-stale-bindings then stages its WM, so no divergence is lost.
```

## Why Phase 4a is shaped this way

```text
# A file, never an inline text: $(...) and backticks are mangled in transit (pinned
# by test_verify_summary_to_outcome_note.py). The producer is fail-open and never
# sets status or clears in_flight (g-306-132-d): the status write is Phase 4a.
```

## Why Phase 4 is shaped this way

```text
#
#     skill; never transcribe its steps (guard-1867 — inlining a sub-skill skips
#     the side effects you did not know it had). scope=own-unit runs the per-goal
#     sections for THIS goal alone and skips the cross-Body residue (streaks, and
#     the SAMPLED review of these self-graded closures), which stay reducer-side.
#     A pass means the criteria were met on THIS Body — NEVER that the code
#     landed on main (guard-4638), and an outside-world reading it rests on is a
#     timestamped observation, not a settled fact (guard-3034). Its verdict is
#     what you pass as --status below; under own-unit `aspiration_complete` is
#     REPORTED only, since closing the parent stays reducer-side.
#     transition and of all that hangs off it (guard-2523).
#     Rationale (WHY two calls): core/config/rationale/worker-verify-own-unit.md
#     --status is YOUR judgement of the unit you just executed — the same
#     caller-declared contract the reducer honours (do_verify refuses to infer it
#     from disk). Pick by what happened, and note that two of the three are
#     TERMINAL — a wrong pick here loses work, not time:
```

## Why Phase 5 is shaped this way

```text
# Phase 5 — CONTINUE (the loop edge). No driver exists: the loop re-invokes
# ITSELF. The terminal tool call of a completed work unit is Skill(worker-loop),
# which re-enters at Phase -0 (re-verifying worker identity — guard-517/guard-463
# class: role-gated re-entry) and runs the Phase 0.5 reducer-liveness poll before
# any new claim. NEVER Skill(aspirations) — that is the reducer's full-loop
# re-entry. Every CLOSE path (an EXPIRED park — the one sentinel writer — or a
# user stop) ends the turn with a Bash call after its sentinel work —
# self-continuation never overrides a close edge. A PARK (Phase 0.5 rc=1, or
```

## Why: Return Protocol

```text
See `.claude/rules/return-protocol.md` — the last action of any turn MUST be a
tool call, not a text summary. This skill is the WORKER's orchestrator, so it
re-enters ITSELF. Three terminal shapes, selected by what just happened:
**A worker has its own deadman net (g-306-239).** Without it, a worker turn that
ends on trailing TEXT is dead permanently — the Stop hook cannot reliably catch
a text-only turn-end (rb-629/guard-454) — and **a dead LOOP inside a live
PROCESS** is invisible to every process-liveness check. The net has been
witnessed resurrecting a worker; its delivery latency is owned by g-115-6629.
It does NOT cover an auth-loss stall: ScheduleWakeup cannot fire a turn when the
CLI has no valid login.
Do NOT reach for the reducer's `<<autonomous-loop-dynamic>>` sentinel — it is
both forbidden and inert here. It resolves to the AUTONOMOUS loop instructions
(guard-517/guard-463 forbid a worker entering those), and a worker box is IDLE
by design, so a resurrected turn would refuse at Phase -1.5 rather than resume.
The worker arms a NATURAL-LANGUAGE prompt instead, sanctioned by
`.claude/rules/schedule-wakeup-correctness.md`.
The directive text is NOT written out here on purpose: guard-2676 requires a
scoped CALL to `core/scripts/deadman-directive.sh`, so the delay, the opt-out
flag, and the closure-check-then-arm ordering live in exactly one place. That
component serves the WORKER only (its `--role reducer` branch is retired).
History, the witnessed resurrection, and the auth-loss retraction:
core/config/rationale/worker-deadman-net.md
| A work unit (Phase 4 done, no close condition) | **The deadman PAIR** — run `bash core/scripts/deadman-directive.sh --role worker` and emit exactly the two batched calls it prints: `ScheduleWakeup(<natural-language resurrection prompt>, 600, noop=false, reason="deadman resurrection net")` THEN `Skill(worker-loop)` as the LAST call. `Skill(worker-loop)` is still the primary re-entry (NEVER `Skill(aspirations)` — reducer-only, guard-517/guard-463; and never a bare Bash echo — no driver exists to re-invoke you). The ScheduleWakeup is a NET behind it, not a substitute. |
| **Mid-unit**, claim held, waiting on a run past the 600s Bash cap | Register the wait (`EXTERNAL_WAIT=1 bash core/scripts/interruptible-sleep.sh <s>`, `run_in_background`) and end the turn on that call: the worker-net ALLOWs it only with a live wait for THIS sid AND your claim (`gate=worker-net-awaiting-runner`); nothing registered is a text-death, still BLOCKed. The wait's exit re-invokes you: resume the unit, NOT Phase -0.3 (`iteration-push.sh` moves HEAD and voids a suite). Detail: core/config/rationale/worker-deadman-net.md |
| A **PARK** — Phase 0.5 rc=1 (reducer gone, g-306-291) or Phase 1 no eligible goal (supply gone, g-353-73), park not expired | **`ScheduleWakeup(<park-resume prompt>, 3600, noop=false, reason="park re-poll")` ALONE, as the last call, with NO `Skill(worker-loop)` after it.** No Skill: re-entering now would re-run the poll that just said "no reducer" and spin. No 600s net either — **the platform keeps ONE pending wakeup (replace-slot), so the park poll IS the net**. A park turn that forgets to arm is indistinguishable from a close. The stop-hook worker-net stands down on the parked manifest (`gate=worker-net-body-parked`), so this turn-end is ALLOWed rather than BLOCKed into a sentinel ceremony that would durably close the Body. |
| A close path — an EXPIRED park (the Phase 1 sentinel just touched) or a user stop | Bash echo stating the close reason. **Do NOT arm the net here** — the turn genuinely ends; stop-hook Phase 2B consumes the sentinel and stages the WM. A net armed by the PREVIOUS work unit fires ~600s later and is benign: the resurrection prompt, Phase -0's closure gate and the stop-hook worker-net (`gate=worker-net-body-closed`) all read the DURABLE `body_state` in the CLOSED SET (`closed-pending-merge` / `merged` / `closed-stale`) — never the `body-closing` sentinel, which every genuine close CONSUMES. Detail: core/config/rationale/worker-deadman-net.md |
```

## Cross-references

- `.claude/skills/worker-loop/SKILL.md` — the loop these notes explain
- `core/config/rationale/worker-park.md`, `worker-role-gate.md`, `worker-capture-lanes.md`,
  `worker-carrier-and-closure-evidence.md`, `worker-verify-own-unit.md`, `worker-defer-predicate.md`,
  `worker-deadman-net.md`, `worker-claim-outcome-note-read.md`, `suite-run-voided-by-loop-merge.md`
- `core/config/conventions/worker-goal-filing.md` — the filing ruling, moved there whole
- `core/config/conventions/hot-path-size-budget.md` — why this file exists
