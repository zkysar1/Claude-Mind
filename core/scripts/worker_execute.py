#!/usr/bin/env python3
"""worker_execute.py -- Phase 2A: worker-body simplified execution contract.

Mind/Body convergence (asp-306, g-306-69). A WORKER Body of a Mind runs a
SIMPLIFIED per-Body loop: select -> claim -> execute, then STOPS. It SKIPS the
reducer-only phases (verify / encode / reflect / state-update / learning-gate /
evolution / complete-review / productivity-check) -- those are the SINGLE
reducer's responsibility, applied later to all Bodies' MERGED state at
generalize-down (Phase 1C body-merge.py, run from aspirations-consolidate
Step -1). Running encode/reflect per-worker is the "N reducers = a defect"
invariant the convergence forbids.

This module is the DETERMINISTIC, TESTABLE contract the worker-loop skill
(.claude/skills/worker-loop/SKILL.md) consults:
  - WORKER_PHASES / REDUCER_ONLY_PHASES -- the phase split.
  - worker_should_run_phase(phase)      -- the phase gate (a worker runs
    select/claim/execute, skips the reducer-only phases).
  - LIFECYCLE_DISPOSITIONS              -- the SESSION-LIFECYCLE split (g-306-212):
    every session stage mapped to exactly one declared worker disposition, so a
    lifecycle asymmetry fails loudly at edit time instead of surfacing by
    surprise. See "lifecycle contract" below.
  - SKILL_LIFECYCLE_STAGE / skill_eligibility(skill) -- the SKILL bridge
    (g-115-5664): a goal record names its skill ("/replay --sharp-wave"), a
    third vocabulary that nothing mapped to the two tables above, so a worker
    could be handed a goal whose skill IS a reducer-only lifecycle stage. The
    disposition is DERIVED from LIFECYCLE_DISPOSITIONS, never restated.
  - deliverable_write_verdict(outcomes, target) -- the store-write boundary
    (g-115-5582): a write whose target the goal's own verification.outcomes NAMES
    is the goal's deliverable (Phase-3 work); any other store write is encoding and
    stays reducer-only. A FIELD test, never a judgment.
  - worker_wm_path(agent, unit_key)     -- the worker writes ONLY its own forked
    Body WM, reusing the Phase-1A reducer-aware activation signal (the forked
    body-WM-file's existence). Mirrors mind_api/src/agent_paths.py::wm_path so
    the CLI worker and the daemon agree on a Body's WM target.

Backward-compat: with one Body (the reducer), or no unit_key, worker_wm_path
collapses to the agent-wide WM -- inert until a 2nd Body forks (the same
dormant-until-2nd-body property as every Phase-1 plumbing tier). select + claim
themselves are NOT reimplemented here -- the worker-loop skill REUSES the
existing goal-selector.sh + aspirations-claim.sh (claimed_by stays the
mindKey/agent-name); this module owns only the phase split + WM target that are
NEW to the worker path.

Design SSOT: world/knowledge/tree/intelligence/ayoai-architecture/
universal-environment-abstraction/mind-engine-identity-bridge.md (Phase 2).
"""
from __future__ import annotations

import argparse
import collections
import functools
import json
import os
import posixpath
import re
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# _paths is the SSOT for the agent-dir layout constants. Importing them (rather
# than hardcoding the "agents"/"sessions"/"session" segments) makes
# worker_wm_path auto-track an AGENTS_PARENT_DIR / SESSIONS_DIRNAME rename, per
# CLAUDE.md "Agent-dir Resolution". Only PROJECT_ROOT, AGENT_NAME, and the three
# layout constants are imported -- NOT AGENT_DIR (which is None when MIND_AGENT
# is unset, e.g. under pytest), so this import is safe in every context.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from _paths import (  # noqa: E402
    PROJECT_ROOT,
    AGENT_NAME,
    AGENTS_PARENT_DIR,
    SESSIONS_DIRNAME,
    SESSION_DIRNAME,
    META_DIR,
    WORLD_DIR,
    agent_session_dir,
    agent_state_dir,
)
# : the goal-id grammar has ONE source (goal_id_patterns.py). This
# module hand-typed it in TWO places (the anchored scan here and the inline
# fullmatch in landed_commits); both now import GOAL_ID_ANCHORED_WIDE.
from goal_id_patterns import GOAL_ID_ANCHORED_WIDE, GOAL_ID_IN_TEXT_WIDE  # noqa: E402

# --------------------------- phase contract ---------------------------

# The phases a WORKER Body runs -- the simplified per-Body path (design: "a
# simplified per-Body select->claim->execute that SKIPS verify/encode/reflect").
#
# `verify-own-unit` (, owner directive 2026-09-03) is the FOURTH phase
# and the only one that is not select/claim/execute. It is the LLM verification
# of THE UNIT THIS BODY JUST EXECUTED -- its hypothesis outcome, its Q1/Q2/Q3
# escalation, and the unblocking of goals whose `blocked_by` named it. It is NOT
# the reducer's `verify` phase, which stays in REDUCER_ONLY_PHASES below as the
# RESIDUE (the reducer's own units, plus the sampled completion review that
# checks this self-grading).
#
# WHY THIS ONE MOVED AND THE OTHERS DID NOT -- the convergence invariant is
# untouched. "One Mind, one encoder" is about SHARED KNOWLEDGE: tree nodes, the
# reasoning bank, guardrails, reflection. Verification writes GOAL STATE
# (status, escalations, blocked_by clears), which is per-goal and already
# per-Body-owned -- worker-loop Phase 4a has recorded the caller-declared status
# through the shared close writer since 2026-08-16 (). So this is the
# largest per-goal reducer cost carrying the least convergence risk: the reducer
# was re-deriving the judgment from notes it did not write, for 50+ worker
# closures a day. Encoding, reflection, state-update, evolution and the learning
# gate all REMAIN reducer-only and must not follow this one out.
WORKER_PHASES = ("select", "claim", "execute", "verify-own-unit")

# The phases a worker SKIPS -- reducer-only (encode / reflect / consolidate). The
# single reducer applies these to the MERGED state of ALL Bodies at
# generalize-down, NOT per-Body. Names match the aspirations-loop-digest phase
# labels so the worker-loop skill can gate by the same identifiers the full loop
# uses.
REDUCER_ONLY_PHASES = frozenset({
    # "verify" here is Phase 5 as an LLM PHASE -- /aspirations-verify's hypothesis
    # outcomes, Q1/Q2/Q3 escalation, streak tracking, dependent-goal unblocking.
    # It is NOT the mechanical status write. Since 2026-08-16 a worker records the
    # status IT judged for the unit it just executed by a scoped call to the shared
    # close writer (worker-loop Phase 4a -> `iteration-close.sh --phase verify`,
    # i.e. do_verify: status/completed_date/outcome_class, complete-by for
    # recurring, board post, goal-scoped in_flight clear). Measured before that
    # change (alpha reducer, ): 360 of 361 open claims were
    # finished work left at in-progress "for the reducer", and no reducer lane
    # ever flipped one -- worker_retrospective.py has no close lane and
    # body-merge.py only names ids. Capturing the caller-declared outcome is
    # part of executing; running the LLM verify phase is the phase. Do not read
    # Phase 4a as a violation of this entry.
    #
    # SPLIT 2026-09-03 (): the per-unit half of this phase moved to the
    # worker as `verify-own-unit` (see WORKER_PHASES). What REMAINS here is the
    # RESIDUE, and it is genuinely reducer-only:
    #   - verification of units the REDUCER itself executed;
    #   - the SAMPLED completion review over worker-verified closures, which is
    #     the check on self-grading -- a Body cannot be the sole grader of its
    #     own work, so the sampling stays with the other Body by construction;
    #   - any cross-unit judgment that needs MERGED state (streak tracking
    #     across Bodies), which by definition only exists after generalize-down.
    # A worker asking `should-run-phase verify` still gets False, and that is
    # correct: it runs `verify-own-unit`, a different phase with a narrower
    # scope. Do not "simplify" by making a worker run `verify` -- the scope
    # difference IS the safety property (guard-4638: a worker closing a goal
    # does not mean its code landed on main, so verify-own-unit must never
    # claim landing).
    "verify",             # Phase 5   -- outcome verification (LLM phase, reducer residue)
    # A worker does NOT run the spark PHASE -- it creates no rb/guardrail/tree
    # artifact (that would make it an Nth reducer). It DOES record raw spark
    # observations into the `spark_capture` WM slot during execute
    # (worker-loop Phase 3.5, ); the reducer replays them through the
    # real handlers at aspirations-spark Phase 6.5 after generalize-down.
    # Capturing an observation is part of executing; running the handlers is
    # the phase. Do not read Phase 3.5 as a violation of this entry.
    "spark",              # Phase 6   -- immediate learning / encoding
    "complete-review",    # Phase 7   -- aspiration completion review
    "state-update",       # Phase 8   -- tree encoding / journal / state
    "evolution",          # Phase 9   -- strategy evolution
    "learning-gate",      # Phase 9.5 -- reflection / learning audit
    "productivity-check",  # Phase 12  -- productivity gate
})


def worker_should_run_phase(phase: str) -> bool:
    """True iff a worker Body runs `phase` itself.

    A worker runs EXACTLY its three simplified phases (select/claim/execute) and
    skips every reducer-only phase. Any phase outside WORKER_PHASES -- including
    the reducer-only set AND any unrecognised phase -- returns False
    (conservative: a worker never runs a phase not explicitly granted to it).
    """
    return phase in WORKER_PHASES


# --------------------------- lifecycle contract () ---------------------------
#
# WHY THIS TABLE EXISTS
# The phase split above has an SSOT. The session LIFECYCLE did not, and every
# lifecycle asymmetry found so far was discovered BY SURPRISE, each by a
# different route: prime never runs for workers (, user question
# 2026-08-04); the per-body heartbeat cannot write on an IDLE worker box
# (, suite red + live claim-pop trace); compact restore rejected
# body-keyed checkpoints (, live autocompact close). One defect class:
# a reducer lifecycle stage with NO DECLARED worker disposition.
#
# THE NO-TRANSCRIPTION RULE (the contract this table enforces)
# A worker capability is a scoped CALL into the shared component -- a mode or
# flag INSIDE that component -- NEVER a transcription of its steps into
# worker-loop text. A transcription is a second copy that drifts silently when
# the component evolves, and nothing fails when it does. So `scoped-call` names
# the EXISTING component plus the mode; it never names a reimplementation.
# The loop COUNT stays two by measured necessity (wf_ea3e054b, 50:1 unification
# cost). This contract is what keeps the CODE count at one per capability.
#
# WHAT THIS TABLE CANNOT DO -- read this before trusting a green check.
# The completeness check asserts the TABLE covers CANONICAL_LIFECYCLE_STAGES.
# Both live in THIS file, so it cannot detect a stage that exists in the reducer
# loop but was never added to the canonical list. That residual gap is real and
# is named here rather than papered over (guard-2582: a static checker's silence
# about your file is not coverage until you confirm the file is in its
# population). What DOES have teeth is PHASE_LIFECYCLE_STAGE below: it couples
# the table to WORKER_PHASES / REDUCER_ONLY_PHASES, which are themselves
# consumed by the live gate -- so adding a PHASE without declaring its lifecycle
# stage fails at import, not at 3am.

SHARED_COMPONENT = "shared-component"
SCOPED_CALL = "scoped-call"
WORKER_ONLY = "worker-only"
REDUCER_ONLY_BY_DESIGN = "reducer-only-by-design"

DISPOSITION_KINDS = frozenset({
    SHARED_COMPONENT, SCOPED_CALL, WORKER_ONLY, REDUCER_ONLY_BY_DESIGN,
})

_GOAL_ID_RE = GOAL_ID_ANCHORED_WIDE  # : ONE source (goal_id_patterns.py)


# DELIBERATELY namedtuple, NOT @dataclass. This module is loaded by
# `importlib.util.spec_from_file_location` + `exec_module` in the test tree
# (test_worker_execute.py's `_load`), which does NOT register the module in
# sys.modules. Under `from __future__ import annotations` every annotation is a
# string, and dataclasses resolves those via `sys.modules[cls.__module__]` to
# detect ClassVar/InitVar -- which is None under that loader, so `@dataclass`
# raises AttributeError at IMPORT and takes the whole file's collection with it.
# Measured while building this table: it broke test_worker_execute.py, a suite
# this change never touched. namedtuple needs no annotation machinery, and gives
# frozen + __eq__ + __repr__ for free.
_LifecycleFields = collections.namedtuple(
    "_LifecycleFields", "kind target why mode pending_goal")


class LifecycleDisposition(_LifecycleFields):
    """One declared worker disposition for one session-lifecycle stage.

    Fields:
      kind          one of DISPOSITION_KINDS
      target        component name (shared-component/scoped-call) or the anchor
      why           why THIS disposition and not another
      mode          REQUIRED iff kind == scoped-call; forbidden otherwise
      pending_goal  set when the disposition is DECLARED but NOT YET BUILT

    A GAP is UNREPRESENTABLE: every field is validated at construction, so a row
    with an unknown kind, an empty target, an empty rationale, or a scoped-call
    missing its mode raises ValueError when the module is imported. There is no
    sentinel for "undeclared" -- the only way to have no disposition is to have
    no row, which the completeness check refuses separately.

    `pending_goal` exists so the table can state the contract without asserting,
    in the indicative, that the code already honours it. An aspirational row
    written as a fact is worse than no row: it reads as evidence to everyone
    downstream and nothing ever re-checks it.
    """

    __slots__ = ()

    def __new__(cls, kind, target, why, mode=None, pending_goal=None):
        if kind not in DISPOSITION_KINDS:
            raise ValueError(
                f"unknown disposition kind {kind!r}; "
                f"must be one of {sorted(DISPOSITION_KINDS)}")
        if not (target or "").strip():
            raise ValueError(f"{kind}: target must be non-empty")
        if not (why or "").strip():
            raise ValueError(f"{kind}({target}): why must be non-empty")
        if kind == SCOPED_CALL and not (mode or "").strip():
            raise ValueError(
                f"scoped-call({target}): mode is REQUIRED -- a scoped call must "
                f"name the mode/flag INSIDE the shared component, else it is "
                f"indistinguishable from a transcription")
        if kind != SCOPED_CALL and mode is not None:
            raise ValueError(
                f"{kind}({target}): mode is meaningful only for scoped-call")
        # pending_goal was the ONE unvalidated field until fresh-eyes on this
        # goal's own diff (F-001) — it accepted 12345 and a list while the
        # docstring above claimed every field was validated. It is the field
        # whose entire purpose is honesty about what has NOT shipped, so an
        # unvalidated one is the worst of the five: junk here reads downstream
        # as a real tracker. Shape-check only; whether the goal EXISTS is not
        # checkable here (no store access at import).
        if pending_goal is not None:
            if not isinstance(pending_goal, str) or not _GOAL_ID_RE.match(pending_goal):
                raise ValueError(
                    f"{kind}({target}): pending_goal must be None or a goal id "
                    f"like 'g-306-211', got {pending_goal!r}")
        return super().__new__(cls, kind, target, why, mode, pending_goal)


# The canonical session-lifecycle stage list. Hand-maintained -- see "WHAT THIS
# TABLE CANNOT DO" above. `reducer-iteration` is the one stage not spelled out
# in the  filing: it is where the per-iteration reducer phases
# (verify / complete-review / state-update / evolution / learning-gate) live, and
# it is present so PHASE_LIFECYCLE_STAGE below can map EVERY phase to a stage
# rather than leaving five phases uncovered.
CANONICAL_LIFECYCLE_STAGES = (
    "prime",
    "boot-continuity",
    "select",
    "claim",
    "execute",
    "goal-deliverable-write",
    "spark-capture",
    "verify-own-unit",
    "heartbeat-liveness",
    "compact-checkpoint",
    "compact-restore",
    "stop-hook-gates",
    "close-staging",
    "user-stop",
    "park-resume",
    "consolidate-merge",
    "replay",
    "reducer-iteration",
    "productivity-stop",
)

LIFECYCLE_DISPOSITIONS = {
    "prime": LifecycleDisposition(
        kind=SCOPED_CALL, target="prime",
        mode="light, TWO TIERS: identity (Self + Program) once per worker session behind "
             "the light-prime-done sentinel; recency (rb --recent + guardrail index) on "
             "EVERY re-entry, ahead of that sentinel",
        why="A worker reasons with the same identity and rails as its reducer, so it needs "
            "prime's INPUT side; it must not run prime's reducer-side state writes. The "
            "per-unit recency tier exists because a session-scoped prime alone leaves every "
            "unit after the first on entry-time rails -- measured at ~18.5h on a fleet box "
            "2026-08-16, against a user directive (g-306-211 addendum) whose rationale is "
            "unit gaps of 15-92 min. Landed by g-306-298; worker-loop/SKILL.md Phase -0.5 "
            "is the implementation."),
    "boot-continuity": LifecycleDisposition(
        kind=WORKER_ONLY, target="worker-loop Phase -0 body-identity re-verify",
        why="/boot is the reducer's session entry and touches running-session-id and "
            "persona state, which a worker must never claim. The worker's continuity is "
            "its own re-entry check: Phase -0 re-verifies the forked body-WM signal on "
            "every pass (guard-517/guard-463 role-gated re-entry)."),
    "select": LifecycleDisposition(
        kind=SHARED_COMPONENT, target="goal-selector.sh",
        why="A worker selects exactly like the reducer -- same scorer, same candidate set. "
            "There is no worker-specific selection logic and there must not be one."),
    "claim": LifecycleDisposition(
        kind=SHARED_COMPONENT, target="aspirations-claim.sh",
        why="claimed_by stays the mindKey/agent-name, so the claim contract is identical. "
            "claimed_by_sid (stamped by aspirations-claim.sh, g-115-3176) is what "
            "distinguishes the Bodies, and it is written by the shared script, not by a "
            "worker-side variant."),
    "execute": LifecycleDisposition(
        kind=SCOPED_CALL, target="aspirations-execute", mode="Phases 3.9-4.5 only",
        why="The worker DOES the work through the existing execute protocol, entered via "
            "load-execute-protocol.sh. The phase window is the scope; the protocol text is "
            "not copied into the worker loop."),
    "goal-deliverable-write": LifecycleDisposition(
        kind=WORKER_ONLY, target="worker_execute.py deliverable-write (worker-loop Phase 2.9)",
        why="A store write whose target the goal's OWN verification.outcomes NAMES is the "
            "goal's deliverable: Phase-3 work, performed by the worker. Every other store "
            "write is encoding and stays reducer-only (spark-capture, state-update). The "
            "discriminator is a FIELD test (deliverable_write_verdict), never the judgment "
            "'learning about the work, or the work itself': two Bodies of one agent split on "
            "that opposite ways 21h apart and both closed green, which left a verification "
            "outcome unsatisfiable by a worker with nothing failing (g-115-5582). Undeclared "
            "and unreadable both stay reducer-only, so the failure mode is a worker declining "
            "a write that arguably was its deliverable, which the reducer recovers, never a "
            "worker writing a store nobody scoped it to touch. Scope: a goal's DECLARED writes "
            "to .md store files. Governed JSONL stores and hypothesis resolution stay "
            "reducer-only whatever the outcomes say; naming a file only to read it still "
            "declares it; and this is no general concurrency permission for tree writes "
            "(unsettled). g-306-199's exp_capture is the other half of the boundary: a worker "
            "RECORDS learning about the work unit, the reducer writes it."),
    "spark-capture": LifecycleDisposition(
        kind=WORKER_ONLY, target="spark_capture WM slot (worker-loop Phase 3.5)",
        why="Only the executing Body holds the in-context experience the spark handlers "
            "need, so the observation cannot be reconstructed later -- but a worker that "
            "CREATES an rb/guardrail/tree artifact is an Nth reducer. Capture is therefore "
            "worker-only and the handlers stay reducer-only; the reducer replays the slot "
            "through aspirations-spark Phase 6.5 after generalize-down (g-306-176)."),
    "heartbeat-liveness": LifecycleDisposition(
        kind=WORKER_ONLY, target="worker_reducer_liveness.py (worker-loop Phase 0.5)",
        why="Inverted from the reducer's: heartbeat-tick.sh writes the agent-wide "
            "runner-heartbeat + team-state last_active, which a worker must not touch. The "
            "worker instead POLLS its reducer and winds down when it is gone. NEVER-PROMOTE "
            "-- no poll result yields 'become the reducer' (g-306-125/g-306-208)."),
    "compact-checkpoint": LifecycleDisposition(
        kind=SHARED_COMPONENT, target="precompact-checkpoint.py",
        why="Same writer for both roles; the per-Body split lives INSIDE the component, at "
            "_paths.body_state_path, which routes to sessions/<sid>/ when the forked "
            "body-WM exists and falls back to session/ otherwise (g-306-136). A worker-side "
            "copy of the checkpoint logic is exactly what the no-transcription rule forbids."),
    "compact-restore": LifecycleDisposition(
        kind=SHARED_COMPONENT, target="compact-restore-slots.py",
        why="Reader twin of the writer above, through the same body_state_path rail. The "
            "g-306-174 surprise was a reader that rejected body-keyed checkpoints its "
            "writer produced -- a writer/reader asymmetry inside ONE stage, which is why "
            "checkpoint and restore are declared as separate rows rather than one."),
    "stop-hook-gates": LifecycleDisposition(
        kind=SHARED_COMPONENT, target="stop-hook.sh (Gate 0 + the per-Body branch above it)",
        why="One hook serves both roles and self-routes, so the per-Body split lives INSIDE "
            "the component exactly as compact-checkpoint's does. What makes this stage a trap "
            "is that Gate 0 is runner-KEYED: it answers 'is this the reducer?', and a worker "
            "is a no-runner box BY DEFINITION -- so anything nested inside Gate 0's branches "
            "is unreachable for the very role it was written for. That is why the per-Body "
            "branch must sit ABOVE Gate 0's early exits, not inside one. It sat inside the "
            "sid-mismatch branch until g-306-214, so a cross-box worker with no local "
            "running-session-id got NEITHER the resurrection net nor the close producer; the "
            "measured soak-#2 trace is in stop-hook.sh's branch comment, kept there rather "
            "than restated here. A worker-side stop hook is what no-transcription forbids."),
    "close-staging": LifecycleDisposition(
        kind=WORKER_ONLY, target="body-closing sentinel + stop-hook Phase 2B staging",
        why="The reducer closes through /stop and aspirations-graceful-stop. A worker has no "
            "stop obligations to discharge -- it stages its divergent WM for the reducer and "
            "stops. The sentinel is written ONLY on a genuine close (SELECT found no work, or "
            "reducer-liveness wind-down), never at end of a work unit (g-306-70)."),
    "user-stop": LifecycleDisposition(
        kind=SCOPED_CALL, target="aspirations-graceful-stop D6.5 / D6.62 / D6.65 / D6.7, "
                                 "encode-session --relay, the stop-hook genuine close",
        mode="the BOX- and SID-scoped half only: body-claims-release (this SID's claims and "
             "team-state rows), encode-session --relay (WM capture lanes only), "
             "session-summary-write --sid, iteration-commit --session-sid, iteration-push "
             "--push-worker-ref (never the shared branch), owncloud-flush, telemetry close -- "
             "then one last call that LANDS the session (session-binding-write: this SID's own "
             "binding, mode reader or assistant) and CLOSES via body-closing "
             "(core/config/rationale/worker-stop-close.md). "
             "NEVER D1/D2/D3/D6/D7, which write agent-wide state (agent-state, agent-mode, "
             "stop-loop, session/stop-requested, running-session-id) the reducer owns and may be "
             "holding on another machine; NEVER D4, which is consolidate-merge below.",
        why="A user /stop on a worker box is a real lifecycle stage and was undeclared here, which "
            "is why its asymmetry surfaced as a measurement rather than at import (g-306-477). The "
            "split is not 'a worker has no stop obligations' -- it has the SID-scoped ones and had "
            "been running only two of five. D6.65's stranding case is strictly WORSE on a worker: "
            "a stopped Body has no later iteration to flush its commits, measured 2026-09-10 on "
            "a fleet box (SID a30b1a3e) where the stop left agent store churn uncommitted and unpushed "
            "until a user-invoked /encode-session shipped it."),
    "park-resume": LifecycleDisposition(
        kind=WORKER_ONLY, target="body-manifest.py park / resume / park-due / park-expired / rejoin-wait",
        why="The reducer has no parked state at all -- it stops or it runs. A worker parks to stay "
            "RESUMABLE while its reducer or its work supply is gone. A user /stop no longer parks: "
            "a stopped SID can never resume, so it closes (core/config/rationale/worker-stop-close.md). "
            "Parking is deliberately NOT a close and deliberately does NOT stage the Body's WM "
            "(park_body's docstring): a Body that intends to resume must not be queued for merge, "
            "or it loses every turn of divergence after the reducer marks it merged. What park "
            "buys over leaving the Body 'active' is a park clock and an EXPIRY path that runs the "
            "ordinary genuine close -- so the learning payload gets a terminal staging guarantee "
            "it otherwise never has."),
    "consolidate-merge": LifecycleDisposition(
        kind=REDUCER_ONLY_BY_DESIGN, target="aspirations-consolidate Step -1 (body-merge.py)",
        why="Generalize-down is the definition of the reducer role: one Body merges ALL "
            "Bodies' divergent state. A worker running it would be a second reducer, which is "
            "the invariant the whole convergence forbids."),
    "replay": LifecycleDisposition(
        kind=REDUCER_ONLY_BY_DESIGN, target="Worker Spark Replay block (aspirations-spark Phase 6.5)",
        why="Replay is the CONSUMING half of spark-capture and runs after body-merge, so it "
            "requires merged state that only the reducer holds. It reuses the existing Phase "
            "6.5 handlers rather than a worker-side encoder -- the capture/replay split is "
            "the no-transcription rule applied to learning."),
    "verify-own-unit": LifecycleDisposition(
        kind=SCOPED_CALL,
        # WIRED 2026-09-03 ( part1b). worker-loop Phase 4a now invokes
        # /aspirations-verify with scope="own-unit" for the goal this Body just
        # executed, immediately BEFORE the mechanical close. Both halves this row
        # depended on are in place: part1a added the `scope` input to the verify
        # skill (without it, a worker invoking an UNSCOPED verify would have run
        # the cross-Body residue -- the Nth-reducer defect), and part2 added the
        # reducer-side sampled audit (worker-closure-audit.py) that is the outside
        # reader self-grading would otherwise remove.
        #
        # `pending_goal` was carried here from part1a until that invocation
        # landed, and is deliberately gone now: this row asserts what the loop
        # does, and it is true. The marker mechanism stays available for the next
        # declared-but-unbuilt row (see the LifecycleDisposition docstring).
        target="aspirations-verify",
        mode="own-unit only: the hypothesis outcome, Q1/Q2/Q3 escalation and "
             "blocked_by-clears for the ONE goal this Body just executed "
             "(worker-loop Phase 4a, before the mechanical close). Cross-Body "
             "streaks and the sampled review of these closures stay reducer-side.",
        why="A worker verifies the ONE unit it executed and nothing else: that unit's "
            "hypothesis outcome, its Q1/Q2/Q3 escalation, and the unblocking of goals "
            "whose blocked_by named it. SCOPED_CALL and not WORKER_ONLY is the whole "
            "design -- per guard-1867 the worker INVOKES the existing verify skill "
            "rather than transcribing its steps into worker-loop, so there is one "
            "implementation and it cannot drift. The reducer keeps the residue "
            "(its own units, cross-Body streaks, and the SAMPLED review of these "
            "self-graded closures) under reducer-iteration below. Two rails bound "
            "what this may assert: guard-4638 -- closing is not landing, so it must "
            "never claim the code reached main; and guard-3034 -- an outside-world "
            "reading (PR mergeable, CI green, a live endpoint) is a TIMESTAMPED "
            "observation, not a settled fact, so it is recorded with its instant "
            "and the reducer re-reads it rather than trusting it."),
    "reducer-iteration": LifecycleDisposition(
        kind=REDUCER_ONLY_BY_DESIGN,
        target="verify (residue) / complete-review / state-update / evolution / learning-gate",
        why="The per-iteration encode+reflect block. Applied ONCE to the MERGED state of all "
            "Bodies at generalize-down, not per-Body. This stage is the lifecycle twin of "
            "REDUCER_ONLY_PHASES minus spark and productivity-check, which have their own "
            "rows because their worker dispositions differ. The STATUS FLIP of the worker's "
            "own goal is not this stage: worker-loop Phase 4a records the caller-declared "
            "outcome through the shared close writer (iteration-close.sh --phase verify, "
            "the mechanical do_verify), because a completion left at in-progress reaches no "
            "reducer lane and no selector -- see the REDUCER_ONLY_PHASES 'verify' note."),
    "productivity-stop": LifecycleDisposition(
        kind=REDUCER_ONLY_BY_DESIGN, target="productivity-stop-gate.sh",
        why="A worker's close condition is work-exhaustion or reducer-death, never a "
            "productivity score -- and productivity-stop-gate is one of the few authorized "
            "writers of stop-requested, an agent-wide singleton a worker must not touch."),
}

