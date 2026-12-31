#!/usr/bin/env python3
"""Goal scoring and selection with exploration noise.

Implements the scoring formula from aspirations/SKILL.md Goal Selection Algorithm.
The LLM no longer computes scores — this script handles the arithmetic.
The LLM still handles Phase 2.5 (metacognitive assessment) but MUST NOT override the
ranking except via a sanctioned deviation code at claim time (Scorer Sovereignty Layer B;
see scorer-verdict-gate.py + the system-constraints-loop/scorer-sovereignty tree node).

Scoring criteria (21 deterministic + 1 stochastic weighted factors). The × figures
are the framework SEED defaults (core/config/meta.yaml initial_state), not live
values: each deployment's weights live in meta/goal-selection-strategy.yaml
`weights:` (read by load_weights(), the SSOT) and are tuned there -- an owner
instruction can raise directive_boost to 3.0, say. Read that file for a live weight,
never this list (g-115-11317):
  priority × 1.0 + deadline_urgency × 1.0 + agent_executable × 0.8
  + variety_bonus × 0.5 + streak_momentum × 0.5 + novelty_bonus × 0.6
  + recurring_urgency × 0.8 + recurring_saturation × 0.8 + per_goal_saturation × 0.8
  + user_signal_boost × 1.2 + class_balance_bonus × 0.8
  + reward_history × 0.5 + completion_pressure × 0.8 + depth_bonus × 0.6
  + tail_bonus × 0.8
  + evidence_backing × 0.7 + deferred_readiness × 0.6
  + context_coherence × 1.0 + skill_affinity × 0.4 + directive_boost × 1.5
  + co_invest_alignment × 0.0 (retired: raw is always 0.0)
  + exploration_noise × (epsilon × noise_scale)  [dynamic weight]

  co_invest_alignment: RETIRED by g-375-129, raw always 0.0. It stays a
    criterion only because live meta files still weight it; see block 13d.

  context_coherence: +2.0 if same category as last goal, 0 otherwise.
    Context-pressure agnostic — same-category reuse saves tokens regardless of zone.

  recurring_urgency: base + log2(1 + overdue_ratio) * log_scale, THEN CLAMPED to
    urgency_max (g-115-1090). "no cap" stood here until 2026-07-30 and was false
    from the day the clamp landed; it is the sentence that keeps sending readers
    looking elsewhere for why heavily-overdue goals do not rise. MEASURED at the
    shipped defaults (base 1.5, log_scale 1.5, urgency_max 4.0): the clamp binds at
    overdue_ratio 2.175, i.e. age = 3.17x interval. The starvation detector's own
    threshold is 2.0x, so the clamp binds 0.175 ABOVE the ratio that DEFINES a goal
    as starved — past that point this term carries ZERO information about how
    overdue a goal is. Live on 527 candidates (zeta, 2026-07-30): 11 of 12
    recurring rows with ratio >= 2.0 sat at exactly 4.0, spanning 2.12x .. 97.85x
    (a 46x spread) for one identical urgency. See g-115-4103 / g-115-4047.
    The bounded response past the clamp is apply_starvation_boost's lift for a
    recurring row that is also past the overdue exemption bar (g-115-13930), not a
    higher urgency_max: see that function for the measurement.
  recurring_saturation: -(ratio * max_penalty) penalty when recurring goals dominate recent selections (CLASS level)
  per_goal_saturation: flat penalty when the SAME goal_id fires repeatedly in the recent window (GOAL level).
    Config: aspirations.yaml → per_goal_saturation. Tranche B (rb-390).
  user_signal_boost: reads <agent>/session/user-signal-snapshot.yaml (written by
    user-signal-refresh.py at every iteration close) and boosts goals listed in the
    pending_questions.silent_48h_goal_ids snapshot field — i.e., goals whose
    user-facing question has gone unanswered for 48h+. Path A (per-goal
    user_signal_kind/user_thread_id) retired 2026-04-24 (g-252-03) after
    fields stayed 0/798 for 6+ days; only the snapshot-level Path B contributes.
    Fail-open: missing snapshot OR empty silent_48h list → zero contribution.
    Config: aspirations.yaml → user_signal_boost. Tranche C (rb-390).
  class_balance_bonus: pulls under-represented work_class values up when the
    last-N session completions distribution drifts from configured targets.
    Goals with no work_class default to "unclassified" and are excluded from
    the balance computation.
    Fail-open: empty distribution or missing targets → zero contribution.
    Config: aspirations.yaml → class_balance (nested: targets, window_size,
    max_boost, max_penalty). Tranche C (rb-390).
  deferred_readiness: +1.5 when a deferred goal's time has arrived
  exploration_noise: random(0,1) scaled by developmental epsilon.
    At exploring stage (~0.85 epsilon): noise can reorder rankings.
    At mastering stage (~0.19 epsilon): noise mostly breaks ties.
"""

import argparse
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
import hashlib
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import yaml  # Required — tree.py already depends on PyYAML

from _paths import (WORLD_DIR, AGENT_DIR, META_DIR, CONFIG_DIR, CORE_ROOT,
                    ENVIRONMENT_ID, agents_root as _agents_root,
                    agent_state_dir, SESSIONS_DIRNAME)
from _fileops import locked_append_jsonl, locked_modify_yaml  # noqa: E402  ( lane picks;  applications_log)
from wm import read_wm  # noqa: E402
# : the pull_signal liveness arithmetic lives in
# pull_signal_producer (the only importable side — this file is hyphenated)
# so the producer's SKIP-live guard and this file's two consumers cannot
# drift apart about which signals are live.
from pull_signal_producer import live_age_hours as _pull_live_age_hours  # noqa: E402
# : the board-routing-tag rule lives in peer_surface (the same module
# that owns split_author) so directive-honor here and insight-trigger-scan
# cannot drift apart about what `agent@env-id` means.
from peer_surface import (parse_routing_tag,  # noqa: E402
                          routing_tag_targets_agent)
from cadence_signals import evaluate_cadence_signal  # noqa: E402  ( signal-gated cadence)
from _recurring_due import get_interval_hours  # noqa: E402  ( SSOT, shared with the claim gate)
# Single source of truth for terminal goal statuses — see aspirations.py.
# Derived sets below (SKIP_STATUSES, ABANDONED_STATUSES) stay consistent if a new
# status is added to TERMINAL_GOAL_STATUSES.
from aspirations import (TERMINAL_GOAL_STATUSES, STRUCTURED_DEFER_PREFIXES,  # noqa: E402
                         routes_away_from)
from gates.reallocation_exempt import (  # noqa: E402  ( SSOT)
    is_owner_scoped_goal as _realloc_is_owner_scoped,
    recurring_cadence_stranded as _realloc_cadence_stranded,
    idle_agents as _realloc_idle_agents,
    confirms_dormant as _realloc_confirms_dormant)
from gates.body_hold import evaluate as _body_hold_eval  # noqa: E402  ( SSOT)
from gates.lane_pin import (  # noqa: E402  ( ranking-time lane pin; the claim gate's SSOT)
    evaluate as _lane_pin_eval, parse_pins as _lane_pin_parse,
    REGISTRY_RELPATH as _LANE_PIN_REGISTRY)
from gates.independent_read import evaluate as _independent_read_eval  # noqa: E402  (; the claim gate's SSOT)
from gates.net_backoff import words_wait_ends_at as _words_wait_ends_at  # noqa: E402  ( SSOT)
from _goal_census import effective_counts  # noqa: E402  (B9-deep census-augmented counts)
from _iaus_scorer import iaus_score  # noqa: E402  ( flagged utility scorer)
from _runner_capabilities import (  # noqa: E402  ( per-runner capability filter)
    load_runner_capabilities, goal_is_locally_executable,
    goal_required_capabilities, capability_block_detail)
from _drain_title import is_drain_action_title  # noqa: E402  ( owner-scope drain SSOT)
# : the "is deferred_until still in the future?" predicate (the 
# trace lives in its docstring) is shared with precondition-defer-recheck.py and
# defer-recheck.py, which could not import it from this hyphenated file. Keep the
# local name: collect_candidates and collect_blocked call it, and tests pin both.
from _deferred_until import has_future_deferred_until as _has_future_deferred_until  # noqa: E402
# The hypothesis time gate (resolves_no_earlier_than) is shared the same way: the
# parse and the one "is it still gated?" predicate live in _hypothesis_gate.py, so a
# reader outside this hyphenated file asks the same question. Keep both local names:
# collect_candidates and collect_blocked call _hypothesis_gate_until, path (c) of
# _synth_blocker_ref_from_structured_defer calls _parse_rne_dt, and tests pin both.
from _hypothesis_gate import (parse_rne_dt as _parse_rne_dt,  # noqa: E402
                              hypothesis_gate_until as _hypothesis_gate_until)
from _dt import parse_naive_iso  # noqa: E402
import reducer_selection_policy  # noqa: E402  ( reducer selection policy)
import compaction_primer  # noqa: E402  ( unit 2: the reducer's boundary-primer flag, read through live_flag only)
import recheck_marker  # noqa: E402  ( owned-redetection recheck predicate, SSOT)
from _dependency_graph import supersession_satisfied_ids  # noqa: E402  ( SSOT, guard-547)
from _board_paths import channel_paths, read_paths  # noqa: E402  ( reader seam)
from _yaml_load import safe_load as _yaml_safe_load  # noqa: E402  (libyaml first: the two loaders that open aspirations.yaml themselves)
import _focus_scope  # noqa: E402  (strategic_focus lane scope, asp-NNN[tag:x]; one parser for every consumer)
import _owner_approval  # noqa: E402  ( owner_approval marker: shape, lapse, record check)
import _outcome_ledger  # noqa: E402  (world/knowledge/outcomes.yaml; the one reader, shared with the close gate)
from _ranking_summary import emit_ranking_summary  # noqa: E402  (: the order on stderr, ahead of a list a Body's harness cuts)
SKIP_STATUSES = TERMINAL_GOAL_STATUSES | {"in-progress"}              # not selectable
ABANDONED_STATUSES = TERMINAL_GOAL_STATUSES - {"completed"}            # terminal but not "done"


def goal_record_id(asp, g):
    """The id of goal ``g`` of aspiration ``asp``, or None for a record that has none —
    warned once on stderr, never raised. A goal may be a bare string ref (a legacy shape
    aspirations-read --active-compact expands) or a malformed dict: measured 2026-08-29,
    a Body rewrote asp-002's ``goals`` as ``{"goal_id", "status"}`` stubs and every
    ``select`` on the fleet died on ``KeyError: 'id'`` until the records were restored.
    One bad record must cost one warning, not the whole fleet's selection."""
    if isinstance(g, dict):
        gid = g.get("id")
        if isinstance(gid, str) and gid:
            return gid
    key = repr((asp.get("id") if isinstance(asp, dict) else None, g))  # the same at the next read
    if key not in _MALFORMED_GOALS_WARNED:
        _MALFORMED_GOALS_WARNED.add(key)
        shape = ("string ref" if isinstance(g, str)
                 else f"dict without id (keys: {sorted(g.keys())[:6]})" if isinstance(g, dict)
                 else type(g).__name__)
        print(f"[goal-selector] WARN: {asp.get('id') if isinstance(asp, dict) else '?'} "
              f"has a goal record with no id ({shape}) — skipped; the record needs "
              f"repair (aspirations-update-goal.sh cannot address it)", file=sys.stderr)
    return None


_MALFORMED_GOALS_WARNED = set()


def global_goal_id_sets(aspirations):
    """``(done_ids, live_ids)`` across every ACTIVE aspiration in ``aspirations`` — the
    cross-aspiration dependency sets (g-115-1344). :func:`dependency_id_sets` is the one
    builder for the selection pass, its all-blocked retry, and the ``blocked`` diagnostic, so
    the three cannot disagree; goal records without an id are skipped with a warning
    (:func:`goal_record_id`)."""
    done_ids = set()
    live_ids = set()  # non-terminal goals — dependency-liveness check ()
    for asp in aspirations:
        if asp.get("status") != "active":
            continue
        for g in asp.get("goals", []) or []:
            gid = goal_record_id(asp, g)
            if gid is None:
                continue
            st = g.get("status")
            if st in ("completed", "decomposed"):
                done_ids.add(gid)
            if st not in TERMINAL_GOAL_STATUSES:
                live_ids.add(gid)
    return done_ids, live_ids


def expand_done_ids_via_supersession(aspirations, done_ids):
    """Return `done_ids` plus every id whose supersession chain ends completed.

    `done_ids` is a flat SET and every dependency check in this module is set
    membership (`bid not in done_ids`), which cannot follow a pointer. So a
    duplicate closed `skipped` with its work MOVED to another goal reads as
    NOT-done forever, and every dependent stays frozen. Measured 2026-08-26:
    that exact read re-deferred two just-unblocked goals and left zero goals
    selectable across 1,400 ranked for ~4h.

    STRICTLY ADDITIVE — a union, never a difference. Nothing that was
    selectable before can become blocked by this call, so the failure
    direction is "still frozen", which is the pre-existing behaviour, never
    "wrongly unfrozen by removing a check". The resolver behind it satisfies
    ONLY on a chain that reaches `completed`; `open` / `unknown` / `cycle` all
    decline (see `_dependency_graph.supersession_satisfied_ids`).

    Called where the set is built (`dependency_id_sets`) rather than at the two
    `blocked_by` read sites, deliberately: collect_candidates and
    collect_blocked MUST agree on done-ness or a goal appears unblocked in
    selection and blocked in diagnostics, and both already read whatever this
    one set contains. One expansion point keeps that symmetry structural
    instead of remembered.

    Live effect when wired (2026-08-27, 3,182 goals): 10 ids added, 0 live
    goals changed their unmet-dep set — a latent fix, not a queue reshuffle.
    """
    index = {}
    for asp in aspirations:
        if asp.get("status") != "active":
            continue
        for g in asp.get("goals", []) or []:
            gid = g.get("id")
            if gid:
                index[gid] = g
    return done_ids | supersession_satisfied_ids(index, already_done=done_ids)


def _queue_goal_ids(aspirations):
    """Every goal id that one queue holds, whatever its aspiration's status."""
    return {goal_record_id(asp, g) for asp in aspirations for g in asp.get("goals", []) or []} - {None}


def dependency_id_sets(own, other):
    """``(done_ids, live_ids)`` for the ``blocked_by`` of the goals in the queue ``own``.

    Every queue numbers its goals itself, so one id can name two goals. In ``blocked_by`` it means the
    goal in the waiting goal's own queue, and ``other``'s only when ``own`` has none of that id
    (aspirations.md, Cross-Aspiration Dependency Enforcement). One set over both queues offered a goal
    as soon as the other queue's goal of the id it waits for was done.
    """
    own_ids = _queue_goal_ids(own)
    seen = own + [{**asp, "goals": [g for g in asp.get("goals", []) or []
                                    if goal_record_id(asp, g) not in own_ids]}
                  for asp in other if asp.get("status") == "active"]
    done_ids, live_ids = global_goal_id_sets(seen)
    return expand_done_ids_via_supersession(seen, done_ids), live_ids


def queue_key(world_aspirations, agent_aspirations):
    """A function ``(queue, goal_id) -> key`` whose keys name one goal each over both queues: the id itself,
    or ``<queue>:<id>`` for an id that both queues hold. A `blocked_by` entry takes the waiting goal's queue."""
    shared = _queue_goal_ids(world_aspirations) & _queue_goal_ids(agent_aspirations)
    return lambda source, goal_id: f"{source}:{goal_id}" if goal_id in shared else goal_id


# Populated by main() before scoring loop fires; consumed by score_goal's
# cross_aspiration_support criterion (LifingPolls item 2). Empty fallback
# means the criterion contributes 0 — never errors when supports[] is unset.
_ASP_COMPLETION_RATIOS: dict = {}
# Populated by cmd_select before the scoring loop; consumed by score_goal's compaction_primer_bonus
# criterion ( unit 2). Empty, the default for every importer that does not go through
# cmd_select (tests, iaus-ab-compare, quiescence-gate), reads 0.0 for every goal: the term is inert
# unless cmd_select armed it, and load_compaction_primer arms it for the reducer only.
_COMPACTION_PRIMER: dict = {}
_STRUCTURED_DEFER_PREFIXES_LOWER = tuple(p.lower() for p in STRUCTURED_DEFER_PREFIXES)

#  per-runner capability filter. Lazily-computed, process-cached set of
# capability tokens THIS runner provides (config override > cheap probes). Cached
# because the probes (shutil.which / import checks) should run at most once per
# process, and cmd_select reads it once per selection.
_RUNNER_CAPABILITIES = None


def _get_runner_capabilities():
    """Return (process-cached) the capability set this runner provides.

    Assembled by _runner_capabilities.load_runner_capabilities, the one assembler
    (shared with defer-recheck so the selector and the sweep cannot disagree about
    what this box provides, g-115-8703). The two config layers it merges --
    fleet-wide aspirations.yaml and per-box local-paths.conf -- and its fail-open
    behaviour are documented there."""
    global _RUNNER_CAPABILITIES
    if _RUNNER_CAPABILITIES is None:
        _RUNNER_CAPABILITIES = load_runner_capabilities()
    return _RUNNER_CAPABILITIES


#  ranking-time lane pin. The ids of goals collect_candidates dropped
# for the CALLING agent because the claim-time lane-pin gate would refuse them.
# Module-level, not a kwarg threaded through the collect_* call sites: the
# capability filter above makes the same choice ("no call-site threading"), and
# quiescence-gate calls the collectors without cmd_select. A SET, so the
# all-blocked re-read (which re-collects the same goals) cannot count one twice.
# cmd_select clears it before each collection and is the only reader.
_LANE_PINNED_OUT = set()
# : ids the same check judged IN the pinned lane on positive evidence
# (reason `in-lane`; an ambiguous goal, or one the pin matched nowhere, which the
# gate also words `in-lane` in its verdict, is not added). The brief view marks those rows
# `lane_in`, so a worker's walk can name an in-lane goal ranked below its cut before
# it parks. Empty for an unpinned agent; cmd_select clears it with the set above.
_LANE_IN = set()


def _lane_pin_check():
    """Ranking-time lane-pin predicate for the CALLING agent ().

    Returns a callable `goal -> verdict dict | None` -- the dict exactly when the
    claim-time gate (gates.lane_pin.evaluate, the SSOT) would REFUSE that goal for
    AGENT_NAME -- or None when AGENT_NAME holds no pin. Most agents hold none and
    pay one registry parse per collector call and nothing per goal; a per-goal
    evaluate() re-parses the registry (measured ~1.3 ms, 1,450 goals = 1.9 s).

    WHY THE RANKING NEEDS IT. A pin is EXCLUSIONARY, and every selector mechanism
    that honors a user directive is ADDITIVE (directive_boost), so a pinned-out
    goal used to rank, surface as the top pick, and be refused only at claim time
    (guard-2912). Dropping it here removes candidates the agent may not claim; it
    reorders nothing, so scorer sovereignty is untouched and the claim gate stays
    the backstop.

    SAME PREDICATE AS THE CLAIM, SO NO NEW FALSE REFUSAL. Only `would_block`
    drops a goal. An `ambiguous` verdict (the goal matches BOTH lanes) is kept,
    exactly as at claim: a false drop hides a legitimate goal from the one agent
    that may take it, while a false keep leaves the claim gate where it already
    was. That residue is real -- a pinned agent still sees goals the gate cannot
    classify, so only a reading of the verbatim lane list settles those.

    telemetry=False: this asks the gate's question about every candidate in one
    pass, and a `block` record per goal per run is not a claim attempt.

    Fail-open, loudly where it matters (guard-1977): no registry file means a
    world with no pins; an unreadable one is said on stderr and ranks unfiltered.
    """
    try:
        text = (Path(WORLD_DIR) / _LANE_PIN_REGISTRY).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except Exception as e:  # noqa: BLE001 -- say what was not read, never raise
        print(f"[goal-selector] WARN: lane-pin registry unreadable "
              f"({type(e).__name__}: {e}); ranking is NOT pin-filtered "
              f"(the claim-time gate still applies)", file=sys.stderr)
        return None
    if not any(p.get("agent") == AGENT_NAME.lower() for p in _lane_pin_parse(text)):
        return None

    def check(goal):
        verdict = _lane_pin_eval(AGENT_NAME, goal, registry_text=text,
                                 caller="goal-selector", telemetry=False)
        if verdict.get("reason") == "in-lane":
            _LANE_IN.add(goal.get("id"))
        return verdict if verdict.get("would_block") else None
    return check


def _independent_read_excluded(goal):
    """The independent-read claim gate's REFUSAL for the calling agent, or None
    (g-378-18924).

    Asks gates.independent_read.evaluate, the claim gate's SSOT, the claim's own
    question at ranking time, so a goal the claim would refuse (an agent named in
    its not_by, or alpha on a read carrying the marker tag) is never ranked for
    this agent. Only `would_block` drops a goal: the gate's text FLAG is not a
    refusal, so a read whose prose merely names the agent stays a candidate, as
    the claim lets it through. telemetry=False for _lane_pin_check's reason. The
    gate fails open, so a malformed field never hides a goal.
    """
    verdict = _independent_read_eval(AGENT_NAME, goal, caller="goal-selector",
                                     telemetry=False)
    return verdict if verdict.get("would_block") else None


# : the one structured prefix that NEVER auto-clears. collect_candidates
# and collect_blocked exempt it from the 120h defer fall-through so a genuinely
# human-gated goal stays suppressed-from-selector + counted-in-blocked[] (enabling
# quiescence) instead of re-surfacing as a candidate every iteration. The other
# structured prefixes keep the fail-open expiry (their sweeps auto-clear them).
_HUMAN_BLOCKED_PREFIX = "human_blocked:"

#  / PEARL B2b. A MEMBER paused or declined this goal from the Planned board.
# Third instance of the never-self-clears property (human_blocked: is a human gate,
# _is_handoff_gated_defer is a routing gate, this is a member gate) — the 120h fail-open
# re-probes defers whose premise is a WORLD condition, and no probe can answer "does the
# member still want this paused". Only the member's inverse verb clears it.
_MEMBER_PAUSED_PREFIX = "member_paused:"

# str.startswith takes a tuple, so both never-expiring prefixes share ONE test at each of
# the two sites below. SYMMETRY: collect_candidates and collect_blocked both use this.
_NEVER_EXPIRING_DEFER_PREFIXES = (_HUMAN_BLOCKED_PREFIX, _MEMBER_PAUSED_PREFIX)

# . A goal whose terminal step is a mandatory destructive cleanup (a
# live EC2 terminate, a bulk archive-then-delete) is unsafe to BEGIN at the tail
# of a spent context, because losing context MID-UNIT orphans the resource.
# guard-5683 encoded that as behaviour, and behaviour alone changed nothing
# structurally: four agents claimed and declined  in one day, and
# RELEASING refreshes the scorer's recency terms, so each principled decline
# made the next re-offer STRONGER (18.90 -> 19.18, measured 2026-08-31). This is
# the structural half — the selector can finally see the property.
#
# NOT expressed as a defer_reason, deliberately (the filing's constraint 2): a
# defer re-probes and auto-clears on a clock, and this is not a world condition
# that can become true. The discriminator recorded by the 5th claimant: is there
# a world-state change that would make the goal safe? If yes it is a defer; if
# the only thing that must change is WHO IS LOOKING AT IT and WHEN, it is this
# marker.
_FRESH_SESSION_FIELD = "requires_fresh_session"

_SESSION_HAS_CLOSED_GOALS = None


def _session_has_closed_goals():
    """True when THIS session has already closed at least one goal.

    Deliberately the IN-SESSION `goals_completed_this_session` list and NOT
    load_recent_class_completions() — that one is a CROSS-session rolling
    window, so it would report True on essentially every box forever and
    suppress a marked goal permanently rather than deferring it to a fresh
    session.

    KNOWN RESIDUAL HOLE, written down rather than hidden (g-115-8482
    progress_note item 4, the 5th claimant): the property that actually matters
    is REMAINING CONTEXT, not goals closed. A long session that has closed
    nothing is still context-spent, and this predicate will offer a marked goal
    to it. That is the one direction this proxy is wrong in. It is used anyway
    because the available context sensor is not trustworthy — it read `fresh`
    with 479,998 tokens of headroom straight through a measured exhaustion
    (2026-09-04) — and a suppressor keyed on a lying sensor is worse than one
    keyed on an honest proxy whose gap is documented.

    Fail-open on an unreadable working memory (treated as a fresh session, so
    nothing is suppressed), matching this module's convention everywhere else:
    a filter that cannot read its input must not silently hide work.

    Cached module-wide (mirrors _get_runner_capabilities) so collect_candidates
    and collect_blocked cannot disagree within one run — which is exactly the
    desync the SYMMETRY invariant below exists to prevent.
    """
    global _SESSION_HAS_CLOSED_GOALS
    if _SESSION_HAS_CLOSED_GOALS is not None:
        return _SESSION_HAS_CLOSED_GOALS
    closed = []
    try:
        wm = read_wm()
        raw = wm.get("goals_completed_this_session", [])
        if isinstance(raw, list):
            closed = raw
    except Exception:
        closed = []
    _SESSION_HAS_CLOSED_GOALS = bool(closed)
    return _SESSION_HAS_CLOSED_GOALS


def _requires_fresh_session(goal):
    """True only when the goal carries the marker AND this session has already
    closed a goal.

    The marker test comes FIRST and short-circuits, so an unmarked goal never
    reaches the session probe and ranking degrades exactly to pre-g-115-8482
    behaviour — the filing's constraint 3 and its second verification outcome.

    SYMMETRY: collect_candidates and collect_blocked BOTH call this and must
    stay logical complements. A suppressor wired into only ONE site makes the
    goal fall out of BOTH lists — not a candidate there, not blocked here —
    which is the g-115-3150 defect whose trace lives in
    _has_future_deferred_until's docstring. Change both or neither.
    """
    if not goal.get(_FRESH_SESSION_FIELD):
        return False
    return _session_has_closed_goals()


# . A REVIEW REQUEST IS A HOLD, here as in the completed-not-closed drain
# (). When close-review check A refuses a close, the gate stamps
# review_requested, and the loop then releases the goal (Phase 5.3), which clears only
# the claim. Without this hold the goal is pending again at once, it is offered again,
# and each re-pick is refused the same way until three in a row trip the circuit
# breaker (Phase 5.5), which defers the goal and notifies the user. Any verdict that
# answers the request lifts the hold, a REJECT included: a REJECT sends the work back,
# and offering it for rework is this module's job. Whether the close may then land is
# the gate's question, not this one's.
#
# Live only while check A is on (close_review_gate.enabled), the flag that makes a
# refusal happen at all, so this lands dormant beside the gate it serves.
#
# NOT a defer_reason or a structured precondition, deliberately. A command_succeeds
# predicate costs one subprocess per goal per selector pass (0.738 s each, measured
# for ), and the completed-not-closed drain skips any row that carries a
# defer_reason, while that drain must keep seeing a held goal so it can close it once
# a releasing verdict lands.
_REVIEW_HOLD = None


def _review_hold():
    """close-review-queue.py, loaded once, when check A is on; else None.

    The queue's `answers` and the gate it loads are the one definition of a request
    being answered, already shared by the queue's listing, the drain and the gate, so
    this hold cannot disagree with any of them. None also when the queue cannot load:
    then no goal is held. That fails open like every other filter here, because a
    filter that cannot read its input must not hide work, and the fault is printed
    once, never silent.

    Cached module-wide (False for "no hold") so collect_candidates and collect_blocked
    cannot disagree within one run, the desync the SYMMETRY invariant exists to prevent.
    """
    global _REVIEW_HOLD
    if _REVIEW_HOLD is None:
        _REVIEW_HOLD = False
        try:
            import importlib.util
            crq = sys.modules.get("close_review_queue")
            if crq is None:
                # Hyphenated filename, so loaded by path, the way the drain and the
                # gate load it; a half-loaded module is never left behind for them.
                spec = importlib.util.spec_from_file_location(
                    "close_review_queue",
                    Path(__file__).resolve().parent / "close-review-queue.py")
                crq = importlib.util.module_from_spec(spec)
                sys.modules["close_review_queue"] = crq
                try:
                    spec.loader.exec_module(crq)
                except BaseException:
                    sys.modules.pop("close_review_queue", None)
                    raise
            if crq._gate()._flags()["enabled"]:
                _REVIEW_HOLD = crq
        except Exception as e:
            print(f"[goal-selector] WARN: the close-review hold could not load "
                  f"({type(e).__name__}: {e}); no goal is held for review", file=sys.stderr)
    return _REVIEW_HOLD or None


def _awaiting_review(goal_id, goal):
    """True when check A is on and the goal carries a review request that no verdict
    answers yet: no verdict, or one written before the request.

    The request test comes FIRST and short-circuits, so a goal with no request never
    loads the queue. A verdict file that cannot be read counts as no verdict, as in the
    drain, so its goal stays held; only the queue failing to load, or this read
    raising, fails open.

    SYMMETRY: collect_candidates and collect_blocked BOTH call this and must stay
    logical complements. Change both or neither.
    """
    requested = goal.get("review_requested")
    if not requested:
        return False
    crq = _review_hold()
    if crq is None:
        return False
    try:
        gate = crq._gate()
        return not crq.answers(gate.read_verdict(gate.verdict_path(goal_id)), requested)
    except Exception as e:
        print(f"[goal-selector] WARN: could not read the close review of {goal_id} "
              f"({type(e).__name__}: {e}); not held for review", file=sys.stderr)
        return False


def _words_wait_over(goal):
    """True once a hold written in words alone has lasted its time ().

    Nothing re-reads such a hold, so it ends on the ladder that bounds a stored wait's own clock, or at
    the later moment its words name (gates/net_backoff.py words_wait_ends_at). Before, it hid its goal
    for the flat defer_reason_timeout_hours, which stays the cap for every deferral.
    SYMMETRY: collect_candidates and collect_blocked ask the same question here."""
    ends = _words_wait_ends_at(goal.get("defer_reason"), goal.get("defer_reason_set_at"),
                               goal.get("release_negatives"))
    return ends is not None and datetime.now() >= ends


def _is_handoff_gated_defer(goal):
    """A STRUCTURED defer on a goal that is ROUTED ELSEWHERE ().

    The 120h fail-open below is a re-probe window for defers whose premise is a
    WORLD CONDITION — "is the service up yet?" — and Phase 0.5b re-probes those
    independently, so expiring the window is harmless. It is WRONG for a defer
    whose premise is about WHO MAY ACT: a re-probe of a routing gate returns
    "still true" forever, so the goal can only ever leave the deferred state by
    the TIMER, and the timer hands it to whichever Body ranks it next — which is
    precisely the Body the routing said must not act.

    Measured (g-326-184, 2026-08-25T17:37): defer_reason
    "precondition_unmet:studio_session_required", handoff_to=foxtrot,
    intended_agent=alpha; it fail-opened at TTL to rank #1 of 1399 for
    alpha. Both halves — fail-open AND misroute — are visible in that
    one record, and `handoff_to` is what distinguishes it.

    Deliberately NARROW. It keys on handoff_to, so it covers routing-gated
    defers ONLY. A sibling class exists whose premise is the BOX or the tool
    policy rather than the lane (g-115-6259: "git cherry-pick is refused by
    tool-permission policy on this box") and carries no handoff_to; that is NOT
    covered here, on purpose — one measured instance supports one predicate, and
    widening to "execution-context defers never fail open" would price the claim
    off a conjunct nothing has measured (rb-2572).

    Reinforces guard-2983: a re-route that lives only in prose is invisible to
    the selector and the goal boomerangs back. This makes the routing structural.
    """
    defer = (goal.get("defer_reason") or "")
    if not defer.lower().startswith(_STRUCTURED_DEFER_PREFIXES_LOWER):
        return False
    return bool(str(goal.get("handoff_to") or "").strip())


def _synth_blocker_ref_from_structured_defer(goal):
    """For quiescence-gate compatibility (, extended ): when a
    goal is structurally deferred/blocked but lacks a valid typed blocker_ref,
    synthesize one so quiescence-gate.py C2 (blocker_ref_required) + C3
    (future-expiry) treat the structural marker as structured-enough. Evaluation
    order (first match wins):
      (f) BARE-STRING blocker_ref -> coerce to a typed resource ref, preserving
          the original string in original_ref. Checked right after the dict
          short-circuit so a legacy string ref is never DISCARDED (the call in
          collect_blocked would otherwise get None for it). (g-115-1794)
      (b) deferred_until is a FUTURE ISO timestamp -> time gate is the structural
          marker; expires_at=deferred_until. Evaluated BEFORE (a) — g-115-1751:
          an explicit future deferred_until is the authoritative expiry and wins
          over a's 120h fail-open.
      (a) defer_reason has STRUCTURED_DEFER_PREFIXES (precondition_unmet:,
          blocked_on_dependency:, Circuit breaker:). Write-side accepts these
          without --blocker-ref; without this synth quiescence sees None forever.
          Expiry = defer_reason_set_at + 120h, ROLLED FORWARD to now+120h when
          that window has already lapsed (g-115-1794 C3 fix — a long-lived
          structured defer previously synthesized an already-expired ref,
          tripping C3 into false denial + B7 churn).
      (c) resolves_no_earlier_than FUTURE date -> hypothesis time gate.
      (d) bare blocked_by (non-empty) with no structured defer -> dependency wait.
          UNCONDITIONAL synth (safe: quiescence only evaluates in all-blocked,
          where every dependency head is provably a non-candidate). (g-115-1794)
      (e) any other non-empty defer_reason (narrative defer, no structured prefix,
          no blocked_by) -> external gate that already passed the defer-time
          capability gate (probe-before-defer.md). (g-115-1794)
    All synthesized refs use type=resource (catch-all for structural waits — see
    BLOCKER_REF_TYPES in aspirations.py) + md5(stable-key)[:12] external_id so C4
    hysteresis hash stays stable across iters. Returns the existing dict ref
    unchanged if present, a synthesized dict for (f/b/a/c/d/e), else None."""
    existing = goal.get("blocker_ref")
    if isinstance(existing, dict):
        # C3 roll-forward for a STORED typed dict ref whose expires_at has
        # lapsed ( sibling): a long-lived user_action / infrastructure
        # ref on a user-gated recurring monitor (e.g.  game-session,
        #  npc-deploy) keeps its stored typed ref for months, but its
        # original short TTL (created_at + N days) expired long ago — tripping
        # quiescence C3 (future-expiry) into false denial + B7 churn while the
        # underlying blocker is still genuinely active (Phase 0.5b re-probes it
        # independently — blocker-recheck cleared 0, confirming still-active).
        # expires_at is a fail-open RE-CHECK window, NOT a hard deadline, so roll
        # a lapsed window forward to now+120h, preserving type/external_id/
        # created_at. Mirrors path (a) roll-forward (below) +  /
        #  rolling-expiry idiom. A future expires_at is returned
        # unchanged (no behavior change for already-fresh stored refs).
        try:
            _exp = existing.get("expires_at")
            if _exp and datetime.fromisoformat(str(_exp)) <= datetime.now():
                _rolled = dict(existing)
                _rolled["expires_at"] = (
                    datetime.now() + timedelta(hours=120)
                ).isoformat(timespec="seconds")
                _rolled["expiry_rolled_forward"] = True
                return _rolled
        except (ValueError, TypeError):
            pass
        return existing
    # Path (f): legacy BARE-STRING blocker_ref (). A plain-string
    # blocker_ref (e.g. "worldbuilders-apikey-missing" from an older write path)
    # is NOT a dict, so quiescence C2 counts it missing — AND returning None here
    # would DISCARD the string for collect_blocked. Coerce to a typed resource
    # ref, preserving the original string so the human-readable signal survives.
    if existing:
        _now_f = datetime.now()
        _h_f = hashlib.md5(str(existing).encode("utf-8", errors="replace")).hexdigest()[:12]
        return {
            "type": "resource",
            "external_id": f"legacy-ref:{_h_f}",
            "state_hash": None,
            "created_at": _now_f.isoformat(timespec="seconds"),
            "expires_at": (_now_f + timedelta(hours=120)).isoformat(timespec="seconds"),
            "synthesized": True,
            "original_ref": str(existing),
        }
    defer = goal.get("defer_reason") or ""
    deferred_until = goal.get("deferred_until")

    # Path (b): deferred_until time gate. CHECKED BEFORE path (a) — :
    # an explicit future deferred_until is the AUTHORITATIVE structural expiry and
    # must win over the 120h structured-prefix fail-open. A goal carrying BOTH a
    # structured-prefix defer_reason AND a future deferred_until previously matched
    # path (a) first and got the shorter set_at+120h expiry — already PAST for
    # long-deferred goals — tripping quiescence-gate C3 (expires_at must be future)
    # into false quiescence denial + B7 backoff churn. When deferred_until is absent
    # or already past, this block falls through to path (a) unchanged.
    if deferred_until:
        try:
            expires_dt = datetime.fromisoformat(str(deferred_until))
            if expires_dt > datetime.now():
                set_at = goal.get("defer_reason_set_at")
                try:
                    created = datetime.fromisoformat(str(set_at)) if set_at else datetime.now()
                except (ValueError, TypeError):
                    created = datetime.now()
                key = f"{deferred_until}:{defer[:80]}"
                h = hashlib.md5(key.encode("utf-8", errors="replace")).hexdigest()[:12]
                return {
                    "type": "resource",
                    "external_id": f"time-gate:{h}",
                    "state_hash": None,
                    "created_at": created.isoformat(timespec="seconds"),
                    "expires_at": expires_dt.isoformat(timespec="seconds"),
                    "synthesized": True,
                }
        except (ValueError, TypeError):
            pass

    # Path (a): structured-prefix defer_reason (120h fail-open expiry). Reached only
    # when there is no future deferred_until (path (b) above returns first for those).
    if defer and defer.lower().startswith(_STRUCTURED_DEFER_PREFIXES_LOWER):
        created = parse_naive_iso(goal.get("defer_reason_set_at")) or datetime.now()
        expires = created + timedelta(hours=120)
        # C3 roll-forward (): a long-lived structured defer whose
        # defer_reason_set_at is >120h in the past previously synthesized an
        # ALREADY-EXPIRED ref (created+120h < now), tripping quiescence C3 into
        # false denial + B7 churn (observed : set_at 2026-05-23 ->
        # expires 2026-05-28). The 120h is a fail-open RE-CHECK window, not a real
        # deadline — Phase 0.5b re-probes the defer independently — so roll the
        # window to now+120h when it has lapsed (self-healing; created_at stays
        # set_at, mirrors the not-my-lane /  rolling expiry).
        _now_a = datetime.now()
        if expires <= _now_a:
            expires = _now_a + timedelta(hours=120)
        h = hashlib.md5(defer.encode("utf-8", errors="replace")).hexdigest()[:12]
        return {
            "type": "resource",
            "external_id": f"structured-defer:{h}",
            "state_hash": None,
            "created_at": created.isoformat(timespec="seconds"),
            "expires_at": expires.isoformat(timespec="seconds"),
            "synthesized": True,
        }

    # Path (c): hypothesis time gate via resolves_no_earlier_than (date string).
    # Hypothesis-tracked goals carry an ISO date; treat it as the structural expiry.
    rne = goal.get("resolves_no_earlier_than")
    if rne:
        try:
            # Handles BOTH date-only and datetime forms ( — the old
            # f"{rne}T00:00:00" promotion raised on datetime-form values).
            expires_dt = _parse_rne_dt(rne)
            if expires_dt is not None and expires_dt > datetime.now():
                created_str = goal.get("created_at") or goal.get("started")
                try:
                    created = datetime.fromisoformat(str(created_str)) if created_str else datetime.now()
                except (ValueError, TypeError):
                    created = datetime.now()
                key = f"rne:{rne}:{goal.get('id','')}"
                h = hashlib.md5(key.encode("utf-8", errors="replace")).hexdigest()[:12]
                return {
                    "type": "resource",
                    "external_id": f"hypothesis-gate:{h}",
                    "state_hash": None,
                    "created_at": created.isoformat(timespec="seconds"),
                    "expires_at": expires_dt.isoformat(timespec="seconds"),
                    "synthesized": True,
                }
        except (ValueError, TypeError):
            pass

    # Path (d): bare blocked_by dependency (). A goal blocked on a
    # machine-readable predecessor (blocked_by non-empty) but carrying NO
    # structured-prefix defer_reason previously synthesized nothing -> quiescence
    # C2 rejected it forever, forcing B7 backoff churn instead of honest quiescent
    # sleep (observed /126, , , /05/07).
    # UNCONDITIONAL synth is safe: quiescence only evaluates in the all-blocked
    # state, where every dependency head is provably a non-candidate (an
    # agent-executable head would be a candidate and break all-blocked BEFORE
    # quiescence is reached), so no head-executability tracing is needed. Keyed on
    # raw blocked_by (not `unmet`) because this fn lacks done_ids AND because
    # explicit_status goals with blocked_by () never reach the dependency
    # branch — they rely on this synth. type=resource + now+120h rolling
    # expiry = self-healing (when the dep completes the goal leaves the blocked
    # set and the synth vanishes). NOTE: a not_my_lane goal (branch 7) with a
    # fully-COMPLETED blocked_by would get a "dependency:" external_id here rather
    # than "not-my-lane:" — cosmetic only (both type=resource, identical C2/C3/C4;
    # 0 current collisions verified ).
    # NORMALIZE, do not isinstance-gate (). `blocked_by` is polymorphic
    # in live data -- aspirations.py parse_value() applies no per-field typing, so
    # `aspirations-update-goal.sh <id> blocked_by "g-NNN-NN"` writes a BARE STRING
    # (measured 2026-09-05, still ungated). A raw isinstance(list) test skipped
    # those, returning None here, and the collect_blocked DEPENDENCY branch is the
    # one branch with no _synth_block_ref fallback -> blocker_ref=None -> quiescence
    # C2 fails -> B7 backoff churn. Measured whole-branch-set audit (guard-961):
    # this was the ONLY real C2 hole -- every other unguarded branch is covered by
    # construction because its branch-firing field is the same field a synth path
    # reads. _ensure_list is what the two OTHER blocked_by read sites already use
    # (collect_candidates and collect_blocked branch 3), so this also restores the
    # symmetry branch 3's own comment demands ("if you change one, change the other").
    blocked_by = _ensure_list(goal.get("blocked_by"))
    if blocked_by:
        _now_d = datetime.now()
        _key_d = "dependency:" + ",".join(str(x) for x in sorted(blocked_by))
        _h_d = hashlib.md5(_key_d.encode("utf-8", errors="replace")).hexdigest()[:12]
        return {
            "type": "resource",
            "external_id": f"dependency:{_h_d}",
            "state_hash": None,
            "created_at": _now_d.isoformat(timespec="seconds"),
            "expires_at": (_now_d + timedelta(hours=120)).isoformat(timespec="seconds"),
            "synthesized": True,
        }

    # Path (e): narrative defer_reason with no structured prefix (). A
    # goal deferred with free-text (e.g. "Requires solver-v0 baseline ...",
    # observed ) that did NOT match a STRUCTURED_DEFER_PREFIX and has no
    # blocked_by. By the time a defer_reason is persisted it has passed the
    # defer-time capability gate (probe-before-defer.md) -> it names a genuine
    # external gate -> synth so quiescence can account for it. Same self-healing
    # rolling expiry. (Reached only after paths a/b/c and path d all skip.)
    if defer:
        _now_e = datetime.now()
        _h_e = hashlib.md5(defer.encode("utf-8", errors="replace")).hexdigest()[:12]
        return {
            "type": "resource",
            "external_id": f"narrative-defer:{_h_e}",
            "state_hash": None,
            "created_at": _now_e.isoformat(timespec="seconds"),
            "expires_at": (_now_e + timedelta(hours=120)).isoformat(timespec="seconds"),
            "synthesized": True,
        }

    return None


def _synth_block_ref(kind, key):
    """Synthesize a type=resource blocker_ref for a blocked goal whose branch
    classified it (kind = infrastructure / precondition / explicit-status / ...) but
    which reached collect_blocked with blocker_ref=None -- the known_blocker (if any)
    carried no blocker_ref of its own AND _synth_blocker_ref_from_structured_defer
    returned None (goal has no defer_reason/deferred_until/rne/blocked_by/string-ref).
    quiescence-gate C2 (blocker_ref_required) requires a DICT; a None ref makes an
    all-blocked queue fail C2 on a capability-limited runner -> perpetual B7 backoff
    churn (300->1800 escalation + idle-tick spin) instead of clean quiescent sleep.
    Mirrors the not_my_lane synth (collect_blocked branch 7): type=resource (catch-all
    structural wait, NOT user-only -> normal short quiescent sleep re-checked each
    wake) + md5(kind:key)[:12] external_id (C4 hysteresis hash stays stable across
    iters when `key` is stable; `kind` is the external_id prefix -> per-branch hashes
    stay disjoint + aid debugging) + now+120h rolling expiry (self-healing -- when the
    block clears the goal leaves the blocked set and the synth vanishes). Coverage
    lineage: g-115-1792/1794 (structured-defer paths, via the sibling
    _synth_blocker_ref_from_structured_defer), g-115-1887 (infrastructure branches),
    g-115-1888 (precondition_unmet + explicit_status branches)."""
    _now = datetime.now()
    _h = hashlib.md5(
        (str(kind) + ":" + str(key)).encode("utf-8", errors="replace")
    ).hexdigest()[:12]
    return {
        "type": "resource",
        "external_id": f"{kind}:{_h}",
        "state_hash": None,
        "created_at": _now.isoformat(timespec="seconds"),
        "expires_at": (_now + timedelta(hours=120)).isoformat(timespec="seconds"),
        "synthesized": True,
    }

# Collective domain stores (world/)
WORLD_ASP_PATH = WORLD_DIR / "aspirations.jsonl"
PIPELINE_PATH = WORLD_DIR / "pipeline.jsonl"
PIPELINE_ARCHIVE_PATH = WORLD_DIR / "pipeline-archive.jsonl"

# Per-agent aspiration queue
AGENT_ASP_PATH = AGENT_DIR / "aspirations.jsonl" if AGENT_DIR else None

# Agent identity (used for claim checking AND participant-based goal routing)
AGENT_NAME = AGENT_DIR.name if AGENT_DIR else ""

# Body identity ( part 1). AGENT_NAME names the MIND; under the
# Mind/Body split several Bodies (separate sessions, possibly separate boxes)
# share one mind key, so a name-only claim comparison cannot tell "mine" from
# "my sibling's". The session id is the Body discriminator. Empty string when
# MIND_SID is unset, which makes every Body-aware check below fail OPEN to the
# pre-split behavior rather than guessing.
BODY_SID = os.environ.get("MIND_SID", "") or ""

# Meta-strategies (meta/)
SKILL_QUALITY_PATH = META_DIR / "skill-quality.yaml"

# Per-agent state
DEV_STAGE_PATH = AGENT_DIR / "developmental-stage.yaml" if AGENT_DIR else None
DEV_STAGE_CONFIG_PATH = CONFIG_DIR / "developmental-stage.yaml"

# Single source of truth for goal scoring weights: meta/goal-selection-strategy.yaml
# Seeded by init-meta.sh, editable by the agent during evolution Step 0.7.
# NOTE: exploration_noise is NOT here — its weight is dynamic (epsilon × noise_scale),
# computed at runtime in score_goal(). Do not add it to this dict.
META_GOAL_SELECTION = META_DIR / "goal-selection-strategy.yaml"

# : cap on applications_log entries to prevent unbounded growth.
# Proof-of-concept lane for meta-strategy "when was this applied" telemetry.
_APPLICATIONS_LOG_CAP = 200
# : at most one applications_log entry per this many seconds, fleet-wide.
# Each append is a locked whole-file read-modify-write of a SHARED store: measured
# 2026-11-22 on the worker Bodies at 3-18 s of a selection's main thread (py-spy,
# whole runs), 20-25 appends an hour, and no reader decides on the log.
_APPLICATIONS_LOG_MIN_INTERVAL_S = 900


def _newest_application_age_s(strategy_path):
    """Seconds since the newest applications_log entry in the LOCAL copy, or None.

    A plain read, no lock: it only decides whether to attempt the append, and the
    append itself still re-reads under the lock, so no update is lost (rb-737).
    Entries stamped in the future (a skewed clock) are ignored. None (no file, bad
    YAML, no log, no readable stamp) means "append", the behaviour before sampling.
    Should a reader ever need every application, the pattern is a machine-local
    spool with a batched flush (rb-3732), not removing this check.
    """
    try:
        with open(strategy_path, encoding="utf-8") as f:
            data = _yaml_safe_load(f)
        log = data.get("applications_log") if isinstance(data, dict) else None
        if not isinstance(log, list):
            return None
        now = datetime.now()
        ages = []
        for e in log:
            try:
                age = (now - datetime.fromisoformat(str(e.get("ts")))).total_seconds()
            except (AttributeError, TypeError, ValueError):
                continue
            if age >= 0:
                ages.append(age)
        return min(ages) if ages else None
    except Exception:
        return None


def _agent_is_resident():
    """True when MIND_AGENT names an agent CONFIGURED ON THIS BOX.

    g-115-5850, direction (d). `goal-selector.sh select` is not read-only: it
    writes `session/drain-lane-state.json` (the drain-lane cadence counter),
    `session/scorer-verdict.json` (the input the claim chokepoint gates on), and
    an `applications_log` entry attributed to MIND_AGENT. Every one of those
    lands in whatever agent MIND_AGENT names — so the fleet-vantage recipe the
    standing directive prescribes for its own exit condition
    (`MIND_AGENT=<name> goal-selector.sh` once per live agent) FABRICATES
    selector state for each partner as a side effect of measuring them. Measured
    on a fleet box (`uname -r` 6.8.0-137-generic) 2026-08-13: zeta is the ONLY agent
    with a `local-paths.conf` here, yet alpha, bravo, echo and foxtrot each
    carried both files, all stamped 2026-08-11T20:23-20:25 — the exact timestamp
    of the probe this goal's own description records as its second instance.

    RESIDENCE, not liveness, is the right predicate: an agent is resident when
    its dir carries a `local-paths.conf`, the same signal `_paths.
    enumerate_agent_confs` uses to identify a configured agent on this machine
    (and `inbound-reference-census._resident_agents` for the same purpose —
    though that helper unconditionally adds the bound MIND_AGENT, which makes
    the bound agent resident BY CONSTRUCTION and is exactly the clause that
    cannot be reused here).

    Who NEWLY gets refused, enumerated against live state per guard-1562: on a
    box hosting N agents all N have a conf, so every agent's own loop writes
    exactly as before, and the ONLY caller that changes behaviour is an explicit
    `MIND_AGENT=<other>` cross-agent probe. No-regression by construction.

    Fail-OPEN in both degenerate directions — `AGENT_DIR is None` (the writes
    already no-op there) and any stat error return True, so a plumbing fault
    restores the pre-fix behaviour rather than silently disabling a real agent's
    scorer verdict. Suppressing a write nobody asked for is cheap; suppressing a
    resident agent's claim-gate input would wedge its next claim.

    g-115-15747: an explicit `--probe` (env `MIND_GOAL_SELECTOR_PROBE=1`)
    returns False UNCONDITIONALLY, before the residence check. The residence
    guard above only suppresses a write when the probed agent has NO
    local-paths.conf — so a fleet-vantage probe of a RESIDENT partner still
    fabricated its drain-lane-state / scorer-verdict / applications_log entries
    (the exact class g-115-5850 set out to stop, but only for the non-resident
    case). `--probe` is the caller's explicit "measure, do not mutate" signal,
    so it must hold for ANY agent. Defaults OFF: a normal select keeps the
    residence-gated behaviour unchanged.
    """
    if os.environ.get("MIND_GOAL_SELECTOR_PROBE") == "1":
        return False
    if AGENT_DIR is None:
        return True
    try:
        return (AGENT_DIR / "local-paths.conf").exists()
    except OSError:
        return True


def _suppress_cross_agent_write(what):
    """Emit the one-line stderr reason for a suppressed cross-agent-probe write.

    Loud on purpose (guard-1977): a check that declines to act and says nothing
    reports success by default, and its only observable state is silence — so a
    reader cannot tell "suppressed correctly" from "never ran".

    Under --probe, _agent_is_resident() says False before it looks for the
    conf, so the line names the probe, not a conf that may be there (alpha,
    PR 834 note 2). Wording only: the caller has already refused the write.
    """
    if os.environ.get("MIND_GOAL_SELECTOR_PROBE") == "1":
        print(f"[goal-selector] {what} write SUPPRESSED under --probe (g-115-15747)", file=sys.stderr)
        return
    print(f"[goal-selector] {what} write SUPPRESSED — MIND_AGENT={AGENT_NAME!r} "
          f"is not resident on this box (no agents/{AGENT_NAME}/local-paths.conf); "
          f"cross-agent probe must not fabricate a partner's selector state "
          f"(g-115-5850)", file=sys.stderr)


def _probe_refuses(what):
    """True, with one stderr line, under an explicit --probe (MIND_GOAL_SELECTOR_PROBE=1).

    For the writes that do not go through _agent_is_resident(): a probe is a
    read-only measurement (g-115-15747), and a world log, a Body WM or a diary
    row it wrote would be read as a real cycle's. Loud for guard-1977's reason.
    """
    if os.environ.get("MIND_GOAL_SELECTOR_PROBE") != "1":
        return False
    print(f"[goal-selector] {what} write SUPPRESSED under --probe (g-115-15747)", file=sys.stderr)
    return True


def _record_strategy_application(strategy_path, summary):
    """Append a {ts, agent, sid, summary} entry to a meta-strategy's applications_log.

    g-304-09: Surfaces "when this meta-strategy was applied" — a flat strategy
    YAML alone tells you the parameters but not whether anything ever consumed
    them. Log is FIFO-capped at _APPLICATIONS_LOG_CAP to prevent unbounded
    growth. Fail-open: any error logs to stderr but does NOT crash the caller.
    Sampled (g-115-12913): skipped, with one stderr line, while the local copy
    already holds an entry younger than _APPLICATIONS_LOG_MIN_INTERVAL_S.
    """
    agent = os.environ.get("MIND_AGENT", "unknown")
    sid = os.environ.get("MIND_SID", "unknown")
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "agent": agent,
        "sid": (sid[:8] if isinstance(sid, str) and sid else "unknown"),
        "summary": summary,
    }
    # (d): the entry is stamped with `agent` from the environment, so
    # under a cross-agent probe it asserts that the PROBED agent consulted this
    # strategy — a falsely-attributed telemetry row in a SHARED meta store, one
    # per partner per fleet-vantage run. Guarded inside the helper rather than at
    # the call site precisely because the docstring above invites other
    # meta-strategy consumers to reuse it; they inherit the protection.
    if not _agent_is_resident():
        _suppress_cross_agent_write("applications_log")
        return
    age = _newest_application_age_s(strategy_path)
    if age is not None and age < _APPLICATIONS_LOG_MIN_INTERVAL_S:
        print(f"[goal-selector] applications_log append sampled out: newest entry "
              f"{int(age)}s old, window {_APPLICATIONS_LOG_MIN_INTERVAL_S}s (g-115-12913)",
              file=sys.stderr)
        return
    def _mut(data):
        if not isinstance(data, dict):
            data = {}
        log = data.get("applications_log")
        if not isinstance(log, list):
            log = []
        log.append(entry)
        if len(log) > _APPLICATIONS_LOG_CAP:
            log = log[-_APPLICATIONS_LOG_CAP:]
        data["applications_log"] = log
        return data
    try:
        locked_modify_yaml(strategy_path, _mut)
    except Exception as e:
        print(f"[goal-selector] applications_log append failed: {e}",
              file=sys.stderr)


# Code-side contract manifest: every criterion key score_goal() computes into
# `raw`, EXCLUDING exploration_noise (dynamic weight = epsilon * noise_scale,
# never in the meta weights dict — see META_GOAL_SELECTION note above).
# : load_weights() filters meta keys against this set so an orphaned
# weight (meta names a criterion the code no longer computes — the rb-498-era
# promotion-clobber class that killed selection fleet-wide in prod via KeyError
# at the weighted sum) degrades to a loud stderr warning + opt-out instead.
# promote-preflight cross-checks seed weights against this same set (single
# contract, parsed via AST). When ADDING a criterion to score_goal, add its
# key here in the same change — test_goal_selector_weights_contract.py pins
# the two lists equal.
KNOWN_CRITERIA = frozenset({
    "priority", "deadline_urgency", "agent_executable", "variety_bonus",
    "streak_momentum", "novelty_bonus", "recurring_urgency",
    "recurring_saturation", "per_goal_saturation", "user_signal_boost",
    "class_balance_bonus", "role_affinity", "reward_history",
    "completion_pressure", "tail_bonus", "depth_bonus",
    "cross_aspiration_support", "evidence_backing", "deferred_readiness",
    "context_coherence", "skill_affinity", "directive_boost",
    "handoff_bonus", "co_invest_alignment", "critical_blocker_surface",
    "opportunity_boost", "compaction_primer_bonus", "outcome_alignment",
})


# Exit code for "the meta tier cannot serve selection". Distinct from python
# tracebacks (1), argparse (2), daemon-unreachable (3), goal-selector.sh's own
# 7/8/9 and timeout kills (124), so a caller's rc log alone names the state.
EXIT_META_NOT_READY = 10


class MetaNotReadyError(FileNotFoundError):
    """meta/goal-selection-strategy.yaml is absent, so selection cannot run.

    A FileNotFoundError SUBCLASS on purpose: this replaces a bare open() that
    raised exactly that, so every existing `except FileNotFoundError` / `except
    OSError` / `except Exception` around an import of this module keeps catching
    it. The guard changes the MESSAGE of a run that was already going to fail and
    nothing else — it cannot turn a working selection red.
    """


def _meta_not_ready_message(path):
    """WHICH state, and the remedy — the two things the bare traceback withheld.

    Measured 2026-09-19: a served loop reached the selector in a world whose
    boot Phase -2 never ran. It failed 9 of 9 the same way, and every failure
    was a raw traceback that named the missing file and never what to do about
    it, so the model probed the filesystem, reported "selection is blocked"
    accurately, and closed three iterations with no goal.

    Two states share one remedy and are told apart by the init marker, because a
    reader deciding whether this is a fresh world or a damaged one needs to know
    which (the second means something removed a seed from a live meta tier).
    There is deliberately NO default-weights fallback: weights have one source
    (rb-215), and a selector that silently scored on built-in numbers would hide
    exactly the uninitialized world this message exists to surface.

    "ON THIS BOX", never "in this world": the marker and the strategy file are
    LOCAL reads. Under a synced backend the tier can exist in the store and
    simply not be materialized here yet, and a message that called that world
    "never initialized" would misdiagnose it. The remedy is the same either way
    — init-meta.sh pulls the store's copy in FRONT of its marker gate and refuses
    on a partial pull — so the message says so rather than guessing which.
    """
    if (META_DIR / ".initialized").exists():
        state = ("initialized, but this seed file is MISSING (seed drift or a "
                 "deletion — init's backfill pass restores it)")
    else:
        state = ("NEVER INITIALIZED ON THIS BOX (meta/.initialized is absent here — "
                 "boot Phase -2 has not run on this box)")
    return (
        f"[goal-selector] FATAL (rc={EXIT_META_NOT_READY}): meta tier NOT READY — {state}.\n"
        f"  missing: {path}\n"
        f"  This is a property of THIS BOX'S WORLD STATE, not a selector defect: "
        f"selection weights have ONE source and no built-in default.\n"
        f"  REMEDY: run boot Phase -2 — `bash core/scripts/init-mind.sh "
        f"{os.environ.get('MIND_AGENT') or '<agent>'}`. It is idempotent and "
        f"additive-only (seeds what is missing, never overwrites an existing "
        f"file; on a synced backend it pulls the store's copy first). Then "
        f"re-run the selector."
    )


def load_weights():
    """Load goal selection weights from meta/goal-selection-strategy.yaml.

    g-115-2525 hardening: weight keys with no matching criterion in
    KNOWN_CRITERIA are DROPPED with a loud stderr warning instead of
    reaching the weighted sum, where they raise KeyError and kill selection
    for every agent on the box (the orphaned-weight class: a promotion
    replaces selector code while the external meta/ file keeps a weight the
    new code never computes). No value fallback in the other direction —
    a criterion missing from meta simply opts out of scoring (rb-215).

    An ABSENT file raises MetaNotReadyError, whose message names the state and
    the remedy (see _meta_not_ready_message). Only absence is handled: it is the
    one state measured in the field. A present-but-malformed file still raises
    its native error, which already points at the offending key.

    Run as the CLI, the message IS the output and the process exits
    EXIT_META_NOT_READY: a traceback above it buries the remedy under eight
    frames of this file. IMPORTED (tests, quiescence-gate, iaus-ab-compare) the
    exception propagates unchanged so the importer's own handling decides — a
    module must never sys.exit() out from under its caller.

    That branch lives HERE, not in a try/except around the module-level call
    below, and the placement is load-bearing: test_backpressure_null_prior_skip
    slices this file from this function's def line to the module-level
    assignment of its result, by FIRST text match, and exec()s the slice.
    Wrapping the assignment left a dangling `try:` at the end of that slice, and
    quoting either anchor string in this docstring moved the match INTO the
    docstring — both measured, both an error in a test about something else.
    So neither anchor is spelled out anywhere in this file but at its real site.
    """
    if not META_GOAL_SELECTION.exists():
        not_ready = MetaNotReadyError(_meta_not_ready_message(META_GOAL_SELECTION))
        if __name__ == "__main__":
            print(str(not_ready), file=sys.stderr)
            sys.exit(EXIT_META_NOT_READY)
        raise not_ready
    with open(META_GOAL_SELECTION, encoding="utf-8") as f:
        meta = _yaml_safe_load(f)
    raw = meta["weights"]
    unknown = sorted(set(raw) - KNOWN_CRITERIA)
    if unknown:
        print(
            f"[goal-selector] WARNING: meta weights name {len(unknown)} "
            f"criteria this selector does not compute: {', '.join(unknown)} "
            f"— ignoring them (meta/code contract drift, g-115-2525). "
            f"Fix meta/goal-selection-strategy.yaml or restore the criteria.",
            file=sys.stderr,
        )
    # Non-numeric values (YAML null from an add-key backpressure rollback, or
    # a stray string like "None" — mc-081 2026-07-18 crashed selection for
    # every agent on the box) opt the criterion OUT of scoring, same as an
    # absent key (rb-215). Loud skip, never a crash: a corrupt meta value must
    # degrade one criterion, not kill fleet-wide goal selection.
    non_numeric = sorted(
        k for k, v in raw.items()
        if k in KNOWN_CRITERIA and not isinstance(v, (int, float))
    )
    if non_numeric:
        print(
            f"[goal-selector] WARNING: meta weights carry non-numeric values "
            f"for: {', '.join(non_numeric)} — treating as opted-out (rb-215). "
            f"Fix meta/goal-selection-strategy.yaml.",
            file=sys.stderr,
        )
    return {
        k: max(0.0, min(3.0, float(v)))
        for k, v in raw.items()
        if k in KNOWN_CRITERIA and isinstance(v, (int, float))
    }


WEIGHTS = load_weights()
# handoff_bonus: raw value IS the bonus (not scaled). Configured in
# meta/goal-selection-strategy.yaml like every other weight — no setdefault
# fallback (, rb-215 single-source-of-truth).

# Override-key prefix for aspirations.yaml — see world/conventions/capability-routing.md
# "Currently wired readers" list. Keep in sync with _OVERRIDE_FILE_PREFIX in tree.py.
_OVERRIDE_FILE_PREFIX = "aspirations."


def load_recurring_config():
    """Load recurring goal scoring params from core/config/aspirations.yaml.

    Routes through _config_overlay.merged_config so meta/config-overrides.yaml
    entries keyed `aspirations.recurring.*` take effect. Wires 7 params:
    urgency_base, urgency_log_scale, saturation_window, saturation_max_penalty,
    debt_threshold, debt_bonus, streak_mult (g-115-123, rb-335 — streak_mult
    renamed from streak_reset_multiplier 2026-05-18 / g-115-929 to consolidate
    with the literal variable name used at the two readers in
    aspirations_write.py complete_by and streak-break-reflector.py).
    Plus urgency_max (g-115-1090) and the FW-1 substantive_demotion_* family
    (2026-05-25, 7-agent feedback distillation).
    """
    defaults = {
        "urgency_base": 1.5, "urgency_log_scale": 1.5,
        "urgency_max": 4.0,
        "saturation_window": 4, "saturation_max_penalty": 4.0,
        "debt_threshold": 0.80, "debt_bonus": 3.0,
        "streak_mult": 2.0,
        # FW-1 (2026-05-25): substantive-availability demotion (see aspirations.yaml).
        "substantive_demotion_enabled": True,
        "substantive_demotion_margin": 0.5,
        "substantive_demotion_floor": 5.0,
        "substantive_demotion_overdue_exempt_ratio": 5.0,
        # : interval-scoped exemption for monitor-class recurring goals.
        # These MUST be listed here — the loop below iterates `defaults` as an
        # ALLOWLIST, so a key present in aspirations.yaml but absent from this dict
        # is silently discarded with no parse error and no warning. Values mirror
        # the shipped aspirations.yaml so behavior is identical whether or not a
        # given deployment's YAML carries the keys.
        "substantive_demotion_short_interval_hours": 6.0,
        "substantive_demotion_short_interval_exempt_ratio": 1.0,
        #  drain lane. Listed here for the SAME allowlist reason as the
        # two keys above: the loop below iterates `defaults`, so a key present in
        # aspirations.yaml but absent from this dict is silently discarded — the
        # K knob would read as its default forever with no parse error.
        "drain_lane_enabled": True,
        "drain_lane_interval_iterations": 5,
        #  cadence-stranded reallocation. Listed here for the SAME
        # allowlist reason as the keys above. UNIT IS overdue_ratio, NOT an
        # elapsed multiple: overdue_ratio = elapsed/interval - 1, so 2.0 means
        # elapsed >= 3x the interval.
        "realloc_overdue_ratio": 2.0,
    }
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        rc = asp_config.get("recurring", {})
        if isinstance(rc, dict):
            for k, default in defaults.items():
                v = rc.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


def load_reducer_selection_policy_config():
    """reducer_selection_policy from aspirations.yaml, via the same overlay path
    load_recurring_config uses so meta/config-overrides.yaml entries keyed
    `aspirations.reducer_selection_policy.*` take effect.

    The defaults dict is the ALLOWLIST, exactly as it is above: the loop iterates
    `defaults`, so a key present in the YAML but absent here is silently
    discarded and would read as its default forever with no parse error.
    """
    defaults = dict(reducer_selection_policy.DEFAULTS)
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        section = (overlay.merged_config("aspirations.yaml") or {}).get(
            "reducer_selection_policy", {})
        if isinstance(section, dict):
            for k, default in defaults.items():
                v = section.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


REDUCER_SELECTION_CONFIG = load_reducer_selection_policy_config()


RECURRING_CONFIG = load_recurring_config()


def load_cross_agent_surfacing_enabled():
    """Whether the selector surfaces sibling-queue goals routed via intended_agent.

    ENABLED 2026-07-15 (g-115-1848, part iii of g-115-1844). History: g-115-946
    built cross-agent SURFACING (collect_cross_agent_candidates); it was gated OFF
    2026-07-04 (g-115-1764 follow-up) because the EXECUTION path was unwired — the
    claim endpoint (aspirations_write.py claim()) resolves only world + the
    caller's own-agent queue, so a surfaced sibling-queue goal 404'd at claim ->
    hard selector livelock (g-115-1766; empirical: selector surfaced g-001-282
    intended_agent=alpha in bravo's queue, then aspirations-claim.sh -> 404).
    The execution path is now wired: collect_cross_agent_candidates stamps
    source='cross-agent:<owner>'; aspirations-select Phase 2.95 splits it into
    (effective_source='agent', cross_agent_owner); aspirations-execute Phase 4
    env-prefixes MIND_AGENT=<owner> on the claim so it resolves the OWNER's queue
    under the owner's identity — no 404. Prereq g-115-1847 (cross-agent-write.sh
    write-back helper) landed; wiring proven by test_goal_selector_cross_agent_pull.py
    + test_loop_state_save_cross_agent_owner.py + test_cross_agent_write.py.
    Reversible: set aspirations.yaml cross_agent_surfacing.enabled=false to gate off.
    """
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py")
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        block = asp_config.get("cross_agent_surfacing", {})
        if isinstance(block, dict) and block.get("enabled") is not None:
            return bool(block.get("enabled"))
    except Exception:
        pass
    return False


CROSS_AGENT_SURFACING_ENABLED = load_cross_agent_surfacing_enabled()


def load_iaus_config():
    """Load the utility-scorer flag + params from core/config/aspirations.yaml.

    g-306-32 (BRD Gap 8): the utility scorer is a second, flag-gated code path in
    score_goal(); the additive scorer stays the default. Routes through
    _config_overlay.merged_config so meta/config-overrides.yaml entries keyed
    `aspirations.iaus_selector.*` take effect. Default use_iaus=False keeps the
    additive scorer the live default (R1 hot-path mitigation) — zero behavior
    change until the sibling A/B (g-306-33) shows parity-or-improvement.
    urgency_max mirrors RECURRING_CONFIG so recurring_urgency scales to [0,1]
    against the same ceiling the additive path caps it at.
    """
    defaults = {
        "use_iaus": False,
        "primary_floor": 0.1,
        "watermark": 0.0,
        "bonus_scale": 4.0,
        "urgency_max": float(RECURRING_CONFIG.get("urgency_max", 4.0)),
    }
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        ic = asp_config.get("iaus_selector", {})
        if isinstance(ic, dict):
            for k, default in defaults.items():
                v = ic.get(k)
                if v is None:
                    continue
                if isinstance(default, bool):
                    # YAML parses `false` as bool already; the string branch
                    # defends config-overrides that store the flag as text.
                    defaults[k] = (
                        v.strip().lower() in ("true", "1", "yes", "on")
                        if isinstance(v, str) else bool(v)
                    )
                else:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


IAUS_CONFIG = load_iaus_config()


def load_per_goal_saturation_config():
    """Load per-goal rapid-repeat suppression config from aspirations.yaml.

    Tranche B 2026-04-20 (rb-390): suppresses the SAME goal_id firing
    multiple times within the recent session-completions window.
    Distinct from RECURRING_CONFIG['saturation_*'] which is class-level.
    """
    defaults = {
        "window_size": 8,
        "consecutive_threshold": 1,
        "suppress_penalty": -5.0,
    }
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        pgs = asp_config.get("per_goal_saturation", {})
        if isinstance(pgs, dict):
            for k, default in defaults.items():
                v = pgs.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


PER_GOAL_SATURATION_CONFIG = load_per_goal_saturation_config()


def load_cell_return_config():
    """Load the Go-Explore cell-return boost params from core/config/aspirations.yaml.

    BRD Gap 17 child C (g-306-49). Flag-gated, boost-only selection adjustment that
    mirrors the g-306-44 retrieve.py PPR blend. DEFAULT OFF: when ``enabled`` is
    false, apply_cell_return_boost() is a byte-identical no-op (no-regression by
    construction). When on, seeds PPR from the top-N highest-value archived cells and
    adds a bounded graph-proximity bonus to each candidate (reusing the g-306-47 store
    + g-306-48 matcher). Same overlay/type-coerce shape as the sibling config loaders.
    """
    defaults = {
        "enabled": False,
        "seed_top_n": 5,
        "bonus_scale": 3.0,
        "bonus_max": 1.5,
        "enrich_signature": False,
    }
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        cr = asp_config.get("cell_return", {})
        if isinstance(cr, dict):
            for k, default in defaults.items():
                v = cr.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


CELL_RETURN_CONFIG = load_cell_return_config()


def load_starvation_boost_config():
    """Load anti-starvation boost params from core/config/aspirations.yaml.

    g-115-5426 (2026-08-10). Params for apply_starvation_boost, the post-scoring
    pass that rescues aged, unclaimed, HIGH-priority NON-recurring goals from
    indefinite selection starvation. Recurring goals already have recurring_urgency
    (overdue_ratio), which stops ordering a row at its clamp (past the clamp and the
    overdue exemption bar the pass lifts a recurring row too: recurring_enabled,
    g-115-13930); one-shot goals had NO age-based term, so a one-shot goal's
    score is essentially fixed at filing time and a lone HIGH goal in a sprawling,
    low-completion aspiration never rises. DEFAULT ON, but no-regression by
    construction: a goal younger than min_age_hours gets ZERO boost, so normal
    selection is byte-identical for all but the genuine starvation population.
    Same overlay/type-coerce shape as the sibling config loaders; priority_multipliers
    (a nested dict) is merged key-by-key rather than type-coerced whole.
    """
    defaults = {
        "enabled": True,
        "min_age_hours": 12.0,
        "full_boost_age_hours": 36.0,
        "max_boost": 4.0,
        "recurring_enabled": True,  # : the lift for a recurring row past the urgency clamp
    }
    priority_multipliers = {"HIGH": 1.0, "MEDIUM": 0.0, "LOW": 0.0}
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        sb = asp_config.get("starvation_boost", {})
        if isinstance(sb, dict):
            for k, default in defaults.items():
                v = sb.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
            pm = sb.get("priority_multipliers")
            if isinstance(pm, dict):
                for pk, pv in pm.items():
                    if pv is not None:
                        priority_multipliers[str(pk)] = float(pv)
    except Exception:
        pass
    defaults["priority_multipliers"] = priority_multipliers
    return defaults


STARVATION_CONFIG = load_starvation_boost_config()


# Hoisted to module level for the reason _PULL_BOOST_DEFAULTS gives below: the loader
# swallows every overlay failure, so the FALLBACK must be pinnable apart from the
# shipped YAML that overrides it.
_DEADLINE_FLOOR_DEFAULTS = {
    "enabled": True,
    "window_days": 1,
    "margin": 0.5,
    "priorities": ["HIGH", "MEDIUM"],
}


def load_deadline_floor_config():
    """Load hard-deadline floor params from core/config/aspirations.yaml.

    g-115-11004 (2026-11-23). Params for apply_deadline_floor, the post-scoring pass
    that puts a goal whose OWN deadline is within window_days above the whole pool.
    DEFAULT ON, and no-regression by construction: a goal with no own deadline in the
    window gets no row key and no lift. window_days 1 is the deadline_urgency
    ladder's own top rung (<= 1 day, raw 3), so "due soon" means one thing in both
    places. margin is how far above the pool's top score a held row lands; 0.5 is
    the margin the pool-relative substantive-demotion cap already uses. priorities
    is a list and is read whole, never type-coerced.
    """
    defaults = dict(_DEADLINE_FLOOR_DEFAULTS)
    defaults["priorities"] = list(_DEADLINE_FLOOR_DEFAULTS["priorities"])
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        df = asp_config.get("deadline_floor", {})
        if isinstance(df, dict):
            for k, default in defaults.items():
                v = df.get(k)
                if v is not None and k != "priorities":
                    defaults[k] = type(default)(v)
            pr = df.get("priorities")
            if isinstance(pr, list) and pr:
                defaults["priorities"] = [str(p).upper() for p in pr]
    except Exception:
        pass
    return defaults


DEADLINE_FLOOR_CONFIG = load_deadline_floor_config()


#  (Runway Plan v4 step 4): the protect_class floor. A goal tagged protect_class is lifted to at least the
# pool_percentile-th score of the goals NOT tagged, by apply_protect_floor. Pool-relative on purpose, as the deadline floor
# is: a number written against today's score scale is cancelled by the next re-weighting (guard-5601).
_PROTECT_FLOOR_DEFAULTS = {
    "enabled": True,
    "pool_percentile": 0.75,
}


def load_protect_floor_config():
    """Load the protect_class floor params from core/config/aspirations.yaml (block protect_floor).

    DEFAULT ON, and no-regression by construction: a goal with no protect_class gets no row key and no
    lift, so selection is byte-identical outside the tagged set. pool_percentile is the share of the
    untagged pool a tagged goal is lifted to at least (0.75: the top quarter); it is read as a float
    in [0, 1] and anything else keeps the default.
    """
    defaults = dict(_PROTECT_FLOOR_DEFAULTS)
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        pf = overlay.merged_config("aspirations.yaml").get("protect_floor", {})
        if isinstance(pf, dict):
            for k, default in defaults.items():
                v = pf.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
            if not 0.0 <= defaults["pool_percentile"] <= 1.0:
                defaults["pool_percentile"] = _PROTECT_FLOOR_DEFAULTS["pool_percentile"]
    except Exception:
        pass
    return defaults


PROTECT_FLOOR_CONFIG = load_protect_floor_config()


# , the goal picker's part: the risk-answer floor. A goal that answers a line of the program risk list (tree
# node program-risks, core/config/conventions/risk-lines.md) is lifted above the pool by apply_risk_answer_floor while
# that line's state is trouble. Pool-relative, as the deadline floor is.
_RISK_ANSWER_FLOOR_DEFAULTS = {
    "enabled": True,
    "margin": 0.5,
}


def load_risk_answer_floor_config():
    """Load the risk-answer floor params from core/config/aspirations.yaml (block risk_answer_floor).

    DEFAULT ON, and no-regression by construction: with no list, no line in trouble or no answer among the
    candidates nothing is held, so selection is byte-identical. margin is how far above the pool's top score
    a held answer lands (the deadline floor's 0.5). `enabled: false`, in the file or as an override in
    meta/config-overrides.yaml, turns the pass off.
    """
    defaults = dict(_RISK_ANSWER_FLOOR_DEFAULTS)
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        rf = overlay.merged_config("aspirations.yaml").get("risk_answer_floor", {})
        if isinstance(rf, dict):
            for k, default in defaults.items():
                v = rf.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


RISK_ANSWER_FLOOR_CONFIG = load_risk_answer_floor_config()


def _protect_class_of(goal, config):
    """The goal's protect_class as a stripped non-empty string, or None. ONE reader for the emitter and the
    tests; a blank, null or non-string value is not a tag."""
    if not config.get("enabled"):
        return None
    value = goal.get("protect_class")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


# Hoisted to module level so the FALLBACK values are directly pinnable. They are
# not merely a formality: the loader swallows every overlay failure, and a world
# whose aspirations.yaml carries no pull_boost block runs on exactly these numbers.
# A mutation control that corrupted the in-function literal came back GREEN,
# because the test read load_pull_boost_config() and the shipped YAML overrode the
# damage — the effective config was pinned while the default it falls back to was
# not (guard-3534: a test is only protection if it can fail).
_PULL_BOOST_DEFAULTS = {
    "enabled": True,
    "boost": 4.0,
    "max_age_hours": 24.0,
}


def load_pull_boost_config():
    """Load dependency-pull boost params from core/config/aspirations.yaml.

    g-115-6590 (2026-08-17). Every existing anti-starvation term in this file is
    TIME-keyed (recurring_urgency, starvation_boost, the drain lane, the monitor
    interval arm); none is EVENT-keyed. A consumer goal that exists to drain a
    dependency the moment it MATERIALIZES therefore cannot be lifted by anything
    here — its urgency lives in the PRODUCER's event, which the scorer never sees.
    A producer sets ``pull_signal`` on the consumer goal when the dependency lands;
    this pass converts that event into rank.

    THE DEFAULT BOOST IS MEASURED, NOT PICKED. guard-1895 (2): sizing a scorer fix
    against the deterministic deficit rather than the NOISE WIDTH is what makes an
    intervention look like a fix while changing almost nothing. Measured live on
    this queue 2026-08-17 (1163 candidates): exploration_noise ~ U(0, 1.210)
    applied to 99.6% of candidates, with 44 candidates inside one noise width of
    the deterministic top. The goal's own acceptance bar is a pulled goal beating a
    top substantive 2 points above it, so the boost must clear 2 + 1.210 = 3.21.
    4.0 clears that and stays BELOW the 4.5 one 3.0-raw directive adds at the seed
    weight 1.5. That 4.5 is a reference point, NOT a ceiling: directive_boost is an
    unclamped sum of directive weights plus the strategic-focus weight
    (directive_boost_score, g-115-11004), so stacked directives exceed it. A single
    fresh USER directive still outranks a machine-generated pull — the same ordering
    argument load_starvation_boost_config makes for its own 4.0.

    max_age_hours is a SAFETY VALVE, not decoration, and it is why this pass does
    not depend on the clear working. Measured against coordination_merge._merge_goal
    the same day: a one-sided SET survives cross-box merge even when the other side
    is NEWER (good — the producer's write reaches the consumer), but CLEAR-BY-KEY-
    REMOVAL is RESURRECTED by the one-sided-key loop even when the clearer is
    strictly newer, and CLEAR-BY-NULL loses whenever the clearing write is not
    strictly newer than the set (last_modified is seconds-resolution, so a same-
    second tie is reachable). A lost clear would otherwise pin the consumer goal at
    rank 1 forever — strictly worse than the starvation being fixed. Ageing the
    signal out makes that failure self-healing.

    Same overlay/type-coerce shape as the sibling config loaders.
    """
    defaults = dict(_PULL_BOOST_DEFAULTS)
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        pb = asp_config.get("pull_boost", {})
        if isinstance(pb, dict):
            for k, default in defaults.items():
                v = pb.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


PULL_CONFIG = load_pull_boost_config()


_FAN_IN_DEFAULTS = {
    "enabled": True,
    "per_dependent": 1.2,
    "cap": 4.0,
    "priority_weights": {"HIGH": 1.0, "MEDIUM": 0.5, "LOW": 0.25},
}


def load_fan_in_config():
    """Load fan-in (dependency-inversion) boost params from aspirations.yaml.

    g-115-6590 item (2), 2026-08-28. Same overlay/type-coerce shape as the
    sibling config loaders. See ``apply_fan_in_boost`` for why the defaults are
    the values they are.
    """
    defaults = dict(_FAN_IN_DEFAULTS)
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        fb = asp_config.get("fan_in_boost", {})
        if isinstance(fb, dict):
            for k, default in defaults.items():
                v = fb.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


FAN_IN_CONFIG = load_fan_in_config()


# --- CRITICAL-BLOCKER-SURFACE GRAPH CENSUS () ---
# The critical_blocker_surface criterion used to read the STATIC
# world/team-state.yaml critical_blockers[] snapshot, written only by
# team-state-session-end.py at session end — a path a perpetual loop seldom
# reaches — so the term read 0 on every live row even when high-downstream
# roots existed.  moves the census to SELECT TIME: count the live,
# non-terminal dependents of each scored goal from the SAME dependency edges
# apply_fan_in_boost reads (blocked_by strings + goal_completed_after
# precondition rows, never depends_on — guard-4554), so the term fires the
# moment a 3+-downstream root is itself selectable. Pure given the queues and
# the scored list; unit-tested with a live positive control.
def critical_blocker_graph_census(world_aspirations, agent_aspirations, scored):
    """Return {goal_id: live_dependent_count} for every scored goal that IS a
    blocker, from the dependency graph at select time (g-306-828).

    Counts NON-TERMINAL dependents only, so the census falls as dependents close
    — decay is structural, exactly as apply_fan_in_boost's. Edges are read the
    same way as that pass: blocked_by strings and goal_completed_after
    precondition rows; depends_on is NEVER read (guard-4554: its values are
    dicts and would raise on a set union). An id both queues hold keys with the
    queue prefix (queue_key), so a cross-queue edge names the right goal. Only
    ids that appear on a scored row are kept — the census exists to score a
    candidate, not to lift an absent goal. Fail-open: malformed input -> {}.
    """
    if not isinstance(scored, list) or not scored:
        return {}
    scored_ids = set()
    for s in scored:
        if isinstance(s, dict):
            gid = s.get("goal_id")
            if isinstance(gid, str) and gid:
                scored_ids.add(gid)
    if not scored_ids:
        return {}
    key = queue_key(world_aspirations, agent_aspirations)
    counts = {}
    for source, asp in ([("world", a) for a in world_aspirations or []]
                        + [("agent", a) for a in agent_aspirations or []]):
        if not isinstance(asp, dict) or asp.get("status") != "active":
            continue
        for g in asp.get("goals", []) or []:
            if not isinstance(g, dict):
                continue
            if g.get("status") in TERMINAL_GOAL_STATUSES:
                continue
            gid = goal_record_id(asp, g)
            if gid is None:
                continue
            waits_on = []
            for bid in _ensure_list(g.get("blocked_by")):
                if isinstance(bid, str) and bid:
                    waits_on.append(key(source, bid))
            verification = g.get("verification")
            rows = verification.get("preconditions") if isinstance(verification, dict) else None
            for row in rows if isinstance(rows, list) else ():
                if isinstance(row, dict) and row.get("type") == "goal_completed_after":
                    tid = row.get("goal_id")
                    if isinstance(tid, str) and tid:
                        waits_on.append(key("world", tid))
            for bid in waits_on:
                if not bid or bid == gid:
                    continue
                counts[bid] = counts.get(bid, 0) + 1
    return {bid: n for bid, n in counts.items() if bid in scored_ids}


def apply_critical_blocker_surface(scored, world_aspirations, agent_aspirations, config):
    """Compute critical_blocker_surface for every scored row from the live graph
    (g-306-828). Mutates and returns ``scored`` in place; records the census in
    raw["critical_blocker_dependents"] so a nonzero term is auditable rather than
    a silent zero (the invisibility class g-306-828 was filed over).

    A row's term is compute_critical_blocker_surface(gid, census-as-entries,
    min_downstream, downstream_cap) — the SAME pure decision rule the snapshot
    read used, now fed by the graph census instead of the stale list. A row with
    no dependents scores 0.0. Config gate: disabled -> every row 0.0 (the term
    stays a known criterion; nothing else changes). Fail-open: never raises.
    """
    cbs_cfg = config or {}
    if not cbs_cfg.get("enabled"):
        for s in scored:
            if isinstance(s, dict):
                s.setdefault("raw", {})["critical_blocker_surface"] = 0.0
        return scored
    min_ds = cbs_cfg.get("min_downstream", 3)
    cap = cbs_cfg.get("downstream_cap", 10)
    census = critical_blocker_graph_census(world_aspirations, agent_aspirations, scored)
    entries = [{"goal_id": gid, "downstream_count": n} for gid, n in census.items()]
    for s in scored:
        if not isinstance(s, dict):
            continue
        gid = s.get("goal_id")
        s.setdefault("raw", {})["critical_blocker_dependents"] = census.get(gid, 0)
        s.setdefault("raw", {})["critical_blocker_surface"] = (
            compute_critical_blocker_surface(gid, entries, min_ds, cap))
    return scored


# --- OWNED-REDETECTION FLOOR () ---
# HOISTED to module level like _PULL_BOOST_DEFAULTS above, for the same
# mutation-proofing reason (guard-3534): the loader swallows every overlay
# failure, so a world whose aspirations.yaml carries no owned_redetection
# block runs on exactly these numbers, and a test that pins the EFFECTIVE
# config alone cannot catch damage to the fallback literal.
_OWNED_REDETECTION_DEFAULTS = {
    "enabled": True,
    "min_agents": 2,        # the goal's own verification threshold: re-detected by at least 2 agents
    "window_days": 7,       # ...within 7 days
}


def load_owned_redetection_config():
    """Load owned-redetection floor params from core/config/aspirations.yaml.

    g-115-11721 (2026-10-02). An OWNED regression — a detector re-firing on a
    finding whose owner goal is open — drew appended READINGS instead of work
    for weeks: g-115-10165 took 35 appended readings from five agents in ~2
    weeks and was never claimed, because nothing converted the repeats into a
    selection signal. This floor is the conversion: recheck markers (one short
    line per re-detecting agent, the stated disposal for the 0.5k ratchet
    lanes) become a selection-time hoist once DISTINCT agents re-detect an
    unclaimed owner within the window. Same overlay/type-coerce shape as the
    sibling loaders.
    """
    defaults = dict(_OWNED_REDETECTION_DEFAULTS)
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        od = asp_config.get("owned_redetection", {})
        if isinstance(od, dict):
            for k, default in defaults.items():
                v = od.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


OWNED_REDETECTION_CONFIG = load_owned_redetection_config()


def pull_signal_live_age_hours(sig, config, now=None):
    """Config-aware view of the pull_signal liveness rule for THIS file.

    Returns the signal's age in hours (clamped at 0.0) when it is LIVE, or
    ``None`` when it is absent, malformed, aged out, or implausibly far in the
    future. Two callers in this file consume it and they must never disagree:

      * ``apply_pull_boost`` — converts a live signal into RANK.
      * the recurring hour gate — converts a live signal into ELIGIBILITY.

    THE ARITHMETIC IS NOT HERE, AND THAT IS THE POINT (g-115-6590, 2026-08-30).
    The bounds, the parse and the skew tolerance live in
    ``pull_signal_producer.live_age_hours``; this function adds exactly one thing
    on top of it — the ``enabled`` gate — and unpacks the config. Until 2026-08-30
    this file carried its own copy of that arithmetic. The two copies AGREED
    (verified across 0.5/12/23.9/25/100h plus the absent-signal case), which is
    precisely why the duplication was survivable long enough to become load-bearing:
    the g-353-62 review named the residual as "one predicate per FILE, not one per
    mechanism", and agreeing today is not the same as being one rule. Direction is
    forced, not chosen: this file is HYPHENATED and cannot be imported by name, so
    the shared half can only sit on the producer's side. Do not re-inline it here.

    WHY ONE PREDICATE AND NOT TWO COPIES (g-115-6590, 2026-08-28). The
    boost shipped 2026-08-17 reading this predicate inline, and the eligibility
    half did not exist at all -- so a not-yet-due recurring consumer carrying a
    live signal was dropped by the hour gate BEFORE ``apply_pull_boost`` ran over
    the already-scored list, and the boost could never see it. Measured on this
    queue 2026-08-28: g-306-284 held a live signal (set 14:14:34, 22 min old)
    while ZERO of 1375 returned candidates carried the field, i.e. the boost was
    operating on an empty set. Re-implementing the liveness test at the second
    call site would let the two halves drift into disagreeing about which signals
    are live -- a goal admitted by one and ignored by the other -- so both call
    this.

    THE SKEW TOLERANCE IS LOAD-BEARING, NOT DEFENSIVE PADDING, and it is why the
    shared helper does not use ``hours_since``: that helper folds ANY future timestamp into
    "corrupt" and returns None. Correct for its own callers, wrong here -- the
    signal is written on the PRODUCER's box and read on the CONSUMER's, so a
    producer even seconds ahead stamps a ``set_at`` in the reader's future and
    inheriting ``hours_since`` would silently drop the pull (guard-3221, the exact
    consumer-does-not-receive-what-the-producer-sent failure this mechanism lives
    inside). So: a SIGNED age with a bounded skew tolerance treated as live, and
    anything further ahead treated as bogus rather than clamped -- clamping would
    let a far-future stamp hold the lift for as long as the skew, the unbounded
    case ``max_age_hours`` exists to prevent.

    Respects ``enabled``: a disabled pull_boost config yields no lift on EITHER
    axis, so one flag still turns the whole mechanism off.
    """
    if not config.get("enabled"):
        return None
    return _pull_live_age_hours(
        sig, now or datetime.now(), float(config.get("max_age_hours", 24.0)))


def load_user_signal_boost_config():
    """Load user-signal boost params from core/config/aspirations.yaml.

    Tranche C 2026-04-20 (rb-390): reweights goals based on fresh user-signal
    evidence in <agent>/session/user-signal-snapshot.yaml, which
    user-signal-refresh.py writes at every iteration close.

    Only silence_48h_boost is read (score_goal criterion 7d). The other four
    weighed per-goal fields and have had no effect since that path was retired
    on 2026-04-24 (g-252-03).

    Natural gate: snapshot existence. No separate `enabled` flag — if the
    snapshot is missing or empty, every boost path evaluates to zero.
    """
    defaults = {
        "reply_boost": 2.5,           # user_signal_kind == "reply" on this thread
        "directive_boost": 3.0,       # user_signal_kind == "directive"
        "silence_48h_boost": 1.5,     # pending-question silent ≥48h — surface the ask
        "override_penalty": -2.0,     # user override superseded this thread
        "thread_active_boost": 1.0,   # user_thread_id appears in any recent-activity list
    }
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        # Block name matches the scorer criterion (user_signal_boost) —
        # keep these two in sync. DO NOT rename without matching score_goal().
        usb = asp_config.get("user_signal_boost", {})
        if isinstance(usb, dict):
            for k, default in defaults.items():
                v = usb.get(k)
                if v is not None:
                    defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


USER_SIGNAL_BOOST_CONFIG = load_user_signal_boost_config()


def load_user_signal_snapshot():
    """Read <agent>/session/user-signal-snapshot.yaml if present.

    Fail-open: missing file, parse error, or wrong shape → empty dict.
    Called once per goal-selector invocation (one-shot script; iteration-close.sh
    refreshes the file at every close, through user-signal-refresh.py).
    """
    try:
        snap_path = AGENT_DIR / "session" / "user-signal-snapshot.yaml"
        if not snap_path.exists():
            return {}
        with open(snap_path, encoding="utf-8") as f:
            data = _yaml_safe_load(f) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


USER_SIGNAL_SNAPSHOT = load_user_signal_snapshot()


def load_class_balance_config():
    """Load work-class balance params from core/config/aspirations.yaml.

    Tranche C 2026-04-20 (rb-390): pulls under-represented work_class values
    up when the last-N session completions distribution drifts from the
    configured targets. Addresses the work-mix skew failure mode (framework
    maintenance accumulating gravity unopposed).

    Natural gate: `targets` non-empty. No separate `enabled` flag — an empty
    targets map means the criterion contributes zero.
    """
    defaults = {
        "window_size": 20,
        "max_boost": 2.0,             # cap for under-represented class
        "max_penalty": -2.0,          # cap for over-represented class
        "targets": {},                # {work_class: fraction}; empty → disabled
    }
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        asp_config = overlay.merged_config("aspirations.yaml")
        cb = asp_config.get("class_balance", {})
        if isinstance(cb, dict):
            for k, default in defaults.items():
                v = cb.get(k)
                if v is not None:
                    if isinstance(default, dict):
                        defaults[k] = v if isinstance(v, dict) else {}
                    else:
                        defaults[k] = type(default)(v)
    except Exception:
        pass
    return defaults


CLASS_BALANCE_CONFIG = load_class_balance_config()


def load_agent_role_multipliers():
    """Load per-agent work_class multipliers from meta/goal-selection-strategy.yaml.

    Magic Wand 4 (bravo session-61, 2026-05-07): encodes agent role into goal
    scoring without per-iteration LLM metacognition. Format:
    {agent_name: {work_class: multiplier_float}}. Empty dict on missing key,
    parse error, or wrong shape — fail-open (criterion contributes zero,
    identical to today's scoring).

    Multiplier interpretation: positive = score boost, zero = no effect.
    Values are NOT clamped to [0, 3] like the weights table — they are
    per-class scaling factors meant to live in the [0.0, 2.0] range
    (e.g., 0.3 dampens by 70%, 1.5 boosts by 50%).
    """
    try:
        with open(META_GOAL_SELECTION, encoding="utf-8") as f:
            meta = _yaml_safe_load(f) or {}
        v = meta.get("agent_role_multipliers", {})
        if not isinstance(v, dict):
            return {}
        return v
    except Exception:
        return {}


AGENT_ROLE_MULTIPLIERS = load_agent_role_multipliers()


def compute_role_affinity(agent_name, goal_class, multipliers):
    """Return the role_affinity raw value for (agent, goal_class).

    Pure function — no module state. Extracted to top level so tests can
    exercise the decision rule without setting up a full score_goal call.

    Returns 0.0 (zero contribution) when:
    - agent_name is empty/None
    - goal_class is None/empty
    - agent has no entry in multipliers
    - agent's entry is not a dict (corrupt config)
    - goal_class has no entry under that agent
    - the looked-up value cannot be coerced to float

    "unclassified" is NOT special-cased here. It resolves through the table
    like any other class, so its value is whatever the config says (g-115-8789).
    """
    # : the hardcoded `goal_class == "unclassified"` short-circuit
    # that used to sit here made the seven `unclassified:` rows in
    # meta/goal-selection-strategy.yaml DEAD CONFIG — the function returned
    # before ever reading them. Measured: compute_role_affinity('alpha',
    # 'unclassified', {'alpha': {'unclassified': 0.9}}) returned 0.0.
    #
    # Its stated rationale was "removing this exclusion would attribute
    # role_affinity to backfill-pending goals" (criterion 7e precedent). That
    # premise is FALSIFIED. Those goals are not backfill-PENDING, they are
    # backfill-UNREACHABLE: backfill-work-class.py skips on
    # `if existing: continue`, and "unclassified" is truthy, so a goal that
    # already stores it can never be re-resolved by the tool that exists.
    # Measured 2026-09-03 on the live queue: 587 of 2388 non-terminal goals
    # (24.6%, 40 of them HIGH) store unclassified-or-absent, and the share has
    # not moved in five weeks across a completed coverage sweep (
    # added 36 mapping rows; open-goal share went 24.9% -> 24.7%).
    #
    # The exclusion is therefore not a temporary stance during a migration —
    # it is a permanent 0.0 for a quarter of the corpus, applied to all seven
    # agents at once. Removing it is deliberately BEHAVIOUR-PRESERVING on its
    # own: with the shipped table still reading `unclassified: 0.0`, this
    # returns exactly 0.0 as before. The value now lives in ONE place (the
    # config, per guard-134) instead of being hardcoded here and duplicated
    # there, so changing it is a visible config edit rather than a code change.
    #
    # NOTE the criterion 7e precedent does NOT transfer, and that is why only
    # this term changed: 7e excludes "unclassified" from a DENOMINATOR (a share
    # computation, where an unknown class genuinely cannot participate), while
    # this term is a per-goal MULTIPLIER (where exclusion means a veto). Same
    # word, opposite consequence.
    if not agent_name or not goal_class:
        return 0.0
    if not isinstance(multipliers, dict):
        return 0.0
    agent_mults = multipliers.get(agent_name, {})
    if not isinstance(agent_mults, dict):
        return 0.0
    try:
        return float(agent_mults.get(goal_class, 0.0))
    except (TypeError, ValueError):
        return 0.0


def load_handoff_config():
    """Load cross-agent handoff scoring params from core/config/aspirations.yaml.

    handoff_bonus: scoring bonus when goal.handoff_to == current MIND_AGENT.
    handoff_sender_penalty: penalty applied to goals.handoff_to == OTHER agent
      (prevents the sender from taking back their own routed work).
    handoff_aging:
      warn_hours: receiver-side escalating-bonus onset
      escalate_hours: aspirations-precheck board-post + notify age
      sender_decay_hours: sender-side silence-gated decay window
      partner_active_threshold_min: below this (minutes of silence),
        penalty stays full regardless of handoff age
    """
    defaults = {
        "handoff_bonus": 0.30,
        "handoff_sender_penalty": -2.5,
        "warn_hours": 48,
        "escalate_hours": 72,
        "sender_decay_hours": 4,
        "partner_active_threshold_min": 30,
    }
    try:
        with open(CONFIG_DIR / "aspirations.yaml", encoding="utf-8") as f:
            asp_config = _yaml_safe_load(f)
        scoring = asp_config.get("scoring", {}) or {}
        if "handoff_bonus" in scoring:
            defaults["handoff_bonus"] = float(scoring["handoff_bonus"])
        if "handoff_sender_penalty" in scoring:
            defaults["handoff_sender_penalty"] = float(scoring["handoff_sender_penalty"])
        aging = asp_config.get("handoff_aging", {}) or {}
        for k in ("warn_hours", "escalate_hours", "sender_decay_hours"):
            if k in aging:
                defaults[k] = int(aging[k])
        if "partner_active_threshold_min" in aging:
            defaults["partner_active_threshold_min"] = int(aging["partner_active_threshold_min"])
    except Exception:
        pass
    return defaults


HANDOFF_CONFIG = load_handoff_config()


def load_critical_blocker_surface_config():
    """Load critical-blocker-surface scoring params from core/config/aspirations.yaml.

    g-305-07 (bravo US-07): surface long-blocked-but-EXECUTABLE bottleneck goals
    recorded in world/team-state.yaml critical_blockers[] (written by
    aspirations-consolidate Step 8.87, purged by team-state-sync-blockers.py once
    resolved) so a high-downstream-unlock goal doesn't get out-ranked
    indefinitely -- "break one, unlock five."

    enabled:        master switch (default False -- opt-in, like co_invest).
    min_downstream: ignore entries below this downstream_count (noise floor).
    downstream_cap: normalize the boost -- downstream_count >= cap scores 1.0.
    """
    defaults = {"enabled": False, "min_downstream": 3, "downstream_cap": 10}
    try:
        with open(CONFIG_DIR / "aspirations.yaml", encoding="utf-8") as f:
            asp_config = _yaml_safe_load(f)
        block = asp_config.get("critical_blocker_surface", {}) or {}
        if "enabled" in block:
            defaults["enabled"] = bool(block["enabled"])
        if "min_downstream" in block:
            defaults["min_downstream"] = int(block["min_downstream"])
        if "downstream_cap" in block:
            defaults["downstream_cap"] = int(block["downstream_cap"])
    except Exception:
        pass
    return defaults


def compute_critical_blocker_surface(goal_id, critical_blockers, min_downstream, downstream_cap):
    """Pure boost computation for the critical_blocker_surface criterion ().

    Returns min(downstream_count, cap) / cap in [0, 1] when goal_id matches a
    team-state.critical_blockers[] entry whose downstream_count >= min_downstream;
    0.0 otherwise. Fully fail-open: bad/missing inputs -> 0.0, never raises.
    Extracted (mirrors compute_role_affinity) so the decision rule is unit-
    testable without subprocess or file I/O. critical_blockers entries are
    unique by goal_id (top-3 bottlenecks), so the first id match is terminal.
    """
    if not goal_id or not isinstance(critical_blockers, list):
        return 0.0
    try:
        cap = float(downstream_cap)
    except (TypeError, ValueError):
        return 0.0
    if cap <= 0:
        return 0.0
    for cb in critical_blockers:
        if not isinstance(cb, dict) or cb.get("goal_id") != goal_id:
            continue
        ds = cb.get("downstream_count")
        if isinstance(ds, (int, float)) and not isinstance(ds, bool) and ds >= min_downstream:
            return min(float(ds), cap) / cap
        return 0.0  # matched the goal but ds missing/below-floor/non-numeric
    return 0.0  # no matching entry


CRITICAL_BLOCKER_SURFACE_CONFIG = load_critical_blocker_surface_config()


def parse_outcome_alignment_block(block):
    """Pure parse of the aspirations.yaml `outcome_alignment` value -> (cfg, rejected).

    cfg is the defaults overlaid with every value the schema accepts; rejected
    names each key whose value it refused (that key keeps its default), or is
    ["<block>"] when the block is present but is not a mapping. A key the block
    does not carry is not rejected: it is the default. None (no block) is the
    defaults with nothing rejected. Schema: enabled is a bool, so the string
    "false" and the int 0 are refused, never coerced; prove_weight and
    gate_penalty are numbers >= 0, and a bool is not one (g-391-43).
    """
    cfg = {"enabled": True, "prove_weight": 5.0, "gate_penalty": 1.5}
    if block is None:
        return cfg, []
    if not isinstance(block, dict):
        return cfg, ["<block>"]
    rejected = []
    if "enabled" in block:
        if isinstance(block["enabled"], bool):
            cfg["enabled"] = block["enabled"]
        else:
            rejected.append("enabled")
    for key in ("prove_weight", "gate_penalty"):
        if key not in block:
            continue
        v = block[key]
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
            cfg[key] = float(v)
        else:
            rejected.append(key)
    return cfg, rejected


def load_outcome_alignment_config():
    """outcome_alignment from aspirations.yaml, through the same overlay path
    load_recurring_config uses (meta/config-overrides.yaml can tune it).

    The outcome ledger (world/knowledge/outcomes.yaml, read only through _outcome_ledger) is
    the machine-read form of strategy: a goal whose aspiration is in an OPEN
    outcome's `proven_by` gains prove_weight, one in its `gates` loses
    gate_penalty (recurring and "Unblock:" goals exempt). The sizing arithmetic is
    stated beside the block in aspirations.yaml. parse_outcome_alignment_block is
    the allowlist and the schema: a value it refuses keeps its default AND is
    named in one stderr WARN line, and so is a config that cannot be read, so a
    mistyped block never runs the defaults silently (g-391-43). Without a ledger
    the criterion is 0.0 for every goal.
    """
    cfg, _ = parse_outcome_alignment_block(None)  # the defaults
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py"
        )
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        cfg, rejected = parse_outcome_alignment_block(
            overlay.merged_config("aspirations.yaml").get("outcome_alignment"))
    except Exception as e:
        print(f"[goal-selector] WARN: outcome_alignment config unreadable "
              f"({type(e).__name__}: {e}) -- running the defaults {cfg}", file=sys.stderr)
        return cfg
    if rejected:
        print(f"[goal-selector] WARN: outcome_alignment in aspirations.yaml (or a "
              f"meta/config-overrides.yaml override) has value(s) the loader refused: "
              f"{', '.join(rejected)} -- each keeps its default; effective config {cfg}. "
              f"Expected: enabled true|false, prove_weight and gate_penalty a number "
              f">= 0, the block a mapping.", file=sys.stderr)
    return cfg


OUTCOME_ALIGNMENT_CONFIG = load_outcome_alignment_config()

# Run cache for the outcome ledger; None = not read yet this run. Tests reset it
# after pointing WORLD_DIR at a fixture world.
_OUTCOME_LEDGER_STATE = None


def load_outcome_ledger_state():
    """The OPEN outcomes' lane maps, read once per run from WORLD_DIR/knowledge/outcomes.yaml.

    Returns {"present", "error", "lanes": {queue: {"prove": {asp: [oc ids]},
    "gate": {asp: [oc ids]}}}, "open": [outcomes]}, the lanes keyed by queue
    (world|agent) as the close gate matches them (g-391-25). The authoritative
    copy is pulled first (best-effort; under own-cloud the local tree is a
    read-through cache). Fail-open: an unreadable
    ledger yields empty maps plus its error, which emit_outcome_alignment_banner
    reports in one line; nothing here raises into score_goal.
    """
    global _OUTCOME_LEDGER_STATE
    if _OUTCOME_LEDGER_STATE is not None:
        return _OUTCOME_LEDGER_STATE
    state = {"present": False, "error": None, "lanes": {}, "open": [],
             "outcomes": [], "empty_advisory": None}
    if WORLD_DIR is not None:
        path = _outcome_ledger.ledger_path(WORLD_DIR)
        try:
            import storage_backend
            storage_backend.get_backend().refresh(path)
        except Exception as exc:  # absent or unreachable: the local copy decides
            try:
                storage_backend.note_swallowed_backend_error("refresh", path, exc)
            except Exception:
                pass
        led = _outcome_ledger.load(path)
        state["present"] = led["present"]
        state["error"] = led["error"]
        if not led["error"]:
            state["lanes"] = {q: _outcome_ledger.lane_maps(led["outcomes"], q)
                              for q in _outcome_ledger.VALID_QUEUES}
            state["outcomes"] = led["outcomes"]
            state["open"] = _outcome_ledger.open_outcomes(led["outcomes"])
            # : a present ledger with zero outcomes is advisory, not silence.
            state["empty_advisory"] = _outcome_ledger.empty_ledger_advisory(led)
    _OUTCOME_LEDGER_STATE = state
    return state


def _held_wait_outcomes(goal, st=None):
    """: the OPEN outcomes this goal WAITS on that are still below the
    level it asked for. Empty list when the goal names no wait_outcome, the ledger
    is absent/unreadable, or every awaited outcome has reached its level.

    Reads the run-cached ledger state (load_outcome_ledger_state). A goal carrying
    wait_outcome is held while any awaited outcome is still below the level; this
    is the gate that survives the blocker's completion, unlike a blocked_by edge
    which clears when the proof goal closes NOT PROVEN (rb-1526/guard-4609).
    """
    wait = _outcome_ledger._id_list(goal.get("wait_outcome"))
    if not wait:
        return []
    st = st if st is not None else load_outcome_ledger_state()
    if not st.get("present") or st.get("error"):
        return []
    led = {"present": True, "error": None, "outcomes": st.get("outcomes", [])}
    return _outcome_ledger.held_wait_outcomes(goal, led)


def _fmt_wait(h):
    """One clause naming a held wait_outcome for a block detail."""
    if h.get("unknown"):
        return f"{h['id']} (unknown outcome — held until the ledger names it)"
    want = h.get("wanted") or h.get("required_level") or "its required level"
    return f"{h['id']} (level {h.get('level') or 'unset'} < {want})"


def outcome_alignment_raw(goal, asp_id, state=None, config=None, source="world"):
    """(raw value, reason) of outcome_alignment for one goal; pure given state.

    +prove_weight when the goal's aspiration is in proven_by of an OPEN outcome;
    -gate_penalty when it is in gates of one, unless the goal is recurring or
    titled "Unblock:" (upkeep and unblocking are not premature polish). Both
    apply when an aspiration sits in lanes of two different outcomes. The reason
    names the outcome ids, e.g. "proves oc-001 (+5)". Only lanes in the goal's
    own queue count, as in the close gate (g-391-25); `source` maps to that
    queue by _outcome_ledger.queue_of_source ("cross-agent:<owner>" is agent).
    """
    cfg = config if config is not None else OUTCOME_ALIGNMENT_CONFIG
    if not cfg.get("enabled") or not asp_id:
        return 0.0, None
    st = state if state is not None else load_outcome_ledger_state()
    value = 0.0
    parts = []
    lanes = st.get("lanes", {}).get(_outcome_ledger.queue_of_source(source)) or {}
    prove = lanes.get("prove", {}).get(asp_id)
    if prove:
        value += cfg["prove_weight"]
        parts.append(f"proves {', '.join(prove)} (+{cfg['prove_weight']:g})")
    gated = lanes.get("gate", {}).get(asp_id)
    if (gated and not goal.get("recurring")
            and not str(goal.get("title") or "").startswith("Unblock:")):
        value -= cfg["gate_penalty"]
        parts.append(f"gated by {', '.join(gated)} (-{cfg['gate_penalty']:g})")
    return value, ("; ".join(parts) or None)


def outcome_alignment_active():
    """True when the criterion can move a ranking: enabled AND weighted (rb-215:
    a weight absent from the live meta is OFF)."""
    return bool(OUTCOME_ALIGNMENT_CONFIG.get("enabled")) and WEIGHTS.get("outcome_alignment", 0.0) > 0


def emit_outcome_alignment_banner(aspirations, floor_status=None, scored_rows=None,
                                  agent_aspirations=None):
    """Outcome-ledger advisories, one stderr line each; returns them for the
    scorer-verdict sidecar. Fail-open by construction (reads the run cache).

    (1) the ledger is unreadable: outcome_alignment contributed 0.0 this run;
    (2) open outcomes exist but the criterion is OFF (disabled, or no positive
        meta weight -- rb-215: absent = off);
    (3) ORPHANED: an OPEN outcome whose proven_by lanes hold ZERO live
        (pending/in-progress) goals in the queues this run loaded (world + own),
        so nothing selectable can prove it (outcome-ledger.sh status counts every
        queue);
    (3b) STARVED: an OPEN outcome whose proving lanes hold live goals, yet the
        scorer returned none of them for this runner this run (each blocked,
        deferred, not yet due, claimed elsewhere or another lane's). Needs `scored_rows`, the
        scorer's output: a caller that has not scored passes None and gets no
        (3b) line, so an unscored run never reports a lane as starved (g-391-24);
    (4) the strategic-focus floor yielded to a proving pick.

    `aspirations` is the world queue and `agent_aspirations` this runner's own
    queue. Lines (3) and (3b) count each outcome only in its own queue, as the
    close gate does (g-391-25): an agent-queue goal sharing a world lane's id
    neither keeps the world outcome off the ORPHANED line nor off STARVED.
    """
    st = load_outcome_ledger_state()
    lines = []
    if st.get("empty_advisory"):
        lines.append(f"OUTCOME-ALIGNMENT: {st['empty_advisory']}")
    if st.get("error"):
        lines.append(f"OUTCOME-ALIGNMENT: outcome ledger unreadable ({st['error']}); "
                     f"outcome_alignment contributed 0.0 this run. Check: bash "
                     f"core/scripts/outcome-ledger.sh validate")
    elif st.get("open"):
        if not outcome_alignment_active():
            lines.append(f"OUTCOME-ALIGNMENT: criterion OFF (aspirations.yaml outcome_alignment."
                         f"enabled, or no positive outcome_alignment weight in the meta "
                         f"goal-selection-strategy; absent = off) -- {len(st['open'])} open "
                         f"outcome(s) are not steering selection.")
        live = {"world": {}, "agent": {}}
        for q, asps in (("world", aspirations), ("agent", agent_aspirations)):
            for a in asps or []:
                if isinstance(a, dict) and a.get("id"):
                    live[q][a["id"]] = live[q].get(a["id"], 0) + _outcome_ledger.live_goal_count(a)
        for o in st["open"]:
            # An invalid queue is in no queue, as in lane_maps and the close gate.
            oq = str(o.get("queue") or _outcome_ledger.DEFAULT_QUEUE).strip().lower()
            n_live = sum(live.get(oq, {}).get(a, 0) for a in o["proven_by"])
            lanes = ", ".join(o["proven_by"]) or "no proven_by lane"
            if n_live == 0:
                lines.append(f"OUTCOME-ALIGNMENT: {o['id']} is OPEN with ZERO live goals in its "
                             f"proving lane(s) ({lanes}) in the queues this run loaded -- "
                             f"nothing selectable can prove it.")
            elif (scored_rows is not None
                  and not any(r.get("aspiration_id") in o["proven_by"]
                              and _outcome_ledger.queue_of_source(r.get("source")) == oq
                              for r in scored_rows)):
                lines.append(f"OUTCOME-ALIGNMENT: {o['id']} is OPEN with {n_live} live goal(s) in "
                             f"its proving lane(s) ({lanes}) but 0 selectable for {AGENT_NAME} "
                             f"this run (blocked, deferred, not yet due, claimed elsewhere or "
                             f"another lane's; `goal-selector.sh blocked` lists the blocked and "
                             f"deferred ones) -- nothing "
                             f"{AGENT_NAME} can pick proves it.")
    if (floor_status or {}).get("yielded_to_outcome_proof"):
        lines.append(f"OUTCOME-ALIGNMENT: the strategic-focus floor yielded -- the scorer's top "
                     f"eligible pick {floor_status.get('outcome_proof_goal')} proves an open "
                     f"outcome, so the directive lane was not hoisted over it.")
    for line in lines:
        print(f"[goal-selector] {line}", file=sys.stderr)
    return lines


# Sentinel for the team-state read cache. None = not yet read this run.
# Any dict (including {}) means the read has already happened — a repeat
# call returns the cached value. Declared BEFORE the function that uses it
# so the module's read order matches its runtime order.
_TEAM_STATE_CACHE = None

# Parse-or-restore retry budget for the team-state read (rb-2429). team-state.yaml
# is written by every agent via _atomic_write_with_fallback (core/scripts/_fileops.py),
# which under sustained multi-agent sync contention can fall back to an in-place
# truncate-rewrite (~25.7% of bursts, world/conventions/file-system-resilience.md).
# That rewrite completes in ms, so a few short retries clear a transient partial-YAML
# read before the reader fails open. Worst-case added latency = RETRIES * RETRY_SLEEP.
_TEAM_STATE_READ_RETRIES = 3
_TEAM_STATE_READ_RETRY_SLEEP = 0.05  # seconds between retries


def _load_team_state_cached():
    """Read world/team-state.yaml once and cache for the selector run.

    The sender-side handoff penalty decay is gated by partner liveness
    (agent_status.<partner>.last_active). We read the file exactly once per
    selector invocation — not once per scored goal — to avoid per-goal I/O.
    Missing file → {} (legitimate pre-coordination state).

    Parse-or-restore recovery (rb-2429): team-state.yaml is written by every
    agent via _atomic_write_with_fallback (core/scripts/_fileops.py), which
    under sustained multi-agent sync contention exhausts its os.replace retry
    budget and falls back to an in-place truncate-rewrite (~25.7% of bursts per
    world/conventions/file-system-resilience.md). An unlocked reader caught
    mid-fallback sees partial YAML. team-state is ADVISORY scoring input
    (handoff liveness, critical_blockers) — never correctness-critical for
    selection — so a partial/unreadable read must NOT crash the whole selector.
    Retry a few times (the in-place write completes in ms), then fail open to {}.
    The empty dict is cached for the rest of the run, consistent with the
    read-once contract, so a persistently-broken file does not re-spin per goal.
    """
    global _TEAM_STATE_CACHE
    if _TEAM_STATE_CACHE is not None:
        return _TEAM_STATE_CACHE
    path = WORLD_DIR / "team-state.yaml"
    if not path.exists():
        _TEAM_STATE_CACHE = _compose_rows({})
        return _TEAM_STATE_CACHE
    last_err = None
    for attempt in range(_TEAM_STATE_READ_RETRIES):
        try:
            with open(path, "r", encoding="utf-8") as f:
                _TEAM_STATE_CACHE = _compose_rows(_yaml_safe_load(f) or {})
            return _TEAM_STATE_CACHE
        except (OSError, yaml.YAMLError) as e:
            last_err = e
            if attempt < _TEAM_STATE_READ_RETRIES - 1:
                time.sleep(_TEAM_STATE_READ_RETRY_SLEEP)
    # All retries saw a partial/unreadable file — fail open to {} (advisory
    # input). Crashing here would block goal selection every iteration until
    # the contending writer finishes (rb-2429). Warn on stderr for visibility;
    # stdout (the selector's JSON) is untouched.
    print(
        f"[goal-selector] WARN: team-state.yaml unreadable after "
        f"{_TEAM_STATE_READ_RETRIES} attempts "
        f"({type(last_err).__name__}: {last_err}); failing open to {{}} — "
        f"handoff-liveness + critical-blocker scoring disengaged this run (rb-2429)",
        file=sys.stderr,
    )
    _TEAM_STATE_CACHE = _compose_rows({})
    return _TEAM_STATE_CACHE


def _compose_rows(core_doc):
    """Overlay per-agent row files onto the core team-state doc (
    sharding — agent_status rows live in world/team-state/agents/*.yaml;
    rows win newest-wins over core residuals). Fail-open: composition
    errors return the core doc unchanged (advisory input, rb-2429 spirit)."""
    try:
        from _team_state import compose_state
        return compose_state(core_doc, WORLD_DIR)
    except Exception as e:  # noqa: BLE001 — advisory input never crashes selection
        print(f"[goal-selector] WARN: team-state row compose failed "
              f"({type(e).__name__}: {e}); using core file only", file=sys.stderr)
        return core_doc


_SKILL_QUALITY_CACHE = {}


def _load_skill_quality_cached():
    """Read meta/skill-quality.yaml once and cache for the selector run.

    skill_affinity (criterion 12) previously called read_yaml_file per
    CANDIDATE — the same ~18KB YAML parsed once per scored goal. Measured
    2026-08-21 (alpha, 1,335 candidates): 27.9ms of the 29.9ms
    per-goal scoring cost — ~37s of a ~40s selector invocation spent
    re-parsing one unchanged file for the second-lowest-weighted criterion.
    One snapshot per process is also the CORRECT read, not merely the cheap
    one: a mid-invocation edit to skill-quality.yaml must not let two
    candidates score against different quality tables in the same ranking.
    Keyed by str(SKILL_QUALITY_PATH) rather than a bare singleton so tests
    and perf probes that repoint the module attribute get a fresh parse
    instead of a stale hit. Mirrors _load_team_state_cached above. Callers
    treat the returned dict as READ-ONLY (guard-1663: never mutate a
    shared-cache record).
    """
    key = str(SKILL_QUALITY_PATH)
    if key not in _SKILL_QUALITY_CACHE:
        _SKILL_QUALITY_CACHE[key] = read_yaml_file(SKILL_QUALITY_PATH)
    return _SKILL_QUALITY_CACHE[key]


PRIORITY_MAP = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}
# Inverse of PRIORITY_MAP: numeric raw["priority"] -> name, for apply_starvation_boost
# (), which gates the anti-starvation lift on the named-priority multipliers.
_PRIORITY_NUM_TO_NAME = {v: k for k, v in PRIORITY_MAP.items()}


def _ensure_list(val, default=None):
    """Normalize a JSONL field that should be a list. Strings become [string].

    Use this for every list-typed JSONL field (blocked_by, participants, tags).
    Raw .get() on these fields will silently iterate characters if the data is
    a string, producing wrong results without any error.
    """
    if val is None:
        return default if default is not None else []
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        return [val]
    return default if default is not None else []


def _is_agent_eligible(participants, agent_name):
    """Check if current agent can execute a goal based on participants.

    - ["agent"]: any agent (backward compatible wildcard)
    - ["user"]: not eligible
    - ["alpha"]: only alpha
    - ["alpha", "user"]: alpha + user collaborative
    - Empty/default: treated as ["agent"]
    """
    if not participants:
        return True
    if participants == ["user"]:
        return False
    if "agent" in participants:
        return True
    if agent_name and agent_name in participants:
        return True
    # Only specific agent names remain, and we're not one of them
    non_user = [p for p in participants if p != "user"]
    return not non_user  # True only if nothing but "user" entries


# ---------------------------------------------------------------------------
# File I/O
# ---------------------------------------------------------------------------

# What the ranking takes these fields of a goal or its aspiration for: it hashes, compares or
# searches the value, so a value of another type raised, and one record ended `select` or
# `blocked` for every agent (measured 2026-12-24, e.g. "24h" in interval_hours, a list in
# category). A list here is a list of text, a float any number that a float can hold.
_RANKED_FIELD_TYPES = {
    "blocked_by": list, "cadence_fallback_days": float, "cadence_signal": str, "category": str,
    "cooldown_days": float, "defer_reason": str, "handoff_to": str, "hypothesis_id": str,
    "id": str, "interval_hours": float, "participants": list, "priority": str,
    "remind_days": float, "skill": str, "status": str, "tags": list, "verification": dict,
    "work_class": str,
}
# Read as "not set", a wrong value in one of these would free a goal that is held.
_HOLDING_FIELDS = ("defer_reason", "handoff_to", "status")


def _as_ranked(field, value):
    """``value`` as the ranking can use it for ``field``; None where it cannot use it at all."""
    kind = _RANKED_FIELD_TYPES[field]
    if value is None:
        return None
    if kind is list:  # what is no list at all, _ensure_list reads
        return [str(v) for v in value] if isinstance(value, list) else value
    if kind is float:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if isinstance(value, str) else value
    if isinstance(value, kind):
        return value
    return str(value) if value and field in _HOLDING_FIELDS else None


def _warn_unusable(rec, field, value):
    key = (str(rec.get("id")), field)
    if key not in _MALFORMED_GOALS_WARNED:
        _MALFORMED_GOALS_WARNED.add(key)
        print(f"[goal-selector] WARN: {key[0]} holds {value!r:.80} in {field}, which the ranking "
              f"cannot use, so it reads as {repr(rec[field])[:80] if field in rec else 'not set'}. The "
              f"record needs repair (aspirations-update-goal.sh; for an aspiration aspirations-update.sh).",
              file=sys.stderr)


def readable_queue(aspirations):
    """``aspirations`` with every value that the ranking cannot use replaced, in place; returned.

    One wrong value costs one warning, not the whole fleet's selection: the rule that
    :func:`goal_record_id` states for a record without an id, which is left out here. A wrong
    value reads as not set or, where that would free a held goal, as text, which matches
    nothing. A number kept as text reads as that number. The store is not touched."""
    for asp in aspirations:
        if "goals" not in asp:
            continue  # a pipeline record: read_jsonl serves both
        if not isinstance(asp["goals"], list):
            goals, asp["goals"] = asp["goals"], []
            _warn_unusable(asp, "goals", goals)
        asp["goals"] = [g for g in asp["goals"] if goal_record_id(asp, g) is not None]
        for rec in (asp, *asp["goals"]):
            for field in _RANKED_FIELD_TYPES:
                value = rec.get(field)
                usable = _as_ranked(field, value)
                if usable is not value and usable != value:
                    if usable is None:
                        del rec[field]
                    else:
                        rec[field] = usable
                    _warn_unusable(rec, field, value)
    return aspirations


def read_jsonl(path):
    """Read a JSONL file and return a list of dicts, a queue's goals through readable_queue."""
    p = Path(path)
    if not p.exists():
        return []
    items = []
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                items.append(json.loads(s))
    return readable_queue(items)


def _refresh_declined(backend, path) -> bool:
    """Did the _refresh that just ran DECLINE, and hand back local bytes?

    WHY THIS EXISTS (g-115-9276). ``read_text(force_fresh=True)`` has exactly
    one failure shape that raises and one that does not. ``OwnCloudBackend._refresh``
    returns the LOCAL path unchanged in the ``no_clobber`` (both-diverged) state
    -- local holds unpushed writes AND a peer wrote -- so the call succeeds, the
    caller reads bytes, and the bytes are the very stale snapshot the refresh
    was added to replace. The refresh's own docstring already names this hole
    and calls it rare; MEASURED on this box (2026-09-06) FOUR of five
    peer aspiration queues met its precondition (local md5 != sync-manifest
    baseline) while two actually diverged, so the silent surface is wider than
    the observable damage and "rare" is not a reason to stay quiet about it.

    The predicate is the backend's OWN verdict, not a re-derivation: ``_refresh``
    adds the key to ``_diverged_keys`` in the no_clobber branch and discards it
    on every other outcome, so immediately after a force_fresh read the set is
    an exact record of what that read decided. Re-deriving it here (comparing
    md5 against the manifest baseline) would be a second implementation of the
    decision and would drift (guard-2676).

    NOT A REFUSAL, and deliberately so: the caller stays fail-open (guard-1562).
    This only converts silence into a signal.

    KNOWN LIMIT, stated because guard-5596 measured it on this very script: the
    warning it enables rides STDERR, and callers pipe -- ``2>/dev/null |``
    discards it and ``2>&1 |`` corrupts the JSON parse. cmd_select's payload is
    a bare JSON ARRAY, so there is no envelope to carry the signal on the
    payload stream, and inventing one (an error object where success returns a
    list) is the exact trade guard-5596 warns against. So a piped caller still
    sees nothing; the return value is the signal that survives, and carrying it
    further is a separate change.

    Defensive by design: LocalBackend has neither attribute (the local file IS
    the store, so nothing can diverge) and returns False on the first check.
    """
    keys = getattr(backend, "_diverged_keys", None)
    if not keys:
        return False
    to_key = getattr(backend, "_s3_key", None)
    if to_key is None:
        return False
    try:
        return to_key(str(path)) in keys
    except Exception:
        # Out-of-root / unmapped paths raise ValueError from _s3_key; they are
        # never on the remote store, so they can never have declined.
        return False


def refresh_aspiration_caches(paths=None):
    """Pull the authoritative aspiration stores into the local cache before scoring.

    WHY THIS EXISTS (g-115-9264). Every aspiration WRITE goes through the daemon
    to the authoritative backend; the reads in this file do NOT -- they are plain
    ``read_jsonl(WORLD_ASP_PATH)`` opens. Under STORAGE_BACKEND=own-cloud the
    local tree is a read-through cache (guard-980, rb-2636), so between a peer's
    completion and this box's next sync the selector scores a snapshot in which
    that goal is still pending. MEASURED (zeta, own-cloud, 2026-09-06):
    26 terminal goals inside a 1604-candidate pool with ranked_goals[0] =
    g-115-9106, already skipped four hours earlier; after the local store
    refreshed, 26 -> 0. Same code, same box, five minutes apart. rank #1 is
    authoritative under scorer sovereignty, so the agent executes an
    already-terminal goal -- silently, because the pool looks healthy.

    WHY A CACHE REFRESH RATHER THAN A DAEMON-ROUTED READ. Refreshing the cache
    IN PLACE fixes every reader in this process at once -- cmd_select's own read,
    its all-blocked retry re-read, and ``load_recent_class_completions``, which
    reopens the same two files later in the same run. Routing one read through
    the daemon would leave the others on the stale snapshot: rb-9476's shape, a
    fix that is present, correct-looking, and inert across most of the population
    it was written for. Same pattern as ``unit_claim._refresh_board_cache`` -- a
    scoped CALL into the shared backend, never a second reader (guard-2676).

    WHY NOT A STALENESS CHECK, the other option the goal offered: guard-980
    forbids deciding ANYTHING -- explicitly including "freshness/staleness" --
    from a raw local read of a backend-routed store. A local mtime comparison IS
    that decision, so option (b) cannot be built without violating the very
    guardrail that motivates the fix.

    KNOWN HOLE, stated because guard-980 states it: ``force_fresh`` is NOT a
    give-me-current-bytes guarantee. ``_refresh`` returns the LOCAL path in the
    both-diverged (``no_clobber``) state -- local holds unpushed writes AND a
    peer has written -- so this call degrades to today's behaviour there instead
    of curing it. That state is rare (1 wedged file of 90,057 scanned) and its
    remedy is a three-way-hash merge, not a pull; curing it is out of scope here.
    ``read_authoritative_bytes`` would dodge that hole but reads only to memory
    and never refreshes the cache, so it cannot fix the other readers above.

    ONE CASE OF THAT HOLE IS CURED HERE (user directive 2026-12-01; g-115-9927).
    A both-diverged file whose local bytes equal a retained, older store version
    is a stale copy, not unpushed work: git re-imposed an older committed blob,
    as on agents/bravo/aspirations.jsonl (340,623 B local against 333,833 B in
    the store, the local bytes identical to a version the store retained from
    the day before). mirror_drift.heal_stale_copy runs the sweep's own lossless
    lane for exactly that case -- it archives the old bytes, re-stamps the
    baseline and takes the ordinary pull, and it never pushes -- and the read
    is then repeated. It does the same for a peer-held agent queue whose every
    record the store holds (git's merge driver writes bytes no version holds;
    g-306-692). Every OTHER both-diverged file still DECLINES: there the local
    bytes may be the only copy of a write.

    FAIL-OPEN, and DELIBERATELY the opposite of unit_claim's REFUSE. There a
    stale cache reports "the unit is free" and produces a duplicate build, so
    refusing is cheap and correct. Here a refusal would stop goal selection for
    every Body on the box, while the worst outcome it prevents is one wasted goal
    execution -- and stopping a healthy loop on a plumbing fault is worse than
    the disease (guard-1562). So a failure WARNS loudly on stderr, names the
    consequence, and scoring continues on the cache.

    On LocalBackend ``force_fresh`` is a documented no-op (the local file IS the
    store), so STORAGE_BACKEND=local runs are byte-identically unaffected and pay
    no additional I/O.
    """
    if paths is None:
        paths = [WORLD_ASP_PATH, AGENT_ASP_PATH]
    try:
        import storage_backend
        backend = storage_backend.get_backend()
    except Exception as exc:
        print(f"[goal-selector] aspiration cache refresh UNAVAILABLE "
              f"({type(exc).__name__}: {exc}) -- scoring from the local cache; "
              f"terminal goals may be ranked (g-115-9264).", file=sys.stderr)
        return False
    ok = True
    for p in paths:
        if not p:
            continue
        try:
            backend.read_text(str(p), force_fresh=True)
        except Exception as exc:
            ok = False
            print(f"[goal-selector] aspiration cache refresh FAILED for {p} "
                  f"({type(exc).__name__}: {exc}) -- scoring from the local "
                  f"cache; terminal goals may be ranked (g-115-9264).",
                  file=sys.stderr)
            continue
        # : a read_text that RETURNS is not a refresh that HAPPENED.
        # See _refresh_declined above -- the both-diverged branch hands back the
        # local file and reports success, so without this consult the one state
        # in which the cache is guaranteed stale is the one state that warns
        # about nothing.
        if _refresh_declined(backend, p):
            # Try the one provably lossless cure before giving up on the
            # snapshot. A stale copy (local bytes == a retained older store
            # version) is repaired by the sweep's own lane, which cures every
            # later reader in this process too -- a one-off authoritative read
            # could not. mirror_drift never raises and never writes to the
            # store; the try is the same belt this selector keeps around every
            # refresh (it runs once per selection for every Body on the box).
            try:
                import mirror_drift
                heal = mirror_drift.heal_stale_copy(backend, p)
            except Exception as exc:  # pragma: no cover - defensive
                heal = {"verdict": "error",
                        "reason": f"{type(exc).__name__}: {exc}"}
            if heal["verdict"] == "healed":
                try:
                    backend.read_text(str(p), force_fresh=True)
                    if not _refresh_declined(backend, p):
                        print(f"[goal-selector] aspiration cache refresh HEALED "
                              f"for {p} -- the local file was a stale copy, not "
                              f"unpushed work: {heal['reason']} (g-115-9927).",
                              file=sys.stderr)
                        continue
                    heal = {"verdict": "error", "reason":
                            "the adopt lane reported success but the refresh "
                            "still declines"}
                except Exception as exc:  # pragma: no cover - defensive
                    heal = {"verdict": "error", "reason":
                            f"the re-read after the heal failed: "
                            f"{type(exc).__name__}: {exc}"}
            ok = False
            print(f"[goal-selector] aspiration cache refresh DECLINED for {p} "
                  f"-- both-diverged (local holds unpushed writes AND a peer "
                  f"wrote): the backend returned the LOCAL file and reported "
                  f"success. Scoring from a snapshot that is NOT authoritative; "
                  f"terminal goals may be ranked (g-115-9276 / g-115-9264). "
                  f"Self-heal {heal['verdict']}: {heal['reason']}.",
                  file=sys.stderr)
    return ok


def read_yaml_file(path):
    """Read a YAML file via PyYAML (routed through shared safe_load, )."""
    p = Path(path)
    if not p.exists():
        return {}
    with open(p, "r", encoding="utf-8") as f:
        return _yaml_safe_load(f) or {}


def _anomalies_path():
    """Destination for goal-selector anomaly telemetry ( STEP 1).

    A FUNCTION rather than an inline `Path(WORLD_DIR) / ...` build, so the
    emitter's OUTPUT is patchable by exactly the seam tests already use for its
    INPUTS. `test_goal_selector_allblocked_reread.py` patches eight module
    attributes (read_jsonl, read_wm, score_goal, AGENT_DIR, ...) and could not
    patch the destination, because there was nothing to patch — the path was
    built inline from a module global at write time. That asymmetry IS the bug:
    inputs were injectable, the output was not.

    `GOAL_SELECTOR_ANOMALIES_PATH` lets a test that WANTS to assert on the
    emitted record point it at tmp_path instead of suppressing it.
    """
    override = os.environ.get("GOAL_SELECTOR_ANOMALIES_PATH")
    if override:
        return Path(override)
    return Path(WORLD_DIR) / "goal-selector-anomalies.jsonl"


def _anomalies_write_refused():
    """True when writing would append FIXTURE output to real deployment evidence.

    Measured on a fleet box 2026-08-01: goal-selector-anomalies.jsonl held 1014
    records and ALL 1014 were fixture output (first/retry aspiration+goal counts
    of 1/1/1/1, reproducing _world_with_blocked / _world_with_pending), spanning
    2026-05-31 to a run that same morning. Zero real anomalies. The evidence file
    for a live investigation was 100% noise, and it grew on every suite run.

    Chokepoint rather than per-test discipline, deliberately: the same shape as
    g-115-3329, where the spawn paths began REFUSING under PYTEST_CURRENT_TEST
    with no explicit runtime dir. A fix that requires each test to remember to
    patch WORLD_DIR only fixes the tests that exist today; this one holds for
    every future test that reaches this emitter, which is the class the goal
    asks for. Suppression is announced on stderr — a silent skip would trade one
    invisible behavior for another.
    """
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) and not os.environ.get(
        "GOAL_SELECTOR_ANOMALIES_PATH")


def _log_transient_allblocked_recovery(first_world, retry_world, retry_count,
                                       event="transient_all_blocked_recovered"):
    """Record a transient all_blocked recovery for root-cause evidence ().

    `event` is parameterized (g-115-4010 STEP 3) so the FAILURE branch — retry
    also returned zero — emits a sibling record through this same counting and
    fail-open path. Default preserves the original single-event behavior, so the
    existing call site and signature are unchanged.

    Emitted by cmd_select when the FIRST collection pass returns zero candidates
    but a fresh re-read + re-collect finds work. The WORLD aspirations file lives
    on a synced network drive (OneDrive); the leading hypothesis is a transient
    stale/partial snapshot presented during sync. Recording first-vs-retry
    aspiration/goal counts lets a later analysis distinguish "file content changed
    between the two reads" (world_content_changed_between_reads=True -> stale-read
    confirmed) from "identical content, different collection result" (=False ->
    a deeper non-determinism worth a separate investigation). Fail-open at every
    layer: telemetry must never break selection.
    """
    try:
        def _counts(asps):
            ng = sum(len(a.get("goals", []) or [])
                     for a in (asps or []) if a.get("status") == "active")
            return len(asps or []), ng
        fa, fg = _counts(first_world)
        ra, rg = _counts(retry_world)
        content_changed = (fa != ra) or (fg != rg)
        if event == "transient_all_blocked_recovered":
            sys.stderr.write(
                "[goal-selector] WARN transient all_blocked recovered: first pass 0 "
                "candidates, retry found %d. world_content_changed_between_reads=%s "
                "(first %d asps/%d goals, retry %d asps/%d goals). See g-115-1295.\n"
                % (retry_count, content_changed, fa, fg, ra, rg))
        else:
            sys.stderr.write(
                "[goal-selector] all_blocked confirmed: retry ALSO returned 0 "
                "candidates. world_content_changed_between_reads=%s "
                "(first %d asps/%d goals, retry %d asps/%d goals). See g-115-4010.\n"
                % (content_changed, fa, fg, ra, rg))
        try:
            rec = {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "event": event,
                "retry_candidates": retry_count,
                "first_world_aspirations": fa, "retry_world_aspirations": ra,
                "first_world_goals": fg, "retry_world_goals": rg,
                "world_content_changed_between_reads": content_changed,
            }
            if _probe_refuses("anomaly telemetry"):
                return
            if _anomalies_write_refused():
                sys.stderr.write(
                    "[goal-selector] anomaly telemetry SUPPRESSED under pytest — "
                    "refusing to append fixture output to real deployment evidence. "
                    "Set GOAL_SELECTOR_ANOMALIES_PATH to capture it. (g-115-4010)\n")
            else:
                path = _anomalies_path()
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
        except Exception:
            pass
    except Exception:
        pass


def _allblocked_marker_write_refused():
    """True when the all_blocked marker write must be suppressed ().

    Mirrors _anomalies_write_refused above, including its use of a DEDICATED
    opt-in variable. That detail is load-bearing and was learned the hard way:
    this guard first keyed on BODY_WM_PATH, reasoning that a test setting the
    framework's own per-Body WM redirect has already isolated itself. But
    bash-agent-inject.py sets BODY_WM_PATH on EVERY Bash call of EVERY worker
    Body, so the guard evaluated False precisely on the boxes it was written to
    protect, and its first control run stamped a live marker into a running
    Body's WM (measured 2026-09-04). An isolation signal must be one that
    PRODUCTION NEVER SETS; anything production sets makes the guard inert where
    it matters.

    The harm suppressed is worse than dirty evidence: the next REAL cycle would
    read fixture residue as "the previous iteration routed all_blocked" and
    short-circuit a healthy entry into a sleep. Suppression is announced on
    stderr -- a silent skip would trade one invisible behavior for another.
    """
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) and not os.environ.get(
        "GOAL_SELECTOR_ALLBLOCKED_MARKER")


def _write_allblocked_marker():
    """Record that THIS cycle routed to all_blocked ().

    Loop entry cannot otherwise tell a cycle that routed all_blocked from a
    productive one: every existing fast path CONSUMES state the previous cycle
    must have WRITTEN (blocked_sleep_until, dry_idle.streak,
    quiescence-last-cycle.json), so a cycle whose handler was NARRATED instead
    of run leaves nothing behind and the loop reloads the full ~75-minute
    handler back to back. Measured on coach 2026-09-03 02:10Z. This marker is
    the one piece of that state a narrated handler cannot fake, because a
    SCRIPT writes it at the moment the route is taken -- which is why the goal
    asks for it here and not in the handler.

    COVERAGE IS THE SCRIPT-EMITTED ROUTE ONLY, deliberately. aspirations-select
    also returns selection_reason "all_blocked" when a partner holds the only
    candidate and "all_blocked_by_gate" when the blocker
    gate exhausts the ranking. Both are LLM-narrated returns -- no script
    runs at that moment, so nothing can write a marker without reintroducing the
    LLM-discretionary step this goal exists to remove. Those cycles keep today's
    behavior: absent marker -> detector no-op -> normal entry. That is the
    goal's own negative control #5 and the fail-safe direction (a missed
    detection costs one slow cycle; a false one sleeps through live work).

    sys.executable, not bash_cmd: the target is a .py, so invoking the running
    interpreter directly sidesteps the Windows python-shim path entirely
    (python-invocation.md). capture_output keeps the child's stdout out of this
    process's stdout, which goal-selector.sh parses as JSON.

    Fail-open at every layer: this must never break selection.
    """
    if _allblocked_marker_write_refused():
        sys.stderr.write(
            "[goal-selector] all_blocked marker SUPPRESSED under pytest -- "
            "refusing to stamp a fixture marker into a real deployment's "
            "loop_state, which the next real cycle would read as a live route. "
            "Set GOAL_SELECTOR_ALLBLOCKED_MARKER=1 (with an isolated WM) to capture it. (g-357-88)\n")
        return
    if _probe_refuses("all_blocked marker"):
        return
    try:
        import subprocess as _sp
        r = _sp.run([sys.executable,
                     str(CORE_ROOT / "scripts" / "loop-state-bump-counters.py"),
                     "--all-blocked-marker"],
                    capture_output=True, text=True, timeout=20)
        # The writer is fail-open BY DESIGN (_run_field_op returns 0 even when
        # the lock cannot be acquired), which is the right direction -- a missing
        # marker costs one slow entry, never a false sleep. But capture_output
        # would then swallow the WARN entirely and the write would be a SILENT
        # no-op, which is the exact "nothing script-side notices" defect this
        # goal exists to remove. rc is uninformative here, so relay on the
        # writer's own WARN prefix (its two failure paths share it).
        if r.returncode != 0 or "WARN" in (r.stderr or ""):
            sys.stderr.write(
                "[goal-selector] all_blocked marker NOT written (rc=%s): %s\n"
                % (r.returncode, (r.stderr or "").strip()[:300]))
    except Exception as e:  # pragma: no cover - defensive; never block selection
        print(f"[goal-selector] all_blocked marker write skipped "
              f"({type(e).__name__}: {e})", file=sys.stderr)


# ---------------------------------------------------------------------------
# Cross-session class completions ( /  drift fix)
# ---------------------------------------------------------------------------

# Max age of the NEWEST contributing journal entry before the recent-completions
# window is treated as fossil rather than recent (). 7 days is
# deliberately loose: the window is a scoring input, not a correctness gate, and
# a quiet weekend must not trip it. The measured failures were 50 and 82 days —
# an order of magnitude past this — so the threshold does not need to be tight
# to catch the real defect, and a loose one keeps false positives near zero.
# Override for tests / tuning via env.
RECENT_WINDOW_MAX_AGE_DAYS = float(
    os.environ.get("RECENT_WINDOW_MAX_AGE_DAYS", "7") or "7"
)


def _window_age_days(entry_date):
    """Age in days of a journal entry's `date`, or None if unparseable.

    Returns None (never raises, never guesses) on a missing or malformed date so
    the caller's guard fails OPEN — an unparseable date must not be treated as
    stale, or a journal-format change would silently disable the real window.
    """
    if not entry_date or not isinstance(entry_date, str):
        return None
    raw = entry_date.strip()
    # Journal entries carry a bare `YYYY-MM-DD`; tolerate a full ISO timestamp
    # so this keeps working if the writer is ever restored with more precision.
    #
    # MOST-SPECIFIC FIRST, and slice to each format's OWN width. Ordering the
    # date-only format first makes the ISO branch unreachable: `raw[:10]` of an
    # ISO stamp parses cleanly as a date, so the time is silently dropped and
    # every ISO input reads up to a day older than it is. Caught by
    # test_full_iso_timestamp_is_accepted, which measured 3.7 days for a
    # 3-day-old stamp.
    for fmt, width in (("%Y-%m-%dT%H:%M:%S", 19), ("%Y-%m-%d", 10)):
        candidate = raw[:width]
        if len(candidate) < width:
            continue
        try:
            parsed = datetime.strptime(candidate, fmt)
        except ValueError:
            continue
        return (datetime.now() - parsed).total_seconds() / 86400.0
    return None


def load_recent_class_completions(window_size=20):
    """Cross-session sampling window for goal-selector criteria.

    Replaces in-session-only `wm.goals_completed_this_session` (which resets
    every /stop and was structurally blind to cross-session drift) with a
    rolling window of THIS agent's recent completions, drawn from world+agent
    aspirations.jsonl (`completed_at` / `completed_date` / `lastAchievedAt`,
    filtered to `completed_by == AGENT_NAME`). <agent>/journal.jsonl is a
    fallback for worlds carrying no completion markers — it was the primary
    source until g-115-4293, when its `goals_completed` field was found to have
    no writer anywhere in the codebase and the window had silently fossilised.

    Returns a list shaped like `goals_completed_this_session` entries:
        [{goal_id, aspiration_id, recurring, work_class}, ...]
    in chronological order (oldest first), so consumers can keep using
    `recent[-window:]` slicing semantics unchanged.

    Falls back to the in-session list when:
    - No AGENT_DIR (fresh install)
    - journal.jsonl missing
    - journal yielded zero entries with mappable work_class (fresh agent)

    See alpha/reports/framework-vs-product-drift-2026-05-09.md for motivation
    (g-115-508 finding: 53% framework dominance over 60 sessions vs 25%
    target was invisible to class_balance_bonus because the window reset
    every session).
    """
    if AGENT_DIR is None:
        return []

    journal_path = AGENT_DIR / "journal.jsonl"

    def _in_session_fallback():
        try:
            wm = read_wm()
            sc = wm.get("goals_completed_this_session", [])
            return sc if isinstance(sc, list) else []
        except Exception:
            return []

    # NOTE: journal existence is checked at the JOURNAL branch below, not here.
    # It used to gate this whole function, which was correct while the journal
    # was the only source — but once the aspirations store became primary that
    # early return made the store path unreachable for any agent lacking a
    # journal.jsonl (a fresh agent, or a transplanted one), silently pinning it
    # to the in-session list. Caught on pre-completion re-read, .

    # Build goal_id → {aspiration_id, recurring, work_class} index from
    # world + agent aspirations. Empty work_class is preserved so callers
    # can distinguish "no entry" from "no work_class tag" (the existing
    # class_balance check filters missing work_class out of the denominator).
    index = {}
    dated = []  # (completion_ts, info, completed_by) for goals carrying a marker
    try:
        for src_path in (WORLD_ASP_PATH, AGENT_ASP_PATH):
            if not src_path:
                continue
            for asp in read_jsonl(src_path):
                asp_id = asp.get("id")
                for g in asp.get("goals", []):
                    gid = g.get("id")
                    if not gid:
                        continue
                    info = {
                        "goal_id": gid,
                        "aspiration_id": asp_id,
                        "recurring": bool(g.get("recurring", False)),
                        "work_class": g.get("work_class") or "",
                    }
                    index[gid] = info
                    # : collect completion markers while we are already
                    # walking these records, so the primary window below costs no
                    # additional I/O. `completed_at` first — measured highest
                    # coverage (77% of 4,628 goals vs 66% for completed_date);
                    # lastAchievedAt (2%) is the recurring-goal marker, which is
                    # the ONLY marker a recurring goal ever gets (it returns to
                    # status=pending on close and never carries completed_date).
                    ts = (g.get("completed_at") or g.get("completed_date")
                          or g.get("lastAchievedAt"))
                    if ts and info["work_class"]:
                        # DEDUP BY CONSTRUCTION ( F-2): a goal id can
                        # contribute at most ONE row here, because the store keeps a
                        # single completion marker per goal — measured 2026-08-27
                        # (zeta): 948 dated rows, 948 distinct ids, 0 repeats,
                        # unfiltered population 3130. The journal this replaced
                        # () carried one entry PER FIRING, so
                        # per_goal_saturation.consecutive_threshold > 1 is now
                        # unreachable from this path. See core/config/aspirations.yaml
                        # per_goal_saturation.
                        dated.append((str(ts), info, g.get("completed_by") or ""))
    except Exception:
        return _in_session_fallback()

    def _guarded(window, newest_ts, source_label):
        """Return `window`, or fall back when it is empty or FOSSIL.

        Applied to BOTH source paths deliberately. An earlier draft of this fix
        returned the aspirations window directly and left the guard sitting only
        on the journal path — which `dated` being non-empty made structurally
        unreachable, so the guard would have been dead on arrival in the same
        change that introduced it. Whatever builds the window, the freshness
        assertion is the last thing between it and the scorer.
        """
        if not window:
            return _in_session_fallback()
        age_days = _window_age_days(newest_ts) if newest_ts else None
        if age_days is not None and age_days > RECENT_WINDOW_MAX_AGE_DAYS:
            print(
                "[goal-selector] WARN: recent-completions window is STALE — "
                f"newest contributing record in {source_label} is {age_days:.1f} "
                f"days old (max {RECENT_WINDOW_MAX_AGE_DAYS}). Falling back to "
                "the in-session list. per_goal_saturation / class_balance_bonus "
                "/ context_coherence would otherwise score against fossil data "
                "(g-115-4293).",
                file=sys.stderr,
            )
            return _in_session_fallback()
        return window

    # ── Primary window: the aspirations store () ────────────────
    # The journal path below is retained as a FALLBACK, not the primary source.
    # Rationale: journal.jsonl `goals_completed` is a DUPLICATE of completion
    # data the aspirations store already holds, and until  its writer
    # filed every close in one old record — it drifted precisely because it is a
    # duplicate (communication-clarity rule 5: one piece of data, one home). The store is
    # also the evidence-grade source guard-138 names (an explicit completion
    # marker, not a journal/experience count).
    #
    # Measured 2026-07-31 (alpha): 3,077 goals carry both a completion
    # marker and a work_class, newest stamped minutes earlier — against a journal
    # window whose newest contributor was 15.7 days old and oldest 50.7.
    # SCOPE: this agent's completions, NOT the fleet's. The window's whole
    # purpose () was catching THIS agent's 53% framework dominance, and
    # the journal it originally read was per-agent. Sourcing the shared store
    # without this filter silently widens it to every agent: measured on the
    # first draft, 7 of 8 window entries belonged to partners. That is harmless
    # for per_goal_saturation (arguably better — it suppresses a recurring goal a
    # partner just finished) but wrong for the other two consumers, which ask
    # about SELF: class_balance_bonus would score the fleet's class mix instead
    # of mine, and context_coherence would reward following the fleet's working
    # context instead of my own.
    # Fall back to unfiltered when nothing is self-attributed (a fresh agent, or
    # a deployment that does not populate completed_by) — a slightly-too-wide
    # window still beats no cross-session window at all, which is the defect
    # being fixed.
    if dated:
        mine = [d for d in dated if AGENT_NAME and d[2] == AGENT_NAME]
        scoped = mine or dated
        label = ("the aspirations store" if mine
                 else "the aspirations store (unattributed — fleet-wide)")
        scoped.sort(key=lambda t: t[0])               # ascending == chronological
        recent = scoped[-window_size:]
        return _guarded([info for _ts, info, _by in recent], recent[-1][0], label)

    # Tail-read journal: collect goals_completed entries from latest entries
    # backwards until we have window_size with non-empty work_class.
    try:
        with open(journal_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
        return _in_session_fallback()

    completions = []
    newest_contrib_date = None  # date of the NEWEST entry that contributed
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        gids = entry.get("goals_completed") or []
        if not isinstance(gids, list):
            continue
        # Process in reverse (last-completed-first within this entry)
        for gid in reversed(gids):
            if not isinstance(gid, str):
                continue
            info = index.get(gid)
            if not info or not info.get("work_class"):
                # Skip goals without a current work_class lookup —
                # archived/orphaned IDs would dilute the denominator
                continue
            if newest_contrib_date is None:
                # We walk newest-first, so the FIRST contributor is the newest.
                newest_contrib_date = entry.get("date")
            completions.append(info)
            if len(completions) >= window_size:
                break
        if len(completions) >= window_size:
            break

    # ── Journal fallback + staleness guard () ───────────────────
    # Reached only when the aspirations store yielded no dated completion at all
    # (a fresh world, or one predating work_class tagging). Every fallback ABOVE
    # keys on the window being UNREADABLE (no AGENT_DIR, missing journal, index
    # error, read error) or EMPTY — none keyed on it being OLD, so a window
    # filled entirely from months ago was indistinguishable from a fresh one and
    # was returned as "recent".
    #
    # CORRECTED IN PLACE 2026-08-28 (, alpha). This comment used
    # to read "`goals_completed` has NO writer anywhere in core/scripts or
    # mind_api". That is FALSE and has been since 2026-04-25 (commit c9b2248d4):
    # `core/scripts/journal-append.sh` unions the closing goal id into a
    # journal record via journal-merge.sh, and both live callers reach it
    # (iteration-close.sh, worker_retrospective.py). The original grep
    # covered .py only, where every match really does target a different store
    # (session telemetry, handoff.yaml, the loop_state int counter) — which is
    # exactly why the wrong conclusion looked well-evidenced.
    #
    # Until  the field was written CONSTANTLY, to ONE WRONG RECORD:
    # journal-append.sh took its session number from `active_context.session_id`,
    # a key nothing in production writes, so every close fell back to session 1.
    # Measured 2026-08-28 across all five agents: 90.1%-99.5% of every goal id
    # ever recorded sat in 3-19 records claiming session 1, dated
    # 2026-03-27..2026-05-16; alpha's largest held 2062 ids and its newest
    # entries were same-day closes. A close now joins the newest record dated
    # today, or starts one.
    #
    # So this window did not fossilise because nothing wrote — it fossilised
    # because the writes landed in an ancient record that this newest-first walk
    # reaches LAST. The staleness guard below is unchanged and still needed; only
    # its stated cause was wrong. Measured 2026-07-31: alpha walked back 194 of
    # 384 journal entries to fill 20, whose newest contributor was 15.7 days old
    # and oldest 50.7; zeta measured 82 days on a second box. Three scorer
    # criteria consume this window — per_goal_saturation (a RAPID-REPEAT
    # suppressor charging -5.0 for a months-old completion), class_balance_bonus,
    # and context_coherence.
    #
    # guard-138 governs the SHAPE: a clock-only staleness heuristic must not take
    # a destructive action. This one is deliberately non-destructive — it falls
    # back to the in-session list (current, if short) and WARNS on stderr. It
    # never deletes, reverts, or rewrites stored state, so the guard-138
    # evidence-gate requirement (which protects destructive reversion) is not
    # engaged. Being loud is the actual fix: the defect was silence, not the
    # staleness itself.
    #
    # Reverse to chronological (oldest first) so [-N:] slicing semantics match.
    return _guarded(list(reversed(completions)), newest_contrib_date,
                    "journal.jsonl")


# ---------------------------------------------------------------------------
# Exploration params
# ---------------------------------------------------------------------------

def load_exploration_params():
    """Load epsilon and noise_scale from developmental stage + config.

    Returns (epsilon, noise_scale) tuple.
    Epsilon from <agent>/developmental-stage.yaml -> exploration.epsilon
    noise_scale from core/config/developmental-stage.yaml -> exploration.noise_scale
    """
    # Read epsilon from mutable state
    dev_state = read_yaml_file(DEV_STAGE_PATH)
    epsilon = 0.85  # default for uninitialized (exploring stage)
    exploration = dev_state.get("exploration", {})
    if isinstance(exploration, dict):
        epsilon = exploration.get("epsilon", 0.85)

    # Read noise_scale from framework config
    dev_config = read_yaml_file(DEV_STAGE_CONFIG_PATH)
    noise_scale = 3.0  # default
    config_exploration = dev_config.get("exploration", {})
    if isinstance(config_exploration, dict):
        noise_scale = config_exploration.get("noise_scale", 3.0)

    return (float(epsilon), float(noise_scale))


# ---------------------------------------------------------------------------
# Date helpers
# ---------------------------------------------------------------------------

def days_until(date_str):
    """Days until a future date. Negative if past.

    Accepts BOTH ``YYYY-MM-DD`` and ``YYYY-MM-DDTHH:MM:SS`` -- the latter is the
    framework's canonical timestamp form (CLAUDE.md Naming Rules:
    ``$(date +%Y-%m-%dT%H:%M:%S)``), and ``date.fromisoformat`` REJECTS it
    (verified py3.12.3: ``date.fromisoformat("2026-09-07T20:39:55")`` ->
    ValueError). The except below swallowed that into None, so a deadline
    written in the framework's own timestamp format scored deadline_urgency 0
    -- silently, and SELECTIVELY against the most urgent deadlines, because a
    same-day deadline is the one an author naturally writes with a time while a
    week-out deadline gets a bare date. Measured 2026-09-07 (bravo) over
    2453 live goal records: 6 non-terminal goals were losing ALL deadline pull,
    incl. one due in <1d (+3.0 raw) and one in ~2d (+2.0). The sibling
    ``hours_since`` already parsed both forms; the workaround comment at the
    cooldown check names this defect and routes around it rather than fixing it.

    Day granularity is preserved by slicing the date part instead of building a
    datetime: a date-only value keeps its existing END-OF-DAY meaning
    (guard-2073) and every value that parsed before parses identically, so the
    widening is monotone. Not routed through ``_dt.parse_naive_iso`` -- that
    returns a datetime and would introduce naive/aware comparison hazard
    (guard-4372) for no gain at this call site's day resolution.
    """
    if not date_str:
        return None
    try:
        return (date.fromisoformat(str(date_str)[:10]) - date.today()).days
    except (ValueError, TypeError):
        return None


def days_since(date_str):
    """Days since a past date. Negative if future.

    Same both-shapes tolerance and the same monotone date-part slice as
    ``days_until`` above -- see its docstring for the measurement and for why a
    datetime parse is deliberately NOT used here.
    """
    if not date_str:
        return None
    try:
        return (date.today() - date.fromisoformat(str(date_str)[:10])).days
    except (ValueError, TypeError):
        return None


def hours_since(timestamp_str):
    """Hours since a past timestamp. Handles both YYYY-MM-DD and YYYY-MM-DDTHH:MM:SS.

    For date-only strings (legacy), assumes start of day (00:00:00).
    Returns float hours, or None if unparseable/corrupt.
    Timestamps must be local system time — see core/config/conventions/goal-schemas.md.
    """
    if not timestamp_str:
        return None
    s = str(timestamp_str)
    try:
        if "T" in s:
            past = datetime.fromisoformat(s)
        else:
            past = datetime.combine(date.fromisoformat(s), datetime.min.time())
        delta = datetime.now() - past
        hours = delta.total_seconds() / 3600.0
        # Negative = corrupt timestamp. Return None so callers treat goal as due (fail open).
        if hours < 0:
            return None
        return hours
    except (ValueError, TypeError):
        return None


# : the longest declared window the passed-wait pull honors. A window is a NOTICE clock
# measured in minutes; the day ladder in score_goal already owns anything a day or longer.
_PASSED_WAIT_WINDOW_MAX_MINUTES = 24 * 60


def _wait_pass_stamp(pc):
    """When a stored wait entry PASSED, as a timestamp string ``hours_since`` reads, or None.

    ``passed_at`` when a producer stamped one; else the wake marker a handoff-watch wake
    writes onto a woken wait: a zero ``delay_seconds`` beside an ``anchor`` that is the wake
    time, the signature predicate.py honors as "this wait is ended". An entry carrying
    neither has no readable pass time.
    """
    stamp = pc.get("passed_at")
    if stamp:
        return stamp
    delay = pc.get("delay_seconds")
    if isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay == 0:
        return pc.get("anchor") or None
    return None


def _deadline_from_passed_wait(goal):
    """Urgency pull from a stored wait that PASSED with a declared window ().

    Reads the goal's own ``verification.preconditions`` for an entry that declares a window
    (``deadline_after_pass_minutes``, in minutes) and carries a pass time
    (``_wait_pass_stamp``). Returns 3, the day ladder's own maximum (guard-5601), while
    that window is live, and 0 once it has lapsed: a lapsed window gains nothing. The term
    reads and writes no deadline of the goal, so it can neither expire nor hide it. A window
    longer than a day is read as a day; the day ladder owns anything longer.

    Hour granularity is the point: ``days_until`` slices the date part, so the day ladder
    cannot see a NOTICE clock of tens of minutes inside one day, and a goal admitted by a
    place-opening cue scored 0 while its place passed unseen (the g-374-1623 relay).
    Folded into the existing ``deadline_urgency`` raw key (guard-760: no new WEIGHTS key).
    The g-115-11004 floor reads the goal's OWN resolves_by/deadline and never this term, so a
    live window lifts the weighted score and never holds a row.
    """
    ver = goal.get("verification")
    if not isinstance(ver, dict):
        return 0
    pcs = ver.get("preconditions")
    if not isinstance(pcs, list):
        return 0
    for pc in pcs:
        if not isinstance(pc, dict):
            continue
        window = pc.get("deadline_after_pass_minutes")
        if not isinstance(window, (int, float)) or isinstance(window, bool) or window <= 0:
            continue
        h = hours_since(_wait_pass_stamp(pc))
        if h is not None and h * 60.0 < min(window, _PASSED_WAIT_WINDOW_MAX_MINUTES):
            return 3
    return 0


# ---------------------------------------------------------------------------
# FILTER + COLLECT
# ---------------------------------------------------------------------------

def _is_owner_scoped_goal(goal):
    """True when a goal operates ONLY on the bound agent's own dir tree and so
    CANNOT be executed by a cross-agent reallocatee (rb-4792, g-115-2945).

    DELEGATES to gates.reallocation_exempt — the SSOT this predicate shares with
    the daemon claim gate (g-115-3492). Do NOT re-inline the body here: the whole
    defect that goal fixed was two components holding different views of one
    policy, and a second copy re-creates it silently (guard-547, guard-2184).
    """
    return _realloc_is_owner_scoped(goal)


def _recurring_cadence_stranded(goal):
    """True when a RECURRING goal is overdue past `recurring.realloc_overdue_ratio`.

    DELEGATES to gates.reallocation_exempt (g-115-3492 SSOT). The THRESHOLD read
    stays here because RECURRING_CONFIG is the selector's config surface; the
    POLICY lives in the gate so the daemon evaluates the identical condition.
    """
    return _realloc_cadence_stranded(
        goal,
        cadence_threshold=RECURRING_CONFIG.get("realloc_overdue_ratio", 2.0))



_LIVENESS_DORMANT_CACHE = {}


def _liveness_confirms_dormant(name, last_active_iso, threshold_hours):
    """True only when liveness_check upholds the dormant conclusion for `name`.

    The PROBE lives in gates.reallocation_exempt (g-115-3492 SSOT) so the daemon
    claim gate runs byte-identical liveness logic. The MEMO stays here, per
    selector run: collect_candidates walks the world and agent queues, so each
    stale agent must be probed once, and this module's tests control liveness by
    patching this function and this cache.
    """
    if name in _LIVENESS_DORMANT_CACHE:
        return _LIVENESS_DORMANT_CACHE[name]
    dormant = _realloc_confirms_dormant(
        name, last_active_iso, threshold_hours=threshold_hours,
        world_dir=WORLD_DIR)
    _LIVENESS_DORMANT_CACHE[name] = dormant
    return dormant


def _get_idle_agents(reallocation_hours):
    """Set of agent names whose team-state last_active is older than
    reallocation_hours AND whose dormancy liveness_check upholds
    (g-115-1766 gap #4 — intended_agent idle-reallocation).

    The AGE policy is delegated to gates.reallocation_exempt (g-115-3492 SSOT)
    so the daemon claim gate cannot disagree with this selector about the
    threshold. The team-state READ stays here (cached once per run, with this
    module's shard composition and rb-2429 partial-YAML retry recovery), and the
    dormancy CONFIRMATION is passed in as `confirm` so it routes through this
    module's own memoized wrapper below — the seam this file's tests patch.
    """
    ts = _load_team_state_cached() or {}
    return _realloc_idle_agents(
        ts.get("agent_status") or {},
        reallocation_hours=reallocation_hours,
        confirm=lambda name, last_active: _liveness_confirms_dormant(
            name, last_active, reallocation_hours))


def _sibling_body_holds(goal_id, sid):
    """Past the claim timeout, is sibling Body `sid` still working `goal_id`? ()

    The DECISION is gates.body_hold.evaluate, the SSOT the claim endpoint applies to
    the same goal, and this reads the same two inputs the endpoint reads, both
    authoritatively (guard-980): the SID-keyed `in_flight_bodies` row and the
    holder's body-heartbeat carrier. Without it this selector offered a goal a live
    sibling was still working as soon as its claim passed claim_timeout_hours, and
    the pick then took the goal over or, once the endpoint learned the long hold,
    was refused.

    An absent or unreadable input fails its conjunct, so the goal is offered
    exactly as before.
    """
    row = carrier = None
    try:
        from _team_state import read_shard_authoritative
        shard = read_shard_authoritative(WORLD_DIR, AGENT_NAME)
        bodies = shard.get("in_flight_bodies") if isinstance(shard, dict) else None
        row = bodies.get(sid) if isinstance(bodies, dict) else None
        from storage_backend import get_backend
        # Absolute path: the store-routed read maps an out-of-root path to the
        # local mirror silently (stranded-claim-sweep.py _body_carrier_verdict).
        path = (agent_state_dir(AGENT_NAME) / f"body-heartbeat-{sid}.json").resolve()
        carrier = json.loads(get_backend().read_authoritative_bytes(path).decode("utf-8"))
    except FileNotFoundError:
        pass  # no carrier: the holder is not provably alive, so the claim expires
    except Exception as e:  # noqa: BLE001 — never silently: say what was not read
        print(f"[goal-selector] WARN: long-hold read for {goal_id}/{str(sid)[:8]} failed "
              f"({type(e).__name__}: {e}); judging on what was read", file=sys.stderr)
    return _body_hold_eval(row, carrier, goal_id=goal_id, sid=sid,
                           now=datetime.now())["holds"]


# Threads for the staged precondition pass (). The environment variable
# SELECTOR_PRECONDITION_WORKERS overrides it; 1 restores one-at-a-time evaluation.
_PRECONDITION_WORKERS_DEFAULT = 4


def _precondition_workers():
    try:
        n = int(os.environ.get("SELECTOR_PRECONDITION_WORKERS", _PRECONDITION_WORKERS_DEFAULT))
    except ValueError:
        n = _PRECONDITION_WORKERS_DEFAULT
    return max(1, min(n, 16))


def _eval_staged_preconditions(pcs_lists):
    """Return one passed-bool per structured-precondition list, in order ().

    Measured 2026-11-22 on the worker Bodies: the selector spent 66-99% of a claim's
    selection waiting on command_succeeds subprocesses (py-spy, two runs), evaluated one
    goal at a time -- about 190 per pass on that day's queue, 1-6 s each. Three changes,
    none of which can change a verdict: collect_candidates stages a goal only after every
    cheap pure filter kept it; identical lists (ignoring each predicate's own `id`) are
    evaluated once, because predicate.evaluate_all is given the list and never the goal
    (one curriculum check sat on 30 goals); distinct lists run on a small thread pool,
    because each evaluation mostly waits on a child process. The call is unchanged
    (fail_fast, selector_skip honoured) and an exception still propagates.
    """
    verdicts = [True] * len(pcs_lists)
    groups = {}
    for i, pcs in enumerate(pcs_lists):
        if pcs:
            key = json.dumps([{k: v for k, v in p.items() if k != "id"} for p in pcs],
                             sort_keys=True, default=str)
            groups.setdefault(key, []).append(i)
    if not groups:
        return verdicts
    from predicate import evaluate_all as _eval_preconditions

    def _passed(idxs):
        res = _eval_preconditions(pcs_lists[idxs[0]], mode="fail_fast",
                                  include_skippable=False)
        return not any(not r.passed for r in res)

    members = list(groups.values())
    workers = min(_precondition_workers(), len(members))
    if workers <= 1:
        outcomes = [_passed(m) for m in members]
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = list(pool.map(_passed, members))
    for idxs, ok in zip(members, outcomes):
        for i in idxs:
            verdicts[i] = ok
    return verdicts


def _pcs_full_key(pcs):
    """Identity of one structured-precondition list, each predicate's own `id` INCLUDED."""
    return json.dumps(pcs, sort_keys=True, default=str)


def _eval_precondition_lists(pcs_lists):
    """{_pcs_full_key: evaluate_all results} for collect_blocked's branch 6, on the staged pass's pool.

    Keyed with the predicate ids, unlike _eval_staged_preconditions: branch 6 reports which predicate
    failed, so two lists that differ only in ids must not share results. A list whose evaluation
    raised is left out; the second pass then evaluates it inline, where the exception surfaces
    exactly as it did before.
    """
    todo = {}
    for pcs in pcs_lists:
        todo.setdefault(_pcs_full_key(pcs), pcs)
    if not todo:
        return {}
    from concurrent.futures import ThreadPoolExecutor
    from predicate import evaluate_all as _eval_preconditions

    def _one(item):
        key, pcs = item
        try:
            return key, _eval_preconditions(pcs, mode="fail_fast", include_skippable=False)
        except Exception:  # noqa: BLE001 -- re-raised by the inline evaluation in the second pass
            return key, None

    with ThreadPoolExecutor(max_workers=min(_precondition_workers(), len(todo))) as pool:
        return {key: res for key, res in pool.map(_one, todo.items()) if res is not None}


def _body_manners_filter():
    """The filter a Mind that has a body applies to candidates (, body_manners.py): the framework's seed
    aspirations are left out, and every goal is left out while the body is down (the park). A waiting aspire is NOT
    a goal-level block (g-391-352): the hold is advisory — act and status render its HOLD tail — so a body Mind
    whose aspire waits keeps its other goals selectable. None for a Mind without a body (the vessel's verb absent:
    inert) and on any fault (fail-open). Built from BOTH queues on each collection, because a send recorded in one
    queue holds the goals of the other."""
    try:
        import body_manners
        root = CORE_ROOT.parent
        if not body_manners.body_present(root):
            return None
        both = read_jsonl(WORLD_ASP_PATH) + (read_jsonl(AGENT_ASP_PATH) if AGENT_ASP_PATH else [])
        return body_manners.candidate_filter(both, root, agent_dir=AGENT_ASP_PATH.parent if AGENT_ASP_PATH else None)
    except Exception:
        return None


def _say_body_rest(offered=()):
    """On stderr, how a character's Mind rests while nothing is offered to it (, body_manners.py rest): the HOLD
    text sends a waiting Mind to this script, and "[]" does not say what to do then. With rows in `offered`, only when each is
    a goal whose own aspire waits. stdout stays the schema. True when it was said; False for every other Mind (body_manners.py
    rests), and on any fault."""
    try:
        import body_manners
        root = CORE_ROOT.parent
        if not body_manners.rests(root):
            return False
        agent_dir = AGENT_ASP_PATH.parent if AGENT_ASP_PATH else None
        if offered and not body_manners.only_the_wait(agent_dir, WORLD_ASP_PATH.parent, offered, root):
            return False
        print("[goal-selector] " + ("nothing is offered but the goal whose aspire waits. " if offered else "nothing is offered now. ")
              + body_manners.rest(agent_dir, WORLD_ASP_PATH.parent, root)[1], file=sys.stderr)
        return True
    except Exception:  # noqa: BLE001 - the answer never depends on this line
        return False


def collect_candidates(aspirations, known_blockers=None, source="world",
                       global_done_ids=None, claim_timeout_hours=None,
                       reallocation_hours=None,
                       abstention_timeout_hours=None,
                       defer_reason_timeout_hours=None,
                       dependency_timeout_hours=None,
                       global_live_ids=None):
    """Return unblocked pending goals from active aspirations (Phase 2 FILTER + COLLECT).

    Args:
        aspirations: list of aspiration dicts
        known_blockers: list of blocker dicts from working memory
        source: "world" or "agent" — tags each candidate with its origin queue
        global_done_ids: set of completed/decomposed goal IDs across ALL aspirations
            (both world and agent). Enables cross-aspiration blocked_by enforcement.
            If None, falls back to per-aspiration done_ids (legacy behavior).
        global_live_ids: set of goal IDs whose status is non-terminal (still able to
            complete) across ALL aspirations. Used to re-validate dependency liveness
            before honoring the dependency_timeout fail-open (g-115-1344) — a still-live
            unmet dep keeps the goal blocked regardless of blocked_since age.
            If None, falls back to per-aspiration live_ids (legacy behavior).
        claim_timeout_hours: hours after which a stale claim is treated as expired.
            If None, claims persist indefinitely (legacy behavior).
        reallocation_hours: hours after which an unclaimed goal with reallocatable=true
            targeted at another agent becomes eligible for any agent.
            If None, reallocation is disabled (legacy behavior).
    """
    today = date.today()
    results = []
    # Goals every cheap filter kept, in order, with their structured preconditions;
    # evaluated after the loop (_eval_staged_preconditions, ).
    staged = []
    # Per-runner capability set ( Slice 2) — derived once, cached
    # module-wide so cmd_select AND quiescence-gate's candidate check skip
    # locally-unexecutable goals consistently (no call-site threading).
    runner_caps = _get_runner_capabilities()
    # Agents idle beyond reallocation_hours ( gap #4) — used below to
    # reallocate intended_agent-routed goals stranded on an idle target. Derived
    # once per run (mirrors runner_caps); empty set when reallocation is disabled
    # (reallocation_hours is None) or team-state is unavailable.
    idle_agents = _get_idle_agents(reallocation_hours)
    # Ranking-time lane pin (): None when AGENT_NAME holds no pin.
    lane_pin_check = _lane_pin_check()
    # Open-turn goal ids (): a goal whose merge TURN is open and
    # unstarted must survive the recurring hour-gate below so the row EXISTS
    # when apply_open_turn_floor scores it. _open_turn_goal_ids is fail-open
    # (empty set on board fault), mirroring the floor's own seam.
    open_turn_ids = _open_turn_goal_ids()

    # Build set of skills blocked by infrastructure blockers
    blocked_skills = set()
    blocked_categories = set()
    if known_blockers:
        for b in known_blockers:
            if b.get("resolution") is None:
                for skill in b.get("affected_skills", []):
                    blocked_skills.add(skill)
                for cat in b.get("affected_categories", []):
                    blocked_categories.add(cat)

    # Body manners (): None unless the vessel's body verb sits beside the workspace, so a Mind without a
    # body is offered exactly what it was offered before.
    body_filter = _body_manners_filter()

    for asp in aspirations:
        if asp.get("status") != "active":
            continue
        if body_filter is not None and body_filter.skip_aspiration(asp):
            continue  # a framework maintenance seed stays out of a Mind that has a body (rb-103174)

        # Cooldown check. Reads last_selected, NOT last_worked ():
        # `last_worked` has ZERO writers in core/scripts or mind_api and is absent
        # from every live record (measured 2026-08-10: 0/28 world aspirations carry
        # the key). It survives only as a seeded null in the three bootstrap
        # templates, which is what made it look real. last_selected is the live
        # field with these semantics, stamped by aspirations.py /
        # aspirations_write.py when a goal is selected from the aspiration.
        #
        # hours_since, NOT days_since — load-bearing, not a style choice.
        # last_selected is written as datetime.now().isoformat(timespec="seconds"),
        # and days_since() calls date.fromisoformat(), which RAISES on any string
        # carrying a time component (verified py3.12.3: date.fromisoformat(
        # "2026-08-10T05:51:36") -> ValueError). days_since swallows it and returns
        # None, so the obvious same-shape repoint — days_since(last_selected) —
        # would leave this branch permanently dead and look fixed. That is the very
        # defect being removed here, one level up. hours_since parses BOTH forms.
        cooldown = asp.get("cooldown_days", 0) or 0
        if cooldown > 0:
            hs = hours_since(asp.get("last_selected"))
            if hs is not None and hs < cooldown * 24:
                continue

        # Use global done_ids if provided (cross-aspiration dependency enforcement),
        # otherwise fall back to per-aspiration scope (legacy behavior).
        if global_done_ids is not None:
            done_ids = global_done_ids
        else:
            done_ids = {g["id"] for g in asp.get("goals", [])
                        if isinstance(g, dict) and g.get("id")
                        and g.get("status") in ("completed", "decomposed")}

        # live_ids: goal IDs that could still complete (non-terminal status).
        # Re-validates dependency liveness before honoring the dependency_timeout
        # fail-open (). Mirrors done_ids: global set when supplied,
        # else per-aspiration scope.
        if global_live_ids is not None:
            live_ids = global_live_ids
        else:
            live_ids = {g["id"] for g in asp.get("goals", [])
                        if isinstance(g, dict) and g.get("id")
                        and g.get("status") not in TERMINAL_GOAL_STATUSES}

        # verification.preconditions come in two forms:
        #   - strings → LLM-evaluated in aspirations-select Phase 2.2
        #   - dicts with "type" → structured predicates, filtered below via
        #     predicate.evaluate_all (fail-fast; selector_skip=True is honored)
        for goal in asp.get("goals", []):
            if goal_record_id(asp, goal) is None:
                continue  # string ref / id-less stub: warned once, never a candidate
            # pending ONLY (spec §2, world/conventions/goal-intake-management.md): a
            # candidate-status goal is selector-invisible until grooming promotes it.
            # §11b row 23a /  widened this loop to admit candidates because the
            # sweep had no "intended" column and rated the free property a defect;
            #  restored it. collect_blocked reports the same goals as
            # candidate_tier, so each is visible in exactly one direction (guard-1698).
            # Pinned by test_goal_selector_candidate_tier_visibility.py (rb-12687).
            if goal.get("status") != "pending":
                continue

            # Self-abstention check: skip goals this agent previously abstained from.
            # The other agent sees them normally. (arXiv 2603.28990: voluntary abstention)
            # Expiry: abstentions older than abstention_timeout_hours are ignored (fail-open).
            # If no abstained_at timestamp exists (legacy), abstention expires immediately.
            if goal.get("abstained_by") == AGENT_NAME:
                if abstention_timeout_hours is not None:
                    abstain_age = hours_since(goal.get("abstained_at"))
                    if abstain_age is not None and abstain_age <= abstention_timeout_hours:
                        continue  # Valid abstention — skip
                    # else: expired or no timestamp — fall through (fail-open)
                else:
                    continue  # No expiry configured — legacy behavior

            # Claim check (ALL sources): skip goals claimed by someone else.
            # Expiry makes stale claims (older than claim_timeout_hours) fall through
            # so other agents can pick up abandoned work. The actual re-claim is still
            # atomic via aspirations-claim.sh — this only controls VISIBILITY.
            # For recurring goals, claim timeout is capped at 2x interval_hours so that
            # short-interval goals (e.g. 1h email check) don't stay claimed for 4h.
            #
            # "Someone else" has TWO forms, and they share one expiry ladder:
            #   (a) another MIND — a different agent name. The original case.
            #   (b) another BODY of THIS mind ( part 1) — same agent
            #       name, different session. A name-only comparison waves this
            #       straight through, so two Bodies of one mind re-select each
            #       other's live claim every cycle and livelock. The claim does
            #       NOT set status (status lands later, in aspirations-execute),
            #       so the goal stays `pending` and keeps re-qualifying here.
            # The expiry ladder is deliberately the liveness test for BOTH: a
            # sibling Body's abandoned claim must age out exactly like a foreign
            # agent's, and reusing the ladder keeps a network liveness probe off
            # the per-goal selection hot path. stranded-claim-sweep.py remains
            # the authority for actually releasing a dead Body's claim.
            # Fail-open by construction: when either SID is absent (legacy record
            # with no claimed_by_sid, or MIND_SID unset) `sibling_body` is False
            # and this filter behaves exactly as it did before .
            #
            # UNCONDITIONAL ACROSS SOURCES since the 2026-08-21 selection-stack
            # review ( part 2). This block was `if source == "world"`
            # from birth, but agent-queue goals DO carry claims: cross-agent
            # pull writes the claim back to the OWNING sibling's queue
            # (), and under Mind/Body a sibling Body's claim lands on
            # this agent's own queue — both were invisible to this filter, so a
            # claimed agent-queue goal kept re-qualifying for its owner and for
            # every puller (the world-queue livelock, reproduced one store
            # over). Where the claim fields are absent — the overwhelming
            # agent-queue majority — `other_mind` and `sibling_body` are both
            # False and the block is a structural no-op, so behavior changes
            # ONLY for records carrying a live foreign/sibling claim.
            #   (c) an ORPHANED SID claim () — `claimed_by` is null but
            #       `claimed_by_sid` still names a live session. BOTH branches
            #       above are gated on `bool(claimed)`, so this record is
            #       structurally invisible to them and gets offered as UNCLAIMED
            #       while a live Body holds it. guard-4434 is the reading rule:
            #       a null claimed_by beside a non-null claimed_by_sid IS a
            #       claim, and a foreign sid fails closed regardless of the
            #       missing name. This is the enforcement half.
            #       The shape is not hypothetical and not a legacy artifact: it
            #       is produced by own-cloud fenced-PUT reconcile damage
            #       (rb-3636 sub-mechanism B / class ), which nulls
            #       claimed_by while siblings survive. Measured 2026-08-22
            #       (zeta): 7 damaged records live, and the ONE carrying
            #       a non-null sid — , holding alpha's then-active body
            #       SID — was being offered in the candidate list at that
            #       moment. Detector: core/scripts/claim-integrity-check.py.
            #       Fails CLOSED when BODY_SID is unset (every sid then reads
            #       foreign), which is the safe direction for a claim check and
            #       costs nothing: the population is records with a null name
            #       AND a live sid — 1 of 2239 non-terminal goals when measured.
            #       Routed through the SAME expiry ladder below, so a dead
            #       Body's orphaned claim still ages out and is reclaimable
            #       rather than freezing the goal forever.
            claimed = goal.get("claimed_by")
            claim_sid = goal.get("claimed_by_sid")
            other_mind = bool(claimed) and claimed != AGENT_NAME
            sibling_body = (
                bool(claimed)
                and claimed == AGENT_NAME
                and isinstance(claim_sid, str) and bool(claim_sid)
                and bool(BODY_SID)
                and claim_sid != BODY_SID
            )
            orphan_sid_claim = (
                not claimed
                and isinstance(claim_sid, str) and bool(claim_sid)
                and claim_sid != BODY_SID
            )
            if other_mind or sibling_body or orphan_sid_claim:
                if claim_timeout_hours is not None:
                    effective_timeout = claim_timeout_hours
                    if goal.get("recurring"):
                        interval = get_interval_hours(goal)
                        effective_timeout = min(claim_timeout_hours, 2 * interval)
                    claim_age = hours_since(goal.get("claimed_at"))
                    if claim_age is not None and claim_age <= effective_timeout:
                        continue  # Valid claim — skip
                    # A sibling Body still working the goal keeps it past the timeout
                    # (); the claim endpoint refuses the take-over on the same
                    # predicate, so offering the goal would only waste the pick.
                    if sibling_body and _sibling_body_holds(goal.get("id"), claim_sid):
                        continue
                    # else: claim expired or no claimed_at — fall through to include
                else:
                    continue  # No expiry configured — legacy behavior

            # blocked_by check (dependency timeout — fail-CLOSED hardening, ).
            # Keep the goal blocked UNLESS the block is genuinely stale: blocked_since
            # is set AND aged past the timeout AND every unmet dep is terminal-
            # unresolvable (abandoned status or orphan ref — none still live).
            #   (a) null/unparseable blocked_since => recently-blocked, not expired.
            #   (b) a still-LIVE unmet dep => could still complete; keep blocked
            #       regardless of age (re-validate completion before honoring timeout).
            unmet_deps = [b for b in _ensure_list(goal.get("blocked_by"))
                          if b not in done_ids]
            if unmet_deps:
                if dependency_timeout_hours is not None:
                    dep_age = hours_since(goal.get("blocked_since"))
                    live_unmet = [b for b in unmet_deps if b in live_ids]
                    if dep_age is None or dep_age <= dependency_timeout_hours or live_unmet:
                        continue  # Recent/valid block, or a live dep remains — skip
                    # else: stale (aged) AND all unmet deps dead/orphan — fall through (fail-open)
                else:
                    continue  # No expiry configured — legacy behavior

            # wait_outcome gate (): a goal that names an outcome it
            # waits on is held while the ledger reads that outcome BELOW the level
            # it asked for. The edge survives the blocker's completion, unlike a
            # blocked_by edge which clears when the proof goal closes NOT PROVEN
            # (rb-1526/guard-4609). Skip while any awaited outcome is still open
            # below its level; fall through (selectable) once it reaches the level.
            _held_waits = _held_wait_outcomes(goal)
            if _held_waits:
                continue  # Still waiting on an unmet proof level — skip

            # Infrastructure blocker check (skill-based, primary)
            goal_skill = goal.get("skill", "")
            if goal_skill and blocked_skills and goal_skill in blocked_skills:
                continue
            # Category fallback: when skill is null/empty, check goal.category
            if not goal_skill and blocked_categories:
                goal_cat = goal.get("category", "")
                if goal_cat and goal_cat in blocked_categories:
                    continue

            # Recurring time gate (hour-level precision)
            if goal.get("recurring"):
                # Signal-gated cadence ( / design ): when a
                # recurring goal carries a `cadence_signal`, fire IFF that signal
                # is PRESENT. Pure signal-gate (no `cadence_fallback_days`) skips
                # entirely while the signal is absent; HYBRID (with fallback_days)
                # falls back to a day-floor. Goals WITHOUT `cadence_signal` keep
                # the legacy hour-interval gate below (backwards-compat by
                # construction). Fail-open: an unknown/erroring signal returns
                # True -> "fire" (cadence_signals.evaluate_cadence_signal).
                cadence_signal = goal.get("cadence_signal")
                if cadence_signal:
                    if not evaluate_cadence_signal(cadence_signal, goal):
                        fallback_days = goal.get("cadence_fallback_days")
                        if fallback_days is None:
                            continue  # pure signal-gate, signal absent -> skip
                        la = hours_since(goal.get("lastAchievedAt"))
                        if la is not None and la < float(fallback_days) * 24.0:
                            continue  # hybrid: within fallback window -> skip
                        # else: hybrid fallback floor elapsed -> fire
                    # signal present -> fire (bypass the hour gate entirely)
                else:
                    interval = get_interval_hours(goal)
                    la = hours_since(goal.get("lastAchievedAt"))
                    if la is not None and la < interval:
                        # EVENT-keyed bypass (), mirroring the
                        # cadence_signal bypass directly above. apply_pull_boost
                        # runs on `scored`, and this `continue` drops the goal
                        # BEFORE scoring — so the boost could only ever lift a
                        # consumer the time gate had ALREADY admitted, which made
                        # the flag inert for exactly the case it exists for
                        # ("fire WHEN the carrier arrives", not on the interval).
                        # MEASURED 2026-08-28:  carried a live
                        # pull_signal for 1h50m (producer healthy — set by
                        # alpha with the carrier ref) and was ABSENT from
                        # BOTH bravo's and alpha's candidate sets, because
                        # la 2.1h < interval 4.45h. Absence, not a low rank:
                        # nothing score-side could have reached it.
                        #
                        # Liveness comes from
                        # pull_signal_producer.live_age_hours — ONE predicate,
                        # THREE consumers (this gate, apply_pull_boost, and the
                        # producer's own SKIP-live guard), so eligibility, lift
                        # and idempotence cannot drift apart. Same argument
                        # overdue_exemption_level makes for its own two
                        # consumers ().
                        #
                        # NO-REGRESSION BY CONSTRUCTION: it returns None for a
                        # goal carrying no pull_signal dict, so every unpulled
                        # goal takes the `continue` exactly as before. Gated on
                        # PULL_CONFIG["enabled"] so disabling the mechanism
                        # disables the bypass too, matching apply_pull_boost's
                        # own early return.
                        #
                        # HISTORY, kept because this block spent two days
                        # asserting the opposite of the code beneath it. At the
                        # cross-box merge (2026-08-28) the gate deliberately
                        # called THIS file's own copy of the arithmetic rather
                        # than the producer's is_live, on the sound reasoning
                        # that apply_pull_boost needs the AGE and is_live returns
                        # a bool. Sound, and it left one predicate per FILE
                        # rather than per MECHANISM — which the  review
                        # named as the residual.  closed it 2026-08-30
                        # by moving the age arithmetic to the producer module
                        # (the only importable side — this file is hyphenated)
                        # and making is_live a one-line bool view of it, so the
                        # bool-vs-age tension that forced the split no longer
                        # exists. Do not re-inline the bounds here.
                        if not (
                            PULL_CONFIG.get("enabled")
                            and pull_signal_live_age_hours(
                                goal.get("pull_signal"), PULL_CONFIG) is not None
                            or goal_record_id(asp, goal) in open_turn_ids
                        ):
                            continue

            # Hypothesis time gate (datetime-form safe — ; the shared
            # predicate in _hypothesis_gate.py, the complement of collect_blocked's)
            if _hypothesis_gate_until(goal) is not None:
                continue

            # Defer reason: textual deferral blocks the goal.
            # Expiry: defer_reason without deferred_until expires after defer_reason_timeout_hours.
            # Goals WITH deferred_until are governed by the time gate below, not this expiry —
            # the structured field is authoritative when present, and falls through here
            # to the time gate which checks the date and clears past-dated entries naturally.
            # If no defer_reason_set_at timestamp (legacy), deferral expires immediately (fail-open).
            # (: prior `else: continue` unconditionally blocked goals with both fields,
            # leaving 5 goals with deferred_until in the past permanently blocked because they
            # never reached the time gate below.)

            # Fresh-session-only marker (). Sits OUTSIDE the
            # defer_reason arm below on purpose — the filing's constraint 2
            # forbids expressing this as a defer, because a defer re-probes and
            # fail-opens on a clock while this property is durably true.
            # SYMMETRY: collect_blocked has the twin. Change both.
            if _requires_fresh_session(goal):
                continue

            if goal.get("defer_reason"):
                # Only a FUTURE deferred_until defers to the time gate below. A
                # PAST (or corrupt) one must NOT bypass the defer_reason
                # evaluation — the time gate clears past dates unconditionally,
                # so bypassing here RELEASED goals whose defer_reason was
                # simultaneously fresh and structured. Measured :
                #  (a DESTRUCTIVE own-cloud S3 prune whose defer_reason
                # "precondition_unmet:fleet_quiesced_window" had been re-stamped
                # 2h earlier and was still true) was released by a deferred_until
                # 3.6h in the past to scorer rank #1 of 59 — and deferred_readiness
                # then ADDED +0.9, so the stale field did not merely fail
                # to block, it BOOSTED the goal to the top of the shared queue.
                # 's fix (a past date must not block forever) is preserved:
                # this arm has its own defer_reason_timeout_hours fail-open, so a
                # genuinely stale defer still ages out — it is just no longer
                # INSTANTLY cleared by a past date. Also restores parity with
                # _synth_blocker_ref_from_structured_defer, which already falls through
                # a past deferred_until to its path (a).
                # SYMMETRY: collect_blocked has the identical guard. Change both.
                if not _has_future_deferred_until(goal):
                    # human_blocked: never expires (). A genuinely
                    # human-gated block can never auto-clear, so the 120h
                    # fall-through below would wrongly re-surface it as a live
                    # candidate every iteration. Always skip it (excluded from
                    # candidates); collect_blocked routes it to blocked[] with a
                    # synthesized blocker_ref so quiescence can fire.
                    if (goal.get("defer_reason") or "").lower().startswith(_NEVER_EXPIRING_DEFER_PREFIXES):
                        continue
                    # Handoff-gated defer (): same never-self-clears
                    # property as human_blocked:, different cause — routing, not a
                    # human gate. SYMMETRY: collect_blocked has the twin. Change both.
                    if _is_handoff_gated_defer(goal):
                        continue
                    # No structural gate — apply expiry logic
                    if defer_reason_timeout_hours is not None:
                        defer_age = hours_since(goal.get("defer_reason_set_at"))
                        if (defer_age is not None and defer_age <= defer_reason_timeout_hours
                                and not _words_wait_over(goal)):
                            continue  # Valid deferral — skip
                        # else: expired or no timestamp — fall through (fail-open)
                    else:
                        continue  # No expiry configured — defer indefinitely
                # else: has deferred_until — let the time gate below handle it

            # Deferred time gate
            deferred = goal.get("deferred_until")
            if deferred:
                try:
                    dt = datetime.fromisoformat(str(deferred))
                    if datetime.now() < dt:
                        continue  # Not yet time
                except (ValueError, TypeError):
                    pass  # Corrupt value — fail open

            # Close-review hold (): a review request no verdict answers yet
            # waits for its reviewer. SYMMETRY: collect_blocked branch 5b is the twin.
            if _awaiting_review(goal_record_id(asp, goal), goal):
                continue

            # Structured preconditions (strings stay on the LLM path). The ONE
            # expensive filter: built here, EVALUATED after this loop for the goals
            # the cheap filters below keep (_eval_staged_preconditions, ).
            # SYMMETRY: must be the logical complement of the struct_pc check in
            # collect_blocked. If you change one, change the other.
            # No try/except on the import — predicate is a required sibling module;
            # a broken import is a real bug we want to surface, not silence.
            # NOTE: `goal.get("verification") or {}` (not `goal.get("verification", {})`)
            # because some goals carry an explicit `verification: null` from filings
            # that didn't structure verification — dict.get returns the stored None
            # in that case, not the default. AttributeError on the chained `.get`
            # was the crash observed during selector runs.
            struct_pcs = [p for p in _ensure_list((goal.get("verification") or {}).get("preconditions"))
                          if isinstance(p, dict) and "type" in p]
            # Magic Wand #4 (alpha session-60, 2026-05-07): fire_when sugar.
            # Recurring goals can carry a single structured fire_when gate
            # that's evaluated alongside preconditions. Same predicate
            # registry — any predicate type works (command_succeeds for
            # infrastructure probes, file_check for data-pending gates,
            # metric_threshold for traffic-driven recurring fires, etc).
            # When fire_when fails, recurring-precondition-sweep.py advances
            # lastAchievedAt so overdue_ratio doesn't run away while the
            # upstream signal is absent.
            fw = goal.get("fire_when")
            if isinstance(fw, dict) and "type" in fw:
                struct_pcs.append(fw)

            # Agent eligibility check (filters user-only AND other-agent goals)
            participants = _ensure_list(goal.get("participants"), ["agent"])
            if not _is_agent_eligible(participants, AGENT_NAME):
                # Straggler-aware reallocation: if the goal is marked reallocatable
                # and hasn't been claimed by the targeted agent within reallocation_hours,
                # any agent can pick it up. (Distributed Systems Finding 5: dynamic realloc.)
                if (reallocation_hours is not None
                        and goal.get("reallocatable")
                        and not goal.get("claimed_by")):
                    # Check if enough time has passed since goal creation/last status change
                    created = goal.get("created") or asp.get("created")
                    age = hours_since(created)
                    if age is not None and age >= reallocation_hours:
                        pass  # Fall through — goal is reallocatable and overdue
                    else:
                        continue  # Not yet eligible for reallocation
                else:
                    continue  # Not eligible and not reallocatable

            # Intended-agent routing filter (): drop goals routed to a
            # different agent. Routing is a HINT, not a hard refusal — the
            # `intended_agent` field can be null/unset (no preference),
            # "either" (no preference), this agent's own name (route to me),
            # or another agent's name (route away from me). Only the last
            # case drops; the first three pass through. Mirror of the
            # partner-claim filter pattern in aspirations-select.
            #
            # Pairs with the creation-side wire-up in the daemon's
            # _run_add_goal_pipeline () that stamps intended_agent via
            # gates/capability_route.py. The gate suggests "either" on
            # uncertainty, so any genuinely cross-lane goal stays visible
            # to both agents — only goals confidently routed to a specific
            # peer get filtered out here.
            # : routes_away_from() also returns False for a value
            # OUTSIDE the live vocabulary (a retired agent, or an unrecognized
            # sentinel like the cycle-detector's "any"), so such a goal falls
            # through and becomes visible instead of vanishing from BOTH this
            # output and collect_blocked (which never references
            # intended_agent). Conservative on an unreadable roster -- see the
            # helper's docstring.
            intended_agent = goal.get("intended_agent")
            if routes_away_from(intended_agent, AGENT_NAME):
                # Idle-agent reallocation ( gap #4): when the routed-to
                # agent has been idle beyond reallocation_hours AND the goal is
                # unclaimed, fall through so a running capable agent can pick up
                # otherwise-stranded work. Mirrors the reallocatable path above
                # but keyed on intended-agent idleness rather than the explicit
                # reallocatable flag.
                #
                # TWO DOORS, NOT ONE (, measured 2026-09-02). Owner
                # idleness was the ONLY door until then, and it shut out the
                # starvation case entirely: a recurring goal on a LIVE but busy
                # owner is unreachable by every Body -- its owner never ranks it
                # ( and  sat at 1097/1180, recurring_urgency
                # already AT the urgency_max clamp, so no further waiting could
                # raise them) and every peer is excluded by routed_to_agent. The
                # remedy had to be manual. For CADENCE purposes a busy owner and
                # a dormant one are indistinguishable, so overdue-ness is now a
                # second, independent door: see _recurring_cadence_stranded().
                #
                # Conservative on the IDLE door, unchanged: it fires only when
                # team-state POSITIVELY shows the target idle (missing
                # last_active => not idle => keep routing, status quo). The
                # CADENCE door does not consult team-state at all -- that is the
                # point of it -- so the "positively idle" property now describes
                # one disjunct rather than the whole escape.
                #
                # Both conjuncts below still bind on BOTH doors, deliberately:
                # unclaimed-only, so a goal an active peer already owns is never
                # yanked away, and not owner-scoped (below).
                # Owner-scoped exclusion (, rb-4792): NEVER reallocate
                # a goal that operates only on its owner's own dir tree (e.g.
                # /drain-temp) -- the reallocatee cannot execute it (wrong temp),
                # so surfacing it here just strands the reallocatee's top-of-queue
                # on unexecutable work. NEITHER door is a reason to reallocate
                # owner-scoped work -- not owner-idle, and not cadence-stranded
                # (): a starved owner-scoped goal is still unexecutable
                # by anyone else, so widening it converts a stalled cadence into
                # a stalled cadence PLUS a wasted top-of-queue slot on every
                # other Body. It waits for the owner to revive.
                if ((intended_agent in idle_agents
                     or _recurring_cadence_stranded(goal))
                        and not goal.get("claimed_by")
                        and not _is_owner_scoped_goal(goal)):
                    pass  # reallocate — surface to this running agent
                else:
                    continue

            # Per-runner capability skip ( Slice 2): drop goals whose
            # EXPLICIT requires_capability this runner cannot satisfy. A per-RUNNER
            # gap (distinct from a global block) — executable by OTHER agents, just
            # not on this box. Skipping keeps them out of ranking (mixed queue) AND
            # lets a fully-constrained box reach all_blocked -> not_my_lane
            # quiescence (collect_blocked classifies the same goals — the inverse).
            # Conservative (rb-1028): only EXPLICIT requires_capability gates; an
            # empty runner_caps (derivation failure) skips nothing.
            if runner_caps and not goal_is_locally_executable(goal, runner_caps):
                continue

            staged.append((goal, asp, struct_pcs))

    # Structured preconditions, then the lane-pin skip, for the staged goals in
    # their original order. Only the ORDER of the filters changed ():
    # each one is a pure test of the goal, so the candidate set is the one the
    # old inline order produced.
    verdicts = _eval_staged_preconditions([pcs for _, _, pcs in staged])
    for (goal, asp, _pcs), passed in zip(staged, verdicts):
        # : an OPEN merge TURN overrides an unmet precondition.
        # The sequencer posts a TURN when it wants a goal started NOW; the
        # precondition (a freeze lift, a reviewer approval, a wait) is the
        # goal's own stored gate, not the seat's. Without this bypass a goal
        # whose precondition is unmet never enters the scored pool, so
        # apply_open_turn_floor never sees it and the TURN lapses unstarted
        # (measured 2026-12-15: PR 1438 / , TURN alpha-1170
        # opened 22:10Z, lapsed 22:40Z, goal hidden by precondition
        # pc-g378-18344-pr1438-unrefused). The bypass is the same pattern as
        # the pull-signal bypass above and the early-claim retry on
        # the claim walk: the TURN is the signal to act now.
        if not passed and goal_record_id(asp, goal) in open_turn_ids:
            passed = True
        if not passed:
            continue
        # Lane-pin skip (): drop goals the CLAIM-TIME lane-pin gate
        # would refuse for this agent, so a pinned agent's top-K is in-lane
        # instead of ranking, surfacing and then being refused at claim. A pin
        # is exclusionary and no additive selector mechanism can express it
        # (guard-2912). LAST filter, mirroring collect_blocked branch 8, its
        # inverse: a dropped goal is classified there as not_my_lane, so it is
        # visible in exactly one direction (guard-1698) and the dropped ids
        # are reported (_LANE_PINNED_OUT -> cmd_select's pinned_out_count).
        if lane_pin_check is not None and lane_pin_check(goal) is not None:
            _LANE_PINNED_OUT.add(goal.get("id"))
            continue
        # Independent-read skip (): drop a goal the CLAIM-TIME
        # independent-read gate would refuse for this agent, so an excluded
        # reader is never offered the read. LAST filter; collect_blocked branch
        # 9 is its inverse, so the goal is visible in one direction (guard-1698).
        if _independent_read_excluded(goal) is not None:
            continue
        # Body manners (, body_manners.py): the filter leaves out the framework's seeds
        # and, while the body is down (the park), every goal. A waiting aspire is NOT a goal-level
        # block (): the hold is advisory, and the HOLD tail renders it. LAST filter;
        # collect_blocked branch 10 is its inverse, so the goal is visible in exactly one
        # direction (guard-1698). body_filter is None for a Mind without a body: inert.
        if body_filter is not None and body_filter.skip_goal(goal):
            continue
        results.append({"goal": goal, "aspiration": asp, "source": source})

    return results


def collect_cross_agent_candidates(project_root, agent_dir, agent_name,
                                   known_blockers=None,
                                   world_aspirations=None,
                                   claim_timeout_hours=None,
                                   reallocation_hours=None,
                                   abstention_timeout_hours=None,
                                   defer_reason_timeout_hours=None,
                                   dependency_timeout_hours=None):
    """Pull pending goals from sibling agent queues where intended_agent == agent_name.

    Closes the cross-agent stranding gap (g-115-946): the capability-route gate
    stamps intended_agent on newly-filed goals; when that lands in the FILER's
    private queue, the routed-to TARGET never sees the goal because the
    selector previously read only world + own-agent queues. This helper adds
    a third read pass over sibling agent dirs at selection time. Symmetric
    with the cross-agent awareness already present in directive_boost and
    handoff_bonus scoring criteria — preserves "each goal lives in one queue"
    invariant (no migration / copy / push).

    Returns list of candidate dicts shaped exactly like collect_candidates,
    with source="cross-agent:<owner_dir_name>" so downstream completion
    attribution can write back to the owning sibling's queue.

    Strict-match contract: ONLY goals where goal["intended_agent"] == agent_name
    are returned. Goals with intended_agent unset, "either", or another agent's
    name are NOT included (they're either visible via the agent's own queue
    or correctly routed elsewhere).

    A sibling's `blocked_by` is read against the sibling's own queue and the world's
    (`dependency_id_sets`), never against this agent's: agent queues repeat each other's
    ids. Without `world_aspirations` each aspiration is its own scope, as in
    collect_candidates.

    Fail-open per sibling: an unreadable aspirations.jsonl, missing dir, or
    permission error on a single sibling skips THAT sibling without aborting
    the sweep. iterdir errors at the project_root level return empty list.
    """
    if project_root is None or agent_dir is None or not agent_name:
        return []
    results = []
    # : derive the agents-parent from agent_dir.parent, NOT
    # `project_root / "agents"`. Both wired call sites pass AGENT_DIR.parent
    # (which is ALREADY the agents parent = PROJECT_ROOT/agents) as project_root,
    # so `project_root / "agents"` computed PROJECT_ROOT/agents/agents
    # (nonexistent) -> the is_dir() guard below returned [] on EVERY call ->
    # 's cross-agent stranding fix was INERT from the Phase 2.5.D
    # relocation (agent dirs moved under agents/) until now. Empirically: alpha's
    # wired call returned 0 while a corrected call surfaced  (a live
    # bravo->alpha routed goal alpha had never seen). agent_dir.parent is
    # unambiguously the agents parent for BOTH the real call
    # (PROJECT_ROOT/agents/<name> -> .parent) and any test caller (custom
    # agent_dir -> its own parent), so it survives an AGENTS_PARENT_DIR rename
    # and any project_root drift. (project_root is retained in the signature for
    # backward compat + the None-guard; it is no longer used to locate siblings.)
    agents_parent = agent_dir.parent
    if not agents_parent.is_dir():
        return []
    try:
        siblings = list(agents_parent.iterdir())
    except Exception:
        return []  # fail-open at parent
    sib_queues = []
    for sib_dir in siblings:
        if not sib_dir.is_dir() or sib_dir == agent_dir:
            continue
        sib_q = sib_dir / "aspirations.jsonl"
        if not sib_q.exists():
            continue  # non-agent dir (no aspirations.jsonl)
        sib_queues.append((sib_dir, sib_q))

    # : the read_jsonl below is a PLAIN LOCAL read, and under
    # STORAGE_BACKEND=own-cloud the local tree is a read-through cache
    # (guard-980, rb-2636) -- so a peer's queue here can be arbitrarily behind
    # the authoritative object and this lane scores that snapshot. Measured on
    # a fleet box 2026-09-06: zeta's mirror 2,604 B behind and echo's 30 B behind,
    # 2 of 5 peer queues; on another box the same zeta mirror sat >5h unchanged while
    # an already-terminal peer goal held rank 1 for six consecutive iterations.
    #
    # Reuse refresh_aspiration_caches rather than adding a second reader
    # (guard-2676, the no-transcription contract). It refreshes the cache IN
    # PLACE, so the read_jsonl below -- and any later reader of the same file in
    # this process -- sees the refreshed bytes. ONE round trip per sibling per
    # SELECTION: never per read, never per candidate.
    #
    # COST, MEASURED ON THE EXECUTING BOX BEFORE LANDING (this goal's third
    # outcome, which forbids adding a backend fetch on an unmeasured cost).
    # Linux 6.8.0-138-generic, own-cloud: an authoritative round trip per
    # sibling queue is 560-721 ms (mean ~629, n=5, via backend-cat.sh) against an
    # unpatched goal-selector.sh wall time of 39,844 ms -- ~2.5 s for 4 siblings,
    # ~6.3%. One misdirected iteration costs minutes, so the trade is heavily
    # favourable. NOTE the timing is of an authoritative round trip to the same
    # object, not of force_fresh itself; it bounds the added latency, and the
    # per-call shape (one GET per sibling) is the same.
    #
    # NOT a staleness check, and that is forced rather than chosen: guard-980
    # forbids deciding ANYTHING -- freshness explicitly included -- from a raw
    # local read of a backend-routed store, so there is no guard-980-clean
    # "refresh only the stale ones" variant to be cheaper with. Unconditional is
    # the same shape refresh_aspiration_caches already argues for its own paths.
    #
    # THE DECLINE IS A DECISION, NOT JUST A MESSAGE ( item 3,
    # outcome 1). A peer queue whose refresh DECLINED may still hold a record
    # that is terminal in the authoritative store and pending in this mirror --
    # and the missing rows are always the NEWEST, i.e. exactly the closes
    # (guard-6156). Ranking such a candidate is the measured incident: rank 1 of
    # 1,573 at score 16.77, six consecutive iterations, on an already-closed
    # goal. So a peer queue whose refresh declined contributes NO candidates
    # this selection.
    #
    # NOT a guard-1562 violation ("stopping a healthy loop on a plumbing fault
    # is worse than the disease"). Nothing here stops selection: the world and
    # own-agent lanes are untouched and only THIS peer's cross-agent candidates
    # are withheld, for one selection, retried on the next. What tips it is that
    # the write-side gate does NOT backstop these: aspirations-claim.sh's no_claim
    # refusal is absent for any cross-agent goal whose disposition needs no
    # peer-queue write -- an investigation, a re-measure, a report -- which runs
    # to completion against a closed record (guard-6156).
    #
    # PER-QUEUE, not batched. refresh_aspiration_caches returns ONE bool for a
    # whole path list, so a single unrefreshable peer would suppress EVERY peer's
    # candidates. One call per queue costs the same number of backend round trips
    # (one GET per queue either way) and keeps the decision scoped to the queue
    # it is about.
    #
    # guard-2302 is served either way: after a clean refresh a locally-absent and
    # an authoritatively-absent record coincide; when the refresh declines, the
    # stderr line says so AND the queue is withheld rather than silently scored.
    #
    # Costs nothing where it buys nothing: on LocalBackend force_fresh is a
    # documented no-op, and a single-agent box has no siblings, so sib_queues is
    # empty and the call never fires.
    #
    # The try/except is NOT redundant with the helper's own fail-open contract.
    # The helper documents that it never raises, and this lane must not DEPEND
    # on that: it runs once per selection for EVERY Body on the box, so a future
    # edit that lets an exception escape would stop the whole fleet selecting.
    # Pinned by test_a_raising_refresh_does_not_wedge_selection, which caught
    # exactly this in the first draft of this change.
    refreshed = {}
    for _sib_dir, _sib_q in sib_queues:
        try:
            refreshed[_sib_q] = bool(refresh_aspiration_caches([_sib_q]))
        except Exception as exc:  # pragma: no cover - defensive, pinned by test
            # The helper documents that it never raises; this lane must not
            # DEPEND on that (it runs once per selection for every Body on the
            # box). A raise is treated exactly like a decline.
            refreshed[_sib_q] = False
            print(f"[goal-selector] cross-agent queue refresh RAISED "
                  f"({type(exc).__name__}: {exc}) for {_sib_q} -- that peer's "
                  f"queue is WITHHELD from this selection (g-115-9276).",
                  file=sys.stderr)

    for sib_dir, sib_q in sib_queues:
        if not refreshed.get(sib_q, False):
            print(f"[goal-selector] cross-agent lane WITHHELD "
                  f"{sib_dir.name}: its queue could not be refreshed "
                  f"authoritatively, so a record that is terminal in the store "
                  f"of record can still read pending here (guard-6156). No "
                  f"cross-agent candidates from this peer this selection; "
                  f"retried next selection (g-115-9276).", file=sys.stderr)
            continue
        try:
            sib_aspirations = read_jsonl(sib_q)
        except Exception:
            continue  # fail-open per sibling
        # Reuse the full eligibility filter from collect_candidates (status,
        # claims, defers, blocked_by, structured preconditions, participants,
        # intended_agent routing). The intended_agent filter at the end of
        # collect_candidates already drops goals routed to OTHER agents; we
        # post-filter to require exact match (drop "either" and None too,
        # those are not stranded — they're visible via world/own queue or
        # explicitly meant to stay in the filer's hands).
        done_ids, live_ids = ((None, None) if world_aspirations is None
                              else dependency_id_sets(sib_aspirations, world_aspirations))
        sib_candidates = collect_candidates(
            sib_aspirations, known_blockers=known_blockers,
            source=f"cross-agent:{sib_dir.name}",
            global_done_ids=done_ids,
            claim_timeout_hours=claim_timeout_hours,
            reallocation_hours=reallocation_hours,
            abstention_timeout_hours=abstention_timeout_hours,
            defer_reason_timeout_hours=defer_reason_timeout_hours,
            dependency_timeout_hours=dependency_timeout_hours,
            global_live_ids=live_ids)
        for c in sib_candidates:
            if c.get("goal", {}).get("intended_agent") == agent_name:
                results.append(c)
    return results


# ---------------------------------------------------------------------------
# BLOCKED GOAL DIAGNOSTICS
# ---------------------------------------------------------------------------

# Reasons collect_blocked can only emit AT OR BELOW its structured-precondition
# branch (branch 6) — the one branch in the cascade that costs anything. A
# caller that consumes NONE of these can have branch 6 skipped outright; see
# the `only_reasons` kwarg below and the COST SKIP comment at the branch.
BLOCKED_TAIL_REASONS = frozenset({
    "precondition_unmet", "routed_to_agent", "not_my_lane", "send_hold", "body_down",
})


def blocked_skips_tail(only_reasons):
    """True when `only_reasons` makes collect_blocked's branch 6 dead work.

    SINGLE SOURCE, and the reason it is a function rather than an inlined
    expression: collect_blocked consults it to decide whether to SKIP, and
    cmd_blocked to decide what to DECLARE suppressed. Two copies could drift
    apart, and the failure would be one-directional and silent — a view
    narrowed without saying so is exactly what `suppressed_reasons` exists to
    prevent, so the marker must be derived from the same predicate as the skip.
    """
    return (only_reasons is not None
            and not (BLOCKED_TAIL_REASONS & frozenset(only_reasons)))


def collect_blocked(aspirations, known_blockers=None, global_done_ids=None,
                    defer_reason_timeout_hours=None,
                    dependency_timeout_hours=None,
                    reallocation_hours=None,
                    global_live_ids=None,
                    only_reasons=None,
                    _pc_lists=None, _pc_results=None):
    """Return blocked goals with reasons (inverse of collect_candidates).

    Checks blocking conditions in priority order (first match = primary reason):
      explicit_status  — goal.status == "blocked"
      candidate_tier   — goal.status == "candidate": selector-invisible until grooming
                         promotes it (goal-intake-management.md §2, g-353-165). Carries
                         no blocker_ref on purpose: the agent itself can lift it
      infrastructure   — goal.skill in known_blockers affected_skills
      dependency       — blocked_by contains unmet prerequisite IDs
      deferred         — deferred_until is in the future
      fresh_session_only — requires_fresh_session is set and this session
                         has already closed a goal (g-115-8482)
      hypothesis_gate  — resolves_no_earlier_than is in the future
      awaiting_review  — close-review check A is on and no verdict answers the goal's
                         review_requested yet (g-375-149)
      precondition_unmet — a structured verification.preconditions predicate failed
      routed_to_agent  — intended_agent names another agent and no escape applies
      not_my_lane      — this runner cannot take the goal: it lacks a capability the
                         goal requires, or the lane-pin gate refuses the goal for
                         this agent (guard-2900, g-115-10973)
      send_hold        — a Mind with a body sent an aspire that still waits for its proof
                         (body_manners.py, g-391-336). ADVISORY since g-391-352: a waiting
                         aspire is NOT a goal-level block — the other goals stay selectable and
                         act/status render the HOLD tail. Declared for manual marks only. Never
                         emitted for a Mind without a body
      body_down        — a Mind with a body has a body that has been down past the park's grace
                         (body_manners.py, g-391-336): no goal is offered until it is back.
                         Never emitted for a Mind without a body

    The last three were emitted but UNDOCUMENTED until 2026-08-30, and
    routed_to_agent is the DOMINANT reason — measured that day, 842 of 1058
    live blocks (80%). This docstring is the surface agents read to learn why
    a goal was dropped, and a reader who trusts it concludes the queue holds
    an unexplained population that does not exist: g-115-3152's own 2026-07-31
    correction cites this docstring as listing "all five predicates in priority
    order". Keep it in sync with the entry["block_reason"] emit sites below.

    Excludes: recurring cooldown (not a real block), user-only goals,
    completed/skipped/expired/decomposed/in-progress goals.

    only_reasons (optional set/iterable of block_reason strings) narrows the
    view to callers that consume just some reasons. It is a COST control, not
    a filter: the ONLY thing it changes is that branch 6's structured-
    precondition evaluation — the sole expensive step in the whole cascade —
    is skipped when the caller wants no reason from `BLOCKED_TAIL_REASONS`.
    Rows for the cheap branches above it are unaffected and still complete, so
    a narrowed view is PARTIAL rather than filtered, and cmd_blocked marks it
    as such (`only_reasons` / `suppressed_reasons` / `summary.partial_view`).
    Default None = today's behaviour exactly (guard-3328).

    Branch 6 runs one subprocess per command_succeeds predicate, one goal at a
    time: measured 2026-11-28 on a fleet box, `goal-selector.sh blocked` took
    69.5 s and 181.5 s, of which 63.0 s and 175.2 s were 116-117 serial
    evaluate_all calls (g-115-11877). So a first pass (_pc_lists) only records
    the lists branch 6 would evaluate, they run on the staged pass's thread pool
    (SELECTOR_PRECONDITION_WORKERS; 1 keeps the single serial pass), and the
    second pass reads their results (_pc_results). The cascade writes no record,
    so both passes classify the same goals, and a list the first pass did not
    record is evaluated inline as before.
    """
    if (_pc_lists is None and _pc_results is None and _precondition_workers() > 1
            and not blocked_skips_tail(only_reasons)):
        _pc_lists_seen = []
        collect_blocked(aspirations, known_blockers=known_blockers,
                        global_done_ids=global_done_ids,
                        defer_reason_timeout_hours=defer_reason_timeout_hours,
                        dependency_timeout_hours=dependency_timeout_hours,
                        reallocation_hours=reallocation_hours,
                        global_live_ids=global_live_ids, only_reasons=only_reasons,
                        _pc_lists=_pc_lists_seen)
        _pc_results = _eval_precondition_lists(_pc_lists_seen)
    today = date.today()
    blocked = []
    # only_reasons is resolved to a single boolean ONCE — the branch-6 test it
    # gates runs per goal, and the queue is ~2k goals.
    _skip_tail = blocked_skips_tail(only_reasons)
    # Per-runner capability set ( Slice 2) — derived once, cached
    # module-wide (same accessor as collect_candidates) so the not_my_lane
    # classification below is the exact inverse of the candidate skip.
    runner_caps = _get_runner_capabilities()
    # Same accessor collect_candidates uses (memoized per process, so this second
    # call costs no extra authoritative-store probes) -- required by the
    # routed_to_agent branch below to stay the exact complement of the candidate
    # side's idle-reallocation escape. Empty set when reallocation is disabled.
    idle_agents = _get_idle_agents(reallocation_hours)
    # Same accessor as collect_candidates' lane-pin skip, for branch 8's complement.
    lane_pin_check = _lane_pin_check()
    # The body filter (), the complement of collect_candidates' last filter.
    # send_hold and body_down are tail reasons, so it is read only when the tail runs.
    body_filter = None if _skip_tail else _body_manners_filter()

    # Map skill -> blocker info for infrastructure blocks
    blocker_by_skill = {}
    blocker_by_category = {}
    if known_blockers:
        for b in known_blockers:
            if b.get("resolution") is None:
                for skill in b.get("affected_skills", []):
                    blocker_by_skill[skill] = b
                for cat in b.get("affected_categories", []):
                    blocker_by_category[cat] = b

    for asp in aspirations:
        if asp.get("status") != "active":
            continue

        asp_id = asp.get("id", "")
        # Use global done_ids for cross-aspiration dependency resolution (must match
        # collect_candidates — otherwise a goal can appear "unblocked" in selection
        # but "blocked" in diagnostics for the same cross-aspiration dependency).
        if global_done_ids is not None:
            done_ids = global_done_ids
        else:
            done_ids = {g["id"] for g in asp.get("goals", [])
                        if isinstance(g, dict) and g.get("id")
                        and g.get("status") in ("completed", "decomposed")}

        # live_ids: mirror of collect_candidates — goal IDs still able to complete
        # (non-terminal status). Re-validates dependency liveness so the timeout
        # fail-open stays the logical complement across both functions ().
        if global_live_ids is not None:
            live_ids = global_live_ids
        else:
            live_ids = {g["id"] for g in asp.get("goals", [])
                        if isinstance(g, dict) and g.get("id")
                        and g.get("status") not in TERMINAL_GOAL_STATUSES}

        for goal in asp.get("goals", []):
            goal_id = goal_record_id(asp, goal)
            if goal_id is None:
                continue  # string ref / id-less stub: warned once, not a diagnosable goal
            status = goal.get("status", "")

            # Skip terminal and in-progress statuses
            if status in SKIP_STATUSES:
                continue

            # Skip ineligible goals (user-only or other-agent)
            if not _is_agent_eligible(_ensure_list(goal.get("participants"), ["agent"]), AGENT_NAME):
                continue

            entry = {
                "goal_id": goal_id,
                "aspiration_id": asp_id,
                "title": goal.get("title", ""),
                "skill": goal.get("skill"),
                "priority": goal.get("priority", asp.get("priority", "MEDIUM")),
                "chain_position": None,
                # blocker_ref (Change 1: typed blocker reference). Present
                # uniformly so the quiescence gate (Change 2) has one read
                # path regardless of block_reason. For deferred blocks this
                # comes from goal.blocker_ref; for infrastructure blocks the
                # known_blockers augmentation below overwrites it with the
                # infra blocker's own blocker_ref. Absence (None) is the
                # signal that disqualifies quiescence.
                # : synth blocker_ref from structured-prefix defer
                # so quiescence accepts what the write-side already accepts.
                "blocker_ref": _synth_blocker_ref_from_structured_defer(goal),
            }

            # Checks 1-5: first match wins. Order matters — higher-level blocks
            # (infrastructure) must precede lower-level (dependency) so chain
            # compression classifies downstream goals correctly.
            # 1. Explicit "blocked" status
            if status == "blocked":
                entry["block_reason"] = "explicit_status"
                # : `block_reason` is NOT a goal field — jsonl-field-probe
                # returns field_present:false over COMPLETE samples of both stores, so
                # this default fired on 100% of explicit_status rows (21 of 21, measured
                # 2026-09-21) and manufactured a phantom "reason-less block" class
                # that no re-probe can ever clear, because there is nothing to re-derive.
                # The durable reason lives in defer_reason and/or blocked_by. Check 1
                # PREEMPTS the dependency and deferred renderers below, so an explicitly
                # blocked goal never reaches them and this branch must render both
                # itself. Keep the literal for a genuinely bare goal: that class is real,
                # it is merely empty today, and folding it away would hide the first one.
                _blk_reason = str(goal.get("defer_reason") or "").strip()
                _blk_deps = [d for d in _ensure_list(goal.get("blocked_by")) if d]
                if _blk_reason:
                    entry["block_detail"] = _blk_reason
                elif _blk_deps:
                    entry["block_detail"] = "Waiting on: {deps}".format(
                        deps=", ".join(str(d) for d in _blk_deps))
                else:
                    entry["block_detail"] = "No reason given"
                # C2 coverage (): an explicitly-blocked goal with no defer
                # fields keeps blocker_ref=None (the structured-defer synth found nothing) ->
                # quiescence C2 fails -> B7 churn. Synth a type=resource ref keyed on
                # the goal id (mirrors branch 7). Defensive: 's
                # all-gap-shapes test only exercised explicit_status WITH a
                # defer/blocked_by/string-ref (which that synth already covers).
                if not isinstance(entry.get("blocker_ref"), dict):
                    entry["blocker_ref"] = _synth_block_ref("explicit-status", goal_id)
                blocked.append(entry)
                continue

            # A candidate (spec §2) is not selectable until grooming promotes it and
            # collect_candidates keeps only `pending`, so it is reported HERE under its
            # own reason instead of falling out of both lists (guard-1698, ).
            # No blocker_ref is synthesized, the one deliberate exception to rb-3009's
            # invariant: the agent can lift this block itself (a promote), so the queue
            # is NOT structurally gated and quiescence C2 must refuse to approve a
            # sleep over it. A synthesized ref would launder an internal lever into an
            # external gate.
            if status == "candidate":
                entry["block_reason"] = "candidate_tier"
                entry["block_detail"] = ("candidate-status goal awaiting a grooming "
                                         "promote (goal-intake-management.md §2)")
                blocked.append(entry)
                continue

            # Only pending goals from here
            if status != "pending":
                continue

            # 2. Infrastructure blocker (skill-based, primary)
            goal_skill = goal.get("skill", "")
            if goal_skill and goal_skill in blocker_by_skill:
                b = blocker_by_skill[goal_skill]
                entry["block_reason"] = "infrastructure"
                entry["block_detail"] = "{skill} blocked: {reason}".format(
                    skill=goal_skill, reason=b.get("reason", "unknown"))
                entry["blocker_id"] = b.get("blocker_id", "")
                # Prefer the known_blockers blocker_ref over the goal's own
                # — infrastructure blocks are owned by the blocker record,
                # not the individual goal. create-blocker.py writes this.
                if b.get("blocker_ref"):
                    entry["blocker_ref"] = b["blocker_ref"]
                # Residual gap (, bravo msg-2949): the known_blocker may
                # carry NO blocker_ref of its own, and the structured-defer
                # synth returns None for an infra-blocked goal with no defer fields,
                # leaving entry.blocker_ref=None -> quiescence C2 never passes ->
                # perpetual B7 churn. Synth a type=resource ref (mirrors branch 7).
                if not isinstance(entry.get("blocker_ref"), dict):
                    entry["blocker_ref"] = _synth_block_ref(
                        "infrastructure", b.get("blocker_id") or goal_skill)
                blocked.append(entry)
                continue

            # 2b. Infrastructure blocker (category fallback for skill=null goals)
            if not goal_skill:
                goal_cat = goal.get("category", "")
                if goal_cat and goal_cat in blocker_by_category:
                    b = blocker_by_category[goal_cat]
                    entry["block_reason"] = "infrastructure"
                    entry["block_detail"] = "{cat} category blocked: {reason}".format(
                        cat=goal_cat, reason=b.get("reason", "unknown"))
                    entry["blocker_id"] = b.get("blocker_id", "")
                    if b.get("blocker_ref"):
                        entry["blocker_ref"] = b["blocker_ref"]
                    # Same residual gap as the skill-based branch above
                    # (): synth a type=resource ref when neither the
                    # known_blocker nor the structured-defer synth supplied one.
                    if not isinstance(entry.get("blocker_ref"), dict):
                        entry["blocker_ref"] = _synth_block_ref(
                            "infrastructure", b.get("blocker_id") or goal_cat)
                    blocked.append(entry)
                    continue

            # 3. Dependency (blocked_by with unmet prerequisites, timeout-aware).
            # SYMMETRY: must be the logical complement of the blocked_by check in
            # collect_candidates. If you change one, change the other. (
            # fail-CLOSED hardening — same two branches: (a) null blocked_since and
            # (b) live unmet dep both KEEP the goal blocked; fail-open only when the
            # block is stale AND every unmet dep is dead/orphan.)
            unmet = [bid for bid in _ensure_list(goal.get("blocked_by")) if bid not in done_ids]
            if unmet:
                if dependency_timeout_hours is not None:
                    dep_age = hours_since(goal.get("blocked_since"))
                    live_unmet = [bid for bid in unmet if bid in live_ids]
                    if dep_age is not None and dep_age > dependency_timeout_hours and not live_unmet:
                        pass  # Genuinely stale (aged AND all unmet deps dead/orphan) — fail-open
                    else:
                        # null blocked_since (fail-closed), within timeout, or a live dep remains
                        entry["block_reason"] = "dependency"
                        entry["block_detail"] = "Waiting on: {deps}".format(deps=", ".join(unmet))
                        entry["unmet_deps"] = unmet
                        blocked.append(entry)
                        continue
                else:
                    entry["block_reason"] = "dependency"
                    entry["block_detail"] = "Waiting on: {deps}".format(deps=", ".join(unmet))
                    entry["unmet_deps"] = unmet
                    blocked.append(entry)
                    continue

            # 3b. wait_outcome gate (): a goal that names an outcome it
            # waits on is blocked while the ledger reads that outcome below the level
            # it asked for. SYMMETRY with the collect_candidates skip above.
            _held_waits = _held_wait_outcomes(goal)
            if _held_waits:
                entry["block_reason"] = "wait_outcome"
                entry["block_detail"] = "Waiting on: " + ", ".join(
                    _fmt_wait(h) for h in _held_waits)
                entry["wait_outcomes"] = [h["id"] for h in _held_waits]
                blocked.append(entry)
                continue

            # 4. Deferred time gate
            deferred = goal.get("deferred_until")
            if deferred:
                try:
                    dt = datetime.fromisoformat(str(deferred))
                    if datetime.now() < dt:
                        entry["block_reason"] = "deferred"
                        entry["block_detail"] = "Deferred until {until}: {reason}".format(
                            until=deferred,
                            reason=goal.get("defer_reason", ""))
                        entry["deferred_until"] = str(deferred)
                        blocked.append(entry)
                        continue
                except (ValueError, TypeError):
                    pass

            # 4b. Defer reason (textual — blocks unless expired)
            # Symmetric to collect_candidates' defer_reason check.
            # Goals WITH deferred_until are governed by the time gate
            # above; this block only handles goals WITHOUT a structural gate.
            # (: prior `else: append blocked + continue` marked goals
            # with both fields as "deferred" even when deferred_until had passed.)

            # Fresh-session-only twin of the collect_candidates guard
            # (). Routed to blocked[] rather than dropped, so
            # all_blocked stays assertable and quiescence can still fire — the
            # same reason the human_blocked: and handoff-gated guards do it.
            if _requires_fresh_session(goal):
                entry["block_reason"] = "fresh_session_only"
                entry["block_detail"] = (
                    "Fresh-session-only: marked requires_fresh_session and this "
                    "session has already closed a goal; its terminal step is a "
                    "mandatory destructive cleanup (guard-5683)")
                blocked.append(entry)
                continue

            if goal.get("defer_reason"):
                # SYMMETRY (): identical guard to collect_candidates —
                # only a FUTURE deferred_until defers to the time gate. A past one
                # must not bypass the defer_reason evaluation, or the goal lands in
                # NEITHER list (not blocked here, and a live candidate there) —
                # which is exactly how  escaped both. See the full
                # rationale at the collect_candidates site.
                if not _has_future_deferred_until(goal):
                    # human_blocked: never expires (). Keep it in
                    # blocked[] (synth blocker_ref already set on `entry` above by
                    # _synth_blocker_ref_from_structured_defer) so all_blocked can
                    # be asserted and quiescence fires, instead of falling through
                    # to the candidate pool every iteration.
                    if (goal.get("defer_reason") or "").lower().startswith(_NEVER_EXPIRING_DEFER_PREFIXES):
                        entry["block_reason"] = "deferred"
                        _reason = goal.get("defer_reason", "")
                        # Name the gate that actually fired. A member pause reported as
                        # "Human-blocked" would route a reversible member action into the
                        # human-escalation lane the precheck age-escalation surfaces.
                        _label = ("Member-paused"
                                  if str(_reason).lower().startswith(_MEMBER_PAUSED_PREFIX)
                                  else "Human-blocked")
                        entry["block_detail"] = "{label}: {reason}".format(
                            label=_label, reason=_reason)
                        blocked.append(entry)
                        continue
                    # Handoff-gated twin of the guard above (). Keep it in
                    # blocked[] so all_blocked stays assertable and quiescence fires,
                    # instead of falling through to the candidate pool of a Body the
                    # goal is not routed to.
                    if _is_handoff_gated_defer(goal):
                        entry["block_reason"] = "deferred"
                        entry["block_detail"] = (
                            "Handoff-gated: routed to {to}; {reason}".format(
                                to=goal.get("handoff_to"),
                                reason=goal.get("defer_reason", "")))
                        blocked.append(entry)
                        continue
                    # No structural gate — apply expiry logic
                    if defer_reason_timeout_hours is not None:
                        defer_age = hours_since(goal.get("defer_reason_set_at"))
                        if (defer_age is None or defer_age > defer_reason_timeout_hours
                                or _words_wait_over(goal)):
                            pass  # Expired — fall through to candidate pool
                        else:
                            entry["block_reason"] = "deferred"
                            entry["block_detail"] = "Deferred: {reason}".format(
                                reason=goal.get("defer_reason", ""))
                            blocked.append(entry)
                            continue
                    else:
                        entry["block_reason"] = "deferred"
                        entry["block_detail"] = "Deferred: {reason}".format(
                            reason=goal.get("defer_reason", ""))
                        blocked.append(entry)
                        continue
                # else: has deferred_until — handled by the time gate above

            # 5. Hypothesis time gate (datetime-form safe — ; the shared
            # predicate in _hypothesis_gate.py, the complement of collect_candidates')
            if _hypothesis_gate_until(goal) is not None:
                entry["block_reason"] = "hypothesis_gate"
                entry["block_detail"] = "Not before {date}".format(
                    date=goal.get("resolves_no_earlier_than"))
                blocked.append(entry)
                continue

            # 5b. Awaiting review (). SYMMETRY: the twin of the close-review
            #     hold in collect_candidates. Cheap (one verdict-file read, and only for
            #     a goal carrying a request), so it sits above the cost skip. The wait
            #     is on an independent reviewer, which this agent cannot provide, so it
            #     carries a blocker_ref keyed on the request: quiescence can then fire
            #     on a queue whose only work waits for reviews.
            if _awaiting_review(goal_id, goal):
                entry["block_reason"] = "awaiting_review"
                entry["block_detail"] = (
                    "Awaiting review: no verdict answers review_requested {when}; any "
                    "verdict lifts the hold, and a REJECT returns the goal for rework"
                    .format(when=goal.get("review_requested")))
                if not isinstance(entry.get("blocker_ref"), dict):
                    entry["blocker_ref"] = _synth_block_ref(
                        "awaiting-review",
                        "{}:{}".format(goal_id, goal.get("review_requested")))
                blocked.append(entry)
                continue

            # 6-COST-SKIP (). Branch 6 is the ONLY expensive step in
            # this cascade: evaluate_all runs one subprocess per command_succeeds
            # predicate. Profiled 2026-09-20 on a fleet box (Linux 6.8.0-139-generic) —
            # `goal-selector.sh blocked` took 41.0 s, of which predicate.
            # evaluate_all took 34.7 s (85%) across 46 serial spawns averaging
            # 0.738 s. The production consumer (dependency-timeout-check.py, the
            # only programmatic reader of this view) discards 100% of it: it reads
            # `block_reason == "dependency"` and nothing else.
            #
            # SOUNDNESS — why dropping the goal here cannot change a dependency
            # row: a goal reaching branch 6 has already failed branches 1-5, and
            # dependency IS branch 3, which `continue`s on match. So nothing that
            # reaches this line can ever be classified `dependency`, whatever the
            # predicates say. The skip is refused whenever ANY reason from
            # BLOCKED_TAIL_REASONS is wanted, because branches 7 and 8 are
            # reachable only by passing THROUGH this evaluation.
            #
            # NO SENSOR DIES WITH THE SKIPPED RUN (guard-6299): the only writes
            # anywhere under predicate.evaluate_all are _pr_cache_store into two
            # explicitly labelled optimization memos under agents/<agent>/session/
            # -- pr-merge-state-cache.json, and command-result-cache.json for
            # command_succeeds predicates that opt in with cache_ttl_minutes
            # (, 2026-10-28) -- whose only readers are predicate.py and
            # its own tests (grep-measured across core/ and .claude/ 2026-09-21)
            # — and collect_candidates evaluates the same predicates for every
            # goal its cheap filters keep (), so both memos keep
            # refreshing for any goal that can become a candidate.
            if _skip_tail:
                continue

            # 6. Structured preconditions unmet (SYMMETRY with collect_candidates).
            # NOTE: `goal.get("verification") or {}` defends against goals with
            # explicit `verification: null` — same fix as in collect_candidates.
            struct_pcs = [p for p in _ensure_list((goal.get("verification") or {}).get("preconditions"))
                          if isinstance(p, dict) and "type" in p]
            # Magic Wand #4 (alpha session-60): fire_when sugar in collect_blocked
            # too — must mirror collect_candidates for the SYMMETRY invariant.
            fw = goal.get("fire_when")
            if isinstance(fw, dict) and "type" in fw:
                struct_pcs.append(fw)
            if struct_pcs:
                if _pc_lists is not None:  # the first pass only records the work
                    _pc_lists.append(struct_pcs)
                    continue
                results = (_pc_results or {}).get(_pcs_full_key(struct_pcs))
                if results is None:
                    from predicate import evaluate_all as _eval_preconditions
                    results = _eval_preconditions(struct_pcs, mode="fail_fast",
                                                  include_skippable=False)
                failed = [r for r in results if not r.passed]
                if failed:
                    failed_ids = [str(r.predicate_id or r.type) for r in failed]
                    # : split the PERMANENT half out of the failures.
                    # `evaluable=False` (predicate.py) means the evaluator never
                    # MEASURED the condition — a malformed predicate, an
                    # unsupported mode, or an allowlist refusal. No world change
                    # will ever clear it, and both re-probe sweeps re-derive the
                    # same false every 2h forever, so the remedy is to EDIT the
                    # predicate, never to wait. This is the one consumer a human
                    # is told to read (`goal-selector.sh blocked` -> block_reason),
                    # so it is where the distinction has to be visible.
                    # block_reason KEEPS its literal value on purpose: consumers
                    # match that string, and the discriminator rides in a sibling
                    # field + the detail text instead (rb-2148 — add an optional
                    # sibling, never break the locked field; guard-3328 — the
                    # branch nobody wrote inherits today's behaviour, which here
                    # is exactly right).
                    unevaluable = [r for r in failed if not getattr(r, "evaluable", True)]
                    entry["block_reason"] = "precondition_unmet"
                    if unevaluable:
                        un_ids = [str(r.predicate_id or r.type) for r in unevaluable]
                        also = [i for i in failed_ids if i not in un_ids]
                        entry["precondition_unevaluable"] = un_ids
                        entry["block_detail"] = (
                            "Preconditions NOT EVALUABLE (PERMANENT — the evaluator "
                            "cannot run these as written; they will never self-clear, "
                            "fix the predicate): " + ", ".join(un_ids)
                            + (" | also unmet: " + ", ".join(also) if also else ""))
                    else:
                        entry["block_detail"] = "Preconditions unmet: " + ", ".join(failed_ids)
                    entry["precondition_unmet"] = failed_ids
                    # C2 coverage (, bravo msg-2949): a goal whose
                    # preconditions fail LIVE here but which carries no defer fields
                    # keeps blocker_ref=None (the structured-defer synth found nothing) ->
                    # quiescence C2 fails -> B7 churn (//).
                    # Synth a type=resource ref keyed on the failing predicate set
                    # (stable while the same preconditions fail; mirrors branch 7).
                    if not isinstance(entry.get("blocker_ref"), dict):
                        entry["blocker_ref"] = _synth_block_ref(
                            "precondition", ",".join(sorted(failed_ids)))
                    blocked.append(entry)
                    continue

            # 6.5 Routed-to-another-agent: intended_agent names a peer, so
            #    collect_candidates DROPPED this goal at its intended_agent
            #    filter. Without this inverse the goal vanishes from the ranked
            #    list AND the blocked list -- invisible in both directions and
            #    therefore immortal (guard-1698, which names this exact filter;
            #    census  identified intended_agent as the ONLY
            #    PERMANENT select-time drop lacking an inverse).
            #    SYMMETRY: must be the logical complement of the intended_agent
            #    check in collect_candidates. If you change one, change the
            #    other. That side ESCAPES (surfaces the goal as selectable) only
            #    when ALL THREE hold -- (owner idle OR the goal is a recurring
            #    goal stranded past recurring.realloc_overdue_ratio), goal
            #    unclaimed, goal not owner-scoped -- so this side blocks unless
            #    all three hold, which keeps candidate XOR blocked exact.
            #     turned the FIRST of the three into a DISJUNCTION
            #    (owner-idle OR cadence-stranded); note it is still one conjunct
            #    of three, so the XOR argument is unchanged in shape. A
            #    non-adopting complement is the failure this comment exists to
            #    prevent (guard-4622): had only the candidate side taken the new
            #    door, a cadence-stranded goal would appear in the ranked list
            #    AND in the blocked list at once, which is worse than the
            #    invisibility guard-1698 named -- the same goal would carry a
            #    block_detail asserting an escape that had in fact opened.
            #    guard-3644: the detail names EVERY unmet escape conjunct, not
            #    just the first. A message reporting one conjunct of an AND
            #    describes the cheapest check, never the decisive one -- and an
            #    "owner is idle, this self-clears" forecast read off a partial
            #    reason is how a decided block gets re-read as a transient wait.
            #    Placed BEFORE not_my_lane to mirror capability being the LAST
            #    filter on the candidate side.
            intended_agent = goal.get("intended_agent")
            if routes_away_from(intended_agent, AGENT_NAME):
                unmet_escape = []
                if (intended_agent not in idle_agents
                        and not _recurring_cadence_stranded(goal)):
                    # BOTH doors shut. Naming both is the guard-3644 obligation
                    # in its exact form: reporting only "owner not idle" would
                    # describe the cheaper check while a reader waits for an
                    # owner-revival that is no longer the only way out.
                    unmet_escape.append(
                        "owner not idle, and not cadence-stranded (recurring "
                        "goal overdue >= {r}x interval beyond due)".format(
                            r=RECURRING_CONFIG.get(
                                "realloc_overdue_ratio", 2.0)))
                if goal.get("claimed_by"):
                    unmet_escape.append(
                        "claimed by {c}".format(c=goal.get("claimed_by")))
                if _is_owner_scoped_goal(goal):
                    unmet_escape.append("owner-scoped work")
                if unmet_escape:
                    entry["block_reason"] = "routed_to_agent"
                    entry["block_detail"] = (
                        "Routed to {a}; reallocation escape unavailable "
                        "({w})".format(a=intended_agent,
                                       w="; ".join(unmet_escape)))
                    # guard-1362: routing/ownership fields must reach the
                    # consuming LLM, not only the scoring/diagnostic ones.
                    entry["intended_agent"] = intended_agent
                    entry["unmet_escape_conditions"] = unmet_escape
                    if not isinstance(entry.get("blocker_ref"), dict):
                        entry["blocker_ref"] = _synth_block_ref(
                            "routed-to-agent", str(intended_agent))
                    blocked.append(entry)
                    continue
                # All three escape conditions hold -> collect_candidates
                # surfaces this goal as selectable, so it is NOT blocked here.
                # Fall through (never classify a live candidate as blocked).

            # 7. Not-my-lane: this runner lacks a capability the goal EXPLICITLY
            #    requires ( Slice 2). A per-RUNNER gap, distinct from a
            #    global block — the goal is executable by OTHER agents, just not on
            #    this box. Classifying it blocked (the INVERSE of collect_candidates'
            #    capability skip — same runner_caps + goal_is_locally_executable, so
            #    a goal is a candidate XOR not_my_lane-blocked, never both) lets a
            #    fully capability-constrained runner reach all_blocked -> quiescence
            #    sleep instead of hot-looping on unexecutable goals. LAST check
            #    (mirrors capability being the last collect_candidates filter): an
            #    earlier real block (dependency/deferred/precondition) wins. Synth a
            #    blocker_ref so quiescence C2/C3 accept it; type "resource" (NOT
            #    user-only) -> only normal-quiescence short sleep, re-checked each
            #    wake (self-healing as caps/queue change). Conservative (rb-1028):
            #    only EXPLICIT requires_capability gates; an empty runner_caps
            #    (derivation failure) classifies nothing (matches the skip guard).
            if runner_caps and not goal_is_locally_executable(goal, runner_caps):
                missing = sorted(goal_required_capabilities(goal) - set(runner_caps))
                entry["block_reason"] = "not_my_lane"
                # : the flat wording read as "wrong box, someone else
                # will take it" for all three block kinds, including the two where
                # NO box can take it. capability_block_detail is the shared SSOT.
                entry["block_detail"] = capability_block_detail(missing, runner_caps)
                entry["missing_capabilities"] = missing
                if not isinstance(entry.get("blocker_ref"), dict):
                    _nml_now = datetime.now()
                    _nml_key = "not-my-lane:" + ",".join(missing)
                    entry["blocker_ref"] = {
                        "type": "resource",
                        "external_id": "not-my-lane:" + hashlib.md5(
                            _nml_key.encode("utf-8")).hexdigest()[:12],
                        "state_hash": None,
                        "created_at": _nml_now.isoformat(timespec="seconds"),
                        "expires_at": (_nml_now + timedelta(hours=120)).isoformat(
                            timespec="seconds"),
                        "synthesized": True,
                    }
                blocked.append(entry)
                continue

            # 8. Lane-pinned out (): the INVERSE of collect_candidates'
            #    lane-pin skip -- the same _lane_pin_check predicate in the same
            #    last position, so a goal is a candidate XOR blocked, never both
            #    and never neither (guard-1698). It reuses `not_my_lane` because it
            #    IS a per-RUNNER exclusion (the goal stays executable by the rest
            #    of the fleet), the class quiescence-gate and the stalled-goal
            #    ratchet's RUNNER_RELATIVE_REASONS already key on. A synth
            #    blocker_ref for the same reason as branch 7: quiescence C2/C3
            #    need a DICT, and a pinned agent with nothing in lane must reach
            #    the all-blocked handler rather than hot-loop.
            if lane_pin_check is not None:
                lane_pin_verdict = lane_pin_check(goal)
                if lane_pin_verdict is not None:
                    entry["block_reason"] = "not_my_lane"
                    entry["block_detail"] = (
                        "Lane pin {p}: agent '{a}' is pinned by user directive "
                        "and this goal is out of lane (matched {e}); "
                        "executable by the rest of the fleet".format(
                            p=lane_pin_verdict.get("pin_id"), a=AGENT_NAME,
                            e=", ".join(repr(x) for x in
                                        lane_pin_verdict.get("evidence", [])[:3])))
                    if not isinstance(entry.get("blocker_ref"), dict):
                        entry["blocker_ref"] = _synth_block_ref(
                            "lane-pin", lane_pin_verdict.get("pin_id"))
                    blocked.append(entry)
                    continue

            # 9. Independent-read excluded (): the INVERSE of
            #    collect_candidates' independent-read skip -- the same predicate
            #    in the same last position, so a goal is a candidate XOR blocked
            #    (guard-1698). not_my_lane for branch 8's reason: the read stays
            #    executable by the rest of the fleet, just not by this agent.
            ir_verdict = _independent_read_excluded(goal)
            if ir_verdict is not None:
                entry["block_reason"] = "not_my_lane"
                entry["block_detail"] = (
                    "Independent read: agent '{a}' may not take this read "
                    "({v}: {e}); executable by the rest of the fleet".format(
                        a=AGENT_NAME, v=ir_verdict.get("verdict"),
                        e=", ".join(str(x) for x in
                                    ir_verdict.get("evidence", [])[:3])))
                if not isinstance(entry.get("blocker_ref"), dict):
                    entry["blocker_ref"] = _synth_block_ref(
                        "independent-read", goal.get("id"))
                blocked.append(entry)
                continue

            # 10. Body send hold and park (): the INVERSE of collect_candidates' last filter --
            # the same body_filter.skip_goal predicate in the same last position, so a goal is a
            # candidate XOR blocked (guard-1698). Only the proof of the aspire, the end of its wait or
            # the body's return lifts it, and the agent cannot: a synthesized type=resource ref lets
            # quiescence sleep through it, like branches 7 to 9.
            if body_filter is not None and body_filter.skip_goal(goal):
                entry["block_reason"] = body_filter.block_reason()
                entry["block_detail"] = body_filter.block_detail()
                if not isinstance(entry.get("blocker_ref"), dict):
                    entry["blocker_ref"] = _synth_block_ref(
                        body_filter.block_reason().replace("_", "-"), goal_id)
                blocked.append(entry)
                continue

            # Recurring cooldown is NOT a block — goal is just "not yet due"

    _mark_chain_positions(blocked)
    return blocked


def _mark_chain_positions(blocked, key=lambda source, goal_id: goal_id):
    """Dependency chain compression: mark head vs downstream."""
    dep_blocked = {key(e.get("source"), e["goal_id"]) for e in blocked if e["block_reason"] == "dependency"}
    for entry in blocked:
        if entry["block_reason"] == "dependency":
            # Head = none of its unmet deps are themselves dependency-blocked
            unmet = entry.get("unmet_deps", [])
            if any(key(entry.get("source"), u) in dep_blocked for u in unmet):
                entry["chain_position"] = "downstream"
            else:
                entry["chain_position"] = "head"


def collect_blocked_by_queue(world_aspirations, agent_aspirations, **kwargs):
    """collect_blocked over both queues, each with its own dependency sets. `source` on a row names its queue."""
    blocked = []
    for source, own, other in (("world", world_aspirations, agent_aspirations),
                               ("agent", agent_aspirations, world_aspirations)):
        done_ids, live_ids = dependency_id_sets(own, other)
        blocked += [{**entry, "source": source} for entry in collect_blocked(
            own, global_done_ids=done_ids, global_live_ids=live_ids, **kwargs)]
    # Again over both: a chain can cross the queues.
    _mark_chain_positions(blocked, queue_key(world_aspirations, agent_aspirations))
    return blocked


BLOCKED_PRESET_REASONS = [
    "infrastructure", "dependency", "deferred", "hypothesis_gate", "explicit_status",
]


def _blocked_reason_counts(blocked):
    """Canonical reason -> count map over collect_blocked output.

    SINGLE SOURCE for the by_reason reason SET, shared by cmd_select's
    all-blocked summary and cmd_blocked's tally so the two surfaces cannot
    drift again. They drifted once: cmd_blocked hard-coded the 5
    BLOCKED_PRESET_REASONS while collect_blocked had grown to 7
    (precondition_unmet, not_my_lane). Measured 2026-08-21 (alpha):
    9 of 250 live blocked rows were present in blocked_goals[] and counted
    in summary.total_blocked but absent from by_reason — sum(by_reason) !=
    total_blocked, and a reader tallying by_reason concluded those classes
    were empty. Preset keys are always present (zero-count) because
    consumers iterate them (verify-learning q3386 asserts key presence;
    aspirations-all-blocked reads them); observed extras are added
    dynamically so a future predicate class is visible the day it ships.
    """
    counts = {r: 0 for r in BLOCKED_PRESET_REASONS}
    for e in blocked:
        r = e.get("block_reason") or "unknown"
        counts[r] = counts.get(r, 0) + 1
    return counts


def _blocked_cause(entry):
    """Cause label for a collect_blocked entry: the ONE renderer both views share.

    cmd_blocked renders it on a goal's own row and trace_root_bottleneck renders it
    where a dependency chain ends at that goal. They were two derivations: the tracer
    read only deferred_until / skill-infra / participants and fell through to READY,
    so a goal held by a defer_reason, a precondition, a candidate tier, a hypothesis
    gate or a routing read DEFERRED / precondition_unmet / ... on its own row and
    READY to its downstream (g-353-02, guard-2332, rb-10548; g-115-4529).
    """
    cause_map = {
        "infrastructure": entry.get("block_detail", "INFRA"),
        "deferred": "DEFERRED until {t}".format(
            t=entry.get("deferred_until", "?")),
        "hypothesis_gate": entry.get("block_detail", "hypothesis gate"),
        "explicit_status": entry.get("block_detail", "explicit block"),
    }
    return cause_map.get(entry["block_reason"], entry["block_reason"])


def trace_root_bottleneck(goal_id, goal_map, done_ids, blocker_by_skill, blocker_by_category=None, visited=None, own_entries=None):
    """Walk dependency chains to find the ultimate root blocker.

    Returns (root_goal_id, cause_label) tuple.
    Follows blocked_by references recursively until hitting a terminal condition.

    own_entries maps goal_id -> that goal's collect_blocked entry. A goal with one is
    classified THERE, so the walk reports that classification rather than re-deriving
    a narrower one; None keeps the walk's own reading (a caller with no
    collect_blocked output).
    """
    if visited is None:
        visited = set()
    if goal_id in visited:
        return (goal_id, "CYCLE")
    visited.add(goal_id)

    # collect_blocked already classified this goal, so its entry decides and a chain
    # ending here cannot disagree with the goal's own row (guard-2332). A `dependency`
    # entry is a hop, not a root, and takes the walk below. An explicit block with an
    # unmet blocked_by edge roots to that dependency (: 581 of 592 blocked
    # rows rooted to themselves while 20 of 21 explicit rows carried a live edge,
    # measured 2026-09-21). Scope is explicit_status ONLY: infrastructure preempting
    # dependency is collect_blocked's intended check order, and deferred /
    # hypothesis_gate are clock gates whose root is the goal itself (guard-2314). A
    # view narrowed by --only-reason has no entry for the classes it skipped
    # (suppressed_reasons names them), and those roots keep the walk's reading.
    own = (own_entries or {}).get(goal_id)
    if own is not None and own["block_reason"] != "dependency":
        if own["block_reason"] == "explicit_status":
            unmet = [b for b in _ensure_list((goal_map.get(goal_id) or {}).get("blocked_by"))
                     if b and b not in done_ids]
            if unmet:
                return trace_root_bottleneck(unmet[0], goal_map, done_ids, blocker_by_skill,
                                             blocker_by_category, visited, own_entries)
        return (goal_id, _blocked_cause(own))

    goal = goal_map.get(goal_id)
    if not goal:
        return (goal_id, "UNKNOWN (missing goal)")

    status = goal.get("status", "")

    # Terminal statuses
    if status == "in-progress":
        return (goal_id, "IN PROGRESS")
    if status == "blocked":
        return (goal_id, "BLOCKED (status)")
    if status in ("skipped", "expired"):
        return (goal_id, "DEAD END: prereq {id} {status}".format(id=goal_id, status=status))

    # For pending goals: check unsatisfied deps
    if status == "pending":
        unsatisfied = [b for b in _ensure_list(goal.get("blocked_by")) if b not in done_ids]
        if unsatisfied:
            # Follow first dep only — preserves 1:1 goal→bottleneck invariant
            return trace_root_bottleneck(unsatisfied[0], goal_map, done_ids,
                                         blocker_by_skill, blocker_by_category, visited,
                                         own_entries)

        # No unsatisfied deps — this IS the root. Classify it.
        deferred = goal.get("deferred_until")
        if deferred:
            try:
                dt = datetime.fromisoformat(str(deferred))
                if datetime.now() < dt:
                    return (goal_id, "DEFERRED until {t}".format(t=deferred))
            except (ValueError, TypeError):
                pass

        goal_skill = goal.get("skill", "")
        if goal_skill and goal_skill in blocker_by_skill:
            reason = blocker_by_skill[goal_skill].get("reason", "unknown")
            return (goal_id, "INFRA: {r}".format(r=reason))
        if not goal_skill and blocker_by_category:
            goal_cat = goal.get("category", "")
            if goal_cat and goal_cat in blocker_by_category:
                reason = blocker_by_category[goal_cat].get("reason", "unknown")
                return (goal_id, "INFRA: {cat} — {r}".format(cat=goal_cat, r=reason))

        participants = _ensure_list(goal.get("participants"), ["agent"])
        if not _is_agent_eligible(participants, AGENT_NAME):
            if participants == ["user"]:
                return (goal_id, "NEEDS USER")
            return (goal_id, "OTHER AGENT ({})".format(", ".join(p for p in participants if p != "user")))

        return (goal_id, "READY")

    # Completed/decomposed shouldn't reach here (in done_ids), but handle gracefully
    return (goal_id, "READY")


# ---------------------------------------------------------------------------
# Evidence backing
# ---------------------------------------------------------------------------

def evidence_score(asp, resolved):
    """Compute evidence_backing for an aspiration from resolved hypotheses.

    For each resolved hypothesis relevant to this goal's aspiration:
      earned_confirmed: +2.0, unlucky_corrected: +1.0
      lucky_confirmed: +0.5, deserved_corrected: -1.0
    Normalize by count. 0 if no relevant hypotheses.
    """
    tags = set(_ensure_list(asp.get("tags")))
    hyp_ids = {g.get("hypothesis_id") for g in asp.get("goals", [])
               if g.get("hypothesis_id")}

    relevant = [h for h in resolved
                if h.get("category") in tags or h.get("id") in hyp_ids]
    if not relevant:
        return 0.0

    dual_scores = {
        "earned_confirmed": 2.0, "unlucky_corrected": 1.0,
        "lucky_confirmed": 0.5, "deserved_corrected": -1.0,
    }
    total = 0.0
    for h in relevant:
        ps = h.get("process_score") or {}
        dc = ps.get("dual_classification") if isinstance(ps, dict) else None
        if dc and dc in dual_scores:
            total += dual_scores[dc]
        else:
            # Fallback: use outcome directly
            outcome = h.get("outcome")
            total += 1.0 if outcome == "CONFIRMED" else (-0.5 if outcome == "CORRECTED" else 0)

    return total / len(relevant)


# ---------------------------------------------------------------------------
# Category resolution
# ---------------------------------------------------------------------------

def _resolve_category(goal, asp):
    """The category of a goal: its own field, else the first aspiration tag, else "uncategorized".

    Never guessed from the text. The tree-node match that used to sit between the first two
    named the label a person had chosen in 0 to 1% of 616 cases and sent 96 to 98% of its
    picks to two nodes (2026-12-17, g-378-19078).
    """
    cat = goal.get("category")
    if cat and cat != "uncategorized":
        return cat

    tags = _ensure_list(asp.get("tags"))
    return (tags[0] if tags else None) or "uncategorized"


# ---------------------------------------------------------------------------
# Directive Boost (cross-agent priority influence)
# ---------------------------------------------------------------------------

BOARD_COORD_PATH = WORLD_DIR / "board" / "coordination.jsonl"


def _coord_paths(base=None):
    """The files comprising the coordination channel, oldest-first ().

    Derives `(board_dir, channel)` FROM the path rather than taking them as
    arguments, which is what lets this land in the highest-blast-radius file in
    the repo without disturbing either existing seam: tests monkeypatch
    `BOARD_COORD_PATH` and tests pass `board_path=<tmp>/coordination.jsonl`, and
    both keep working unchanged while segments beside that file are now picked
    up. Reading a channel is enumerating its FILES; after segmentation that is
    no longer one name, and a selector reading a shrinking live file would drop
    directives silently -- the failure this seam exists to make impossible.

    `include_archive=False` keeps the population byte-identical today: every
    archived row predates the rotation, and `parse_directive_admission` drops
    expired directives anyway.

    Falls back to the bare path if the seam yields nothing but the file is
    there, so an unusual channel name can never make the selector blind.
    """
    p = Path(base) if base is not None else BOARD_COORD_PATH
    try:
        paths = channel_paths(p.parent, p.stem, include_archive=False)
    except Exception:  # pragma: no cover - fail-open; selection must not die
        paths = []
    if not paths and p.exists():
        return [p]
    return paths


def _coord_rows(base=None):
    """Every record of the coordination channel, through the seam.

    Parses each file SEPARATELY (guard-6846: board JSONL does not reliably end
    with a newline, so byte-concatenating N files loses everything after the
    first boundary) and SKIPS a malformed line instead of raising. That last
    part is a deliberate change from `read_jsonl`, which calls `json.loads`
    unguarded: one corrupt row on the coordination board currently takes down
    goal selection entirely. A corrupt row should cost that row, not the loop.
    """
    records, missing = read_paths(_coord_paths(base))
    # Warn ONLY on "unreadable" (a real I/O fault someone should chase), never on
    # "evicted" (routine archival under segmentation). Conflating the two is itself
    # a false all-clear -- the distinction `read_paths` exists to preserve, and the
    # only thing its mutation control can measure ().
    faults = [m for m in (missing or []) if m.get("reason") == "unreadable"]
    if faults:
        print("warning: coordination channel window shortened by %d unreadable "
              "path(s): %s -- goal selection is deciding on a SHORT window"
              % (len(faults), "; ".join(str(m.get("path")) for m in faults)),
              file=sys.stderr)
    return records


# Raw weight applied to a targeted directive that carries no explicit `weight:`
# tag. Raw, i.e. BEFORE the criterion weight WEIGHTS["directive_boost"] (seed
# default 1.5; per deployment in meta/goal-selection-strategy.yaml). score_goal
# sums this with strategic_focus_boost's raw weight (1.0) into ONE raw criterion,
# so the default lands at deliberately the same magnitude strategic_focus_boost
# contributes in-lane AT ANY CRITERION WEIGHT: +1.5 final at the seed, +3.0 where
# an owner raised the weight to 3.0 (measured both equal, 2026-09-29, ).
# It stays BELOW what an author gets by stating a larger weight explicitly.
# Stating a weight remains the way to ask for stronger influence.
DIRECTIVE_DEFAULT_WEIGHT = 1.0


def parse_directive_admission(msg, now=None):
    """THE shared admission predicate for board directives ().

    Returns None when `msg` is not an admitted directive, else a dict:
    {id, tags, text, target_goals, target_categories, weight, weight_explicit}.

    WHY THIS EXISTS. Two call sites used to decide admission independently and
    disagreed on exactly one clause, with no shared code to keep them honest:

      load_active_directives (SCORING)  -- required an explicit `weight:` tag,
        `if weight == 0.0: continue`, so a directive with `target:` tags and no
        `weight:` tag was dropped from scoring ENTIRELY.
      emit_directive_honor_banner (guard-1310 MUST-SELECT banner) -- required
        only `target:` tags + directed-at-this-agent. It never looked at weight.

    Net effect: the banner fired a MUST-SELECT imperative for directives the
    scorer had scored at ZERO. Measured over the whole coordination board (32
    directive messages): 2 carried `weight:` (6.2%), 18 carried `target:`/
    `category:` (56.2%), exactly ONE carried both and could therefore score
    (3.1%). Of the 2 carrying `weight:`, one was `weight:high` -- float() raised,
    the bare except swallowed it, weight stayed 0.0 -- so the number of
    directives that have EVER influenced scoring is ONE. Authors of the 17
    targeted-but-weightless: echo 7, alpha 4, bravo 3, zeta 2, foxtrot 1 --
    fleet-wide, not one agent's habit. Sharpest single case: a USER ENDORSEMENT
    relayed from the alert inbox (msg-20260801-141730-alpha, tags
    [user-directive, endorsement, target:g-115-4005, ...]) contributed exactly
    0.00 to the ranking. A user-endorsed goal was invisible to the scorer.

    THE DECISION (resolution (a) of the two the filing goal named, chosen
    deliberately -- see the goal's own "Do NOT fix only one side"):
    scoring ADMITS a targeted directive with DIRECTIVE_DEFAULT_WEIGHT when
    `weight:` is absent, rather than the banner being tightened to require
    `weight:` (resolution (b)). Reasons, in order:

      1. (b) would make a weightless USER ENDORSEMENT inert on BOTH paths --
         no boost and no banner. That is strictly worse than today, where at
         least the banner fires. The user-endorsement case is the one this
         subsystem most needs to get right.
      2. (a) makes the two predicates agree BY CONSTRUCTION rather than by
         hand: after this change there is no such thing as an admitted
         zero-weight directive, so the banner can no longer compel a selection
         the scorer scored at zero. The defect closes at its root.
      3. The 17 live weightless directives become effective immediately, which
         is what their authors plainly intended by writing `target:` at all.

    GUARD-1310 CALIBRATION CONSEQUENCE, stated explicitly because outcome 2 of
    the filing goal requires it and because it is the real risk of choosing (a):
    guard-1310 was calibrated in a world where the boost had ALREADY lifted the
    target near the top -- its own text says "directive_boost pushed it to
    #1/#2 every time and the LLM skipped it anyway". Under (a) a directive no
    longer compels selection with zero numeric support, so the banner's
    MUST-SELECT is better justified than before, NOT worse. But the boost is
    bounded (+1.0 raw x the criterion weight -- +1.5 final at the seed default,
    +3.0 at an owner-raised 3.0 -- a nudge and never a veto -- Scorer Sovereignty
    g-115-2812), so a directive-targeted goal can still rank below a strong
    candidate and still raise the banner. That residual gap is guard-1310's
    to close via the ack / justified-deferral path, exactly as today; this
    change narrows it rather than eliminating it. Re-read guard-1310 before
    raising DIRECTIVE_DEFAULT_WEIGHT -- raising it trades Scorer Sovereignty
    for banner agreement, which is not this goal's call to make.

    A non-numeric `weight:` value now fails LOUD (stderr, naming the directive
    id) instead of silently zeroing. Silent zeroing is the worse failure: the
    tag is PRESENT and LOOKS correct, so the author has no way to learn it did
    nothing. The directive is still admitted at the default weight -- a typo in
    one tag should not silently discard the whole directive.
    """
    if msg.get("type") != "directive":
        return None
    now = now or datetime.now()
    tags = _ensure_list(msg.get("tags"))

    # Expiry -- identical semantics on both paths (unchanged).
    for tag in tags:
        if tag.startswith("expires:"):
            try:
                if now > datetime.fromisoformat(tag[8:]):
                    return None
            except (ValueError, TypeError):
                pass

    # Weight: explicit when parseable, else the default. Never zero-admits.
    weight = DIRECTIVE_DEFAULT_WEIGHT
    weight_explicit = False
    for tag in tags:
        if not tag.startswith("weight:"):
            continue
        try:
            weight = float(tag[7:])
            weight_explicit = True
        except (ValueError, TypeError):
            print(f"[goal-selector] directive {msg.get('id')}: non-numeric "
                  f"weight tag {tag!r} — falling back to default weight "
                  f"{DIRECTIVE_DEFAULT_WEIGHT}", file=sys.stderr)

    # An EXPLICIT `weight:0` is the author saying "this directive should have no
    # effect" -- honour it by dropping the directive from BOTH paths. Found by
    # the  fresh-eyes pass on this very function: without this clause
    # the explicit zero was admitted, scored 0.00, and STILL fired the banner --
    # i.e. it reproduced the exact defect  closed, in the one case the
    # original `if weight == 0.0: continue` had covered by accident. Removing
    # that line fixed the implicit-zero path and silently opened the explicit
    # one. Note the asymmetry with a non-numeric weight, which falls back to the
    # default rather than dropping: `weight:high` is a TYPO (intent unknown, so
    # preserve the directive) while `weight:0` is an INSTRUCTION (intent stated,
    # so obey it).
    if weight_explicit and weight == 0.0:
        return None

    target_goals = [t[7:] for t in tags if t.startswith("target:")]
    target_categories = [t[9:] for t in tags if t.startswith("category:")]
    if not target_goals and not target_categories:
        return None  # No targets = no effect (unchanged on both paths)

    return {
        "id": msg.get("id"),
        "tags": tags,
        "text": str(msg.get("text", "") or ""),
        "target_goals": target_goals,
        "target_categories": target_categories,
        "weight": weight,
        "weight_explicit": weight_explicit,
        # Whether this directive may compel a MUST-SELECT. A NEGATIVE weight is
        # a deprioritisation, so a banner ordering the agent to select it now is
        # self-contradictory -- it stays admitted (scoring still applies the
        # negative bias) but must not compel. Computed HERE, and read as a field
        # by the banner, so the "one predicate" property survives: the banner
        # does not re-derive a weight rule, it consumes one.
        "compels_selection": weight > 0.0,
    }


def load_active_directives():
    """Load active (non-expired) directive messages from the coordination board.

    Returns a list of dicts: [{target_goals: [...], target_categories: [...], weight: float}]
    Admission is delegated to parse_directive_admission -- the SAME predicate
    emit_directive_honor_banner uses, so scoring and the banner cannot diverge.
    """
    directives = []
    now = datetime.now()
    for msg in _coord_rows():
        d = parse_directive_admission(msg, now)
        if d is None:
            continue
        directives.append({
            "target_goals": d["target_goals"],
            "target_categories": d["target_categories"],
            "weight": d["weight"],
        })
    return directives


# Cache directives for the duration of a single selector run.
# Safe without cleanup: each goal-selector.py invocation is a separate process.
_ACTIVE_DIRECTIVES = None


def _get_directives():
    global _ACTIVE_DIRECTIVES
    if _ACTIVE_DIRECTIVES is None:
        _ACTIVE_DIRECTIVES = load_active_directives()
    return _ACTIVE_DIRECTIVES


# --- strategic_focus: the standing user directive () --------------
# world/team-state.yaml `strategic_focus` is set by the USER and acknowledged by
# every agent. Its text is revised over time, so it is not quoted here: read it
# live, and take the boosted set from load_strategic_focus(), never from the
# prose (guard-7207). The directive that motivated this code ranked product
# goals above routine infra sweeps AT SELECTION TIME. Before this code it was
# consumed by exactly two readers — boot/SKILL.md and create-aspiration/SKILL.md
# — and NOT by this file. A directive whose own text names selection time had no
# path into selection, so five agents acknowledged it and the ranking never
# changed.
#
# It rides the EXISTING directive_boost criterion instead of adding a new one:
# that term already means "user / cross-agent priority influence", already
# carries the WEIGHTS["directive_boost"] criterion weight (per deployment), and
# reusing it adds no breakdown key for downstream consumers to break on. Bounded
# bias, never a veto — the scorer still owns the ranking (Scorer Sovereignty,
# ).
#
# Only the aspiration ids in the prose are machine-usable; the rest is rationale
# for humans. Parsing is therefore deliberately narrow (an `asp-NNN` regex), and
# every failure path yields no boost — the selector must never depend on this.
_STRATEGIC_FOCUS_ASP_RE = _focus_scope.ASP_RE
_STRATEGIC_FOCUS = None


def load_strategic_focus():
    """-> {"aspirations": set[str], "weight": float, "scope": {asp: set[tag]}}.

    `scope` holds the lanes the prose names as `asp-NNN[tag:a,b]`: the directive
    covers only those lanes' goals carrying a listed tag (_focus_scope). Every
    membership test below goes through strategic_focus_covers, never through
    `aspirations` alone, or the boost, the floor and the banners would cover
    different goals.

    Reads team-state via the run-scoped cache (no extra I/O — handoff liveness
    already loads it). Missing/malformed strategic_focus, or prose naming no
    aspiration, yields an empty aspiration set = no boost anywhere.

    Prose that EXISTS but names no `asp-NNN` warns on stderr. Silence there
    would be the vacuous-pass shape (`checker-input-assumption-defects` tree
    node): the user writes "asp 335" or renames a lane, the regex matches
    nothing, the boost quietly does nothing, and the directive looks honored
    because no error was raised. A live directive that parses to zero targets
    is always worth one loud line.
    """
    global _STRATEGIC_FOCUS
    if _STRATEGIC_FOCUS is not None:
        return _STRATEGIC_FOCUS
    weight = 1.0
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_config_overlay", Path(__file__).parent / "_config_overlay.py")
        overlay = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(overlay)
        sfb = overlay.merged_config("aspirations.yaml").get(
            "strategic_focus_boost", {})
        if isinstance(sfb, dict) and sfb.get("weight") is not None:
            weight = float(sfb["weight"])
    except Exception:  # noqa: BLE001 — advisory input, keep the default
        pass
    asps = set()
    scope = {}
    try:
        sf = (_load_team_state_cached() or {}).get("strategic_focus")
        if isinstance(sf, dict):
            # `primary` is the directive proper; `secondary` is optional and
            # only present in some deployments.
            text = " ".join(
                str(sf.get(k) or "") for k in ("primary", "secondary")).strip()
            asps, scope = _focus_scope.parse(text)
            if text and not asps:
                print(f"[goal-selector] WARN: strategic_focus is set but names "
                      f"no asp-NNN, so it boosts nothing — check the wording "
                      f"(set_by={sf.get('set_by')!r}): {text[:160]!r}",
                      file=sys.stderr)
    except Exception as e:  # noqa: BLE001 — never block selection on this
        print(f"[goal-selector] WARN: strategic_focus unreadable "
              f"({type(e).__name__}: {e}); directive boost disengaged",
              file=sys.stderr)
    _STRATEGIC_FOCUS = {"aspirations": asps, "weight": weight, "scope": scope}
    return _STRATEGIC_FOCUS


def strategic_focus_covers(asp_id, tags):
    """True when the standing directive covers a goal of `asp_id` carrying `tags`:
    its lane is named and, for a scoped lane, the goal carries a scope tag. A
    loader without a `scope` key (older callers, test pins) covers whole lanes."""
    sf = load_strategic_focus()
    return _focus_scope.covers(asp_id, tags, sf["aspirations"], sf.get("scope"))


def strategic_focus_boost(asp_id, completion_ratio, tags=None):
    """Bounded boost for goals the user's directive covers (strategic_focus_covers).

    Self-retiring: ANY aspiration the directive names stops being boosted once
    its completion_ratio reaches 1.0, without anyone having to edit team-state,
    so a drained lane left in the prose costs nothing. A lane that never drains
    stays boosted for as long as the directive names it.
    """
    if not asp_id:
        return 0.0
    sf = load_strategic_focus()
    if not strategic_focus_covers(asp_id, tags):
        return 0.0
    if completion_ratio is not None and completion_ratio >= 1.0:
        return 0.0  # drained — the directive has satisfied itself here
    return sf["weight"]


def directive_boost_score(goal_id, category):
    """Compute directive boost for a goal based on active directives."""
    boost = 0.0
    for d in _get_directives():
        if goal_id in d["target_goals"]:
            boost += d["weight"]
        elif category in d["target_categories"]:
            boost += d["weight"]
    return boost


# --- directive exclusion classes for lane NOMINEES () --------------
# The directive names which aspirations are boosted; it also names which goals
# INSIDE those lanes do not count as unbuilt product work. Both the banner and
# the floor pick one lane row to put in front of the agent, and neither
# inherited those qualifiers -- load_strategic_focus() returns only
# {"aspirations", "weight"}, so there is nothing upstream to inherit and the
# filter has to exist here.
#
# WHY A SHARED HELPER AND NOT ANOTHER `and not ...` CONJUNCT. The exclusion set
# arrived one class at a time, at two call sites, over three weeks, and each
# increment was applied to whichever site the reporter happened to be looking
# at.  added `not recurring` to BOTH sites correctly; clause (i) and
# the parked class were then reported against the banner alone. A chain of
# conjuncts makes "which classes does this site apply?" a per-site question
# with no single answer -- exactly the shape guard-2128 names (a fix that
# converts SOME call sites of a pattern reads as complete). One function is
# the source of the list; both sites ask it.
#
# THE ASYMMETRY THAT SETS THE MATCHING POLICY. A false EXCLUSION costs a banner
# that stays silent or a floor that does not hoist -- the pre-existing state,
# and the inert banner already reports it. A false INCLUSION steers an agent
# onto work the owner said not to touch, and at the FLOOR site it does so with
# no friction at all: the floor hoists to index 0 and write_scorer_verdict makes
# the claim chokepoint accept it WITHOUT a deviation code. So the title tests
# are ANCHORED prefixes, never substrings (guard-2860: never relax a predicate
# into a pattern), and under-matching is the sanctioned direction.
#
# Returns the REASON so a caller can name it; None means "eligible nominee".
# Never raises -- both call sites promise fail-open, and a malformed row must
# read as eligible rather than crash selection.
_LANE_NOMINEE_HYPOTHESIS_PREFIX = "resolve hypothesis:"
_LANE_NOMINEE_PARKED_PREFIX = "parked"


def lane_nominee_exclusion(s):
    """Reason this lane row is not a directive nominee, or None if it is one.

    (ii) recurring:true -- a FIELD test, the directive's own words: recurring
         lane goals "re-supply continuously from the lane's own cadence and
         neither is unbuilt product work". Nominating one swaps a routine sweep
         for a routine sweep, which the "product outranks sweeps" premise cannot
         discriminate between (g-115-5327).
    (i)  hypothesis-resolution -- a TITLE heuristic, and the directive itself
         records it as carrying "a known under-count (g-115-4855)". Kept anyway:
         under-counting means some hypothesis goals still slip through as
         nominees, which is the safe direction. Measured miss 2026-08-19 (echo):
         the banner nominated g-326-221 'Resolve hypothesis: recency-decay
         defaults rarely flip <scorer> argmax' -- non-recurring, so clause (ii) could
         not catch it.
    parked -- goals the OWNER has explicitly held. Not a directive clause; it is
         a stronger constraint that the directive never anticipated. Measured
         2026-08-24 (alpha): the banner nominated g-363-81, whose title
         begins "PARKED (LOW):" and whose description carries a dated first-person
         owner instruction not to pull it forward, and prescribed
         --deviation meta-tiebreaker to take it. The banner is persuasive by
         construction -- it cites the standing directive, names the goal, and
         pre-authorises the deviation -- so compliance is the path of least
         resistance and a complying agent crosses the owner while believing it is
         honouring them.
    """
    try:
        if s.get("recurring"):
            return "recurring"
        title = (s.get("title") or "").strip().lower()
        if title.startswith(_LANE_NOMINEE_HYPOTHESIS_PREFIX):
            return "hypothesis-resolution"
        if title.startswith(_LANE_NOMINEE_PARKED_PREFIX):
            return "parked"
    except Exception:  # pragma: no cover - fail-open guard
        return None
    return None


def lane_nominee_rank(s):
    """Sort key for choosing AMONG directive nominees: (priority, score).

    WHY PRIORITY LEADS, and why this is an ORDERING and never an exclusion
    (g-115-10092). Both nominee sites below used to take the first row of a
    SCORE-sorted list, and priority is only one of ~20 scoring terms (raw
    1=LOW / 2=MEDIUM / 3=HIGH), so a LOW lane row routinely out-scores MEDIUM
    ones and takes the directive's single slot. Measured across two boxes:
    g-358-86 (LOW, score 14.08) was hoisted to rank 0 on four separate passes
    over MEDIUM lane rows at 13.57 and 12.77, each pass costing a
    claim/read/release cycle to decline a goal that had been deliberately
    downgraded and released in one step precisely so it would not re-arm
    (the g-115-5177 remedy, which works against score-ordered ranking and
    does not survive a floor that never reads priority).

    ORDERING, NOT EXCLUSION, is the load-bearing choice. A `priority <= LOW`
    exclusion was the first candidate and was rejected on measurement: it
    removes rows from contention, and rb-8344 already records lane work
    starving under this directive, so an exclusion can make the floor inert
    for a lane whose only claimable rows are LOW. Ordering changes WHICH
    nominee wins and never WHETHER one does, so it cannot starve anything.

    An ABSENT priority sorts as the MEDIUM default rather than as zero: the
    term lives in `raw` (the scoring breakdown), which is present on 100% of
    production rows but absent on hand-built ones, and defaulting to MEDIUM
    makes every same-priority set fall back to pure score order — the exact
    pre-g-115-10092 behavior. Fail-open like its siblings: never raises.
    """
    try:
        v = (s.get("raw") or {}).get("priority")
        prio = float(v) if v is not None else 2.0
    except Exception:  # pragma: no cover - fail-open guard
        prio = 2.0
    try:
        score = float(s.get("score") or 0.0)
    except (TypeError, ValueError):  # pragma: no cover - fail-open guard
        score = 0.0
    return (prio, score)


def emit_strategic_focus_banner(scored, agent_name, agent_dir=None):
    """Emit a LOUD stderr STRATEGIC-FOCUS banner when a routine sweep outranks the
    standing directive's own lane (g-115-3251).

    The directive is a PAIRWISE claim -- "product goals outrank routine infra
    sweeps at selection time" -- but strategic_focus_boost above is a PER-GOAL
    SCALAR. A scalar cannot express a pairwise preference: it biases the lane
    against EVERYTHING equally. That is why the weight was deliberately NOT
    raised here. Any value large enough to clear a routine sweep (measured
    shortfall 1.29, zeta 2026-07-28) also overrides the verified-defect work
    that aspirations.yaml's own calibration comment excludes -- so the magnitude
    debate is unresolvable AT the scalar, and the pairwise half belongs here.

    A banner, not a veto: Scorer Sovereignty (g-115-2812) keeps the ranking with
    the scorer. Mirrors emit_directive_honor_banner's compaction-proof posture --
    goal-selector.py runs every iteration, so a bash-emitted line cannot be
    summarized away, whereas the meta-strategy heuristic sh-004 that states the
    same rule is LLM-honor-system only (zero code readers) AND had been
    structurally unfireable: it was written 2026-05-22 for STARVED lanes
    (completion_ratio < 0.40) and asp-335 sits at 0.88.

    "Routine infra sweep" keys on `recurring` alone -- the directive's own noun.
    Deliberately NOT a category enum: sh-004's hardcoded framework/product lists
    are precisely what broke it (on live data BOTH its top-pick category test and
    its challenger category test missed). Returns the emitted warnings for tests.
    Fail-open throughout: never raises, never blocks selection.

    CHALLENGED AND UPHELD 2026-08-02 (foxtrot, g-115-4046; laptop-host,
    Linux 6.6.87.2-microsoft-standard-WSL2). The recurring-only test was filed as
    a suspected gap: banner silent while ranks 1-8 were all non-recurring asp-115.
    It is not a gap, for two independently sufficient measured reasons.
    (1) The lane was DRAINED, not outranked. goal-selector returned 552 candidates
    of which exactly ONE was asp-335 (g-335-09); the other 28 non-terminal goals
    were legitimately excluded (hypothesis_gate 16 / deferred 9 / dependency 3, per
    `goal-selector.sh blocked`), and asp-335 stood at 611/673 complete. guard-2110:
    an ordering test against a drained lane restates the directive's exit condition
    and is never a compliance signal.
    (2) That sole lane candidate is ITSELF recurring -- a monitoring cadence. A
    widened predicate would have fired the banner recommending one routine sweep
    over another, and over verified-defect work (5 of ranks 1-7 were verified
    defects), realizing exactly the risk the scalar paragraph above declines to
    take. Even had the top pick been recurring, gap was 0.0 and the `gap <= 0`
    guard below returns [] regardless.
    Do not re-litigate without first re-measuring the lane's ELIGIBLE set from
    goal-selector's own candidate list (guard-2110: never hand-roll that predicate).
    """
    if not agent_name or not scored:
        return []
    try:
        lanes = load_strategic_focus()["aspirations"]
    except Exception as e:  # pragma: no cover - fail-open guard
        print(f"[goal-selector] strategic-focus banner skipped "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return []
    if not lanes:
        return []  # no standing directive, or its prose names no asp-NNN

    # The floor's predicate, not a copy of it (): a hand-kept twin
    # here drifted with it once already.
    mine = [s for s in scored if _strategic_focus_claimable(s, agent_name)]
    if not mine:
        return []
    top = mine[0]
    if not top.get("recurring"):
        return []  # top eligible pick is not a sweep -- directive says nothing
    if strategic_focus_covers(top.get("aspiration_id"), top.get("tags")):
        return []  # the sweep IS lane work -- already honoring the directive
    # The nominee must survive every directive exclusion class --
    # lane_nominee_exclusion is the SOURCE of that list (), shared with
    # apply_strategic_focus_floor so the two can never apply different sets.
    # Clause (ii) (recurring) landed here first as an inline conjunct
    # (); clause (i) and the parked class were reported against this
    # site afterwards, which is what motivated hoisting the list out. Left
    # unfiltered, an agent that complied literally would file a meta-tiebreaker
    # deviation for work the directive excludes -- and, at the floor site, would
    # not even need a deviation code.
    _lane_nominees = [s for s in mine
                      if strategic_focus_covers(s.get("aspiration_id"), s.get("tags"))
                      and not lane_nominee_exclusion(s)]
    # The floor's role gate, not a copy of it (): the goal named here
    # must be the goal the floor would hoist for THIS Body, and a banner that
    # prescribes "--deviation meta-tiebreaker" over a reducer-bound row would
    # steer a worker into the claim the floor no longer offers.
    _lane_nominees, _ = split_reducer_bound(_lane_nominees, agent_dir)
    # Highest PRIORITY first, score breaking ties () -- the same key
    # apply_strategic_focus_floor uses, so the goal this banner tells the agent
    # to prefer is always the goal the floor would actually hoist. Picking the
    # first score-sorted row here while the floor ordered by priority would make
    # the two name DIFFERENT goals, which is the disagreement the shared
    # lane_nominee_exclusion above exists to prevent.
    lane = max(_lane_nominees, key=lane_nominee_rank, default=None)
    if lane is None:
        return []  # every lane candidate is excluded (lane_nominee_exclusion or the role gate)
    try:
        gap = round(float(top.get("score") or 0.0) - float(lane.get("score") or 0.0), 2)
    except (TypeError, ValueError):
        return []  # non-numeric score -- the docstring promises no raise, so honor it
    if gap <= 0:
        return []  # lane already outranks the sweep -- nothing to correct
    warn = (
        f"[goal-selector] ⚠ STRATEGIC-FOCUS: top pick eligible to {agent_name} is a "
        f"ROUTINE SWEEP ({top.get('goal_id')} '{str(top.get('title'))[:48]}', "
        f"recurring, score {top.get('score')}), outranking lane goal "
        f"{lane.get('goal_id')} '{str(lane.get('title'))[:48]}' "
        f"({lane.get('aspiration_id')}, score {lane.get('score')}) by {gap}. The "
        f"standing user directive says product goals OUTRANK routine infra sweeps "
        f"at selection time. Prefer {lane.get('goal_id')} and claim it with "
        f"--deviation meta-tiebreaker, OR state why the sweep genuinely cannot "
        f"wait. This is bias, not veto -- a real blocker still wins (sh-004)."
    )
    print(warn, file=sys.stderr)
    return [warn]


def directive_directed_at(d, agent_name, known_agents, self_env):
    """True when the admitted directive *d* (a parse_directive_admission record)
    is directed at *agent_name*. The one addressee predicate (g-115-2870,
    g-115-4188, g-115-8827): emit_directive_honor_banner and
    directive-scan.py honor (the select skill's honor set) both call it, so the
    banner and the honor set cannot disagree on who a directive binds.
    *known_agents* is the roster for bare-name routing tags; *self_env* is this
    world's ENVIRONMENT_ID (None fails open toward visibility)."""
    tags = d["tags"]
    text = d["text"]
    # : an explicit routing tag takes PRECEDENCE over a loose
    # prose mention. A directive routed to agent X (requires_action_by:X or
    # a bare agent-name tag) but naming agent Y in an exclusionary prose
    # clause ("X please claim; Y cannot do it") must NOT flag Y — the
    # prose-mention fallback fires ONLY when the directive carries no
    # explicit routing tag. Live incident msg-20260721-211141-bravo-5456
    # (routed requires_action_by:alpha, prose "bravo cannot deploy it well")
    # false-flagged bravo on every selection; self-authored directives
    # (author names self in prose) hit the identical trap.
    # : BOTH predicates route through peer_surface's tag rule so
    # the @env-qualified form the cross-deployment convention recommends is
    # seen here. The third clause below is not redundant with the second: a
    # bare QUALIFIED tag (`zeta@ayoai-mind`, no requires_action_by prefix)
    # fails the plain known_agents membership, so without the agent-part
    # check has_routing_tag would stay False and the prose fallback would
    # fire -- re-opening the  false-flag the fallback gate closed.
    has_routing_tag = (
        any(t.startswith("requires_action_by:") for t in tags)
        or any(t in known_agents for t in tags)
        or any(parse_routing_tag(t)[0] in known_agents
               for t in tags if "@" in str(t)))
    # : board-post.sh stamps the AUTHOR's own name into every
    # post's tags, so EVERY directive an agent writes carries its own bare
    # name. The bare-name disjunct therefore matched the AUTHOR, and an
    # agent was compelled to honor directives it wrote FOR SOMEONE ELSE.
    # The severity is INVERTED from an ordinary false positive: this banner
    # forbids a silent skip, so the louder it shouts the more likely a
    # reader complies rather than investigates -- and complying means doing
    # a peer's assigned work. Measured 2026-09-03 on a fleet box,
    # msg-20260903-065244-alpha-5364: tags ['requires_action_by:foxtrot',
    # 'target:', 'action_type:restart-daemon-and-sweep', 'alpha',
    # 'sprint-planning'], text opening '@foxtrot -  needs one leg
    # on YOUR box', banner read "(directed at alpha, UNACKED)".
    #
    # AN EXPLICIT ADDRESSEE IS THE WHOLE ADDRESSEE SET. requires_action_by:
    # is a deliberate routing decision, so the bare-name form must not
    # widen it. With NO such tag the bare form still routes -- that is the
    #  path (test_fires_on_unacked_directive_targeting_scored_goal)
    # and it must not regress; note the prose fallback below is gated on
    # has_routing_tag, which is unchanged, so a directive with an addressee
    # tag still suppresses the fallback for everyone it does not name.
    #
    # The startswith selects the tag KIND, never the agent: the agent
    # comparison stays component-wise inside routing_tag_targets_agent, so
    # guard-2860 ("not a pattern match") still holds. Same idiom as
    # has_routing_tag immediately above.
    addressee_tags = [t for t in tags
                      if str(t).startswith("requires_action_by:")]
    explicitly_directed = any(
        routing_tag_targets_agent(t, agent_name, self_env)
        for t in (addressee_tags or tags))
    directed = explicitly_directed or (
        not has_routing_tag and agent_name.lower() in text.lower())
    return directed


def emit_directive_honor_banner(scored, agent_name, board_path=None):
    """Emit a LOUD stderr DIRECTIVE-HONOR banner (guard-1310, ) for each
    active directive DIRECTED AT agent_name that targets a goal PRESENT in the
    scored candidate list AND that agent_name has NOT yet acked.

    Compaction-proof companion to aspirations-select Phase 2.07's LLM-executed
    DIRECTIVE-HONOR hard rule. That LLM path is skippable after autocompact (the
    exact 2026-07-20 miss: a user directive targeting zeta was lane-skipped 5+
    times over 8h with 0 acks / 0 read-receipts). goal-selector.py runs EVERY
    iteration ("goal-selector.sh MUST run every iteration, no exceptions"), so a
    bash-emitted banner here cannot be summarized away by compaction. Reuses the
    same board parse + expiry/target tag semantics as load_active_directives, but
    keys on the directive id + agent-target (which load_active_directives drops)
    so it can filter "directed at THIS agent" and check ack existence.

    Fire condition mirrors the SKILL.md hard rule exactly ("any target goal-id is
    in ranked_goals"): the target must be an EXECUTABLE candidate (present in
    scored). A blocked / precondition-gated directive target is absent from
    scored and is handled by the justified-deferral path instead -- and that
    ack then suppresses this banner (a plain ack OR a justified-deferral ack both
    reply_to the directive). Returns the list of warnings emitted (for testing);
    the side effect is the stderr banner. Fail-open: any error prints a skip note
    to stderr and returns []; the banner must never block goal selection.
    """
    if not agent_name or not scored:
        return []
    try:
        rows = _coord_rows(board_path)
        if not rows:
            return []
    except Exception as e:  # pragma: no cover - fail-open guard
        print(f"[goal-selector] directive-honor banner skipped "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return []
    # Directive-ids this agent has already replied to (a plain ack OR a
    # justified-deferral ack both reply_to the directive -> honored -> no nag).
    acked = {r.get("reply_to") for r in rows
             if r.get("author") == agent_name and r.get("reply_to")}
    rank_by_id = {s.get("goal_id"): i for i, s in enumerate(scored)}
    now = datetime.now()
    # Roster for bare-agent-name routing-tag detection (). Fetched
    # ONCE per run; fail-open to empty (then only requires_action_by:* tags —
    # which need no roster — count as explicit routing, still fixing the
    # canonical incident).
    try:
        from _agents import get_active_agents
        known_agents = set(get_active_agents())
    except Exception:  # pragma: no cover - fail-open guard
        known_agents = set()
    # _paths.ENVIRONMENT_ID is the canonical world identity (env var, then
    # .env.local) -- do NOT re-derive it here.  first shipped a local
    # _self_env_id(), a duplicate of a constant this module already imports, and
    # it referenced an unimported PROJECT_ROOT that py_compile cannot catch (a
    # NameError, not a syntax error) inside a function whose only guard was
    # `except OSError`.
    # None is a legitimate value and fails OPEN toward visibility -- see
    # peer_surface.routing_tag_targets_agent for why this consumer diverges.
    self_env = ENVIRONMENT_ID
    warnings = []
    for msg in rows:
        # SHARED admission predicate () -- type, expiry, weight and
        # target parsing all come from parse_directive_admission, the same
        # function load_active_directives uses. These two call sites previously
        # decided admission independently and disagreed on the weight clause, so
        # this banner could fire a MUST-SELECT for a directive the scorer had
        # scored at 0.00. They cannot diverge again without changing that one
        # function, which is the point.
        d = parse_directive_admission(msg, now)
        if d is None:
            continue
        if not d["compels_selection"]:
            # Negative weight = a deprioritisation. Scoring still applies it;
            # a MUST-SELECT banner for it would contradict the author. Read as
            # a FIELD, not re-derived here -- see parse_directive_admission.
            continue
        if not directive_directed_at(d, agent_name, known_agents, self_env):
            continue
        did = d["id"]
        if did in acked:
            continue  # already honored (ack or justified-deferral)
        target_goals = d["target_goals"]
        for gid in target_goals:
            if gid not in rank_by_id:
                continue  # blocked/gated -> not an executable candidate
            idx = rank_by_id[gid]
            rank = idx + 1
            score = scored[idx].get("score")
            warnings.append({"directive_id": did, "goal_id": gid, "rank": rank})
            print(
                f"\n[goal-selector] ========== DIRECTIVE-HONOR REQUIRED "
                f"(guard-1310) ==========\n"
                f"[goal-selector]   Directive {did} (directed at {agent_name}, "
                f"UNACKED) targets {gid}\n"
                f"[goal-selector]   -> candidate #{rank}/{len(scored)} "
                f"(score {score}).\n"
                f"[goal-selector]   SELECT it now, OR post a justified-deferral "
                f"ack (--reply-to {did})\n"
                f"[goal-selector]   naming a HARD blocker (infra / capability gap "
                f"-- NOT lane / focus).\n"
                f"[goal-selector]   A silent lane/focus/consolidate skip is "
                f"FORBIDDEN (guard-1310).\n"
                f"[goal-selector] ================================================"
                f"============",
                file=sys.stderr)
    return warnings


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

# compaction_primer_bonus ( unit 2). "A goal likely to finish before the context line is
# crossed" can only be read from fields real goal records carry. Measured 2026-11-26 over the 1,551
# open goals: outcome_class on 9.7% (routine 85, deep 66; all 85 routine rows are recurring) and
# estimated_seconds on 4.7% (median 1,500 s, 25th percentile 300 s). So the term reaches sweeps and
# cadence goals, which are the goals that land a compaction between goals, and nothing else.
PRIMER_ROUTINE_RAW = 1.0
PRIMER_SHORT_RAW = 0.5
PRIMER_SHORT_S = 300


def compaction_primer_raw(goal, primer):
    """Raw value of compaction_primer_bonus for one goal: 1.0 routine, 0.5 short, else 0.0.

    `primer` is the reducer's live flag (load_compaction_primer) or {}; with no flag the term is 0.0
    for every goal. Pure: no I/O and no clock. Never negative and never a filter, so a goal that
    carries neither field scores exactly what it scored before the term existed (rb-10281: the
    throttle and the relief valve must not be driven by one variable, and the flag expires).
    """
    if not primer:
        return 0.0
    if goal.get("outcome_class") == "routine":
        return PRIMER_ROUTINE_RAW
    est = goal.get("estimated_seconds")
    if isinstance(est, (int, float)) and not isinstance(est, bool) and 0 < est <= PRIMER_SHORT_S:
        return PRIMER_SHORT_RAW
    return 0.0


def score_goal(cand, wm, resolved, session_completions, epsilon=0.85, noise_scale=3.0):
    """Score a single goal using the 15-criteria weighted formula."""
    goal, asp, source = cand["goal"], cand["aspiration"], cand.get("source", "world")
    raw = {}

    # 1. priority (HIGH=3, MEDIUM=2, LOW=1)
    raw["priority"] = PRIORITY_MAP.get(
        goal.get("priority", asp.get("priority", "MEDIUM")), 2)

    # 2. deadline_urgency (+3 <=1d, +2 <=3d, +1 <=7d; long-horizon ramp +0.5 <=30d, +0.25 <=90d)
    # Inheritance (): a goal with no own deadline inherits its aspiration's
    # `deadline`, so a fixed external deadline (e.g. the ARC clock, 2026-11-02) creates
    # prioritization pull on every goal under that aspiration -- not only goals that
    # individually carry resolves_by. The long-horizon ramp (0.5 at <=30d, 0.25 at <=90d)
    # gives months-out pull without overriding near-term urgency or priority weight.
    deadline = goal.get("resolves_by") or goal.get("deadline") or asp.get("deadline")
    remaining = days_until(deadline)
    raw["deadline_urgency"] = (
        3 if remaining is not None and remaining <= 1 else
        2 if remaining is not None and remaining <= 3 else
        1 if remaining is not None and remaining <= 7 else
        0.5 if remaining is not None and remaining <= 30 else
        0.25 if remaining is not None and remaining <= 90 else 0)
    # : a stored wait that PASSED with a declared window carries that window's
    # pull for its rest, at HOUR granularity. The day-granular ladder above cannot see it:
    # a 60-minute NOTICE clock is inside one day, so a goal admitted by a place-opening
    # cue scored 0 and its place passed unseen (the  relay; two more lapsed
    # openings measured 2026-12-04, progress_note). Folded into the SAME raw key, not a
    # new WEIGHTS key (guard-760), and capped at the day ladder's own maximum of 3
    # (guard-5601: size a new corrective term against the penalties live on its target
    # population). A lapsed window contributes 0 — it neither expires nor hides the goal.
    raw["deadline_urgency"] = max(
        raw["deadline_urgency"], _deadline_from_passed_wait(goal))
    # : the goal's OWN deadline only, never the aspiration's inherited one
    # ( gives a whole lane a gentle pull; flooring it would lift all of it).
    # Read by apply_deadline_floor through the sparse row key `deadline_floor_days`.
    _own_deadline_days = remaining if (goal.get("resolves_by") or goal.get("deadline")) else None

    # 3. agent_executable (+2 if current agent is eligible)
    participants = _ensure_list(goal.get("participants"), ["agent"])
    raw["agent_executable"] = 2 if _is_agent_eligible(participants, AGENT_NAME) else 0

    # 4. variety_bonus (+1.5 if different aspiration than last touched)
    touched = wm.get("aspiration_touched_last", "")
    raw["variety_bonus"] = 1.5 if asp.get("id") != touched else 0

    # 5. streak_momentum (+0.5 if same aspiration had a goal completed this session)
    # Each entry written by aspirations-state-update Step 3: {"goal_id", "aspiration_id", "recurring", "_item_ts"}
    asp_id = asp.get("id", "")
    raw["streak_momentum"] = (
        0.5 if any(s.get("aspiration_id") == asp_id for s in session_completions) else 0)

    # 6. novelty_bonus (+1.0 if never done before)
    raw["novelty_bonus"] = 1.0 if goal.get("achievedCount", 0) == 0 else 0

    # 7. recurring_urgency (log-scaled: base + log2(1 + overdue_ratio) * scale, capped at urgency_max)
    # Logarithmic scaling preserves differentiation among overdue goals ONLY BELOW the
    # clamp — above it, every goal ties. This sentence claimed "a 72x-overdue goal scores
    # higher than a 4x-overdue one" until 2026-08-11; that was true of the bare log curve
    # and false from the day urgency_max landed, and it is the call-site copy the
    # 2026-07-30 module-docstring correction missed (a docstring fix does not reach its
    # call-site comments — guard-2333). MEASURED at the shipped defaults: the clamp binds
    # at overdue_ratio 2.175 = 3.17x interval, ABOVE the starvation detector's own 2.0x
    # threshold, so this term carries zero ordering information across exactly the
    # population that is starved. Reproduced independently on two boxes: 11 of 12 rows
    # >=2.0x tied at 4.0 spanning 2.12x..97.85x (zeta, 527 candidates, 2026-07-30)
    # and 11 of 41 recurring rows tied at the same ceiling (bravo, 827 candidates,
    # 2026-08-11). Full derivation in the module docstring; owned by  /
    # , and see the  note at 7b for why the cancellation is exact.
    # DO NOT "fix" the tie by raising or removing urgency_max: the cap is load-bearing
    # (see next paragraph) and raising it only relocates the cancellation point — measured,
    # prior tuning passes did not move the tally ( -> ).
    # The bounded response past the clamp is apply_starvation_boost's lift for a row that is
    # also past the exemption bar (); no urgency_max from 6.0 to uncapped moved a
    # row at overdue_ratio 6.1 by more than +1.40 of the 3.05 its own Unblock led it by.
    # urgency_max (, zeta-1477 fix) caps raw at a ceiling so heavily-overdue
    # recurring goals can no longer systematically out-score capped role_affinity
    # (1.5x ceiling × weight 1.0 = 1.5 max contribution) — bounds asymmetry while
    # preserving relative ordering up to the cap point (~3x overdue at default 4.0).
    rec = 0
    overdue_ratio = 0.0  # hoisted (FW-1): exposed in the result dict so the
                         # post-scoring substantive-demotion exemption can read it.
    interval = 0.0       # hoisted (): same reason, one field further. The
                         # exemption needs the INTERVAL as well as the ratio, because
                         # a pure ratio test carries no absolute-time bound — see
                         # apply_substantive_demotion for why that starves monitors.
    if goal.get("recurring"):
        interval = get_interval_hours(goal)
        #  (cross-machine clock-skew fix): capture the RAW lastAchievedAt
        # field separately from the computed elapsed. hours_since() returns None for
        # BOTH an ABSENT lastAchievedAt AND a PRESENT-but-FUTURE one (an off-machine
        # ahead-clock stamps lastAchievedAt in this box's future; the hours<0 clamp
        # in hours_since() turns that into None). never_fired MUST key on the FIELD's
        # absence (la_raw is None), NOT on la being None — otherwise a just-achieved
        # goal whose stamp reads as future is misclassified as never-fired-since-
        # creation and the  fallback below inflates it to urgency_max (probe:
        # rec=4.0 for a not-due goal vs the correct 0). Keying on la_raw lets a
        # future-stamp fall through to the not-due path (la stays None → the
        # `la is not None and la >= interval` guard is False → rec stays 0), while a
        # genuinely-absent field still triggers the  never-fired escalation.
        la_raw = goal.get("lastAchievedAt")
        la = hours_since(la_raw)
        # NEVER-FIRED FALLBACK (): a recurring goal with no lastAchievedAt
        # has never fired. Deriving overdue_ratio from lastAchievedAt alone pins
        # such a goal at urgency_base forever — a 41-day-old 24h-interval goal
        # (the tree-decompose-drain  case: 0 fires since 2026-05-12)
        # scored identically to one that fired moments ago, so the class-level
        # recurring_saturation penalty (7b below) buried it under pickable rank
        # indefinitely and its function silently never ran. The "truly overdue
        # recurring goals overcome saturation via high recurring_urgency" design
        # is defeated for never-fired goals because they cannot accrue urgency
        # off a null baseline. Treat "never fired" as "overdue since
        # created_at + interval" so the most-neglected recurring goal earns the
        # urgency the escalator intends. Mirrors the created-age precedent at the
        # reallocation filter (hours_since(goal.get("created")…)). created_at is
        # the live field name (goal-schemas.md); `created` is the legacy alias.
        never_fired = la_raw is None  # : FIELD absence, not `la is None`
        if never_fired:
            la = hours_since(goal.get("created_at") or goal.get("created"))
        if never_fired or (la is not None and la >= interval and interval > 0):
            if la is not None and interval > 0:
                overdue_ratio = max((la - interval) / interval, 0.0)
            rec = RECURRING_CONFIG["urgency_base"] + math.log2(1 + overdue_ratio) * RECURRING_CONFIG["urgency_log_scale"]
            rec = min(rec, RECURRING_CONFIG["urgency_max"])
    raw["recurring_urgency"] = rec

    # 7b. recurring_saturation (penalty when recurring goals dominate recent selections)
    # Uses goals_completed_this_session from working memory. Each entry has an optional
    # "recurring" flag (defaults to False for backward compat with older entries).
    # Truly overdue recurring goals overcome this via high recurring_urgency.
    rec_sat = 0.0
    if goal.get("recurring") and session_completions:
        window = int(RECURRING_CONFIG["saturation_window"])
        recent = session_completions[-window:]
        recurring_count = sum(1 for s in recent if s.get("recurring", False))
        ratio = recurring_count / len(recent)
        rec_sat = -(ratio * RECURRING_CONFIG["saturation_max_penalty"])
        # INDIVIDUAL-STARVATION RELIEF (). The comment on 7b claims
        # "truly overdue recurring goals overcome this via high recurring_urgency."
        # That is arithmetically impossible at the shipped defaults, and the
        # cancellation is exact: urgency_max and saturation_max_penalty are BOTH
        # 4.0 and carry the SAME 0.8 weight, so at full class saturation the
        # largest urgency a goal can earn (+3.20) is cancelled to the decimal by
        # the largest penalty it can pay (-3.20) — a net of 0.00 no matter how
        # overdue it is. Measured live 2026-07-30 (a fleet box): every capped row in the
        # starved population showed exactly +3.20 - 2.40 = +0.80 at saturation
        # 0.75. Raising urgency_max cannot fix this; it just relocates the
        # cancellation point, which is why prior tuning passes did not move the
        # tally (14 -> 25 over the day,  -> ).
        #
        # The category error is that this is a CLASS penalty aimed at recurring
        # goals CROWDING OUT substantive work. A goal that has not fired in 20
        # days is not crowding anything — it is what got crowded out. So scale
        # the penalty down by the goal's OWN staleness, using the exemption bar
        # FW-1 already applies to the very same population (shared predicate, so
        # the two mechanisms cannot drift): before this, FW-1 exempted a 20x-
        # overdue production health probe from demotion while this penalty went
        # on charging it in full.
        rec_sat *= (1.0 - overdue_exemption_level(
            overdue_ratio, interval, RECURRING_CONFIG))
    raw["recurring_saturation"] = rec_sat

    # 7c. per_goal_saturation (penalty when the SAME goal_id fires rapidly)
    # Tranche B 2026-04-20 (rb-390). Addresses the " fired 4× in 2 min"
    # failure mode the recurring.saturation_* block above cannot see — that one
    # measures the CLASS ratio (any recurring goal in window), not the specific
    # goal_id. This criterion suppresses rapid re-selection of the exact same
    # goal by counting matches in the recent completions window and applying
    # a flat penalty once the threshold is reached. Count-based rather than
    # wall-clock because session_completions entries carry no timestamp; in
    # practice 4 back-to-back fires == 4 consecutive window entries regardless
    # of elapsed seconds, which is exactly the signal we want.
    pgs = 0.0
    if session_completions:
        window = int(PER_GOAL_SATURATION_CONFIG["window_size"])
        threshold = int(PER_GOAL_SATURATION_CONFIG["consecutive_threshold"])
        recent = session_completions[-window:]
        same_id = sum(1 for s in recent if s.get("goal_id") == goal.get("id"))
        if same_id >= threshold:
            pgs = float(PER_GOAL_SATURATION_CONFIG["suppress_penalty"])
    raw["per_goal_saturation"] = pgs

    # 7d. user_signal_boost (Path B: snapshot-level silent_48h detection only)
    # Path A (per-goal user_signal_kind/user_thread_id) retired 2026-04-24
    # after : fields stayed 0/798 for 6+ days — writer never landed.
    # Re-audit on 2026-05-07 will confirm Path B still contributes. To revert:
    # restore signal_kind/thread_id reads AND ship a scanner that populates
    # them in the same change — reader-without-writer is the failure mode
    # this retire removed. See bravo/reports/-user-signal-boost-decision.md.
    usb_total = 0.0
    if USER_SIGNAL_SNAPSHOT:
        sources = USER_SIGNAL_SNAPSHOT.get("sources", {}) or {}
        goal_id = goal.get("id")
        pq = sources.get("pending_questions", {}) or {}
        silent_ids = pq.get("silent_48h_goal_ids", []) or []
        if goal_id and isinstance(silent_ids, list) and goal_id in silent_ids:
            usb_total += float(USER_SIGNAL_BOOST_CONFIG["silence_48h_boost"])
    raw["user_signal_boost"] = usb_total

    # 7e. class_balance_bonus (pull under-represented work_class up)
    # Tranche C 2026-04-20 (rb-390). Computes the last-N distribution of
    # work_class among session completions; if this goal's class is below
    # its configured target fraction, boost proportionally (capped by
    # max_boost); if above, penalize (capped by max_penalty). Goals with
    # no work_class tag default to "unclassified" and are excluded from
    # both the distribution and the bonus computation.
    # Fail-open: empty distribution, no targets, missing work_class,
    # or disabled config → 0.0.
    cbb = 0.0
    targets = CLASS_BALANCE_CONFIG["targets"] or {}
    goal_class = goal.get("work_class")
    if (
        targets
        and goal_class
        and goal_class != "unclassified"
        and goal_class in targets
        and session_completions
    ):
        window = int(CLASS_BALANCE_CONFIG["window_size"])
        recent = session_completions[-window:]
        # work_class in session_completions entries is optional; missing →
        # excluded from the denominator so classes that aren't being tracked
        # don't dilute the fractions.
        classed = [s.get("work_class") for s in recent if s.get("work_class")]
        if classed:
            count = sum(1 for c in classed if c == goal_class)
            observed_fraction = count / len(classed)
            target_fraction = float(targets.get(goal_class, 0.0))
            # deficit > 0 = under-represented; < 0 = over-represented
            deficit = target_fraction - observed_fraction
            max_boost = float(CLASS_BALANCE_CONFIG["max_boost"])
            max_penalty = float(CLASS_BALANCE_CONFIG["max_penalty"])
            # Linear proportional to deficit, clamped to [max_penalty, max_boost].
            # Deficit range is [-1, +1]; scale = cap at boundary.
            if deficit >= 0:
                cbb = min(max_boost, deficit * max_boost * 2)  # ×2 so deficit=0.5 saturates
            else:
                cbb = max(max_penalty, deficit * abs(max_penalty) * 2)
    raw["class_balance_bonus"] = cbb

    # 7f. role_affinity (per-agent work_class preference)
    # Magic Wand 4 (bravo session-61, 2026-05-07): encodes the agent's role
    # into scoring so PM-shaped goals naturally rank higher for PM agents
    # (bravo) and code-shaped goals naturally rank higher for code agents
    # (alpha). Replaces reliance on per-iteration LLM metacognition to
    # enforce role. Stacks additively with handoff_bonus — a bravo-created
    # goal with handoff_to=alpha gets BOTH bonuses on alpha's selector,
    # reinforcing routing intent. Backward compat: missing AGENT_NAME,
    # missing multipliers config, or missing/unclassified work_class all
    # resolve to multiplier 0.0 → zero contribution → identical to today.
    # Decision rule lives in compute_role_affinity (top-level, testable).
    raw["role_affinity"] = compute_role_affinity(
        AGENT_NAME, goal_class, AGENT_ROLE_MULTIPLIERS
    )

    # 8. reward_history (+1.0 if previous goals in this aspiration had high success)
    # Census-augmented (B9-deep): evicted completed goals still count toward the
    # reward signal, so an aspiration whose done goals were archived is not
    # mistaken for one that never succeeded.
    _, completed = effective_counts(asp, exclude_statuses=ABANDONED_STATUSES)
    raw["reward_history"] = 1.0 if completed > 0 else 0

    # 8b. completion_pressure (nonlinear boost for near-complete aspirations)
    # Quadratic: negligible for early aspirations, dominant for near-complete ones
    #   1/15 = 0.01, 7/15 = 0.54, 10/15 = 1.11, 14/15 = 2.18
    # "active" = status not in ABANDONED_STATUSES (recurring kept). effective_counts
    # folds archived completed back in so eviction leaves the ratio byte-identical.
    total_goals, done_goals = effective_counts(
        asp, exclude_statuses=ABANDONED_STATUSES)
    completion_ratio = done_goals / total_goals if total_goals > 0 else 0
    # Completability factor (; zeta rb-2384 / exp-). Bare
    # completion_ratio² radiated near-max pressure FOREVER from never-completable
    # aspirations — recurring catch-alls (: recurring goals refill `total`
    # indefinitely so the ratio is pinned ~0.96) and blocked tails (:
    # gap-to-1.0 all blocked) — structurally starving achievable product lanes
    # ( Vinheim, 8-day stall). `completability` = the share of the remaining
    # gap that is genuine achievable terminal progress (pending/in-progress AND
    # non-recurring; blocked + recurring goals never close the gap). Folding it
    # into the ratio BEFORE squaring keeps the existing quadratic shape:
    # completion_pressure becomes (achievable_completion_ratio)². A genuine all-
    # pending tail (completability == 1.0) is BYTE-IDENTICAL to the prior formula;
    # only recurring/blocked-dominated aspirations are discounted (by the square of
    # their unachievable share). This is a completability FACTOR, NOT a denominator
    # swap (done/achievable_total RAISES the blocked-tail ratio — wrong direction,
    # rb-2384). Live goals are never evicted (eviction removes only NON-RECURRING
    # TERMINAL goals, _goal_census.py) so the completable count is complete.
    # Due hygiene is unaffected: it rides recurring_urgency + cadence-gating.
    _remaining = total_goals - done_goals
    if _remaining > 0:
        _completable = sum(
            1 for _g in (asp.get("goals") or [])
            if _g.get("status") in ("pending", "in-progress")
            and not _g.get("recurring"))
        # A PARKED goal (status candidate: filed, not yet admitted by grooming) is not
        # UNACHIEVABLE remaining work. Goal-intake I7 and section 11 keep it in total_goals, so
        # it still lowers the ratio above and still blocks every exit condition. This factor
        # discounts remaining work that cannot close the gap (recurring, blocked), and the
        # candidate tier postdates it: counted here, a pile squared its own dilution (an
        # aspiration 88% done with 9 pending goals and 67 candidates read 0.026 against 1.29,
        # measured 2026-11-29), so the pull toward finishing vanished where grooming parks the
        # most. A parked goal leaves the remainder this share is taken of.
        _parked = sum(1 for _g in (asp.get("goals") or []) if _g.get("status") == "candidate")
        _committed = _remaining - _parked
        _completability = min(1.0, _completable / _committed) if _committed > 0 else 0.0
    else:
        _completability = 1.0
    raw["completion_pressure"] = ((completion_ratio * _completability) ** 2) * 2.5

    # 8c. tail_bonus (surface frontier goals as an aspiration nears completion)
    # Zero below 50% completion. As the tail shrinks, each remaining goal gets
    # a larger share of the pull — final straggler in 14/15 scores ~1.30 raw
    # under the 0.50 threshold. Natural ceiling is ~1.50 (asymptote at
    # remaining=1, ratio→1); do not add a cap, it would mask deliberate future
    # tuning of the 3.0 factor. Threshold lowered from 0.70 to 0.50 to extend
    # consolidation pressure into the mid-tail range (50-70% aspirations).
    if completion_ratio >= 0.50 and total_goals > done_goals:
        remaining = total_goals - done_goals  # guaranteed >= 1 by the guard above
        raw["tail_bonus"] = (completion_ratio - 0.50) / remaining * 3.0
    else:
        raw["tail_bonus"] = 0.0

    # 8d. depth_bonus (reward continuing in same aspiration — counterbalances variety_bonus)
    raw["depth_bonus"] = 1.0 if asp.get("id") == touched else 0

    # 8e. cross_aspiration_support (LifingPolls plan item 2 — 2026-05-08).
    # When a goal declares supports: [asp-id, ...], it advances the named
    # aspirations in addition to its own parent. Boost = sum of supported
    # aspirations' completion_pressure × per_support_weight, capped at +2.0.
    # Soft attribution only — completion still ticks one parent.
    supports = goal.get("supports") or []
    if isinstance(supports, list) and supports:
        per_weight = 0.3
        cap = 2.0
        bonus = 0.0
        for sup_id in supports:
            sup_ratio = _ASP_COMPLETION_RATIOS.get(sup_id, 0.0)
            # Mirror completion_pressure shape: quadratic × 2.5 weight.
            bonus += (sup_ratio ** 2) * 2.5 * per_weight
        raw["cross_aspiration_support"] = round(min(bonus, cap), 3)
    else:
        raw["cross_aspiration_support"] = 0.0

    # 9. evidence_backing (resolved hypothesis support score)
    raw["evidence_backing"] = evidence_score(asp, resolved)

    # 10. deferred_readiness (+1.5 when a deferred goal becomes due)
    dr = 0
    deferred = goal.get("deferred_until")
    if deferred:
        try:
            dt = datetime.fromisoformat(str(deferred))
            if datetime.now() >= dt:
                dr = 1.5
        except (ValueError, TypeError):
            pass
    raw["deferred_readiness"] = dr

    # 11. context_coherence — same-category bonus. Context-pressure agnostic:
    # reusing already-primed category knowledge is always cheaper, regardless
    # of zone. Do not re-introduce zone modulation without profiling evidence.
    # Two goals nobody labelled share no subject, so "uncategorized" earns nothing.
    last_cat = wm.get("last_goal_category", "")
    category = _resolve_category(goal, asp)
    raw["context_coherence"] = 2.0 if category == last_cat and category != "uncategorized" else 0

    # 12. skill_affinity (quality-weighted skill preference)
    # Reads meta/skill-quality.yaml for aggregate quality of the goal's linked skill.
    # High-quality skills get a boost; low-quality skills get a penalty.
    # Goals with no skill or unevaluated skills get neutral 0.
    skill = goal.get("skill", "")
    skill_name = skill.strip("/").split()[0] if skill else ""
    skill_quality_data = _load_skill_quality_cached()
    sq_skills = skill_quality_data.get("skills", {})
    sq_entry = sq_skills.get(skill_name, {})
    sq_aggregate = sq_entry.get("aggregate", {})
    sq_overall = sq_aggregate.get("overall", 0.5)  # default neutral
    raw["skill_affinity"] = (sq_overall - 0.5) * 2  # maps [0,1] to [-1, +1]

    # 13b. directive_boost (cross-agent priority influence from board directives
    # PLUS the standing user directive in team-state strategic_focus, ).
    # Both are "someone with authority said this matters more"; they share the
    # criterion and its 1.5 weight rather than splitting into two knobs.
    # The strategic-focus addend is bound to a NAMED local, not left inline, because
    # 13b-i below keys on IT and not on the composite. guard-2412: a composite
    # criterion hides its addends from the breakdown, so `raw["directive_boost"] > 0`
    # cannot tell a standing user directive apart from a board directive — and only
    # the former carries the precedence claim that justifies waiving a sibling term.
    _sf_boost = strategic_focus_boost(asp.get("id", ""), completion_ratio, goal.get("tags"))
    _dir_boost = directive_boost_score(goal.get("id", ""), category)
    raw["directive_boost"] = _dir_boost + _sf_boost
    # NOTHING MAY SIT BETWEEN THOSE TWO HELPER CALLS AND THIS ASSIGNMENT.
    # test_score_goal_adds_the_boost_into_directive_boost anchors on the FIRST
    # `raw["directive_boost"]` in the file -- which is the guard-2412 comment above,
    # not this line -- and requires both helper calls inside a 400-char window from
    # it. A comment block between them pushes directive_boost_score() out of range
    # and reds a structural pin that has nothing to do with the edit (measured
    # ). Rationale for the _dir_boost local lives at 13b-iii, below.

    # 13b-i. FLOOR class_balance_bonus AT ZERO INSIDE A LIVE strategic_focus LANE
    # (). The balancer may still BOOST a directive lane; it may never
    # PENALIZE one.
    #
    # MEASURED (foxtrot, laptop-host / WSL2, 2026-07-30T01:39, 413 candidates):
    # every directive-aligned term favored the product goal (+1.500 directive_boost,
    # +0.500 role_affinity, +0.450 variety_bonus, +0.240 completion_pressure) and one
    # session-local term erased all of them — class_balance_bonus +0.640 on the
    # framework goal vs -1.600 on the product goal, a -2.240 delta that flipped a
    # +1.470 product win into a -0.770 loss. The asymmetry is structural, not an
    # unlucky draw: class_balance_bonus spans raw [-2.0, +2.0] at weight 0.8 = a
    # weighted swing of 3.2, while strategic_focus's entire authority is raw 1.0 at
    # weight 1.5 = +1.5. A term with 2.1x the swing of the directive it is supposed
    # to yield to will outvote it whenever the session is lane-heavy — which is
    # exactly the state OBEYING the directive produces. Obedience fed the term that
    # punished it.
    #
    # THOSE ARE THE CONFIGURED CAPS, AND ONLY THE PENALTY END IS REACHABLE — which
    # makes this clamp SUFFICIENT rather than merely a mitigation. Do not size a
    # future change off the 3.2 figure (fresh-eyes on this very commit, 8d1caf91,
    # first concluded the clamp was insufficient by doing exactly that). Measured
    # 2026-08-11 (bravo) against the live targets product 0.40 / framework
    # 0.30 / hygiene 0.15 / research 0.15: cbb = min(max_boost, deficit*max_boost*2)
    # with deficit = target - observed, so on the BOOST side observed >= 0 bounds
    # deficit <= target, and the x2 saturation needs deficit >= 0.5 — which NO
    # configured target reaches. On the PENALTY side observed <= 1 lets deficit reach
    # -(1-target) >= 0.6, which saturates for every class. Reachable weighted extremes:
    #   framework +0.960 / -1.600   hygiene  +0.480 / -1.600
    #   product   +1.280 / -1.600   research +0.480 / -1.600
    # So the worst a NON-product competitor can gain from this term is +0.960, which
    # cannot outvote the directive's +1.5 alone. The term could only ever ATTACK the
    # lane, never defend it hard enough to matter — that asymmetry IS the mechanism,
    # and flooring the penalty is therefore the whole fix, not half of it. Widening
    # the clamp to also floor a competitor's positive bonus would be unnecessary.
    #
    # WHY NOT A WEIGHT CHANGE (the goal's check (b), and the lever to reach for
    # first). Neither weight is the lever. Raising strategic_focus's is already
    # refused, with reasons, by emit_strategic_focus_banner above: the directive is a
    # PAIRWISE claim and the boost is a PER-GOAL SCALAR, so any value large enough to
    # clear a routine sweep also overrides the verified-defect work aspirations.yaml's
    # calibration comment deliberately excludes. Lowering class_balance_bonus's 0.8
    # trades away work-mix balance EVERYWHERE, including the majority of sessions
    # where no directive is active — paying globally to fix a scoped interaction.
    # What is actually wrong is neither magnitude but the ORDERING: two terms with no
    # declared precedence. So bound the interaction where it occurs and leave both
    # weights alone. Same shape as apply_substantive_demotion (FW-1) — a targeted
    # bound expressing a precedence the weighted sum cannot.
    #
    # SELF-RETIRING FOR FREE, which is why the predicate is the function and not a
    # re-derived "is the lane live" test. strategic_focus_boost already returns 0.0
    # when the directive names no such aspiration, when the prose parses to nothing,
    # and when the lane has DRAINED (completion_ratio >= 1.0). Keying on its return
    # inherits all three: no second copy to drift, and stale prose costs nothing here
    # for the same reason it costs nothing there.
    #
    # Fleet-vantage re-measured 2026-08-11T13:32 (bravo, one instant, per the
    # directive's own exit rule):  executable excluding recurring + hypothesis
    # goals reads alpha 0, bravo 0, echo 0, foxtrot 2, zeta 1. Not every agent reads
    # zero, so the directive is LIVE and this clamp has a live subject. It is NOT
    # conditioned on that measurement — the predicate above re-derives liveness on
    # every call.
    # The waived amount is recorded because a silently-zeroed term is the same
    # invisibility this goal exists to fix — a reader must be able to see the
    # waiver fired and what it cost. It rides OUT as a top-level candidate field
    # (see `class_balance_penalty_waived` in the return dict), NOT as a raw key:
    # KNOWN_CRITERIA is a manifest of things that GET WEIGHTS, and
    # test_goal_selector_weights_contract asserts raw-keys == manifest. Putting
    # telemetry in `raw` would force a manifest entry, which would in turn tell
    # load_weights that a weight named class_balance_penalty_waived is legitimate
    # — and a deployment adding one would silently start scoring telemetry. The
    # passthrough precedent is `created_at` in the same return dict.
    _cb_penalty_waived = None
    if _sf_boost > 0 and raw.get("class_balance_bonus", 0.0) < 0:
        _cb_penalty_waived = raw["class_balance_bonus"]
        raw["class_balance_bonus"] = 0.0

    # 13b-ii. ALSO FLOOR THE BONUS ON GOALS OUTSIDE A LIVE LANE ().
    # The block above says "the balancer may still BOOST a directive lane; it may
    # never PENALIZE one" — but the balancer decides the ORDERING either way: a
    # bonus on the lane's COMPETITOR moves the comparison exactly as far as a
    # penalty on the lane. 13b-i's own sufficiency argument ("the worst a
    # non-product competitor can gain is +0.960, which cannot outvote the
    # directive's +1.5 ALONE") evaluated the pair in isolation; the composed
    # total also carries role_affinity, which legitimately OPPOSES the directive
    # for some agents. Measured (zeta on a fleet box 2026-08-12; reproduced on another box
    # 2026-08-13 via MIND_AGENT=zeta): framework cbb +1.0×0.8 = 0.800 plus
    # role_affinity delta 0.700 consumed the directive's 1.500 EXACTLY —
    # 9.32 == 9.32, a tie, so the standing user directive decided nothing and
    # the pick fell to tiebreak. Same mechanism as 13b-i, opposite sign:
    # obeying the product directive makes framework under-represented, which
    # feeds the bonus that outranks the directive.
    #
    # SELF-RETIREMENT IS ASYMMETRIC HERE, stated rather than hidden: 13b-i keys
    # on _sf_boost, inheriting all three retiring conditions (no directive /
    # unparseable prose / lane drained) because it fires while scoring a LANE
    # goal, whose own completion_ratio is in scope. This block fires while
    # scoring a NON-lane goal, where the named lane's ratio is NOT in scope —
    # so it inherits only the prose conditions (load_strategic_focus returns an
    # empty aspiration set for absent/unparseable prose) and NOT the drain
    # condition. Cost while drained-but-uncleared prose stands: non-lane goals
    # forgo a positive cbb (reachable weighted max +1.28), a work-mix
    # misallocation bounded by the fleet-vantage directive-hygiene cadence that
    # clears stale prose. Accepted: a stale-prose window costing bounded
    # rebalancing beats a live directive that cannot open a margin.
    _cb_bonus_waived = None
    if _cb_penalty_waived is None and _sf_boost == 0.0 \
            and raw.get("class_balance_bonus", 0.0) > 0:
        _sf = load_strategic_focus()
        if _sf["aspirations"] and _sf["weight"] > 0:
            _cb_bonus_waived = raw["class_balance_bonus"]
            raw["class_balance_bonus"] = 0.0

    # 13b-iii. WAIVE per_goal_saturation WHEN THE REPEAT WAS EXPLICITLY ASKED FOR
    # (). per_goal_saturation exists to suppress a goal firing again
    # that NOBODY ASKED to fire again -- the " fired 4x in 2 min" failure
    # mode rb-390 was filed over. A live pull_signal is a producer saying the
    # thing this goal exists to consume has JUST ARRIVED; a directive naming this
    # goal is a person or partner saying it matters now. Either one is direct
    # evidence that the repeat is WANTED, which is precisely the condition the
    # penalty assumes to be absent.
    #
    # THE TWO TERMS WERE SIZED INDEPENDENTLY AND CANCEL EXACTLY. pull_boost is
    # +4.0 (sized against exploration-noise width, deliberately kept below the 4.5 a
    # 3.0-raw directive adds at the seed weight) and per_goal_saturation is raw -5.0 x
    # weight 0.8 =
    # -4.0. Neither config block references the other. Measured 2026-08-30 on the
    # live store:  -- pull_boost own HARDCODED carrier_consumer_goal --
    # scored 11.25 at RANK 370 of 1392 WITH the boost fully applied, because it
    # had just fired. Without the boost it scores 7.25; with it, 11.25.
    #
    # ANTI-CORRELATED BY CONSTRUCTION, which is what makes this pathological
    # rather than unlucky: the consumer is a RECURRING drain goal, so it is
    # saturated precisely when it has just run -- and the pull signal exists to
    # make it run AGAIN the moment a fresh carrier ref lands. The signal is
    # strongest exactly when the penalty is at full strength.
    #
    # WHY THE DIRECTIVE HALF IS PART OF THIS CHANGE: it makes the ordering
    # invariant WEIGHT-INDEPENDENT. Stated precisely, because the obvious version
    # of this claim is false and was measured false before shipping.
    #
    # At the weight this box actually runs (WEIGHTS["directive_boost"] = 3.0, so a
    # 3.0 raw directive contributes 9.0) a pull-ONLY waiver also preserves the
    # ordering: measured 2026-08-30, saturated directive 19.18 vs saturated
    # pull-waived 18.18. So the directive half is NOT required at 3.0, and saying
    # otherwise would be a rationale that does not survive its own test.
    #
    # It IS required at 1.5 -- the framework SEED default (core/config/meta.yaml
    # initial_state), which every new deployment starts at and which this box ran
    # until its owner raised the weight (mc-946/mc-964, now protected as an
    # owner_mandated_fields entry), with aspirations.yaml pointing at
    # meta/goal-selection-strategy.yaml as the source. At 1.5 a 3.0 raw directive
    # contributes 4.5, so under saturation it nets 4.5 - 4.0 = +0.5 against a
    # pull-waived +4.0, and a machine-set pull outranks a fresh USER directive --
    # exactly what pull_boost's 4.0 ceiling exists to prevent. The framework
    # promotes to other deployments, whose weight file is theirs, so pinning the
    # invariant to one box's weight is not a property worth having when the
    # alternative costs a measured zero (blast radius on the live store this day:
    # 0 of 1388 candidates carry per_goal_saturation at all).
    #
    # WORTH KNOWING WHILE READING THE CONFIG COMMENTS: they set pull_boost against the
    # 4.5 one 3.0-raw directive adds at the seed weight. pull_boost is a flat add to
    # the FINAL score, while that 4.5 moves with WEIGHTS["directive_boost"], and
    # directive_boost has no ceiling at all (an unclamped sum, ). The
    # comparison is a reference point and not a bound; the real margin is whatever the
    # weight and the stacked directives make it.
    #
    # NOTE the pre-existing test of the invariant asserts only
    # load_pull_boost_config()["boost"] <= 4.5 -- a CONFIG VALUE -- so it cannot
    # see an inversion introduced by a sibling term at all. A test that measures
    # the ordering END-TO-END under saturation, at BOTH weights, ships with this
    # change.
    #
    # KEYED ON _dir_boost, NOT raw["directive_boost"]: the composite folds in
    # _sf_boost, and waiving lane-wide is a far broader change than this needs
    # (13b-i applies the same discipline in the opposite direction).
    #
    # Telemetry rides OUT as a top-level candidate field, exactly like
    # class_balance_penalty_waived above and for the same KNOWN_CRITERIA reason:
    # a silently-zeroed term is the invisibility this goal exists to remove.
    _pgs_waived = None
    if raw.get("per_goal_saturation", 0.0) < 0 and (
            _dir_boost > 0
            or pull_signal_live_age_hours(
                goal.get("pull_signal"), PULL_CONFIG) is not None):
        _pgs_waived = raw["per_goal_saturation"]
        raw["per_goal_saturation"] = 0.0

    # 13c. handoff_bonus (cross-agent handoff routing).
    # A planning/reviewer agent files implementer-targeted goals via
    # handoff_to="<target-agent>". The target's selector applies a positive
    # bonus; the sender's selector applies a penalty so those goals don't
    # loop back. Aging boost fires after warn_hours so stale handoffs
    # surface naturally.
    # NOTE: handoff_to is a ROUTING hint, not a visibility gate. Participants
    # still controls who CAN see the goal (see goal-schemas.md). raw value IS
    # the bonus (WEIGHTS["handoff_bonus"] = 1.0 — no scaling).
    raw["handoff_bonus"] = 0.0
    ht = goal.get("handoff_to")
    if ht:
        if ht == AGENT_NAME:
            raw["handoff_bonus"] = HANDOFF_CONFIG["handoff_bonus"]
            ch = goal.get("handoff_created_at")
            age = hours_since(ch) if ch else None
            if age is not None and age > HANDOFF_CONFIG["warn_hours"]:
                # Escalating bonus: +0.10 per 48h of age, capped at 2x (0.20 total addition)
                raw["handoff_bonus"] += min(age / 48, 2.0) * 0.10
        else:
            # Other agent's handoff — partner-liveness-gated penalty.
            # Heavy (handoff_sender_penalty, default -2.5) when the routed
            # partner is demonstrably alive. Decays linearly to 0 over
            # sender_decay_hours (default 4h) of measured PARTNER SILENCE —
            # NOT of elapsed wall-clock handoff age.
            #
            # Why the decay clock is silence, not handoff-age: a 3-day-old
            # handoff where bravo is still actively running means bravo is
            # working on it. The old pure-age decay let alpha take back
            # bravo's fresh work after 72h just because time passed. This
            # rebase makes the penalty derivable from observable state —
            # rb-324 (brittle tuned weight → derivable state, 2026-04-19).
            #
            # History: see rb-284 +  for why fresh penalty had to
            # be ≤-2.5 in the first place (lower values let priority +
            # recurring_urgency still rank other-agent handoffs #1).
            base = HANDOFF_CONFIG["handoff_sender_penalty"]
            decay_h = HANDOFF_CONFIG["sender_decay_hours"]
            active_floor_min = HANDOFF_CONFIG["partner_active_threshold_min"]

            team = _load_team_state_cached()
            partner_status = (team.get("agent_status") or {}).get(ht) or {}
            silence_h = hours_since(partner_status.get("last_active"))
            handoff_age_h = hours_since(goal.get("handoff_created_at"))

            # FAIL-OPEN on missing inputs: the sender penalty is a behavioral
            # control that requires BOTH partner silence AND handoff age to
            # compute. If either input is missing/corrupt, we can't derive
            # the decision from observable state — so the control does not
            # engage (penalty = 0). No fake-protection, no protective guess.
            # The active-partner branch below is NOT a fallback — it is the
            # feature working correctly when both inputs are valid.
            if silence_h is None or silence_h < 0 or handoff_age_h is None or handoff_age_h < 0:
                # INVARIANT — DO NOT REPLACE WITH `base`.
                # Fail-open is the spec: without both inputs we cannot
                # derive the penalty from observed state, so the control
                # disengages. Restoring the full penalty here would bring
                # back the brittle tuned-weight behavior rb-324 retired.
                raw["handoff_bonus"] = 0.0
            elif silence_h * 60 < active_floor_min:
                # Partner wrote to team-state within the active floor — alive.
                # Full base penalty protects them from take-back.
                raw["handoff_bonus"] = base
            else:
                # INVARIANT — DO NOT REMOVE THE min() CLAMP.
                # Decay cannot exceed handoff age. Without this clamp, a
                # long-silent partner sending a fresh handoff would let the
                # sender immediately take it back (silence_h >> age_h).
                # The clamp encodes "decay only counts silence that overlaps
                # with the handoff's own lifetime."
                effective_h = min(silence_h, handoff_age_h)

                if decay_h <= 0 or effective_h >= decay_h:
                    raw["handoff_bonus"] = 0.0
                else:
                    raw["handoff_bonus"] = base * (1.0 - effective_h / decay_h)

    # 13d. co_invest_alignment: RETIRED by , always 0.0. It paired a
    # goal's co_parent_id with a partner's team-state in_flight.co_parent_id
    # (), but the goal-field allowlist has refused co_parent_id since
    # 2026-08-18 and no code ever wrote the in_flight half, so it could not
    # fire. The key stays because every deployment's meta still weights it and
    # meta has no way to drop a key: a weight with no criterion warns on every
    # load_weights() call, and promotion-preflight blocks while a reachable
    # target's meta names it. Remove it here, in KNOWN_CRITERIA and in the seed
    # weights together once meta can lose the key.
    raw["co_invest_alignment"] = 0.0

    # 13e. critical_blocker_surface (;  moved the census to
    # SELECT TIME): boost candidates that ARE a high-downstream-unlock bottleneck.
    # The census now runs in apply_critical_blocker_surface (a post-scoring pass in
    # cmd_select, beside apply_fan_in_boost), which counts the live, non-terminal
    # dependents of each scored goal from the dependency graph and writes the term
    # here. score_goal keeps a 0.0 placeholder so the key is always present (the
    # weighted-sum and breakdown reads never KeyError); the pass overwrites it for
    # every scored row. The old static read of team-state.critical_blockers[] was
    # inert: that list is written only by team-state-session-end.py at session end
    # (a path a perpetual loop seldom reaches), so the term read 0 on every live
    # row even when high-downstream roots existed (). Do not weaken the
    # term: the graph census feeds the SAME compute_critical_blocker_surface rule.
    raw["critical_blocker_surface"] = 0.0

    # 13f. opportunity_boost ( restore): scoring teeth for the
    # standing pursue-opportunities user directive (ZDS meta-log 2026-06-18,
    #  signal). The original criterion was implemented prod-side in
    # ZDS-Mind and clobbered by the rb-498-era promotion — framework code
    # flows dev→prod, so prod-only code loses on every promote (guard-97/98
    # now forbid prod-side framework dev; this restores the criterion at the
    # dev origin). Opportunity-shaped goals: explicit sq-013
    # `discovery_type: opportunity` gets the full boost; Idea-primitive goals
    # (origin_signal `idea:` / title `Idea:` — CLAUDE.md defines Idea as
    # "creative insight, improvement opportunity") get half. Weight lives in
    # meta like every criterion; deployments tune it (ZDS ran 3.0, the
    # largest in its file; the dev seed default is deliberately modest).
    raw["opportunity_boost"] = 0.0
    if goal.get("discovery_type") == "opportunity":
        raw["opportunity_boost"] = 1.0
    elif (str(goal.get("origin_signal") or "").startswith("idea:")
          or str(goal.get("title") or "").startswith("Idea:")):
        raw["opportunity_boost"] = 0.5

    # 13g. compaction_primer_bonus ( unit 2): while the REDUCER's boundary-primer flag is
    # armed (the last iteration close read a tight context zone), a goal likely to finish before the
    # context line is crossed gets a soft bonus, so the next autocompact lands between goals instead
    # of inside one. Its size is its meta weight alone (rb-215: absent = off, 0 = the kill-switch);
    # the raw value is never negative and never a filter. Inert unless cmd_select armed
    # _COMPACTION_PRIMER, which load_compaction_primer does for the reducer only. The weight is
    # sized against the live saturation penalties on routine goals before it is set (guard-5601).
    raw["compaction_primer_bonus"] = compaction_primer_raw(goal, _COMPACTION_PRIMER)

    # 13h. outcome_alignment (outcome ledger, world/knowledge/outcomes.yaml): an OPEN
    # outcome's proving lane is raised and its gated lane lowered (recurring and
    # "Unblock:" goals exempt). Sizing against strategic_focus: aspirations.yaml
    # outcome_alignment. 0.0 for every goal without a ledger.
    _oa_value, _oa_reason = outcome_alignment_raw(goal, asp.get("id", ""), source=source)
    raw["outcome_alignment"] = _oa_value
    if WEIGHTS.get("outcome_alignment", 0.0) <= 0:
        _oa_reason = None  # weight absent = criterion off (rb-215): no reason to show

    # 14. exploration_noise (random value scaled by developmental epsilon)
    raw["exploration_noise"] = random.random()

    # Weighted total — static criteria + dynamic exploration noise.
    #  (BRD Gap 8): utility-shaped scoring is a flag-gated SECOND path
    # (iaus_selector.use_iaus, default False). The additive sum stays the live
    # default; veto-by-zero is the utility path's primary behavioral win. The
    # exploration_noise term is added additively in BOTH paths so epsilon-greedy
    # exploration is unchanged (design section 2c). Reversible by a single flag
    # flip — no data migration, no schema change. A/B is the sibling .
    noise_weight = epsilon * noise_scale
    if IAUS_CONFIG["use_iaus"]:
        total = iaus_score(raw, WEIGHTS, IAUS_CONFIG)["score"]
        total += raw["exploration_noise"] * noise_weight
    else:
        # raw.get backstop (): load_weights() already filters
        # unknown keys, but a KNOWN criterion skipped by a future early-exit
        # path must degrade to 0-contribution, never KeyError selection dead.
        total = sum(raw.get(k, 0.0) * WEIGHTS[k] for k in WEIGHTS)
        total += raw["exploration_noise"] * noise_weight

    # : the newest in-window kind=role entry of release_negatives, for
    # split_reducer_bound. Emitted SPARSE (below): only a goal a Body declined on
    # role grounds carries the key, so the other ~4,000 rows keep their shape.
    _role_release_at = reducer_selection_policy.latest_role_release_at(
        goal.get("release_negatives"), datetime.now(),
        recurring=bool(goal.get("recurring")),
        completed_by_role=goal.get("completed_by_role"),
        last_modified=goal.get("last_modified"))
    # : the boxes that released this goal with kind=locus inside the
    # window, so a worker's select walk on one of THOSE boxes skips it. Sparse too.
    _locus_release_boxes = reducer_selection_policy.locus_release_boxes(
        goal.get("release_negatives"), datetime.now())
    # : the box whose locus release is the goal's NEWEST release entry and
    # whose record has not changed since — a one-box-per-pass goal's unit is DONE there,
    # and the windowed hold above expires at 24 h while the unit stays done. Sparse too.
    _locus_durable_boxes = reducer_selection_policy.locus_release_boxes_durable(
        goal.get("release_negatives"), datetime.now(),
        last_modified=goal.get("last_modified"))
    # The newest kind=not-due entry inside its 12 h window, unless the goal is recurring with
    # no live pull_signal (its schedule decides then; a live one bypasses it, )
    # or its deferred_until is the releaser's own later time, so a worker's walk on ANY
    # box skips a goal another Body just found not due. Sparse too. The update-goal
    # writers read the same hold through the same call when a defer is cleared ();
    # they pass no config and read the shipped pull_boost defaults, this site its loaded ones.
    _not_due_release_at = reducer_selection_policy.goal_not_due_release_at(
        goal, datetime.now(), pull_enabled=bool(PULL_CONFIG.get("enabled")),
        pull_max_age_hours=float(PULL_CONFIG.get("max_age_hours", 24.0)))
    # The boxes that released this goal with kind=other inside the hour, so the
    # releasing box's next walk moves on while every other box may take it. Sparse too.
    _other_release_boxes = reducer_selection_policy.other_release_boxes(
        goal.get("release_negatives"), datetime.now())

    return {
        "goal_id": goal.get("id"),
        "aspiration_id": asp_id,
        "source": source,
        "title": goal.get("title", ""),
        # : expose cross-world provenance so consumers (aspirations-select
        # display, boot status) can badge foreign-injected goals as [foreign: <origin>]
        # instead of rendering them indistinguishably from native goals. None for
        # native goals -> no false badge.
        "cross_world_origin": goal.get("cross_world_origin"),
        # : preserve intended_agent + derive routed_to_me so the target
        # agent's LLM sees a cross-agent candidate is routed TO IT, not "someone
        # else's goal". By collect_cross_agent_candidates' strict-match contract
        # (intended_agent==agent_name), EVERY source='cross-agent:<owner>' candidate
        # is routed to the selecting agent — so a 'cross-agent' not-my-lane abstention
        # on it is ALWAYS wrong. Dropping the field made bravo abstain 13x from its
        # own HIGH-routed .
        "intended_agent": goal.get("intended_agent"),
        "routed_to_me": bool((source or "").startswith("cross-agent:")),
        # : carry the goal-level reducer-only declaration onto the ROW.
        # apply_reducer_only_floor's predicate (reducer_selection_policy
        # .is_reducer_only_row) reads `executable_by_role` off the SCORED ROW, and
        # this emission IS that row. Without this line the predicate reads None for
        # every candidate, `nominees` is empty on every pass, and the floor returns
        # its documented "inert case" forever -- including after BOTH preconditions
        # its own comment names were satisfied (e62c24033 is on origin/main, and 60
        # goals carry the field). Measured 2026-09-03 (echo, Linux
        # 6.8.0-138-generic): branch=prefer-reducer-only logged 3x at 6 live workers
        # while 6 stamped goals sat at ranks 28/512/628/633/665/1102, unhoisted.
        # guard-1362 (a field present in the source goal record but absent from the
        # emission is a silent semantic gap) and guard-2518 (a projection is a schema
        # in its own right; filtering on a field it omits yields a silent zero) both
        # name this exact shape. Passthrough only -- not a WEIGHTS/scoring field, so
        # guard-760 and the KNOWN_CRITERIA contract do not apply.
        "executable_by_role": goal.get("executable_by_role"),
        # : sparse. The owner's approval marker; apply_strategic_focus_floor is its
        # sole reader (_owner_approved_rows judges it). Absent on every goal that carries none.
        **({"owner_approval": goal.get("owner_approval")} if goal.get("owner_approval") else {}),
        # : where `executable_by_role` is unset, the release record is
        # the only evidence a Body declined the goal on role grounds. Sparse key.
        **({"role_release_at": _role_release_at} if _role_release_at else {}),
        **({"locus_release_boxes": _locus_release_boxes} if _locus_release_boxes else {}),
        # : sparse. The box whose unit is DONE (its locus release is the
        # goal's newest entry and the record has not changed since); a walk skips it
        # there until the goal's text changes, not only inside the 24 h window.
        **({"locus_durable_boxes": _locus_durable_boxes} if _locus_durable_boxes else {}),
        **({"not_due_release_at": _not_due_release_at} if _not_due_release_at else {}),
        **({"other_release_boxes": _other_release_boxes} if _other_release_boxes else {}),
        # Outcome ledger: which OPEN outcome this row proves or is gated by. Sparse.
        **({"outcome_alignment_reason": _oa_reason} if _oa_reason else {}),
        # : sparse. Present only while the goal's OWN deadline is inside the
        # floor window (0 <= days <= window_days) and the floor is enabled; the
        # post-scoring apply_deadline_floor is its sole reader.
        **({"deadline_floor_days": _own_deadline_days}
           if _deadline_floor_in_window(_own_deadline_days, DEADLINE_FLOOR_CONFIG) else {}),
        # : sparse. Present only while the goal carries a protect_class and the floor is
        # enabled; the post-scoring apply_protect_floor is its sole reader.
        **({"protect_class": _protect_class_of(goal, PROTECT_FLOOR_CONFIG)}
           if _protect_class_of(goal, PROTECT_FLOOR_CONFIG) else {}),
        "skill": goal.get("skill"),
        "category": category,
        "tags": _ensure_list(goal.get("tags")),
        # : age source for apply_starvation_boost (the anti-starvation
        # post-pass). A one-shot goal's score is otherwise fixed at filing time,
        # so an aged unclaimed HIGH goal never rises. Passthrough only; not a
        # WEIGHTS/scoring field, so guard-760 does not apply.
        "created_at": goal.get("created_at") or goal.get("created"),
        # : producer-set dependency-pull signal, read by apply_pull_boost
        # (the post-scoring pass). Passthrough only, exactly like created_at above —
        # not a WEIGHTS/scoring field, so guard-760 and the KNOWN_CRITERIA contract
        # do not apply. Absent on ~every goal; None is the overwhelming case.
        "pull_signal": goal.get("pull_signal"),
        # : recheck-marker lines ([recheck:<agent> <YYYY-MM-DD>]) live
        # in progress_note; the owned-redetection floor (post-sort, in cmd_select)
        # reads them to hoist an unclaimed owner that DISTINCT agents have
        # re-detected. IN-PROCESS TRANSPORT ONLY: cmd_select strips this key
        # before emission (1,352 note-carrying candidates total ~7.6 MB,
        # measured 2026-10-02; the loop's bare `goal-selector.sh` call emits
        # the FULL list every iteration, so a note pile in the emission would
        # be selection noise in LLM-visible stdout AND truncate the ranked
        # view — guard-2518: the projection is a schema in its own right).
        # Not a WEIGHTS/scoring field, so guard-760 and the KNOWN_CRITERIA
        # contract do not apply.
        "progress_note": goal.get("progress_note"),
        # : the class_balance penalty waived by 13b-i for a goal inside a
        # LIVE strategic_focus lane (None when no waiver fired — the common case).
        # Telemetry, same posture as created_at above: passthrough only, not a
        # WEIGHTS/scoring field, so guard-760 and the KNOWN_CRITERIA contract do
        # not apply. Present so a waiver is auditable rather than a term that
        # silently went to zero — the invisibility class the goal was filed over.
        "class_balance_penalty_waived": _cb_penalty_waived,
        # : the class_balance BONUS waived by 13b-ii for a goal
        # OUTSIDE a live strategic_focus lane (None when no waiver fired).
        # Same telemetry posture as the penalty field above.
        "class_balance_bonus_waived": _cb_bonus_waived,
        # : the per_goal_saturation penalty waived by 13b-iii when the
        # repeat was explicitly asked for (None when no waiver fired -- the
        # common case). Same telemetry posture as the two fields above.
        "per_goal_saturation_waived": _pgs_waived,
        "recurring": bool(goal.get("recurring")),
        "recurring_overdue_ratio": round(overdue_ratio, 3),
        "recurring_interval_hours": round(interval, 3),
        "score": round(total, 2),
        "breakdown": {
            **{k: round(raw.get(k, 0.0) * WEIGHTS[k], 2) for k in WEIGHTS},
            "exploration_noise": round(raw["exploration_noise"] * noise_weight, 2),
        },
        "raw": {k: round(v, 2) if isinstance(v, float) else v for k, v in raw.items()},
        "exploration_params": {
            "epsilon": epsilon,
            "noise_scale": noise_scale,
            "noise_weight": round(noise_weight, 2),
        },
    }


_CELL_SIM_MODULE_CACHE = None


def _load_cell_sim_module():
    """importlib-load the hyphen-named cell-similarity.py once per process.

    Returns the module, or None if it cannot be loaded (fail-open: a missing or broken
    matcher just removes the cell-return boost, it never breaks selection). The False
    sentinel records a prior failed attempt so we do not re-pay the import cost on every
    call when the module is genuinely absent. Mirrors retrieve.py::_load_ppr_module
    (g-306-44). The matcher in turn loads the cell store (via its own _cells_module) and
    the KG+PPR substrate, so this one loader reaches the whole g-306-42/43/47/48 stack.
    """
    global _CELL_SIM_MODULE_CACHE
    if _CELL_SIM_MODULE_CACHE is not None:
        return _CELL_SIM_MODULE_CACHE or None
    try:
        import importlib.util
        sim_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "cell-similarity.py")
        spec = importlib.util.spec_from_file_location("cell_similarity", sim_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _CELL_SIM_MODULE_CACHE = mod
        return mod
    except Exception:
        _CELL_SIM_MODULE_CACHE = False  # tried + failed; do not retry this process
        return None


def _cell_score_of(rec):
    """Best-trajectory score of a cell record, float-safe (-> 0.0 on any bad value)."""
    try:
        return float(rec.get("score") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _high_value_cell_seeds(sim, seed_top_n, *, cells_dir=None, agent=None):
    """Record-id entities of the top-N highest-value archived Go-Explore cells.

    These are the cells worth RETURNING to (Go-Explore return policy). Loads every
    category from the cell archive (through the matcher's own _cells_module loader so
    store access stays single-sourced), ranks records by descending score (tie-break by
    state_signature for determinism), takes the top seed_top_n, and unions their
    signature entities into the PPR seed set. Returns a SORTED unique list (sorted for
    determinism). Fail-open to [] when the archive is empty/unavailable (-> no boost,
    selection unchanged). cells_dir/agent default to None (the live per-agent archive);
    tests inject a tmp dir for hermetic, daemon-free runs.
    """
    cells = sim._cells_module()
    if cells is None:
        return []
    records = []
    try:
        for cat in cells.list_categories(agent=agent, cells_dir=cells_dir):
            for rec in cells.load_category(cat, agent=agent, cells_dir=cells_dir).values():
                records.append(rec)
    except Exception:
        return []
    if not records:
        return []
    records.sort(key=lambda r: (-_cell_score_of(r), str(r.get("state_signature", ""))))
    seeds = []
    for rec in records[:max(1, int(seed_top_n))]:
        seeds.extend(sim.signature_entities(rec.get("state_signature")))
    return sorted(dict.fromkeys(seeds))


def apply_cell_return_boost(scored, config, *, cells_dir=None, agent=None, graph_path=None):
    """Go-Explore cell-return boost: promote candidates near the highest-value cells.

    BRD Gap 17 child C (g-306-49). Flag-gated + boost-only, mirroring the g-306-44
    retrieve.py PPR blend:
      * config["enabled"] false -> EARLY RETURN, ``scored`` untouched. Selection is
        byte-identical to pre-g-306-49 by construction (the no-regression criterion).
      * enabled true -> seed Personalized PageRank from the top-N highest-value archived
        cells (the cells worth RETURNING to), then for each candidate add a bounded
        bonus = min(bonus_max, summed-PPR-mass * bonus_scale) over the candidate's
        record-id entities (HippoRAG passage score, 2405.14831). The bonus is always
        >= 0 (a sum of non-negative PPR masses) so the blend can only PROMOTE, never
        demote -- the same no-regression-by-construction property the PPR weight relies
        on.

    Deterministic: the matcher's score is a pure function of (candidate, archive,
    graph). Fail-open at every layer (missing matcher / empty archive / no graph signal
    -> no boost). Mutates and returns ``scored`` in place; records the bonus in each
    boosted candidate's breakdown + raw for telemetry. Same in-place + no-op-when-
    disabled contract as apply_substantive_demotion; candidate signature is read from
    the scored entry (goal_id + title + category), so it needs no extra inputs.
    cells_dir/agent/graph_path default to None (the live archive + default knowledge
    graph); tests inject tmp paths for hermetic, daemon-free runs.
    """
    if not config.get("enabled"):
        return scored
    sim = _load_cell_sim_module()
    if sim is None:
        return scored
    seeds = _high_value_cell_seeds(sim, config.get("seed_top_n", 5),
                                   cells_dir=cells_dir, agent=agent)
    if not seeds:
        return scored
    ppr_scores, _personalized = sim._ppr_scores_for(seeds, graph_path)
    if not ppr_scores:
        return scored
    bonus_scale = float(config.get("bonus_scale", 3.0))
    bonus_max = float(config.get("bonus_max", 1.5))
    enrich = bool(config.get("enrich_signature"))
    for s in scored:
        # Candidate signature: the goal's own id + title + category. The id is always a
        # record entity; titles routinely reference g-/rb-/guard- ids. score_cell sums
        # PPR mass over those entities -- the candidate's graph proximity to high-value
        # cells (the deterministic "matching" that drives the return).
        cand_sig = "{} {} {}".format(
            s.get("goal_id", ""), s.get("title", ""), s.get("category", ""))
        if enrich:
            # : the _extract_refs regex (knowledge-graph-build) only emits
            # rb-/guard-/g- record ids, so a bare category/tag never becomes an
            # entity -- a candidate's reliable graph footprint is just its leaf
            # goal-id, which is often absent from the periodically-rebuilt graph.
            # Inject the cat:/tag: pseudo-node entities DIRECTLY (the graph already
            # carries has_category/has_tag edges to them), so PPR mass from a
            # same-category high-value cell lands on cat:<category> and boosts
            # same-category candidates. Default-off until an A/B proves the
            # enriched signal helps (cell-return-ab-harness --enrich-signature).
            ents = list(sim.signature_entities(cand_sig))
            cat = s.get("category")
            if cat:
                ents.append("cat:" + str(cat))
            for t in (s.get("tags") or []):
                if t:
                    ents.append("tag:" + str(t))
            cell_score, overlap = sim.score_entities(ents, ppr_scores)
        else:
            cell_score, overlap = sim.score_cell({"state_signature": cand_sig}, ppr_scores)
        if cell_score <= 0:
            continue
        bonus = min(bonus_max, cell_score * bonus_scale)
        if bonus <= 0:
            continue
        s["score"] = round(s["score"] + bonus, 2)
        s.setdefault("breakdown", {})["cell_return_bonus"] = round(bonus, 2)
        s.setdefault("raw", {})["cell_return_ppr_mass"] = round(cell_score, 4)
        s["raw"]["cell_return_overlap"] = overlap
    return scored


def apply_starvation_boost(scored, config, recurring_config=None):
    """Anti-starvation lift for aged, unclaimed, HIGH-priority NON-recurring goals, and for
    recurring rows past the urgency clamp (g-115-13930, RECURRING ROWS below).

    g-115-5426 (2026-08-10). The 21-term score_goal formula has an age-based
    anti-starvation term for RECURRING goals (recurring_urgency / overdue_ratio)
    but NONE for one-shot goals: a one-shot goal's score is essentially fixed at
    filing time, so a lone HIGH goal in a sprawling, low-completion, heterogeneous
    aspiration (canonical: an alert-sweep Unblock in asp-115) never rises and can
    sit unclaimed indefinitely while consolidate-before-expand momentum
    (completion_pressure + tail_bonus + context_coherence) keeps winning. This pass
    gives such a goal a bounded lift that ramps with how long it has been unclaimed,
    so a starved HIGH goal eventually wins selection. This is the missing counterpart
    to guard-1337/guard-1498, which cover starvation of a goal that ranks TOP and is
    deviated-from forever; this covers a goal that never ranks top at all.

    NO-REGRESSION BY CONSTRUCTION: a goal younger than min_age_hours receives ZERO
    boost, so selection is byte-identical for all but the genuine starvation
    population. A recurring row is skipped unless it meets the RECURRING ROWS condition
    below. The lift ramps linearly from 0 at min_age_hours to max_boost at
    full_boost_age_hours, is scaled by the goal's priority_multiplier (HIGH-only by
    default), and is clamped at max_boost. max_boost defaults BELOW the 4.5 one 3.0-raw
    directive adds at the seed weight (a reference point, not a ceiling:
    directive_boost is an unclamped sum, g-115-11004), so a single fresh user
    directive still outranks a starved goal.

    RECURRING ROWS (g-115-13930). recurring_urgency is clamped at urgency_max, so past
    the clamp (overdue_ratio 2.175 at the shipped defaults) it no longer orders the rows
    that are most overdue, while the HIGH one-shot Unblock the starvation detector files
    for such a row takes this pass's lift and outranks its own subject. Measured on one
    full read (2026-12-14, 45 ranked rows, frozen clock, noise seeded per goal): g-001-10
    at overdue_ratio 6.14 ranked 10 on 9.19 and its Unblock ranked 2 on 12.24 carrying
    starvation_boost 4.0; with this pass disabled alone the subject ranked 6 and the
    Unblock 15, and urgency_max at 6.0, 8.0 and uncapped each moved the subject by only
    +1.40. So when ``recurring_config`` is passed and ``recurring_enabled`` is on, a
    recurring row at or past the clamp AND at or past the overdue exemption bar
    (overdue_exemption_level >= 1.0, the predicate FW-1 demotion, the saturation relief
    and the drain lane already share) takes the same ramp, keyed on HOURS PAST THE CLAMP
    instead of age since creation (zero until it sits min_age_hours past the clamp, max_boost
    at full_boost_age_hours), whatever its priority: the clamp, not the priority, is what
    holds it down. Below the clamp recurring_urgency still orders
    the row. Below the exemption bar FW-1 binds the row beneath substantive work on
    purpose, and apply_substantive_demotion runs BEFORE this pass, so a lift there would
    carry a demoted row above the leader (the relaxation g-358-30 measured as wrong). The
    total stays below the 4.5 reference, so this is not the unbounded rise urgency_max
    was added to stop. It does not replace the drain lane, which hoists ONE exempt row
    per K invocations ordered by overdue ratio: this lifts the whole exempt cohort
    against its own Unblocks and one-shots and leaves the order among them to the rest
    of the score.

    Mutates and returns ``scored`` in place; records the lift in each boosted
    candidate's breakdown + raw for telemetry. Same in-place + no-op-when-disabled
    contract as apply_cell_return_boost. created_at is read from the scored entry
    (emitted by score_goal); a missing/unparseable timestamp -> no boost (fail-open).
    """
    if not config.get("enabled"):
        return scored
    min_age = float(config.get("min_age_hours", 12.0))
    full_age = float(config.get("full_boost_age_hours", 36.0))
    max_boost = float(config.get("max_boost", 4.0))
    pmults = config.get("priority_multipliers") or {}
    span = full_age - min_age
    # The overdue_ratio at which recurring_urgency reaches urgency_max (2.175 at the shipped
    # defaults): where that term stops ordering the row, and where its time-keyed lift starts.
    cap_ratio = None
    if recurring_config and config.get("recurring_enabled", True):
        scale = float(recurring_config["urgency_log_scale"])
        if scale > 0:
            cap_ratio = 2 ** ((float(recurring_config["urgency_max"])
                               - float(recurring_config["urgency_base"])) / scale) - 1.0
    for s in scored:
        if s.get("recurring"):
            if cap_ratio is None:
                continue
            ratio = float(s.get("recurring_overdue_ratio") or 0.0)
            interval = float(s.get("recurring_interval_hours") or 0.0)
            past_h = (ratio - cap_ratio) * interval  # hours past the clamp; negative below it
            if (past_h < min_age
                    or overdue_exemption_level(ratio, interval, recurring_config) < 1.0):
                continue
            ramp = 1.0 if span <= 0 else min(1.0, (past_h - min_age) / span)
            boost = round(max_boost * ramp, 2)
            if boost > 0:
                s["score"] = round(s["score"] + boost, 2)
                s.setdefault("breakdown", {})["starvation_boost"] = boost
                s.setdefault("raw", {})["starvation_hours_past_clamp"] = round(past_h, 2)
            continue
        prio_name = _PRIORITY_NUM_TO_NAME.get((s.get("raw") or {}).get("priority"))
        mult = float(pmults.get(prio_name, 0.0)) if prio_name else 0.0
        if mult <= 0:
            continue
        age_h = hours_since(s.get("created_at"))
        if age_h is None or age_h < min_age:
            continue
        ramp = 1.0 if span <= 0 else min(1.0, (age_h - min_age) / span)
        boost = round(mult * max_boost * ramp, 2)
        if boost <= 0:
            continue
        s["score"] = round(s["score"] + boost, 2)
        s.setdefault("breakdown", {})["starvation_boost"] = boost
        s.setdefault("raw", {})["starvation_age_hours"] = round(age_h, 2)
    return scored


def apply_pull_boost(scored, config):
    """EVENT-keyed lift for a consumer goal whose dependency has just materialized.

    g-115-6590 (2026-08-17). Sibling of apply_starvation_boost and deliberately its
    opposite: that pass is TIME-keyed (a goal rises because it has waited), this one
    is EVENT-keyed (a goal rises because the thing it exists to consume has ARRIVED).
    Every other anti-starvation term in this file is time-keyed, so a drain goal
    could only ever fire on its interval, never WHEN a carrier landed.

    NO-REGRESSION BY CONSTRUCTION, and more strongly than the sibling passes: the
    boost requires a ``pull_signal`` dict on the goal, which ~no goal carries, so
    selection is byte-identical for every candidate except the handful a producer
    has explicitly pulled.

    NOT RESTRICTED TO RECURRING GOALS, though the first consumer (g-306-284) is one.
    Adding that condition would buy nothing the mechanism needs and would silently
    no-op for a non-recurring consumer — a surprise with no failure signal. The
    absent condition is the simpler code and the safer behaviour.

    AGE IS A SAFETY VALVE (see load_pull_boost_config for the measurement): a lost
    CLEAR must not pin a goal at rank 1 forever, so a signal older than
    max_age_hours stops lifting on its own.

    THE AGE IS PARSED HERE RATHER THAN VIA hours_since, and that is deliberate.
    hours_since returns None for ANY future timestamp — it folds "stamped ahead of
    me" into "corrupt" (goal-selector.py: "Negative = corrupt timestamp"). That is
    right for its own callers, who ask "how long has this been waiting", but wrong
    here: this signal is written on the PRODUCER's box and read on the CONSUMER's,
    so a producer even seconds ahead of the reader stamps a set_at in the reader's
    future, and inheriting hours_since would silently drop the pull — the exact
    consumer-does-not-receive-what-the-producer-sent failure (guard-3221) this
    mechanism exists inside. Caught by test_small_clock_skew_is_tolerated, which
    failed on the first implementation. So: a SIGNED age, with a bounded skew
    tolerance treated as live, and anything further ahead treated as bogus rather
    than clamped — clamping would let a far-future stamp hold the boost for as long
    as the skew, the unbounded case the valve exists to prevent. hours_since itself
    is left alone; it is a shared helper with many callers and its semantics are
    correct for them.

    Mutates and returns ``scored`` in place; records the lift in breakdown + raw for
    telemetry. Same in-place + no-op-when-disabled contract as the sibling passes.
    A missing/unparseable set_at yields no boost (fail-open, like created_at above).
    """
    if not config.get("enabled"):
        return scored
    boost = float(config.get("boost", 4.0))
    if boost <= 0:
        return scored
    now = datetime.now()
    for s in scored:
        # Liveness (parse + max_age + clock-skew) lives in ONE predicate shared
        # with the recurring hour gate, so rank and eligibility cannot disagree
        # about which signals are live. See pull_signal_live_age_hours.
        age_h = pull_signal_live_age_hours(s.get("pull_signal"), config, now)
        if age_h is None:
            continue
        s["score"] = round(s["score"] + boost, 2)
        s.setdefault("breakdown", {})["pull_boost"] = boost
        s.setdefault("raw", {})["pull_signal_age_hours"] = round(age_h, 2)
    return scored


def apply_fan_in_boost(scored, world_aspirations, config, agent_aspirations=()):
    """GRAPH-keyed lift for a goal that other LIVE goals are waiting on.

    g-115-6590 item (2), 2026-08-28. Third sibling of apply_starvation_boost
    (TIME-keyed: a goal rises because it has waited) and apply_pull_boost
    (EVENT-keyed: a goal rises because what it consumes has ARRIVED). This one is
    GRAPH-keyed: a goal rises because other goals cannot start until it lands.

    Nothing in scoring read that before. ``blocked_by`` was consulted only to
    SUPPRESS the dependent (collect_candidates / collect_blocked), never to LIFT
    the blocker, so a READY root holding up five downstream goals competed on its
    own unaided merit and lost. The inverse map already existed but in the WRONG
    COMMAND -- cmd_blocked builds root_groups[...]["downstream_ids"] from
    trace_root_bottleneck, and cmd_select never sees it. That split is the whole
    defect, not a missing computation.

    SEQUENCING EDGES ONLY, NEVER depends_on (guard-4554). blocked_by is the
    SEQUENCING field and a list of id STRINGS; depends_on is the {goal_id,
    expects} output-passing annotation whose values are DICTS. Teaching any part
    of this selector to read depends_on is explicitly forbidden there: done_ids
    is a set, so a dict union raises TypeError and crashes the fleet's mandatory
    selection entry point. A goal sequenced with depends_on alone LOOKS sequenced
    and is not -- it will not be suppressed and it will not lift its blocker here.

    THE SECOND EDGE FIELD: goal_completed_after (g-115-11884). The same wait is
    also written as a structured completion precondition,
    verification.preconditions[{type: goal_completed_after, goal_id, after_ref}],
    and collect_candidates / collect_blocked already SUPPRESS the dependent on it
    (struct_pcs). Reading it only on the suppress side left the lift blind to a
    wait this selector itself enforces. Measured 2026-10-27 (alpha; 5,059
    live goals): 36 goal_completed_after edges and 22 blocked_by edges, none in
    both, so 36 of 58 distinct edges (62%) drew no lift, and 5 of those 36
    blockers sat in the scored pool (3 of them under a HIGH dependent). Only the
    STRING goal_id of a dict row of that type is read: a prose (string) row,
    another predicate type, a non-string id or a malformed container is skipped
    and never raises, and nothing but a str ever becomes a dict key (guard-4554's
    hazard is a dict reaching a hash). No predicate is EVALUATED -- command_succeeds
    rows run scripts, and a census taken on every selection must only read the
    edge -- so an edge counts while its dependent is live, exactly as blocked_by
    does. Once the precondition passes its blocker is almost always terminal and
    never scored; a recurring blocker's lift ends when the dependent closes. One
    dependent naming one blocker through both fields, or through two rows, is ONE
    edge. The lift still cannot reach a blocker that pre-selection excluded
    (claimed, deferred): guard-5957, rb-9584.

    DECAY IS STRUCTURAL, NOT SCHEDULED. Only NON-TERMINAL dependents are counted,
    so the lift falls as dependents close and is gone when the last one does.
    There is no signal to clear and therefore no lost-clear failure mode -- the
    property apply_pull_boost needs its max_age_hours valve to simulate, obtained
    here for free because the graph IS the state.

    THE DEFAULT IS MEASURED, NOT PICKED (guard-1895 (2): sizing a scorer fix
    against the deterministic deficit rather than the NOISE WIDTH is what makes
    an intervention look like a fix while changing almost nothing). Measured live
    on this queue 2026-08-28 (1368 candidates): weighted exploration_noise
    is ~U(0, 1.220) on 100% of candidates. The acceptance bar is a goal with 3
    HIGH dependents outranking a SAME-PRIORITY lane goal, whose deterministic
    deficit is ~0, so the boost need only clear the noise width -- 3 x 1.2 = 3.6
    clears 1.220 about threefold. The cap holds the total BELOW the 4.5 one
    3.0-raw directive adds at the seed weight (a reference point, not a ceiling:
    directive_boost is an unclamped sum, g-115-11004), so a single fresh USER
    directive still outranks a machine-derived fan-in: the same ordering argument
    both sibling passes make for their own 4.0.

    NO-REGRESSION BY CONSTRUCTION: a goal nothing depends on gets no map entry
    and is scored byte-identically, which on this queue is the overwhelming
    majority of candidates.

    AN ID THAT BOTH QUEUES HOLD lifts the one goal that is waited for: a blocked_by
    id the goal in the waiting goal's own queue (see dependency_id_sets), a
    goal_completed_after id the world's, which predicate.py reads first.

    Mutates and returns ``scored`` in place, recording the lift in breakdown and
    the dependent census in raw. Same in-place + no-op-when-disabled contract as
    the sibling passes.
    """
    if not config.get("enabled"):
        return scored
    per_dependent = float(config.get("per_dependent", 1.2))
    cap = float(config.get("cap", 4.0))
    if per_dependent <= 0 or cap <= 0:
        return scored
    pri_w = config.get("priority_weights") or {}

    # Weighted census of LIVE dependents, keyed by the goal each one waits on.
    # Active aspirations only, mirroring global_goal_id_sets.
    key = queue_key(world_aspirations or [], agent_aspirations)
    weight_by_blocker = {}
    count_by_blocker = {}
    for source, asp in ([("world", a) for a in world_aspirations or []]
                        + [("agent", a) for a in agent_aspirations]):
        if asp.get("status") != "active":
            continue
        for g in asp.get("goals", []) or []:
            if g.get("status") in TERMINAL_GOAL_STATUSES:
                continue
            gid = key(source, g.get("id"))
            w = float(pri_w.get(str(g.get("priority") or "").upper(), 0.0) or 0.0)
            if w <= 0:
                continue
            waits_on = [key(source, str(bid)) for bid in _ensure_list(g.get("blocked_by"))]
            # The same wait, written as a structured completion precondition
            # (): only the string goal_id of a dict row of that type,
            # and a blocker already named above is not counted twice.
            verification = g.get("verification")
            rows = verification.get("preconditions") if isinstance(verification, dict) else None
            for row in rows if isinstance(rows, list) else ():
                if isinstance(row, dict) and row.get("type") == "goal_completed_after":
                    tid = row.get("goal_id")
                    if isinstance(tid, str) and key("world", tid) not in waits_on:
                        waits_on.append(key("world", tid))
            for bid in waits_on:
                if not bid or bid == gid:
                    continue
                weight_by_blocker[bid] = weight_by_blocker.get(bid, 0.0) + w
                count_by_blocker[bid] = count_by_blocker.get(bid, 0) + 1

    if not weight_by_blocker:
        return scored
    for s in scored:
        gid = key(s.get("source"), s.get("goal_id"))
        w = weight_by_blocker.get(gid)
        if not w:
            continue
        boost = min(cap, round(per_dependent * w, 2))
        s["score"] = round(s["score"] + boost, 2)
        s.setdefault("breakdown", {})["fan_in_boost"] = boost
        s.setdefault("raw", {})["fan_in_dependents"] = count_by_blocker.get(gid, 0)
        s.setdefault("raw", {})["fan_in_weight"] = round(w, 2)
    return scored


def overdue_exemption_level(ratio, interval_hours, config):
    """How exempt a stale recurring goal is from suppression, on [0.0, 1.0].

    ONE predicate, TWO consumers (g-115-4018): apply_substantive_demotion's
    binary exemption below, and the recurring_saturation relief in score_goal.
    Both answer the same question — "is this goal stale enough that suppressing
    it further would let monitoring rot?" — so they must not be able to drift
    apart. Before they were joined, FW-1 exempted a 20x-overdue PRODUCTION health
    probe from demotion while recurring_saturation went on charging that same
    goal the full class penalty. Two mechanisms, same population, opposite
    verdicts, neither wrong on its own terms.

    Returns 1.0 when fully exempt — either the pure-ratio bar
    (substantive_demotion_overdue_exempt_ratio) or the interval-scoped
    monitor-class bar (g-115-3922) is met. Below that, the larger of the two
    normalized fractions, so relief phases in rather than switching on.

    CONSUMER MAP — FIVE call sites, not two (measured against live code
    2026-09-16, zeta, plus the fifth added 2026-12-14 by g-115-13930; the
    "TWO consumers" line this paragraph replaced was stale and was the thing
    an implementer sizing blast radius would trust):
      * recurring_saturation relief in score_goal   — CONTINUOUS, `*= (1.0 - level)`
      * apply_substantive_demotion (below)          — BINARY `>= 1.0`. This is
        the cliff g-358-30 describes (at 0.99 of the bar a goal loses the whole
        escape valve, so a demoted recurring goal cannot earn its way out) and
        it is DELIBERATELY still here. The obvious repair — scale the demotion
        DISTANCE by `(1.0 - level)`, mirroring the recurring_saturation relief
        above — was implemented and MEASURED on 2026-09-16 (alpha) and is
        WRONG: it lets a NON-exempt recurring row cross the substantive leader.
        On the g-306-284 tiebreak fixture the demoted cluster came back at
        {13.68, 13.80, 14.30, 14.38} against a substantive leader of 14.16, so
        the row ranked FIRST. That is the exact recurring domination FW-1 was
        built to stop (six of seven agents, 2026-05-25) and it is the same
        relaxation the flat absolute-hours variants got wrong. Any real escape
        valve here must be CLAMPED at the cap, or it is that relaxation wearing
        a ramp. Do not re-derive this; see g-358-30's progress_note.
      * apply_starvation_boost's recurring lift     — BINARY `>= 1.0` (g-115-13930):
        only a row at or past the bar takes it. A continuous level there would
        lift a row FW-1 still binds, the relaxation above; the variant without
        the bar was measured 2026-12-14 and lifted a non-exempt row from 24th
        to 11th.
      * apply_drain_lane admission                  — BINARY `>= 1.0`
      * the drain-lane eligibility COUNTER feeding emit_drain_lane_banner —
        BINARY `>= 1.0`, re-derived INLINE rather than through a shared helper.
    The last two are a COUPLED PAIR: the counter must answer the same test as
    admission or emit_drain_lane_banner's eligible_count silently disagrees with
    which rows are actually admitted. Making either continuous requires changing
    both together; g-358-30 deliberately did not touch them.

    WHY THE SECOND ARM IS INTERVAL-SCOPED AND NOT FLAT ABSOLUTE HOURS
    (carried from the g-115-3922 site this predicate absorbed). The pure ratio
    test has no absolute-time bound, so exempt_ratio 5.0 means elapsed == 6x the
    interval: a 6h monitor stays suppressed until 36h stale, a 24h goal until 6
    days. A monitor's whole value is timeliness, so scale the bar to the interval
    instead of relaxing it globally. Measured 2026-07-29 over 38 live recurring
    candidates: a flat ">=12h overdue" OR exempts 24/38 (baseline 6/38) and
    ">=48h" still exempts 19/38 — a 3-4x relaxation that re-opens the exact
    recurring domination FW-1 was built to prevent (6 of 7 agents reporting it).
    The interval-scoped form exempts 8/38 and by construction cannot touch the
    55 of 61 corpus recurring goals whose interval exceeds the threshold.
    short_interval_hours 0.0 makes the guard `0 < iv <= 0.0` unsatisfiable, so
    behavior is identical to pre-g-115-3922.
    """
    exempt_ratio = float(config["substantive_demotion_overdue_exempt_ratio"])
    short_iv_h = float(config.get("substantive_demotion_short_interval_hours") or 0.0)
    short_ratio = float(config.get("substantive_demotion_short_interval_exempt_ratio") or 0.0)
    frac = 0.0
    if exempt_ratio > 0:
        frac = ratio / exempt_ratio
    if 0 < interval_hours <= short_iv_h:
        # short_ratio <= 0 reproduces today's `ratio >= 0` guard, which is
        # unconditionally true for a monitor-class interval.
        if short_ratio <= 0:
            return 1.0
        frac = max(frac, ratio / short_ratio)
    return min(max(frac, 0.0), 1.0)


def apply_substantive_demotion(scored, config):
    """FW-1 (2026-05-25, 7-agent feedback): bound recurring scores below substantive work.

    Six of seven agents reported recurring sweeps perpetually out-ranking rare
    substantive work (e.g. g-001-01: 175 runs, 98.8% routine, score 13.87, still
    #1). The existing knobs (urgency_max cap, recurring_saturation,
    per_goal_saturation, recurring_debt_bonus) each address a piece, but a healthy
    MIX of candidates still lets one recurring goal top the list because it also
    wins on priority / agent_executable / role_affinity.

    This caps any recurring goal's effective score to `substantive_demotion_margin`
    BELOW the best-scoring non-recurring, agent-executable candidate, UNLESS that
    recurring goal is overdue beyond `substantive_demotion_overdue_exempt_ratio`
    (genuinely-stale monitoring must still surface — monitoring must not rot).

    Pure w.r.t. `config`; mutates and returns `scored` in place. Records the
    adjustment in each demoted goal's breakdown + raw for telemetry. No-ops when
    disabled, when fewer than 2 candidates exist, when no agent-executable
    substantive candidate exists, or when the best substantive score is below
    `substantive_demotion_floor` (don't suppress maintenance for low-value
    stragglers). MUST run AFTER the recurring_debt_bonus block so the substantive
    floor already reflects catch-up boosts.
    """
    if not config.get("substantive_demotion_enabled"):
        return scored
    if len(scored) < 2:
        return scored
    margin = float(config["substantive_demotion_margin"])
    floor = float(config["substantive_demotion_floor"])
    # The three exemption knobs are read by overdue_exemption_level, not here
    # () — keeping local copies would be a second place to update.
    # "Substantive" = non-recurring AND executable by THIS agent (agent_executable
    # raw is 2 when eligible, 0 otherwise). Only protect work the agent can pick up.
    substantive = [
        s for s in scored
        if not s.get("recurring")
        and (s.get("raw") or {}).get("agent_executable", 0) > 0
    ]
    if not substantive:
        return scored
    top_sub = max(s["score"] for s in substantive)
    if top_sub < floor:
        return scored
    cap = round(top_sub - margin, 2)
    for s in scored:
        if not s.get("recurring") or s["score"] <= cap:
            continue
        ratio = float(s.get("recurring_overdue_ratio", 0.0))
        iv = float(s.get("recurring_interval_hours", 0.0))
        # Both exemption arms come from the shared predicate () so this
        # and the recurring_saturation relief cannot diverge.
        #
        # CONSUMED CONTINUOUSLY (, 2026-09-16). This was `>= 1.0` — a
        # cliff — and that is the loop the goal describes: substantive_demotion
        # penalises a recurring goal for non-substantive closes, a demoted goal
        # is not selected, so it cannot produce a substantive close, so the
        # demotion never lifts. Overdue grew without bound and could not win
        # until 6x the declared interval (exempt_ratio 5.0 means elapsed >= 6x),
        # because `score = cap` is an ASSIGNMENT that also destroys the row's
        # ordering information — every demoted row lands on the same number.
        # Scaling the demotion DISTANCE by (1.0 - level) mirrors the
        # recurring_saturation relief's existing shape rather than inventing a
        # new waiver, and is exact at both ends: level 0.0 assigns `cap` to the
        # cent (today's behaviour), level 1.0 leaves the score untouched (the
        # old `continue`). In between the row keeps a distinct score, so the
        # tie the cap used to manufacture no longer erases ordering.
        if overdue_exemption_level(ratio, iv, config) >= 1.0:
            continue  # genuinely-stale monitoring must surface
        s.setdefault("breakdown", {})["substantive_demotion"] = round(cap - s["score"], 2)
        s.setdefault("raw", {})["substantive_demotion_pre_score"] = s["score"]
        s["raw"]["substantive_demotion_applied"] = True
        s["score"] = cap
    return scored


def reapply_substantive_demotion_cap(scored, config):
    """: re-derive the FW-1 cap after the boost passes have run.

    THE DEFECT. `apply_substantive_demotion` freezes `cap = top_sub - margin`,
    and FOUR boost passes then run before the sort (cell_return, starvation,
    pull, fan_in). Every substantive row they lift raises the true top without
    moving the cap, so the bound actually delivered is `top_sub_post - cap`,
    not `margin`. Measured three times, three boxes:

        alpha 2026-09-10  gap 3.32   (2018 candidates)
        echo  2026-09-16  gap 3.45 = 6.9x  (1867 candidates)
        alpha 2026-09-16  gap 4.08 = 8.2x  (2283 candidates)

    The direction is one-signed and it is the harmful one: recurring rows are
    bound FURTHER below substantive work than the contract says, so monitors
    are over-suppressed. program.md makes that a product cost — "Detection
    stays hot ... the never-break-them backstop" — against a PROD with live
    paying users.

    WHY THIS IS A SECOND PASS AND NOT A REORDER — the four counter-rationales,
    adjudicated rather than inverted. Each boost documents that it runs AFTER
    the demotion deliberately: cell_return "so the bonus reflects the
    post-demotion baseline", starvation "AFTER the other boosts and BEFORE the
    sort", pull "LAST among the boosts". Moving the demotion below them would
    invert all four at once. It is also unnecessary: what is stale is the
    ANCHOR, not the placement. `apply_substantive_demotion` already records
    `raw.substantive_demotion_pre_score`, so the pre-cap value survives the
    first pass and the correct score is recoverable without re-running
    anything (rb-4451 — separate the operative value from the immutable
    recompute-anchor). The boosts keep their post-demotion baseline; only the
    bound is re-derived from the scores that actually exist at sort time.

    RELAX-ONLY, deliberately. `cap` can only RISE here, because the boost
    passes only add. So this pass restores demoted rows toward
    `min(pre_score, new_cap)` and never lowers any row, and it never newly
    demotes a recurring row that a boost lifted past the cap. That second
    restraint is the load-bearing one: newly demoting a boosted row would put
    this pass in direct opposition to the boost that just fired, which is the
    anti-correlated-terms failure guard-5601 measures (two terms sized against
    different references cancelling exactly, both rationales reading as
    rigorous). A boost is an instruction to lift; this pass does not argue
    with it.

    Consequences that follow from relax-only, and are worth stating because
    they bound the blast radius: no row's score decreases against today's
    behaviour, so nothing that ranks now can be displaced downward by anything
    except a recurring row rising to its CONTRACTED bound. The exemption arms
    are untouched — an exempt row was never demoted, carries no
    `substantive_demotion_applied`, and is therefore invisible here.

    Pure w.r.t. `config`; mutates and returns `scored` in place. No-ops when
    the feature is disabled, when nothing was demoted, or when the same floor
    and substantive-candidate guards the first pass applies now fail.
    """
    if not config.get("substantive_demotion_enabled"):
        return scored
    if len(scored) < 2:
        return scored
    demoted = [s for s in scored if (s.get("raw") or {}).get("substantive_demotion_applied")]
    if not demoted:
        return scored
    margin = float(config["substantive_demotion_margin"])
    floor = float(config["substantive_demotion_floor"])
    # Same "substantive" predicate as the first pass, evaluated on the
    # post-boost scores. Kept literal rather than factored out: the two passes
    # must agree, and a shared helper that drifts is harder to spot than two
    # adjacent identical comprehensions.
    substantive = [
        s for s in scored
        if not s.get("recurring")
        and (s.get("raw") or {}).get("agent_executable", 0) > 0
    ]
    if not substantive:
        return scored
    top_sub = max(s["score"] for s in substantive)
    if top_sub < floor:
        return scored
    cap = round(top_sub - margin, 2)
    for s in demoted:
        pre = float(s["raw"]["substantive_demotion_pre_score"])
        new_score = round(min(pre, cap), 2)
        if new_score <= s["score"]:
            continue  # RELAX-ONLY: never lower a row here
        s["raw"]["substantive_demotion_recap_from"] = s["score"]
        s["raw"]["substantive_demotion_recap_cap"] = cap
        s["raw"]["substantive_demotion_recap_applied"] = True
        s["score"] = new_score
        s.setdefault("breakdown", {})["substantive_demotion"] = round(new_score - pre, 2)
    return scored


def _deadline_floor_in_window(days, config):
    """True when `days` (days until a goal's OWN deadline, as days_until returns it)
    is inside the floor window, 0 <= days <= window_days, and the floor is enabled.

    ONE predicate for the emitter (score_goal) and the pass, so they cannot differ.
    A PAST deadline (days < 0) is never inside it: a stale copy of a superseded
    resolves_by (guard-5038) would otherwise pin its goal above the pool for good.
    """
    return (bool(config.get("enabled")) and days is not None
            and 0 <= days <= int(config.get("window_days", 1)))


def apply_deadline_floor(scored, config, agent_name, agent_dir=None):
    """Hard-deadline floor (): a goal whose OWN deadline is within
    window_days ranks above the whole pool, whatever the directive terms say.

    THE DEFECT. deadline_urgency tops out at raw 3 (weight 1.0) while directive_boost
    is an UNCLAMPED SUM: directive_boost_score adds the `weight:` of every live
    directive naming the goal or its category, and the strategic-focus weight rides on
    top, so nothing bounds it (the ceiling the config comments used to cite is the 4.5
    one 3.0-raw directive adds at the seed weight 1.5: a reference point, not a limit).
    Measured in
    the filer's source runs: a HIGH goal due the next day ranked 10th (13.04) behind
    a +6.0-boosted goal (14.59) and needed a --deviation to claim, and 35 of 120
    candidates carried +6.0 or +7.5. A SECOND instance had a different competitor: a
    MEDIUM hypothesis-resolution goal whose claim window closed at 04:02 sat at list
    position 445 of 2,901, and the largest term in 370 of the 443 rows above it was
    completion_pressure, not directive_boost. So no re-weighting of one term closes
    this, and a clamp on directive_boost would not have moved that goal at all.

    WHY A FLOOR RELATIVE TO THE POOL. A held row's score becomes at least
    pool_top + margin, pool_top being the highest score among rows NOT held, so it
    beats every term, penalty and noise draw at once by construction, on whatever
    pool the day brings (rb-7501: a precedence written as one additive term is only
    as strong as the largest opposing swing; guard-5601: a term sized against one
    reference can be cancelled by another). Boost-only: no score decreases, and the
    held rows move by ONE common shift, so the gaps between them are unchanged and
    their own order stands.

    WHO IS HELD (all of):
      * the goal's OWN resolves_by/deadline is 0..window_days days out (score_goal
        emits it as the sparse row key `deadline_floor_days`). An INHERITED
        aspiration deadline never holds: g-318-04's long-horizon ramp gives a lane a
        gentle pull, and flooring it would lift the whole lane.
      * not past due. An overdue row keeps its raw 3 but is not floored (see
        _deadline_floor_in_window).
      * priority in config["priorities"] (HIGH and MEDIUM by default: the filer's
        scope said HIGH, and the MEDIUM instance above is why it is widened),
        non-recurring (recurring rows carry cadence urgency and the demotion cap),
        and agent_executable.
      * claimable by THIS Body: the _strategic_focus_claimable predicate and the
        split_reducer_bound role gate the post-sort hoists use (g-115-10686,
        g-115-13107). A floor that held a routed-away or reducer-bound row would put
        it at the top of every walk and watch the claim be refused each time.

    NO-REGRESSION BY CONSTRUCTION: a goal with no own deadline in the window carries
    no key and gets no lift, so selection is byte-identical outside the held set.

    LIMITS, stated so they are not read as coverage. Day granularity, as in the
    deadline_urgency ladder (a date-only value means the end of that day). The floor
    ranks a goal that is IN `scored`; it cannot rescue one the collect stage dropped
    as blocked, deferred or claimed (rb-9584). Every held row outranks the pool, so a
    day with many deadlines turns the day over to them, in their own order. The drain
    lane may still take index 0 on its cadence; the policy hoists after it yield to a
    held row (`deadline_floor_held`, read in cmd_select).

    Mutates and returns ``scored`` in place. Lifted rows record
    `breakdown.deadline_floor` (the shift) and `raw.deadline_floor_pre_score`; every
    held row, lifted or not, carries `deadline_floor_held`.
    """
    if not config.get("enabled") or not scored:
        return scored
    prios = set(config.get("priorities") or ())
    held = []
    for s in scored:
        if s.get("recurring"):
            continue
        if not _deadline_floor_in_window(s.get("deadline_floor_days"), config):
            continue
        raw = s.get("raw") or {}
        if _PRIORITY_NUM_TO_NAME.get(raw.get("priority")) not in prios:
            continue
        if raw.get("agent_executable", 0) <= 0:
            continue
        if not _strategic_focus_claimable(s, agent_name):
            continue
        held.append(s)
    if not held:
        return scored
    held, _gated = split_reducer_bound(held, agent_dir)
    if not held:
        return scored
    held_ids = {id(s) for s in held}
    pool = [s["score"] for s in scored if id(s) not in held_ids]
    for s in held:
        s["deadline_floor_held"] = True
    if not pool:
        return scored
    target = round(max(pool) + float(config.get("margin", 0.5)), 2)
    lift = round(target - min(s["score"] for s in held), 2)
    if lift <= 0:
        return scored  # the held rows already clear the pool by the margin
    for s in held:
        s.setdefault("raw", {})["deadline_floor_pre_score"] = s["score"]
        s["score"] = round(s["score"] + lift, 2)
        s.setdefault("breakdown", {})["deadline_floor"] = lift
    return scored


def apply_protect_floor(scored, config, agent_name, agent_dir=None):
    """Lift every row that carries a protect_class to at least the pool_percentile-th score of the rows
    that do not (g-115-16729, Runway Plan v4 step 4).

    WHY A FLOOR AND NOT A LANE. 38 of the plan's 98 protected goals sit outside the five lanes that keep a
    boost, so no lane term can protect them; the protection has to be a tag the scorer reads. WHY A
    PERCENTILE OF THE POOL. It scales with the day's scores and with any re-weighting, where a fixed score
    would not (guard-5601), and it is a floor, not a top: a protected goal is kept in the top quarter, not
    put ahead of everything the way a hard deadline is.

    WHO IS HELD (all of): carries a protect_class; agent_executable; claimable by THIS Body (the
    _strategic_focus_claimable predicate and the split_reducer_bound role gate the deadline floor uses),
    so a routed-away or reducer-bound row is never lifted to sit at the top of every walk and refused.

    BOOST-ONLY and NO-REGRESSION BY CONSTRUCTION: no score decreases, a row already at or above the floor
    does not move, and a goal with no protect_class carries no key and is untouched.

    Mutates and returns ``scored`` in place. A lifted row records `breakdown.protect_floor` (the shift)
    and `raw.protect_floor_pre_score`.
    """
    if not config.get("enabled") or not scored:
        return scored
    held = []
    for s in scored:
        if not s.get("protect_class"):
            continue
        if (s.get("raw") or {}).get("agent_executable", 0) <= 0:
            continue
        if not _strategic_focus_claimable(s, agent_name):
            continue
        held.append(s)
    if not held:
        return scored
    held, _gated = split_reducer_bound(held, agent_dir)
    if not held:
        return scored
    held_ids = {id(s) for s in held}
    pool = sorted(s["score"] for s in scored if id(s) not in held_ids)
    if not pool:
        return scored
    p = float(config.get("pool_percentile", _PROTECT_FLOOR_DEFAULTS["pool_percentile"]))
    floor = round(pool[min(len(pool) - 1, int(p * len(pool)))], 2)
    for s in held:
        if s["score"] >= floor:
            continue
        s.setdefault("raw", {})["protect_floor_pre_score"] = s["score"]
        s.setdefault("breakdown", {})["protect_floor"] = round(floor - s["score"], 2)
        s["score"] = floor
    return scored


def _open_turn_goal_ids(now=None):
    """The set of goal ids whose merge TURN is open right now, or an EMPTY set on
    any read/parse fault (g-370-12303).

    A merge TURN is a board post on the coordination channel that opens a
    deadline: a `TURN:` post carrying the `turn-open` tag, a `target:<gid>` tag
    and an `expires:<iso>` start-by, with no `TURN STARTED` reply to it. The
    dev-sequencer seat posts these (world/scripts/dev-sequencer-order.py) and
    handoff-watch records the ones that end unstarted as a miss whose cause is
    'open' -- prescribed here: 'how the goal selector ranks a goal whose turn is
    open'. Before this function the selector had NO turn awareness at all, so a
    goal whose TURN was open and unstarted ranked like any other pending goal and
    the claim walk could pass it over until its start-by lapsed (measured
    2026-12-13: g-370-09 / PR 1445, TURNs at 01:57Z and 03:18Z both ended
    unclaimed).

    Reads the coordination board through the SAME seam the directive criterion
    uses (`_coord_rows`), so a fault here degrades to no turn awareness -- the
    pre-existing state -- never to a raised error that kills selection.
    """
    now = now or datetime.now()
    try:
        posts = _coord_rows()
    except Exception as e:  # pragma: no cover - defensive; selection must never die on a board fault
        print(f"[goal-selector] open-turn scan failed ({type(e).__name__}: {e}); "
              f"no turn floor this run", file=sys.stderr)
        return set()
    # DELEGATES to turn_open ( SSOT): the recogniser that the daemon's
    # claim gate and the claim walk's early-claim retry share, so the three cannot
    # drift into disagreeing about what an OPEN turn is. The _coord_rows seam stays
    # here (the tests monkeypatch it), and the parse itself is one implementation.
    try:
        from turn_open import open_turn_goal_ids as _open_turn_ids
        return _open_turn_ids(posts, now)
    except Exception as e:  # pragma: no cover - defensive; fail open to no awareness
        print(f"[goal-selector] open-turn SSOT failed ({type(e).__name__}: {e}); "
              f"no turn floor this run", file=sys.stderr)
        return set()


def apply_open_turn_floor(scored, agent_name, agent_dir=None):
    """Hard turn floor (): a goal whose merge TURN is open and unstarted
    ranks above the whole pool, whatever the other terms say.

    THE DEFECT. A merge TURN is a deadline measured in minutes, but the selector's
    only turn-shaped signal was directive_boost: the seat's TURN post is admitted as a
    directive (type=directive, target:<gid>) and contributes its weight -- +3.0 at this
    box's weight -- a ranking NUDGE with no deadline semantics. A recurring goal with a
    high achievedCount is saturation-capped by apply_substantive_demotion, so even that
    nudge can leave it below the claim walk's window; the walk then passes it over and
    its TURN lapses unstarted (measured 2026-12-13: g-370-09 / PR 1445, two TURNs both
    ended unclaimed, handoff-watch cause 'open'). handoff-watch's own prescription for
    that cause is 'how the goal selector ranks a goal whose turn is open' -- this floor
    is that answer.

    WHY A FLOOR AND NOT A WEIGHT. The same reasoning apply_deadline_floor states (rb-7501:
    a precedence written as one additive term is only as strong as the largest opposing
    swing; guard-5601: a term sized against one reference can be cancelled by another).
    A held row's score becomes at least pool_top + margin, so it beats every term, penalty
    and noise draw by construction, on whatever pool the day brings. Boost-only: no score
    decreases, and the held rows move by ONE common shift, so their own order stands.

    WHO IS HELD (all of):
      * its goal id matches an OPEN, unstarted merge TURN (_open_turn_goal_ids);
      * agent_executable; and claimable by THIS Body (_strategic_focus_claimable +
        split_reducer_bound, the same role gate the deadline and protect floors use), so
        a routed-away or reducer-bound row is never lifted to sit at the top of every walk
        and refused at the claim chokepoint.

    NO-REGRESSION BY CONSTRUCTION: a goal with no open TURN carries no lift and is
    untouched, so selection is byte-identical outside the held set. This runs AFTER the
    deadline and protect floors and BEFORE the sort, so a held deadline row that is ALSO
    an open turn keeps the highest of the lifts (each floor is boost-only and they stack
    monotonically). Fail-open at the call site: a floor bug must never suppress the ranked
    output every agent depends on.

    Mutates and returns ``scored`` in place. A lifted row records
    `breakdown.open_turn_floor` (the shift) and `raw.open_turn_floor_pre_score`; every
    held row carries `open_turn_floor_held`.
    """
    if not scored:
        return scored
    try:
        open_ids = _open_turn_goal_ids()
    except Exception as e:  # pragma: no cover - defensive; selection must never die on a board fault
        print(f"[goal-selector] open-turn floor scan failed ({type(e).__name__}: {e}); "
              f"no turn floor this run", file=sys.stderr)
        return scored
    if not open_ids:
        return scored
    held = []
    for s in scored:
        gid = str(s.get("goal_id") or s.get("id") or "")
        if gid not in open_ids:
            continue
        raw = s.get("raw") or {}
        if raw.get("agent_executable", 0) <= 0:
            continue
        if not _strategic_focus_claimable(s, agent_name):
            continue
        held.append(s)
    if not held:
        return scored
    held, _gated = split_reducer_bound(held, agent_dir)
    if not held:
        return scored
    held_ids = {id(s) for s in held}
    pool = [s["score"] for s in scored if id(s) not in held_ids]
    for s in held:
        s["open_turn_floor_held"] = True
    if not pool:
        return scored
    target = round(max(pool) + 0.5, 2)
    lift = round(target - min(s["score"] for s in held), 2)
    if lift <= 0:
        return scored  # the held rows already clear the pool
    for s in held:
        s.setdefault("raw", {})["open_turn_floor_pre_score"] = s["score"]
        s["score"] = round(s["score"] + lift, 2)
        s.setdefault("breakdown", {})["open_turn_floor"] = lift
    return scored


def _risk_answer_goal_ids(all_aspirations, now=None):
    """{goal id: [line ids]} for the goals that answer a line of the program risk list whose
    state is trouble right now, or an EMPTY dict on any read fault (g-306-718).

    The list is the tree node program-risks (core/config/conventions/risk-lines.md): what the
    Program depends on, each line with its reading, its limit and the answer agreed before it
    fails. risk-lines.py files that answer as a goal when a line's state turns to trouble.
    Before this function the selector did not know the list, so the answer ranked like any
    other pending goal: measured 2026-12-15, three answers filed HIGH at 22:32Z (g-378-18835,
    g-378-18836, g-378-18837) were all unclaimed 57 minutes later.

    A line's state comes from its readings alone (_risk_lines.state_of), and an answer is
    recognised by the rule risk-lines.py itself uses to decide that one is open
    (_risk_lines.is_answer), so the picker and the job that files cannot disagree about
    either. Reads this box's copy of the node and of the readings. A world with no list, an
    unreadable one or an older _risk_lines module degrades to no awareness -- the state
    before this function -- never to a raised error that kills selection.
    """
    try:
        import _risk_lines as _rl
        from datetime import timezone
        now = now or datetime.now(timezone.utc).replace(tzinfo=None)
        led, rows, _program = _rl.read_world(WORLD_DIR, now)
        bad = [ln for ln in _rl.active(led["lines"])
               if _rl.state_of(ln, rows, now)["state"] in _rl.TROUBLE]
        out = {}
        if bad:
            for asp in all_aspirations or []:
                for goal in asp.get("goals") or []:
                    if not isinstance(goal, dict):
                        continue  # one bad row must not cost the floor for every other answer
                    gid = str(goal.get("id") or "")
                    for ln in bad:
                        if gid and _rl.is_answer(ln, gid, goal.get("origin_signal")):
                            out.setdefault(gid, []).append(ln["id"])
        return out
    except Exception as e:  # selection must never die on the risk list
        print(f"[goal-selector] risk-answer scan failed ({type(e).__name__}: {e}); "
              f"no risk-answer floor this run", file=sys.stderr)
        return {}


def apply_risk_answer_floor(scored, all_aspirations, config, agent_name, agent_dir=None):
    """Risk-answer floor (): a goal that answers a line of the program risk list
    whose state is trouble ranks above the pool, whatever the other terms say.

    WHY A FLOOR AND NOT A TERM. The reasoning apply_deadline_floor states (rb-7501: a
    precedence written as one additive term is only as strong as the largest opposing
    swing). The list holds what the Program depends on. A line in trouble means one of
    those is failing now, and its answer was agreed before it failed so that nobody has to
    decide again whether it matters; a term would put that decision back into the sum.

    WHO IS HELD (all of):
      * the goal answers a line in trouble (_risk_answer_goal_ids): risk-lines.py filed it
        for the line, or the line's answered_by names the GOAL. An ASPIRATION named in
        answered_by holds nothing here: flooring it would lift a whole lane, the reason an
        inherited deadline never holds in apply_deadline_floor.
      * agent_executable, and claimable by THIS Body: the _strategic_focus_claimable
        predicate and the split_reducer_bound role gate the other floors use (g-115-10686,
        g-115-13107).

    WHERE IT STANDS. It runs FIRST of the pre-sort floors, so a goal whose own deadline is
    inside its window and a goal whose merge TURN is open still end above a held answer:
    both expire within hours and the answer does not. After the sort the strategic-focus
    floor and the owned-redetection floor yield to a held answer at the top
    (`risk_answer_floor_held`, read in cmd_select). The drain lane keeps its one slot per K
    invocations. The reducer-only floor keeps its precedence: a reducer with live workers
    leaves the answer to a worker, whose own ranking lifts it the same way.

    NO-REGRESSION BY CONSTRUCTION: with no list, no line in trouble or no answer in
    `scored` nothing is held and selection is byte-identical.

    LIMITS, stated so they are not read as coverage. The floor ranks a goal that is IN
    `scored`; it cannot rescue an answer the collect stage dropped as blocked, deferred or
    claimed (rb-9584). It lasts as long as the line's state is trouble, which has no
    built-in end: an answer that cannot be done here is released with its reason like any
    other goal. `risk_answer_floor.enabled: false` in aspirations.yaml turns the pass off.

    Mutates and returns ``scored`` in place. Every held row carries
    `risk_answer_floor_held` and `risk_answer_lines` (the line ids); a lifted row records
    `breakdown.risk_answer_floor` (the shift) and `raw.risk_answer_floor_pre_score`.
    """
    if not config.get("enabled") or not scored:
        return scored
    answers = _risk_answer_goal_ids(all_aspirations)
    if not answers:
        return scored
    held = []
    for s in scored:
        if str(s.get("goal_id") or s.get("id") or "") not in answers:
            continue
        raw = s.get("raw") or {}
        if raw.get("agent_executable", 0) <= 0:
            continue
        if not _strategic_focus_claimable(s, agent_name):
            continue
        held.append(s)
    if not held:
        return scored
    held, _gated = split_reducer_bound(held, agent_dir)
    if not held:
        return scored
    held_ids = {id(s) for s in held}
    pool = [s["score"] for s in scored if id(s) not in held_ids]
    for s in held:
        s["risk_answer_floor_held"] = True
        s["risk_answer_lines"] = list(answers[str(s.get("goal_id") or s.get("id") or "")])
    if not pool:
        return scored
    target = round(max(pool) + float(config.get("margin", 0.5)), 2)
    lift = round(target - min(s["score"] for s in held), 2)
    if lift <= 0:
        return scored  # the held rows already clear the pool by the margin
    for s in held:
        s.setdefault("raw", {})["risk_answer_floor_pre_score"] = s["score"]
        s["score"] = round(s["score"] + lift, 2)
        s.setdefault("breakdown", {})["risk_answer_floor"] = lift
    return scored


def candidate_sort_key(x):
    """Sort key for the final candidate ranking: highest score first, then MOST
    OVERDUE first among equal scores, then lower aspiration id, then lower goal
    id. Non-recurring rows carry recurring_overdue_ratio 0.0, so their relative
    order is byte-identical to the old (-score, aspiration_id, goal_id) key;
    only a tie that INCLUDES a recurring row moves, and it moves toward the
    stalest row — the same ordering apply_drain_lane already uses.

    The overdue term exists because apply_substantive_demotion writes
    `score = cap` onto EVERY non-exempt recurring row above the cap, so the tie
    it produces is by construction all-recurring and the rows' ordering
    information is gone by the time the sort runs (apply_drain_lane's docstring
    says the same of the urgency cap). Under the old key that cluster was
    ordered by aspiration-id STRING — unrelated to staleness, and a fixed
    penalty on high-numbered aspirations. Measured 2026-08-17 (alpha,
    the g-306-284 stall): the reducer-only worker-ref drain lane (interval 8h)
    carried the HIGHEST pre-demotion score of all ~1150 candidates in four
    consecutive selector runs (15.45-16.02 vs a top substantive of
    13.36-14.16), was demoted to the cap every time, and then sorted LAST of
    the tied cluster in every run because "asp-306" > "asp-115" — behind rows
    0.8x overdue while it stood at 1.7x. It went 22h unpicked while its
    dependents (g-115-6466, g-115-6471, g-115-6472) waited on the merge.
    """
    return (
        -x["score"],
        -float(x.get("recurring_overdue_ratio") or 0.0),
        x["aspiration_id"],
        x["goal_id"],
    )


def _drain_lane_state_path(agent_dir):
    return None if agent_dir is None else agent_dir / "session" / "drain-lane-state.json"


def read_drain_lane_state(agent_dir):
    """Read the persisted lane cadence counter. Fail-open to a fresh counter."""
    p = _drain_lane_state_path(agent_dir)
    if p is None:
        return {}
    try:
        with open(p, "r", encoding="utf-8") as fh:
            v = json.load(fh)
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def write_drain_lane_state(agent_dir, state):
    """Atomically persist the lane cadence counter (tempfile + os.replace, the
    same durability pattern as write_scorer_verdict). FAIL-OPEN: a write failure
    is swallowed to stderr. Worst case the counter does not advance, which makes
    the lane fire LESS often — the safe direction for an anti-flood guard."""
    p = _drain_lane_state_path(agent_dir)
    if p is None:
        return
    # (d): a cross-agent probe must not advance a partner's cadence
    # counter — that CONSUMES the partner's next real drain-lane slot. The
    # READ above is deliberately left alone: suppressing only the write keeps
    # the probe's returned ordering identical to what the agent itself would
    # see, so the measurement stays faithful while the side effect stops.
    if not _agent_is_resident():
        _suppress_cross_agent_write("drain-lane state")
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".drain-lane-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
        except Exception:
            try:
                os.unlink(tmp)
            except Exception:
                pass
            raise
    except Exception as e:  # pragma: no cover - defensive
        print(f"[goal-selector] drain-lane state write failed "
              f"({type(e).__name__}: {e})", file=sys.stderr)


def _drain_lane_picks_path():
    """Where a drain-lane pick is counted ().

    One day-stamped file under world/telemetry: coordination_merge line-unions
    that pattern across boxes, and rotating by day bounds the object without
    ever removing a line. `GOAL_SELECTOR_LANE_PICKS_PATH` lets a test point it
    elsewhere.
    """
    override = os.environ.get("GOAL_SELECTOR_LANE_PICKS_PATH")
    if override:
        return Path(override)
    return (Path(WORLD_DIR) / "telemetry"
            / f"drain-lane-picks-{datetime.now():%Y-%m-%d}.jsonl")


def _count_drain_lane_pick(row):
    """Append one drain-lane pick row. Fail-open: telemetry never breaks
    selection.

    A probe counts nothing (its pick is not persisted either). Under pytest the
    live file is left alone unless the test names a destination, so a suite
    never writes fixture picks into the evidence (the _anomalies_write_refused
    rule).
    """
    if not _agent_is_resident():
        return
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get(
            "GOAL_SELECTOR_LANE_PICKS_PATH"):
        return
    try:
        locked_append_jsonl(_drain_lane_picks_path(), row)
    except Exception as e:
        print(f"[goal-selector] drain-lane pick not counted "
              f"({type(e).__name__}: {e})", file=sys.stderr)


def apply_drain_lane(scored, config, agent_dir):
    """Bounded drain lane (; decision (b)).

    REORDERS the already-sorted list so ONE genuinely-starved recurring goal
    takes the top slot, at most once per K invocations. Returns the promoted
    row, or None.

    WHY REORDER AND NOT RESCORE. Two clamps downstream of recurring_urgency each
    flatten distinct overdue ratios onto a single value — the urgency cap
    (g-115-4047: 16/21 starved rows spanning 5.1x-78.7x all land on +3.20) and
    apply_substantive_demotion's `score = cap` above (g-115-4045). So no
    score-side change can restore drain ORDERING; the information is already
    gone by the time the sort runs. Keying on overdue ratio here, after the
    sort, bypasses both clamps. It also makes acceptance bucket 3 true by
    construction: this function never writes `score`, so every non-lane pick is
    byte-identical to pre-lane behavior.

    ELIGIBILITY reuses overdue_exemption_level — the SAME predicate FW-1
    demotion-exemption and the g-115-4018 saturation relief consume — so the
    three mechanisms cannot drift apart. Mind the scale: that predicate compares
    the SELECTOR's overdue_ratio = (age - interval)/interval, which is exactly
    1.0 LOWER than the ratio recurring-starvation-check headlines (age/basis).
    Authoring an eligibility expectation from the detector's number is
    guard-2004's third trap, and it already bit this goal's own acceptance
    criteria: two of the five rows originally listed as past-exempt measured
    4.57 and 4.76 on this scale and are NOT eligible.

    CADENCE counts selector INVOCATIONS, not wall-clock iterations. An ad-hoc
    diagnostic run therefore advances the counter. That is deliberate and
    stated rather than engineered around: the guarantee is "at most one lane
    pick per K invocations", which still bounds the flood, and the alternative
    (an iteration id the selector does not own) would couple this to loop state
    it cannot see.

    Existing filters are untouched — blocked/deferred/claimed/intended_agent
    routing all still apply upstream, so the lane can only promote a row that
    was already a legitimate candidate for THIS agent.

    ONE FILTER IS ADDED AND IT IS ROLE-AWARE (g-115-8865): a reducer-only row is
    excluded unless the running Body is a confirmed reducer. That is the single
    exception to this lane's role-blindness, and the body comment at the
    eligibility predicate carries the argument for why it must live here and not
    in the role-aware floor downstream (which yields to this lane's hoist and so
    can never reach the case).
    """
    if not scored or not config.get("drain_lane_enabled", True):
        return None
    k = int(config.get("drain_lane_interval_iterations") or 0)
    if k <= 0:
        return None  # non-positive K disables the lane rather than dividing by it

    state = read_drain_lane_state(agent_dir)
    try:
        since = int(state.get("invocations_since_pick") or 0)
    except Exception:
        since = 0
    since += 1

    #  outcome (a): a live pull_signal is an INDEPENDENT admission to
    # this lane, ORed with the time-keyed exemption above it. This is the
    # design's FIRST option ("treat a recurring goal with a live pull_signal as
    # fully overdue-exempt"), and it belongs HERE rather than in
    # overdue_exemption_level: that helper takes (ratio, interval_hours, config)
    # and never sees the goal, which is why the exemption was previously read as
    # unshippable. The CALL SITE has the row, so no signature change is needed.
    #
    # WHY NOT A BIGGER / RELATIVE SCORE BOOST, the spec's other option. Measured
    # on this queue 2026-08-28 (1372 candidates): exploration noise spans
    # 0.010-1.220, so score-side lift is a max-of-N lottery (guard-1895), and
    # sizing a boost against `top_sub` inherits ONE noise draw into a bound that
    # is then ASSIGNED to a whole cohort — the same shape guard-1895 measured as
    # strictly worse than leaving it noisy, plus the  collapse where
    # every lifted row lands on one value and intra-cohort order degenerates to
    # alphabetical. This lane REORDERS and never writes `score`, so it bypasses
    # the lottery and both clamps entirely, which is guard-1895's own prescribed
    # remedy: remove the item from the competition rather than try to win it.
    def _pull_live(s):
        return pull_signal_live_age_hours(
            s.get("pull_signal"), PULL_CONFIG) is not None

    # ROLE GATE (). Every other filter in this lane is role-blind
    # because selection itself is (LIFECYCLE_DISPOSITIONS["select"]), and that is
    # correct for all of them EXCEPT this one: a reducer-only row hoisted to
    # index 0 for a WORKER Body is not merely mis-ranked, it is an affirmative
    # instruction to claim work the goal's own description orders the worker to
    # release -- emit_drain_lane_banner says verbatim "This IS the sanctioned top
    # pick -- claim it without a deviation code". Measured twice on :
    # a release_negative on a fleet box 2026-08-31, and a worker relay 2026-09-03.
    #
    # WHY HERE AND NOT IN apply_reducer_only_floor, WHICH IS ALREADY ROLE-AWARE.
    # That floor yields to any prior hoist (`if prior_hoist_fired: yielded`), so
    # the one path that knows about roles defers to the one that does not, and a
    # role fix applied only there cannot reach this case. Gating the lane is what
    # makes the two complementary rather than competing: an excluded row is not
    # lost, it simply stops jumping the queue for a Body that cannot run it, and
    # for a genuine reducer the floor is the mechanism built to hoist it.
    #
    # ONLY A CONFIRMED REDUCER KEEPS THEM, mirroring the floor's own posture
    # ("only ROLE_REDUCER proceeds; a worker, an observer session and an unbound
    # ad-hoc run all fall out"). The asymmetry is deliberate and it is the whole
    # argument: excluding costs at most one deferred drain hoist on a row that
    # still competes normally on score, while including costs a claim that must
    # be released and re-selected. `_reducer_policy_inputs` is itself fail-open
    # (it swallows its own I/O errors and returns empty strings), and empty
    # signals resolve to ROLE_UNKNOWN -- which excludes, the safe direction.
    #
    # THE GOAL FIELD ONLY. `is_reducer_only_row` reads `executable_by_role` off
    # the SCORED ROW, so this stays DATA, not a role module, and the
    # test_selection_stays_role_blind fence (this file must never name the
    # worker-side eligibility module) is untouched -- see the same note in
    # apply_reducer_only_floor.
    #
    # SOURCE GATE (). The gate above is FIELD-KEYED, and a field a goal
    # never set is not a field a goal set to the safe value: an agent-queue goal
    # (source='agent') carries NO executable_by_role, so is_reducer_only_row
    # answers False and the role gate lets it through -- yet it is unclaimable
    # by a non-reducer Body BY SOURCE, because the agent queue sits behind the
    # DDB runner claim that EVERY worker Body structurally lacks (init-world.sh,
    # : "it is every worker Body, always"). Measured twice: the
    # 2026-09-07 relay (a worker box) saw this lane hoist  (score 10.42,
    # source=agent) to index 0 over a 21.86 scorer pick, the banner waive the
    # deviation code, and aspirations-claim.sh refuse it no_claim; re-measured
    # on a live worker Body 2026-09-26 (this session): the lane state
    # file read last_pick_goal_id=, role=worker,
    # role_excluded_reducer_only=0 -- the field-keyed gate excluded nothing.
    # Same shape as the reducer-only defect, one field wider: the banner
    # "claim it without a deviation code" over work the claim endpoint will
    # refuse on EVERY non-claim-holding box, for EVERY agent-queue goal.
    # Excluding is the reducer-only gate's own argument applied: a kept-out row
    # still competes on score and the REDUCER (the only Body that holds the
    # claim) still gets its lane hoist; including costs a claim that is refused
    # by construction. Same DATA, not role module: `source` is on the SCORED
    # ROW (the score_goal emission, -era merged queue), and
    # test_selection_stays_role_blind stays untouched.
    _role = reducer_selection_policy.role_of(*_reducer_policy_inputs(agent_dir))
    _skip_reducer_only = (_role != reducer_selection_policy.ROLE_REDUCER)
    # COUNTS ROWS ACTUALLY KEPT OUT, NOT ROWS MERELY PRESENT. The first cut
    # counted every recurring reducer-only row, which overstates: a row that is
    # neither overdue-exempt nor pulled was never lane-eligible, so excluding it
    # changed nothing. A counter that reports exclusions which did not happen is
    # the guard-1760 shape -- it makes the gate LESS falsifiable, which is the
    # opposite of why this field exists. Computed below, after the eligibility
    # test it must agree with. `_source_excluded` obeys the same discipline for
    # the source gate (); a row excluded by BOTH gates is counted once,
    # under the field gate, which is checked first.
    _role_excluded = 0
    _source_excluded = 0

    def _lane_admissible(s):
        """Everything the lane asks EXCEPT the role and source gates -- factored
        so the exclusion counters are computed against the same test, and cannot
        drift from it. (g-306-514 widened the comment from 'the role gate'.)"""
        return bool(s.get("recurring")) and (
            overdue_exemption_level(
                float(s.get("recurring_overdue_ratio") or 0.0),
                float(s.get("recurring_interval_hours") or 0.0),
                config,
            ) >= 1.0
            or _pull_live(s)
        )

    admissible = [s for s in scored if _lane_admissible(s)]
    if _skip_reducer_only:
        # FIELD GATE FIRST (): exclude rows that DECLARE they are
        # reducer-only. Checked first so a row removed by BOTH gates is counted
        # here, not under the source gate below.
        after_role = [s for s in admissible
                      if not reducer_selection_policy.is_reducer_only_row(s)]
        _role_excluded = len(admissible) - len(after_role)
        # SOURCE GATE (): an agent-queue row (source='agent') is
        # unclaimable by a non-reducer Body BY SOURCE -- the DDB runner claim
        # every worker Body structurally lacks -- yet it carries NO
        # executable_by_role, so the field gate above let it through. Same
        # defect shape, one field wider. Only rows that SURVIVED the field gate
        # are counted here, so the two counters partition the exclusions.
        eligible = [s for s in after_role if s.get("source") != "agent"]
        _source_excluded = len(after_role) - len(eligible)
    else:
        # A confirmed reducer holds the runner claim, so it can claim
        # agent-queue rows: BOTH gates are skipped and the lane is unchanged.
        eligible = admissible

    picked = None
    if eligible and since >= k:
        # MOST overdue first; deterministic tiebreak mirrors the main sort so a
        # tie can never reorder run-to-run.
        # PULLED FIRST, then most-overdue. A pull says the dependency this goal
        # exists to consume has ARRIVED; an overdue ratio says only that time has
        # passed. A pulled goal is typically NOT overdue (ratio 0.0), so without
        # this key it would sort LAST among eligible rows and never take the slot
        # it was just admitted to — admission without ordering is a no-op.
        # The cadence bound (`since >= k`) is deliberately NOT bypassed: it is
        # the anti-flood guarantee, and one lane pick per K invocations still
        # bounds a producer that sets many signals.
        eligible.sort(key=lambda s: (
            0 if _pull_live(s) else 1,
            -float(s.get("recurring_overdue_ratio") or 0.0),
            str(s.get("aspiration_id") or ""),
            str(s.get("goal_id") or ""),
        ))
        picked = eligible[0]
        if scored[0] is not picked:
            scored.remove(picked)
            scored.insert(0, picked)
        picked["drain_lane_pick"] = True
        since = 0

    write_drain_lane_state(agent_dir, {
        "invocations_since_pick": since,
        "k": k,
        "eligible_count": len(eligible),
        "role": _role,
        "role_excluded_reducer_only": _role_excluded,
        # : the source gate's own counter, with the same
        # "excluded, not merely present" discipline as its field-gate sibling --
        # the state file must make the new gate falsifiable without re-running
        # the selector, exactly as  required of the first one.
        "source_excluded_agent_queue": _source_excluded,
        "last_pick_goal_id": (picked or {}).get("goal_id") or state.get("last_pick_goal_id"),
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    })
    if picked is not None:
        # : what this slot went to, and which eligible rows it went
        # ahead of. `eligible` holds only overdue-exempt or pulled rows, so a
        # passed-over row that is not pulled is overdue by construction.
        passed_over = [s for s in eligible[1:] if not _pull_live(s)]
        ratio = float(picked.get("recurring_overdue_ratio") or 0.0)
        _count_drain_lane_pick({
            "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "agent": AGENT_NAME,
            "role": _role,
            "k": k,
            "picked": picked.get("goal_id"),
            "picked_pulled": _pull_live(picked),
            "picked_exempt": overdue_exemption_level(
                ratio, float(picked.get("recurring_interval_hours") or 0.0),
                config) >= 1.0,
            "picked_ratio": ratio,
            "eligible": len(eligible),
            "passed_over_unpulled": len(passed_over),
            "passed_over_ids": [s.get("goal_id") for s in passed_over[:5]],
        })
    return picked


def emit_drain_lane_banner(picked, eligible_count, since, k):
    """stderr-only (stdout JSON is what the orchestrator parses). Says WHY the
    top pick is not the scorer's, so the LLM does not read a lane pick as a
    scoring anomaly. Silence when the lane did not fire is deliberate: a banner
    on every quiet iteration would train the reader to skip it."""
    if picked is None:
        return
    # : the waiver clause below is CONDITIONAL on the goal's own role
    # declaration. It read "claim it without a deviation code" unconditionally,
    # and that sentence was measured instructing worker Bodies onto reducer-only
    # goals FOUR times ( /replay on a fleet box 2026-08-10; , which
    # pushes main; and twice since). A banner that waives the deviation code is
    # the strongest claim-permit the selector emits, so emitting it over a
    # reducer-only row actively defeats the role fence rather than merely
    # failing to help.
    #
    # THIS IS NOT ROLE-CONDITIONAL BEHAVIOR and does not touch guard-2783 /
    # LIFECYCLE_DISPOSITIONS["select"]: the branch reads a FIELD ON THE GOAL
    # (via the same pure predicate apply_reducer_only_floor already uses), never
    # who is reading. Both roles get byte-identical bytes out of this function
    # for the same row; the reducer reads "not yours to waive" as "mine", the
    # worker as "not mine". The routing decision stays with the reader, which is
    # exactly where the fence puts it.
    reducer_only = reducer_selection_policy.is_reducer_only_row(picked)
    # : the SAME waiver hazard on the ROUTING field. The clause above
    # is conditional on the goal's role declaration; it was UNCONDITIONAL on
    # intended_agent, so this banner printed "claim it without a deviation code"
    # over a row routed to a LIVE peer. Measured 2026-09-21 (zeta, Linux
    # 6.8.0-139-generic): in one 2418-candidate pool, 106 rows were routed away
    # and exactly ONE carried drain_lane_pick — and it was the only one anything
    # told the reader to claim. The other 105 sat inert as ordinary candidates
    # the reader abstains from, which is the DESIGNED posture: the selector
    # surfaces sibling-routed rows on purpose and leaves the fence to the
    # reader. This lane is the only path that turns such a row into a
    # claim-permit, so the fence must be restated HERE or it is silently waived
    # — and guard-2256 ("CLAIM the goal the sidecar names ... do NOT reach for a
    # deviation code") reads this sentence as its premise.
    #
    # WORDING, NOT EXCLUSION — deliberately the  shape rather than the
    #  one. Dropping the row from lane ELIGIBILITY would also drop the
    # idle-reallocation case (a goal re-surfaced because its target went idle),
    # whose entire rescue IS the hoist: such a row scores low, so without the
    # slot it never resurfaces. Rewording costs that case nothing and still
    # removes the wrong instruction. Whether the hoist should ALSO be withheld
    # is a starvation-policy question, not a correctness one; it is tracked on
    #  with the tradeoff named.
    routed_away = not _strategic_focus_claimable(picked, AGENT_NAME)
    if reducer_only:
        closing = (
            "This IS the sanctioned lane pick, but it declares "
            "executable_by_role='reducer': the deviation code is NOT waived for a "
            "Body whose role does not match, and a WORKER Body must NOT claim it — "
            "leave it for the reducer and take the next candidate."
        )
    elif routed_away:
        # CORRECTED 2026-09-22 (, zeta). The clause this
        # replaces said "you must NOT claim it — abstain (locus-gated)". That
        # was WRONG, and it inverted the mechanism it meant to protect.
        #
        # A routed-away row cannot reach `scored` by accident. collect_candidates
        # drops every goal whose intended_agent routes away UNLESS
        # the reallocation escape opens — owner idle, or () the goal is
        # a RECURRING one stranded past realloc_overdue_ratio on a live-but-busy
        # owner — and unclaimed, and not owner-scoped. collect_blocked mirrors
        # the identical conjuncts (kept in sync by guard-4622), so a
        # routed-away goal is in exactly one of the two lists. THEREFORE: if this
        # row is in the pool at all, its escape opened, and it is here precisely
        # so a running Body can rescue it.
        #
        # Telling that Body to abstain restores the starvation  was
        # built to end: a cadence-stranded goal's owner can NEVER rank it (its
        # recurring_urgency is already pinned at the urgency_max clamp, so no
        # further waiting raises it), which is why "the remedy had to be manual".
        # Surfacing the goal at rank #1 and then instructing every reader to
        # leave it for the owner is strictly worse than not surfacing it — it
        # consumes the one lane slot AND produces no rescue.
        #
        # CORRECTED AGAIN 2026-09-23 (, echo): the claim is
        # CLEAN, so the waiver holds and no --cross-lane ceremony applies. The
        # daemon claim endpoint, the path aspirations-claim.sh takes, has called
        # gates.reallocation_exempt since 2026-09-05 (b2900bcc69, ):
        # 37 of 55 decisions logged 09-05..09-23 were passes (13 via the cadence
        # door), none needing an override. The "zero production callers"
        # reading searched aspirations.py (the update-goal CLI mirror) and this
        # file, never mind_api/src. What DID refuse a rescue was the update-goal
        # takeover guard on the Phase 4 in-progress write; its lane axis now
        # abstains for the claim's holder. And --cross-lane was worse than
        # unneeded: it is an audited BYPASS of the claim-time re-check, the one
        # check that notices an escape that closed after selection.
        closing = (
            "This IS the sanctioned lane pick and it IS yours to claim — claim "
            "it without a deviation code and WITHOUT --cross-lane. It declares "
            "intended_agent='{ia}' and reached your pool ONLY because its "
            "reallocation escape opened (owner idle, or recurring and "
            "cadence-stranded on a busy owner); the claim re-checks that escape "
            "(gates.reallocation_exempt) and grants it with no override. If the "
            "claim is refused (cross_lane_refused), the escape closed after "
            "selection: take the next candidate, do not force it. Do NOT abstain "
            "for the owner, who structurally cannot rank it."
            .format(ia=picked.get("intended_agent"))
        )
    else:
        closing = (
            "This IS the sanctioned top pick — claim it without a deviation code."
        )
    print(
        "[goal-selector] DRAIN-LANE: promoted {gid} to top — recurring goal "
        "{r:.2f}x overdue on the SELECTOR scale ((age-interval)/interval), past the "
        "exemption bar, and {n} eligible row(s) were starved. Scores are UNCHANGED; "
        "only ordering moved, for this one slot, at most once per {k} invocations. "
        "{closing}".format(
            gid=picked.get("goal_id"), r=float(picked.get("recurring_overdue_ratio") or 0.0),
            n=eligible_count, k=k, closing=closing),
        file=sys.stderr,
    )


def _strategic_focus_claimable(s, agent_name):
    """Rows this agent may claim with no lane ceremony, which the directive
    floor may spend its one slot on. The ONE predicate behind the floor,
    emit_strategic_focus_banner, the drain banner's routed-away clause and the
    reducer-only floor's nominee filter (g-115-10686).

    The lane test is routes_away_from, the claim path's own test, not a
    vocabulary tuple (g-115-10593). The tuple `(None, "", "either", agent_name)`
    was strictly narrower: an intended_agent OUTSIDE the live vocabulary (a
    retired agent, the cycle-detector's "any") routes nowhere, so the claim
    path accepts it outright (g-115-3482), yet the tuple called it routed away
    and the drain banner prescribed a lane ceremony the claim does not need.

    Reallocation rescues (routed away, in the pool only because their escape
    opened) stay OUT, deliberately. The claim path grants them
    (gates.reallocation_exempt, g-115-3492), but that predicate cannot see
    HOST-pinned work (is_owner_scoped_goal's SCOPE NOTE, g-115-5978), and a
    floor hoist passes the claim chokepoint with no deviation code. Measured:
    g-326-188 was idle-door rescued 2026-09-21 and released the same day
    because it needs its owner's GUI-tool host. A rescue reaches index 0
    through the drain lane or its own score, never through the floor.
    """
    return (bool(s.get("routed_to_me"))
            or not routes_away_from(s.get("intended_agent"), agent_name))


def split_reducer_bound(rows, agent_dir):
    """Partition nominee rows into (kept, counts) for the Body selecting here.

    The ONE role gate behind every row a hoist or banner names that is not the
    scorer's own pick: apply_strategic_focus_floor, emit_strategic_focus_banner
    and apply_owned_redetection_floor (g-115-13107). Such a row reaches index 0
    with "claim it without a deviation code" on it, the claim-permit the drain
    lane's role gate (g-115-8865) already withholds. A Body that is not a
    confirmed reducer must not be handed (a) a row that DECLARES itself
    reducer-only (`executable_by_role`) or (b) a row a Body recently declined on
    role grounds (`role_release_at`, from release_negatives: the evidence where
    nobody stamped the goal). A reducer keeps both; they are its work.

    Only a CONFIRMED reducer keeps them, as in the drain lane: a worker, an
    observer session and an unbound run all exclude. An excluded row still
    competes on score; an included one costs a claim that is released and
    re-selected. DATA-keyed: both predicates read the scored row, so this file
    still never names the worker-side eligibility module
    (test_selection_stays_role_blind).

    `counts` partitions the rows kept out, reducer-only first (a row that is
    both counts once), and covers only the rows passed in, so a caller that has
    applied its other filters reports exclusions that happened, not rows that
    were merely present.
    """
    counts = {"reducer_only": 0, "role_released": 0}
    role = reducer_selection_policy.role_of(*_reducer_policy_inputs(agent_dir))
    if role == reducer_selection_policy.ROLE_REDUCER:
        return list(rows), counts
    kept = []
    for s in rows:
        if reducer_selection_policy.is_reducer_only_row(s):
            counts["reducer_only"] += 1
        elif reducer_selection_policy.is_role_released_row(s):
            counts["role_released"] += 1
        else:
            kept.append(s)
    return kept, counts


BOARD_DECISIONS_PATH = WORLD_DIR / "board" / "decisions.jsonl"


def _decisions_record(ref, base=None):
    """The record `ref` on the decisions channel, or None ().

    Reads through the same seam as _coord_paths, so a segmented channel is read across its
    files, and parses only the lines that name the id. A line that does not parse, or a file
    that cannot be read, costs that line or file and never raises: the caller then reads
    None and ignores the marker, which is the safe direction."""
    p = Path(base) if base is not None else BOARD_DECISIONS_PATH
    try:
        paths = channel_paths(p.parent, p.stem, include_archive=False)
    except Exception:  # pragma: no cover - fail-open; the marker is then ignored
        paths = []
    if not paths and p.exists():
        paths = [p]
    needle = f'"{ref}"'
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if needle not in line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict) and rec.get("id") == ref:
                        return rec
        except OSError:
            continue
    return None


def _owner_approved_rows(scored, now=None):
    """(approved, ignored) for the pool (): the rows whose owner_approval marker
    the floor honors, and {goal_id: why} for each marker it does not.

    A pool with no marker returns ([], {}) before any board, config or clock read. An
    ignored marker prints ONE stderr warning and its goal stays exactly where the scorer put
    it: a marker only ever adds a goal to the floor's nominees (_owner_approval.py has the
    shape, the lapse and the record check). Never raises."""
    approved, ignored = [], {}
    try:
        carriers = [s for s in scored if s.get("owner_approval")]
        if not carriers:
            return approved, ignored
        ttl_days = _owner_approval.DEFAULT_TTL_DAYS
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "_config_overlay", Path(__file__).parent / "_config_overlay.py")
            overlay = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(overlay)
            _oa = overlay.merged_config("aspirations.yaml").get("owner_approval", {})
            if isinstance(_oa, dict) and _oa.get("ttl_days") is not None:
                ttl_days = int(_oa["ttl_days"])
        except Exception:  # noqa: BLE001 - advisory input, keep the default
            pass
        when = now or datetime.now()
        for s in carriers:
            ok, why = _owner_approval.verdict(
                s["owner_approval"], _decisions_record, when, ttl_days)
            if ok:
                approved.append(s)
            else:
                ignored[s.get("goal_id")] = why
                print(f"[goal-selector] WARN: the owner_approval on {s.get('goal_id')} is "
                      f"ignored, so the goal competes as before: {why}", file=sys.stderr)
    except Exception as e:  # pragma: no cover - fail-open guard
        print(f"[goal-selector] owner_approval read skipped "
              f"({type(e).__name__}: {e})", file=sys.stderr)
    return approved, ignored


def apply_strategic_focus_floor(scored, agent_name, drain_lane_fired=False,
                                agent_dir=None, deadline_held=False,
                                risk_answer_held=False):
    """Hard selection-time floor for the standing user directive ().

    REORDERS so ONE directive-lane goal takes the top slot whenever that lane
    has a POOL-ELIGIBLE candidate and the scorer did not already put one there.
    Returns (picked_row_or_None, status_dict). Like apply_drain_lane it never
    writes `score`, so every non-floor pick stays byte-identical to pre-floor
    behavior and the change is a pure reordering of one slot.

    WHY A FLOOR AND NOT A LARGER BOOST. strategic_focus_boost is raw 1.0 x
    WEIGHTS["directive_boost"] 1.5 = +1.5 final. Measured on this queue
    2026-08-29 (alpha, uname -r 6.8.0-137-generic, 1329
    candidates): the deterministic score span is 11.60..5.59 and the deficit
    from the lowest directive-eligible row to the top is 4.41, against an
    exploration_noise width of 1.22 applied to 1327 of 1329 rows. A +1.5 scalar
    cannot close 4.41. [Correction 2026-09-29, g-115-11317: the 1.5 above was
    the seed default copied from a stale comment. This deployment ran the weight
    at 3.0 from the owner's 2026-08-28 restore on, so the in-lane boost that day was
    +3.0 final; +3.0 cannot close 4.41 either, and the conclusion stands.]
    guard-1895 rule (2): an intervention sized below the
    contested band changes almost nothing WHILE LOOKING LIKE A FIX, and its
    corollary names the structurally correct remedy — remove the item from the
    competition rather than try to win the lottery. That is this function. The
    scalar is left exactly as it is; emit_strategic_focus_banner's docstring
    already refuses to raise it, with reasons, and this does not re-litigate it.

    WHY IT READS THE POOL AND NOT THE QUEUE — the load-bearing constraint, and
    the one a literal reading of the spec gets wrong. The goal says "whenever a
    boosted lane has executable, unclaimed work"; evaluated against the QUEUE
    that promotes work this agent must not do. Measured the same day: of 68
    executable, unclaimed, undeferred goals in the directive's lanes, 46 were
    routed_to_agent (peer agents), 12 sat behind a future-dated hypothesis gate
    (2026-08-31..09-15), 2 were deferred, and 8 reached the ranked pool. Hoisting
    from the queue would have promoted another agent's host-bound GUI-tool work
    (a domain guardrail forbids running it off-host) or a goal gated 17 more days.
    `scored` is the post-filter set, so the floor can only ever promote work this
    agent is genuinely permitted to take. It cannot resurrect a filtered goal —
    and it must not pretend to; see emit_strategic_focus_inert_banner.

    WHY IT DEFERS TO A LIVE DRAIN-LANE PICK. Both hoist to index 0, so whichever
    runs last wins. The drain lane fires at most once per K invocations to rescue
    a recurring goal that would otherwise starve permanently; displacing it
    re-starves exactly what it just saved — guard-2331 direction B, where
    stealing a correction defers it another full K-cycle. The floor carries no
    cadence bound and can take the very next invocation, so it yields.

    WHY IT ALSO YIELDS TO A HELD HARD-DEADLINE ROW (g-115-11004). apply_deadline_floor
    lifts a goal whose own deadline is within a day above the whole pool. This floor
    would otherwise hoist lane work over it on EVERY call, so while the lane has
    claimable work the lifted goal could never reach the sanctioned top, which is the
    starvation the deadline floor exists to end. The yield lasts only while a held
    row is at the top, i.e. inside the deadline window.

    WHY IT ALSO YIELDS TO A HELD RISK ANSWER (g-306-718). apply_risk_answer_floor lifts
    a goal that answers a line of the program risk list above the pool while that line is
    in trouble, and for the reason just given this floor would hoist lane work over it on
    every call. The yield lasts while a held answer is at the top, i.e. until it is claimed
    or its line reads inside its limit. The status key `yielded_to_risk_answer_floor` is
    sparse: it exists only on that yield.

    NOMINEES ARE FILTERED BY lane_nominee_exclusion, the shared source of the
    directive's exclusion classes (g-115-5354) -- recurring sweeps (clause ii),
    hypothesis-resolution goals (clause i), and owner-PARKED goals. This site
    matters more than the banner's: the banner only ADVISES, whereas a hoist
    here reaches index 0 and write_scorer_verdict then makes the claim
    chokepoint accept it WITHOUT a deviation code, so an excluded goal promoted
    here meets no friction at all.

    ROLE GATE (g-115-13107). A Body that is not a confirmed reducer is never
    handed a reducer-only lane row as the pick: nominees pass through
    split_reducer_bound, which drops rows that declare `executable_by_role:
    reducer` and rows a Body recently declined on role grounds. Before this the
    floor read neither: per the goal's record, g-376-239 (reducer-bound, never
    stamped) was role-released by four worker Bodies in under two hours while
    the floor kept promoting it, and g-363-238 was released a fourth time 2 h
    39 min AFTER it was stamped (that offer's cause is not established).
    `agent_dir` supplies the role signals; left None the Body resolves from the
    environment alone and, unbound, as UNKNOWN, which excludes. The exclusions
    are counted in `status`.

    OWNER APPROVAL (g-378-18048). A goal whose `owner_approval` marker the floor honors
    (_owner_approved_rows) counts as focus work although it sits outside the lanes: it joins
    the nominees and competes with the lane rows by lane_nominee_rank, and a goal the scorer
    already holds at the top is left there (`yielded_to_owner_approval`, which the later
    floors read as a prior hoist). Every exclusion above still applies to it, a marker that
    does not hold is ignored with a warning, and with no marker in the pool this function
    returns exactly what it returned before: the new status keys are sparse.

    Fail-open throughout: never raises, never blocks selection.
    """
    status = {"lanes": [], "pool_lane_rows": 0, "claimable": 0,
              "picked": None, "yielded_to_drain_lane": False,
              "yielded_to_deadline_floor": False,
              "yielded_to_outcome_proof": False,
              "honored_by_merit": False,
              "role_excluded_reducer_only": 0, "role_excluded_role_released": 0,
              "scoped_out": {}}
    if not agent_name or not scored:
        return None, status
    approved, ignored = _owner_approved_rows(scored)
    approved_ids = {id(s) for s in approved}
    if approved:
        status["owner_approved"] = [s.get("goal_id") for s in approved]
    if ignored:
        status["owner_approval_ignored"] = ignored
    try:
        _sf = load_strategic_focus()
        lanes = _sf["aspirations"]
        _scope = _sf.get("scope") or {}
    except Exception as e:  # pragma: no cover - fail-open guard
        print(f"[goal-selector] strategic-focus floor skipped "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return None, status
    status["lanes"] = sorted(lanes)
    if not lanes and not approved:
        return None, status  # no standing directive, or prose names no asp-NNN

    lane_rows = [s for s in scored
                 if strategic_focus_covers(s.get("aspiration_id"), s.get("tags"))]
    status["pool_lane_rows"] = len(lane_rows)
    # A tag-scoped lane (asp-NNN[tag:a,b]) covers only its goals carrying a scope
    # tag. Count that aspiration's pool rows left out for want of one, so the inert
    # banner can say so: 98 such rows once read as "filtered upstream" (2026-11-27).
    for _asp, _tags in sorted(_scope.items()):
        _n = sum(1 for s in scored if s.get("aspiration_id") == _asp
                 and not strategic_focus_covers(_asp, s.get("tags")))
        if _n:
            status["scoped_out"][_asp] = {"rows": _n, "tags": sorted(_tags)}
    lane_ids = {id(s) for s in lane_rows}
    nominees = [s for s in scored
                if (id(s) in lane_ids or id(s) in approved_ids)
                and not lane_nominee_exclusion(s)
                and _strategic_focus_claimable(s, agent_name)]
    # AFTER the other filters, so the counters report rows the role gate itself
    # kept out. `mine` below is left as the scorer's own top pick: this floor
    # does not move it, and the walk judges it.
    nominees, _role_gated = split_reducer_bound(nominees, agent_dir)
    status["role_excluded_reducer_only"] = _role_gated["reducer_only"]
    status["role_excluded_role_released"] = _role_gated["role_released"]
    status["claimable"] = len(nominees)
    if not nominees:
        return None, status  # nothing this agent may take — the inert case

    if drain_lane_fired:
        status["yielded_to_drain_lane"] = True
        return None, status

    if deadline_held:
        status["yielded_to_deadline_floor"] = True
        return None, status

    if risk_answer_held:
        status["yielded_to_risk_answer_floor"] = True
        return None, status

    # Already honored: the scorer's own top eligible pick is lane work.
    mine = [s for s in scored if _strategic_focus_claimable(s, agent_name)]
    if mine and strategic_focus_covers(mine[0].get("aspiration_id"), mine[0].get("tags")):
        # This branch makes no move, so it raises no hoist event: `picked` stays
        # None and a later floor that reads only the pick cannot tell a directive
        # already holding index 0 from no directive at all. Say whether the honor
        # is real. It is real only when the top row is a NOMINEE, i.e. it passes
        # the exclusion filter the hoist applies, so a recurring sweep that merely
        # sits in a lane's aspiration does not stand in for the directive
        # ().
        status["honored_by_merit"] = any(mine[0] is n for n in nominees)
        return None, status

    # An owner-approved goal the scorer already holds at the top needs no move either, and the
    # later floors must not move it: they read this key as a prior hoist ().
    if mine and id(mine[0]) in approved_ids and any(mine[0] is n for n in nominees):
        status["yielded_to_owner_approval"] = True
        status["owner_approval_goal"] = mine[0].get("goal_id")
        status["owner_approval_ref"] = mine[0]["owner_approval"]["ref"]
        return None, status

    # YIELDS TO AN OUTCOME-PROOF PICK: the scorer's top eligible row proves an
    # OPEN outcome in the outcome ledger, the machine-read strategy this prose
    # directive approximates. Hoisting the lane over it would undo the sizing
    # that makes a proving goal outrank a focus-boosted one (aspirations.yaml
    # outcome_alignment). Only while the criterion is active.
    if (mine and outcome_alignment_active()
            and mine[0].get("aspiration_id") in (
                load_outcome_ledger_state().get("lanes", {})
                .get(_outcome_ledger.queue_of_source(mine[0].get("source")), {})
                .get("prove", {}))):
        status["yielded_to_outcome_proof"] = True
        status["outcome_proof_goal"] = mine[0].get("goal_id")
        return None, status

    # Highest PRIORITY nominee, score breaking ties (). This was
    # `nominees[0]` -- the best-SCORED nominee -- which spent the directive's
    # single slot on a lane's LOW rows whenever they out-scored its MEDIUM ones.
    # max() returns the FIRST maximal element and `nominees` preserves the
    # score-sorted order of `scored`, so an all-same-priority set still picks
    # exactly the row `nominees[0]` would have.
    picked = max(nominees, key=lane_nominee_rank)
    if scored[0] is not picked:
        scored.remove(picked)
        scored.insert(0, picked)
    picked["strategic_focus_pick"] = True
    status["picked"] = picked.get("goal_id")
    if id(picked) in approved_ids and id(picked) not in lane_ids:
        status["picked_by_owner_approval"] = True
        status["owner_approval_ref"] = picked["owner_approval"]["ref"]
    return picked, status


def apply_owned_redetection_floor(scored, prior_hoist_fired=False, agent_dir=None):
    """Hard selection-time floor for owned redetection ().

    REORDERS so the most strongly re-detected UNCLAIMED owner goal takes the
    top slot when its progress_note carries live recheck markers from at least
    OWNED_REDETECTION_CONFIG["min_agents"] DISTINCT agents within
    ["window_days"] (defaults 2 / 7 — the goal's own verification threshold).
    Returns (picked_row_or_None, status_dict). Like apply_drain_lane and
    apply_strategic_focus_floor it never writes `score`: non-floor picks stay
    byte-identical to pre-floor behavior.

    WHY A FLOOR AND NOT A SCORE TERM (the whole design of this goal).
    (1) rb-597: a priority bump alone loses to a saturated queue — a score-side
    lift competes, and on this queue the deterministic span is multi-points
    against an exploration_noise width of ~1.22, so a lift sized below the
    contested band "looks like a fix" and does nothing (guard-1895 rule (2)).
    (2) rb-600's force-gate direction: selection-INDEPENDENT removal from the
    competition is the structurally correct remedy — and the drain lane and
    strategic-focus floor already proved this shape twice.
    (3) The signal is EVENT-keyed (distinct agents re-detecting), so it cannot
    be folded into any existing weighted criterion: KNOWN_CRITERIA is a fixed
    manifest (test_goal_selector_weights_contract pins raw-keys == manifest),
    and the recheck marker is not a goal field any weight could read — it is
    a line inside progress_note, parsed by recheck_marker.lift_for (SSOT).

    ELIGIBILITY is deliberately the whole scored pool plus the lift predicate.
    Every row in `scored` has already passed collection's claim/defer/
    capability/intended_agent filters, so "in the pool" means claimable by
    THIS agent; the floor adds exactly one test — the lift. lane_nominee_
    exclusion is NOT reused: it encodes the strategic-focus DIRECTIVE's own
    exclusion classes (recurring sweeps, hypothesis resolution, owner-parked),
    and an owner goal that is itself a routine sweep is precisely the case
    this floor exists to rescue, not to exclude.

    YIELDING: runs after the drain lane and strategic-focus floor and yields
    to either (prior_hoist_fired) — a starving recurring goal or a standing
    user directive outrank this policy — and BEFORE the reducer-only floor,
    whose OWNER DIRECTIVE outranks everything except itself. All four hoists
    write index 0, so whichever runs last wins; the ordering is the contract.
    BEFORE write_scorer_verdict (the call site in cmd_select) for guard-2331's
    reason: without the verdict sidecar recording the hoist, the claim
    chokepoint would REFUSE the promoted goal as unsanctioned divergence.

    ROLE GATE (g-115-13107). Same defect as the strategic-focus floor. A worker
    relay recorded it on that goal: this floor hoisted g-115-13715 (reducer-only
    work, `executable_by_role` null) to the top slot of worker walks for about
    eight hours, with three typed role releases on the record. Lift-eligible
    rows pass through split_reducer_bound, so a Body that is not a confirmed
    reducer is not handed a reducer-only or recently role-released owner. The
    exclusions are counted in `status`. A gated row keeps the
    `owned_redetection_lift` telemetry set above (the finding really was
    re-detected); only the pick is withheld.

    Fail-open throughout: never raises, never blocks selection.
    """
    status = {"eligible": 0, "picked": None,
              "yielded_to_prior_hoist": bool(prior_hoist_fired), "reason": None,
              "role_excluded_reducer_only": 0, "role_excluded_role_released": 0}
    if not OWNED_REDETECTION_CONFIG.get("enabled", True):
        status["reason"] = "disabled"
        return None, status
    if not scored:
        status["reason"] = "no-candidates"
        return None, status
    if prior_hoist_fired:
        status["reason"] = "yielded"
        return None, status
    min_agents = OWNED_REDETECTION_CONFIG.get("min_agents", 2)
    window_days = OWNED_REDETECTION_CONFIG.get("window_days", 7)
    today = date.today()
    eligible = []
    for s in scored:
        note = s.get("progress_note")
        if not note:
            continue
        st = recheck_marker.lift_for(
            note, now=today, min_agents=min_agents, window_days=window_days)
        if st["lift"]:
            # Telemetry on the ROW (same posture as pull_signal passthrough):
            # the banner and the verdict sidecar read it without re-parsing.
            s["owned_redetection_lift"] = {
                "agents_in_window": st["agents_in_window"],
                "min_agents": min_agents,
                "window_days": window_days,
            }
            eligible.append(s)
    eligible, _role_gated = split_reducer_bound(eligible, agent_dir)
    status["role_excluded_reducer_only"] = _role_gated["reducer_only"]
    status["role_excluded_role_released"] = _role_gated["role_released"]
    status["eligible"] = len(eligible)
    if not eligible:
        # Distinct from "no-eligible": rows WERE lift-eligible and the role gate
        # kept them all out of this Body's pick (guard-1760 -- do not report
        # what was declined as what was absent).
        status["reason"] = ("role-gated" if any(_role_gated.values())
                            else "no-eligible")
        return None, status
    # MOST distinct re-detecting agents wins (the strength of the "nothing is
    # taking this" signal); score breaks ties. max() returns the FIRST maximal
    # element and `eligible` preserves the candidate_sort_key order of `scored`,
    # so an all-equal set picks exactly the highest-ranked row deterministically.
    picked = max(eligible, key=lambda s: (
        len(s["owned_redetection_lift"]["agents_in_window"]),
        float(s.get("score") or 0.0),
    ))
    if scored[0] is not picked:
        scored.remove(picked)
        scored.insert(0, picked)
    picked["owned_redetection_pick"] = True
    status["picked"] = picked.get("goal_id")
    status["reason"] = "fired"
    return picked, status


def emit_owned_redetection_banner(picked, status):
    """stderr-only (stdout JSON is what the orchestrator parses) + recorded on
    the verdict sidecar's banners dict (the sidecar backstop, g-115-4296).
    Says WHY the top pick is not the scorer's, so an LLM does not read a floor
    pick as a scoring anomaly. Silence when the floor did not fire is
    deliberate: a banner on every quiet iteration would train the reader to
    skip it (the drain-lane banner's own rule). RETURNS a one-element list
    holding the banner text (or an empty list when the floor did not fire),
    the same list-of-text shape emit_strategic_focus_banner returns, so the
    call site in cmd_select can record it on the verdict sidecar's banners
    dict WITHOUT re-calling this function — a second call would print the
    banner twice (the same reason _sf_inert_warnings is captured, not
    re-emitted)."""
    if picked is None:
        return []
    lift = picked.get("owned_redetection_lift") or {}
    agents = lift.get("agents_in_window") or []
    text = (
        f"[goal-selector] OWNED-REDETECTION FLOOR (g-115-11721): "
        f"{picked.get('goal_id')} is the sanctioned top pick this iteration — "
        f"{len(agents)} distinct agents ({', '.join(agents)}) re-detected the "
        f"finding this goal owns within {lift.get('window_days')} days while it "
        "stayed unclaimed, and the repeat-detection lift applies. This is a "
        "selection hoist (a reordering of the pool's top slot), not a score "
        "change; the goal competes normally on other iterations. Claim it if "
        "it is in your lane.")
    print(text, file=sys.stderr)
    return [text]


def emit_lane_pin_banner(pinned_out_count, agent_name):
    """stderr-only (stdout JSON is what the orchestrator parses) + recorded on
    the verdict sidecar's banners dict (the sidecar backstop, g-115-4296).
    Says that the ranking is NOT the whole queue: `pinned_out_count` goals were
    left out because the claim-time lane-pin gate would refuse them for this
    agent (g-115-10973). Without it a thinned or emptied top-K reads as a quiet
    queue. Silence at zero is deliberate, and it is what keeps every unpinned
    agent's output byte-identical. RETURNS a one-element list holding the banner
    text (or an empty list), the shape the other banner emitters return, so the
    call site records it without re-calling this function (a second call would
    print the banner twice)."""
    if not pinned_out_count:
        return []
    text = (
        f"[goal-selector] LANE PIN (g-115-10973): pinned_out_count={pinned_out_count} "
        f"-- {pinned_out_count} goal(s) are NOT in this ranking because agent "
        f"{agent_name!r} is lane-pinned and the claim-time gate would refuse them. "
        "They stay claimable by the rest of the fleet, and `goal-selector.sh "
        "blocked` lists them (block_reason not_my_lane). The claim-time gate is "
        "unchanged and remains the backstop.")
    print(text, file=sys.stderr)
    return [text]


def _reducer_policy_inputs(agent_dir):
    """The three role signals + the team-state snapshot, read once.

    Separated from the decision so `reducer_selection_policy.decide` stays pure
    and the CALL SITE -- which is where guard-2783 says this class of defect
    actually lives -- is the only thing doing I/O.
    """
    running_sid = ""
    try:
        if agent_dir is not None:
            f = agent_dir / "session" / "running-session-id"
            if f.exists():
                running_sid = f.read_text(encoding="utf-8").strip()
    except Exception:  # pragma: no cover - fail-open guard
        running_sid = ""
    return (os.environ.get("BODY_ROLE"), os.environ.get("MIND_SID"), running_sid)


# The claim gate reads this name; test_scorer_verdict_gate.py pins the two equal.
REDUCER_POLICY_RECORD_FILENAME = "reducer-policy.json"


def _write_reducer_policy_record(status, agent_dir):
    """Record THIS session's reducer-policy run for the claim gate ().

    The gate accepts `--deviation reducer-policy` only for a row this record names, so a
    reducer can take its policy nominee over a hoisted top without force-override.
    Per SESSION, not in the scorer-verdict sidecar: every Body of this agent on a box
    overwrites that one file (guard-6591), and a sibling's run would drop the nominees.
    FAIL-OPEN: with no record the gate refuses the code, as it did before there was one.
    """
    sid = status.get("sid")
    if agent_dir is None or not sid or not agent_dir.is_dir() or not _agent_is_resident():
        return
    try:
        target = agent_dir / SESSIONS_DIRNAME / sid / REDUCER_POLICY_RECORD_FILENAME
        target.parent.mkdir(parents=True, exist_ok=True)
        record = {k: status.get(k) for k in
                  ("ts", "sid", "branch", "nominees", "picked", "yielded", "live_workers")}
        fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".reducer-policy-",
                                   suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False)
        os.replace(tmp, target)
    except Exception as e:  # pragma: no cover - defensive; write must never block
        print(f"[goal-selector] reducer-policy record write error "
              f"({type(e).__name__}: {e})", file=sys.stderr)


def load_compaction_primer(agent_dir):
    """The reducer's live boundary-primer flag for this selector run, or {} ( unit 2).

    REDUCER ONLY, by the system's own role predicate (reducer_selection_policy.role_of, both signals
    required): a worker selects byte-identically to before, and an observer or ad-hoc run (role
    unknown) gets nothing. The flag sits in the agent dir the reducer shares with any co-resident
    Body, so the role test is what keeps a Body's picks off the reducer's flag. FAIL-OPEN: an
    unreadable flag, an unreadable role input or any other error reads {}, and the term then adds
    nothing; a primer must never cost a selection.
    """
    try:
        if agent_dir is None:
            return {}
        role = reducer_selection_policy.role_of(*_reducer_policy_inputs(agent_dir))
        if role != reducer_selection_policy.ROLE_REDUCER:
            return {}
        return compaction_primer.live_flag(Path(agent_dir) / "session") or {}
    except Exception:  # noqa: BLE001 - fail-open by contract
        return {}


def _append_policy_diary(entry, agent_dir):
    """Append ONE reducer_selection_policy row to the execution diary.

    LAZY, GUARDED, FAIL-OPEN -- and every one of those three is load-bearing.
    `execution-diary.py` calls `assert_agent_dir()` at IMPORT time and hard-fails
    when MIND_AGENT is unset, so a module-level import here would crash the
    single most load-bearing component in the fleet in every context that lacks
    it -- tests, ad-hoc runs, any unbound session. Importing inside the function
    means that assertion is only ever reached on a reducer, where the binding
    exists by construction.

    The write goes through `execution-diary.sh`, not by opening the JSONL:
    `bash-store-write-guard.py` maps that store to that script, and the diary is
    append-only shared state. `bash_cmd` is the guard-580-sanctioned way to build
    the argv (never a bare "bash" argv[0]).

    WHY THE DIARY AND NOT THE SIDECAR. `write_scorer_verdict` is atomically
    OVERWRITTEN every run, so it records the current verdict and no history --
    it cannot answer "did the policy fire on the last three iterations", which is
    exactly what this goal asks to be auditable.
    """
    if _probe_refuses("reducer-policy diary"):
        return
    try:
        import subprocess as _sp
        from _runtime_bash import bash_cmd
        _sp.run(bash_cmd(str(CORE_ROOT / "scripts" / "execution-diary.sh"), "append"),
                input=json.dumps(entry), capture_output=True, text=True, timeout=20)
    except Exception as e:  # pragma: no cover - defensive; never block selection
        print(f"[goal-selector] reducer-policy diary append skipped "
              f"({type(e).__name__}: {e})", file=sys.stderr)


def apply_reducer_only_floor(scored, agent_dir, prior_hoist_fired=False,
                             now=None):
    """With enough live workers, hoist reducer-only work to the top ().

    Mirrors apply_strategic_focus_floor exactly: it REORDERS one slot and never
    writes `score`, so every non-floor pick stays byte-identical and the change
    is a pure reordering. Returns (picked_row_or_None, status_dict).

    THE ROLE GUARD IS FIRST AND THE WORKER PATH IS A NO-OP. `role_of` runs before
    anything else and only ROLE_REDUCER proceeds; a worker, an observer session
    and an unbound ad-hoc run all fall out at `decide`'s first branch. That
    preserves LIFECYCLE_DISPOSITIONS["select"] ("A worker selects exactly like
    the reducer -- same scorer, same candidate set"): nothing worker-specific is
    added, and the asymmetry is entirely on the reducer side, which is the
    direction the owner directive asks for.

    YIELDS TO ANY PRIOR HOIST, for the reason apply_strategic_focus_floor already
    records: the drain lane and the strategic-focus floor both write index 0, so
    whichever runs last wins, and this one carries no cadence bound and can take
    the very next invocation. A standing user directive and a starving recurring
    goal both outrank a policy preference.

    AGENT-ONLY ROWS JOIN THE NOMINEES WHEN THE AGENT RUNS NO BODY OF ITS OWN
    (g-115-16562). The threshold counts every agent's workers, but a row routed
    only to this agent, or in its own queue, has none of them as a taker. With no
    live Body of this agent the reducer alone can claim it, so promoting
    reducer-only work over it starved it. Measured on one such reducer over the 7
    days to 2026-11-29: the floor promoted a row on 77 of 169 passes, while five
    HIGH rows routed only to it had waited 24-35 h.

    NEVER BLOCKS SELECTION — but FAIL-OPEN IS THE CALL SITE'S PROPERTY, NOT THIS
    FUNCTION'S. This line read "Fail-open throughout: never raises" until
    2026-09-14 and that was false here: the sentence is inherited from
    apply_strategic_focus_floor (which this function's opening line says it
    mirrors), and that sibling really does carry an `except`. This one does NOT
    — it has `try`/`finally` and no `except`, because the single-exit emit
    (g-306-485) needed `finally` — so an exception PROPAGATES. The caller wraps
    the whole block in `except Exception` and prints a diagnostic; that is where
    the fail-open actually lives, and system behaviour is unchanged. The
    `finally` emit below still runs on the raising path, reading `status` and
    never locals, and test_a_record_is_written_even_when_the_body_RAISES pins
    both halves. If you add an `except` here that test goes red ON PURPOSE:
    swallowing the exception silently removes the caller's diagnostic. Fix this
    docstring, not the test (g-306-484).
    """
    status = {"role": None, "branch": None, "live_workers": 0, "detail": {},
              "reducer_only_rows": 0, "role_released_rows": 0,
              "reducer_only_rows_unclaimable": 0,
              "unclaimable": [], "picked": None, "yielded": False,
              "own_live_workers": None, "agent_only_nominees": 0,
              "nominees": [], "sid": None, "ts": None}

    try:
        body_role, sid, running_sid = _reducer_policy_inputs(agent_dir)
        role = reducer_selection_policy.role_of(body_role, sid, running_sid)
        status["role"] = role
        status["sid"] = sid

        cfg = REDUCER_SELECTION_CONFIG
        # `now` is INJECTABLE and defaults to the wall clock ( follow-up).
        # live_worker_count already takes `now` as a parameter deliberately -- it
        # compares `claimed_at` against a freshness cutoff, so a caller that hardcodes
        # datetime.now() SEVERS that seam and makes every threshold behaviour
        # untestable except against the real clock. It did, and the cost was a TIME
        # BOMB: test_reducer_selection_policy.py anchors its fixture rows to a frozen
        # NOW (2026-09-03 12:00), so rows written as "1 hour ago" aged past the 6h
        # cutoff at ~17:00 that same day and four tests flipped from green to red
        # PERMANENTLY -- 25/25 passing when authored that morning, 4 failing by
        # evening, with no code change between. A date-dependent red reads as a real
        # regression to everyone who meets it later (it cost one reducer a baseline
        # run against a pristine worktree to rule out). Restoring the seam is the
        # module's own pattern, not a new one.
        team_state = _load_team_state_cached() or {}
        at = now or datetime.now()
        status["ts"] = at.strftime("%Y-%m-%dT%H:%M:%S")
        fresh_hours = cfg.get("claim_fresh_hours", 6.0)
        detail = reducer_selection_policy.live_worker_count(
            team_state, at, fresh_hours, exclude_sid=sid)
        status["detail"] = detail
        status["live_workers"] = detail["live"]

        decision = reducer_selection_policy.decide(
            role=role, live_workers=detail["live"], config=cfg)
        status["branch"] = decision.branch
        status["reason"] = decision.reason
        status["threshold"] = cfg.get("worker_threshold")


        if not decision.prefer_reducer_only or not scored:
            return None, status

        # THE GOAL FIELD ONLY. `test_selection_stays_role_blind` forbids this file
        # from naming the worker-side eligibility module AT ALL -- it asserts by raw
        # source grep, so even a comment mentioning it trips the pin, which is why
        # this one does not. The fence is right:
        # LIFECYCLE_DISPOSITIONS["select"] says "there is no worker-specific selection
        # logic and there must not be one", and reaching for that module here would
        # put the WORKER's routing code inside the component both roles run. This
        # floor needs none of it -- `executable_by_role` is a plain field on the goal
        # record, so the selector reads DATA, not a role module, and the fence stands
        # unmodified.
        #
        # CONSEQUENCE, STATED PLAINLY: this is INERT until 's commit
        # (e62c24033) is merged off refs/workers/alpha/2fda1f3e... and goals are
        # stamped -- `executable_by_role` is registered in _goal_fields.py THERE, and
        # writes are gated on registration, so no goal can carry it yet. Shipping the
        # mechanism ahead of its data is the same shape as the close-review gate
        # (), and it is strictly better than making a tested architectural
        # fence go green by deleting it (guard-4618).
        # ROLE-RELEASED ROWS ARE REDUCER WORK TOO (). A worker Body that
        # declines a row with kind role stamps nothing on the goal, so the row is
        # not declared reducer-only, yet every worker walk drops it for a day (or
        # durably after a second worker release). Nominating declared rows only
        # left it with no taker on either side while the floor promoted declared
        # rows over it. split_reducer_bound keeps both for a reducer; so does this.
        floor_rows = [r for r in scored
                      if reducer_selection_policy.is_reducer_only_row(r)
                      or reducer_selection_policy.is_role_released_nominee(r)]
        reducer_only = [r for r in floor_rows
                        if reducer_selection_policy.is_reducer_only_row(r)]
        status["reducer_only_rows"] = len(reducer_only)
        status["role_released_rows"] = len(floor_rows) - len(reducer_only)
        # CLAIMABLE ROWS ONLY (). The count above spans the whole pool,
        # and a routed-away row can be IN it -- the idle-owner and cadence rescue
        # doors in collect_candidates let one through. The claim can then be
        # refused, and release returns the row to pending, so an unfiltered floor
        # hoisted the SAME refused row every iteration. Measured 2026-09-23 (zeta):
        # , intended_agent=alpha, claim -> takeover_refused ->
        # release, while alpha alone held the >= threshold live Bodies. Same
        # predicate as the strategic-focus floor, and so the same rule for
        # rescues: they compete on score, never through a floor. The name is
        # resolved from agent_dir the way AGENT_NAME is; the excluded rows are
        # recorded on EVERY call, zero included (guard-3211), so the diary row
        # shows the filter working.
        agent_name = agent_dir.name if agent_dir else ""
        nominees, skipped = [], []
        for r in floor_rows:
            (nominees if _strategic_focus_claimable(r, agent_name)
             else skipped).append(r)
        status["reducer_only_rows_unclaimable"] = len(skipped)
        status["unclaimable"] = [
            {"goal_id": r.get("goal_id"), "intended_agent": r.get("intended_agent")}
            for r in skipped[:10]]
        # AGENT-ONLY ROWS (): with no live Body of this agent they have
        # no taker but this reducer, so they compete with the reducer-only rows.
        if agent_name:
            status["own_live_workers"] = reducer_selection_policy.live_worker_count(
                team_state, at, fresh_hours, exclude_sid=sid, agent=agent_name)["live"]
        if status["own_live_workers"] == 0:
            agent_only = [r for r in scored
                          if not reducer_selection_policy.is_reducer_only_row(r)
                          and reducer_selection_policy.is_agent_only_row(r, agent_name)
                          and _strategic_focus_claimable(r, agent_name)]
            status["agent_only_nominees"] = len(agent_only)
            keep = {id(r) for r in nominees + agent_only}
            nominees = [r for r in scored if id(r) in keep]  # scored order
        # Recorded before the yield: on a yield they stay claimable over the hoist with
        # --deviation reducer-policy ().
        status["nominees"] = [r.get("goal_id") for r in nominees]
        if not nominees:
            return None, status  # nothing the floor may promote -- the inert case
        if prior_hoist_fired:
            status["yielded"] = True
            return None, status

        picked = nominees[0]  # `scored` is already sorted, so this is the best one
        if scored[0] is not picked:
            scored.remove(picked)
            scored.insert(0, picked)
        picked["reducer_only_pick"] = True
        status["picked"] = picked.get("goal_id")
        return picked, status
    finally:
        # ONE record per call, emitted AFTER status is fully populated. The write
        # used to sit ABOVE all four returns so it could be unconditional -- but
        # `picked` and `yielded` do not EXIST yet at that point, so the row could
        # name the BRANCH and never the CONSEQUENCE. Six consecutive
        # above-threshold iterations were therefore equally consistent with "the
        # reducer took reducer-only work" and with "the floor yielded and
        # something else was picked", and nothing durable told them apart
        # (; measured by zeta 2026-09-14). `finally` keeps the
        # unconditional guarantee the old placement was bought with -- every
        # return path, and an escaping exception too -- while emitting exactly
        # once, late enough to be informative.
        #
        # READ EVERY VALUE OFF `status`, NEVER OFF A LOCAL: on an early raise the
        # locals do not exist, while `status` still carries its initialised Nones.
        if status.get("role") == reducer_selection_policy.ROLE_REDUCER:
            _write_reducer_policy_record(status, agent_dir)
            _append_policy_diary({
                "entry_type": "decision",
                "content": (f"reducer_selection_policy: {status['branch']} "
                            f"({status.get('reason')}) "
                            f"picked={status['picked']} "
                            f"yielded={status['yielded']} "
                            f"unclaimable={status['reducer_only_rows_unclaimable']}"),
                "reducer_selection_policy": {
                    "branch": status["branch"],
                    "live_workers": status["live_workers"],
                    "threshold": status.get("threshold"),
                    "stale_rows_ignored": status["detail"].get("stale"),
                    "undated_rows_ignored": status["detail"].get("undated"),
                    "reducer_only_rows": status["reducer_only_rows"],
                    "role_released_rows": status["role_released_rows"],
                    "reducer_only_rows_unclaimable":
                        status["reducer_only_rows_unclaimable"],
                    "unclaimable": status["unclaimable"],
                    "own_live_workers": status["own_live_workers"],
                    "agent_only_nominees": status["agent_only_nominees"],
                    "picked": status["picked"],
                    "yielded": status["yielded"],
                },
            }, agent_dir)


def emit_reducer_only_floor_banner(picked, status):
    """stderr-only, mirroring emit_strategic_focus_floor_banner -- including the
    'this IS the sanctioned top pick' clause, which is not politeness: once
    write_scorer_verdict records the hoist the claim chokepoint accepts it
    WITHOUT a deviation code, and a hoist the LLM reads as an anomaly gets
    re-litigated into a deviation that is not needed (guard-2331 direction B)."""
    if picked is None:
        if status.get("yielded") and status.get("nominees"):
            print("[goal-selector] REDUCER-ONLY FLOOR: yielded to a prior hoist. To take "
                  "{ids} over the top, claim it with --deviation reducer-policy.".format(
                      ids=", ".join(status["nominees"][:3])), file=sys.stderr)
        return
    own = ""
    if status.get("agent_only_nominees"):
        own = (" This agent runs no live worker Body of its own, so {k} row(s) "
               "only it can claim competed for the slot too.".format(
                   k=status["agent_only_nominees"]))
    if status.get("role_released_rows"):
        own += (" {k} row(s) a worker Body handed back on role grounds "
                "competed for the slot too.".format(
                    k=status["role_released_rows"]))
    print(
        "[goal-selector] REDUCER-ONLY FLOOR: promoted {gid} to top — {n} live "
        "worker Bod(ies) >= threshold {t}, so the reducer steps back from goals "
        "the workers can claim and takes work only it can do.{own} {r} "
        "reducer-only row(s) were in the pool, {u} of them "
        "routed to another agent and skipped. Scores are "
        "UNCHANGED; only ordering moved, for this one slot. This IS the "
        "sanctioned top pick — claim it without a deviation code.".format(
            gid=picked.get("goal_id"), n=status.get("live_workers", 0),
            t=status.get("threshold", "?"), r=status.get("reducer_only_rows", 0),
            u=status.get("reducer_only_rows_unclaimable", 0), own=own),
        file=sys.stderr,
    )


def emit_strategic_focus_floor_banner(picked, status):
    """stderr-only, mirroring emit_drain_lane_banner. Says WHY the top pick is
    not the scorer's, so the LLM does not read the hoist as a scoring anomaly —
    and, critically, states that this IS the sanctioned top pick, because the
    claim chokepoint will accept it without a deviation code once
    write_scorer_verdict has recorded it (guard-2331 direction B: a hoist the
    sidecar does not record makes the goal UNCLAIMABLE)."""
    if picked is None:
        if status.get("yielded_to_owner_approval"):
            print(
                "[goal-selector] STRATEGIC-FOCUS FLOOR: stood down — the scorer's top "
                "eligible pick {gid} is a goal the owner approved by name (decisions record "
                "{ref}), so it already counts as focus work and no lane row was promoted "
                "over it. Scores are UNCHANGED.".format(
                    gid=status.get("owner_approval_goal"),
                    ref=status.get("owner_approval_ref")),
                file=sys.stderr)
        return
    # : say what the role gate kept out, so a reader who expected
    # another lane goal can see it was withheld from THIS Body, not overlooked.
    _a = status.get("role_excluded_reducer_only", 0)
    _b = status.get("role_excluded_role_released", 0)
    kept_out = (
        " {k} other lane row(s) were kept out of the nomination for this Body "
        "(declared reducer-only: {a}; declined on role grounds in the last "
        "{h:g} h: {b}).".format(
            k=_a + _b, a=_a, b=_b,
            h=reducer_selection_policy.ROLE_RELEASE_WINDOW_HOURS)
        if (_a or _b) else "")
    if status.get("picked_by_owner_approval"):
        print(
            "[goal-selector] STRATEGIC-FOCUS FLOOR: promoted {gid} to top — the owner "
            "approved this goal by name (decisions record {ref}), so it counts as focus "
            "work although it is outside the directive's lanes, and it won the nomination "
            "among {n} claimable row(s) by priority, then score.{kept_out} Scores are "
            "UNCHANGED; only ordering moved, for this one slot. This IS the sanctioned top "
            "pick — claim it without a deviation code.".format(
                gid=picked.get("goal_id"), ref=status.get("owner_approval_ref"),
                n=status.get("claimable", 0), kept_out=kept_out),
            file=sys.stderr,
        )
        return
    print(
        "[goal-selector] STRATEGIC-FOCUS FLOOR: promoted {gid} to top — it is "
        "non-recurring work in directive lane {asp}, {n} lane row(s) were "
        "claimable here, and the scorer's top eligible pick was not lane work."
        "{kept_out} Scores are UNCHANGED; only ordering moved, for this one "
        "slot. This IS the sanctioned top pick — claim it without a deviation "
        "code.".format(
            gid=picked.get("goal_id"), asp=picked.get("aspiration_id"),
            n=status.get("claimable", 0), kept_out=kept_out),
        file=sys.stderr,
    )


def emit_strategic_focus_inert_banner(status):
    """The half that was missing, and the reason this goal carried a false
    premise (g-353-55).

    emit_strategic_focus_banner returns [] in SILENCE when the directive's lanes
    contribute no eligible candidate. That silence is indistinguishable from
    "the directive is being honored", and it is why six prior diagnoses read
    DRAINED as OUTRANKED. Its own docstring records the cost: establishing which
    one it was took a hand-run of `goal-selector.sh blocked` and a count of 28
    excluded goals. That hand-diagnosis is what this banner automates.

    Fires only when the directive names lanes AND zero of them reached the
    ranked pool — a state in which BOTH the +1.5 boost and the floor above are
    provably inert, however they are tuned. Measured 2026-08-29 (a fleet box): the
    live directive named asp-363/364/368/369; directive_boost was 0.00 on all
    1329 candidates, not because it was outweighed but because not one lane goal
    was in the pool to receive it.

    Returns the emitted warnings for tests. Never raises."""
    lanes = status.get("lanes") or []
    if not lanes or status.get("pool_lane_rows"):
        return []
    warn = (
        "[goal-selector] ⚠ STRATEGIC-FOCUS INERT: the standing directive names "
        "{n} lane(s) ({lanes}) and ZERO of their goals reached the ranked pool, "
        "so directive_boost applies to nothing and the strategic-focus floor "
        "cannot fire — this iteration's ranking is unaffected by the directive "
        "no matter how it is weighted. This is NOT evidence the lanes are "
        "drained and NOT evidence they were outranked; the goals exist and were "
        "filtered upstream. Run `bash core/scripts/goal-selector.sh blocked` "
        "(a PURE read — guard-2331) and read block_reason to see which. "
        "THEN ASK THE FLEET QUESTION BEFORE CONCLUDING ANYTHING FLEET-WIDE: this "
        "banner describes THIS BOX'S pool, and a lane goal a PARTNER has already "
        "claimed is absent from it for the best possible reason. `blocked`'s row "
        "projection carries no claimed_by, so it cannot answer this — read the "
        "lane's own records (aspirations-query.sh --goal-field id <id> --full) or "
        "the bottlenecks[] block of THAT `blocked` output — NOT of this one: the "
        "bare selector's stdout is a JSON LIST with no bottlenecks key at all "
        "(both emissions live in cmd_blocked; verified 2026-09-22, g-374-64) — "
        "whose cause=READY rows name "
        "the enablers. An enabler that is READY but missing from your pool is "
        "being worked by someone else; that is the directive being SERVED, not "
        "ignored (guard-1007: never mutate it). Do NOT infer a scoring defect, a "
        "missing lane, or a needed directive edit from a one-box empty pool.".format(
            n=len(lanes), lanes=", ".join(lanes))
    )
    for asp, so in sorted((status.get("scoped_out") or {}).items()):
        warn += (" SCOPED LANE: the directive covers {asp} only for goals tagged "
                 "{tags}, and {n} {asp} row(s) ARE in the ranked pool without one, "
                 "so they are not lane rows (not filtered, not outranked).").format(
                     asp=asp, tags=" or ".join(so["tags"]), n=so["rows"])
    if status.get("owner_approved"):
        warn += (" The floor can still promote an owner-approved goal, which counts as focus "
                 "work although it is outside the lanes: {ids}.").format(
                     ids=", ".join(str(g) for g in status["owner_approved"]))
    print(warn, file=sys.stderr)
    return [warn]


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def write_scorer_verdict(scored, agent_dir):
    """Atomically record the scorer's top pick, top-5 and every candidate id to the
    per-agent session verdict sidecar (Scorer Sovereignty Layer B, g-115-2812).

    The claim chokepoint (aspirations-claim.sh -> scorer-verdict-gate.py) reads
    this file to refuse unsanctioned divergence from the scorer's top pick. This
    is a DETERMINISTIC-code writer (never the LLM). tempfile + os.replace gives
    an atomic swap so a concurrent reader never sees a half-written verdict
    (same durability pattern as the loop-state save).

    FAIL-OPEN: any error is swallowed to stderr — a verdict-write failure must
    never block selection output, and the claim gate independently fail-opens on
    a missing/stale verdict, so the worst case of a write failure is that the
    gate simply does not run this iteration.
    """
    if agent_dir is None or not scored:
        return
    # (d): the highest-consequence of the three writes. This file is
    # the claim chokepoint's input, so a cross-agent probe overwriting it aims
    # the partner's NEXT claim at a verdict computed from THIS box's vantage —
    # a scorer-sovereignty refusal on the partner's own legitimate top pick.
    if not _agent_is_resident():
        _suppress_cross_agent_write("scorer-verdict")
        return
    try:
        session_dir = agent_dir / "session"
        session_dir.mkdir(parents=True, exist_ok=True)
        top = scored[0]
        verdict = {
            "top_goal_id": top.get("goal_id"),
            "top_score": round(float(top.get("score") or 0.0), 4),
            "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            # Every Body of this agent on this box writes this one file, so the
            # record names the session that wrote it (guard-6591).
            "sid": BODY_SID,
            "top_5": [
                {"goal_id": s.get("goal_id"), "score": round(float(s.get("score") or 0.0), 4)}
                for s in scored[:5]
            ],
            # The whole list, in rank order: always-run-lane.py --candidates-only
            # pins only a goal named here ().
            "candidate_ids": [s.get("goal_id") for s in scored],
        }
        target = session_dir / "scorer-verdict.json"
        fd, tmp = tempfile.mkstemp(
            dir=str(session_dir), prefix=".scorer-verdict-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(verdict, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, target)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except Exception as e:  # pragma: no cover - defensive; write must never block
        print(f"[goal-selector] scorer-verdict write error "
              f"({type(e).__name__}: {e})", file=sys.stderr)


def write_scorer_verdict_banners(banners, agent_dir):
    """Additively record the banner emitters' RETURNS onto the verdict sidecar
    so the banners survive loss of stderr (g-115-4296).

    WHY A SECOND WRITE instead of folding this into write_scorer_verdict: that
    writer runs BEFORE both emitters deliberately ("so it can never disturb the
    pinned emit_directive_honor_banner call site", g-115-2807), and the banners
    do not exist yet at that point. Reordering would move the pinned call site;
    an additive second write does not. The sidecar is already fail-open and each
    reader takes named keys, so an extra key is tolerated and a failure here
    cannot affect selection or the claim gate.

    THE TWO EMITTERS RETURN DIFFERENT SHAPES, AND THAT IS PRESERVED RATHER THAN
    NORMALISED. emit_directive_honor_banner returns structured records
    ({directive_id, goal_id, rank}) and PRINTS its prose without ever returning
    it; emit_strategic_focus_banner returns its full banner TEXT. Reshaping the
    former is not available: test_goal_selector_directive_honor_banner.py
    asserts on warns[0]["directive_id"]/["goal_id"]/["rank"] and on `== []`, so
    changing that return breaks the very pin this placement exists to protect.
    Nothing actionable is lost — the prose is a rendering of those three fields
    plus static boilerplate.

    THE KEY IS WRITTEN EVEN WHEN BOTH LISTS ARE EMPTY, and that is load-bearing.
    An ABSENT `banners` key means the sidecar predates this feature or the second
    write failed; a PRESENT key holding empty lists means the emitters ran and
    had nothing to say. Collapsing those two states would leave the sidecar
    unable to answer the one question it was added to answer.

    `errors` is recorded for the same reason: an emitter that RAISED reports only
    to stderr, which is exactly the channel this function exists to backstop, so
    an exception would otherwise be indistinguishable from "returned nothing".

    ONLY EVER CALLED FROM cmd_select. `goal-selector.sh blocked` must keep
    touching neither the drain-lane state nor this sidecar — guard-2545 measured
    that byte- and mtime-identical, and a prescribed cross-check ritual depends
    on it — so do not call this from any other subcommand.
    """
    if agent_dir is None or not banners:
        return
    if not _agent_is_resident():
        _suppress_cross_agent_write("scorer-verdict-banners")
        return
    try:
        session_dir = agent_dir / "session"
        target = session_dir / "scorer-verdict.json"
        if not target.exists():
            return  # primary write no-op'd (no candidates) — nothing to append to
        with open(target, encoding="utf-8") as fh:
            verdict = json.load(fh)
        if not isinstance(verdict, dict):
            return  # never overwrite a sidecar whose shape we do not recognise
        verdict["banners"] = banners
        fd, tmp = tempfile.mkstemp(
            dir=str(session_dir), prefix=".scorer-verdict-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(verdict, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, target)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except Exception as e:  # pragma: no cover - defensive; write must never block
        print(f"[goal-selector] scorer-verdict banner write error "
              f"({type(e).__name__}: {e})", file=sys.stderr)


# `select --top N` (): the bounded view a context-limited Body reads.
# Measured 2026-09-23 on desktop-host: the full ranking was 2,578 rows /
# 6,923,586 bytes (~2.2 KB per row, mostly breakdown/raw). zakcode keeps 64 KB
# of a tool result and Claude Code keeps 30,000 chars, so a Body read only the
# first few rows anyway, at ~16-20k tokens per selection.
_BRIEF_TITLE_CHARS = 160
_BRIEF_WHY_TERMS = 3


def _brief_rows(scored, n):
    """Project the first N ranked rows to what a Body needs to choose one.

    Slices and NEVER re-sorts (guard-5135): index 0 is the scorer's chosen pick,
    which a hoist can place above a higher-scoring row. `why` names the hoist
    that placed the row, if any, then its largest breakdown terms.
    """
    brief = []
    for row in scored[:n]:
        hoists = sorted(k[:-len("_pick")] for k, v in row.items()
                        if k.endswith("_pick") and v is True)
        terms = sorted(((k, v) for k, v in (row.get("breakdown") or {}).items()
                        if isinstance(v, (int, float)) and v),
                       key=lambda kv: -abs(kv[1]))[:_BRIEF_WHY_TERMS]
        why = ", ".join(f"{k} {v:+g}" for k, v in terms)
        if hoists:
            why = f"hoisted by {'+'.join(hoists)}; {why}"
        title = row.get("title") or ""
        if len(title) > _BRIEF_TITLE_CHARS:
            title = title[:_BRIEF_TITLE_CHARS - 3] + "..."
        brief.append({
            "goal_id": row.get("goal_id"),
            "source": row.get("source"),
            "title": title,
            "score": row.get("score"),
            # The goal's own priority (goal, else its aspiration, else MEDIUM), as
            # score_goal resolved it into raw["priority"]. A Body's walk reads it to
            # know which rows are HIGH (); nothing here weighs or sorts by it.
            "priority": _PRIORITY_NUM_TO_NAME.get((row.get("raw") or {}).get("priority")),
            "skill": row.get("skill"),
            "executable_by_role": row.get("executable_by_role"),
            "recurring": row.get("recurring"),
            "routed_to_me": row.get("routed_to_me"),
            "why": why,
            # Sparse, as in score_goal. A Body's walk drops such a row ().
            **({"role_release_at": row["role_release_at"]} if row.get("role_release_at") else {}),
            # The walk reads only this brief: a box named here skips the row ().
            **({"locus_release_boxes": row["locus_release_boxes"]} if row.get("locus_release_boxes") else {}),
            # A box named here has its unit DONE on a one-box-per-pass goal ():
            # the walk skips it there until the goal's text changes, not only 24 h.
            **({"locus_durable_boxes": row["locus_durable_boxes"]} if row.get("locus_durable_boxes") else {}),
            # Every box's walk skips a row released not-due inside its window.
            **({"not_due_release_at": row["not_due_release_at"]} if row.get("not_due_release_at") else {}),
            # A box named here released the row kind=other inside the hour and skips it.
            **({"other_release_boxes": row["other_release_boxes"]} if row.get("other_release_boxes") else {}),
            # In a pinned agent's own lane: a worker's walk keeps it in view below
            # the cut, and a supply-gap park answers it ().
            **({"lane_in": True} if row.get("goal_id") in _LANE_IN else {}),
        })
    return brief


def _emit_select(scored, top=None):
    """Print the ranking: every full row, or with `top` the brief first-N view.

    The brief is one compact row per line, and it is still a JSON list with the
    pick at index 0, so `goal-selector.sh --field` and any d[0] reader work
    unchanged. The stderr line says it is a slice; a truncated view that does
    not say so reads as the whole queue (guard-3211).

    The full print passes a Body harness's inline limit at about a dozen rows, and the preview
    that harness keeps shows candidate 1 and nothing after it, so the order goes first, on
    stderr, as a short summary. stdout keeps exactly the bytes it had (g-353-13582).
    """
    if top is None:
        emit_ranking_summary("goal-selector", scored)
        print(json.dumps(scored, indent=2, ensure_ascii=False))
        return
    rows = _brief_rows(scored, top)
    print("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]")
    print(f"[goal-selector] --top {top}: showing {len(rows)} of {len(scored)} ranked "
          f"candidates in the scorer's order (index 0 is the pick). Omit --top for "
          f"every row with its full breakdown.", file=sys.stderr)


def _set_aside_not_due(scored):
    """Take the rows a not-due release holds out of ``scored`` (in place) and return them.

    A row carries ``not_due_release_at`` when a Body released the goal not-due and left no
    later gate of its own, and every worker's select walk drops it while the hold lasts
    (g-306-842). cmd_select puts these rows back behind the ranking before the verdict is
    written, so nothing is dropped. With every row held, nothing is taken out: the ranking is
    never emptied. progress_note is popped here because the strip that removes it from the
    emitted rows never sees these.
    """
    held = [r for r in scored if r.get("not_due_release_at")]
    if not held or len(held) == len(scored):
        return []
    scored[:] = [r for r in scored if not r.get("not_due_release_at")]
    for r in held:
        r.pop("progress_note", None)
    return held


def cmd_select(args):
    """Score and rank all unblocked goals from both world and agent queues.

    Output: JSON array sorted by score desc, each entry tagged with source.
    """
    # : pull the authoritative stores into the local cache BEFORE the
    # first read. Must precede every read below -- this refresh is what makes
    # them current, so moving a read above it silently restores the defect.
    refresh_aspiration_caches()
    # Read from both aspiration queues
    world_aspirations = read_jsonl(WORLD_ASP_PATH)
    agent_aspirations = read_jsonl(AGENT_ASP_PATH) if AGENT_ASP_PATH else []

    if not world_aspirations and not agent_aspirations:
        _say_body_rest()
        print("[]")
        return

    # Load resolved hypotheses for evidence_backing
    pipeline = read_jsonl(PIPELINE_PATH)
    # The eager pull never re-pulls an archive, so a local read goes stale
    # (). Refresh costs 1 HEAD when current.
    from _fresh_read import refresh_for_read
    refresh_for_read(PIPELINE_ARCHIVE_PATH, label="goal-selector")
    archive = read_jsonl(PIPELINE_ARCHIVE_PATH)
    resolved = [r for r in pipeline + archive
                if r.get("outcome") in ("CONFIRMED", "CORRECTED")]

    # Load working memory for variety/streak context
    wm = read_wm()
    # Cross-session sampling window ( /  drift fix).
    # Replaces in-session-only `wm.goals_completed_this_session` (which reset
    # every /stop) with a rolling window from journal + aspirations.
    # See alpha/reports/framework-vs-product-drift-2026-05-09.md.
    cb_window = int(CLASS_BALANCE_CONFIG.get("window_size", 20)) if CLASS_BALANCE_CONFIG else 20
    sc = load_recent_class_completions(window_size=cb_window)
    if not isinstance(sc, list):
        sc = []

    known_blockers = wm.get("slots", {}).get("known_blockers", [])
    if not isinstance(known_blockers, list):
        known_blockers = []

    # Build global done_ids across ALL aspirations for cross-aspiration dependency enforcement.
    # Without this, blocked_by references to goals in other aspirations are silently ignored.
    # (Mirrors the global goal_map approach already used by collect_blocked/trace_root_bottleneck.)
    all_aspirations = world_aspirations + agent_aspirations
    # The OUTCOME-ALIGNMENT banner and the fan-in lift read each queue apart; the
    # retry below swaps these alongside all_aspirations.
    _banner_world_asps, _banner_agent_asps = world_aspirations, agent_aspirations
    world_done_ids, world_live_ids = dependency_id_sets(world_aspirations, agent_aspirations)
    agent_done_ids, agent_live_ids = dependency_id_sets(agent_aspirations, world_aspirations)

    # Load multi-agent coordination config from aspirations.yaml
    claim_timeout_hours = None
    reallocation_hours = None
    abstention_timeout_hours = None
    defer_reason_timeout_hours = None
    dependency_timeout_hours = None
    try:
        asp_config = read_yaml_file(CONFIG_DIR / "aspirations.yaml")
        ma = asp_config.get("multi_agent", {})
        if isinstance(ma, dict):
            cth = ma.get("claim_timeout_hours")
            if cth is not None:
                claim_timeout_hours = float(cth)
            rh = ma.get("reallocation_hours")
            if rh is not None:
                reallocation_hours = float(rh)
            ath = ma.get("abstention_timeout_hours")
            if ath is not None:
                abstention_timeout_hours = float(ath)
            drth = ma.get("defer_reason_timeout_hours")
            if drth is not None:
                defer_reason_timeout_hours = float(drth)
            dth = ma.get("dependency_timeout_hours")
            if dth is not None:
                dependency_timeout_hours = float(dth)
    except Exception:
        pass

    # Collect candidates from both queues
    _LANE_PINNED_OUT.clear()  # : this run's lane-pin drops only
    _LANE_IN.clear()
    candidates = collect_candidates(
        world_aspirations, known_blockers=known_blockers, source="world",
        global_done_ids=world_done_ids, claim_timeout_hours=claim_timeout_hours,
        reallocation_hours=reallocation_hours,
        abstention_timeout_hours=abstention_timeout_hours,
        defer_reason_timeout_hours=defer_reason_timeout_hours,
        dependency_timeout_hours=dependency_timeout_hours,
        global_live_ids=world_live_ids)
    candidates += collect_candidates(
        agent_aspirations, known_blockers=known_blockers, source="agent",
        global_done_ids=agent_done_ids, reallocation_hours=reallocation_hours,
        abstention_timeout_hours=abstention_timeout_hours,
        defer_reason_timeout_hours=defer_reason_timeout_hours,
        dependency_timeout_hours=dependency_timeout_hours,
        global_live_ids=agent_live_ids)
    #  — cross-agent stranding fix. Pull goals from sibling agent
    # queues where intended_agent matches AGENT_NAME. Catches goals filed by
    # another agent (capability-route gate stamps intended_agent on add) that
    # landed in the FILER's private queue and were invisible to the TARGET.
    # Strict-match contract: only intended_agent == AGENT_NAME pulls; "either"
    # and unset stay in their owner's queue. Fail-open per sibling.
    # Gated by cross_agent_surfacing.enabled (ENABLED 2026-07-15, ).
    # See load_cross_agent_surfacing_enabled() — the execution path is wired
    # (select Phase 2.95 split + execute Phase 4 owner env-prefix), so a surfaced
    # sibling-queue goal claims under the owner's identity, no 404 ( resolved).
    if AGENT_DIR is not None and CROSS_AGENT_SURFACING_ENABLED:
        candidates += collect_cross_agent_candidates(
            AGENT_DIR.parent, AGENT_DIR, AGENT_NAME,
            known_blockers=known_blockers,
            world_aspirations=world_aspirations,
            claim_timeout_hours=claim_timeout_hours,
            reallocation_hours=reallocation_hours,
            abstention_timeout_hours=abstention_timeout_hours,
            defer_reason_timeout_hours=defer_reason_timeout_hours,
            dependency_timeout_hours=dependency_timeout_hours)
    if not candidates:
        # VERIFY-BEFORE-ASSUMING (): all_blocked is a NEGATIVE,
        # work-gating conclusion ("no executable goals exist"). The WORLD
        # aspirations file is on a synced network drive (OneDrive); a transient
        # stale/partial snapshot during sync can produce a valid-but-empty FIRST
        # collection while real candidates exist (observed alpha session-77: 124
        # candidates present, selector intermittently emitted all_blocked; load +
        # collect proven deterministic 8/8 + 12/12 on the settled file). Per
        # .claude/rules/verify-before-assuming.md a negative work-gating
        # conclusion requires 2+ independent signals -- re-read fresh and
        # re-collect ONCE before declaring all-blocked. If the retry finds
        # candidates the first pass was a transient anomaly: proceed with the
        # retry results (recomputing all_aspirations + the dependency sets from the
        # fresh read) and log the discrepancy for root-cause evidence. The three
        # collect_* calls below intentionally MIRROR the initial collection above
        # -- keep them in sync; test_goal_selector_allblocked_reread guards this.
        #
        # : refresh the cache FIRST, or this "re-read fresh" re-reads
        # the SAME bytes under own-cloud and the second signal is not
        # independent of the first -- the retry would confirm the all-blocked
        # negative it was added to falsify. On LocalBackend this is a no-op, so
        # the original OneDrive-settling rationale above is unchanged.
        refresh_aspiration_caches()
        world_retry = read_jsonl(WORLD_ASP_PATH)
        agent_retry = read_jsonl(AGENT_ASP_PATH) if AGENT_ASP_PATH else []
        all_aspirations_retry = world_retry + agent_retry
        world_done_ids, world_live_ids = dependency_id_sets(world_retry, agent_retry)
        agent_done_ids, agent_live_ids = dependency_id_sets(agent_retry, world_retry)
        _LANE_PINNED_OUT.clear()  # the re-read re-collects the same goals: count this pass only
        _LANE_IN.clear()
        retry_candidates = collect_candidates(
            world_retry, known_blockers=known_blockers, source="world",
            global_done_ids=world_done_ids, claim_timeout_hours=claim_timeout_hours,
            reallocation_hours=reallocation_hours,
            abstention_timeout_hours=abstention_timeout_hours,
            defer_reason_timeout_hours=defer_reason_timeout_hours,
            dependency_timeout_hours=dependency_timeout_hours,
            global_live_ids=world_live_ids)
        retry_candidates += collect_candidates(
            agent_retry, known_blockers=known_blockers, source="agent",
            global_done_ids=agent_done_ids, reallocation_hours=reallocation_hours,
            abstention_timeout_hours=abstention_timeout_hours,
            defer_reason_timeout_hours=defer_reason_timeout_hours,
            dependency_timeout_hours=dependency_timeout_hours,
            global_live_ids=agent_live_ids)
        # Gated (see first call site + load_cross_agent_surfacing_enabled()).
        if AGENT_DIR is not None and CROSS_AGENT_SURFACING_ENABLED:
            retry_candidates += collect_cross_agent_candidates(
                AGENT_DIR.parent, AGENT_DIR, AGENT_NAME,
                known_blockers=known_blockers,
                world_aspirations=world_retry,
                claim_timeout_hours=claim_timeout_hours,
                reallocation_hours=reallocation_hours,
                abstention_timeout_hours=abstention_timeout_hours,
                defer_reason_timeout_hours=defer_reason_timeout_hours,
                dependency_timeout_hours=dependency_timeout_hours)
        if retry_candidates:
            _log_transient_allblocked_recovery(
                world_aspirations, world_retry, len(retry_candidates))
            candidates = retry_candidates
            all_aspirations = all_aspirations_retry
            _banner_world_asps, _banner_agent_asps = world_retry, agent_retry
        else:
            # Two independent signals agree: genuinely all-blocked.
            #  STEP 3: emit the SIBLING record. Before this, only the
            # success branch above logged, so "retry also empty" had no event and
            # no counter — its count was zero BY CONSTRUCTION, not by measurement,
            # and the failure mode under investigation was structurally
            # unobservable. Any backoff tuned against that metric would have been
            # tuned against a number that could not move (which is why STEP 4 is
            # explicitly ordered after this one).
            _log_transient_allblocked_recovery(
                world_aspirations, world_retry, 0,
                event="transient_all_blocked_retry_also_empty")
            # (Report blocked goals from the fresh retry read for consistency.)
            blocked = collect_blocked_by_queue(world_retry, agent_retry,
                                               known_blockers=known_blockers,
                                               defer_reason_timeout_hours=defer_reason_timeout_hours,
                                               dependency_timeout_hours=dependency_timeout_hours,
                                               reallocation_hours=reallocation_hours)
            if blocked:
                # : an EMPTIED pool must say how much of the emptiness is
                # the agent's own lane pin. On stderr, not as a key of the object
                # below: stdout is the schema aspirations-select parses and
                # test_pace_forecast pins its keys, and an unpinned agent's output
                # stays byte-identical. ABOVE the marker write on purpose:
                # test_dry_spin_guard looks 500 chars back from the emission for it.
                emit_lane_pin_banner(len(_LANE_PINNED_OUT), AGENT_NAME)
                # : record the route BEFORE emitting the verdict, so the
                # marker exists whenever a consumer can have seen all_blocked. A rest
                # is no such route (): no handler follows it, and a wake that
                # ends it early would read as a handler that wrote nothing.
                if not _say_body_rest():
                    _write_allblocked_marker()
                print(json.dumps({
                    "candidates": [],
                    "all_blocked": True,
                    "blocked_count": len(blocked),
                    "by_reason": _blocked_reason_counts(blocked),
                    "blocked_goals": [
                        {"goal_id": b["goal_id"], "title": b["title"],
                         "reason": b["block_reason"],
                         "detail": b.get("block_detail", "")}
                        for b in blocked[:10]
                    ]
                }, indent=2))
            else:
                _say_body_rest()
                print("[]")
            return

    # Per-runner capability filtering happens at COLLECTION time (
    # Slice 2): collect_candidates skips locally-unexecutable goals and
    # collect_blocked classifies them not_my_lane (same cached runner_caps, so
    # the two stay exact inverses). A fully capability-constrained box therefore
    # returns 0 candidates -> the re-read/all_blocked path ABOVE emits the
    # not_my_lane blocks -> aspirations-select routes to quiescence sleep instead
    # of hot-looping. No post-collection candidate filter is needed here; the
    # mixed-queue case already has the unexecutable goals skipped from `candidates`.
    # The lane-pin skip () is collected and classified the same way:
    # its inverse is collect_blocked branch 8, which also emits not_my_lane.
    epsilon, noise_scale = load_exploration_params()
    # Precompute completion ratios for cross_aspiration_support criterion.
    # Origin: LifingPolls plan item 2 (2026-05-08). Builds a dict of
    # {asp_id: completion_ratio} so score_goal can read it without
    # re-walking aspirations per candidate.
    global _ASP_COMPLETION_RATIOS
    _ASP_COMPLETION_RATIOS = {}
    for asp in all_aspirations:
        # Census-augmented (B9-deep): same "active" semantics as completion_pressure.
        total, done = effective_counts(asp, exclude_statuses=ABANDONED_STATUSES)
        _ASP_COMPLETION_RATIOS[asp.get("id", "")] = (
            done / total if total > 0 else 0.0)
    # compaction_primer_bonus input ( unit 2): the reducer's own flag, read once per run.
    global _COMPACTION_PRIMER
    _COMPACTION_PRIMER = load_compaction_primer(AGENT_DIR)
    scored = [score_goal(c, wm, resolved, sc, epsilon=epsilon, noise_scale=noise_scale)
              for c in candidates]

    # Recurring debt recovery: when most candidates are recurring (agent recovering from
    # a gap), boost non-recurring goals so real work gets oxygen during catch-up.
    recurring_count = sum(1 for s in scored if s.get("recurring"))
    debt_threshold = RECURRING_CONFIG["debt_threshold"]
    if len(scored) >= 5 and recurring_count / len(scored) > debt_threshold:
        bonus = RECURRING_CONFIG["debt_bonus"]
        for s in scored:
            if not s.get("recurring"):
                s["score"] += bonus
                s["breakdown"]["recurring_debt_bonus"] = bonus
                s["raw"]["recurring_debt_bonus"] = bonus

    # FW-1 (2026-05-25): bound recurring goals below the best substantive
    # candidate when real work is available. Runs AFTER recurring_debt_bonus so
    # the substantive floor already reflects catch-up boosts; BEFORE the sort so
    # the demoted scores drive the ranking. See apply_substantive_demotion.
    apply_substantive_demotion(scored, RECURRING_CONFIG)

    # Go-Explore cell-return boost (): flag-gated, boost-only, DEFAULT OFF.
    # No-op + byte-identical selection when cell_return.enabled is false. Runs AFTER
    # substantive_demotion so the bonus reflects the post-demotion baseline, and BEFORE
    # the sort so the boost drives ranking (same placement rationale as the
    # recurring_debt_bonus / substantive_demotion passes above).
    apply_cell_return_boost(scored, CELL_RETURN_CONFIG)

    # Anti-starvation lift (): rescue aged, unclaimed HIGH-priority
    # NON-recurring goals that never rise under the fixed one-shot score. A recurring
    # row below the urgency clamp is ordered by recurring_urgency; one at or past the
    # clamp AND the overdue exemption bar takes a bounded lift of its own ().
    # Runs AFTER the other boosts and BEFORE the sort so the lift drives ranking; a
    # goal younger than min_age_hours gets zero boost, so normal selection is
    # byte-identical (no-regression by construction). See apply_starvation_boost.
    apply_starvation_boost(scored, STARVATION_CONFIG, RECURRING_CONFIG)

    # Dependency-pull lift (): the EVENT-keyed counterpart to the
    # time-keyed passes above — a consumer goal rises the moment a producer says the
    # dependency it exists to drain has ARRIVED. Runs LAST among the boosts and
    # BEFORE the sort so the lift drives ranking; a goal with no pull_signal (which
    # is ~all of them) gets zero boost, so selection is byte-identical outside the
    # pulled set. See apply_pull_boost.
    apply_pull_boost(scored, PULL_CONFIG)
    apply_fan_in_boost(scored, _banner_world_asps, FAN_IN_CONFIG, _banner_agent_asps)

    # Critical-blocker-surface census (): the term used to read the static
    # team-state.critical_blockers[] snapshot (written only at session end, so it
    # read 0 on every live row). This pass recomputes it at SELECT TIME from the
    # live dependency graph — the same edges apply_fan_in_boost reads — and writes
    # raw["critical_blocker_surface"] for every scored row. Runs AFTER fan-in and
    # BEFORE the sort so the term drives ranking; a goal with no live dependents
    # scores 0.0, so selection is byte-identical outside the blocked set.
    apply_critical_blocker_surface(scored, _banner_world_asps, _banner_agent_asps,
                                   CRITICAL_BLOCKER_SURFACE_CONFIG)

    # FW-1 anchor repair (): the cap frozen above is stale by the time
    # the four boost passes have run — measured gap 3.32 / 3.45 / 4.08 against a
    # contracted margin of 0.5, three boxes. Re-derive it from the post-boost
    # scores and relax the demoted rows toward their recorded pre-score. Runs
    # AFTER every boost (it must see the final substantive top) and BEFORE the
    # sort (its result drives the ranking). Relax-only, so it cannot fight the
    # boosts that just fired. See reapply_substantive_demotion_cap.
    reapply_substantive_demotion_cap(scored, RECURRING_CONFIG)

    # Risk-answer floor (): a goal that answers a line of the program risk list
    # whose state is trouble is lifted above the pool. Runs FIRST of the floors, so a held
    # deadline row and an open merge TURN (both expire within hours) still end above it;
    # AFTER every score term and the demotion re-cap, and BEFORE the sort. Boost-only, and
    # inert with no list or no line in trouble. Fail-open as the floors below are.
    try:
        apply_risk_answer_floor(scored, all_aspirations, RISK_ANSWER_FLOOR_CONFIG,
                                AGENT_NAME, AGENT_DIR)
    except Exception as e:  # pragma: no cover - defensive; floor must never block
        print(f"[goal-selector] risk-answer floor error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # Hard-deadline floor (): a goal whose OWN deadline is within
    # window_days is lifted above the whole pool, which the directive terms cannot
    # otherwise be made to respect (directive_boost is an unclamped sum). Runs AFTER
    # every score term and the demotion re-cap, so it sees the FINAL pool top, and
    # BEFORE the sort so the lift drives the ranking. Boost-only, and inert for a goal
    # with no own deadline in the window. See apply_deadline_floor. Fail-open: a floor
    # bug must never suppress the ranked output every agent depends on.
    try:
        apply_deadline_floor(scored, DEADLINE_FLOOR_CONFIG, AGENT_NAME, AGENT_DIR)
    except Exception as e:  # pragma: no cover - defensive; floor must never block
        print(f"[goal-selector] deadline floor error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # protect_class floor (): a tagged goal is kept at or above the pool's pool_percentile score,
    # AFTER the deadline floor (a held deadline row stays on top) and BEFORE the sort. Boost-only and inert
    # for an untagged goal. Fail-open for the same reason as the deadline floor.
    try:
        apply_protect_floor(scored, PROTECT_FLOOR_CONFIG, AGENT_NAME, AGENT_DIR)
    except Exception as e:  # pragma: no cover - defensive; floor must never block
        print(f"[goal-selector] protect floor error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # open merge-TURN floor (): a goal whose merge TURN is open and
    # unstarted ranks above the whole pool. Runs AFTER the deadline and protect floors
    # (a held deadline/protect row that is also an open turn keeps the highest lift) and
    # BEFORE the sort, so the lift drives the ranking. Boost-only, and inert for a goal
    # with no open TURN. Fail-open for the same reason as the other two floors: a floor
    # bug must never suppress the ranked output every agent depends on.
    try:
        apply_open_turn_floor(scored, AGENT_NAME, AGENT_DIR)
    except Exception as e:  # pragma: no cover - defensive; floor must never block
        print(f"[goal-selector] open turn floor error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # Sort: highest score first, then MOST OVERDUE first among equal scores, then
    # lower aspiration id, then lower goal id. See candidate_sort_key for why
    # the overdue tiebreak exists (the  stall, 2026-08-17).
    scored.sort(key=candidate_sort_key)

    # NOT-DUE HOLD (). Every worker's select walk drops a goal a Body released
    # not-due, but the ranking kept it on top, so each walk's claim counted as an override
    # over a goal nobody may take: 507 of 1822 claim-gate overrides in the 48 h to
    # 2026-12-24T23:40Z had a top with a not-due release in the 12 h before. Set the held
    # rows aside before the drain lane and the policy hoists, so none hoists or yields to
    # one; they go back behind the ranking before the verdict is written.
    held_not_due = _set_aside_not_due(scored)

    # Bounded drain lane (, decision (b)). Runs AFTER the sort
    # because it REORDERS rather than rescores, and BEFORE write_scorer_verdict
    # below so the sidecar records the lane pick as the sanctioned top — the claim
    # gate then accepts it without a deviation code, which is the intended
    # semantics: when the lane fires, its pick IS the top pick. Wrapped defensively
    # for the same reason as the banners — a lane bug must never suppress the
    # ranked-candidate output that every agent depends on each iteration.
    try:
        _lane_k = int(RECURRING_CONFIG.get("drain_lane_interval_iterations") or 0)
        _lane_pick = apply_drain_lane(scored, RECURRING_CONFIG, AGENT_DIR)
        if _lane_pick is not None:
            _lane_elig = sum(
                1 for s in scored
                if s.get("recurring")
                and overdue_exemption_level(
                    float(s.get("recurring_overdue_ratio") or 0.0),
                    float(s.get("recurring_interval_hours") or 0.0),
                    RECURRING_CONFIG) >= 1.0
            )
            emit_drain_lane_banner(_lane_pick, _lane_elig, 0, _lane_k)
    except Exception as e:  # pragma: no cover - defensive; lane must never block
        _lane_pick = None
        print(f"[goal-selector] drain-lane error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # HELD HARD-DEADLINE ROW (). apply_deadline_floor lifted every goal whose
    # own deadline is within window_days above the pool, so such a row is at index 0
    # unless the drain lane just took the slot. Read ONCE here and handed to the three
    # policy hoists below, which yield to it: a commitment with a date outranks a
    # standing preference or a re-detection nudge, and the yield ends with the window.
    # Without it the strategic-focus floor (no cadence bound) would hoist lane work
    # over the lifted goal on every call, and the goal would never reach the
    # sanctioned top while the lane has claimable work.
    _dl_held = bool(scored) and bool(scored[0].get("deadline_floor_held"))

    # HELD RISK ANSWER (). apply_risk_answer_floor lifted every goal that answers a
    # line in trouble above the pool, so such a row is at index 0 unless a held deadline
    # row, an open merge TURN or the drain lane holds the slot. Read ONCE here, as _dl_held
    # is, and handed to the strategic-focus and owned-redetection floors, which yield to
    # it: the answer to a failing condition the Program depends on outranks a standing
    # preference and a re-detection nudge, and the yield ends when the answer is claimed or
    # the line reads inside its limit. The reducer-only floor is NOT handed it: a reducer
    # with live workers keeps its own work, and a worker's ranking lifts the answer.
    _ra_held = any(s.get("risk_answer_floor_held") for s in scored)

    # STRATEGIC-FOCUS FLOOR (). Runs AFTER the drain lane so it can yield
    # to a live lane pick rather than re-starve it (guard-2331 direction B), and
    # BEFORE write_scorer_verdict below so the sidecar records the hoist as the
    # sanctioned top — without that ordering the promoted goal is UNCLAIMABLE at
    # aspirations-claim.sh, which is the exact failure guard-2331 measured. Same
    # defensive wrapper as the lane: a floor bug must never suppress the ranked
    # output every agent depends on each iteration.
    # _sf_pick is pre-bound for the same reason _sf_floor_status is: the except
    # arm below prints but does not assign, so a floor error would leave the name
    # UNBOUND and the  reducer-only floor's `prior_hoist_fired` argument
    # would raise NameError — silently disabling that floor whenever this one
    # errored. Pre-binding makes an error here mean "no hoist", which is true.
    _sf_pick = None
    _sf_floor_status = {}
    # Pre-bound for the same reason as the two above, plus one of its own: the
    # INERT banner is the ONLY strategic-focus emission a `scorer-verdict.json`
    # reader can see, and it is captured HERE rather than re-called at the
    # banners dict below because calling the emitter twice would print it twice.
    _sf_inert_warnings = []
    try:
        _sf_pick, _sf_floor_status = apply_strategic_focus_floor(
            scored, AGENT_NAME, drain_lane_fired=(_lane_pick is not None),
            agent_dir=AGENT_DIR, deadline_held=_dl_held,
            risk_answer_held=_ra_held)
        emit_strategic_focus_floor_banner(_sf_pick, _sf_floor_status)
        _sf_inert_warnings = emit_strategic_focus_inert_banner(_sf_floor_status) or []
    except Exception as e:  # pragma: no cover - defensive; floor must never block
        print(f"[goal-selector] strategic-focus floor error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # OWNED-REDETECTION FLOOR (). Runs AFTER the strategic-focus
    # floor and yields to either prior hoist (a starving recurring goal or a
    # standing user directive outrank this policy), and BEFORE the
    # reducer-only floor, whose owner directive outranks it in turn — all
    # four hoists write index 0, so whichever runs last wins, and that
    # ordering is the contract. BEFORE write_scorer_verdict below so the
    # verdict sidecar records the hoist as the sanctioned top and the claim
    # chokepoint accepts it without a deviation code (guard-2331). Same
    # defensive wrapper: a floor bug must never suppress the ranked output
    # every agent depends on.
    # _od_banner is pre-bound for the same reason _sf_pick is: the except arm
    # below prints but does not assign, so a floor error would leave the name
    # UNBOUND and the banners dict below would raise NameError — pre-binding
    # makes an error here mean "no hoist, no banner", which is true.
    _od_pick = None
    _od_status = {}
    _od_banner = []
    try:
        _od_pick, _od_status = apply_owned_redetection_floor(
            scored,
            prior_hoist_fired=(_lane_pick is not None or _sf_pick is not None
                               or _dl_held
                               # a held answer to a risk line in trouble is at the top ()
                               or _ra_held
                               # the focus floor yielded to a proving pick ()
                               or bool(_sf_floor_status.get("yielded_to_outcome_proof"))
                               # ...or to an owner-approved goal already at the top ()
                               or bool(_sf_floor_status.get("yielded_to_owner_approval"))),
            agent_dir=AGENT_DIR)
        _od_banner = emit_owned_redetection_banner(_od_pick, _od_status) or []
    except Exception as e:  # pragma: no cover - defensive; floor must never block
        _od_pick = None
        print(f"[goal-selector] owned-redetection floor error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # progress_note is an IN-PROCESS transport, not output schema. score_goal
    # carries it onto the rows (guard-1362: a floor predicate that reads a
    # field the projection omits is a silent zero) and the owned-redetection
    # floor above is the SOLE reader; nothing between there and _emit_select
    # reads it. Stripping here keeps the emitted schema byte-identical to
    # pre-: 1,352 of the ~4,000 candidates carry notes totaling
    # ~7.6 MB (measured 2026-10-02), and the bare `goal-selector.sh` call the
    # loop makes every iteration emits the FULL list — a 7.6 MB note pile in
    # LLM-visible stdout would be selection noise AND truncate the ranked view
    # (guard-2518: the projection is a schema in its own right). A future
    # note-reading pass must run ABOVE this strip.
    for s in scored:
        s.pop("progress_note", None)

    # REDUCER-ONLY FLOOR (, OWNER DIRECTIVE 2026-09-03). Runs AFTER all
    # prior hoists and yields to any of them, for the reason
    # apply_strategic_focus_floor already records: all four write index 0, so
    # whichever runs last wins, and this one carries no cadence bound and can
    # take the very next invocation. A standing user directive and a starving
    # recurring goal both outrank a policy preference. BEFORE
    # write_scorer_verdict for the same reason the other three are: without
    # that ordering the promoted goal is UNCLAIMABLE at
    # aspirations-claim.sh (guard-2331 direction B). Same defensive wrapper — a
    # policy bug must never suppress the ranked output every agent depends on.
    #
    # The role guard is INSIDE the function and runs before the decision, so on a
    # WORKER this whole block is a no-op and selection stays byte-identical
    # (LIFECYCLE_DISPOSITIONS["select"]: "there is no worker-specific selection
    # logic and there must not be one" — none is added; the asymmetry is entirely
    # on the reducer side, which is the direction the directive asks for).
    # A directive pick the scorer already holds at index 0 needed no move, so the
    # strategic-focus floor reports it as `honored_by_merit` and not as `_sf_pick`.
    # The policy yields to it exactly as it yields to a pick that was moved: the
    # precedence above is about the directive holding the slot, not about how it
    # got there (). `_sf_floor_status` is pre-bound `{}`, so a floor
    # error still means "no hoist".
    # The same holds for a focus floor that YIELDED to an outcome-proof pick: it
    # returns no pick either, so `yielded_to_outcome_proof` is passed on and the
    # policy leaves the proving row at index 0 ().
    try:
        _ro_pick, _ro_status = apply_reducer_only_floor(
            scored, AGENT_DIR,
            prior_hoist_fired=(_lane_pick is not None or _sf_pick is not None
                               or _od_pick is not None or _dl_held
                               or bool(_sf_floor_status.get("honored_by_merit"))
                               or bool(_sf_floor_status.get("yielded_to_outcome_proof"))
                               or bool(_sf_floor_status.get("yielded_to_owner_approval"))))
        emit_reducer_only_floor_banner(_ro_pick, _ro_status)
    except Exception as e:  # pragma: no cover - defensive; policy must never block
        print(f"[goal-selector] reducer-only floor error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # : log meta-strategy application. Proof-of-concept that the
    # goal-selection-strategy.yaml WAS consulted during this iteration —
    # surfaces "which meta-strategies actually fire" telemetry that's
    # invisible from the strategy file alone. Other meta-strategy consumers
    # (reflection-strategy, encoding-strategy, etc.) can follow the same
    # pattern: import _record_strategy_application + call near decision point.
    scored.extend(held_not_due)  # behind every other row, in score order ()

    _record_strategy_application(META_GOAL_SELECTION, {
        "skill": "goal-selector.cmd_select",
        "candidates_scored": len(scored),
        "top_score": round(float(scored[0]["score"]), 2) if scored else None,
        "top_goal_id": scored[0]["goal_id"] if scored else None,
    })

    # Scorer-verdict sidecar (Scorer Sovereignty Layer B, ): record the
    # top pick + top-5 so the claim chokepoint can refuse unsanctioned divergence
    # from the scorer's top pick. Deterministic writer, fail-open. Placed BEFORE
    # the banner so it can never disturb the pinned emit_directive_honor_banner
    # call site ( / test_goal_selector_directive_honor_banner.py).
    write_scorer_verdict(scored, AGENT_DIR)

    # DIRECTIVE-HONOR banner (guard-1310, ): stderr-only so the stdout
    # JSON the orchestrator parses is untouched. Fires when an unacked directive
    # directed at THIS agent targets a goal present in `scored`. Runs every
    # iteration -> compaction cannot summarize it away (the Phase 2.07 LLM path
    # can). Fail-open inside the helper; wrap defensively so a banner bug can
    # never suppress the ranked-candidate output.
    # Return values captured () for write_scorer_verdict_banners below.
    # Both emitters report ONLY to stderr, which an ad-hoc invocation carrying a
    # hand-typed redirect discards silently — that is the failure mode the sidecar
    # backstops. `errors` is carried for the same reason: an emitter that RAISED
    # also reports only to stderr, so without it an exception would be
    # indistinguishable from "ran and had nothing to say".
    banners = {"directive_honor": [], "strategic_focus": [],
               "owned_redetection": [], "lane_pin": [], "outcome_alignment": [],
               "errors": []}

    try:
        banners["directive_honor"] = emit_directive_honor_banner(scored, AGENT_NAME) or []
    except Exception as e:  # pragma: no cover - defensive; banner must never block
        banners["errors"].append(f"directive_honor: {type(e).__name__}: {e}")
        print(f"[goal-selector] directive-honor banner error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # LANE-PIN banner (): how many goals the pin left out of THIS
    # ranking, so a thinned top-K is not read as the whole queue (guard-3211).
    # Separately wrapped, after the pinned directive-honor call site ().
    try:
        banners["lane_pin"] = emit_lane_pin_banner(len(_LANE_PINNED_OUT), AGENT_NAME) or []
    except Exception as e:  # pragma: no cover - defensive; banner must never block
        banners["errors"].append(f"lane_pin: {type(e).__name__}: {e}")
        print(f"[goal-selector] lane-pin banner error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # STRATEGIC-FOCUS banner (): the pairwise half of the standing user
    # directive, which the per-goal strategic_focus_boost scalar structurally
    # cannot express. Separately wrapped so it can never disturb the pinned
    # emit_directive_honor_banner call site above ().
    try:
        banners["strategic_focus"] = emit_strategic_focus_banner(scored, AGENT_NAME,
                                                                  agent_dir=AGENT_DIR) or []
    except Exception as e:  # pragma: no cover - defensive; banner must never block
        banners["errors"].append(f"strategic_focus: {type(e).__name__}: {e}")
        print(f"[goal-selector] strategic-focus banner error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # The INERT banner belongs in this sidecar too, and it was the one emission
    # missing from it ( built it; nothing wired it here). Measured
    # 2026-09-22 (echo) on ONE run: stderr carried the full INERT banner
    # while THIS file's banners.strategic_focus read `[]`. That `[]` is exactly
    # the conflation the block comment above says the sidecar exists to prevent
    # -- it cannot distinguish "the pairwise banner had nothing to say" from
    # "the directive is INERT and a separate emitter said so loudly", and
    # guard-1753 is the general form: a fail-open reader must return a verdict
    # that DISTINGUISHES those. It bites here specifically because guard-5135
    # tells every agent to trust THIS FILE over the banner, so the canonical
    # read was the one surface that dropped it. Appended, never assigned: the
    # two emitters are independent and both can legitimately have something to
    # say in the same run. The value is captured at the floor call site above
    # (a second call would print the banner twice).
    if _sf_inert_warnings:
        banners["strategic_focus"] = list(banners["strategic_focus"]) + _sf_inert_warnings

    # OUTCOME-ALIGNMENT banner: ledger unreadable / criterion off / an OPEN
    # outcome with no live proving goal / an OPEN outcome whose live proving goals
    # the scorer returned none of (`scored`, ) / the focus floor yielding
    # to proof work.
    try:
        banners["outcome_alignment"] = emit_outcome_alignment_banner(
            _banner_world_asps, _sf_floor_status, scored_rows=scored,
            agent_aspirations=_banner_agent_asps) or []
    except Exception as e:  # pragma: no cover - defensive; banner must never block
        banners["errors"].append(f"outcome_alignment: {type(e).__name__}: {e}")
        print(f"[goal-selector] outcome-alignment banner error "
              f"({type(e).__name__}: {e})", file=sys.stderr)

    # The OWNED-REDETECTION floor banner () belongs here too: it is a
    # floor emission (stderr-only), and without a sidecar record a reader of
    # scorer-verdict.json cannot distinguish "the floor hoisted this goal" from
    # "the scorer ranked it" — the exact question the strategic_focus key above
    # answers for that floor. The value was captured at the floor call site
    # above (a second call would print the banner twice).
    if _od_banner:
        banners["owned_redetection"] = list(banners["owned_redetection"]) + _od_banner

    # Second, ADDITIVE sidecar write (). It must stay AFTER both
    # emitters — that ordering is the entire reason it is a separate writer from
    # write_scorer_verdict above, whose placement BEFORE them is itself pinned
    # (). Fail-open; never reached by cmd_blocked (guard-2545).
    write_scorer_verdict_banners(banners, AGENT_DIR)

    if scored:
        _say_body_rest(scored)
    _emit_select(scored, getattr(args, "top", None))


def cmd_blocked(args):
    """List all blocked goals with reasons. Output: JSON with blocked_goals and by_reason."""
    empty_reasons = {r: {"count": 0, "goal_ids": []} for r in BLOCKED_PRESET_REASONS}
    empty_reasons["dependency"]["head_count"] = 0
    empty_reasons["dependency"]["downstream_count"] = 0

    # Load expiry config (same source as cmd_select)
    defer_reason_timeout_hours = None
    dependency_timeout_hours = None
    # reallocation_hours feeds collect_blocked's routed_to_agent branch, whose
    # idle-owner escape must match the one cmd_select applies in
    # collect_candidates. Loading it here (rather than leaving the kwarg at its
    # None default) is what keeps the `blocked` CLI view consistent with the
    # `select` view: with None the idle set is empty, so a goal whose owner IS
    # idle would be a candidate under select AND blocked under this command --
    # the exact candidate-XOR-blocked violation the branch exists to prevent.
    reallocation_hours = None
    try:
        asp_config = read_yaml_file(CONFIG_DIR / "aspirations.yaml")
        ma = asp_config.get("multi_agent", {})
        if isinstance(ma, dict):
            drth = ma.get("defer_reason_timeout_hours")
            if drth is not None:
                defer_reason_timeout_hours = float(drth)
            dth = ma.get("dependency_timeout_hours")
            if dth is not None:
                dependency_timeout_hours = float(dth)
            rh = ma.get("reallocation_hours")
            if rh is not None:
                reallocation_hours = float(rh)
    except Exception:
        pass

    # : same stale-cache exposure as cmd_select -- a blocked-goal
    # report built from a lagging snapshot names goals that are already
    # terminal, and reads as a real bottleneck.
    refresh_aspiration_caches()
    # Read from both aspiration queues
    world_aspirations = read_jsonl(WORLD_ASP_PATH)
    agent_aspirations = read_jsonl(AGENT_ASP_PATH) if AGENT_ASP_PATH else []
    aspirations = world_aspirations + agent_aspirations
    if not aspirations:
        print(json.dumps({"blocked_goals": [], "by_reason": empty_reasons,
            "bottlenecks": [], "summary": {
            "total_blocked": 0, "total_active_goals": 0,
            "bottleneck_count": 0}}, indent=2))
        return

    wm = read_wm()
    known_blockers = wm.get("slots", {}).get("known_blockers", [])
    if not isinstance(known_blockers, list):
        known_blockers = []

    # --only-reason (): comma- or repeat-separated block_reasons the
    # caller actually consumes. Absent -> None -> the full view, unchanged.
    only_reasons = None
    raw_only = getattr(args, "only_reason", None)
    if raw_only:
        only_reasons = frozenset(
            r.strip() for part in raw_only for r in str(part).split(",") if r.strip())
        if not only_reasons:
            only_reasons = None

    blocked = collect_blocked_by_queue(world_aspirations, agent_aspirations,
                                       known_blockers=known_blockers,
                                       defer_reason_timeout_hours=defer_reason_timeout_hours,
                                       dependency_timeout_hours=dependency_timeout_hours,
                                       reallocation_hours=reallocation_hours,
                                       only_reasons=only_reasons)
    # Which reasons this run could no longer have observed. Empty unless the
    # cost skip actually fired, so the marker below never overstates.
    suppressed = sorted(BLOCKED_TAIL_REASONS) if blocked_skips_tail(only_reasons) else []

    # Count total non-terminal goals across active aspirations
    total_active = 0
    for asp in aspirations:
        if asp.get("status") != "active":
            continue
        for g in asp.get("goals", []):
            if g.get("status") not in ("completed", "skipped", "expired", "decomposed"):
                total_active += 1

    # Group by reason — reason set from the shared canonical counter (preset 5
    # always present, observed extras added dynamically) so this tally can never
    # again omit a class collect_blocked emits. See _blocked_reason_counts for
    # the 2026-08-21 drift this closes.
    by_reason = {}
    for reason in _blocked_reason_counts(blocked):
        # A suppressed reason is OMITTED, never emitted as a zero. _blocked_
        # reason_counts always seeds the preset keys at 0 so consumers can
        # iterate them — correct for a full view, a lie for a narrowed one,
        # because "0 precondition_unmet" and "not looked at" would render
        # identically to every reader. Absence is the honest encoding.
        if reason in suppressed:
            continue
        matches = [e for e in blocked if e["block_reason"] == reason]
        entry = {"count": len(matches), "goal_ids": [e["goal_id"] for e in matches]}
        if reason == "dependency":
            entry["head_count"] = sum(1 for e in matches if e.get("chain_position") == "head")
            entry["downstream_count"] = sum(1 for e in matches if e.get("chain_position") == "downstream")
        by_reason[reason] = entry

    # --- Root bottleneck tracing ---
    # Global goal map + done_ids (NOT per-aspiration) — chains cross aspirations and
    # queues. Keyed by queue_key, so an id that both queues hold keeps its two goals apart.
    key = queue_key(world_aspirations, agent_aspirations)
    goal_map = {}
    all_done_ids = set()
    for source, queue in (("world", world_aspirations), ("agent", agent_aspirations)):
        for asp in queue:
            if asp.get("status") != "active":
                continue
            for g in asp.get("goals", []):
                gid = key(source, g.get("id", ""))
                goal_map[gid] = {
                    "goal_id": g.get("id", ""),
                    "status": g.get("status", ""),
                    "blocked_by": [key(source, b) for b in _ensure_list(g.get("blocked_by"))],
                    "skill": g.get("skill"),
                    "deferred_until": g.get("deferred_until"),
                    "participants": g.get("participants"),
                    "title": g.get("title", ""),
                    "aspiration_id": asp.get("id", ""),
                }
                if g.get("status") in ("completed", "decomposed"):
                    all_done_ids.add(gid)

    # Build blocker_by_skill and blocker_by_category for INFRA classification
    blocker_by_skill = {}
    blocker_by_category = {}
    if known_blockers:
        for b in known_blockers:
            if b.get("resolution") is None:
                for skill in b.get("affected_skills", []):
                    blocker_by_skill[skill] = b
                for cat in b.get("affected_categories", []):
                    blocker_by_category[cat] = b

    # Trace root bottleneck for each blocked goal. ONE walk for every row: an entry
    # collect_blocked classified is its own root (an explicit block with an unmet edge
    # roots to that dependency), and a chain ending at it reports the same pair, so
    # the two views cannot disagree (guard-2332, ).
    rows = [(key(e["source"], e["goal_id"]), e) for e in blocked]
    own_entries = dict(rows)
    root_groups = {}  # by root bottleneck, for the bottlenecks array
    for own_key, entry in rows:
        root_key, cause = trace_root_bottleneck(
            own_key, goal_map, all_done_ids, blocker_by_skill,
            blocker_by_category, own_entries=own_entries)
        root_info = goal_map.get(root_key, {})
        root_id = root_info.get("goal_id", root_key)
        entry["root_bottleneck"] = {"goal_id": root_id, "cause": cause}
        if root_key not in root_groups:
            root_groups[root_key] = {
                "goal_id": root_id,
                "title": root_info.get("title", entry.get("title", "")),
                "aspiration_id": root_info.get("aspiration_id",
                                               entry.get("aspiration_id", "")),
                "cause": cause,
                "downstream_ids": [],
                "affected_aspirations": set(),
            }
        group = root_groups[root_key]
        if own_key != root_key:
            group["downstream_ids"].append(entry["goal_id"])
        group["affected_aspirations"].add(entry["aspiration_id"])

    bottlenecks = []
    for group in root_groups.values():
        bottlenecks.append({
            "goal_id": group["goal_id"],
            "title": group["title"],
            "aspiration_id": group["aspiration_id"],
            "cause": group["cause"],
            "downstream_count": len(group["downstream_ids"]),
            "downstream_ids": group["downstream_ids"],
            "affected_aspirations": sorted(group["affected_aspirations"]),
        })
    bottlenecks.sort(key=lambda b: -b["downstream_count"])

    result = {
        "blocked_goals": blocked,
        "by_reason": by_reason,
        "bottlenecks": bottlenecks,
        "summary": {
            "total_blocked": len(blocked),
            "total_active_goals": total_active,
            "bottleneck_count": len(bottlenecks),
        },
    }
    # Every --only-reason field appears together or not at all (guard-527), so
    # payload shape with the flag OFF is byte-identical to before. With it ON,
    # a reader cannot mistake the narrowed view for a census: total_blocked is
    # an undercount by exactly the suppressed classes, and it says so.
    if only_reasons is not None:
        result["only_reasons"] = sorted(only_reasons)
        result["suppressed_reasons"] = suppressed
        result["summary"]["partial_view"] = bool(suppressed)
    print(json.dumps(result, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Goal scoring with exploration noise")
    sub = parser.add_subparsers(dest="command", required=True)
    p_select = sub.add_parser("select", help="Score and rank all unblocked goals")
    p_select.add_argument(
        "--top", type=int, metavar="N",
        help="Print only the first N rows, compact (goal_id, source, title, score, "
             "skill, executable_by_role, recurring, routed_to_me, why), in the "
             "scorer's order. For a context-limited reader such as a worker Body "
             "(g-375-06). Omit for every row with its full breakdown.")
    p_select.add_argument(
        "--probe", action="store_true",
        help="Read-only probe (g-115-15747): score and rank exactly as a normal "
             "select, but write NOTHING to the probed agent's session or to any "
             "predicate cache — no drain-lane-state, no scorer-verdict, no "
             "applications_log entry, no command-result/pr-merge-state cache. "
             "The residence guard (g-115-5850) only suppresses writes when the "
             "probed agent has NO local-paths.conf, so a fleet-vantage probe of a "
             "RESIDENT partner still fabricated its selector state; --probe "
             "suppresses those writes for ANY agent. Defaults off — a normal "
             "select is unchanged.")
    p_blocked = sub.add_parser("blocked", help="List all blocked goals with reasons")
    p_blocked.add_argument(
        "--probe", action="store_true",
        help="Read-only probe (g-115-15747): list blocked goals as normal but "
             "write NOTHING to the probed agent's session or any predicate cache "
             "(see select --probe). Defaults off.")
    # The help text is %-formatted AGAIN by argparse's HelpFormatter, so every
    # literal percent must survive as `%%` in the FINAL string — hence an
    # f-string for the interpolation and `85%%` written out. Building it with a
    # `%` operator instead consumed the escape and argparse died on `%o`.
    p_blocked.add_argument(
        "--only-reason", action="append", metavar="REASON",
        help=(f"Only this block_reason is consumed (repeatable, or comma-separated). "
              f"A COST control: when no reason from {','.join(sorted(BLOCKED_TAIL_REASONS))} "
              f"is requested, the structured-precondition branch — 85%% of this "
              f"command's runtime — is skipped and those classes are omitted from "
              f"by_reason rather than reported as zero. The reply then carries "
              f"only_reasons / suppressed_reasons / summary.partial_view. "
              f"Omit for the full, unchanged view."))
    args = parser.parse_args()
    if getattr(args, "top", None) is not None and args.top < 1:
        parser.error("--top must be at least 1")
    # : --probe is a READ-ONLY measurement. The residence guard
    # () suppresses the selector's session writes only when the probed
    # agent has NO local-paths.conf, so a fleet-vantage probe of a RESIDENT
    # partner still fabricated drain-lane-state / scorer-verdict /
    # applications_log entries, and the predicate caches were never guarded at
    # all. Setting the env var here is the single transport both chokepoints
    # read: _agent_is_resident() returns False (suppressing all four
    # session-write sites through the existing guards) and predicate.
    # _session_cache_path() returns None (suppressing every predicate-cache
    # write AND its read, so a probe always evaluates live). One var, no flag
    # threading through the 3 evaluate_all call sites or the thread pool.
    if getattr(args, "probe", False):
        os.environ["MIND_GOAL_SELECTOR_PROBE"] = "1"
    # One parse of each goal queue per run, however many preconditions resolve a goal
    # referent (predicate.goal_store_memo, ).
    from predicate import goal_store_memo
    with goal_store_memo():
        {"select": cmd_select, "blocked": cmd_blocked}[args.command](args)


if __name__ == "__main__":
    main()