# Couples the lifecycle table to the PHASE table above. Every phase the live gate
# knows about MUST name the lifecycle stage it belongs to, so adding a phase
# without declaring its lifecycle disposition fails at import. This is the half of
# the contract with real teeth -- see "WHAT THIS TABLE CANNOT DO".
PHASE_LIFECYCLE_STAGE = {
    "select": "select",
    "claim": "claim",
    "execute": "execute",
    "verify-own-unit": "verify-own-unit",
    "spark": "spark-capture",
    "verify": "reducer-iteration",
    "complete-review": "reducer-iteration",
    "state-update": "reducer-iteration",
    "evolution": "reducer-iteration",
    "learning-gate": "reducer-iteration",
    "productivity-check": "productivity-stop",
}


# --------------------------- skill eligibility () ---------------------------
#
# WHY A FOURTH TABLE, AND WHY THE ORIGINATING GOAL'S PREMISE WAS WRONG.
#  was filed asserting "the disposition table already knows which
# skills are reducer-only, so the missing piece is a lookup, not a new list."
# MEASURED while implementing it: FALSE. The tables above are keyed by PHASE and
# by LIFECYCLE STAGE. A goal record's `skill` field is a THIRD vocabulary
# ("/replay --sharp-wave"), and nothing anywhere bridged it to the other two. So
# the lookup had no table to look in. This is that bridge -- and it is a bridge,
# not a second list of reducer-only things: the DISPOSITION is still read from
# LIFECYCLE_DISPOSITIONS, so flipping a stage's kind moves every skill mapped to
# it automatically and no reducer-only fact is stated twice (guard-2676).
#
# MEASURED 2026-08-10 (alpha worker Body, uname -r
# 6.8.0-136-generic). goal-selector.sh offered  "Run hippocampal replay"
# as the sanctioned top pick, with the drain-lane banner reading verbatim "This
# IS the sanctioned top pick — claim it without a deviation code." That goal
# carries skill "/replay --sharp-wave"; LIFECYCLE_DISPOSITIONS["replay"] is
# REDUCER_ONLY_BY_DESIGN; /replay's body calls guardrails-add.sh. A worker that
# followed the banner would have written guardrails derived from its own
# UNMERGED state -- the Nth-reducer defect the whole convergence forbids -- and
# nothing in the loop prompted the check. It was caught only by opening the
# skill before claiming.
#
# WHERE THIS DELIBERATELY DOES *NOT* LIVE. The obvious fix is to filter inside
# goal-selector when the caller is a worker. LIFECYCLE_DISPOSITIONS["select"]
# forbids exactly that, in as many words: "A worker selects exactly like the
# reducer -- same scorer, same candidate set. There is no worker-specific
# selection logic and there must not be one." So the scorer stays untouched and
# byte-identical for both roles, and the eligibility question is answered HERE,
# by the module that already owns the role split, and consulted by worker-loop
# Phase 1. The consulting loop walks DOWN the ranked list rather than burning a
# cycle, so a refusal costs one lookup and never a select pass.

# skill -> the lifecycle stage that skill IS. Disposition is derived, never
# restated. Keys are the bare skill token; args ("--sharp-wave") are stripped by
# normalize_skill before lookup.
SKILL_LIFECYCLE_STAGE = {
    "/replay": "replay",
    # The reducer-iteration row's own `why` calls itself "the per-iteration
    # encode+reflect block", so reflect belongs to it by that row's own words
    # even though the target string lists only the five aspirations-* phases.
    "/reflect": "reducer-iteration",
    # Encodes to FOUR stores (guardrails-add.sh, reasoning-bank-add.sh,
    # tree-update.sh, meta-set.sh -- measured by grep, not inferred). It is the
    # heaviest encoder reachable from a goal's skill field.
    "/review-hypotheses": "reducer-iteration",
    "/aspirations-verify": "reducer-iteration",
    "/aspirations-complete-review": "reducer-iteration",
    "/aspirations-state-update": "reducer-iteration",
    "/aspirations-evolve": "reducer-iteration",
    "/aspirations-learning-gate": "reducer-iteration",
    "/aspirations-consolidate": "consolidate-merge",
    # Added 2026-08-11 (alpha, uname -r 6.8.0-137-generic) by
    # the route this table documents: a worker met the fail-open, judged it by
    # hand, and wrote the answer down so the next one does not have to.
    #  ("drain 15 accumulated temp/ working docs ... + purge 7 stale
    # ephemera") was offered at rank 2 of 960 carrying starvation_boost 4.00,
    # skill field EMPTY -- so skill_eligibility returned the "maps to no
    # lifecycle stage" green and proved nothing. The skill is named only in the
    # goal DESCRIPTION ("Invoke /drain-temp"), which no bridge reads.
    # Its own front matter settles it: it "encodes its reusable value into the
    # right store (knowledge tree / reasoning bank / guardrails / experience)",
    # i.e. three of the four stores /review-hypotheses is refused for, and it is
    # invoked from aspirations-precheck -- a phase workers skip outright. The
    # material it encodes is the Body's OWN accumulated working notes, which is
    # the unmerged-state half of the Nth-reducer defect rather than the
    # /tree-style "content supplied in the goal" carve-out below.
    "/drain-temp": "reducer-iteration",
}

# ── DO NOT POPULATE A GOAL'S `skill` FIELD JUST TO WIN THIS FENCE () ──
#
# The remedy this table advertises -- "add the skill to SKILL_LIFECYCLE_STAGE" --
# is safe ONLY for a goal that ALREADY carries the right skill. The tempting next
# step, for the 919-of-938 goals that carry NONE, is to fill the field in so the
# bridge can finally answer. That is NOT a metadata edit and it is not free:
#
#   `skill` IS THE EXECUTOR'S DISPATCH KEY, not an inert tag.
#   .claude/skills/aspirations-execute/SKILL.md: `result = invoke goal.skill
#   with goal.args`. The "Misroute guard" 27 lines above it SETS goal.skill
#   precisely to redirect dispatch, which is independent corroboration.
#
# So stamping a skill onto a skill-less goal changes WHAT THAT GOAL RUNS. On the
#  recurring cognitive goals this was proposed for, the cadences are 2.67h
# / 40.5h / 48h, and the nearest skills are all WIDER than the goal: 
# ("Generate hypotheses from recent work") names the sq-009 formation protocol,
# but /aspirations-spark documents no sq-009-only entry point, so the stamp would
# run the ENTIRE spark phase every 2.67h to buy a refusal. That is guard-4618 in
# its purest form -- a change that makes the detector go green by altering the
# thing being detected -- and it is strictly worse than the miss it fixes.
#
# Measured 2026-08-24 (alpha worker Body) while executing ,
# which PROPOSED exactly this. Also measured there: of 's five skill-less
# recurring goals only THREE are reducer-only at all ( archival sweep and
#  shared-storage domain refresh are legitimate worker work), and
# `intended_agent`
# cannot substitute -- its values are agent NAMES and goal-schemas.md calls it
# advisory, "without restricting access".
#
# The real fix is a goal-level marker with NO dispatch semantics, owned by
# . Route skill-less reducer-only goals there; do not stamp `skill`.

# THE PINNED NEGATIVES, and they are the load-bearing half of this table
# (guard-2860: "the test proving the carve-out works cannot fail in the
# dangerous direction; the load-bearing ones are the exclusions").
#
# The tempting rule is "a skill that calls an encoding script is reducer-only".
# That rule is WRONG and would strand real worker work. Both rows below call
# encoding scripts or sit near the reducer's vocabulary, and both are legitimate
# worker work:
#
#   /tree                     calls tree-update.sh, and a worker uses it for
#                             GOAL-DIRECTED artifact creation from content
#                             supplied in the goal. Measured the same session:
#                              encoded a principal directive carried
#                             in full in the goal record. The forbidden thing is
#                             LOOP-PHASE encoding over the Body's OWN unmerged
#                             experience -- a different act that happens to share
#                             a script.
#   /agent-completion-report  zero encoding calls, user-invocable: true,
#                             minimum_mode: reader. The reducer-only phase is
#                             complete-review, whose skill is
#                             /aspirations-complete-review -- a DIFFERENT skill.
#                             Refusing this one on name-similarity is the exact
#                             sloppiness this set exists to prevent.
#
# Membership here is asserted DISJOINT from SKILL_LIFECYCLE_STAGE at import, so
# a future edit cannot quietly add a skill to both and have the refusal silently
# win. Prose would not have survived that edit; this does.
SKILL_ELIGIBLE_DESPITE_ENCODING = frozenset({
    "/tree",
    "/agent-completion-report",
})

_SkillEligibilityFields = collections.namedtuple(
    "_SkillEligibilityFields",
    "eligible skill stage disposition reason undetermined",
    defaults=(False,))
#
# `undetermined` () is the DISCRIMINATOR, and it is separate from
# `eligible` on purpose. The two branches below that CANNOT ANSWER the
# question -- a skill-less goal, and a named skill the table does not map --
# both returned `eligible=True` with the refusal written only into `reason`,
# so every consumer that read the verdict rather than the prose saw a PASS.
# The CLI printed the literal word "eligible" for them; worker-loop Phase 1
# read that word. A decline that renders as a permit is the guard-1760 class
# ("a checker must not report what it declined to look at as a pass").
#
# WHY THE EXIT CODE DOES NOT MOVE, stated so the next reader does not
# "finish" this by making it non-zero: rc is the FAIL-OPEN axis. 919 of 938
# live candidates carry no skill, so a non-zero rc on the can't-judge branch
# converts "I have no key for this" into a REFUSAL for ~98% of the queue and
# strands the worker role outright -- the exact failure skill_eligibility.__doc__
# forbids. rc stays 0/1 (fail-open); the VERDICT WORD carries the third state.
# Discrimination and fail-direction are different axes and must not be fused.


def _known_skill_names() -> "tuple[str, ...]":
    """Every skill name this module can recognise, LONGEST FIRST.

    Longest-first is defensive rather than load-bearing: the recovery regex
    already anchors on a literal "/" before the name, so a name that is only a
    trailing SUBSTRING of another (".../aspirations-complete-review" vs a
    hypothetical "/review") cannot match. Ordering keeps that true if someone
    later relaxes the anchor.
    """
    names = set(SKILL_LIFECYCLE_STAGE) | set(SKILL_ELIGIBLE_DESPITE_ENCODING)
    return tuple(sorted(names, key=len, reverse=True))


def _recover_msys_mangled_skill(raw: "str | None") -> "str | None":
    """Recover a skill token MSYS/Git-Bash rewrote before python ever saw it.

    Git-Bash rewrites ANY argv beginning with "/" into a Windows path rooted at
    the Git prefix, so worker-loop Phase 1's own documented invocation --
    `skill-eligible /reflect` -- arrives as "C:/Program Files/Git/reflect". The
    rewrite embeds a SPACE, so normalize_skill's whitespace split sees
    "C:/Program", which maps to no lifecycle stage and returns the deliberate
    fail-open GREEN. The role-safety gate is therefore inverted to PERMISSIVE
    for all ten reducer-only skills on that platform -- a DEFEATED check that
    reads as a pass rather than as an error, which is why it survived so long
    (g-115-8758, measured on desktop-host; a Linux box never sees it).

    Recovery is by POSITIVE LIST, never by heuristic path-stripping: a value is
    recovered ONLY when a KNOWN skill name appears as a whole trailing path
    segment. Anything naming no known skill is returned unrecovered, so this can
    never invent a skill and the fail-open default is untouched for everything
    it does not recognise. The residual is that a genuine path argument ending
    in a known skill name recovers to that skill -- which fails toward REFUSING
    a worker, the recoverable direction, and `skill-eligible` takes a skill
    field rather than a path in the first place.
    """
    text = str(raw or "").replace("\\", "/")
    for known in _known_skill_names():
        if re.search(r"/" + re.escape(known[1:]) + r"(?=\s|$)", text):
            return known
    return None


def normalize_skill(skill: "str | None") -> "str | None":
    """The bare skill token from a goal's `skill` field, or None.

    Goal records carry the invocation, not the name: "/replay --sharp-wave",
    "/review-hypotheses --resolve". Lookup is on the first whitespace-delimited
    token. A leading slash is added when absent so "replay" and "/replay" agree
    -- goal records have been observed carrying both shapes, and a bridge that
    matched only one would refuse half the population it was written for.
    """
    parts = str(skill or "").split()
    if not parts:
        return None
    token = parts[0]
    if token.startswith("/"):
        return token
    # The token lost its leading slash. That is EITHER a goal record carrying
    # the bare name ("replay"), OR an MSYS argv rewrite that replaced the slash
    # with a Windows path prefix. Try the rewrite first: it is the only one of
    # the two that can silently DEFEAT the gate rather than merely miss a
    # lookup ().
    recovered = _recover_msys_mangled_skill(skill)
    return recovered if recovered else "/" + token


def skill_eligibility(skill: "str | None") -> _SkillEligibilityFields:
    """Whether a WORKER Body may claim a goal carrying `skill`.

    UNKNOWN SKILLS ARE ELIGIBLE, and the fail direction is deliberate. 919 of
    938 live candidates carry no skill at all (measured 2026-08-10), so a
    fail-closed default would refuse a worker essentially everything and strand
    the role outright. The refusal set is therefore a POSITIVE list whose
    cardinality is a property of THIS CODE and not of whatever happens to be in
    the queue (guard-2860's test, applied in its tightening mirror).

    The residual risk that leaves is real and is named rather than papered over:
    a reducer-only skill nobody added to the bridge reads as eligible. That is
    exactly the status quo this change improves on -- it is not made worse by
    the default -- and it is why worker-loop Phase 1 still instructs a human-eyes
    check rather than treating a green here as proof.
    """
    norm = normalize_skill(skill)
    if norm is None:
        return _SkillEligibilityFields(
            True, None, None, None,
            "NOT EVALUATED -- the goal names no skill, and this bridge is "
            "SKILL-keyed, so it CANNOT ANSWER whether the GOAL is reducer-only. "
            "This is NOT a cleared check. Eligibility stays True because "
            "fail-open is deliberate (919 of 938 live candidates carry no "
            "skill; fail-closed would strand the worker role) -- so the "
            "decision is YOURS, not this bridge's. Before claiming, read the "
            "goal's verification outcomes and description -- with "
            "`bash core/scripts/aspirations-read.sh --source <world|agent> "
            "--id <asp-id>` (prints the whole aspiration; find the goal by id; "
            "there is NO per-goal reader script and NO direct JSONL read): "
            "if the work ENCODES "
            "to the tree / reasoning bank / guardrails, RESOLVES a hypothesis, "
            "drains a capture lane, consumes worker refs, pushes this Mind "
            "repository's own main, or "
            "writes the agent-wide working-memory.yaml, it is REDUCER-ONLY -- "
            "release it and take the next candidate. A store write the goal's "
            "own verification.outcomes NAMES is its deliverable, not encoding, "
            "so it is no reason to release: ask the FIELD test, "
            "`worker_execute.py deliverable-write --goal <id> --target <path>` "
            "(g-115-5582). "
            "(g-115-6523; guard-1760 class: a checker must not report what it "
            "declined to look at as a pass.)",
            undetermined=True)
    if norm in SKILL_ELIGIBLE_DESPITE_ENCODING:
        return _SkillEligibilityFields(
            True, norm, None, None,
            f"{norm} is a PINNED worker-eligible skill: it touches encoding "
            f"scripts or reducer-adjacent naming but is goal-directed work, not "
            f"a reducer lifecycle stage")
    stage = SKILL_LIFECYCLE_STAGE.get(norm)
    if stage is None:
        return _SkillEligibilityFields(
            True, norm, None, None,
            f"{norm} maps to no lifecycle stage, so this bridge CANNOT "
            f"ANSWER whether the goal is reducer-only -- UNDETERMINED, NOT a "
            f"cleared check. Eligibility stays True because the bridge is a "
            f"positive list of reducer-only skills and fail-closed would "
            f"strand the role (see skill_eligibility.__doc__); the decision "
            f"is YOURS. Read the goal's outcomes and description before "
            f"claiming.",
            undetermined=True)
    disp = LIFECYCLE_DISPOSITIONS[stage]
    if disp.kind == REDUCER_ONLY_BY_DESIGN:
        return _SkillEligibilityFields(
            False, norm, stage, disp.kind,
            f"{norm} IS lifecycle stage {stage!r}, declared "
            f"{REDUCER_ONLY_BY_DESIGN} ({disp.target}). A worker running it "
            f"would encode from its own unmerged state -- the Nth-reducer "
            f"defect. Leave the goal for the reducer and take the next "
            f"candidate.")
    return _SkillEligibilityFields(
        True, norm, stage, disp.kind,
        f"{norm} IS lifecycle stage {stage!r}, declared {disp.kind} -- "
        f"worker-eligible")



# ── GOAL-LEVEL ROLE DECLARATION () ──────────────────────────────────
#
# `skill_eligibility` above is SKILL-keyed, and 1,411 of 1,447 live candidates
# carry no skill at all (97.5%, measured 2026-09-03; 919/938 = 98.0% when
# the defect was relayed from a fleet box 2026-08-23). So for ~98% of the queue that
# bridge structurally CANNOT answer the question a worker actually has -- is
# THIS GOAL reducer-only? -- and says so honestly rather than reporting a pass.
# This field closes that gap from the GOAL side.
#
# THREE DESIGN CONSTRAINTS, each measured before this was written. Do not
# "simplify" past any of them:
#
# 1. ROLE-VALUED, NOT BOOLEAN. The class is BIDIRECTIONAL: of the 3 genuinely
#    role-unsatisfiable defers measured fleet-wide (zeta, 2026-08-24,
#    over 2860 goals / 2219 non-terminal / 154 deferred), TWO need a WORKER
#    ( needs a Body reading its own box-local WM;  needs a
#    worker on a named box) and only ONE needs the reducer. A boolean
#    `reducer_only` cannot express the majority direction, and once the bridge
#    reads a boolean, widening it becomes a migration instead of one extra word.
#
# 2. NO DISPATCH SEMANTICS. This is why the field is new rather than a reuse of
#    `skill`. `skill` IS the executor's dispatch key
#    (aspirations-execute: `result = invoke goal.skill with goal.args`), so
#    stamping a skill on a skill-less goal to win this fence changes WHAT THE
#    GOAL RUNS -- on  it would run the entire spark phase every 2.67h to
#    buy a refusal (guard-4618 / guard-4978 / rb-9926, and the warning already
#    sits on SKILL_LIFECYCLE_STAGE above). This field is read HERE and nowhere
#    that dispatches.
#
# 3. `intended_agent` CANNOT SUBSTITUTE. Its values are agent NAMES
#    (alpha/bravo/either/null), not roles, and goal-schemas.md calls it advisory
#    -- "the goal-selector may use it to bias scoring WITHOUT RESTRICTING
#    ACCESS". A biasing hint cannot fence anything.
#
# THE SELECTOR STAYS ROLE-BLIND. Nothing here is called from goal-selector:
# LIFECYCLE_DISPOSITIONS["select"] and guard-2783 both forbid role-conditional
# logic in a component BOTH roles run, so the scorer remains byte-identical for
# a worker and a reducer. This is a CLAIM-time fence, not a scoring one -- which
# is also why the drain lane can still promote a reducer-only goal to top pick
# (measured three times on ): the lane moves ORDER, this moves the
# claim decision, and the worker is expected to consult this and skip.
#
# KNOWN LIMIT, stated rather than papered over: an UNSET field is
# indistinguishable from "not reducer-only", so this improves the FUTURE corpus
# and leaves the existing one exactly as it was. That is an argument for a
# back-fill plan, not for skipping the field (and it is why the unset branch
# below preserves the old behaviour byte-for-byte instead of tightening).

EXECUTABLE_BY_ROLE_VALUES = ("worker", "reducer", "any")


def _agent_queue_claim_probe(agent: str) -> "tuple":
    """Does THIS box hold a live runner claim for `agent`? ()

    Returns `(held, provenance)`:
      held — None  this box CANNOT tell (probe unavailable, transient error,
                   unknown machine identity, no backend).
             True  this box holds a fresh RUNNING claim for `agent`.
             False this box does not (fresh claims exist elsewhere or none).

    The answer comes from `owncloud_sync._owned_agents_with_provenance` — the
    ONE implementation of the ownership rule (its own docstring), the same
    SSOT the write-side `no_claim` gate consults in `owncloud_backend._put`.
    Reusing it instead of re-deriving (a runner-token scan, a raw claim-table
    read, a subprocess) is deliberate: three copies of the ownership predicate
    would be three things to keep in sync (guard-130), and the freshness
    threshold (`OWNERSHIP_STALE_SECONDS` -> backend default) is already the
    value `reclaim_if_stale` enforces for the lock-break.

    PROVENANCE IS THE VERDICT, not a boolean alone. `local-backend` (owned
    None) means a single machine with no claim store: every agent queue is
    claimable on the box, and the daemon's `no_claim` machinery does not
    exist there (`no_claim_error` is the empty tuple off own-cloud), so the
    caller falls through to the normal role/skill logic rather than fencing.
    `live-claims` is a real judgment in both directions. `unknown-machine` /
    `transient-error` (and any exception, incl. a persistent
    `OwnCloudPermissionError` on the Scan) mean the box cannot PROVE it holds
    the claim — and a `reducer-only` verdict asserts a STRUCTURAL impossibility
    ("no retry can ever succeed from this box"). Making that assertion on an
    unreadable claim table is the confident-and-wrong error the `no_claim`
    gate's own comment names (g-115-8028: fires ONLY on provenance
    "live-claims"). So those degrade to `held=None`: the caller reports
    `undetermined`, the same honest "I could not run this probe" class as the
    rest of this module's fail-open declines (guard-1760).
    """
    try:
        import owncloud_sync  # lazy: only the source gate needs the sweep module
        owned, provenance = owncloud_sync._owned_agents_with_provenance()
    except Exception as exc:  # noqa: BLE001 — probe unavailable, not a verdict
        return None, f"probe-error:{type(exc).__name__}"
    if provenance == "local-backend":
        return True, provenance
    if provenance == "live-claims":
        return (agent in (owned or set())), provenance
    return None, provenance


def goal_eligibility(skill: "str | None",
                     executable_by_role: "str | None" = None,
                     source: "str | None" = None,
                     agent: "str | None" = None,
                     *, claim_probe=None
                     ) -> _SkillEligibilityFields:
    """Whether a WORKER Body may claim a goal, GOAL-level declaration first.

    Reads `executable_by_role` when it carries a recognised value and falls back
    to the skill-keyed bridge otherwise. Never raises on a bad value: an
    unrecognised role degrades to the skill bridge and NAMES itself in the
    reason, because a typo must not silently fence a goal in either direction.

    SOURCE GATE (g-306-524). An agent-queue goal (`source == 'agent'`) is
    claimable ONLY on the box holding that agent's DDB runner claim; the claim
    endpoint refuses every other box `no_claim` (STRUCTURAL — "no retry can
    ever succeed from here", owncloud_backend.py). The gate above is FIELD-KEYED
    (`executable_by_role`) and an agent-queue goal carries NO field, so it
    answers `undetermined` on exactly the population a worker can never claim
    from its box (measured 2026-09-11: 24 of 2058 candidates, 7 in the top 50;
    relayed from four boxes). g-306-514 source-gated the DRAIN LANE only; this is
    the SELECT-time twin. The key is CLAIM-HOLDING, not role, deliberately: a
    worker co-resident on the claim box CAN claim (g-001-06 closed
    completed_by_role=worker from a fleet box), so keying on role would fence the
    majority direction the role field exists to express.

    `claim_probe` replaces `_agent_queue_claim_probe` for one caller: the Phase 1
    walk passes a copy memoized for that walk, so judging many rows scans the
    claim table once (eligibility_walk, g-375-53).
    """
    # A role or source that is not text (True, a number, a list) is read as text
    # instead of raising in .strip(): an unrecognised role then takes the fallback
    # below and names itself, in every walk that judges ranked rows ().
    # The skill needs no such step: normalize_skill already reads it through str().
    executable_by_role, source = (
        v if v is None or isinstance(v, str) else str(v)
        for v in (executable_by_role, source))
    if (source or "").strip().lower() == "agent":
        # The owner of a source='agent' row in THIS worker's select output is
        # the worker's own agent (its queue); `agent` names it explicitly so a
        # caller judging a row read elsewhere can still answer.
        probe_agent = (agent or os.environ.get("MIND_AGENT") or AGENT_NAME) or ""
        held, provenance = (claim_probe or _agent_queue_claim_probe)(probe_agent)
        if held is True:
            reason = ("source='agent' and this box HOLDS the live runner claim "
                      f"for '{probe_agent}' (ownership provenance "
                      f"{provenance!r}) -- the claim is structurally claimable "
                      "from here; the role/skill logic decides: ")
        elif held is False:
            return _SkillEligibilityFields(
                False, normalize_skill(skill), None, REDUCER_ONLY_BY_DESIGN,
                f"source='agent' and this box does NOT hold the live runner "
                f"claim for '{probe_agent}' (ownership provenance "
                f"{provenance!r}) -- the claim endpoint will refuse it "
                "no_claim (STRUCTURAL: no retry can ever succeed from this "
                "box). Leave it for the claim-holding box and take the next "
                "candidate. (g-306-524)")
        else:
            return _SkillEligibilityFields(
                True, normalize_skill(skill), None, None,
                f"source='agent' but the claim probe CANNOT tell whether this "
                f"box holds the live runner claim for '{probe_agent}' "
                f"(provenance {provenance!r}) -- a no_claim refusal is a "
                "STRUCTURAL claim, so it is NOT asserted on an unreadable "
                "claim table (g-115-8028's direction). This is NOT a cleared "
                "check: judge it yourself -- if the box demonstrably holds "
                "the claim (e.g. `runner-claim.sh status` naming this machine), "
                "claim it; otherwise leave it. (g-306-524)",
                undetermined=True)
        # held is True: fall through with the claimability reason prefixed.
    else:
        reason = None

    # `reason` is the claimability prefix when the source gate ran and this box
    # HOLDS the claim (), else None. Every fall-through path below
    # prepends it when set, so the reason reads one continuous sentence: the
    # claim IS reachable from here, AND here is what decided the rest.
    prefix = reason or ""
    role = (executable_by_role or "").strip().lower() or None

    if role == "reducer":
        return _SkillEligibilityFields(
            False, normalize_skill(skill), None, REDUCER_ONLY_BY_DESIGN,
            prefix +
            "goal declares executable_by_role='reducer' -- a WORKER must not "
            "claim it. This is a GOAL-level declaration, decisive and "
            "independent of the skill field. Leave it for the reducer and take "
            "the next candidate. (g-115-7372)")

    verdict = skill_eligibility(skill)

    if prefix and verdict.eligible and verdict.undetermined:
        # SOURCE-GATE AFFIRMATIVE (). On the box that HOLDS the runner
        # claim, the can't-judge verdicts below (skill-less goal, unmapped
        # skill) concern OWNERSHIP -- "is this goal reducer-only work?" -- not
        # CLAIMABILITY, which the gate has settled: the claim endpoint accepts
        # from here. The verdict word must say 'eligible', not 'undetermined',
        # because the defect this gate fixes is the structural no_claim, and
        # worker-loop Phase 1 reads the WORD, not the prose. guard-1760's
        # caution is preserved VERBATIM inside verdict.reason -- this appends
        # to it, it does not erase it -- and the refusal paths above (role
        # 'reducer', a reducer-only skill, the worker+refused-skill
        # contradiction) returned before this point, so no fence ever reads
        # through the promotion as a pass.
        verdict = verdict._replace(
            undetermined=False,
            reason=verdict.reason +
            (" SOURCE-GATE AFFIRMATIVE: source='agent' AND this box HOLDS the "
             "live runner claim, so the claim is structurally claimable from "
             "here (g-306-524); the 'cannot judge' above concerns OWNERSHIP "
             "(is this goal reducer-only work?), not claimability. Judge "
             "ownership BEFORE claiming -- if the outcomes encode, resolve "
             "hypotheses, drain, push main, or write the agent-wide working "
             "memory, release it and take the next candidate. A store write "
             "the outcomes NAME is a deliverable, not encoding "
             "(`worker_execute.py deliverable-write`, g-115-5582)."))

    if role == "worker":
        # A GOAL-level 'worker' declaration must NOT unlock a skill the skill
        # fence refuses. That combination is a CONTRADICTION, not an override:
        # the skill fence is structural (running /reflect on a worker encodes
        # from unmerged state -- the Nth-reducer defect the convergence forbids)
        # while this field is filer-supplied metadata, and metadata must never
        # relax a structural ownership predicate (guard-2860's direction). It
        # should not arise legitimately either -- the measured worker-needing
        # cases (box-local WM, a named box) are all skill-LESS -- so when it
        # does arise it is a mis-filing, and the useful behaviour is to refuse
        # AND say both halves out loud so the record gets corrected.
        if not verdict.eligible:
            return verdict._replace(reason=(
                "CONTRADICTION: the goal declares executable_by_role='worker' "
                "but its skill is refused by the skill fence, so the "
                "declaration is IGNORED and the goal is treated as "
                "reducer-only. Metadata does not relax a structural fence. "
                "Fix the goal record rather than the fence. Skill verdict: "
                + verdict.reason))
        return _SkillEligibilityFields(
            True, normalize_skill(skill), verdict.stage, verdict.disposition,
            prefix +
            "goal declares executable_by_role='worker' -- worker-eligible, and "
            "positively so: this value also ROUTES a goal that only a Body with "
            "box-local state can satisfy, which is the majority direction of "
            "the measured role-unsatisfiable class. (g-115-7372)")

    if role == "any":
        return verdict._replace(
            reason=prefix + "goal declares executable_by_role='any' (explicitly "
                   "not role-fenced), so the SKILL bridge decides: " + verdict.reason)

    if role is not None:
        return verdict._replace(
            reason=(prefix +
                    f"goal carries an UNRECOGNISED executable_by_role="
                    f"{executable_by_role!r} (expected one of "
                    f"{'/'.join(EXECUTABLE_BY_ROLE_VALUES)}) -- IGNORED, and "
                    f"this is NOT a cleared check. Falling back to the SKILL "
                    f"bridge: ") + verdict.reason)

    return verdict._replace(
        reason=prefix +
        "goal carries no executable_by_role declaration (the common "
        "case -- the field is new, so the existing corpus is unset and "
        "unset is NOT evidence of anything). Falling back to the SKILL "
        "bridge: " + verdict.reason)


# --------------------------- store-write boundary () ---------------------------
#
# WHY A FIELD TEST. "Is this write the goal's work, or learning ABOUT the work?" is a
# judgment, and two Bodies of ONE agent answered it opposite ways 21h apart on one
# recurring goal: one took its measurements and declined the node write as encoding, the
# other performed it, and both closed green. A rule phrased as a judgment re-arms that
# split. The ruling is a field read instead: a write whose target is NAMED in the goal's
# own verification.outcomes is the goal's deliverable, and every other store write is
# encoding. Two Bodies applying it cannot diverge.
#
# EVERY DOUBT RESOLVES TO REDUCER-ONLY: undeclared, unreadable, not a .md file. The
# failure mode is then a worker declining a write that arguably was its deliverable, which
# the reducer picks up, and never a worker writing a store nobody scoped it to touch. That
# is the opposite direction from claim-role-recheck's fail-open, and deliberately so:
# refusing a CLAIM strands the worker role, declining one WRITE strands one write.
#
# NOT DECIDED HERE, so the row is not read as more than it is: whether concurrent worker
# writes to the tree are safe in general; hypothesis resolution (reducer-only by design);
# the governed JSONL stores. And naming is the whole test, so an outcome that names a file
# only to READ it also declares it: the goal's author controls that by how the outcomes
# are written. Rationale: core/config/rationale/worker-role-gate.md

_DeliverableVerdict = collections.namedtuple("_DeliverableVerdict", "deliverable reason")
_FILE_TOKEN_RE = re.compile(r"[\w./-]+")
# Both refusals end with this. One Body read a refusal as "the goal is the reducer's" and
# released three product-code goals with --reason-kind role in 34 minutes, which hides
# each from every worker for 24 h (alpha, on a fleet box, 2026-11-21).
_ONE_WRITE_NOT_THE_GOAL = (
    " This verdict is about this one write, never the goal: if the goal has other work "
    "(code, a PR, a test, a measurement), keep doing it and leave only this write out; "
    "release the goal with --reason-kind role --role-act store-write only when this write is "
    "the goal's whole work.")


def _store_path(path: str) -> str:
    """`path` in forward-slash form with `.` and `..` collapsed, for suffix comparison."""
    return posixpath.normpath(path.strip().strip("`'\"").replace("\\", "/"))


# REPOSITORY FILES (). The field test answers one question: is a STORE write
# the goal's deliverable or encoding? A code, test or doc file in a repository is neither:
# it is the goal's work, and OUTPUT_CLASS_CARRIERS below already names its carrier (the
# Body's worker ref for a framework edit, a product repository's own origin, the shared
# store for code under world/scripts). Answering reducer-only for such a file made Bodies
# release whole code goals with --reason-kind role, each then hidden from every worker for
# 24 h: 57 of the 71 role releases on open goals in 7 days cited a code write (measured
# 2026-12-09). So a repository file is answered from its path alone, before the field
# test, and every store file still takes the field test.
_CONSTITUTIONAL_ANCHORS = frozenset({
    ".claude/settings.local.json",
    "core/scripts/settings-structural-validator.py",
    "core/scripts/settings-structural-validator.sh",
})
_FRAMEWORK_ROOTS = ("core/", ".claude/", "mind_api/")
_FRAMEWORK_ROOT_FILES = frozenset({"CLAUDE.md"})
# Code and tests only. .jsonl, .yaml and .json stay out on purpose: the governed stores,
# working memory and the tree index are written in them.
_SOURCE_SUFFIXES = frozenset({
    ".py", ".sh", ".ps1", ".bat", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".java",
    ".kt", ".kts", ".gradle", ".lua", ".luau", ".go", ".rs", ".rb", ".c", ".h", ".cc",
    ".cpp", ".hpp", ".cs", ".swift", ".sql", ".css", ".scss", ".html", ".vue", ".svelte",
})


def _mind_relative(tgt: str) -> str:
    """`tgt` with an absolute WORLD_DIR, META_DIR or PROJECT_ROOT prefix turned into its
    virtual form (`world/...`, `meta/...`, repo-relative); any other path comes back as is."""
    if tgt.startswith("/") or re.match(r"^[A-Za-z]:/", tgt):
        for root, virtual in ((WORLD_DIR, "world/"), (META_DIR, "meta/"), (PROJECT_ROOT, "")):
            if root is None:
                continue
            base = _store_path(str(root)).rstrip("/")
            if tgt == base or tgt.startswith(base + "/"):
                return virtual + tgt[len(base) + 1:]
    return tgt


def repository_file_verdict(target) -> "_DeliverableVerdict | None":
    """The verdict for a target the field test does not judge, or None when it does.

    A constitutional anchor is refused. A repository file is the goal's work: a framework
    path, code under world/scripts, or a source suffix outside the stores (a product
    repository's code). Anything else returns None, so deliverable_write_verdict's field
    test decides it: a store file, and any non-code file outside the known roots, since
    a world root may sit at any path. Reads nothing but the path.
    """
    tgt = _store_path(str(target or ""))
    if tgt in ("", "."):
        return None
    rel = _mind_relative(tgt)
    if rel in _CONSTITUTIONAL_ANCHORS:
        return _DeliverableVerdict(
            False, f"{rel!r} is a constitutional anchor: no agent edits it, worker or "
                   f"reducer; a change needs a user-authorized maintenance path "
                   f"(constitutional-rings.md). (g-378-17707)")
    base = posixpath.basename(rel)
    suffix = posixpath.splitext(base)[1].lower()
    if rel.startswith(_FRAMEWORK_ROOTS) or rel in _FRAMEWORK_ROOT_FILES:
        where = "a framework file, carried by this Body's worker ref"
    elif rel.startswith(("world/", "meta/", f"{AGENTS_PARENT_DIR or 'agents'}/")):
        if not (rel.startswith("world/") and "/scripts/" in rel and suffix in _SOURCE_SUFFIXES):
            return None
        where = "code under the world store's scripts, carried by the shared store"
    elif suffix in _SOURCE_SUFFIXES:
        where = "a source file, carried by its repository (a product one by its own origin)"
    else:
        return None
    return _DeliverableVerdict(
        True, f"{base!r} is {where}: code, tests and repository files are the goal's work, "
              f"not encoding, so a worker writes it whatever the outcomes name. The field "
              f"test judges store files only. (g-378-17707)")


def deliverable_write_verdict(outcomes, target) -> _DeliverableVerdict:
    """Whether a WORKER performs a store write: True iff `target` is NAMED in `outcomes`.

    `outcomes` is the goal's `verification.outcomes`; `target` is the path about to be
    written. A write is declared when some outcome carries a file token that names the
    target: a bare name must equal the target's basename; a path must be a
    component-aligned suffix of the target's path, and a leading `world/` or `meta/` (the
    virtual store prefixes, whose real roots carry other names) is also tried without
    it. Comparison is exact and case-sensitive, so `x.md.bak`, `my-x.md` and a
    same-named file in another directory are NOT named. A repository file and a
    constitutional anchor are answered first, by repository_file_verdict; among store
    files, ANY target (not just `.md`) takes this route as of g-115-16675 — a named
    `.jsonl`, `.yaml` or other store file is a deliverable; an unnamed one stays
    reducer-only.

    Never raises on a bad value: a non-list `outcomes` and non-string entries read as
    nothing declared, which is reducer-only.
    """
    tgt = _store_path(str(target or ""))
    if tgt in ("", "."):
        return _DeliverableVerdict(
            False, "no target path was given, so nothing can be matched: reducer-only.")
    repo = repository_file_verdict(tgt)
    if repo is not None:
        return repo
    base = posixpath.basename(tgt)
    # : the old gate (blanket-reducer-only for non-.md) contradicted
    # the selector's own policy (reducer_selection_policy ignores role releases for
    # recurring goals whose completed_by_role is worker) and the measured fleet
    # practice (worker hooks append to skill-evolution.jsonl on every edit, 383 of
    # 400 rows from worker sessions). The fix: check outcomes for ANY target, not
    # just .md. A named non-.md store file is a deliverable; an unnamed one stays
    # reducer-only — the failure mode is a worker declining a write the reducer
    # recovers, never a worker writing a store nobody scoped it to touch.
    declared = ([o for o in outcomes if isinstance(o, str)]
                if isinstance(outcomes, (list, tuple)) else [])
    hits = []
    for i, outcome in enumerate(declared):
        for raw in _FILE_TOKEN_RE.findall(outcome):
            tok = _store_path(raw.rstrip("."))
            name = posixpath.basename(tok)
            # : accept any file token (not just .md) that plausibly
            # names the target. Drop glob remnants, bare extensions, and tokens
            # whose extension is not a known store format: a token must carry a
            # basename before the dot ("x.md", "foo.jsonl"), and the extension
            # must be one the fleet writes stores in. ".md", ".jsonl", ".bak"
            # and dotfiles never match, but "x.md" (5 chars) still does.
            if not name or "." not in name or name.startswith(".") or len(name) <= 4:
                continue
            ext = posixpath.splitext(name)[1].lower()
            if ext not in (".md", ".jsonl", ".yaml", ".json", ".py", ".sh", ".ts"):
                continue
            if "/" not in tok:
                named = name == base
            else:
                forms = [tok]
                head, _, rest = tok.partition("/")
                if head in ("world", "meta") and "/" in rest:
                    forms.append(rest)
                named = any(tgt == f or tgt.endswith("/" + f.lstrip("/")) for f in forms)
            if named:
                hits.append(i)
                break  # one token naming it is enough for this outcome
    if hits:
        return _DeliverableVerdict(
            True, f"{base!r} is named in verification.outcomes"
                  f"{', '.join(f'[{i}]' for i in hits)}: a store write the goal's own "
                  f"outcomes declare is its deliverable, so a worker performs it. Read "
                  f"those outcomes for how it is to be written. This covers that file "
                  f"only; every other store write stays reducer-only. (g-115-5582)")
    return _DeliverableVerdict(
        False, f"{base!r} is not named in any of the goal's {len(declared)} "
               f"verification.outcomes: an undeclared store write is encoding and stays "
               f"reducer-only. Do not write it. If this unit will COMPLETE, record what "
               f"you would write in the encoding_capture lane (Phase 3.66); if it will be "
               f"RELEASED, put it in the release reason or the goal's progress_note: an "
               f"encoding_capture for a goal that is never completed is not routed "
               f"(guard-100016). (g-115-5582)" + _ONE_WRITE_NOT_THE_GOAL)


# --------------------------- carrier contract () ---------------------------
#
# WHY A THIRD TABLE
# The two tables above answer "which PHASES does a worker run" and "what is each
# LIFECYCLE STAGE's worker disposition". Neither answers the question that
# actually strands work: **when a worker produces output, what carries it to the
# reducer?** That question has no SSOT, and the gap is invisible from both
# existing tables because it is indexed by neither phase nor stage.
#
# MEASURED (, filed by alpha REDUCER on a fleet box, 2026-08-08). 
# carries a WORKER outcome_note (alpha, 2026-08-07T18:35) reporting its
# fix COMPLETE: 3 SKILL.md edits, a new verify-learning check, a 4-case mutation
# proof. ZERO of those artifacts exist on the reducer's box -- absent, not merely unmerged.
# The worker's WM reached the reducer (body-merge.py), its spark observations
# reached the reducer (spark_capture), and its FILE EDITS reached nothing.
#
# NOTE THE CONTRACT ALREADY SAID SO, in the indicative, and nobody could see it:
# LIFECYCLE_DISPOSITIONS["close-staging"] reads "it stages its divergent WM for
# the reducer and stops". WM. A framework file edit is divergent state that is
# not WM, so it was outside the declared carrier all along -- correctly
# described and structurally unenforced. That is precisely the shape
# LIFECYCLE_DISPOSITIONS was built to make impossible for stages, applied to
# output classes instead.
#
# WHAT THIS TABLE CANNOT DO -- the same residual gap the lifecycle table names,
# for the same reason: CANONICAL_OUTPUT_CLASSES lives in THIS file, so the
# completeness check cannot detect an output class a worker produces that was
# never added to the canonical list. Adding a class is a judgment call made
# here; the check only enforces that every DECLARED class has a carrier
# (guard-2582 -- a static checker's silence about your file is not coverage
# until you confirm the file is in its population).

STAGED_ARTIFACT = "staged-artifact"      # bytes the reducer drains (body-merge)
WM_SLOT = "wm-slot"                      # merged by per-slot policy
SHARED_STORE = "shared-store"            # own-cloud-synced world/ or meta/
NO_CARRIER = "no-carrier"                # DECLARED as unreachable -- see below

GIT_REF = "git-ref"                      # per-Body namespaced ref, pushed + consumed
UPSTREAM_REMOTE = "upstream-remote"      # a repo's OWN origin, pushed per post-execution Step 2
IN_PLACE_AT_DESTINATION = "in-place-at-destination"  # applied ON the target system; nothing to transport
CARRIER_KINDS = frozenset({
    STAGED_ARTIFACT, WM_SLOT, SHARED_STORE, GIT_REF, UPSTREAM_REMOTE,
    IN_PLACE_AT_DESTINATION, NO_CARRIER,
})

_CarrierFields = collections.namedtuple(
    "_CarrierFields", "kind target why pending_goal")


class CarrierDisposition(_CarrierFields):
    """How ONE class of worker output reaches the reducer -- or that it cannot.

    Fields:
      kind          one of CARRIER_KINDS
      target        the concrete mechanism (script, slot, path), never a plan
      why           why THIS carrier and not another
      pending_goal  REQUIRED iff kind == no-carrier; forbidden otherwise

    NO_CARRIER is the load-bearing kind and the reason this table is worth
    having. It does not mean "unknown" -- it is an ASSERTION that this output
    class currently reaches nothing, and it must name the goal tracking the
    carrier. That inverts the failure: a worker output class with no carrier is
    now a DECLARED fact a reader can act on, instead of an absence nobody can
    see. Silence is what stranded g-115-5147.

    Mirrors LifecycleDisposition deliberately -- same namedtuple-not-dataclass
    constraint (see that class for the importlib/`from __future__` reason), same
    construction-time validation, so a GAP IS UNREPRESENTABLE: there is no
    sentinel for "undeclared", and the only way to have no disposition is to
    have no row, which carrier_gaps() refuses separately.
    """

    __slots__ = ()

    def __new__(cls, kind, target, why, pending_goal=None):
        # isinstance BEFORE the membership test, same reason as pending_goal
        # below (guard-3075): `kind not in CARRIER_KINDS` is a hash lookup, so
        # an unhashable kind (list, dict) raises TypeError -- not the ValueError
        # this class documents for every field. Found by fresh-eyes probing THIS
        # constructor one field over from the ordering bug it had just fixed:
        # the same defect class, in the same method, twice.
        if not isinstance(kind, str) or kind not in CARRIER_KINDS:
            raise ValueError(
                f"unknown carrier kind {kind!r}; "
                f"must be one of {sorted(CARRIER_KINDS)}")
        if not (target or "").strip():
            raise ValueError(f"{kind}: target must be non-empty")
        if not (why or "").strip():
            raise ValueError(f"{kind}({target}): why must be non-empty")
        # SHAPE FIRST, then requiredness. Ordering is load-bearing, not style:
        # the requiredness checks below use `(pending_goal or "").strip()`, which
        # raises AttributeError -- NOT ValueError -- on a non-string. The class
        # docstring promises every field raises ValueError, so a caller catching
        # the documented contract would miss an int and let junk into the table.
        # Caught by probing this constructor branch-by-branch rather than
        # asserting it worked; it is the same defect LifecycleDisposition's
        # pending_goal carried until fresh-eyes (see that class), reproduced one
        # table over, which is why the order is spelled out here.
        if pending_goal is not None and (
                not isinstance(pending_goal, str)
                or not _GOAL_ID_RE.match(pending_goal)):
            raise ValueError(
                f"{kind}({target}): pending_goal must be a goal id like "
                f"'g-306-263', got {pending_goal!r}")
        if kind == NO_CARRIER and not (pending_goal or "").strip():
            raise ValueError(
                f"no-carrier({target}): pending_goal is REQUIRED -- declaring an "
                f"output class unreachable without naming the goal that fixes it "
                f"is how the g-306-263 defect stayed invisible")
        if kind != NO_CARRIER and pending_goal is not None:
            raise ValueError(
                f"{kind}({target}): pending_goal is meaningful only for no-carrier; "
                f"a carrier that exists is not pending")
        return super().__new__(cls, kind, target, why, pending_goal)


# The output classes a worker Body can produce. Hand-maintained -- see "WHAT
# THIS TABLE CANNOT DO" above.
CANONICAL_OUTPUT_CLASSES = (
    "working-memory",
    "spark-observation",
    "goal-record",
    "shared-store-file",
    "framework-file-edit",
    "local-git-commit",
    "product-repo-commit",
    "remote-host-config-edit",
)

# POINTER DISCIPLINE for pending_goal: it names the goal that BUILDS the
# carrier, never the goal that FOUND the gap. Those are different goals and the
# finder closes first --  declared this table and closed the same day,
# so pointing a row at it would have left a dangling reference in the one field
# whose entire job is telling a reader who to chase. A no-carrier row is a
# promise that someone owns the fix; a pointer to a completed goal quietly
# converts that promise into a dead end that still reads as tracked.
OUTPUT_CLASS_CARRIERS = {
    "working-memory": CarrierDisposition(
        kind=STAGED_ARTIFACT, target="body-merge.py generalize_down (staged body WM + baseline)",
        why="The Body's forked WM is staged at close and drained by the reducer's "
            "aspirations-consolidate Step -1 under per-slot merge policies. This is the "
            "one carrier that has always worked, and it is why WM-shaped output was never "
            "the thing that stranded."),
    "spark-observation": CarrierDisposition(
        kind=WM_SLOT, target="spark_capture WM slot (worker-loop Phase 3.5)",
        why="Rides the working-memory carrier above, then the reducer replays it through "
            "the real handlers at aspirations-spark Phase 6.5. Declared separately because "
            "it is the case that proves the pattern: an output class a worker cannot "
            "process itself still reaches the reducer, because someone built it a carrier."),
    "goal-record": CarrierDisposition(
        kind=SHARED_STORE, target="world/aspirations.jsonl via the daemon claim/update endpoints",
        why="Goal state is written through the daemon to the own-cloud-synced world store, "
            "so a worker's claim, status change and outcome_note are visible fleet-wide "
            "without any Body-to-Body transfer."),
    "shared-store-file": CarrierDisposition(
        kind=SHARED_STORE, target="world/ and meta/ (own-cloud synced)",
        why="Both roots are backed by the storage backend rather than git, so a worker's "
            "writes there are authoritative for every Body immediately. This is exactly "
            "the property core/ and .claude/ do NOT have."),
    "framework-file-edit": CarrierDisposition(
        kind=GIT_REF, target="refs/workers/<agent>/<sid> — pushed by iteration-push.sh "
                             "--push-worker-ref, consumed by worker-ref-consume.sh",
        why="WAS measured unreachable (g-306-263) and is now carried (g-306-264). world/ and "
            "meta/ are backend-synced; core/ and .claude/ are the git repo, which the backend "
            "does not carry — so the carrier had to be git itself. The worker pushes HEAD to a "
            "ref namespaced by its own sid; the reducer fetches refs/workers/ and merges "
            "explicitly. --no-push stays the default and the shared branch stays the reducer's "
            "alone: that rule's rationale is contention on shared store files, and a ref whose "
            "path contains the sid has exactly ONE writer by construction, so the rationale "
            "does not reach it. All three of the design's blocking unknowns were measured on a "
            "real worker box rather than inferred (2026-08-08): the box authenticates to "
            "the Mind remote over SSH; a real push to refs/workers/* is accepted and branch "
            "protection does not reach it; and no consumer existed, which is why one shipped in "
            "the same change. Consumption is REPORT-ONLY by default — this goal rejected the "
            "patch-slot carrier because a framework change applying to drifted context is worse "
            "than one that is lost, and an auto-merge would re-open that door."),
    "local-git-commit": CarrierDisposition(
        kind=GIT_REF, target="refs/workers/<agent>/<sid> — same ref as framework-file-edit "
                             "(pushing HEAD carries the commits and their contents together)",
        why="Kept as its own ROW even though it now shares one carrier with "
            "framework-file-edit, because the two still FAIL differently and the table's job "
            "is to say what reaches the reducer per output class, not to enumerate mechanisms: "
            "an uncommitted edit dies with the box, while a local commit survives locally and "
            "is recoverable by anyone who looks. Merging the rows would hide that an edit left "
            "UNCOMMITTED is still stranded — the ref carries HEAD, so anything not committed "
            "before the push is not carried. That is the one residual failure mode of this "
            "carrier and it is easier to see with the row intact."),
    "product-repo-commit": CarrierDisposition(
        kind=UPSTREAM_REMOTE,
        target="the SIBLING repo's OWN origin — pushed per world/conventions/"
               "post-execution.md Step 2 (pull-before / push-after, every mode)",
        why="A worker's product-repo work lands in a DIFFERENT git repo, which no "
            "refs/workers/<agent>/<sid> ref can carry: --push-worker-ref pushes THIS "
            "repo's HEAD and knows nothing about a sibling checkout. So the carrier is "
            "the sibling's own origin, and the failure mode is the commit that was made "
            "and never pushed — it survives locally, reads as done in the goal record, "
            "and is invisible to everyone including the reducer. Measured 2026-08-09 on "
            "a fleet box (g-115-4651): the fix was committed, the goal was CLOSED, and the "
            "repo sat ahead=1 behind=1; it was caught only by checking the push state by "
            "hand, because check-outputs did not know this class and exited 2 — the "
            "'unlisted class is not thereby carried' case this table exists to prevent, "
            "reproduced one repo over. Its own ROW rather than folded into "
            "local-git-commit because the two fail in DIFFERENT repositories: pushing "
            "the Mind worker ref carries neither the sibling commit nor any signal that "
            "one is pending, so a green framework-file-edit check says nothing here.\n"
            "            Where a deploy hold forbids merging (guard-3139), a DRAFT PR is "
            "still a COMPLETE carrier — the reducer can see and review it; only the merge "
            "waits. So a hold is never a reason to leave the commit unpushed, which is the "
            "failure this row names. (Restored 2026-08-11 by the g-115-2473 evil-merge "
            "audit: this clause was dropped by merge 46d59e2eb, an undocumented sync merge "
            "where two Bodies had independently written this same row and git took one "
            "side cleanly. The ROW survived — only this clause did not, which is why a "
            "raw at-HEAD token check reads the loss as benign supersession.)"),
    "remote-host-config-edit": CarrierDisposition(
        kind=IN_PLACE_AT_DESTINATION,
        target="the TARGET HOST's own filesystem, plus whatever archive convention that "
               "host keeps (e.g. zakpod1:/home/zak/config-archive/) — the goal's "
               "outcome_note is the only fleet-visible record",
        why="A worker edit to a file on a remote host — an inference pod's nginx config, a "
            "systemd unit, an engine env file — is applied AT its destination, so unlike "
            "every git-carried class there is nothing to transport and no 'finished work "
            "stranded on the worker box' failure. That is precisely why it is NOT "
            "no-carrier, and why reusing upstream-remote would be wrong: that kind means a "
            "REPO's own origin, and a host filesystem is not a repo.\n"
            "            What this class does not have is any fleet-visible COPY. No git "
            "ref carries it, no own-cloud store holds it, and world/changelog.jsonl never "
            "sees it. So the failure mode inverts: the edit survives and its EXPLANATION "
            "does not. A re-image, a config-management run, or a restore-from-backup "
            "silently reverts work that every Body still reads as complete — the g-4638 "
            "shape (completion and landing are separate events) with the landing on a box "
            "outside the repo entirely.\n"
            "            TWO OBLIGATIONS FOLLOW, and they are this row's whole point: "
            "archive to the target host's own convention BEFORE editing (so the box itself "
            "carries a recovery layer), and put the before/after diff in the outcome_note "
            "(so the fleet carries the reason). Measured 2026-08-24, g-326-629: an alpha "
            "worker on a fleet box edited zakpod1:/etc/nginx/conf.d/llama-lb.conf and "
            "check-outputs had no class for it at all — the same shape as g-306-263, where "
            "an unlisted class was not thereby carried."),
}


def carrier_gaps() -> "list[str]":
    """Every way the carrier contract is currently incomplete, as messages.

    Empty list == every declared output class names a carrier or an explicit
    no-carrier row. NOTE what this does NOT assert: a no-carrier row is a
    complete DECLARATION, not a working carrier. `unreachable_output_classes()`
    is the query for "what is still stranded" -- keeping them separate is
    deliberate, so that declaring the truth never looks like fixing it.
    """
    gaps = []
    declared = set(OUTPUT_CLASS_CARRIERS)
    canonical = set(CANONICAL_OUTPUT_CLASSES)

    for cls_name in CANONICAL_OUTPUT_CLASSES:
        if cls_name not in declared:
            gaps.append(f"output class {cls_name!r} has NO carrier row")
    for cls_name in sorted(declared - canonical):
        gaps.append(
            f"carrier row {cls_name!r} is not in CANONICAL_OUTPUT_CLASSES")
    return gaps


def unreachable_output_classes() -> "list[str]":
    """Output classes a worker can produce that currently reach the reducer via
    NOTHING, each with the goal tracking its carrier.

    The consumer-facing half of the table: a worker-loop (or a reviewer reading
    a worker's outcome_note) can ask this instead of inferring reachability from
    an absence. Sorted for stable output.
    """
    return [
        f"{name} -> no carrier (tracked by {row.pending_goal})"
        for name, row in sorted(OUTPUT_CLASS_CARRIERS.items())
        if row.kind == NO_CARRIER
    ]


def git_ref_delivery(produced, agent=None, sid=None) -> "tuple[str, str]":
    """For GIT_REF-carried classes, ask whether the ref ACTUALLY LANDED on origin.

    `stranded_outputs()` below answers "is there a CHANNEL for this class?" by
    reading the carrier table. That is a question about design, and on
    2026-08-16 it answered `carried (6 output class(es))` for a commit that
    never left the box: the merge deferred, iteration-push.sh soft_exit'd
    before reaching its push block, and the table -- correctly, on its own
    terms -- still reported a carrier. Phase 3.7's stated purpose is catching
    exactly the case where an artifact reaches the reducer via nothing, so a
    table-only answer is not enough for the classes whose carrier is a push
    that can silently fail (g-115-6368).

    Returns (verdict, detail):
      "n/a"        no GIT_REF class was named -- nothing to verify
      "verified"   the remote ref equals local HEAD
      "stranded"   the remote ref is ABSENT or does not equal HEAD
      "misrouted"  origin is not a primary this deployment declares, so the
                   reducer never reads the ref however it reads here
                   (git_primary_remote.py, 2026-12-13)
      "unverified" the check could not run (identity unresolved, no remote,
                   git unavailable, network error). Deliberately NOT "verified":
                   an unrunnable check is ignorance, never an all-clear.
    """
    git_classes = sorted(
        c for c in set(produced)
        if OUTPUT_CLASS_CARRIERS.get(c) and OUTPUT_CLASS_CARRIERS[c].kind == GIT_REF
    )
    if not git_classes:
        return "n/a", ""

    agent = agent or os.environ.get("MIND_AGENT") or AGENT_NAME
    sid = sid or os.environ.get("MIND_SID")
    if not agent or not sid:
        return "unverified", (
            f"agent/sid unresolved (MIND_AGENT={agent!r}, MIND_SID={sid!r}) — "
            "cannot name the ref"
        )

    wref = f"refs/workers/{agent}/{sid}"

    def _git(*args):
        return subprocess.run(
            ["git", "-C", str(PROJECT_ROOT), *args],
            capture_output=True, text=True, timeout=30,
        )

    try:
        head = _git("rev-parse", "HEAD")
        if head.returncode != 0:
            return "unverified", f"git rev-parse HEAD failed: {head.stderr.strip()[:160]}"
        head_sha = head.stdout.strip()
        prc, pmsg = _origin_primary_check()
        if prc == 1:
            return "misrouted", (
                f"{pmsg}, so {wref} cannot reach it. "
                f"Affected classes: {', '.join(git_classes)}"
            )
        # Read the ref back where git PUSHED it, not where origin fetches from: with
        # remote.origin.pushurl set the two differ (PR 58 follow-up).
        push = _git("remote", "get-url", "--push", "--all", "origin")
        pushes = [ln.strip() for ln in push.stdout.splitlines() if ln.strip()]
        if push.returncode != 0 or not pushes:
            return "unverified", f"origin has no readable push URL: {push.stderr.strip()[:160]}"
        remote = _git("ls-remote", _read_back_url(pushes, _declared_primaries()), wref)
        if remote.returncode != 0:
            return "unverified", f"git ls-remote failed: {remote.stderr.strip()[:160]}"
    except (OSError, subprocess.SubprocessError) as exc:
        return "unverified", f"{type(exc).__name__}: {exc}"

    line = remote.stdout.strip()
    if not line:
        return "stranded", (
            f"{wref} is ABSENT on origin; local HEAD is {head_sha[:9]}. "
            f"Affected classes: {', '.join(git_classes)}"
        )
    remote_sha = line.split()[0]
    if remote_sha != head_sha:
        return "stranded", (
            f"{wref} points at {remote_sha[:9]} but local HEAD is {head_sha[:9]}. "
            f"Affected classes: {', '.join(git_classes)}"
        )
    note = f" (origin not checked against the primary: {pmsg})" if prc == 3 else ""
    return "verified", f"{wref} == HEAD {head_sha[:9]}{note}"


def _declared_primaries():
    """This deployment's declared primaries (normalized), or None when unknown.
    Any other repo (a test fixture) belongs to no deployment: None."""
    if Path(PROJECT_ROOT).resolve() != _HERE.parents[1].resolve():
        return None
    try:
        import git_primary_remote
        return git_primary_remote.declared()[0]
    except Exception:  # unknown primaries only change WHICH push URL is read
        return None


def _read_back_url(pushes, primaries) -> str:
    """The push URL to read the worker ref back from: one that is a declared primary
    (the store the reducer reads), else git's first push URL."""
    if primaries:
        import git_primary_remote
        for u in pushes:
            if git_primary_remote.normalize(u) in primaries:
                return u
    return pushes[0]


def _origin_primary_check() -> "tuple[int, str]":
    """git_primary_remote.check() for this deployment's OWN repo: (0|1|3, message).
    Any other repo (a test fixture) belongs to no deployment: (3, why)."""
    if Path(PROJECT_ROOT).resolve() != _HERE.parents[1].resolve():
        return 3, "not this deployment's repo"
    try:
        import git_primary_remote
        return git_primary_remote.check(PROJECT_ROOT)
    except Exception as exc:  # reported in the verdict detail, never read as a pass
        return 3, f"primary check failed ({type(exc).__name__})"


# GIT_REF-carried classes whose carrier is exactly "whatever is in HEAD": their
# carrier table row says so (local-git-commit: "the ref carries HEAD, so anything
# not committed before the push is not carried"), so a commit that never entered
# HEAD is invisible to every later check -- the measured /
# incident: 81bff6d4f4 sat on a local branch on the authoring box for ~11 h on no
# remote ref while releases read carried. product-repo-commit is NOT here: its
# carrier is a different repo's origin and this check cannot see it.
_HEAD_CARRIER_CLASSES = ("framework-file-edit", "local-git-commit")


def side_commit_stranding(sid=None, agent=None, repo=None, since=None, goal=None):
    """Local commits made since `since` that only this clone holds: side branches
    and detached worktree HEADs alike.

    Returns (stranded, head_sha): `stranded` is a list of
    "<ref> <sha12> <subject>" strings, one for each local branch or worktree HEAD
    with a commit that would be lost with this clone. Not among them, because the
    caller's advice is to merge, pick or push what is listed:
      - a commit that a remote-tracking ref holds (a pushed branch that waits for
        its review), or whose change HEAD holds under another id (picked, not merged)
      - with `goal`, a branch whose commits name other goals and not this one:
        another session's work in a worktree of the same clone
      - a tip older than `since`, an ISO 8601 timestamp: not this unit's work
    A git failure is reported as (None, why) so the caller can say "could not
    check" instead of "all clear".
    """
    repo = repo or PROJECT_ROOT
    sid = sid or os.environ.get("MIND_SID")

    def _git(*args):
        return subprocess.run(["git", "-C", str(repo), *args],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30)

    try:
        head = _git("rev-parse", "HEAD")
        if head.returncode != 0:
            return None, f"git rev-parse HEAD failed: {head.stderr.strip()[:160]}"
        head_sha = head.stdout.strip()
        # Claim-time filter: only commits made since the claim can be this unit's.
        # Without a claim time every local ref is looked at, and carry_check says so
        # instead of holding the goal for work that may be older or another's.
        since_ts = None
        if since:
            try:
                since_dt = datetime.fromisoformat(str(since).replace("Z", "+00:00"))
                if since_dt.tzinfo is None:
                    since_dt = since_dt.replace(tzinfo=timezone.utc)
                since_ts = int(since_dt.timestamp())
            except ValueError:
                pass
        # Local branch refs and worktree HEADs, one pass each. Linked worktrees are
        # the "separate worktree" case: a commit made on a linked worktree's detached
        # HEAD is reachable from that worktree but not from THIS checkout's HEAD, so
        # it can be stranded. The main checkout's own HEAD is enumerated too; when it
        # is a branch checkout its entry coincides with for-each-ref and `seen` skips
        # the duplicate, and when it is detached its new commits ARE head_sha
        # (reachable from HEAD by definition), so the skip is correct there too -- a
        # detached main HEAD is not a stranding surface.
        refs: "list[tuple[str, str]]" = []
        br = _git("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads")
        if br.returncode == 0:
            for line in br.stdout.splitlines():
                parts = line.strip().split(" ", 1)
                if len(parts) == 2 and parts[1]:
                    refs.append((parts[0], parts[1]))
        wt = _git("worktree", "list", "--porcelain")
        if wt.returncode == 0:
            cur = ""
            for line in wt.stdout.splitlines():
                if line.startswith("worktree "):
                    cur = line[len("worktree "):].strip()
                elif line.startswith("HEAD ") and cur:
                    refs.append((f"worktree:{cur}", line[len("HEAD "):].strip()))
        if not refs:
            return [], head_sha
        stranded: "list[str]" = []
        seen = {head_sha}
        for ref, sha in refs:
            if sha in seen:               # a worktree on a branch names the branch's commit again
                continue
            seen.add(sha)
            # Commit date filter: a commit older than the claim is not this unit's.
            if since_ts is not None:
                # Not `show --format=%cI`: a newer git writes UTC as Z, which Python 3.10 cannot
                # read, and with log.showSignature set `show` prints the signature's check first.
                dt = _git("rev-list", "--timestamp", "--max-count=1", sha)
                if dt.returncode != 0:
                    continue  # unreachable/absent sha on this ref: skip
                if int(dt.stdout.split()[0]) < since_ts:
                    continue
            only_here = _git("rev-list", sha, "--not", head_sha, "--remotes")
            commits = set(only_here.stdout.split())
            if only_here.returncode != 0 or not commits:
                continue
            try:
                cherry = _git("cherry", head_sha, sha).stdout.split()
            except subprocess.TimeoutExpired:
                cherry = []               # not compared: they count as only here
            in_head = {c for mark, c in zip(cherry[::2], cherry[1::2]) if mark == "-"}
            not_in_head = {c for mark, c in zip(cherry[::2], cherry[1::2]) if mark == "+"}
            if in_head and not commits & not_in_head:
                continue                  # every change is picked; a merge among them adds none
            if goal:
                text = _git("log", "--no-walk", "--format=%B", *sorted(commits - in_head)[:200]).stdout
                if GOAL_ID_IN_TEXT_WIDE.search(text) and not re.search(
                        rf"(?<![\w-]){re.escape(goal)}(?![\w-])", text):
                    continue
            subj = _git("show", "-s", "--format=%s", sha)
            subject = subj.stdout.strip() if subj.returncode == 0 else ""
            stranded.append(f"{ref} {sha[:12]} {subject}")
        return stranded, head_sha
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def stranded_outputs(produced) -> "list[str]":
    """Of the output classes THIS work unit produced, the ones that reach the
    reducer via nothing. Empty list == every named output has a carrier.

    This is the ENFORCEMENT half of the table, and the reason the table is not
    just documentation. `unreachable_output_classes()` answers "what is broken
    in general", which a worker can read and still report complete; this answers
    "is what I just did going to survive", which it cannot. A declaration with
    no consumer is indistinguishable from a sweep that always returns clean
    (reclaim-routed-work.md) -- the measured precedent is complexity_budget.py,
    which sat with zero callers for seven weeks while a rule cited it as live.

    Raises KeyError on an unknown class rather than ignoring it: a caller naming
    an output class this table has never heard of is exactly the case where
    silence is most expensive, because an unlisted class is how the original
    defect hid. Fail loud at the call site instead of returning a reassuring [].
    """
    unknown = [c for c in produced if c not in OUTPUT_CLASS_CARRIERS]
    if unknown:
        raise KeyError(
            f"unknown output class(es) {sorted(unknown)}; known: "
            f"{sorted(OUTPUT_CLASS_CARRIERS)}. An output class that is not in "
            f"the table is not thereby carried -- add a row (g-306-263).")
    return [
        f"{c} -> no carrier (tracked by {OUTPUT_CLASS_CARRIERS[c].pending_goal})"
        for c in sorted(set(produced))
        if OUTPUT_CLASS_CARRIERS[c].kind == NO_CARRIER
    ]


def _assert_carrier_contract() -> None:
    """Refuse to import with an incomplete carrier contract.

    Import-time for the same reason as _assert_lifecycle_contract: both tables
    live in THIS file, so the only way to trip it is to be editing it, and the
    failure lands in the editing session rather than on a worker box at 3am.
    """
    gaps = carrier_gaps()
    if gaps:
        raise ValueError(
            "worker_execute carrier contract incomplete (g-306-263):\n  "
            + "\n  ".join(gaps))


def lifecycle_gaps() -> "list[str]":
    """Every way the lifecycle contract is currently incomplete, as messages.

    Empty list == the contract holds. Four failure modes, all of which have
    actually happened to the phase/stage tables in some form:
      - a stage the live phases expect (PHASE_LIFECYCLE_STAGE values) but that
        has no disposition row — the g-306-212 defect class, now caught even
        when the stage was never added to CANONICAL_LIFECYCLE_STAGES
        (g-115-15694: the audit derives its expected set from the phase
        mappings, not from the table it audits);
      - a disposition row for a stage no live phase references and that is not
        canonical (a rename that updated one side only);
      - a live phase whose lifecycle stage is undeclared or has no disposition
        row;
      - a skill mapped to a stage with no disposition row.
    """
    gaps = []
    declared = set(LIFECYCLE_DISPOSITIONS)
    # The expected stage set is DERIVED from the phase→stage mappings, not from
    # the hand-maintained CANONICAL_LIFECYCLE_STAGES tuple. PHASE_LIFECYCLE_STAGE
    # is keyed off WORKER_PHASES + REDUCER_ONLY_PHASES (the live phase gate), so
    # a stage that exists in the live loop but was never added to the canonical
    # list still shows as a gap. This is the independence the contract needs: the
    # audit must not use the table it audits as its own source of truth ().
    expected = set(PHASE_LIFECYCLE_STAGE.values())

    # Direction 1: a stage the live phases expect but that has no disposition row.
    for stage in sorted(expected - declared):
        gaps.append(f"stage {stage!r} (expected by live phases) has NO disposition row")
    # Direction 2: a disposition row for a stage the live phases do not reference.
    # CANONICAL_LIFECYCLE_STAGES is kept here as a second authority so stages that
    # are canonical by declaration but not yet wired to a phase (prime, park-resume,
    # etc.) are still checked. This is NOT the primary source — it is a superset
    # guard against a disposition row that no phase and no canonical entry names.
    canonical = set(CANONICAL_LIFECYCLE_STAGES)
    for stage in sorted(declared - expected - canonical):
        gaps.append(
            f"disposition row {stage!r} is not expected by any live phase "
            f"and is not in CANONICAL_LIFECYCLE_STAGES")
    # Direction 3: a live phase whose lifecycle stage is undeclared or points at a
    # stage that does not exist in the disposition table.
    for phase in sorted(set(WORKER_PHASES) | set(REDUCER_ONLY_PHASES)):
        stage = PHASE_LIFECYCLE_STAGE.get(phase)
        if stage is None:
            gaps.append(
                f"phase {phase!r} declares no lifecycle stage "
                f"(add it to PHASE_LIFECYCLE_STAGE)")
        elif stage not in declared:
            gaps.append(
                f"phase {phase!r} maps to stage {stage!r}, which has no "
                f"disposition row")

    # The skill bridge () is part of THIS contract, not a separate one:
    # it is a third key into the same disposition table, so it fails here rather
    # than behind a command someone has to remember to run.
    for skill, stage in sorted(SKILL_LIFECYCLE_STAGE.items()):
        if stage not in declared:
            gaps.append(
                f"skill {skill!r} maps to stage {stage!r}, which has no "
                f"disposition row")
        if normalize_skill(skill) != skill:
            gaps.append(
                f"skill key {skill!r} is not in normalized form "
                f"({normalize_skill(skill)!r}) -- lookups would never match it")
    # Disjointness is the pin that makes the negatives survive a future edit.
    both = sorted(SKILL_ELIGIBLE_DESPITE_ENCODING & set(SKILL_LIFECYCLE_STAGE))
    for skill in both:
        gaps.append(
            f"skill {skill!r} is in BOTH SKILL_LIFECYCLE_STAGE and "
            f"SKILL_ELIGIBLE_DESPITE_ENCODING -- the refusal would silently win "
            f"over an explicit worker-eligible pin")
    for skill in sorted(SKILL_ELIGIBLE_DESPITE_ENCODING):
        if normalize_skill(skill) != skill:
            gaps.append(
                f"pinned-eligible skill {skill!r} is not in normalized form "
                f"({normalize_skill(skill)!r}) -- the pin would never match")
    return gaps


def _assert_lifecycle_contract() -> None:
    """Refuse to import with an incomplete lifecycle contract.

    Import-time rather than test-time on purpose: CANONICAL_LIFECYCLE_STAGES,
    LIFECYCLE_DISPOSITIONS and PHASE_LIFECYCLE_STAGE all live in THIS file, so
    the only way to trip this is to be editing it -- the failure lands in the
    editing session, before the commit, and cannot surprise a third party. The
    test suite and the /verify-learning check assert the same predicate from
    outside, because an in-file assertion alone would pass vacuously if someone
    deleted it (guard-2582).
    """
    gaps = lifecycle_gaps()
    if gaps:
        raise ValueError(
            "worker_execute lifecycle contract incomplete (g-306-212):\n  "
            + "\n  ".join(gaps))


_assert_lifecycle_contract()
_assert_carrier_contract()


# --------------------------- WM routing ---------------------------

def _agents_root(project_root: Path) -> Path:
    return (project_root / AGENTS_PARENT_DIR) if AGENTS_PARENT_DIR else project_root


def worker_wm_path(agent: str, unit_key: "str | None" = None,
                   project_root: "Path | None" = None) -> Path:
    """The working-memory path a WORKER Body writes -- reducer-aware per-Body.

    Mirrors mind_api/src/agent_paths.py::wm_path: routes to the forked Body WM
    (`sessions/<unit_key>/working-memory.yaml`) when that file EXISTS (the
    Phase-1A activation signal -- only a NON-reducer Body ever forks one), else
    the agent-wide WM (`session/working-memory.yaml`). So a worker writes ONLY
    its own Body WM once forked, and a reducer / single-runner / no-unit_key
    collapses to the agent-wide WM (dormant until a 2nd Body forks).

    `project_root` overrides PROJECT_ROOT for tests (the body-merge.py pattern).
    """
    pr = project_root or PROJECT_ROOT
    agent_dir = _agents_root(pr) / agent
    if unit_key:
        body_wm = agent_dir / SESSIONS_DIRNAME / unit_key / "working-memory.yaml"
        if body_wm.exists():
            return body_wm
    return agent_dir / SESSION_DIRNAME / "working-memory.yaml"


# --------------------------- CLI ---------------------------

def _verdict_word(verdict) -> str:
    """The one-word stdout verdict. THREE values, not two ().

    `undetermined` is what a caller must see when the bridge declined to judge.
    It is checked BEFORE `eligible` because both can't-judge branches carry
    eligible=True (fail-open, deliberate -- see _SkillEligibilityFields), so
    testing eligible first would render every decline as a permit, which is the
    defect this word exists to remove.
    """
    if verdict.undetermined:
        return "undetermined"
    return "eligible" if verdict.eligible else "reducer-only"


# THE PHASE 1 WALK (). worker-loop asked goal-eligible once per
# candidate, AFTER cutting the ranking to 10 or 40. On 2026-09-28 a worker Body
# ran the selector, made 0 gate calls, and parked on a "supply gap" with 33
# claimable goals in its top 40. `select-walk` judges the ranking in one call,
# in the scorer's order, and drops reducer-only rows BEFORE the cut, so a run of
# them at the top cannot hide claimable work below. The walk records what it
# showed (the census); a supply-gap park must answer every row in it
# (body-manifest.py park --supply-gap).
# Rationale (WHY the walk filters before the cut): core/config/rationale/worker-role-gate.md
SELECT_CENSUS_FILENAME = "select-census.json"
CENSUS_MAX_AGE_S = 1800  # SELECT and park share one pass; a degraded-store SELECT took ~8 min
SUPPLY_WALK_MIN = 40  # the SKILL's deep walk: a park after --top 10 alone is premature


def eligibility_walk(rows, agent=None):
    """Yield (row, verdict word) for ranked rows, in order, as a WORKER sees them.

    One goal_eligibility call per row. The agent-queue claim probe (a claim-table
    scan) is memoized for THIS walk only: a long walk scans once, and no global
    cache can serve a long-lived caller a stale claim.
    """
    probe = functools.lru_cache(maxsize=None)(_agent_queue_claim_probe)
    for row in rows:
        verdict = goal_eligibility(row.get("skill"), row.get("executable_by_role"),
                                   source=row.get("source"), agent=agent,
                                   claim_probe=probe)
        yield row, _verdict_word(verdict)


def supply_gap_refusals(census, declines, now=None) -> "list[str]":
    """Why a supply-gap park must not happen yet; an empty list allows it.

    `census` is the dict `select-walk` wrote for this session (None
    when absent or unreadable). `declines` maps goal id -> the reason the Body
    judged it cannot take that goal. Reducer-only rows never reach the census, so
    every row in it is eligible or undetermined and needs a claim or a decline.
    So does every `lane_below_cut` row, a pinned agent's in-lane goal ranked
    below the cut (g-115-16537). A census with neither is a genuine gap: the walk
    found nothing to offer.
    """
    if not isinstance(census, dict):
        return ["no SELECT census for this session: run `py -3 core/scripts/worker_execute.py "
                f"select-walk --top {SUPPLY_WALK_MIN}` and answer each row before parking"]
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        age = (now - datetime.fromisoformat(str(census.get("ts")))).total_seconds()
    except ValueError:
        return [f"the census has no readable ts ({census.get('ts')!r}): run the select again"]
    if age > CENSUS_MAX_AGE_S:
        return [f"the census is {int(age // 60)} min old (limit {CENSUS_MAX_AGE_S // 60}): "
                "run the select again"]
    rows = [r for r in (census.get("rows") or []) if isinstance(r, dict)]
    if int(census.get("top") or 0) < SUPPLY_WALK_MIN and len(rows) >= int(census.get("top") or 0):
        return [f"the walk stopped at --top {census.get('top')} with rows still ranked below: "
                f"run `py -3 core/scripts/worker_execute.py select-walk --top {SUPPLY_WALK_MIN}` "
                "before parking"]
    open_rows = [f"{r.get('goal_id')} is {r.get('verdict')}: claim it, or decline it with "
                 f"--decline {r.get('goal_id')}=<why you cannot take it>"
                 for r in rows if r.get("goal_id") not in declines]
    # claim-top stops at the cut, so a below-cut claim is made by hand and names the
    # deviation from the scorer's top.
    return open_rows + [
        f"{r.get('goal_id')} is in this agent's pinned lane, ranked {r.get('rank')}, below the "
        f"cut: claim it (aspirations-claim.sh {r.get('goal_id')} <agent> --source "
        f"{r.get('source') or 'world'} --start --deviation self-abstention), or decline it with "
        f"--decline {r.get('goal_id')}=<why you cannot take it>"
        for r in (census.get("lane_below_cut") or [])
        if isinstance(r, dict) and r.get("goal_id") not in declines]


def _walk_drop(row, word, here):
    """Why a worker's walk drops this ranked row before the cut, or None to keep it."""
    if word == "reducer-only":
        return "reducer"
    # : THIS box released the row with kind=locus inside the window (it
    # lacks the tool or host the goal needs), and the next walk here offered it
    # straight back (two Bodies re-claimed  18 and 6 min after releasing
    # it, 2026-11-09). Per box: another box may hold the tool. A worker-eligible stamp
    # does not keep it: that stamp says a worker may run it, not that this box can.
    boxes = row.get("locus_release_boxes")
    if here and isinstance(boxes, list) and here in boxes:
        return "locus"
    # : THIS box's locus release is the goal's NEWEST release entry and
    # its record has not changed since — a one-box-per-pass goal's unit is DONE here.
    # The windowed hold above expires at 24 h while the unit stays done; this drop has
    # no expiry and lifts only when the goal's text changes (the selector then stops
    # emitting the key). Per box: every other box may take it now.
    boxes = row.get("locus_durable_boxes")
    if here and isinstance(boxes, list) and here in boxes:
        return "locus_durable"
    # THIS box released the row kind=other inside the hour (the loop's "will not fit"
    # release), so the walk moves on instead of handing it straight back. Per box:
    # every other box may take it now, which a not-due release would forbid.
    boxes = row.get("other_release_boxes")
    if here and isinstance(boxes, list) and here in boxes:
        return "other"
    # : a Body declined this row on role grounds inside the window, and
    # the next Linux Body would claim it, spend hours and release it again. A row
    # stamped worker-eligible stays: the stamp is its author's declaration, a
    # release one Body's judgement. It ages out at 24 h and the reducer keeps it.
    if word == "undetermined" and row.get("role_release_at"):
        return "role"
    # A Body released this row not-due inside the window and wrote no defer: over 7
    # days, 72 of 411 such releases were claimed again within 2 h and 53 of those
    # came back not-due (2026-11-24). Every box, as due-ness is not the box's; a
    # worker stamp does not keep it, as the stamp says who may run it, not when.
    if row.get("not_due_release_at"):
        return "not_due"
    return None


def worker_view(rows, n, agent=None, pace=None, box=None):
    """The first N ranked rows a WORKER may take: filter BEFORE the cut ().

    `rows` is the selector's ranking in its own order. Reducer-only rows are
    dropped before the cut, so a run of them at the top cannot hide claimable
    work below, and nothing is re-sorted (guard-5135). This lives HERE, not in
    goal-selector: the selector is one component both roles run, and
    LIFECYCLE_DISPOSITIONS["select"] forbids worker logic inside it
    (test_selection_stays_role_blind). Returns (kept rows, each carrying its
    verdict word; the census).

    The census also names the scorer's own top pick (row 0, the goal the
    selector's scorer-verdict sidecar records) and whether this walk DROPPED it.
    The claim gate reads that pair (g-375-133): a worker that claims a kept row
    over a top it was never allowed to take has not deviated from the scorer, and
    without this record the gate refused it and sent the Body chasing the top.

    `pace` (g-375-152), when given, is called as pace(k) for each HIGH row, k
    being the row's place among the rows a worker may take (1 = the next one).
    It returns a pace_forecast.forecast verdict, and a "yield" drops the row
    before the cut like a reducer-only row: faster sessions will finish it sooner
    than this one would. MEDIUM and LOW rows are never forecast. The census
    lists every HIGH verdict in walk order, counts the yields and says whether
    the scorer's top was one, the second sanction the claim gate reads. The
    reducer's pick applies the same forecast (pace_forecast.reducer_view).

    `box` (g-115-11081) is this box's name as the release writer records it,
    socket.gethostname() when not given. A row whose `locus_release_boxes` names
    it is dropped before the cut: this box released that goal with kind locus
    inside the window. An empty or 'unknown' box drops nothing (fails open).
    A row whose `locus_durable_boxes` names this box is dropped too, with NO
    expiry (g-115-16293): this box's locus release is the goal's newest entry and
    its record has not changed since, so its unit is DONE here; the key vanishes
    when the goal's text changes.

    A row carrying `not_due_release_at` is dropped before the cut on EVERY box: a
    Body released that goal not-due inside the window and left no later time gate of
    its own (the selector emits the key only then), so this walk would offer it
    straight back to find the same gate.

    A row whose `other_release_boxes` names this box is dropped before the cut too:
    this box released it with kind other inside the hour. Every other box keeps it.

    A row the selector marks `lane_in` (the calling agent's pinned lane) that ranks
    below the cut and is not dropped above is listed in the census as
    `lane_below_cut`, with its rank: a supply-gap park must answer it (g-115-16537).
    """
    if box is None:
        try:
            box = socket.gethostname()
        except OSError:
            box = ""
    here = str(box or "").strip()
    if here.lower() == "unknown":
        here = ""
    kept, skipped, walked, takeable = [], 0, 0, 0
    role_released, locus_released, locus_durable_released, not_due_released, other_released = \
        [], [], [], [], []
    top_dropped = top_yielded = False
    forecasts = []
    dropped = {"locus": locus_released, "locus_durable": locus_durable_released,
               "other": other_released, "role": role_released,
               "not_due": not_due_released}
    for row, word in eligibility_walk(rows, agent=agent):
        walked += 1
        why = _walk_drop(row, word, here)
        if why:
            if why == "reducer":
                skipped += 1
            else:
                dropped[why].append(row.get("goal_id"))
            if walked == 1:
                top_dropped = True
            continue
        # k counts every row a worker may take, yielded ones too: a faster worker
        # walking the same ranking takes each of them before it reaches this row.
        takeable += 1
        if pace is not None and row.get("priority") == "HIGH":
            verdict = pace(takeable)
            forecasts.append({"goal_id": row.get("goal_id"), "k": takeable,
                              "decision": verdict.get("decision"),
                              "fast_finish_hours": verdict.get("fast_finish_hours")})
            if verdict.get("decision") == "yield":
                if walked == 1:
                    top_yielded = True
                continue
        kept.append(dict(row, verdict=word))
        if len(kept) >= n:
            break
    # The pinned lane below the cut (): same drop rules, no pace forecast.
    tail = [(rank, r) for rank, r in enumerate(rows[walked:], start=walked + 1)
            if r.get("lane_in")]
    lane_below_cut = [
        {"goal_id": row.get("goal_id"), "source": row.get("source"), "verdict": word,
         "rank": rank}
        for (rank, _), (row, word) in zip(
            tail, eligibility_walk([r for _, r in tail], agent=agent))
        if _walk_drop(row, word, here) is None]
    words = [r["verdict"] for r in kept]
    census = {"top": n, "ranked_total": len(rows), "walked": walked,
              "eligible": words.count("eligible"),
              "undetermined": words.count("undetermined"),
              "reducer_only_skipped": skipped,
              "role_released_skipped": role_released,
              "locus_released_skipped": locus_released,
              "locus_durable_released_skipped": locus_durable_released,
              "not_due_released_skipped": not_due_released,
              "other_released_skipped": other_released,
              "scorer_top": rows[0].get("goal_id") if rows else None,
              "scorer_top_dropped": top_dropped,
              "scorer_top_yielded": top_yielded,
              "pace_yielded": sum(f["decision"] == "yield" for f in forecasts),
              "forecasts": forecasts,
              "lane_below_cut": lane_below_cut,
              "rows": [{"goal_id": r.get("goal_id"), "verdict": r["verdict"]} for r in kept]}
    return kept, census


_SELECTOR = Path(__file__).resolve().parent / "goal-selector.sh"
_SELECT_EVERY_ROW = 1_000_000  # a --top slice wide enough to hold the whole ranking
# goal-selector.py's EXIT_META_NOT_READY: this box's meta tier cannot serve
# selection. Pinned to the selector's own constant by test_worker_select_walk.py.
SELECTOR_META_NOT_READY = 10


class SelectorFailed(RuntimeError):
    """goal-selector.sh select exited non-zero; `returncode` says how.

    A RuntimeError, so every caller that caught the bare RuntimeError still
    catches it. select-walk reads `returncode` to tell an unready meta tier from
    every other fault."""

    def __init__(self, returncode, message):
        super().__init__(message)
        self.returncode = returncode


def _ranked_rows():
    """(the selector's whole ranking as brief rows, its stderr). One selector run,
    exactly as the Body made before (guard-2331: every run moves drain-lane state).
    Raises RuntimeError on a failed or unparseable run, so an empty list can only
    mean an empty queue."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    proc = subprocess.run(bash_cmd(str(_SELECTOR), "select", "--top", str(_SELECT_EVERY_ROW)),
                          capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0:
        raise SelectorFailed(proc.returncode, f"goal-selector.sh select exited "
                             f"{proc.returncode}: {proc.stderr.strip()[-400:]}")
    try:
        rows = json.loads(proc.stdout)
    except ValueError as exc:
        raise RuntimeError(f"goal-selector.sh select printed no JSON ({len(proc.stdout)} "
                           f"bytes): {exc}") from None
    if not isinstance(rows, list):
        raise RuntimeError(f"goal-selector.sh select printed a {type(rows).__name__}, not a list")
    return rows, proc.stderr


_INIT_MIND = Path(__file__).resolve().parent / "init-mind.sh"


def _rank_after_meta_init(agent):
    """Selector exit 10 is not an empty queue: this box's meta tier cannot serve
    selection (g-115-13654). The remedy is the init /start's CW0.6 runs at join,
    and the user granted a worker that init (2026-10-30, user-interaction.md), so
    run it once and rank again. Returns (rows, stderr), or None after saying why;
    the caller then parks, and the park records the cause so park-due ends it once
    the tier is ready. The agent goes in as init-mind.sh's argument, which binds
    MIND_AGENT itself: a Python child gets no hook injection (guard-1322)."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    if not agent:
        outcome = "was not run: no agent name"
    else:
        print(f"[select-walk] meta tier not ready: running init-mind.sh {agent} once "
              f"(user grant 2026-10-30), then ranking again", file=sys.stderr)
        try:
            proc = subprocess.run(bash_cmd(str(_INIT_MIND), agent), capture_output=True,
                                  text=True, errors="replace", timeout=900)
        except (OSError, subprocess.TimeoutExpired) as exc:
            outcome = f"did not finish: {exc}"
        else:
            if proc.returncode != 0:
                outcome = (f"exited {proc.returncode}: "
                           f"{(proc.stdout + proc.stderr).strip()[-400:]}")
            else:
                try:
                    return _ranked_rows()
                except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                    outcome = f"ran clean, but the selector still failed: {exc}"
    print(f"[select-walk] NOT AN EMPTY QUEUE: this box's meta tier is not ready, so "
          f"nothing was ranked, and init-mind.sh {outcome}. Park, and tell the user: "
          f"`! bash core/scripts/init-mind.sh {agent or '<agent>'}` shows the init's "
          f"whole output on this box. Once the tier is ready the next park check "
          f"answers due, so the user's next message resumes this Body.", file=sys.stderr)
    return None


_ASPIRATIONS_QUERY = Path(__file__).resolve().parent / "aspirations-query.sh"
_ASPIRATIONS_RELEASE = Path(__file__).resolve().parent / "aspirations-release.sh"
_ASPIRATIONS_UPDATE_GOAL = Path(__file__).resolve().parent / "aspirations-update-goal.sh"
_ITERATION_CLOSE = Path(__file__).resolve().parent / "iteration-close.sh"
_BODY_CLAIMS_RELEASE = Path(__file__).resolve().parent / "body-claims-release.py"


def held_claims(sid):
    """The goals session `sid` holds in-progress, as select-walk rows ().

    A worker that restarts mid-unit re-enters Phase 1 with no memory of its claim:
    the worker net answers a text-only turn end with the whole skill, and
    autocompact and the park orbit re-enter at Phase -0 too. The next walk then
    claims a second goal and the first is left behind (measured 2026-10-28: one
    Body claimed at 07:07, restarted a minute later, and claimed again at 08:25
    with the first never worked). Returns [] when the session holds nothing and
    None when the store gives no answer, so the caller walks as before.
    """
    import held_progress
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    try:
        proc = subprocess.run(bash_cmd(str(_ASPIRATIONS_QUERY), "--goal-field", "claimed_by_sid",
                                       sid, "--full"),
                              capture_output=True, text=True, timeout=300)
        records = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if not isinstance(records, list):
        return None
    return [{"goal_id": r.get("id") or r.get("goal_id"), "source": r.get("source"),
             "title": r.get("title"), "claimed_at": r.get("claimed_at"), "verdict": "held",
             # claim-role-recheck's judge, read by hand_back_reducer_only below
             "role": _verdict_word(goal_eligibility(r.get("skill"), r.get("executable_by_role"))),
             # the record's last write and what it says, read by hand_back_unmoved below
             "last_modified": r.get("last_modified"),
             "content_fp": held_progress.fingerprint(r),
             # claim-top names no landed commits for a recurring goal (landed_hint below)
             "recurring": bool(r.get("recurring")),
             "next": "you already hold this goal: do NOT claim it or any other; "
                     "go to Phase 2.9 with it, then execute it"}
            for r in records if isinstance(r, dict) and r.get("status") == "in-progress"]


def hand_back_reducer_only(held, sid):
    """(rows still held, ids handed back): a WORKER releases each goal it holds whose own
    record reserves it for the reducer, so the model does not have to decide (2026-11-21).

    Measured 2026-11-21: a worker held reducer-stamped g-374-822 for 19 h through 6
    compactions. The HELD line below told it to release any held goal that is not its own
    to run, and it kept the goal. The claim wrapper now refuses such a claim before the
    POST (g-115-7372), but a goal held from before that, or stamped `reducer` after its
    claim, still comes back here on every pass. The judge is claim-role-recheck's, and only
    its contract-backed `reducer-only` verdict acts (guard-7383): `undetermined` stays the
    model's call. Worker Bodies only, by the claim wrapper's discriminator (BODY_WM_PATH).
    Just before the release the record is read again, and the release runs only while the
    goal is still in progress under this session (guard-5423). A failed read or release
    keeps the row held, as before.
    """
    if not os.environ.get("BODY_WM_PATH"):
        return held, []
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    keep, gone = [], []
    for row in held:
        if row.get("role") != "reducer-only":
            keep.append(row)
            continue
        gid, source = str(row.get("goal_id")), row.get("source") or "world"
        rec = _fresh_goal_record(gid, source)
        verdict = goal_eligibility(rec.get("skill"), rec.get("executable_by_role"))
        if not (rec.get("status") == "in-progress" and rec.get("claimed_by_sid") == sid
                and _verdict_word(verdict) == "reducer-only"):
            keep.append(row)
            print(f"[select-walk] {gid} read as reserved for the reducer, but a fresh read did "
                  f"not confirm that this session still holds it and its record still reserves "
                  f"it, so it stays held: judge it yourself", file=sys.stderr)
            continue
        reason = ("handed back by the held-claim role check: the goal's own record reserves it "
                  "for the reducer, so a worker must not run it. " + verdict.reason)[:500]
        try:
            proc = subprocess.run(bash_cmd(str(_ASPIRATIONS_RELEASE), gid, "--source", source,
                                           "--reason", reason, "--reason-kind", "role"),
                                  capture_output=True, text=True, timeout=300)
            failed = None if proc.returncode == 0 else f"rc={proc.returncode}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            failed = type(exc).__name__
        if failed:
            keep.append(row)
            print(f"[select-walk] {gid} is reserved for the reducer, but its hand-back failed "
                  f"({failed}): release it yourself (aspirations-release.sh {gid} --source "
                  f"{source} --reason \"reserved for the reducer\" --reason-kind role)",
                  file=sys.stderr)
        else:
            gone.append(gid)
            print(f"[select-walk] HANDED BACK {gid}: its own record reserves it for the reducer, "
                  f"so this worker released it (--reason-kind role). Do not claim it again.",
                  file=sys.stderr)
    return keep, gone


def _fresh_goal_record(gid, source):
    """The one record of `gid` in `source`, read again just before a hand-back; {} when the
    store gives no single answer (guard-5423: the release script does not check the holder).
    A same-id rehome leaves a `superseded` pointer beside the live copy, and the release acts
    on the copy that is not superseded (aspirations_write._find_goal), so that copy is the
    answer when it is the only one; a lone pointer is still returned. Before 2026-11-24 the
    pointer left two records, and a rehomed goal could never be handed back."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    try:
        proc = subprocess.run(bash_cmd(str(_ASPIRATIONS_QUERY), "--goal-field", "id", gid,
                                       "--full"),
                              capture_output=True, text=True, timeout=300)
        records = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        records = None
    fresh = [r for r in (records if isinstance(records, list) else [])
             if isinstance(r, dict) and r.get("id") == gid
             and (r.get("source") or "world") == source]
    live = [r for r in fresh if r.get("status") != "superseded"]
    pick = live or fresh
    return pick[0] if len(pick) == 1 else {}


def open_runs(gid, sid, agent):
    """(rows, None): the runs this session opened for goal `gid` on the shared board that have
    no end there, each {"post", "why"}, as the world's body-standing-release slot names them
    (`open_runs`, domain-hooks.md); (None, what went wrong) when it gave no answer. A dry run:
    nothing is posted, and a world without the slot has no runs.

    g-378-17250: on 2026-12-23 a Body ended its unit two minutes after it had launched its own
    run. Its note said the run was going, and not that nothing was feeding it yet, so no other
    session could know, and the run was lost. Over the 30 days before, 2 of the 140 units that
    ended through end-unit or a held-progress hand-back had a run of that goal open."""
    try:
        proc = subprocess.run([sys.executable, str(_BODY_CLAIMS_RELEASE), "--agent", agent,
                               "--sid", sid, "--standing-only", "--dry-run"],
                              capture_output=True, text=True, timeout=300)
        board = json.loads(proc.stdout)["standing"]
        rows, verdict = board.get("open_runs"), board.get("verdict")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError,
            AttributeError) as exc:
        return None, type(exc).__name__
    if not isinstance(rows, list):
        return (None, str(board.get("stage") or "error")) if verdict == "error" else ([], None)
    return [r for r in rows if isinstance(r, dict) and r.get("goal") == gid], None


def _run_lines(rows):
    return "".join("\n  " + str(r.get("post")) + ": " + str(r.get("why") or "no end on the board")
                   for r in rows)


# ── Entry brief: guard-7076's cheap entry path for an oversized record () ──
# A long record costs a 131k-window Body a large share of its window to read whole, and
# Zak-Code shows a command output past 30,000 chars only as its first 2,000 plus a saved
# file, so the Body pays again with every Read of that file. On 2026-11-23 one Body held a
# 109,812-char record, read it 2-3 times a segment, and its segments compacted after 7, 16 and
# 31 calls. guard-7076: the fix is a cheap entry path, not a rewrite. A narrative field is
# append-ordered, so its END is the current ledger (guard-2043), and a long note usually
# records work already banked, not work left (rb-10441). The brief prints every long field's
# start and END whole, names each skipped span with the command that prints it, and never
# rewrites the record.
# A record prints whole only when its text AS PRINTED fits ENTRY_BRIEF_TARGET. The bound was
# 40,000 chars of compact JSON, above the cut, and the cut keeps an output's FIRST 2,000 chars:
# for claim-top those are the walk's lines, so neither the record nor the CLAIMED line reached
# the Body. Measured 2026-11-24 on 11 worker Bodies over 48 h: 15 of 417 claims came back that
# way, and one Body went on working a goal it had been handed back for 63 min, never seeing the
# one it now held.
# A brief must land whole: under the harness's 30,000-char cut, with room for claim-top's
# lines. Each step is (start, END) of a long text field, tried in order until one fits.
# Object fields print whole, so `verification` (an object or null in all 1,681 open records,
# 2026-11-23) does: the close is checked against every outcome in it.
ENTRY_BRIEF_TARGET = 28_000
ENTRY_BRIEF_STEPS = ((2_500, 5_000), (1_500, 3_500), (1_000, 2_500), (600, 1_500))
# claim-top prints this just before CLAIMED. A claim starts a new unit, and a plan left open from
# the unit before is not its plan, yet the vessel sends that plan with every request. Measured
# 2026-11-27 on 11 worker Bodies over 598 compactions since 11-24: at 107 of the 481 whose plan
# named a goal, it named only goals other than the unit being worked. One Body kept an earlier
# goal's open plan across a new claim; its next two compaction summaries named that goal and it
# re-planned around it for 95 min, though both post-compaction banners named its claim.
NEW_UNIT_PLAN_LINE = ("PLAN: {gid} is a new unit. A plan or todo list left from an earlier unit is "
                      "not its plan: start {gid} with a new plan of its own steps.")
ENTRY_BRIEF_LIST_END = 2       # the newest entries of a long list field (release_negatives)
_APPENDED_HEADER = re.compile(r"(?m)^\[appended:[^\]\n]{1,160}\]")
_ENTRY_BRIEF_CMD = "py -3 core/scripts/worker_execute.py entry-brief"


def _brief_field(gid, source, name, value, head, tail):
    """The entry-brief lines of one long text or list field; None when it prints whole.
    A field at or under head + tail chars prints whole."""
    if isinstance(value, str) and len(value) > head + tail:
        n = len(value)
        end = n - tail
        skipped = [m.group(0) for m in _APPENDED_HEADER.finditer(value) if head <= m.start() < end]
        return [f"{name} ({n} chars, {len(_APPENDED_HEADER.findall(value))} appended block(s)): "
                f"its start, then its END",
                value[:head],
                f"... SKIPPED {name}[{head}:{end}] ({end - head} chars"
                + (f"; {len(skipped)} block header(s), {skipped[0]} .. {skipped[-1]}" if skipped else "")
                + f"). Print it: {_ENTRY_BRIEF_CMD} {gid} --source {source} --field {name} "
                  f"--range {head}:{end}",
                value[end:]]
    if isinstance(value, list) and len(value) > ENTRY_BRIEF_LIST_END:
        text = json.dumps(value, ensure_ascii=False)
        if len(text) <= head + tail:
            return None
        k = len(value) - ENTRY_BRIEF_LIST_END
        return [f"{name} ({len(value)} entries, {len(text)} chars): the newest "
                f"{ENTRY_BRIEF_LIST_END}, whole",
                f"... SKIPPED {name}[0:{k}] ({k} older entries). Print them: "
                f"{_ENTRY_BRIEF_CMD} {gid} --source {source} --field {name} --range 0:{k}",
                json.dumps(value[k:], ensure_ascii=False, indent=1)]
    return None


def entry_brief(record, source="world", budget=ENTRY_BRIEF_TARGET):
    """How a worker reads `record` (guard-7076): the record whole when it prints in `budget`
    chars or fewer, else its entry brief, at the first step that fits `budget`."""
    gid, whole = str(record.get("id") or "?"), json.dumps(record, ensure_ascii=False, indent=2)
    if len(whole) <= budget:
        return whole
    for head, tail in ENTRY_BRIEF_STEPS:
        brief = _entry_brief_at(record, gid, len(whole), source, head, tail, budget)
        if len(brief) <= budget:
            break
    return brief


def _entry_brief_at(record, gid, size, source, head, tail, budget=ENTRY_BRIEF_TARGET):
    short, longs = {}, []
    for name, value in record.items():
        lines = _brief_field(gid, source, name, value, head, tail)
        if lines is None:
            short[name] = value
        else:
            longs += ["", *lines]
    body = "\n".join([
        f"ENTRY BRIEF {gid}: this record prints as {size} chars, over the {budget} this output "
        f"shows whole, so this "
        f"is guard-7076's entry path, NOT the whole record. Each long field shows its start and "
        f"its END: fields are append-ordered, so the END is the current ledger (guard-2043), and "
        f"a long note usually records work already banked, not work left (rb-10441). Every "
        f"skipped span is named with the command that prints it: print one when an END sends "
        f"you there, or before you act on what it holds.",
        "", "FIELDS PRINTED WHOLE:", json.dumps(short, ensure_ascii=False, indent=1), *longs])
    return body + f"\n\nENTRY BRIEF END: {len(body)} of the record's {size} chars printed here."


def _claim_output(text, source, budget=ENTRY_BRIEF_TARGET):
    """What claim-top prints of a successful claim response: the response as it came when it
    fits `budget` chars (what claim-top's other lines leave under the harness cut), else the
    claimed record's entry brief (guard-7076). Fails open: a response of any other shape
    prints whole."""
    if len(text) <= budget:
        return text
    try:
        doc, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return text
    if text[end:].strip() or not isinstance(doc, dict):
        return text
    goal = doc.get("goal") if isinstance(doc.get("goal"), dict) else doc
    if not goal.get("id"):
        return text
    rest = {k: v for k, v in doc.items() if k != "goal"} if goal is not doc else {}
    rest = f"CLAIM RESPONSE without the record: {json.dumps(rest, ensure_ascii=False)}\n" if rest else ""
    return rest + entry_brief(goal, source, budget - len(rest))


# A goal's fix can land under its own id while its record stays open (rb-7026), and the next
# Body to claim it re-derives work that is already in the tree. Measured 2026-11-24 on one
# worker Body: 330 tool calls over 5.5 h, and no write to the record, on a goal whose own-id
# fix commit had landed two months before. claim-top names such commits beside the claim,
# except for a recurring goal: a fix naming it was a past fire's, and this fire is new work
# (35 of 138 recurring goals had such commits, one of them 33, on 2026-11-24).
_LANDED_KINDS = re.compile(r"(fix|feat|perf|refactor)\b")
_LANDED_SHOWN = 3


def landed_commits(goal_id, project_root=None):
    """[(short sha, date, subject)], newest first: the commits in this checkout's history whose
    subject names `goal_id` (not a longer id, not a lettered sub-goal) and opens with fix, feat,
    perf or refactor. Empty when there are none, when `goal_id` is not a goal id, or when git
    cannot answer: the claim never waits on this."""
    # : the same grammar as _GOAL_ID_RE above, imported from
    # goal_id_patterns.py. The anchored form (wide asp, 1-4 digits) is a SUPERSET
    # of this site's pre-conversion `g-\d+-\d+` acceptance set, and it keeps the
    # guard-1283 \Z anchor (a trailing newline must not pass as a valid id).
    if not GOAL_ID_ANCHORED_WIDE.fullmatch(str(goal_id or "")):
        return []
    try:
        proc = subprocess.run(
            ["git", "-C", str(project_root or PROJECT_ROOT), "log", "HEAD", "--no-merges", "-E",
             f"--grep={goal_id}([^0-9]|$)", "--format=%h%x09%ad%x09%s", "--date=short"],
            capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    names = re.compile(rf"(?<![\w-]){re.escape(goal_id)}(?![\w-])")
    out = []
    for line in proc.stdout.splitlines():
        sha, _, rest = line.partition("\t")
        date, _, subject = rest.partition("\t")
        if _LANDED_KINDS.match(subject) and names.search(subject):
            out.append((sha, date, subject))
    return out


def landed_hint(goal_id, project_root=None) -> str:
    """The line claim-top prints before CLAIMED or HELD for a goal landed_commits finds
    commits for, or "" when it finds none."""
    commits = landed_commits(goal_id, project_root)
    if not commits:
        return ""
    shown = "; ".join(f"{sha} {date} {subject[:100]}" for sha, date, subject in commits[:_LANDED_SHOWN])
    more = f" ({len(commits)} in all)" if len(commits) > _LANDED_SHOWN else ""
    return (f"[select-walk] LANDED ALREADY? this checkout has fix or feat commits that name "
            f"{goal_id} in their subject: {shown}{more}. Read them before you work it (git show "
            f"--stat <sha>): the goal may be done with only its close left, or only a part of it "
            f"may be left, as its progress_note may say.")


def _turn_open_hint(goal_id) -> str:
    """The line claim-top prints before HELD or CLAIMED when a merge TURN is open for a goal
    this session holds or has just claimed (g-370-12190, g-370-12244), or "".

    A held goal whose turn opened while its Body was parked or away never learned it:
    the sequencer's wake of the TURN's goal (dev_sequencer_job._wake -> handoff-watch
    wake) leaves a CLAIMED goal alone ("X holds it"), and no other mechanism pages the
    holder -- so the turn lapsed untouched (measured 2026-12-08: TURN alpha-1155 for
    g-378-17621 opened 10:58Z, lapsed 11:28Z, no TURN STARTED, its holder gone). The
    holder learns things only on its own box, at re-entry -- this is that moment.

    The CLAIMED path needs it as much as HELD (g-370-12244): a Body that newly claims a goal
    whose TURN is open (a stored wait passed, or the sequencer's wake freed the goal) saw no
    start-by in its claim output, spent 17 minutes on reads and posted TURN STARTED 8 minutes
    past the start-by (measured 2026-12-10, a TURN with 25 minutes between its opening and its
    start-by, claimed 16 minutes after it opened). The start-by counts from the TURN and not from
    the claim, so the line says how many minutes are left, and that the reply goes first.

    Best-effort by contract: a board read that fails returns "" and never breaks
    claim-top (a wake-signal miss costs one sleep cycle; a turn-hint miss must not
    cost a claim). The one exception is the SECOND read, of the replies: by then the TURN is
    known and only its start is not, so a failed second read keeps an OPEN line (g-370-12268)
    and drops a LAPSED one (g-391-168).
    """
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    script = Path(__file__).resolve().parent / "board-read.sh"

    def read(since, *tag):
        """The coordination posts since `since` (one tag filter after it, or none), or None when
        the read failed."""
        try:
            proc = subprocess.run(bash_cmd(str(script), "--channel", "coordination", "--since", since,
                                           *tag, "--json"),
                                  capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        try:
            return [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
        except ValueError:
            return None

    def started(rows, turn):
        # A TURN RESULT is posted after the turn ran, so it counts as a start too ().
        return any((p.get("text") or "").lstrip().startswith(("TURN STARTED", "TURN RESULT"))
                   and p.get("reply_to") == turn.get("id") for p in rows)

    posts = read((datetime.now(timezone.utc) - timedelta(hours=26)).strftime("%Y-%m-%dT%H:%M:%S"),
                 "--tag", "target:%s" % goal_id)
    if posts is None:
        return ""
    turn = next((p for p in reversed(posts)
                 if (p.get("text") or "").lstrip().startswith("TURN:")
                 and goal_id in (p.get("text") or "")), None)
    if turn is None:
        return ""
    if started(posts, turn):
        return ""   # the turn is already started: nothing to surface
    # : that read holds only the posts tagged target:<goal>, and a holder's TURN STARTED
    # reply carries no such tag (the replies of the turns started 2026-12-12 05:58 and 06:16 had
    # none), so a turn that was started and finished read as open, or as lapsed once its start-by
    # had passed, and a claimant was told to re-post READY for a PR that had merged. The replies
    # are read again, untagged, from the TURN's own time: a failed second read keeps an OPEN line
    # and drops a LAPSED one (below).
    # Untagged and not keyed on the goal id ( keyed on it): a reply is tied to its TURN by
    # reply_to alone and its tags vary. Of the 27 TURN STARTED / TURN RESULT replies in the first 13.5
    # hours of 2026-12-13, 11 carried target:<goal> and the goal id, 2 target: only, 9 the goal id only
    # and 5 neither (no tags, or one slash-joined tag such as dev-plane-order/pr-1447/): a read
    # keyed on the goal id finds 9 of the 14 the target: read cannot see, and leaves a started TURN
    # reading as open or lapsed for the other 5.
    replies = read(str(turn["timestamp"])[:19]) if turn.get("timestamp") else None
    if replies is not None and started(replies, turn):
        return ""
    expires = ""
    for tag in turn.get("tags") or []:
        if str(tag).startswith("expires:"):
            expires = str(tag)[len("expires:"):]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    if expires and expires < now:
        if replies is None:
            # : with the replies unread, a TURN that was started and merged cannot be told
            # from one that was not, and a false LAPSED costs a re-post-READY for a merged PR where a
            # missed hint costs one cycle. An OPEN line stays: its start-by is still ahead.
            return ""
        return (f"[select-walk] TURN LAPSED for {goal_id}: its TURN {turn.get('id')} (opened "
                f"{(turn.get('timestamp') or '')[:19]}) ended unstarted (post-execution rule b). "
                f"Re-post READY for its PR to keep its place in the order (rule g); a holder that "
                f"cannot start gives the turn up.")
    left = ""
    if expires:
        try:
            secs = (datetime.strptime(expires[:19], "%Y-%m-%dT%H:%M:%S")
                    - datetime.strptime(now, "%Y-%m-%dT%H:%M:%S")).total_seconds()
            left = f" ({int(secs // 60)} min left, counted from the TURN and not from your claim)"
        except ValueError:
            left = ""
    return (f"[select-walk] TURN OPEN for {goal_id}: {turn.get('id')} opened "
            f"{(turn.get('timestamp') or '')[:19]}, start-by {expires or '30 minutes after it'}{left}. "
            f"Your turn has come: post the TURN STARTED reply to that post FIRST, ids and times "
            f"only, before any read (post-execution rule a/b; the head re-read, trial merge and "
            f"suite come after it), or give the turn up before its start-by (rule b).")


def _open_turn_allow_early_reason(goal_id):
    """The --allow-early reason string for a not-yet-due recurring goal whose merge
    TURN is OPEN, or None when no such TURN exists (g-370-12306).

    The daemon claim endpoint refuses a recurring goal whose interval has not
    elapsed with 409 recurring_not_due unless allow_early is set (measured
    2026-12-13: aspirations_write.py _recurring_not_due). Half 1 of the fix lets
    the selector ADMIT such a goal when its TURN is open; this is the claim-side
    half — claim_top calls it on exactly that refusal, and a returned reason lets
    the retry go through. The reason names the TURN post so the claim's history
    summary records WHY an early claim happened.

    Mirrors _turn_open_hint's board read and open-ness test (same seam, same
    expired/started rules), deliberately NOT sharing its code: the hint returns
    DISPLAY text for a held goal, this returns a CLAIM justification for an
    unheld one, and the two must not drift into each other's contract.
    Best-effort by contract: a board read that fails returns None and the claim
    proceeds exactly as before (fail-open to the pre-fix refusal)."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    script = Path(__file__).resolve().parent / "board-read.sh"
    try:
        proc = subprocess.run(bash_cmd(str(script), "--channel", "coordination",
                                       "--since", (datetime.now(timezone.utc) - timedelta(hours=26)
                                                   ).strftime("%Y-%m-%dT%H:%M:%S"),
                                       "--tag", "target:%s" % goal_id, "--json"),
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        posts = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    except ValueError:
        return None
    # Parse via the turn_open SSOT (): the same recogniser the selector's
    # floor and the daemon's claim gate use, so "is a TURN open?" has one answer.
    # The reason string keeps the post id and start-by the tests pin.
    try:
        from turn_open import parse_open_turns as _parse_open_turns
    except Exception:  # pragma: no cover - fail open to the pre-fix refusal
        return None
    try:
        now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
        open_posts = {gid: p for gid, p in _parse_open_turns(posts, now_dt)}
    except Exception:  # pragma: no cover - a parse fault returns None, the claim proceeds
        return None
    turn = next((p for p in reversed(posts)
                 if (p.get("text") or "").lstrip().startswith("TURN:")
                 and goal_id in (p.get("text") or "")), None)
    if turn is None:
        return None
    if goal_id not in open_posts:
        return None   # lapsed, started, or malformed: no open turn to justify
    return (f"open merge TURN {turn.get('id')} for {goal_id} "
            f"(start-by {_expires_tag(turn) or 'n/a'}): claim-top allowed the early claim on the "
            f"selector's open-turn admission (g-370-12306)")


def _expires_tag(post):
    for tag in post.get("tags") or []:
        if str(tag).startswith("expires:"):
            return str(tag)[len("expires:"):]
    return ""


def _print_field_span(record, field, span):
    """entry-brief --field/--range: one span of one field, exactly as the record holds it."""
    if field not in record:
        print(f"entry-brief: {record.get('id')} has no field {field!r}", file=sys.stderr)
        return 2
    m = re.fullmatch(r"(\d*):(\d*)", span or ":")
    if not m:
        print("entry-brief: --range takes a:b (either side may be empty)", file=sys.stderr)
        return 2
    value = record[field]
    if isinstance(value, (str, list)):
        value = value[int(m.group(1) or 0):int(m.group(2)) if m.group(2) else None]
    print(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1))
    return 0


def _small_window_session():
    """True when the selector's own view of this runner is readable and lacks large-context.
    An unreadable view is not small, so it routes nothing (rb-1028: never hide a goal on a
    probe failure)."""
    try:
        from _runner_capabilities import load_runner_capabilities
        caps = load_runner_capabilities()
    except Exception:
        return False
    return bool(caps) and "large-context" not in caps


def _route_to_large_context(rec, gid, source):
    """Just before a held-progress hand-back from a session below large-context, add that
    capability to the goal's requires_capability, so the selector next offers the goal only
    to a session whose window is LARGE_CONTEXT_MIN_TOKENS or more. Release rows and closes,
    2026-11-20 to 11-27: 21 hand-backs came from 131k sessions, and of the 11 goals among
    them that closed later, 200k+ sessions closed 10; the 131k sessions that took one next
    mostly handed it back again (g-318-155 three times, g-376-413 twice). Skipped for
    per-box work (a box_local precondition) and when the goal already requires it. True
    only when the write landed."""
    from _runner_capabilities import goal_required_capabilities
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    have = goal_required_capabilities(rec)
    ver = rec.get("verification")
    pcs = ver.get("preconditions") if isinstance(ver, dict) else None
    if "large-context" in have or any(isinstance(p, dict) and p.get("box_local")
                                      for p in (pcs if isinstance(pcs, list) else [])):
        return False
    try:
        proc = subprocess.run(bash_cmd(str(_ASPIRATIONS_UPDATE_GOAL), "--source", source, gid,
                                       "requires_capability", "--value-stdin"),
                              capture_output=True, text=True, timeout=300,
                              input=json.dumps(sorted(have | {"large-context"})))
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def hand_back_unmoved(held, sid, agent):
    """(rows still held, ids handed back): on a worker Body with the held-progress trial on,
    warn about each held goal whose record has stood unchanged through held_progress.WARN_AFTER
    compactions of this session, and release it from held_progress.HANDBACK_AFTER on, once
    held_progress.HANDBACK_MIN_HOURS have passed since its last change (held_progress.py has
    the measurement). The compactions are the ones the post-compaction banner logged. Just
    before a release the record is read again: the release runs only while this session
    still holds the goal with its record unchanged (guard-5423). A failed read or release
    keeps the row held, and so does a run of the goal that this session opened and nobody has
    ended (open_runs), for held_progress.OPEN_RUN_KEEP_HOURS more. The box records the
    hand-back so its own walk does not offer the goal again inside
    held_progress.COOLDOWN_HOURS.
    """
    import held_progress
    if not (os.environ.get("BODY_WM_PATH") and sid and agent):
        return held, []
    state_dir = agent_state_dir(agent)
    if not (state_dir / held_progress.TRIAL_FILENAME).exists():
        return held, []
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    session_dir, now = agent_session_dir(agent, sid), held_progress.now_iso()
    try:
        box = socket.gethostname()
    except OSError:
        box = ""
    keep, gone = [], []
    freezing = held_progress.freeze_on(state_dir)
    small = None  # this session's window, read once and only when a hand-back is due
    for row in held:
        gid, source = str(row.get("goal_id")), row.get("source") or "world"
        changed = row.get("last_modified")
        # A write that left the record saying what it said does not restart the count.
        base = held_progress.content_base(session_dir, "walk", gid, row.get("claimed_at"),
                                          row.get("content_fp"), changed, now)
        try:
            word, n, hours, since = held_progress.check(session_dir, gid, row.get("claimed_at"),
                                                        base, now, freezing)
        except OSError as exc:
            print(f"[select-walk] held-progress check of {gid} skipped: the compaction log is "
                  f"unreadable ({exc})", file=sys.stderr)
            word = "ok"
        if word != "handback":
            keep.append(row)
            if word == "warn":
                print("[select-walk] " + held_progress.warning(gid, source, n, hours, since,
                                                               frozen=freezing),
                      file=sys.stderr)
            continue
        # The fresh read guards the release (guard-5423): the same holder, and no write since
        # the walk read the record. `changed` is that read; `since` is the count's base.
        rec = _fresh_goal_record(gid, source)
        if not (rec.get("status") == "in-progress" and rec.get("claimed_by_sid") == sid
                and rec.get("last_modified") == changed):
            keep.append(row)
            print(f"[select-walk] {gid} read as unmoved through {n} compactions, but a fresh read "
                  f"did not confirm that this session still holds it with its record unchanged, "
                  f"so it stays held: judge it yourself", file=sys.stderr)
            continue
        # A board that cannot be read keeps nothing: the hand-back goes on as before.
        runs = open_runs(gid, sid, agent)[0] or []
        limit = held_progress.HANDBACK_MIN_HOURS + held_progress.OPEN_RUN_KEEP_HOURS
        if runs and hours < limit:
            keep.append(row)
            print(f"[select-walk] {gid} is due for a hand-back ({n} compactions, {hours:.1f} h), "
                  f"but this session opened a run of it and the board shows no end:"
                  + _run_lines(runs) + f"\nSo it stays held. Finish that run and post its end, "
                  f"or hand it over with your note: py -3 core/scripts/worker_execute.py end-unit "
                  f"{gid} --source {source} --note \"...\" --open-run \"...\". From {limit:g} h "
                  f"on it is handed back without either", file=sys.stderr)
            continue
        ran = (" The board shows no end of a run it opened ("
               + ", ".join(str(r.get("post")) for r in runs) + "): end that first." if runs else "")
        what = (f"compacted {n} times over {hours:.1f} h since {since} without a close or a "
                f"release (a note written after the first warning does not restart the count)"
                if freezing else
                f"compacted {n} times over {hours:.1f} h while this record stayed unchanged "
                f"(last change {since}) and wrote no progress into it")
        if small is None:
            small = _small_window_session()
        routed = (" It now requires large-context (a 200k+ token window)."
                  if small and _route_to_large_context(rec, gid, source) else "")
        reason = (f"handed back by the held-progress check: session {sid[:8]} on {box or 'unknown'} "
                  f"{what}.{ran}{routed} Next holder: read "
                  f"progress_note first; if the goal waits on something outside it, release it "
                  f"with --reason-kind not-due and the command whose output shows it is ready.")[:800]
        try:
            proc = subprocess.run(bash_cmd(str(_ASPIRATIONS_RELEASE), gid, "--source", source,
                                           "--reason", reason, "--reason-kind", "other"),
                                  capture_output=True, text=True, timeout=300)
            failed = None if proc.returncode == 0 else f"rc={proc.returncode}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            failed = type(exc).__name__
        if failed:
            keep.append(row)
            print(f"[select-walk] {gid} is due for a hand-back (record unchanged through {n} "
                  f"compactions, {hours:.1f} h), but the release failed ({failed}): write what "
                  f"you did into its record, or release it yourself", file=sys.stderr)
            continue
        gone.append(gid)
        try:
            held_progress.record_handback(state_dir, gid, box, now)
        except (OSError, TypeError, ValueError) as exc:
            print(f"[select-walk] the hand-back ledger write failed ({exc}): this box may be "
                  f"offered {gid} again; do not claim it", file=sys.stderr)
        # The one moment the Body still holds what it found (: two hand-backs on
        # 2026-11-26 left the next holder an empty progress_note). The marker is per claim, so
        # a re-run after a compaction is a no-op in goal-field-append.
        marker = "handback-" + "".join(ch for ch in str(since) if ch.isalnum()) + f"-c{n}"
        print(f"[select-walk] HANDED BACK {gid}: it went {n} compactions of this session "
              f"({hours:.1f} h) without a close or a release, so this worker released it "
              f"(--reason-kind other). Do not claim it again: this box's walk leaves it out "
              f"for {held_progress.COOLDOWN_HOURS:g} h. One write on it is still yours, first: "
              f"leave the next holder one line of what you found and what is next: bash "
              f"core/scripts/goal-field-append.sh --source {source} {gid} progress_note {marker} "
              f"\"<what you found; what is next>\". Then: " + held_progress.not_yours({gid: now}),
              file=sys.stderr)
    return keep, gone


#: The shortest note end-unit takes. Over 11-28..12-01, six hand-back notes held their marker
#: alone, and the next holder of another wrote that the prior holder left no facts in the record.
END_UNIT_MIN_NOTE_CHARS = 120
#: The first words of an end-unit release reason: a reader of release_negatives tells a unit its
#: holder ended from one the held-progress check took ("handed back by the held-progress check").
END_UNIT_REASON_PREFIX = "unit ended by its holder"
#: The shortest --open-run text end-unit takes when a run of the goal is still open.
END_UNIT_MIN_RUN_CHARS = 80


def end_unit(gid, source, note, sid, agent, open_run=None):
    """rc for `end-unit` (2026-12-01): a worker Body ends the unit it holds with its work written
    down, instead of holding the goal until the held-progress check takes it with none of that
    work on it (held_progress.warning has the measurement).

    In order: (1) refuse a note too short to say what was done and what is next, or one that
    still holds the template's `<what you did` (rc 2, nothing written); (2) a fresh read must
    show this session holding the goal (rc 3; guard-5423, as at a hand-back); (3) a run of the
    goal that this session opened and nobody has ended (open_runs) needs `open_run`, the words
    that hand it over, or the call is refused (rc 4, nothing written); those words go into the
    note's first line. Leaving a run that goes on by itself is allowed (guard-7010), leaving it
    unsaid is not. A board that gave no answer refuses nothing; (4) the
    canonical partial-unit close, iteration-close.sh --phase verify --status released
    (guard-7898, rb-102011), appends the note to outcome_note, releases the claim with the
    note's first line as its reason, reads the record back and writes the diary line (rc 1 on a
    failure: re-run, or claim-top hands the goal back without the note); (5) this box's
    hand-back ledger keeps its walk off the goal for held_progress.COOLDOWN_HOURS, where a
    kind-other release by this box alone keeps it off for one hour.

    Unlike a held-progress hand-back, it does not route the goal to large-context (2026-12-09):
    a unit that ended with its progress written down moved the goal, so it is no evidence the
    goal needs a larger window. Claims that sessions below large-context made on the goals
    end-unit had routed, 2026-12-06..08: 50, of which 4 were closes that held, 46 neutral
    releases and none a bad ending; the routing then took every later claim of each goal away
    from those sessions."""
    import held_progress
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    note = (note or "").strip()
    if len(note) < END_UNIT_MIN_NOTE_CHARS or "<what you did" in note:
        print(f"end-unit: refused, nothing written: the note must say what you did (the paths, "
              f"shas, PRs and posts that show it) and what is next, in at least "
              f"{END_UNIT_MIN_NOTE_CHARS} characters of your own words, not the template",
              file=sys.stderr)
        return 2
    if not (sid and agent):
        print("end-unit: refused, nothing written: no session (MIND_SID and MIND_AGENT)",
              file=sys.stderr)
        return 2
    rec = _fresh_goal_record(gid, source)
    if not (rec.get("status") == "in-progress" and rec.get("claimed_by_sid") == sid):
        print(f"end-unit: refused, nothing written: a fresh read does not show this session "
              f"holding {gid} in {source} (status {rec.get('status')!r}). Read it: "
              f"{_ENTRY_BRIEF_CMD} {gid} --source {source}", file=sys.stderr)
        return 3
    open_run = " ".join((open_run or "").split())
    runs, unread = open_runs(gid, sid, agent)
    if unread:
        print(f"[end-unit] the board gave no answer on whether a run of {gid} is still open "
              f"({unread}); going on. If you started one, only your note can say so",
              file=sys.stderr)
    if runs and (len(open_run) < END_UNIT_MIN_RUN_CHARS or "<what still" in open_run):
        print("end-unit: refused, nothing written: this session opened a run of " + gid + " and "
              "the board shows no end of it:" + _run_lines(runs) + "\nTwo ways on. Finish it: "
              "post its end, or its withdrawal when nothing was started, then run this call "
              "again. Or hand it over: run this call again with --open-run \"<what still runs "
              "and until when; what it still needs from a live session, above all a part you "
              "have not started; where its files and keys are, on a path another box can read; "
              "who posts its start and its end>\", at least " + str(END_UNIT_MIN_RUN_CHARS)
              + " characters of plain text", file=sys.stderr)
        return 4
    now = held_progress.now_iso()
    try:
        n = held_progress.compactions_since(agent_session_dir(agent, sid), rec.get("claimed_at"))
    except OSError:
        n = None
    hours = held_progress.hours_since(rec.get("claimed_at"), now)
    span = (f"after {n} compaction(s) and {hours:.1f} h of its claim"
            if n is not None and hours is not None else "before the end of its claim")
    ran = (f"A RUN OF IT IS STILL OPEN ({', '.join(str(r.get('post')) for r in runs)}): "
           if runs else "Its holder on an open run: ")
    ran = f"{ran}{open_run.rstrip('.')}. " if open_run else ""
    head = (f"{END_UNIT_REASON_PREFIX} {span}, with its progress written down below. {ran}"
            f"Next holder: start from this note.")
    path = agent_session_dir(agent, sid) / "end-unit" / f"{gid}.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(head + "\n\n" + note + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"end-unit: could not write the note file ({exc}); nothing released", file=sys.stderr)
        return 1
    try:
        proc = subprocess.run(bash_cmd(str(_ITERATION_CLOSE), "--phase", "verify", "--goal", gid,
                                       "--status", "released", "--source", source,
                                       "--outcome", "deep", "--summary-file", str(path)),
                              capture_output=True, text=True, timeout=900)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"end-unit: iteration-close did not finish ({type(exc).__name__}): re-run this "
              f"call; its note write is idempotent", file=sys.stderr)
        return 1
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").strip().splitlines()[-6:])
        print(f"end-unit: the release of {gid} failed (iteration-close rc={proc.returncode}):\n"
              f"{tail}\nFix the cause and re-run this call; if it keeps failing, claim-top hands "
              f"the goal back without your note", file=sys.stderr)
        return 1
    try:
        box = socket.gethostname()
    except OSError:
        box = ""
    try:
        held_progress.record_handback(agent_state_dir(agent), gid, box, now)
    except (OSError, TypeError, ValueError) as exc:
        print(f"end-unit: the hand-back ledger write failed ({exc}): this box may be offered "
              f"{gid} again; do not claim it", file=sys.stderr)
    print(f"[end-unit] ENDED {gid}: your note is on its outcome_note and the goal is back in the "
          f"pool; this box leaves it out for {held_progress.COOLDOWN_HOURS:g} h. "
          + held_progress.not_yours({gid: now})
          + " Next: py -3 core/scripts/worker_execute.py claim-top --top 10 (foreground, "
            "timeout 600000).")
    return 0


def goal_outcomes(goal_id, source=None):
    """`(verification.outcomes, None)` for `goal_id`, or `(None, why)` when the store gives
    no usable answer.

    A goal that carries no `verification.outcomes` is `([], None)`: it declares nothing,
    and that is an answer. No answer from the store, or more than one record for the id,
    is NOT one: the caller treats the write as reducer-only for now and says why
    (g-115-5582). A same-id rehome's `superseded` pointer is not a second record: the
    copy that is not superseded decides, as in aspirations_write._find_goal, and a lone
    pointer is still read (2026-11-24: a rehomed goal read as unreadable here).
    """
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    try:
        proc = subprocess.run(bash_cmd(str(_ASPIRATIONS_QUERY), "--goal-field", "id", goal_id,
                                       "--full"),
                              capture_output=True, text=True, timeout=300)
        records = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        records = None
    if not isinstance(records, list):
        return None, f"aspirations-query gave no answer for {goal_id}"
    records = [r for r in records
               if isinstance(r, dict) and (source is None or r.get("source") == source)]
    records = [r for r in records if r.get("status") != "superseded"] or records
    if len(records) != 1:
        return None, (f"aspirations-query returned {len(records)} records for {goal_id}"
                      + ("" if source else " (pass --source to pick one)"))
    verification = records[0].get("verification")
    outcomes = verification.get("outcomes") if isinstance(verification, dict) else None
    return (list(outcomes) if isinstance(outcomes, list) else []), None


# WORKER SESSION ROTATION ( lever 5, 2026-11-20). Rule reading that
# brings no new text grows with a session's compactions. Over the zc Bodies' compaction
# segments from 11-19 09:02Z, those read_rule asks were 2.2% of model calls before a
# session's first compaction, 6.9% after one, 15.3% after two and 12-33% after more (771
# asks in 6,718 calls, 88% of them at two compactions or more). A restart ended such a loop
# where a note and a plain-words rail did not. So at the one point where a worker Body holds
# no goal (this walk, with held_claims() == []), a session that has compacted
# ROTATE_AFTER_COMPACTIONS times or more ends through the ordinary genuine-close path: the
# body-closing sentinel, which the stop hook turns into closed-pending-merge and an allowed
# turn end. worker-rotate.sh then starts a fresh session on the same Body with the join note.
# A rotation is not a close of the Body's loop (guard-3479): the loop goes on at once in the
# new session, with no /start. TRIAL GATE: only in a session whose dir holds
# ROTATE_TRIAL_FILENAME; worker-rotate.sh carries the file into the new session.
ROTATE_TRIAL_FILENAME = "rotate-trial"
ROTATE_ARMED_FILENAME = "rotate-armed"
ROTATE_FAILED_FILENAME = "rotate-failed"
ROTATE_AFTER_COMPACTIONS = 2
ROTATE_MARK = "[select-walk] ROTATE (g-353-13568)"
# The one write a held-progress hand-back asks for, as hand_back_unmoved prints it on the
# walk's stderr: (source, goal id, marker). claim_top reads it there.
_HANDBACK_WRITE = re.compile(r"goal-field-append\.sh --source (\S+) (\S+) progress_note (handback-\S+) ")
HARNESS_TRANSCRIPTS_DIR = Path("/etc/zakcode/transcripts")
_ROTATE_HELPER = Path(__file__).resolve().parent / "worker-rotate.sh"
_CLOSE_SENTINEL = "body-closing"


def session_compactions(sid, transcripts_dir=None):
    """Compaction boundaries in session `sid`'s harness transcript; None when none can be read."""
    n, found = 0, False
    tdir = HARNESS_TRANSCRIPTS_DIR if transcripts_dir is None else transcripts_dir
    for fp in sorted(Path(tdir).glob(f"{sid}*.jsonl")):
        found = True
        try:
            with open(fp, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if '"compact' not in line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if (isinstance(r, dict) and r.get("type") == "system"
                            and "compact" in str(r.get("subtype") or "")):
                        n += 1
        except OSError:
            return None
    return n if found else None


def rotation_decision(session_dir, sid, held, transcripts_dir=None,
                      after=ROTATE_AFTER_COMPACTIONS):
    """(verdict, compactions) for the walk. Only 'rotate' starts one; 'armed' means one is
    under way. 'off' no trial file; 'held' the session holds a goal or the store gave no
    answer; 'stopped' an operator stop is armed; 'failed' a rotation of this session was
    called off; 'unreadable' no transcript to count; 'below' fewer compactions than `after`."""
    d = Path(session_dir)
    if not (d / ROTATE_TRIAL_FILENAME).is_file():
        return "off", None
    if held != []:
        return "held", None
    if (d / "stop-requested").exists():
        return "stopped", None
    if (d / ROTATE_FAILED_FILENAME).exists():
        return "failed", None
    if (d / ROTATE_ARMED_FILENAME).exists():
        return "armed", None
    n = session_compactions(sid, transcripts_dir)
    if n is None:
        return "unreadable", None
    return ("rotate" if n >= after else "below"), n


def arm_rotation(agent, sid, session_dir, compactions, helper=_ROTATE_HELPER) -> bool:
    """Write rotate-armed and the genuine-close sentinel, then start worker-rotate.sh in its
    own session, so the reaping of the tool call's process group cannot end it (rb-10500).
    True when the helper started. On any failure both files are removed again and the walk
    goes on as before."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    d = Path(session_dir)
    stamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    armed, sentinel = d / ROTATE_ARMED_FILENAME, d / _CLOSE_SENTINEL
    try:
        armed.write_text(json.dumps({"ts": stamp, "compactions": compactions}) + "\n",
                         encoding="utf-8")
        sentinel.write_text(f"worker session rotation {stamp} compactions={compactions}\n",
                            encoding="utf-8")
        with open(d / "rotate.log", "a", encoding="utf-8") as log:
            subprocess.Popen(bash_cmd(str(helper), agent, sid, str(compactions), str(d)),
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True, close_fds=True)
        return True
    except (OSError, ValueError) as exc:
        for p in (sentinel, armed):
            p.unlink(missing_ok=True)
        print(f"[select-walk] session rotation not started ({type(exc).__name__}: {exc}); "
              f"walking as before", file=sys.stderr)
        return False


def write_select_census(census, session_dir) -> None:
    """Record what select-walk showed, for the supply-gap park check.

    Written only into an EXISTING session dir (a bound Body's); never creates one.
    Fail-open: a failed write must not cost the selection, and a missing census
    makes the park refuse, which is the safe direction.
    """
    session_dir = Path(session_dir)
    if not session_dir.is_dir():
        return
    stamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    doc = dict(census, ts=stamp, sid=session_dir.name)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=str(session_dir), prefix=".select-census.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        os.replace(tmp, session_dir / SELECT_CENSUS_FILENAME)
    except OSError as exc:
        if tmp:
            Path(tmp).unlink(missing_ok=True)
        print(f"select-walk: census write skipped ({type(exc).__name__}: {exc})",
              file=sys.stderr)


# PHASE 1 + PHASE 2 IN ONE CALL (fleet manager, 2026-10-29, ). Bodies ran
# the walk and then lost the claim: on 2026-10-29 one Body walked at 13:12 with all 10
# kept rows `undetermined` (Phase 1: claim now, read nothing first), made about 30
# rule reads and no claim, and was parked by the loop-exhaustion fence after 4.7 h
# with no goal activity; another had gone 12.3 h. `claim-top` runs ONE walk (the
# selector is not idempotent, guard-2331, so never a second) and then the claim
# wrapper on the kept rows in rank order, passing the --deviation code the scorer
# gate asks for when the claim is not its top pick. Nothing is reimplemented: the
# walk is select-walk and the claim is aspirations-claim.sh, each run as Phase 1 and
# Phase 2 run them.
_CLAIM = Path(__file__).resolve().parent / "aspirations-claim.sh"
_CLAIM_HOLDER_CODES = ("already_claimed", "same_agent_other_session")  # another session has it
# it closed since the walk (recurring_not_due: a recurring close resets it to pending;
# defer_or_precondition_unmet: a defer/precondition pair was stored after the walk
# ranked the goal, )
_CLAIM_GONE_CODES = ("goal_terminal", "goal_not_found", "recurring_not_due",
                     "defer_or_precondition_unmet")
_CLAIM_ROLE_CODES = ("role_reducer_only",)  # the wrapper's role pre-check: stamped since the walk
# Not this box's or this lane's to claim, so the next row is tried (). no_claim: the agent
# queue's runner claim is on another box (STRUCTURAL: the daemon's write fence refuses every retry
# from here). cross_lane_refused / lane_pin_refused: the goal is routed to another agent, or lies
# outside the lane pinned for this one, and only an override claims past either, which claim-top
# never passes. Stopping on them ended the walk with claimable rows untried below it (measured
# 2026-11-22, ; and 2026-11-25, a worker box whose walk led with four agent rows).
# independent_read_refused: the daemon's independent-read gate () refuses alpha on a goal
# tagged independent-read, and the walk keeps such a goal, so alpha stopped on it with its workers
# idle and every row below untried (research desk, 2026-12-13). Another lane claims it.
_CLAIM_NOT_MINE_CODES = ("no_claim", "cross_lane_refused", "lane_pin_refused",
                         "independent_read_refused")
# A claim refused with write_failed because the world store's write lock was not acquired in time
# wrote nothing (the claim endpoint takes that lock before it reads or writes, and a same agent+sid
# re-claim is idempotent): it is load, not a verdict, so the same row is tried again. Measured
# 2026-11-22 23:26-23:34Z: three such refusals in a row sent a Body off reading the lock code for
# 25+ min (; rb-1246 and rb-2631 prescribe the re-run).
_CLAIM_LOCK_RETRIES = 2
_CLAIM_LOCK_RETRY_WAIT_S = 15
# One claim wrapper run. The wrapper's own wait on its pre-claim pull (CLAIM_PULL_WAIT_S,
# 300 s by default, ) ends well inside it, so this is the backstop.
_CLAIM_TIMEOUT_S = 600
_CLAIM_TIMED_OUT = 124
_LOCK_TIMEOUT_MARK = "Could not acquire lock"


def _walk_once(top, agent):
    """(rc, stdout, stderr) of one select-walk, as worker-loop Phase 1 runs it."""
    argv = [sys.executable, str(Path(__file__).resolve()), "select-walk", "--top", str(top)]
    if agent:
        argv += ["--agent", agent]
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=2100)
    return proc.returncode, proc.stdout, proc.stderr


def _claim_once(goal_id, agent, source, deviation, allow_early=None):
    """(rc, stdout, stderr) of one aspirations-claim.sh run, as worker-loop Phase 2 runs it.
    rc is _CLAIM_TIMED_OUT when the run passed _CLAIM_TIMEOUT_S and was stopped.

    allow_early (g-370-12306): the stated reason that lets a recurring goal whose
    interval has NOT elapsed be claimed anyway — the daemon refuses such a claim
    409 recurring_not_due unless allow_early is set. Only claim_top passes it, and
    only after the board shows an OPEN, unstarted merge TURN for the goal (the
    reason string names that TURN)."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    args = [goal_id, agent, "--source", source, "--start"]
    if deviation:
        args += ["--deviation", deviation]
    if allow_early:
        args += ["--allow-early", allow_early]
    # Into files, never pipes: a pipe stays open while any grandchild holds it (the
    # pull's git), and on Windows a timeout then returns only after it (guard-4375).
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out, \
            tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as err:
        try:
            rc = subprocess.run(bash_cmd(str(_CLAIM), *args), stdout=out, stderr=err,
                                timeout=_CLAIM_TIMEOUT_S).returncode
        except subprocess.TimeoutExpired:
            rc = _CLAIM_TIMED_OUT
        out.seek(0)
        err.seek(0)
        return rc, out.read(), err.read()


def _refusal_code(text):
    """The daemon's error code in a refused claim ({"error": "<code>", ...}), or None:
    a scorer-gate refusal carries no JSON, only its own text."""
    m = re.search(r'"error"\s*:\s*"([a-z_]+)"', text or "")
    return m.group(1) if m else None


def _lock_timeout(cout, cerr):
    """True when a refused claim is the world store lock's acquire timeout: nothing was written."""
    return ((_refusal_code(cerr) or _refusal_code(cout)) == "write_failed"
            and _LOCK_TIMEOUT_MARK in (cerr or "") + (cout or ""))


def _read_json_doc(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _resume_if_parked(agent, sid):
    """worker-loop Phase 2: on a parked Body the claim IS the resume, before any
    execution. `body-manifest.py resume` answers 'not-parked' and writes nothing on a
    Body that is not parked; the stop-reason --clear follows only a real resume, as
    Phase 2 pairs them (the --clear is the half that is easy to drop).

    Returns the word `resume` answered, or None when it did not run: body-manifest.py
    park-due resumes a Body that holds a goal through this same pair (g-115-14761)."""
    if not sid:
        return None
    here = Path(__file__).resolve().parent
    said = None
    try:
        proc = subprocess.run([sys.executable, str(here / "body-manifest.py"), "resume",
                               "--sid", sid, "--agent", agent],
                              capture_output=True, text=True, timeout=120)
        said = (proc.stdout.strip().splitlines() or [f"rc={proc.returncode}"])[-1]
        print(f"[worker_execute] body-manifest resume: {said}", file=sys.stderr)
        if said == "resumed":
            proc = subprocess.run([sys.executable, str(here / "stop-reason-record.py"), "--clear",
                                   "--agent", agent], capture_output=True, text=True, timeout=120)
            print(f"[worker_execute] stop-reason-record --clear: rc={proc.returncode}",
                  file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[worker_execute] resume did not finish ({exc}): before executing, run worker-loop "
              f"Phase 2's two resume lines yourself", file=sys.stderr)
    return said


def _stamp_held_claims(agent, sid, held):
    """Stamp the Body's progress + claim ledger for a held claim that landed after a
    WRITE OUTCOME UNKNOWN, so the HELD recovery path records the claim the way the
    commit path does (g-374-2643).

    The claim wrapper stamps every goal it commits (aspirations-claim.sh), but a claim
    whose POST returns an unknown outcome and lands anyway never reaches that stamp; the
    next claim-top recovers it through its HELD branch, and until this helper ran the
    Body's claim ledger and progress file stayed behind. With a full capture lane the
    unflagged captures for that goal are then evicted (only ledger goals are protected),
    and heartbeat-tick publishes a stale last_progress_at.

    Stamps ONLY ids absent from the ledger: the ledger only grows, so a stamp on every
    pass would move the progress time on a claim the Body already recorded, making the
    stamp meaningless. Fail-open — a stamp failure must never fail the HELD print, which
    is the recovery signal the loop reads."""
    if not sid or not held:
        return
    try:
        import body_progress
        ledger = agent_session_dir(agent, sid) / body_progress.CLAIMS_FILENAME
        have = set()
        try:
            have = {line.strip() for line in ledger.read_text(encoding="utf-8").splitlines()
                    if line.strip()}
        except (OSError, ValueError):
            have = set()
        for row in held:
            gid = str(row.get("goal_id") or "")
            if not gid or gid in have:
                continue
            body_progress.stamp(agent, sid, "claim", goal=gid)
    except (OSError, ValueError) as exc:
        print(f"[worker_execute] held-claim stamp skipped ({exc}): the HELD line below still "
              f"stands, but this Body's progress/ledger may read stale until the next commit "
              f"or resume", file=sys.stderr)


def claim_top(top, agent, sid, dry_run=False) -> int:
    """Walk once, then claim the first kept row the claim wrapper accepts.

    The deviation code for a row that is not the scorer's top (scorer-verdict.json,
    which the walk's own selector run just wrote) follows WHY the top is not taken:
    the walk dropped it (reducer-only) -> self-abstention; the walk yielded it to
    faster sessions -> no code, the census sanctions it (pace-yield); another
    session holds it -> partner-claim; it closed since the walk -> no-goals-rebound;
    this box or this lane may not claim it (_CLAIM_NOT_MINE_CODES) -> self-abstention,
    as the walk's own drop. No verdict -> no code (the gate fails open). Any other
    refusal stops the call, so no code is ever guessed and force-override is never
    used (guard-5817).

    stdout ends with exactly one line: CLAIMED <id> (rc 0), HELD <ids> (rc 0, this
    session already holds them), WOULD-CLAIM <id> ... (rc 0, --dry-run), NO-CLAIM
    <reason> (rc 1), or NO-CLAIM for a failed walk (rc 3, a plumbing fault). Before
    CLAIMED or HELD, a parked Body is resumed (worker-loop Phase 2).
    """
    rc, out, err = _walk_once(top, agent)
    # : the walk's banners used to print here, FIRST, so a combined (2>&1) output past
    # the harness's 30,000-char cut showed the banners in its first 2,000 and hid the verdict line
    # (last on stdout). Buffer them and emit AFTER the verdict in `finally`, so the verdict is the
    # first thing in the merged stream. stdout is untouched (the banners were never on it), so the
    # byte-identical-stdout and last-line contracts hold. See the test's ordering pin.
    banners = err.rstrip("\n")
    try:
        return _claim_top_after_walk(top, agent, sid, dry_run, rc, out, banners)
    finally:
        if banners:
            sys.stdout.flush()
            print(banners, file=sys.stderr)
            sys.stderr.flush()


def _claim_top_after_walk(top, agent, sid, dry_run, rc, out, banners):
    """The body of claim-top once the walk has returned: claim the first kept row the wrapper
    accepts. Split out so claim-top's `finally` can emit the buffered walk banners AFTER the
    verdict line (g-353-13698); `banners` is the walk's stderr, already rstripped."""
    if rc != 0:
        print(f"NO-CLAIM select-walk exited {rc}: a plumbing fault, not an empty queue "
              f"(its stderr is above); run claim-top again")
        return 3
    try:
        rows = json.loads(out)
    except ValueError:
        rows = None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        print(f"NO-CLAIM select-walk printed no row list ({len(out)} bytes of stdout); "
              f"run claim-top again")
        return 3
    # A walk that handed a goal back asks for one line on it first. A claim in the same call
    # ends this output on CLAIMED <next>, the line worker-loop Phase 1 follows, and the line is
    # never written (2026-11-29: two hand-backs went straight to the next goal's entry-brief).
    # So this call claims nothing and the write is the last line; the next claim-top claims.
    owed = _HANDBACK_WRITE.findall(banners or "")
    if owed:
        writes = "; ".join(f"bash core/scripts/goal-field-append.sh --source {src} {gid} progress_note "
                           f"{mark} \"<what you found; what is next>\"" for src, gid, mark in owed)
        print(f"NO-CLAIM HANDBACK {','.join(gid for _, gid, _ in owed)}: this walk handed it back, "
              f"and one write on it is yours before any new claim: {writes}. Then run claim-top "
              f"again: it claims the next goal")
        return 1
    held = [r for r in rows if r.get("verdict") == "held"]
    if held:
        print(out.strip())
        for r in held:
            gid = str(r.get("goal_id"))
            hint = "" if r.get("recurring") else landed_hint(gid)
            if hint:
                print(hint)
            turn_hint = _turn_open_hint(gid)
            if turn_hint:
                print(turn_hint)
        if not dry_run:
            _stamp_held_claims(agent, sid, held)
            _resume_if_parked(agent, sid)
        print("HELD " + ",".join(str(r.get("goal_id")) for r in held))
        return 0
    if not rows:
        if ROTATE_MARK in (banners or ""):
            print("NO-CLAIM ROTATE: this session is ending for a fresh one on this Body "
                  "(g-353-13568); end this turn now, claim nothing and do not park")
            return 1
        print("NO-CLAIM the walk kept no row a worker may take (its census line is above)")
        return 1
    verdict = _read_json_doc(agent_state_dir(agent) / "scorer-verdict.json")
    scorer_top = str((verdict or {}).get("top_goal_id") or "").strip() or None
    census = _read_json_doc(agent_session_dir(agent, sid) / SELECT_CENSUS_FILENAME) if sid else None
    order = list(rows)
    divergence = None  # the code a non-top row needs; set before any such row is tried
    if scorer_top is None:
        divergence = ""
    elif scorer_top in {r.get("goal_id") for r in rows}:
        order.sort(key=lambda r: r.get("goal_id") != scorer_top)  # the top first, then rank order
    elif (census or {}).get("scorer_top") == scorer_top and census.get("scorer_top_yielded") is True:
        divergence = ""
    else:
        divergence = "self-abstention"
    refused = []
    for row in order:
        goal_id, source = str(row.get("goal_id")), row.get("source") or "world"
        code = "" if goal_id == scorer_top else divergence
        if dry_run:
            print(f"WOULD-CLAIM {goal_id} --source {source}" + (f" --deviation {code}" if code else ""))
            return 0
        crc, cout, cerr = _claim_once(goal_id, agent, source, code)
        for _ in range(_CLAIM_LOCK_RETRIES):
            if crc == 0 or not _lock_timeout(cout, cerr):
                break
            print(f"[worker_execute] claim of {goal_id}: the world store's write lock was busy "
                  f"(write_failed, nothing claimed); retrying in {_CLAIM_LOCK_RETRY_WAIT_S}s",
                  file=sys.stderr)
            time.sleep(_CLAIM_LOCK_RETRY_WAIT_S)
            crc, cout, cerr = _claim_once(goal_id, agent, source, code)
        if cerr:
            print(cerr.rstrip("\n"), file=sys.stderr)
        if crc == 0:
            hint = "" if row.get("recurring") else landed_hint(goal_id)
            # : a goal claimed anew while its merge TURN is open is told so here, as a
            # held one is in the HELD branch above. A recurring goal holds no TURN: no board read.
            turn_hint = "" if row.get("recurring") else _turn_open_hint(goal_id)
            plan = NEW_UNIT_PLAN_LINE.format(gid=goal_id)
            if cout.strip():
                # The record gets the room the lines already known take off ENTRY_BRIEF_TARGET,
                # so the cut never takes the CLAIMED line (see ENTRY_BRIEF_TARGET).
                room = ENTRY_BRIEF_TARGET - sum(len(s) + 1 for s in (banners, cerr, hint, turn_hint, plan) if s)
                print(_claim_output(cout.strip(), source, room))
            if hint:
                print(hint)
            if turn_hint:
                print(turn_hint)
            _resume_if_parked(agent, sid)
            print(plan)
            print(f"CLAIMED {goal_id}")
            return 0
        why = _refusal_code(cerr) or _refusal_code(cout)
        # Open-turn early allowance (): the daemon refuses a recurring
        # goal whose interval has not elapsed with 409 recurring_not_due unless
        # allow_early is set. When the board shows an OPEN, unstarted merge TURN
        # for the goal — the event Half 1 of the fix admits on the selector side —
        # retry the SAME row once with --allow-early naming that TURN. Without
        # this the claim is refused at the chokepoint and the walk moves on, which
        # is how the PR 1445 TURNs lapsed unstarted (, measured
        # 2026-12-13). Best-effort: no open TURN -> fall through to the normal
        # refusal handling exactly as before.
        if why == "recurring_not_due":
            early = _open_turn_allow_early_reason(goal_id)
            if early:
                print(f"[worker_execute] claim of {goal_id}: recurring_not_due, but an open "
                      f"merge TURN names it — retrying once with --allow-early", file=sys.stderr)
                crc, cout, cerr = _claim_once(goal_id, agent, source, code, allow_early=early)
                for _ in range(_CLAIM_LOCK_RETRIES):
                    if crc == 0 or not _lock_timeout(cout, cerr):
                        break
                    time.sleep(_CLAIM_LOCK_RETRY_WAIT_S)
                    crc, cout, cerr = _claim_once(goal_id, agent, source, code,
                                                  allow_early=early)
                if cerr:
                    print(cerr.rstrip("\n"), file=sys.stderr)
                if crc == 0:
                    hint = "" if row.get("recurring") else landed_hint(goal_id)
                    plan = NEW_UNIT_PLAN_LINE.format(gid=goal_id)
                    if cout.strip():
                        room = ENTRY_BRIEF_TARGET - sum(len(s) + 1 for s in (banners, cerr, hint, plan) if s)
                        print(_claim_output(cout.strip(), source, room))
                    if hint:
                        print(hint)
                    _resume_if_parked(agent, sid)
                    print(plan)
                    print(f"CLAIMED {goal_id}")
                    return 0
                why = _refusal_code(cerr) or _refusal_code(cout)
        # Both end the walk with their own line: the next row would meet the same pull, and a
        # stopped wrapper may already have claimed ().
        if why == "claim_pull_running":
            print(f"NO-CLAIM {goal_id}: the pre-claim pull is still running, so nothing was claimed. "
                  f"Run claim-top again: it waits on that pull and starts no second one")
            return 1
        if crc == _CLAIM_TIMED_OUT:
            print(f"NO-CLAIM {goal_id}: aspirations-claim.sh ran past {_CLAIM_TIMEOUT_S} s and was "
                  f"stopped, so whether it claimed is unknown. Run claim-top again: a claim that "
                  f"landed shows as HELD")
            return 1
        refused.append(f"{goal_id} {why or f'rc={crc}'}")
        if why in _CLAIM_HOLDER_CODES:
            if goal_id == scorer_top:
                divergence = "partner-claim"
            continue
        if why in _CLAIM_GONE_CODES:
            if goal_id == scorer_top:
                divergence = "no-goals-rebound"
            continue
        if why in _CLAIM_ROLE_CODES:
            if goal_id == scorer_top:
                divergence = "self-abstention"  # the walk would have dropped it, as above
            continue
        if why in _CLAIM_NOT_MINE_CODES:
            if goal_id == scorer_top:
                divergence = "self-abstention"  # a capability mismatch, as the walk's own drop
            continue
        if _lock_timeout(cout, cerr):
            print(f"NO-CLAIM {goal_id} was refused (write_failed: the world store's write lock stayed "
                  f"busy through {1 + _CLAIM_LOCK_RETRIES} tries, so nothing was claimed). That is fleet "
                  f"load, not a fault to investigate: run claim-top again in a minute")
            return 1
        print(f"NO-CLAIM {goal_id} was refused ({why or f'aspirations-claim.sh exited {crc}'}); "
              f"its reason is above")
        return 1
    print(f"NO-CLAIM every kept row was refused ({'; '.join(refused)}): run claim-top --top 40")
    return 1


def _tree_lock_check(run=None) -> dict:
    """`tree-lock.sh check --project-root <git toplevel> --json` -> {rc, state, reason}.
    rc 1 (a PEER holds) is the only defer; every other rc proceeds, your OWN lock
    included (g-115-8957, core/config/rationale/suite-run-voided-by-loop-merge.md)."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    run = run or subprocess.run
    try:
        top = run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                  text=True, timeout=30).stdout.strip() or os.getcwd()
        proc = run(bash_cmd(str(Path(__file__).resolve().parent / "tree-lock.sh"), "check",
                            "--project-root", top, "--json"),
                   capture_output=True, text=True, timeout=60)
        info = json.loads(proc.stdout) if proc.stdout.strip() else {}
        return {"rc": proc.returncode, "state": info.get("state"), "reason": info.get("reason")}
    except Exception as exc:  # noqa: BLE001 -- an unread lock never defers the commit
        return {"rc": None, "error": f"{type(exc).__name__}: {exc}"}


def carry_check(classes, wm_path=None, main=None, lock=None, goal=None) -> int:
    """worker-loop Phase 3.7 + the 3.8 lock read in one call: prints each verb's own
    output, then one JSON line, and returns check-outputs' rc when it is non-zero
    (1 STRANDED: hold the goal; 2 unknown class), else the side-commit check's
    (1 stranded commits: hold the goal; 3 unchecked: act on it), else
    check-capture-carrier's (1 undelivered / 3 unchecked: act on it, never hold)."""
    import contextlib
    import io
    main = main or _main
    lock = lock or _tree_lock_check
    out = {}
    for name, argv in (("outputs", ["check-outputs", *classes]),
                       ("capture", ["check-capture-carrier"]
                        + (["--wm-path", wm_path] if wm_path else []))):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(argv)
        text = buf.getvalue()
        print(text, end="")
        out[name] = {"rc": rc, "detail": text.strip().splitlines()}
    # Side-commit stranding (): only when a git-carried HEAD class is named.
    # The claim-time window comes from the goal's claimed_at (--goal). Without it an old
    # branch and another session's worktree look like this unit's work, and the advice
    # below would have a worker merge them: name them, never hold the goal for them.
    git_classes = [c for c in set(classes)
                   if OUTPUT_CLASS_CARRIERS.get(c)
                   and OUTPUT_CLASS_CARRIERS[c].kind == GIT_REF
                   and c in _HEAD_CARRIER_CLASSES]
    if git_classes:
        since = None
        if goal:
            since = _goal_claimed_at(goal)
        stranded, head = side_commit_stranding(since=since, goal=goal)
        if stranded is None:
            out["side-commits"] = {"rc": 3, "detail": [f"could not check: {head}"]}
        elif stranded and not since:
            out["side-commits"] = {"rc": 3, "detail": [
                "the goal's claim time is not known (--goal <id>): these may be older, or another "
                "session's; bring over only what this unit made"] + stranded}
            stranded = []
        elif stranded:
            out["side-commits"] = {"rc": 1, "detail": stranded}
        else:
            out["side-commits"] = {"rc": 0, "detail": []}
        if stranded:
            for s in stranded:
                print(f"SIDE-COMMIT STRANDED: {s} -- not in HEAD and on no remote, so no carrier ref "
                      f"({', '.join(git_classes)}) carries it. Commit it onto HEAD "
                      f"(git merge / cherry-pick / re-commit) or push it, then "
                      f"re-check. DO NOT report this work unit complete.", file=sys.stderr)
    out["lock"] = lock()
    out["commit"] = "defer" if out["lock"].get("rc") == 1 else "allowed"
    print(json.dumps(out))
    side_rc = out.get("side-commits", {}).get("rc", 0) if git_classes else 0
    return out["outputs"]["rc"] or side_rc or out["capture"]["rc"]


def _goal_claimed_at(goal_id):
    """The goal's claimed_at as an ISO string, or None when the store gives no answer or
    no date (carry_check then names what it finds and holds nothing). Of several records
    with this id (both queues can hold it, a rehome leaves a pointer) the claimed one
    counts, and of two claimed ones this session's."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv
    try:
        proc = subprocess.run(bash_cmd(str(_ASPIRATIONS_QUERY), "--goal-field", "id",
                                       goal_id, "--full"),
                              capture_output=True, text=True, timeout=300)
        records = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    from _dt import parse_naive_iso
    claimed = [r for r in (records if isinstance(records, list) else [])
               if isinstance(r, dict) and parse_naive_iso(r.get("claimed_at"))]
    sid = os.environ.get("MIND_SID")
    pick = [r for r in claimed if sid and r.get("claimed_by_sid") == sid] or claimed
    return str(pick[0]["claimed_at"]) if len(pick) == 1 else None


def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Worker-body execution contract (Phase 2A, asp-306).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("phases", help="print the worker's simplified phase sequence")
    sub.add_parser("reducer-only-phases", help="print the phases a worker skips")
    sp = sub.add_parser("should-run-phase",
                        help="exit 0 (+print 'run') if a worker runs <phase>, else exit 1 (+'skip')")
    sp.add_argument("phase")
    wp = sub.add_parser("wm-path", help="print the worker's WM target path")
    wp.add_argument("--agent", default=AGENT_NAME or "")
    wp.add_argument("--unit-key", default=None)
    sub.add_parser("lifecycle",
                   help="print the session-lifecycle disposition table (one row per stage)")
    sub.add_parser("lifecycle-gaps",
                   help="exit 0 (+'complete') if every lifecycle stage is declared, "
                        "else exit 1 (+one line per gap)")
    sub.add_parser("carriers",
                   help="print the output-class carrier table (one row per class)")
    sub.add_parser("carrier-gaps",
                   help="exit 0 (+'complete') if every output class declares a carrier, "
                        "else exit 1 (+one line per gap)")
    sub.add_parser("unreachable",
                   help="print output classes that reach the reducer via NOTHING; "
                        "exit 1 when any exist, 0 (+'none') when all are carried")
    p_chk = sub.add_parser("check-outputs",
                           help="given the output classes THIS work unit produced, "
                                "exit 1 if any cannot reach the reducer (the "
                                "worker-loop Phase 3.7 gate), 0 if all are carried, "
                                "2 on an unknown class")
    p_chk.add_argument("classes", nargs="+",
                       help=f"one or more of: {', '.join(CANONICAL_OUTPUT_CLASSES)}")
    p_chk.add_argument("--verify-delivery", action="store_true",
                       help="for git-ref-carried classes, ALSO check the remote ref "
                            "actually equals local HEAD (exit 1 if it does not). "
                            "Run this AFTER iteration-push.sh --push-worker-ref, never "
                            "before: at Phase 3.7 the push has not happened yet and HEAD "
                            "is legitimately ahead of the ref, so it would always fire. "
                            "Without this flag the check reads the carrier TABLE only "
                            "and says so (g-115-6368).")
    # A SEPARATE verb, not a check-outputs class or flag: the fast lane is not an
    # output class (the Body WM still carries every capture at close), and its
    # pushes happen DURING Phases 3.5-3.66, while --verify-delivery is contracted
    # to run after the Phase 3.8 push. One flag with two timing contracts would
    # be right at one moment and wrong at the other.
    p_cap = sub.add_parser("check-capture-carrier",
                           help="is every capture this Body flagged since its fork "
                                "in the STORE copy of its fast-lane carrier? exit 0 "
                                "delivered or nothing to deliver, 1 undelivered, 3 "
                                "could not check (worker-loop Phase 3.7, g-115-9852)")
    p_cap.add_argument("--wm-path", default=None,
                       help="the Body WM to check (default: $BODY_WM_PATH, else "
                            "this agent and SID's worker_wm_path)")
    # carry-check (worker-loop Phase 3.7 + the lock read that opens 3.8): the two
    # verbs above plus `tree-lock.sh check`, in one call. It runs THEIR code (via
    # _main), never a copy (guard-2676), so each keeps its own rc table and its
    # stderr remedy text. The commit and iteration-push.sh --push-worker-ref stay
    # the caller's own calls: the commit sits between this and the push.
    p_cc = sub.add_parser("carry-check",
                          help="Phase 3.7 + 3.8 lock gate: check-outputs <classes>, "
                               "check-capture-carrier, side-commit stranding, tree-lock "
                               "check. Exit = check-outputs' rc if non-zero, else the "
                               "side-commit check's, else check-capture-carrier's; the "
                               "JSON's commit says defer only when a PEER holds the "
                               "tree lock")
    p_cc.add_argument("classes", nargs="+",
                      help=f"one or more of: {', '.join(CANONICAL_OUTPUT_CLASSES)}")
    p_cc.add_argument("--wm-path", default=None, help="as check-capture-carrier --wm-path")
    p_cc.add_argument("--goal", default=None,
                      help="the goal this unit claims (g-306-879): its claimed_at is "
                           "the claim-time window for the side-commit check. Without it "
                           "the check names what it finds (rc 3) and holds nothing")
    # The side-commit stranding check as its own verb (): the carrier table
    # and git_ref_delivery both answer questions about a ref that is EXPECTED to exist;
    # neither asks whether the unit's commits ever entered HEAD at all. A commit made
    # on a side branch or a separate worktree HEAD is in no carrier, so the table says
    # carried, the push says success, and the work never arrives (measured: 81bff6d4f4,
    # ~11 h on no remote ref while releases read done). Exit 1 stranded / 0 clean /
    # 3 could not check.
    p_sc = sub.add_parser("check-side-commits",
                          help="local commits made since this unit's claim that neither "
                               "HEAD nor a remote holds (side branches and detached "
                               "worktree HEADs alike): exit 1 stranded, 0 clean, 3 could "
                               "not check (g-306-879)")
    p_sc.add_argument("--goal", default=None,
                      help="goal id whose claimed_at windows the check (else every "
                           "local ref is examined)")
    p_sc.add_argument("--since", default=None,
                      help="ISO 8601 claim-time override (commits older are ignored)")
    p_sc.add_argument("--repo", default=None,
                      help="repo to examine (default: this framework checkout)")
    p_skill = sub.add_parser("skill-eligible",
                             help="exit 0 (+'eligible') if a WORKER Body may claim a "
                                  "goal carrying <skill>, exit 1 (+'reducer-only') if "
                                  "that skill IS a reducer-only lifecycle stage "
                                  "(worker-loop Phase 1 gate)")
    # REMAINDER, not "*", and the smoke test is what forced it: the PRODUCTION
    # arg shape is the goal record's skill field verbatim -- "/replay
    # --sharp-wave" -- and under nargs="*" argparse claims "--sharp-wave" as an
    # unknown OPTION and exits 2 on the one input this command exists to judge
    # (guard-920: replicate the literal production arg shape, not the
    # contract-ideal one). REMAINDER takes everything after the subcommand
    # verbatim, so both the quoted single-arg form and the bare multi-token form
    # work.
    p_skill.add_argument("skill", nargs=argparse.REMAINDER, default=[],
                         help="the goal's skill field, args and all "
                              "(e.g. /replay --sharp-wave); empty means no skill")
    p_goal = sub.add_parser("goal-eligible",
                            help="exit 0 (+'eligible') if a WORKER Body may claim a "
                                 "goal, reading the GOAL-level executable_by_role "
                                 "declaration first and falling back to the "
                                 "skill-keyed bridge (g-115-7372). Answers for the "
                                 "~98%% of candidates that carry no skill. With "
                                 "--source agent, also answers reducer-only on a "
                                 "box that does not hold the agent's runner claim "
                                 "(g-306-524).")
    p_goal.add_argument("--role", default=None,
                        help="the goal's executable_by_role field verbatim "
                             "(worker|reducer|any); omit when unset")
    p_goal.add_argument("--source", default=None,
                        help="the scored row's source field (world|agent|cross-agent:"
                             "<owner>); omit when the row was read without it. "
                             "Only 'agent' fires the claim-holding gate; a "
                             "cross-agent:<owner> row is NOT this worker's queue, "
                             "so pass its <owner> via --agent")
    p_goal.add_argument("--agent", default=None,
                        help="the agent whose queue the goal belongs to (the "
                             "row's intended/owning agent). Defaults to this "
                             "session's agent; name it explicitly when judging "
                             "a cross-agent:<owner> row (g-306-524)")
    # REMAINDER for the same guard-920 reason as skill-eligible above: the
    # production arg shape is the skill field verbatim, args and all. --role /
    # --source / --agent must all precede it, because REMAINDER swallows
    # everything from the first positional onward.
    p_goal.add_argument("skill", nargs=argparse.REMAINDER, default=[],
                        help="the goal's skill field, args and all; empty means no skill")
    p_claim = sub.add_parser("claim-role-recheck",
                             help="re-run the role gate against a CLAIM RESPONSE "
                                  "-- the fresh full record -- closing the TOCTOU "
                                  "between a stale scored-row snapshot and a later "
                                  "marking (g-306-449)")
    # WHY THIS EXISTS AS A SECOND CALL SITE. `goal-eligible` above judges a
    # candidate at SELECT time from the SCORED ROW. On a worker that row's
    # `executable_by_role` is null for EVERY candidate it can ever see:
    # goal-selector sets `_skip_reducer_only = (_role != ROLE_REDUCER)` and drops
    # reducer-only rows before emission, so the select-time gate sits downstream
    # of a filter that already removed everything it could catch. MEASURED
    # 2026-09-05 (alpha): 1859/1859 emitted rows carried the key, 1859
    # null, and 0 of the 42 live goals stamped `reducer` were in the pool -- 27
    # of them with no competing explanation (13 deferred, 2 claimed), against a
    # control in which 88% of comparable unmarked pending goals WERE present.
    # The claim response is therefore the ONLY surface on which a worker can
    # ever observe a `reducer` value, which makes this -- not the select-time
    # call -- the place the goal-level declaration actually binds.
    # The residual risk is real and was observed: a peer write at
    # 2026-09-05T02:38:25 stamped a goal `reducer` while it sat at RANK 1 in a
    # worker's pool, scored under the older null.
    # The claim response is the WHOLE record, verified rather than assumed
    # (same date: 25 keys returned vs 28 in the store record, the only
    # three absent being the query wrapper's own asp_id/goal_id/source, i.e.
    # ZERO goal fields dropped) -- so `executable_by_role` reaches here whenever
    # the goal carries it. guard-4003: a criterion that asks a store for a field
    # it does not carry is unsatisfiable forever and fails as a plausible "not
    # yet"; that probe is what rules it out here.
    p_claim.add_argument("--claim-file", required=True,
                         help="path to the JSON claim response emitted by the "
                              "claim wrapper; '-' reads stdin")
    p_dw = sub.add_parser("deliverable-write",
                          help="exit 0 (+'deliverable') if a store write is the goal's own "
                               "declared deliverable -- its target is NAMED in the goal's "
                               "verification.outcomes -- so a WORKER performs it as Phase-3 "
                               "work; exit 1 (+'reducer-only') for every other store write, "
                               "which is encoding; exit 3 (+'unreadable') when the goal "
                               "cannot be read, which is reducer-only for now. A FIELD "
                               "test, never a judgment (g-115-5582)")
    p_dw.add_argument("--goal", required=True, help="the goal id whose outcomes to read")
    p_dw.add_argument("--target", required=True,
                      help="the path you are about to write, exactly as you will write it")
    p_dw.add_argument("--source", default=None,
                      help="world|agent; needed only when the id exists in both queues")
    sub.add_parser("reducer-only-skills",
                   help="print every skill a worker must not claim, with the "
                        "lifecycle stage each one IS")
    p_walk = sub.add_parser("select-walk",
                            help="worker-loop Phase 1 in one call (g-375-53): the "
                                 "selector's ranking, every row judged by "
                                 "goal-eligible in rank order, reducer-only rows "
                                 "dropped BEFORE the cut to --top N. Prints the "
                                 "kept rows with their verdict and records the "
                                 "census a supply-gap park checks. A goal this "
                                 "session already holds comes back alone, verdict "
                                 "'held', with no walk (g-115-13227)")
    p_walk.add_argument("--top", type=int, required=True)
    p_walk.add_argument("--agent", default=None,
                        help="whose queue; defaults to this session's agent")
    p_ct = sub.add_parser("claim-top",
                          help="worker-loop Phase 1 + Phase 2 in one call: one select-walk, "
                               "then aspirations-claim.sh --start on the kept rows in rank "
                               "order with the --deviation code the scorer gate needs. Last "
                               "line: CLAIMED <id> | HELD <ids> | WOULD-CLAIM <id> | NO-CLAIM "
                               "<reason>")
    p_eb = sub.add_parser("entry-brief",
                          help="print a goal record the way a worker reads it (guard-7076): "
                               f"whole when it prints in {ENTRY_BRIEF_TARGET} chars, else its entry "
                               "brief -- every long field's start and END, each skipped span "
                               "named with the command that prints it. With --field (and "
                               "--range a:b), print that one span exactly as stored")
    p_eb.add_argument("goal_id")
    p_eb.add_argument("--source", default="world", help="world|agent (default world)")
    p_eb.add_argument("--field", default=None, help="print this field alone")
    p_eb.add_argument("--range", default=None,
                      help="a:b -- chars of a text field, entries of a list field")
    p_eu = sub.add_parser("end-unit",
                          help="end the unit this session holds with your work written down "
                               "(2026-12-01): the note goes to the goal's outcome_note, the goal "
                               "is released to the next holder, and this box's walk leaves it "
                               "out for 24 h. The held-progress check's END THIS UNIT names it")
    p_eu.add_argument("goal_id")
    p_eu.add_argument("--source", default="world", help="world|agent (default world)")
    g_eu = p_eu.add_mutually_exclusive_group(required=True)
    g_eu.add_argument("--note", default=None,
                      help="what you did (paths, shas, PRs, posts) and what is next, plain text")
    g_eu.add_argument("--note-file", default=None, help="a file holding that note")
    p_eu.add_argument("--open-run", default=None,
                      help="only when a run you opened for this goal has no end on the board: "
                           "what still runs and until when, what it still needs from a live "
                           "session, where its files and keys are, who posts its start and end")
    p_ct.add_argument("--top", type=int, default=10)
    p_ct.add_argument("--agent", default=None,
                      help="whose queue; defaults to this session's agent")
    p_ct.add_argument("--dry-run", action="store_true",
                      help="print the claim it would make and make none. The walk still "
                           "runs, and a select is not idempotent (guard-2331): it can hand "
                           "back a held goal whose record reserves it for the reducer")
    p_slf = sub.add_parser("skill-ledger-fold",
                          help="merge this agent's skill-ledger carrier shards "
                               "(world/skill-ledgers/<agent>/) into its agent-wide "
                               "skill-invocations.jsonl, exactly once (g-399-01). Runs on the "
                               "box holding the claim (the home machine); idempotent.")
    p_slf.add_argument("--agent", default=None,
                       help="whose agent; defaults to this session's agent")
    args = ap.parse_args(argv)

    if args.cmd == "phases":
        print(" ".join(WORKER_PHASES))
        return 0
    if args.cmd == "reducer-only-phases":
        print(" ".join(sorted(REDUCER_ONLY_PHASES)))
        return 0
    if args.cmd == "should-run-phase":
        run = worker_should_run_phase(args.phase)
        print("run" if run else "skip")
        return 0 if run else 1
    if args.cmd == "wm-path":
        if not args.agent:
            print("error: --agent required (no MIND_AGENT in env)", file=sys.stderr)
            return 2
        print(str(worker_wm_path(args.agent, args.unit_key)))
        return 0
    if args.cmd == "lifecycle":
        for stage in CANONICAL_LIFECYCLE_STAGES:
            d = LIFECYCLE_DISPOSITIONS[stage]
            kind = f"{d.kind}({d.target}"
            kind += f", mode={d.mode})" if d.mode else ")"
            pend = f"  [PENDING {d.pending_goal}]" if d.pending_goal else ""
            print(f"{stage:<24} {kind}{pend}")
        return 0
    if args.cmd == "lifecycle-gaps":
        gaps = lifecycle_gaps()
        if not gaps:
            print(f"complete ({len(set(PHASE_LIFECYCLE_STAGE.values()))} "
                  f"stages expected by live phases, "
                  f"{len(CANONICAL_LIFECYCLE_STAGES)} canonical, "
                  f"{len(LIFECYCLE_DISPOSITIONS)} disposition rows)")
            return 0
        for g in gaps:
            print(g)
        return 1
    if args.cmd == "carriers":
        for cls_name in CANONICAL_OUTPUT_CLASSES:
            c = OUTPUT_CLASS_CARRIERS[cls_name]
            pend = f"  [NO CARRIER -- tracked by {c.pending_goal}]" if c.pending_goal else ""
            print(f"{cls_name:<22} {c.kind}({c.target}){pend}")
        return 0
    if args.cmd == "carrier-gaps":
        gaps = carrier_gaps()
        if not gaps:
            print(f"complete ({len(CANONICAL_OUTPUT_CLASSES)} output classes declared)")
            return 0
        for g in gaps:
            print(g)
        return 1
    if args.cmd == "unreachable":
        rows = unreachable_output_classes()
        if not rows:
            print("none")
            return 0
        for r in rows:
            print(r)
        return 1
    if args.cmd == "check-outputs":
        try:
            stranded = stranded_outputs(args.classes)
        except KeyError as exc:
            print(f"error: {exc.args[0]}", file=sys.stderr)
            return 2
        if not stranded:
            # The carrier TABLE is satisfied, which answers "is there a channel
            # for this class" -- a question about DESIGN.
            #
            # WHY DELIVERY VERIFICATION IS OPT-IN AND NOT THE DEFAULT (measured,
            # ): worker-loop calls this at Phase 3.7, which runs BEFORE
            # Phase 3.8 pushes the carrier. At that moment HEAD is LEGITIMATELY
            # ahead of the ref on every healthy unit -- the push has not happened
            # yet -- so a default-on delivery check reports STRANDED always, and
            # a check that always fires is a check nobody reads. It would also
            # make this CLI's exit code depend on ambient repo state, which is
            # the live-state coupling that makes a test unsatisfiable against any
            # real box.
            #
            # So the default STATES what it checked (the table, not delivery) and
            # --verify-delivery asks the stronger question. Use the flag AFTER
            # the push, never before it.
            n = len(set(args.classes))
            if not getattr(args, "verify_delivery", False):
                print(f"carried ({n} output class(es)) -- carrier TABLE only")
                print(
                    "NOTE: this answers 'is there a channel for this output class', NOT "
                    "'did the artifact land'. For the git-ref classes, re-run with "
                    "--verify-delivery AFTER iteration-push.sh --push-worker-ref.",
                    file=sys.stderr,
                )
                return 0
            verdict, detail = git_ref_delivery(args.classes)
            if verdict == "stranded":
                print(f"STRANDED: {detail}")
                print(
                    "The carrier table has a channel for these classes, but the ref did "
                    "NOT land. DO NOT report this work unit complete: run "
                    "`bash core/scripts/iteration-push.sh --push-worker-ref` and re-check; "
                    "if it still fails, record the stranding in the goal's outcome_note "
                    "and leave the goal in-progress.",
                    file=sys.stderr,
                )
                return 1
            if verdict == "misrouted":
                print(f"MISROUTED: {detail}")
                print(
                    "This box's origin is a store the reducer never reads, so the work cannot "
                    "land however often it is pushed. DO NOT report this work unit complete: "
                    "point origin's push URL (git remote set-url --push origin) at the primary that "
                    "core/config/environments/<ENVIRONMENT_ID>.yaml "
                    "declares (git_primary_remote), push again, and re-check.",
                    file=sys.stderr,
                )
                return 1
            if verdict == "verified":
                print(f"carried ({n} output class(es); git-ref delivery VERIFIED: {detail})")
            elif verdict == "unverified":
                print(f"carried ({n} output class(es)) -- carrier TABLE only")
                print(
                    f"NOTE: git-ref delivery NOT verified ({detail}). This answers "
                    "'is there a channel for this class', not 'did the artifact land'.",
                    file=sys.stderr,
                )
            else:  # "n/a" -- no git-carried class named
                print(f"carried ({n} output class(es))")
            return 0
        # Deliberately loud and prescriptive: the caller is a worker about to
        # report COMPLETE, and the whole defect was that this moment passed in
        # silence. Name the remedy, not just the fault.
        for s in stranded:
            print(s)
        print("DO NOT report this work unit complete -- the artifact cannot reach "
              "the reducer. Record the stranding in the goal's outcome_note and "
              "leave the goal in-progress.", file=sys.stderr)
        return 1
    if args.cmd == "check-capture-carrier":
        wm = args.wm_path or os.environ.get("BODY_WM_PATH", "").strip()
        if not wm:
            agent = os.environ.get("MIND_AGENT") or AGENT_NAME
            sid = os.environ.get("MIND_SID")
            if not agent or not sid:
                print(f"unverified: cannot name this Body's WM (BODY_WM_PATH unset, "
                      f"MIND_AGENT={agent!r}, MIND_SID={sid!r})")
                return 3
            wm = str(worker_wm_path(agent, sid))
        import body_capture_carrier  # lazy: only this verb needs the carrier module
        verdict, detail = body_capture_carrier.verify_delivery(wm)
        print(f"{verdict}: {detail}")
        if verdict == "undelivered":
            # Loud, but it does NOT hold the goal: unlike a stranded output class,
            # these entries still reach the reducer at close via the staged Body WM.
            print(
                "The capture fast lane is NOT delivering. Entries STILL IN this "
                "Body's WM are carried by the staged WM at close; an EVICTED entry "
                "is archived to capture-evictions-archive.jsonl as a RECORD only — "
                "nothing reads that archive, so an eviction is a delivery loss, not "
                "a deferral (g-115-13886). What is broken is delivery BEFORE close, "
                "which is the whole point of load_bearing (guard-6181). Do NOT hold "
                "the goal open for this; check-outputs judges its outputs. DO: (1) "
                "post ONE coordination-board escalation per Body session, because the "
                "capture relay is the broken lane (guard-997): board-post.sh --channel "
                "coordination --type escalation --tags carrier-wedge,body-capture-carrier, "
                "naming the carrier key, the counts above, and the hostname. Read the "
                "board first and skip the post if this SID already escalated. (2) Name "
                "it in this unit's closure narrative. If the local carrier holds the "
                "missing entries, the push is failing; the daemon log names the "
                "exception once per process. If it does not, the local file lost them "
                "too, and no later push can deliver them.",
                file=sys.stderr,
            )
            return 1
        if verdict == "unverified":
            print("NOT an all-clear: the check could not run, so nothing is known "
                  "about delivery. Name it in this unit's closure narrative "
                  "(guard-1760).", file=sys.stderr)
            return 3
        return 0
    if args.cmd == "carry-check":
        return carry_check(args.classes, args.wm_path, goal=args.goal)
    if args.cmd == "check-side-commits":
        since = args.since
        if not since and args.goal:
            if not _GOAL_ID_RE.match(args.goal):
                print(f"usage error: --goal takes a goal id like g-115-5582, not {args.goal!r}",
                      file=sys.stderr)
                return 2
            since = _goal_claimed_at(args.goal)
            if not since:
                print(f"COULD NOT CHECK: the claim time of {args.goal} is not known (or pass --since)")
                return 3
        stranded, head = side_commit_stranding(repo=args.repo, since=since, goal=args.goal)
        if stranded is None:
            print(f"COULD NOT CHECK: {head}")
            print("NOT an all-clear: the check could not run, so nothing is known "
                  "about whether this unit's commits are in HEAD. Name it in this "
                  "unit's closure narrative (guard-1760).", file=sys.stderr)
            return 3
        if stranded:
            for s in stranded:
                print(f"SIDE-COMMIT STRANDED: {s}")
            print(f"{len(stranded)} local ref(s) hold commits made since this unit's claim "
                  f"that are NOT in HEAD and on no remote. No carrier ref carries them. Commit "
                  f"them onto HEAD (git merge / cherry-pick / re-commit) or push them, then "
                  f"re-check. DO NOT report this work unit complete.", file=sys.stderr)
            return 1
        print(f"CLEAN: HEAD ({head[:12]}) or a remote holds this unit's commits.")
        return 0
    if args.cmd == "skill-eligible":
        verdict = skill_eligibility(" ".join(args.skill))
        print(_verdict_word(verdict))
        # The reason goes to stderr so `$(... skill-eligible ...)` captures the
        # one-word verdict cleanly while a human (or a loop transcript) still
        # sees WHY. A silent skip is the half of this fix that would rot.
        print(verdict.reason, file=sys.stderr)
        return 0 if verdict.eligible else 1
    if args.cmd == "goal-eligible":
        # A goal ID in the skill slot is a call-shape error, not a skill: no skill
        # field is a bare goal id, and the bridge's `undetermined` about it read to
        # a worker as "no lifecycle stage" and released a worker-doable goal ().
        if args.skill and _GOAL_ID_RE.match(args.skill[0]):
            print(f"usage error: goal-eligible takes the goal's SKILL field verbatim "
                  f"(e.g. /replay --sharp-wave), not its id ({args.skill[0]!r}). For a "
                  f"goal with no skill pass no positional; omit --role when "
                  f"executable_by_role is unset; every flag goes before the skill.",
                  file=sys.stderr)
            return 2
        verdict = goal_eligibility(" ".join(args.skill), args.role,
                                   source=args.source, agent=args.agent)
        print(_verdict_word(verdict))
        print(verdict.reason, file=sys.stderr)
        return 0 if verdict.eligible else 1
    if args.cmd == "deliverable-write":
        if not _GOAL_ID_RE.match(args.goal):
            print(f"usage error: --goal takes a goal id like g-115-5582, not {args.goal!r}",
                  file=sys.stderr)
            return 2
        repo = repository_file_verdict(args.target)
        if repo is not None:
            # A repository file or an anchor: the answer never depends on the outcomes, so
            # the goal is not read and an unreadable store cannot refuse code ().
            print("deliverable" if repo.deliverable else "reducer-only")
            print(repo.reason, file=sys.stderr)
            return 0 if repo.deliverable else 1
        outcomes, why = goal_outcomes(args.goal, args.source)
        if outcomes is None:
            # FAIL CLOSED, the opposite of claim-role-recheck below: an unreadable goal
            # declares nothing, so the write stays the reducer's. Say so, and say it can
            # be retried: this is not evidence the write is undeclared.
            print("unreadable")
            print(f"{why} -- the goal's verification.outcomes could not be read, so the "
                  f"write is reducer-only for now. Retry once the store answers. "
                  f"(g-115-5582)", file=sys.stderr)
            return 3
        verdict = deliverable_write_verdict(outcomes, args.target)
        print("deliverable" if verdict.deliverable else "reducer-only")
        print(verdict.reason, file=sys.stderr)
        return 0 if verdict.deliverable else 1
    if args.cmd == "claim-role-recheck":
        try:
            raw = (sys.stdin.read() if args.claim_file == "-"
                   else Path(args.claim_file).read_text(encoding="utf-8"))
            record = json.loads(raw)
        except (OSError, ValueError) as exc:
            # FAIL OPEN, deliberately, and say so in the same breath. An
            # unreadable response is a PLUMBING fault, not a role declaration,
            # and this gate must not invent a refusal from one -- the corpus it
            # judges is ~100% unstamped, so a fail-closed default here would
            # fence off nearly every goal a worker could legitimately take
            # (the severity finding a fleet box already made against the fail-closed
            # form of this criterion). Same direction as `undetermined`.
            print("undetermined")
            print(f"claim response at {args.claim_file!r} could not be read as "
                  f"JSON ({exc}) -- the role re-check FAILS OPEN. This is NOT a "
                  f"permit: judge the goal yourself.", file=sys.stderr)
            return 0
        if isinstance(record, list):
            record = record[0] if record else {}
        if isinstance(record, dict) and isinstance(record.get("goal"), dict):
            # The claim endpoint answers {"ok": true, "goal": {...}}: judge the goal, not
            # the envelope, which carries no skill or role, so every live claim read as
            # undetermined and the refusal below never fired (, measured 11-18).
            record = record["goal"]
        if not isinstance(record, dict):
            print("undetermined")
            print(f"claim response is a {type(record).__name__}, not a goal "
                  f"record -- the role re-check FAILS OPEN. Judge it yourself.",
                  file=sys.stderr)
            return 0
        verdict = goal_eligibility(record.get("skill"),
                                   record.get("executable_by_role"))
        print(_verdict_word(verdict))
        print(verdict.reason, file=sys.stderr)
        return 0 if verdict.eligible else 1
    if args.cmd == "reducer-only-skills":
        for skill, stage in sorted(SKILL_LIFECYCLE_STAGE.items()):
            disp = LIFECYCLE_DISPOSITIONS[stage]
            if disp.kind == REDUCER_ONLY_BY_DESIGN:
                print(f"{skill:<32} {stage:<20} {disp.kind}")
        return 0
    if args.cmd == "select-walk":
        # stdout: the kept rows as a JSON list, index 0 the first row a worker
        # may take. stderr: the selector's own banners (minus its slice line,
        # which names a --top this call never asked for), then the census.
        if args.top < 1:
            print("select-walk: --top must be at least 1", file=sys.stderr)
            return 2
        sid = os.environ.get("MIND_SID") or ""
        # A claim this session already holds outranks the whole walk ():
        # no ranking and no census, only the held rows and what to do with them.
        held = held_claims(sid) if sid else []
        _unmoved = []  # the goals the held-progress check hands back in this walk
        if held:
            # Every pass judges what is held, too: a goal its own record reserves for the
            # reducer is handed back here, and with nothing left held the walk runs below.
            held, _handed_back = hand_back_reducer_only(held, sid)
        if held:
            # So is a goal whose record has stood still through compaction after compaction.
            held, _unmoved = hand_back_unmoved(
                held, sid, args.agent or os.environ.get("MIND_AGENT") or AGENT_NAME)
        if held is None:
            print("[select-walk] held-claim check unavailable (aspirations-query gave no "
                  "answer); walking as before. If you claimed a goal earlier in this "
                  "session, work it and do not claim another (g-115-13227)", file=sys.stderr)
        elif held:
            print("[\n" + ",\n".join(json.dumps({k: v for k, v in r.items() if k != "content_fp"},
                                                ensure_ascii=False) for r in held) + "\n]")
            names = ", ".join(f"{r['goal_id']} (claimed {r['claimed_at']})" for r in held)
            print(f"[select-walk] HELD: this session already holds {names}. Work what you "
                  f"hold: do NOT claim another goal and do NOT re-claim a held one. Go to "
                  f"Phase 2.9 with it (re-read it: {_ENTRY_BRIEF_CMD} <goal-id> --source "
                  f"<source>), then execute it. Release any held goal "
                  f"that is not yours to run (aspirations-release.sh <goal-id> --source "
                  f"<source> --reason \"<why>\" --reason-kind <kind>), then run select-walk "
                  f"again (g-115-13227)", file=sys.stderr)
            # A Body that holds its claim skips Phase 2, where on a parked Body the claim
            # IS the resume, so resume it here: 2026-10-29 three Bodies held goals for 3-15 h
            # with their manifests still reading `parked`, ending turns on hourly wakes
            # (). A Body that is not parked answers 'not-parked', nothing written.
            agent = args.agent or os.environ.get("MIND_AGENT") or AGENT_NAME
            if agent:
                _resume_if_parked(agent, sid)
            return 0
        # The unit boundary: this session holds nothing. A session on rotation trial that has
        # compacted enough ends here for a fresh one on this Body ( lever 5), but not
        # in a walk whose held-progress check just handed a goal back: that hand-back asks for
        # one line of what was found first, and "end this turn now" pre-empts it (2026-11-29:
        # handed back 12:42:53Z, rotation armed 12:42:58Z, no line written). The next walk rotates.
        rot_agent = args.agent or os.environ.get("MIND_AGENT") or AGENT_NAME
        if sid and rot_agent and not _unmoved:
            rot_dir = agent_session_dir(rot_agent, sid)
            verdict, ncomp = rotation_decision(rot_dir, sid, held)
            if verdict == "rotate" and arm_rotation(rot_agent, sid, rot_dir, ncomp):
                verdict = "armed"
                print(f"{ROTATE_MARK}: this session has compacted {ncomp} times and holds no "
                      f"goal, so this Body starts a fresh session for its next unit", file=sys.stderr)
            if verdict == "armed":
                print("[]")
                print(f"{ROTATE_MARK}: a fresh session for this Body is starting. Claim nothing, "
                      f"do not park and write no summary: end this turn now. This is not a close "
                      f"of the Body's loop (guard-3479): worker-rotate.sh starts the new session on "
                      f"this Body in a moment, and the loop goes on there", file=sys.stderr)
                return 0
        try:
            rows, selector_err = _ranked_rows()
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            print(f"select-walk: {exc}", file=sys.stderr)
            if getattr(exc, "returncode", None) != SELECTOR_META_NOT_READY:
                return 3
            ranked = _rank_after_meta_init(
                args.agent or os.environ.get("MIND_AGENT") or AGENT_NAME)
            if ranked is None:
                return 3
            rows, selector_err = ranked
        for line in selector_err.splitlines():
            if not line.startswith("[goal-selector] --top "):
                print(line, file=sys.stderr)
        agent = args.agent or os.environ.get("MIND_AGENT") or AGENT_NAME or None
        try:
            # The forecast both walks share (). An import that fails costs the
            # forecast, never the walk: every row is then shown, as before it existed.
            import pace_forecast
            pace = pace_forecast.WalkPace(agent, sid, caller="worker_execute.py select-walk")
        except Exception as exc:  # noqa: BLE001
            print(f"[select-walk] HIGH-goal pace forecast unavailable "
                  f"({type(exc).__name__}: {exc}); every HIGH row is shown", file=sys.stderr)
            pace = None
        # A goal THIS box handed back for an unmoved record (hand_back_unmoved) is not offered
        # here again inside the cooldown: another box may move it. Dropped before the cut, as
        # a locus release is, so claim-top's deviation code reads it as self-abstention.
        cooled = []
        if agent:
            import held_progress
            try:
                here = held_progress.handed_back_here(agent_state_dir(agent), socket.gethostname(),
                                                      held_progress.now_iso())
            except OSError:
                here = set()
            cooled = [r.get("goal_id") for r in rows if r.get("goal_id") in here]
            rows = [r for r in rows if r.get("goal_id") not in here]
        kept, census = worker_view(rows, args.top, agent=agent, pace=pace)
        print("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in kept) + "\n]")
        print(f"[select-walk] showing {len(kept)} of {len(rows)} ranked candidates in the "
              f"scorer's order: eligible {census['eligible']}, undetermined "
              f"{census['undetermined']} (yours to judge); {census['reducer_only_skipped']} "
              f"reducer-only row(s) among the first {census['walked']} dropped BEFORE the "
              f"cut (g-375-53)", file=sys.stderr)
        if census["role_released_skipped"]:
            print(f"[select-walk] dropped too, released on role grounds in the last 24 h "
                  f"(g-375-258): {' '.join(map(str, census['role_released_skipped']))}",
                  file=sys.stderr)
        if census["locus_released_skipped"]:
            print(f"[select-walk] dropped too, released by THIS box with kind locus in the "
                  f"last 24 h (g-115-11081): "
                  f"{' '.join(map(str, census['locus_released_skipped']))}", file=sys.stderr)
        if census["not_due_released_skipped"]:
            import reducer_selection_policy
            print(f"[select-walk] dropped too, released not-due in the last "
                  f"{reducer_selection_policy.NOT_DUE_RELEASE_WINDOW_HOURS:g} h with no later "
                  f"time of its own: {' '.join(map(str, census['not_due_released_skipped']))}",
                  file=sys.stderr)
        if census["other_released_skipped"]:
            import reducer_selection_policy
            print(f"[select-walk] dropped too, released by THIS box with kind other in the "
                  f"last {reducer_selection_policy.OTHER_RELEASE_WINDOW_HOURS:g} h: "
                  f"{' '.join(map(str, census['other_released_skipped']))}", file=sys.stderr)
        if cooled:
            print(f"[select-walk] dropped too, handed back by THIS box's held-progress check in "
                  f"the last {held_progress.COOLDOWN_HOURS:g} h: {' '.join(map(str, cooled))}",
                  file=sys.stderr)
        if census["lane_below_cut"]:
            named = [f"{r['goal_id']} (rank {r['rank']})" for r in census["lane_below_cut"]]
            print(f"[select-walk] in your pinned lane but below the cut, and a supply-gap park "
                  f"must answer each (g-115-16537): {len(named)}: {', '.join(named[:20])}"
                  f"{' ...' if len(named) > 20 else ''}", file=sys.stderr)
        if pace is not None and pace.basis is not None:
            # The walk met a HIGH row, so the forecast ran: say what it decided and why,
            # and record the basis beside the yields it produced ().
            census["pace"] = pace.basis
            print(f"[select-walk] HIGH-goal pace forecast: {pace.basis.get('reason')}; "
                  f"{census['pace_yielded']} HIGH row(s) left to faster sessions, which are "
                  f"not shown and not yours to claim (g-375-152)", file=sys.stderr)
            pace.record(census["forecasts"])
        if sid and agent:
            write_select_census(census, agent_session_dir(agent, sid))
        return 0
    if args.cmd == "claim-top":
        if args.top < 1:
            print("claim-top: --top must be at least 1", file=sys.stderr)
            return 2
        agent = args.agent or os.environ.get("MIND_AGENT") or AGENT_NAME
        if not agent:
            print("claim-top: no agent (--agent, or MIND_AGENT in env)", file=sys.stderr)
            return 2
        return claim_top(args.top, agent, os.environ.get("MIND_SID") or "", args.dry_run)
    if args.cmd == "end-unit":
        note = args.note
        if args.note_file:
            try:
                note = Path(args.note_file).read_text(encoding="utf-8")
            except OSError as exc:
                print(f"end-unit: cannot read --note-file ({exc}); nothing written",
                      file=sys.stderr)
                return 2
        return end_unit(args.goal_id, args.source, note, os.environ.get("MIND_SID") or "",
                        os.environ.get("MIND_AGENT") or AGENT_NAME or "", args.open_run)
    if args.cmd == "entry-brief":
        record = _fresh_goal_record(args.goal_id, args.source)
        if not record:
            print(f"entry-brief: the store gave no single record of {args.goal_id} in "
                  f"{args.source} (aspirations-query.sh --goal-field id {args.goal_id} --full)",
                  file=sys.stderr)
            return 3
        if args.field is None:
            print(entry_brief(record, args.source))
            return 0
        return _print_field_span(record, args.field, args.range)
    if args.cmd == "skill-ledger-fold":
        # : the home-machine fold — merge this agent's skill-ledger
        # carrier shards into its agent-wide skill-invocations.jsonl, exactly
        # once. The write is claim-fenced (agents/<agent>/**), so this verb is
        # for the box HOLDING the claim; off-home it lands nothing and says so.
        # Idempotent: rows are deduped by content hash, so re-running never
        # double-counts. Never raises (fold swallows its own failures).
        agent = args.agent or os.environ.get("MIND_AGENT") or AGENT_NAME
        if not agent:
            print("skill-ledger-fold: no agent (pass --agent or set MIND_AGENT)",
                  file=sys.stderr)
            return 2
        import skill_ledger_carrier as _slc  # lazy: only this verb needs it
        summary = _slc.fold(agent)
        print(json.dumps({"agent": agent, "shards": summary["shards"],
                          "added": summary["added"], "skipped": summary["skipped"],
                          "ledger": summary["ledger"]}))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_main())
