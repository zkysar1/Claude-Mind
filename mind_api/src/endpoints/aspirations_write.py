"""POST /v1/aspirations/add-goal?asp_id=<a>  and  POST /v1/aspirations/update-goal

Writer endpoints over the daemon write infrastructure (file_locks +
history + changelog) PLUS in-process invocation of the extracted gates.

Pipeline (the only one: aspirations.py has no add-goal command any more):

  add-goal:
    Advisories (warn-only, surfaced in `warnings` array on 200 responses):
      1. user_leg_scope         (gates.user_leg_scope.evaluate)
      2. description_length     (gates.description_length.evaluate) +
                                 telemetry to META_DIR
      2b. approval_reference    (gates.approval_reference.evaluate) +
                                 telemetry to META_DIR — warns on the
                                 fabricated-approval shape (g-115-2857)
    Mutators (run before any blocker that might fire on the field):
      3. category               — "uncategorized" when none was given. Never
                                 guessed from the text (g-378-19078)
      4. work_class resolver    (_work_class.resolve) — sets goal.work_class
                                 from goal.category if absent
    Blockers (return 400 on block; ordered to fail-fast before slow I/O):
      5. origin-signal-gate     (gates.origin_signal.evaluate) — blocks when
                                 agent-sourced and missing/invalid signal.
                                 Layer-D auto-derive may patch goal.origin_signal.
                                 Override: X-Mind-Override-Signal.
    Mutator (uses fields the origin-signal gate may have just patched):
      6. capability-route-gate  (gates.capability_route.evaluate) — sets
                                 goal.intended_agent if absent. Override:
                                 X-Mind-Route-To explicit assignment.
    Blockers (continue):
      7. goal-duplication-gate  (gates.goal_duplication.evaluate) — blocks
                                 on peer-work overlap. Override:
                                 X-Mind-Override-Duplication.
      8. scaffolded-exploration (gates.scaffolded_exploration.evaluate) —
                                 only fires on Apply: + product-category +
                                 no discovered_by. Override:
                                 X-Mind-Override-No-Investigate.

  update-goal (unchanged from PR 7b):
    - uncommitted-work-gate (gates.uncommitted_work.evaluate) on status→completed.
      Override: X-Mind-Override-Uncommitted.
    - capability-gate (gates.capability.evaluate) on non-empty defer_reason.
      Override: X-Mind-Force-Defer. Layer-D auto-Unblock filing is NOT
      performed here — daemon returns the suggestion in the payload; auto-
      filing lives in aspirations.py cmd_update_goal (CLI path, which
      wrappers no longer call — daemon-only since 2026-05-14).

Out of scope here — these live only in the CLI path, so daemon-routed
writes (i.e. every wrapper write) do NOT get them:
  - structured-prefix validation, defer_reason_set_at / blocker_ref
    cascades (the rest of cmd_update_goal's mutation pipeline)
  - blocker-create-gate (used by a different code path — CREATE_BLOCKER)
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..jsonl_cache import cache as _jsonl_cache
from .. import file_locks, history, changelog

# file_locks.py inserts core/scripts onto sys.path at import time, so the
# bare imports below resolve. _fileops gives us the atomic-write-with-retry
# policy (single source of truth for OneDrive contention); the gates
# package gives us the pure evaluate() functions extracted in PR 7a.
from _fileops import _atomic_write_with_fallback  # noqa: E402
from storage_backend import get_backend  # noqa: E402  # s5c: own-cloud read freshness
from _owncloud_composite import decode_whole as _decode_whole  # noqa: E402  #  transport seam +  U3 composite join
from ..agent_paths import (  # noqa: E402
    assert_not_cruft, SESSIONS_DIRNAME, SESSION_DIRNAME,
)
import _gate_log  # noqa: E402
from _cadence_anchor import is_deliberate_raise as _is_deliberate_raise  # noqa: E402
# B9-deep: single-source census math (NOT a 3rd mirror) — folds evicted goals
# back into progress so goal eviction is metric-neutral. _goal_census is a pure
# leaf, resolvable via the same core/scripts sys.path entry file_locks adds.
from _goal_census import effective_counts as _effective_counts, census_completed as _census_completed  # noqa: E402
from _goal_census import all_evicted_ids as _all_evicted_ids  # noqa: E402  #  mint-site tombstone awareness
#  FINDING 2: the terminal-status set, imported rather than re-typed.
# _goal_census.TERMINAL_STATUSES is drift-tested against its definition sites by
# tests/test_goal_eviction_invariance.py::test_abandoned_status_set_no_drift; the
# local literal this replaces was pinned by nothing. Aliased (not used directly)
# so all 13 existing `_TERMINAL_GOAL_STATUSES` references stay untouched.
from _goal_census import TERMINAL_STATUSES as _CENSUS_TERMINAL_STATUSES  # noqa: E402
# : the goal-field allowlist. Imported (never re-typed) so this LIVE
# daemon path and aspirations.py::cmd_update_goal share one list — a hand-copied
# twin here would drift silently while the CLI-side list still looked correct,
# which is the guard-742/547 class this codebase keeps re-learning.
from _goal_fields import (  # noqa: E402
    is_known as _is_known_goal_field,
    unknown_field_error as _unknown_goal_field_error,
    skip_kind_problem as _skip_kind_problem,  # 
    goals_rewrite_structured_error as _goals_rewrite_structured_error,
    stamp_handoff as _stamp_handoff,
)
# : claim()'s terminal-status refusal. REUSED, not redefined —
# _goal_census.TERMINAL_STATUSES is drift-tested against
# aspirations.TERMINAL_GOAL_STATUSES by
# tests/test_goal_eviction_invariance.py::test_abandoned_status_set_no_drift, and
#  /  both record that this definition is already duplicated
# across subsystems. A fresh literal here would make that worse.
from _goal_census import TERMINAL_STATUSES as _TERMINAL_STATUSES  # noqa: E402
import _aspirations_resurrection as _resurrection  # noqa: E402  # archive-sweep resurrection predicate SSOT (2026-08-16)
import goal_id_patterns  # noqa: E402  # : single source for the goal-id grammar (ONE SEQUENCE fragment, guard-1161)
import _decomposed_dependents  # noqa: E402  #  — shared with the CLI's cmd_update_goal
import _reopen_stamp  # noqa: E402  #  - shared with the CLI's cmd_update_goal and coordination_merge
import _goal_field_stamp  # noqa: E402  #  - shared with the CLI's cmd_update_goal, _decomposed_dependents and coordination_merge
import reducer_selection_policy  # noqa: E402  #  - the selector's own not-due hold reader, shared with the CLI's cmd_update_goal
# : claim() re-reads a deferred goal's stored gate under the write
# lock. The SSOT time gate — shared with the selector, defer-recheck and
# groom — so a claim can never agree with a DIFFERENT reading
# of "still deferred". The defer-prefix list is already imported below as
# _STRUCTURED_DEFER_PREFIXES (gates.defer_classifier).
from _deferred_until import has_future_deferred_until as _has_future_deferred_until  # noqa: E402  # 
from turn_open import goal_has_open_turn as _goal_open_turn  # noqa: E402  #  - open-merge-TURN recogniser SSOT, shared with goal-selector._open_turn_goal_ids and worker_execute._open_turn_allow_early_reason
from gates.origin_signal import evaluate as _origin_signal_eval  # noqa: E402
# Aspiration plan check (): the same evaluate() the pre-flight CLI runs, so a
# project filed without a plan is flagged at the write, report-only until enforce flips.
from gates.aspiration_plan import evaluate as _aspiration_plan_eval  # noqa: E402
from gates.aspiration_plan import DEFAULT_CONFIG as _PLAN_DEFAULT_CONFIG  # noqa: E402
from gates.intake_route import apply as _intake_route_apply, load_config as _intake_route_config  # noqa: E402  # 
# The config readers below each parse the whole 214 KB core/config/aspirations.yaml per
# call: 0.564 s pure-Python against 0.038 s through libyaml, identical objects (measured
# 2026-10-28, ). _yaml_load says why it falls back.
from _yaml_load import safe_load as _yaml_safe_load  # noqa: E402
from gates.goal_duplication import evaluate as _goal_duplication_eval  # noqa: E402
from gates.aspiration_supply import (  # noqa: E402
    evaluate as _aspiration_supply_eval,
    evaluate_close as _aspiration_supply_close_eval,  # 
    GATE_ID_CLOSE as _SUPPLY_CLOSE_GATE_ID,
    load_tree_keys as _supply_tree_keys,
    DEFAULT_CONFIG as _SUPPLY_DEFAULT_CONFIG,
)
# Outcome-ledger close gate: the ONE predicate every completion path calls
# (complete, complete_intent, update_aspiration status=completed).
from gates.outcome_proof import (  # noqa: E402
    evaluate_close as _outcome_proof_close_eval,
    GATE_ID as _OUTCOME_PROOF_GATE_ID,
    OVERRIDE_HEADER as _OUTCOME_PROOF_HEADER,
)
from gates.operator_offload import evaluate as _operator_offload_eval  # noqa: E402
from gates.uncommitted_work import evaluate as _uncommitted_work_eval  # noqa: E402
from gates.uncommitted_work import refusal_body as _uncommitted_work_refusal  # noqa: E402
from gates.capability import evaluate as _capability_eval  # noqa: E402
from gates.capability import unblock_goal_title as _unblock_goal_title  # noqa: E402
from gates.capability import unblock_target as _unblock_target  # noqa: E402
from gates.completion_artifact import evaluate as _completion_artifact_eval  # noqa: E402
from gates.residual_work import (  # noqa: E402
    evaluate as _residual_work_eval,
    find_existing_successor as _rw_find_existing_successor,
    build_successor_goal as _rw_build_successor,
    candidate_carrier_remedy as _rw_candidate_remedy,
)
from gates.deferred_outcomes import (  # noqa: E402  ()
    evaluate as _deferred_outcomes_eval,
    liveness_problems as _deferred_outcomes_liveness,  # 
    refusal_text as _deferred_outcomes_refusal,
    resolve_append as _deferred_outcomes_resolve_append,  # 
    validate_value as _deferred_outcomes_validate,
)
from _override_helpers import audit_bulk_override as _audit_bulk_override  # noqa: E402
# PR 7c additions:
from gates.scaffolded_exploration import evaluate as _scaff_eval  # noqa: E402
from gates.deadline_date import evaluate as _deadline_date_eval  # noqa: E402
from gates.capability_route import evaluate as _cap_route_eval, ACTIVE_AGENTS as _ACTIVE_AGENTS  # noqa: E402
from gates.field_shrink import evaluate as _field_shrink_eval  # noqa: E402
from gates.goal_count_census import (  # noqa: E402
    count_goals as _census_count_goals,
    evaluate as _census_eval,
)
from gates.closure_evidence import owed_deferral_pairs as _owed_deferral_pairs  # noqa: E402  ()
from gates.closure_would_block import (  # noqa: E402  (, report-only)
    GATE_ID as _CWB_GATE_ID,
    PATH_COMPLETE_BY as _CWB_PATH_COMPLETE_BY,
    PATH_UPDATE_GOAL as _CWB_PATH_UPDATE_GOAL,
    evaluate as _cwb_eval,
)
from gates.constraint_satisfiable import evaluate as _constraint_satisfiable_eval  # noqa: E402  ()
from gates.lane_pin import evaluate as _lane_pin_eval  # noqa: E402
from gates.independent_read import evaluate as _independent_read_eval  # noqa: E402  # 
from gates.independent_read import (  # noqa: E402  # 
    is_read_goal as _ir_is_read_goal,
    not_by_list as _ir_not_by_list,
    not_by_problem as _ir_not_by_problem,
    text_exclusions as _ir_text_exclusions,
)
from gates.reallocation_exempt import (  # noqa: E402  ( SSOT)
    evaluate as _realloc_exempt_eval,
    idle_agents as _realloc_idle_agents,
    confirms_dormant as _realloc_confirms_dormant)
from gates.body_hold import evaluate as _body_hold_eval  # noqa: E402  ( SSOT)
from gates.body_hold import evaluate_carrier as _body_carrier_eval  # noqa: E402  ()
from gates.description_length import evaluate as _desc_len_eval  # noqa: E402
from gates.depends_on_consistency import evaluate as _depends_on_eval  # noqa: E402
from gates.intended_agent_vocab import evaluate as _intended_agent_vocab_eval  # noqa: E402
from gates.capability_vocab import evaluate as _capability_vocab_eval  # noqa: E402  # 
from gates.capability_vocab import LOCUS_ROUTING_HINT as _CAP_LOCUS_HINT  # noqa: E402  # 
from gates.approval_reference import evaluate as _approval_ref_eval  # noqa: E402
from gates.goal_title import (  # noqa: E402  (goal-title standard, owner directive 2026-12-10)
    evaluate as _goal_title_eval,
    load_config as _goal_title_config,
    open_sibling_titles as _goal_title_open_siblings,
)
from gates.prose_verification import evaluate as _prose_verification_eval  # noqa: E402
from gates.verification_outcomes import evaluate as _verification_outcomes_eval  # noqa: E402
from gates.proving_lane_serves import evaluate as _proving_lane_serves_eval  # noqa: E402  # 
from gates.check_schema import evaluate as _check_schema_eval  # noqa: E402
from gates.paid_probe import evaluate as _paid_probe_eval  # noqa: E402  #  / guard-7798
from gates.paid_probe import introduced as _paid_probe_introduced  # noqa: E402
from gates import stored_waits as _wait_hygiene  # noqa: E402  # : retire spent stored waits, cap the live ones
from gates import net_backoff as _net_backoff  # noqa: E402  # : a time safety net may not re-offer a goal inside its backoff
from gates.user_leg_scope import (  # noqa: E402
    evaluate as _user_leg_scope_eval,
    VALID_USER_LEG_SCOPES as _VALID_USER_LEG_SCOPES,
)
from gates.defer_classifier import (  # noqa: E402
    is_narrative_defer as _is_narrative_defer,
    STRUCTURED_DEFER_PREFIXES as _STRUCTURED_DEFER_PREFIXES,
)
from gates.blocker_ref import (  # noqa: E402
    validate as _validate_blocker_ref,
    log_unstructured_override as _log_unstructured_override,
    is_live_lease as _is_live_lease,
)
from gates.credential_enum import (  # noqa: E402
    check as _check_credential_enum,
    refusal_message as _credential_enum_refusal,
)
from gates.defer_date import regate as _regate_defer_until  # noqa: E402
from _work_class import resolve as _resolve_work_class  # noqa: E402
from _goal_source import apply_default as _apply_goal_source_default  # noqa: E402
from _goal_source import apply_owner_provenance as _apply_owner_provenance  # noqa: E402
from _goal_source import owner_field_refusal as _owner_field_refusal  # noqa: E402
from _goal_source import guard_goals_rewrite as _guard_goals_rewrite  # noqa: E402
from _goal_source import INTERACTIVE_MODES as _OWNER_INTERACTIVE_MODES  # noqa: E402
import _owner_cite  # noqa: E402
import _session_binding  # noqa: E402

# Allowed intended_agent values — resolved lazily via the gate's
# `_active_agents()` accessor so a long-lived daemon picks up new agents
# added by /start after daemon spawn. Fresh-eyes review HIGH H1 (2026-05-18):
# the prior `_VALID_INTENDED_AGENTS = set(_ACTIVE_AGENTS) | {"either"}` was
# evaluated at import time and froze to `{"either"}` on a fresh install
# (before any /start had populated team-state.yaml), rejecting the new
# agent's own name. _active_agents() is mtime-cached, so the per-call cost
# is one stat() most of the time. "either" is the well-known sentinel for
# "no strong signal — defer to selector".
from gates.capability_route import _active_agents as _gate_active_agents  # noqa: E402

def _valid_intended_agents() -> set:
    return set(_gate_active_agents()) | {"either"}


def _recurring_routes_to_either(goal) -> bool:
    """True when a goal is RECURRING and carries no declared owner-constraint,
    so its cadence must not be tied to one agent's queue depth (g-115-8700).

    "unless they carry requires_capability or a box affinity" is the
    commissioning goal's wording, and those are ONE test, not two: measured
    2026-09-03, `requires_capability` is the only field in the goal schema that
    expresses where a goal can run (`_goal_fields.py` lists it; there is no
    requires_box / affinity / runs_on field anywhere in goal-selector.py or this
    module), and it is resolved per-BOX by `_runner_capabilities.py`. So a box
    affinity IS a requires_capability today. If a distinct affinity field is
    ever added, it belongs in this predicate — that is why the reasoning is
    written down rather than left as a bare `not goal.get(...)`.

    Presence is the test, not truthiness of the contents: a caller that went to
    the trouble of naming a capability has declared a constraint, and an empty
    list from a buggy caller should keep the goal pinned (conservative
    direction) rather than silently widen it.
    """
    if not goal.get("recurring"):
        return False
    return "requires_capability" not in goal


def _routes_away_from(intended_agent, agent_name) -> bool:
    """Daemon-side mirror of `aspirations.routes_away_from` ().

    Duplicated deliberately rather than imported: this module already keeps its
    own `_valid_intended_agents()` for the same layer-separation reason (the
    daemon resolves the roster through gates.capability_route, not through
    core/scripts/_agents). Keep the two in sync.

    Returns False for unset/None, "either", `agent_name` itself, AND any value
    outside the live vocabulary -- a retired agent or an unrecognized sentinel
    names nobody who can honor the routing, so refusing the claim stranded the
    goal permanently (it is invisible to the selector too). Conservative: an
    unresolvable roster ({"either"} alone) skips the vocabulary check.
    """
    # str() before strip(): see the CLI twin's comment -- the replaced
    # predicate compared with != and tolerated any type; a bare .strip() would
    # raise on a malformed value. Keep the two bodies byte-identical (a parity
    # test asserts it).
    ia = str(intended_agent or "").strip()
    if not ia or ia == "either" or ia == agent_name:
        return False
    # See the CLI twin for the full rationale: a roster-resolution failure must
    # never escape (the replaced predicate could not raise), and an unresolvable
    # roster takes the same conservative branch as an empty one. Bodies are kept
    # byte-identical -- a parity test asserts it.
    try:
        valid = _valid_intended_agents()
    except Exception:
        return True
    if len(valid) > 1 and ia not in valid:
        return False  # off-roster -> nobody can honor it -> treat as "either"
    return True

# Aspiration-level constants — mirrored from aspirations.py (DECISIONS.md #3).
_VALID_ASP_STATUSES = {"active", "paused", "completed", "retired"}
_VALID_PRIORITIES = {"HIGH", "MEDIUM", "LOW"}
_VALID_SCOPES = {"sprint", "project", "initiative"}
_VALID_COORDINATION_MODES = ("parallel", "serial", "mixed")

#  — the closed vocabulary for release_negatives[].kind. Ordered by
# what a consumer must be able to tell apart, not alphabetically:
#   locus      a machine/host/checkout barrier — ANOTHER BOX CAN RUN IT
#   capability a credential/identity/permission barrier — another box probably
#              CANNOT, since the fleet shares its principals (-b), so a
#              consumer that merges this into `locus` re-routes work to boxes
#              that also cannot run it. The distinction is the point of typing.
#   role       a Body-role barrier (worker holding reducer-only work)
#   not-due    not actually due: a recurring goal before its time, or a
#              deferred goal whose gate still holds (release() then renews a
#              structured defer's clock, )
#   progress   a partial advance; work remains but nothing is blocking
#   other      a real release fitting none of the above
# Absence is NOT a member: rows written before this field carry no kind, and
# consumers must read absent as UNMEASURED, never as a barrier.
# Mirrored by _REASON_KINDS in core/scripts/aspirations-release.sh; the pair is
# pinned by test_release_reason_kind.py::test_wrapper_and_daemon_token_sets_agree.
RELEASE_REASON_KINDS = frozenset({
    "locus", "capability", "role", "not-due", "progress", "other",
})


# Duplicated from aspirations.py — see DECISIONS.md #3 for the rationale.
# ⚠ DO NOT INLINE. Must match core/scripts/aspirations.py::VALID_GOAL_STATUSES
# (the SSOT) and endpoints/aspirations_query.py::VALID_GOAL_STATUSES exactly
# (guard-130). This copy is a REFUSAL GATE, so a value the SSOT accepts but this
# set omits makes the daemon reject the write outright. Parity is no longer only
# aspirational — tests/test_valid_goal_statuses_mirror_parity.py enforces all
# three ("a parity test could enforce" stood here unbuilt until ).
_VALID_GOAL_STATUSES = {
    "pending", "in-progress", "completed", "blocked",
    "skipped", "expired", "decomposed", "superseded",
    # `candidate` — intake state, NOT terminal ( / goal-intake-management §2).
    "candidate",
}
# Mirror of aspirations.py::TERMINAL_GOAL_STATUSES. Drives the
# terminal-status cascade (completed_at stamp, _clear_stale_blockers,
# claim clearing) — when this set diverges from upstream, the cascade
# desyncs. THE MIRROR IS RETIRED (): this is now an alias for the
# drift-tested _goal_census.TERMINAL_STATUSES imported above, so there is one
# definition and nothing left to keep in sync by eye. The comment that stood
# here said "parity is enforced by visual mirror only; no automated test yet"
# — true when written, and exactly the shape that tells you nothing when it
# breaks. Contents were verified IDENTICAL before the swap (both
# {completed, skipped, expired, decomposed, superseded}), so this is a pure
# subtraction, not a behaviour change. frozenset vs set is immaterial: all 13
# use sites in this module are `in` / `not in` membership tests.
# guard-5564 discharged: the name is module-private, no other module imports
# it, and test_goal_eviction_invariance::test_abandoned_status_set_no_drift
# never named this file — which is precisely why the literal drifted unowned.
_TERMINAL_GOAL_STATUSES = _CENSUS_TERMINAL_STATUSES
_ASP_ID_RE = re.compile(r"^asp-(\d{3}|xw-\d{8}T\d{6})$")  # asp-xw-<ts> cross-world ids (mirrors aspirations.py::ASP_ID_RE; companion to _GOAL_ID_RE xw branch below)
_GOAL_ID_RE = goal_id_patterns.GOAL_ID_ANCHORED  # SEQUENCE IS OPEN-ENDED (guard-1161) — the daemon twin of aspirations.py::GOAL_ID_RE. It is a growing counter and every bound on it expired in production:  (2026-05-19),  (2026-09-15), each a fleet-wide filing outage. Do NOT re-bound it. The ASPIRATION half stays \d{3} (different axis); g-xw-<ts>-NN cross-world ids ( made them selector-visible but the update/close path still rejected them -> stuck at 0/1 forever). The literal now lives in goal_id_patterns.py (): CLI and daemon import the SAME object, so the two cannot diverge. The .pattern consumer below (docstring build) stays valid.


def _goals_field_problem(value) -> "str | None":
    """Why ``value`` may not be written as an aspiration's ``goals`` field, or None.

    Every element must be a FULL goal record — a dict with a valid ``id``, a non-empty
    ``title`` and a known ``status``. Measured 2026-08-29 (coach-w4): a Body trying to
    close one goal rewrote the parent's ``goals`` as ``[{"goal_id": …, "status": …}, …]``
    — no id, no title, no verification — and the write was accepted; the two real goal
    records became fifteen stubs (thirteen of them invented), every ``goal-selector.sh
    select`` on the fleet then died on ``KeyError: 'id'``, and the records had to be put
    back from the .history snapshot. A goals-field write is a structural edit; a single
    goal's fields change through aspirations-update-goal.sh / iteration-close.sh.
    """
    redirect = (" To change one goal use aspirations-update-goal.sh <goal-id> <field> "
                "<value>; to close one use iteration-close.sh --phase verify --goal "
                "<goal-id> --status <completed|blocked|skipped> --source <world|agent>.")
    if not isinstance(value, list):
        return f"'goals' must be a list of full goal records, got {type(value).__name__}." + redirect
    seen = set()
    for i, g in enumerate(value):
        if not isinstance(g, dict):
            return f"goals[{i}] is {type(g).__name__}, not a goal record." + redirect
        gid = g.get("id")
        if not isinstance(gid, str) or not _GOAL_ID_RE.match(gid):
            hint = (f" (it carries 'goal_id': {g.get('goal_id')!r} — a stub, not a record)"
                    if "goal_id" in g else "")
            return (f"goals[{i}] has no valid 'id'{hint}; every element must be the FULL "
                    f"goal record (id, title, status, verification, …)." + redirect)
        if gid in seen:
            return f"goals[{i}] repeats id {gid}."
        seen.add(gid)
        if not isinstance(g.get("title"), str) or not g["title"].strip():
            return f"goals[{i}] ({gid}) has no 'title'; a stub is not a goal record." + redirect
        if g.get("status") not in _VALID_GOAL_STATUSES:
            return (f"goals[{i}] ({gid}) has invalid status {g.get('status')!r}. "
                    f"Valid: {sorted(_VALID_GOAL_STATUSES)}")
    return None
# Mirrors aspirations.py::_AGENT_NAME_RE. Catches flag-name leak into the
# agent_name positional/query slot (, 2026-05-14).
_AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")

# Mirror of aspirations.py::_UNBLOCK_ACTIVE_STATUSES. Drives the
# Layer-D dedup scan: only pending/in-progress Unblock goals block a fresh
# filing — completed/blocked/skipped/expired/decomposed Unblocks do NOT
# (the original failure may have recurred and warrant a fresh routing).
_UNBLOCK_ACTIVE_STATUSES = ("pending", "in-progress")
# Mirror of aspirations.py's circuit-breaker constants (): N resolved
# same-parent Unblocks mean the defer->Unblock loop is cycling on a STANDING block.
_UNBLOCK_RESOLVED_STATUSES = ("completed", "skipped")
_UNBLOCK_CIRCUIT_BREAKER_THRESHOLD = 3


# ---------------------------------------------------------------------------
# JSONL read/write helpers (small, daemon-local — no _fileops globals)
# ---------------------------------------------------------------------------

def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    """Plain JSONL read. Used for read-modify-write where the cache's no-
    mutation contract would force a deepcopy anyway."""
    # s5c (own-cloud): force-fresh via the backend before reading. In-lock RMW
    # callers get lost-update prevention + the If-Match fence etag; plain probe
    # reads get the latest remote state. No-op on LocalBackend.
    get_backend().refresh(path)
    items: List[Dict[str, Any]] = []
    if not path.exists():
        return items
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            items.append(json.loads(line))
    return items


def _atomic_write_jsonl(path: Path, items: List[Dict[str, Any]]) -> None:
    """Write items to `path` via _fileops' atomic-write-with-retry helper.

    Delegates so daemon and fallback-path writes share ONE retry policy.
    The helper retries os.replace on PermissionError/OSError (Windows anti-
    virus + OneDrive reparse points are the dominant offenders) and, after
    exhausting retries, falls back to in-place rewrite. Telemetry sidecars
    in _fileops degrade gracefully when WORLD_DIR/META_DIR are unset.
    """
    assert_not_cruft(path.parent, "mkdir (_atomic_write_jsonl)")
    path.parent.mkdir(parents=True, exist_ok=True)

    def _write(handle):
        for item in items:
            handle.write(json.dumps(item, ensure_ascii=True) + "\n")

    _atomic_write_with_fallback(
        path, _write, fallback_counter_key="daemon_aspirations_write")


# ── cross-call goal-count census () ──────────────────────────────
# The expectation lives in aspirations-meta.json beside the store, under
# `goal_count`, written by _census_persist after every successful update_goal
# write. It is deliberately NOT a new file: meta_update already owns this path,
# so the count travels with the store's own metadata and needs no new sync
# tier. Both helpers are fail-open by contract — a census that cannot read its
# expectation must never abort the fleet's hot write path (the gate module
# itself has no try/except, per guard-3803; the fail-open surface belongs
# HERE, at the call site, where it cannot cover the verdict's construction).

def _census_meta_path(base_dir: Path) -> Path:
    return base_dir / "aspirations-meta.json"


def _census_expected(base_dir: Path):
    """Goal count persisted by the previous successful write, or None."""
    try:
        path = _census_meta_path(base_dir)
        if not path.exists():
            return None
        with path.open("r", encoding="utf-8") as f:
            meta = json.load(f)
        if not isinstance(meta, dict):
            return None
        value = meta.get("goal_count")
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        return None
    except Exception:
        return None


def _census_persist(base_dir: Path, count: int) -> None:
    """Record the post-write goal count as the next call's expectation.

    Ordering is load-bearing: this runs AFTER the store write succeeds, so a
    crash between the two leaves the expectation STALE-LOW. That is the safe
    direction — a low expectation makes the next comparison read as an
    INCREASE, which never reports. A stale-HIGH expectation would manufacture
    a false anomaly on the next healthy read.
    """
    try:
        path = _census_meta_path(base_dir)
        meta = {}
        if path.exists():
            with path.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                meta = loaded
        if meta.get("goal_count") == count:
            return
        meta["goal_count"] = count
        tmp = path.with_suffix(path.suffix + ".census-tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=True)
            f.write("\n")
        # Path.replace, NOT os.replace: this module has NO module-level
        # `import os` (only function-local ones), so
        # os.replace here raises NameError — which the fail-open `except`
        # below would swallow, leaving the expectation never written and the
        # census permanently blind while every branch looked healthy. Caught
        # pre-ship by exercising the write instead of only compiling it.
        tmp.replace(path)
    except Exception:
        return


# ── closure would-block observation () ────────────────────────────
# REPORT ONLY. These helpers record what a closure-evidence gate WOULD refuse at
# the two daemon chokepoints that never reach iteration-close.sh do_verify's real
# gate (update_goal status=completed, complete_by), and they can refuse nothing:
# no helper returns a value a caller branches on to stop a write. The gate module
# has no try/except (guard-3803); the fail-open surface is HERE, so a fault is
# counted as a `fail_open` firing instead of vanishing. Observe BEFORE the write
# pops the claim (the population is read off it); record AFTER the write has
# persisted, so a refused or lost close leaves no row.

def _cwb_observe(ctx, goal: dict, closure_path: str):
    """The observation for closing `goal` now, or None when the evaluation faulted."""
    try:
        return _cwb_eval(
            goal, closure_path=closure_path,
            request_sid=ctx.query.get("sid"),
            closer_role=ctx.headers.get("x-mind-body-role"))
    except Exception as exc:  # noqa: BLE001 - an observation must never abort a close
        try:
            _gate_log.log(
                _CWB_GATE_ID, "fail_open",
                caller=f"daemon:{closure_path}",
                gate_error=f"{type(exc).__name__}: {exc}",
                payload={"goal_id": goal.get("id")},
                meta_dir=ctx.paths.meta,
                agent_name=ctx.paths.agent_name or None)
        except Exception:  # noqa: BLE001
            pass
        return None


def _cwb_record(ctx, goal_id: str, obs: dict) -> None:
    """Log one close observation. `payload` is `{"goal_id": ...}` so its hash is the
    one closure-evidence-gate.py logs for the same goal, which is how a report tells
    a close the real gate saw from one it did not."""
    try:
        _gate_log.log(
            _CWB_GATE_ID, "pass",        # report-only: evaluated, allowed
            caller=f"daemon:{obs['closure_path']}",
            trigger_matched=obs["decision_path"],
            payload={"goal_id": goal_id},
            extra={"event": "close",
                   **{k: v for k, v in obs.items() if k != "decision_path"}},
            meta_dir=ctx.paths.meta,
            agent_name=ctx.paths.agent_name or None)
    except Exception:  # noqa: BLE001 - telemetry must not break a close
        return


def _cwb_record_outcome_class(ctx, goal_id: str, goal: dict, fields: dict) -> None:
    """Log the outcome_class stamp that follows a close. iteration-close.sh writes it
    through update-goal-fields AFTER the status commit, so the close row cannot carry
    it; the report joins this row to the close by goal id."""
    try:
        if "outcome_class" not in fields:
            return
        _gate_log.log(
            _CWB_GATE_ID, "noop",
            caller="daemon:update_goal_fields",
            trigger_matched="outcome-class-stamp",
            payload={"goal_id": goal_id},
            extra={"event": "outcome_class",
                   "outcome_class": str(fields.get("outcome_class") or "")[:16],
                   "goal_status": goal.get("status")},
            meta_dir=ctx.paths.meta,
            agent_name=ctx.paths.agent_name or None)
    except Exception:  # noqa: BLE001
        return


def _verify_goal_persisted(live_path: Path, asp_id: str, goal_id: str) -> bool:
    """never-success-without-persistence invariant ().

    Under own-cloud, a bare-``file_locks.locked()`` write can RETURN without
    the goal reaching S3 — the 2026-07-14 forensic specimen: add-goal returned
    HTTP 200 + a complete success-shaped goal JSON with id g-115-2083 (computed
    from a ~34h-stale local mirror, max=2082 vs true max=2203), ZERO conflict
    logged, and NOTHING persisted (dual-store read-backs on two fleet boxes show
    no trace). The bare-locked path does not carry ``locked_rmw``'s 412-retry,
    and a *silent* no-conflict loss (stale-mirror fenced PUT that resolves
    away) is invisible to a conflict-only guard anyway.

    Confirm the goal landed in the AUTHORITATIVE store by reading the
    aspiration file's S3 object DIRECTLY (raw ``get_object``) — NOT through the
    local mirror the daemon just wrote (a mirror-routed read, even
    ``force_fresh``, can return the local copy and mask the loss; same raw-S3
    discipline as ``liveness_check.py``, g-115-2149).

    CONSERVATIVE fail-open — this can only ADD an error-return for a
    definitively-lost write, NEVER turn a real fleet-wide success into a false
    failure. Returns True (assume persisted) on the local backend (the local
    write IS authoritative) and on ANY read/parse error or missing-aspiration;
    returns False ONLY when a clean raw-S3 read shows the aspiration PRESENT but
    the goal ABSENT — the specimen's exact signature. Correctness rests on the
    write being S3-synchronous (``atomic_write`` -> backend ``_put`` ->
    ``s3.put_object(IfMatch=...)``; a 412 is an atomic reject) so read-after-PUT
    reflects true persistence under S3 strong consistency.
    """
    status, _goal = _authoritative_goal_lookup(live_path, asp_id, goal_id)
    return status != "goal-absent"


def _authoritative_goal_lookup(live_path: Path, asp_id: str, goal_id: str):
    """Shared raw-S3 authoritative-store goal fetch ( / ).

    The read-back core behind _verify_goal_persisted (add_goal) and
    _verify_claim_persisted (claim) — one helper, multiple call sites.
    Returns (status, goal_record):

      ("no-verify", None)   — cannot verify: local backend (the local write IS
                              authoritative), backend unavailable, raw S3 read
                              error, parse anomaly, or aspiration absent from
                              the raw read. Callers MUST fail open (assume
                              persisted) — see _verify_goal_persisted's
                              conservative-fail-open contract.
      ("goal-absent", None) — clean raw-S3 read: aspiration PRESENT, goal id
                              ABSENT (the g-115-2208 loss signature).
      ("found", goal)       — the goal record as stored in the authoritative
                              store (field checks belong to the caller).
    """
    import sys  # local-import convention (this module imports sys per-function)

    try:
        be = get_backend()
    except Exception:  # noqa: BLE001 — backend unavailable -> can't verify -> assume ok
        return "no-verify", None
    # LocalBackend (no S3 surface): the local write IS authoritative.
    if not all(hasattr(be, a) for a in ("s3", "bucket", "_s3_key")):
        return "no-verify", None
    try:
        key = be._s3_key(str(live_path))
    except Exception:  # noqa: BLE001 — cannot even derive the key -> fail-open
        return "no-verify", None
    fast = _head_etag_fast_path(be, key, live_path, asp_id, goal_id)
    if fast is not None:
        return fast
    try:
        obj = be.s3.get_object(Bucket=be.bucket, Key=key)
        # : decode through the one transport seam — the store may be
        # gzip on the wire (magic-byte authoritative; plain passes through).
        #  U3: a composite head is joined to the whole file first; the head
        # alone holds no goal, so reading it raw would answer no-verify.
        raw = _decode_whole(be, key, obj).decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001 — raw S3 read failed -> fail-open
        print(f"[daemon] persistence read-back unavailable "
              f"({type(e).__name__}); assuming persisted (fail-open, g-115-2208)",
              file=sys.stderr)
        return "no-verify", None
    try:
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if rec.get("id") == asp_id:
                # Aspiration present in the authoritative store — the goal
                # either landed (persisted) or was lost.
                for g in (rec.get("goals") or []):
                    if g.get("id") == goal_id:
                        return "found", g
                return "goal-absent", None
    except Exception:  # noqa: BLE001 — parse anomaly -> fail-open
        return "no-verify", None
    # Raw S3 read succeeded but the aspiration itself is absent — a
    # whole-aspiration anomaly (or sharding) we cannot pin to this goal;
    # fail-open rather than risk a false failure.
    return "no-verify", None


def _head_etag_fast_path(be, key: str, live_path: Path, asp_id: str, goal_id: str):
    """: answer the persistence read-back from the LOCAL mirror when a
    HEAD proves S3's head IS the bytes this process last wrote or read.

    `OwnCloudBackend._put` records the PUT response ETag in `be._etags[key]`
    after every successful fenced PUT, and `_refresh` records the ETag it last
    downloaded. A HEAD (free of data-transfer charges) whose ETag equals that
    fence proves the object S3 serves right now is byte-identical to the local
    mirror, so parsing the mirror answers "did the goal persist?" exactly as
    the full GET would. The GET it replaces is the whole store — 6.5 MB gzip on
    the wire for world/aspirations.jsonl, measured 2026-08-29 at 60-108 such
    read-backs per hour fleet-wide (one per add/claim/critical transition),
    ~$25-45/mo of the S3 bill.

    Returns ("found", goal) ONLY on the equal-ETag AND goal-present-locally
    path. Every other outcome returns None so the caller falls through to the
    full GET+parse unchanged: no fence recorded (fresh daemon, machine-local
    path), HEAD raised or reports absent, ETag mismatch (a peer wrote since —
    the merge may or may not have kept the goal, and only the authoritative
    bytes can say), local mirror unreadable, or goal absent from the mirror.
    So the g-115-2208 loss-signature detection and the fail-open contract are
    exactly as before; the fast path can never turn a loss into a false
    "found", because an equal ETag means the bytes S3 holds ARE the bytes
    being parsed.
    """
    fence = (getattr(be, "_etags", None) or {}).get(key)
    if not fence:
        return None
    try:
        st = be.stat(live_path)  # S3 HEAD; None when absent
    except Exception:  # noqa: BLE001 — HEAD unavailable -> the full read decides
        return None
    if st is None:
        return None
    if str(getattr(st, "version", "") or "").strip('"') != str(fence).strip('"'):
        return None
    try:
        local_fn = getattr(be, "_local", None)
        mirror = Path(local_fn(live_path)) if callable(local_fn) else Path(live_path)
        raw = mirror.read_text(encoding="utf-8", errors="replace")
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if rec.get("id") == asp_id:
                for g in (rec.get("goals") or []):
                    if g.get("id") == goal_id:
                        return "found", g
                return None  # present-but-absent locally: let the GET decide
    except Exception:  # noqa: BLE001 — local anomaly -> the full read decides
        return None
    return None


def _verify_claim_persisted(live_path: Path, asp_id: str, goal_id: str,
                            agent_name: str,
                            claim_sid: Optional[str] = None) -> bool:
    """never-success-without-persistence invariant for claim() ().

    The add_goal guard checks goal EXISTENCE; a lost CLAIM leaves the goal
    present with ``claimed_by`` unset/stale — the two fleet-box specimens
    (2026-07-16): claim returned complete success JSON with claimed_by set,
    raw-store read-back showed claimed_by=None moments later. Silent claim
    loss is a cross-agent DOUBLE-CLAIM hazard (two agents each holding a
    success response for the same goal).

    Same conservative fail-open contract as _verify_goal_persisted: returns
    False ONLY on a clean raw-S3 read where the claim is definitively absent
    — goal present with ``claimed_by != agent_name``, or goal absent entirely
    (a clean read that lacks the goal also lacks the claim). Local backend
    and every read/parse failure assume persisted (True).

    claim_sid (g-115-8090): claimed_by is the AGENT name, which every Body of
    one agent shares, so a peer Body's claim that landed over this one in the
    same instant reads as persisted on the name alone. When the caller sent a
    session id, the read-back must also carry THAT sid in claimed_by_sid;
    another sid there is a claim that did not survive, and the caller is told
    at claim time instead of at its first commit.
    """
    status, g = _authoritative_goal_lookup(live_path, asp_id, goal_id)
    if status == "no-verify":
        return True
    if status == "goal-absent":
        return False
    g = g or {}
    if g.get("claimed_by") != agent_name:
        return False
    return not claim_sid or g.get("claimed_by_sid") == claim_sid


# Critical update-goal fields: a swallowed PUT on one of these time-travels
# the goal's lifecycle state (re-served claim, un-deferred defer, resurrected
# completion) — the  class. Deliberately NOT every field: the
# verification costs one raw-S3 GET per write, acceptable at release/defer/
# complete frequency, not for bulk field edits ( cost note).
_CRITICAL_TRANSITION_FIELDS = {"status", "defer_reason"}


def _verify_transition_persisted(
        live_path: Path, asp_id: str, goal_id: str,
        expected: Dict[str, Any]) -> Tuple[bool, List[Dict[str, Any]]]:
    """never-success-without-persistence invariant for critical goal
    TRANSITIONS — update-goal status/defer_reason, release, complete-by
    (g-115-2429; siblings: add_goal g-115-2208, claim g-115-2306).

    A swallowed transition PUT leaves the goal PRESENT in the authoritative
    store with the OLD field values — the g-115-2351 specimen (2026-07-16):
    a release+defer write was locally applied and local-read-back verified,
    but the store PUT silently resolved away (rb-3636 mechanism B); the
    daemon-restart re-sync (guard-1043) later pulled the stale store copy
    back over local and the goal time-traveled 7h (rb-3744: local read-back
    is necessary, not sufficient).

    ``expected`` maps each just-written critical field to its final
    in-memory value (post in-lock cascades — compare what the endpoint
    actually persisted, not the caller's raw input). Persisted iff a clean
    raw-S3 read shows the goal present with EVERY expected field equal
    (``None`` expects absent-or-null, so cleared fields verify too).

    Same conservative fail-open contract as the sibling verifiers:
    "no-verify" (local backend, backend/read/parse failure, aspiration
    absent) → True; goal ABSENT on a clean read → False (the store lacks
    the goal, so it certainly lacks the transition).

    RETURNS ``(persisted, mismatches)``. ``mismatches`` is a list of
    ``{"field", "expected", "observed"}`` — empty whenever ``persisted`` is
    True. THE SECOND ELEMENT IS THE POINT (g-115-8502): this predicate used
    to return a bare ``all(...)``, so every one of the three call sites could
    report only THAT a critical transition had not persisted, never WHICH
    field disagreed. Six failed closes of a recurring goal were measured
    from the outside over two days (achievedCount 66 -> 72, so every
    "failed" write had in fact LANDED) and the failing key could not be
    named from any of them, because nothing here ever emitted it.

    The signature changed rather than gaining an optional out-parameter
    DELIBERATELY (guard-3292): an optional diagnostic has no failure mode at
    the call site — omitting it raises nothing and exits 0 — so two of the
    three sites would have stayed silently undiagnosable, which is the exact
    state this change exists to end. Making it part of the return forces
    every site, present and future, to hold the detail.

    Values are NOT short by construction — `_CRITICAL_TRANSITION_FIELDS`
    includes `defer_reason`, which is narrative and, per probe-before-defer,
    is SUPPOSED to cite probe output. Measured on the live queue 2026-09-01
    (157 goals carrying one): median 1,044 chars, p90 2,129, max 5,204, with
    133 of 157 over 500. Rendered raw at both ends of a mismatch that is over
    10 KB in an HTTP error body and a stderr line, so
    `_format_transition_mismatches` caps each value — see the cap's own note
    on why the length is printed rather than the tail dropped silently. The
    structured list returned here stays UNCAPPED; only the rendering is
    bounded, so a future consumer loses nothing.
    """
    status, g = _authoritative_goal_lookup(live_path, asp_id, goal_id)
    if status == "no-verify":
        return True, []
    if status == "goal-absent":
        return False, [{"field": "<goal>", "expected": "present",
                        "observed": "absent"}]
    g = g or {}
    mismatches = [{"field": f, "expected": v, "observed": g.get(f)}
                  for f, v in expected.items() if g.get(f) != v]
    return (not mismatches), mismatches


_MISMATCH_VALUE_CAP = 120


def _cap_mismatch_value(value: Any) -> str:
    """repr(value), capped, ALWAYS naming the full length when it truncates.

    The length is not decoration. Two long `defer_reason`s that differ only
    past the cap render identically, so a bare ellipsis would turn a real
    disagreement into two strings that look the same — the caller would read
    the diagnostic as noise. Printing both lengths keeps a size difference
    visible, and an equal-length pair is then explicitly "differs somewhere
    past char 120" rather than silently nothing.
    """
    text = repr(value)
    if len(text) <= _MISMATCH_VALUE_CAP:
        return text
    return f"{text[:_MISMATCH_VALUE_CAP]}...<truncated, {len(text)} chars>"


def _format_transition_mismatches(mismatches: List[Dict[str, Any]]) -> str:
    """Compact one-line rendering of _verify_transition_persisted detail.

    Bounded on purpose: this string reaches an HTTP error body and a stderr
    log line, and `defer_reason` is a narrative field (measured max 5,204
    chars on the live queue). See _verify_transition_persisted's docstring.
    """
    if not mismatches:
        return "no field mismatch reported"
    return "; ".join(
        f"{m['field']}: expected={_cap_mismatch_value(m['expected'])} "
        f"observed={_cap_mismatch_value(m['observed'])}"
        for m in mismatches)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _validate_goal(goal: Dict[str, Any], *, require_id: bool = True) -> None:
    """Basic schema check — id format, status enum, type checks.

    Subset of aspirations.py::validate_goal. Skips verification-schema
    checks (those depend on cross-record state). There is no
    fuller path to send callers to — wrappers are daemon-only (2026-05-14)
    — so CLI-only checks that matter at write time are restored one by one
    as shared gates/ modules called from the ADD sites (the _assert_*
    siblings below; guard-547), never from here (see each for the
    update-path blast-radius reasoning).

    require_id=False is the g-328-29 auto-allocation path: the add endpoint
    mints goal ids in-lock AFTER validation, so id absence is legal there.
    An id that IS present must match the format either way.
    """
    gid = goal.get("id") or "<auto>"
    if require_id and "id" not in goal:
        raise ValueError("Goal missing 'id' field")
    if "id" in goal and not _GOAL_ID_RE.match(goal["id"]):
        raise ValueError(f"Invalid goal ID format: {goal['id']} (expected g-NNN-NN[N[N[N]]])")
    if "status" not in goal:
        raise ValueError(f"Goal {gid} missing 'status' field")
    if goal["status"] not in _VALID_GOAL_STATUSES:
        raise ValueError(f"Invalid goal status for {gid}: {goal['status']}")
    if "recurring" in goal and not isinstance(goal["recurring"], bool):
        raise ValueError(f"Goal {gid}: recurring must be a boolean")
    kind_problem = _skip_kind_problem(goal.get("skip_kind"))
    if kind_problem:
        raise ValueError(f"Goal {gid}: {kind_problem}")
    # A CLEARED interval_hours (present-but-None) is VALID (). The
    # key-presence form rejected it, so the documented recurring-retirement
    # sequence (recurring=false -> interval_hours=null -> lastAchievedAt=null)
    # produced a goal that could not change status AT ALL — completed AND
    # blocked both raised, while non-status writes kept working. A goal that
    # never had the key validated fine; a goal correctly retired could not
    # transition. Measured on  (bravo, 2026-09-02).
    # `is not None` keeps every other case identical: absent -> skip (as
    # before), 0 / negative / non-numeric -> still rejected.
    # Mirrored in core/scripts/aspirations.py::validate_goal — fix BOTH or the
    # CLI keeps rejecting what the daemon accepts (guard-742, guard-3275).
    if goal.get("interval_hours") is not None:
        v = goal["interval_hours"]
        if not isinstance(v, (int, float)) or v <= 0:
            raise ValueError(f"Goal {gid}: interval_hours must be a positive number")


def _assert_no_prose_drift(goal: Dict[str, Any], *, ctx=None) -> None:
    """Raise ValueError on prose-only verification drift ().

    The CLI validate_goal runs this check; the daemon _validate_goal subset
    historically omitted it, so daemon-path goal adds bypassed the gate
    entirely (realized FN: g-315-119, g-316-08). gates.prose_verification is
    the single-source module that restores CLI/daemon parity (guard-547).
    Called explicitly at the goal-ADD sites (add_goal, _validate_aspiration)
    rather than from _validate_goal so the status-update candidate validation
    (update_goal in-lock) does not retroactively block status changes on
    legacy prose-drift goals. ctx threads the calling agent's meta_dir /
    agent_name so the gate-firing record routes correctly (the module-level
    _gate_log.META_DIR is frozen — see _gate_log_layer_d).
    """
    verdict = _prose_verification_eval(
        goal,
        meta_dir=(ctx.paths.meta if ctx is not None else None),
        agent_name=((ctx.paths.agent_name or None) if ctx is not None else None),
    )
    if verdict["would_block"]:
        raise ValueError(verdict["message"])


def _assert_no_invalid_checks(goal: Dict[str, Any], *, ctx=None) -> None:
    """Raise ValueError on schema-invalid verification.checks ().

    SIBLING OF _assert_no_prose_drift, one layer deeper. That gate asks "does a
    goal advertising verification actually carry structured checks?"; this asks
    "are those checks EVALUABLE?" A goal can satisfy the first and fail this one
    completely -- which is the measured state of the queue: 19 of 29 structured
    checks on open world goals (66%) name a predicate type that does not exist or
    omit a field their type requires, so they can never gate anything in any world
    state. 18 of the 19 are `unknown predicate type`.

    Wired at the ADD sites for the SAME reason _assert_no_prose_drift is, and the
    reason is sharper here: those 19 invalid checks are LIVE. Calling this from
    _validate_goal would run it against the update_goal in-lock candidate too, and
    every status change on those goals -- claim, in-progress, complete -- would
    start failing validation. A filing-time gate that retroactively wedges existing
    work is worse than the drift it prevents.

    Blocks on `invalid` only. A VACUOUS check (well-formed, already satisfied at
    filing time) surfaces on stderr and is allowed through: it is a real signal but
    a weaker one, and refusing it would reject checks that merely need a later
    anchor.
    """
    import sys  # local-import convention (this module imports sys per-function)

    verdict = _check_schema_eval(
        goal,
        meta_dir=(ctx.paths.meta if ctx is not None else None),
        agent_name=((ctx.paths.agent_name or None) if ctx is not None else None),
    )
    if verdict["warning"]:
        print(f"[daemon] {verdict['warning']}", file=sys.stderr)
    if verdict["would_block"]:
        raise ValueError(verdict["message"])


def _assert_paid_probes_cached(goal: Dict[str, Any], *, ctx=None) -> None:
    """Raise ValueError on a paid or rate-limited selector gate with no result cache
    (guard-7798, g-306-572).

    SIBLING OF _assert_no_invalid_checks at the same ADD seams, for the same reason: the
    CLI validate_aspiration runs gates.paid_probe, the daemon is the live write path
    (guard-547). ADD sites only -- run from the update_goal candidate it would wedge every
    status change on a goal that already carries an uncached entry. The EDIT path asks
    gates.paid_probe.introduced instead (see update_goal). What counts as paid is the
    world's registry, so a world without one is unaffected.
    """
    import sys  # local-import convention (see _assert_no_invalid_checks)

    verdict = _paid_probe_eval(
        goal,
        meta_dir=(ctx.paths.meta if ctx is not None else None),
        agent_name=((ctx.paths.agent_name or None) if ctx is not None else None),
    )
    if verdict["warning"]:
        print(f"[daemon] {verdict['warning']}", file=sys.stderr)
    if verdict["would_block"]:
        raise ValueError(verdict["message"])


def _assert_depends_on_consistency(goal: Dict[str, Any], *, ctx=None) -> None:
    """Raise ValueError when depends_on is not backed by blocked_by ().

    THIRD SIBLING of _assert_no_prose_drift / _assert_no_invalid_checks, and the
    same orphaning story: aspirations.py::validate_goal has enforced
    goal-schemas.md ("each depends_on.goal_id MUST also appear in
    blocked_by") since the field existed, but the daemon _validate_goal subset
    omits it, and under no-python-cli-fallback the daemon IS the live write path.
    Measured 2026-08-20 over 2771 live goals: 6 non-empty depends_on carriers,
    exactly 1 conforming.

    The failure this prevents is quiet. blocked_by is the only field
    goal-selector.py reads for sequencing, so a goal carrying depends_on alone is
    offered for execution exactly as if it had no prerequisite — it LOOKS
    sequenced and is not. Two instances landed the same day (g-335-1319/20/21 and
    g-326-495/499): in the first, the scorer offered a frontend goal at rank 1
    while a partner held a live claim on the backend goal authoring the very
    route it would POST to. Both halves look correct in isolation, which is what
    makes it a divergence engine rather than a merge conflict.

    ADD SITES ONLY — see the module docstring's wiring note. Five live records
    violate this invariant today; routing it through _validate_goal would wedge
    every status change on them.
    """
    verdict = _depends_on_eval(
        goal,
        meta_dir=(ctx.paths.meta if ctx is not None else None),
        agent_name=((ctx.paths.agent_name or None) if ctx is not None else None),
    )
    if verdict["would_block"]:
        raise ValueError(verdict["message"])


def _assert_intended_agent_vocab(goal: Dict[str, Any], *, ctx=None) -> None:
    """Raise ValueError on an off-vocabulary intended_agent (selection-stack
    review 2026-08-21).

    FOURTH SIBLING of the three parity gates above, same orphaning story: the
    CLI validate_goal has checked intended_agent against the live vocabulary
    since g-282-02, the daemon _validate_goal subset omits it, and under
    no-python-cli-fallback the daemon is the live write path. Measured: 5 live
    goals carried "agent"/"reducer"/"any" — insight-trigger-sweep copied the
    board tag requires_action_by:<x> verbatim (all normalized 2026-08-21; the
    sweep now normalizes off-roster targets to "either" before filing).

    The read side tolerates off-vocab (g-115-3482 falls through to "either"),
    which is exactly why the write must refuse: the stored value misleads every
    reader, the fall-through is roster-dependent (invisible on a box whose
    roster read fails), and a typo of a real agent name silently converts a
    deliberate routing into a broadcast. Fail-open on an unresolvable or empty
    roster (rb-1028) — a fresh install must not refuse its first agent's name.

    ADD SITES ONLY — same _validate_goal blast-radius reasoning as the three
    siblings: legacy off-vocab carriers can arrive via merge from another box,
    and wedging their status changes is worse than the drift.
    """
    verdict = _intended_agent_vocab_eval(
        goal,
        meta_dir=(ctx.paths.meta if ctx is not None else None),
        agent_name=((ctx.paths.agent_name or None) if ctx is not None else None),
    )
    if verdict["would_block"]:
        raise ValueError(verdict["message"])


def _assert_capability_vocab(goal: Dict[str, Any], *, ctx=None) -> None:
    """Raise ValueError on an off-contract requires_capability token ().

    FIFTH SIBLING of the four gates above, and the most consequential failure of
    the four: the other fields MISLEAD a reader when they go off-vocabulary, this
    one makes the goal INVISIBLE to every runner in the fleet, permanently, with
    no error anywhere. KNOWN_CAPABILITIES documents itself as a cross-file
    contract and had exactly three references fleet-wide — the definition, one
    test, and a prose comment — so nothing enforced it.

    Unlike its siblings the read side does NOT fall through to a safe default:
    `goal_is_locally_executable` is a plain subset test, so an unknown token is a
    hard fence on every box rather than a value that merely reads wrong.

    ADD SITES ONLY — same _validate_goal blast-radius reasoning as the four
    siblings, and load-bearing here: the three measured live carriers
    (g-369-61, g-115-9215, g-369-404) are exactly the rows a reader must still be
    able to EDIT to unstick them.
    """
    verdict = _capability_vocab_eval(
        goal,
        meta_dir=(ctx.paths.meta if ctx is not None else None),
        agent_name=((ctx.paths.agent_name or None) if ctx is not None else None),
    )
    if verdict["would_block"]:
        raise ValueError(verdict["message"])


def _agent_queue_routing_violation(goal: Dict[str, Any], source: str,
                                   queue_owner: Optional[str]) -> Optional[str]:
    """Refusal message when a goal is filed into an agent's PRIVATE queue while
    routed AWAY from that queue's owner, else None (g-115-9234, remedy (b) of
    g-115-9193).

    Such a row is unclaimable BY CONSTRUCTION and permanently so: the routed
    agent cannot write another agent's store (the own-cloud backend raises
    NoClaimError from the PUT path, keyed on the path with no goal-level or
    routing-level condition), while the owning agent's own selector routes it
    away. The result is permanently visible, permanently rankable, permanently
    unexecutable — measured at RANK 1 for two consecutive iterations on one box.

    ROW-INTRINSIC AND ROLE-AGNOSTIC BY CONSTRUCTION. The verdict is a function of
    (source, queue owner, intended_agent) alone; nothing here reads BODY_ROLE,
    so a reducer and a worker get byte-identical behavior. That is what
    guard-2783 requires and is exactly what remedy (a) — a selector-side filter
    — could not offer, which is why it is documented-forbidden. Do not add a
    role branch to this function.

    NO OVERRIDE FLAG, deliberately: the refusal names a remedy that is already a
    legal filing (`--source world` keeps `intended_agent` intact and the world
    store is writable from every box), so an escape hatch would only preserve the
    stranded shape. The fix redirects the QUEUE and never the routing.

    Fail-open when the queue owner is unresolvable (rb-1028, never refuse on
    absent evidence) — the same conservative direction `_routes_away_from` takes
    on an unreadable roster.
    """
    if (source or "").strip() != "agent":
        return None
    if not queue_owner:
        return None
    intended = goal.get("intended_agent")
    if not _routes_away_from(intended, queue_owner):
        return None
    return (
        f"Goal {goal.get('id') or '<unassigned>'}: refusing to file into the "
        f"private queue of agent {queue_owner!r} while intended_agent is "
        f"{str(intended)!r}, which routes the goal AWAY from that agent. Such a "
        f"row is unclaimable by construction — the routed agent cannot write "
        f"another agent's store, and the owning agent's selector routes it away, "
        f"so it stays visible and rankable forever without ever being executable. "
        f"REMEDY: file with --source world instead. The world store is writable "
        f"from every box, so the routing becomes reachable, and intended_agent is "
        f"preserved exactly as given (this redirects the QUEUE, not the routing). "
        f"An agent-queue filing whose intended_agent is unset, 'either', or "
        f"{queue_owner!r} itself is unaffected."
    )


# ---------------------------------------------------------------------------
# Aspiration lookup
# ---------------------------------------------------------------------------

def _find_aspiration(items: List[Dict[str, Any]], asp_id: str) -> Optional[Tuple[int, Dict]]:
    for i, asp in enumerate(items):
        if asp.get("id") == asp_id:
            return (i, asp)
    return None


def _archived_aspiration_hint(base_dir: Path, asp_id: str) -> str:
    """Error-path-only suffix distinguishing "archived out of the live store"
    from "never existed" (guard-1555: a lookup miss that collapses those two
    cases is indistinguishable from a typo, and an id found in NEITHER store is
    an anomaly to report rather than a silent skip).

    Motivating incident (g-115-5969): the analyze-npc-behavior skill filed every
    auto-generated improvement goal into asp-226 for the life of the skill. Once
    asp-226 was archived, each call returned a bare "not found" — accurate about
    the live store, yet `aspirations-read.sh --source world --id asp-226` STILL
    resolved it from the archive with status=completed. That asymmetry cost a
    two-step misdiagnosis: the refusal reads like a bad id, not a lifecycle event.

    ONE-DIRECTIONAL BY DESIGN. A HIT is trustworthy and upgrades the message; a
    MISS returns "" and changes nothing. The local aspirations-archive.jsonl is
    S3-backed and is never pulled -- every caller reads the LIVE file and appends
    here (g-115-3541) -- so the mirror may be stale and a miss can NEVER support a
    "does not exist anywhere" claim. Fail-open: any read error returns "".
    """
    try:
        for asp in _read_jsonl(base_dir / "aspirations-archive.jsonl"):
            if asp.get("id") == asp_id:
                status = asp.get("status") or "unknown"
                return (f" -- it is ARCHIVED (status={status}) and add-goal "
                        f"resolves targets in the LIVE store only. Retarget a "
                        f"live aspiration, or re-open this one.")
    except (OSError, ValueError):
        pass
    return ""


#: An aspiration in one of these states is not a filing target, so a refusal never
#: offers it (the same set the framework's escalation resolver treats as dead).
_NON_TARGET_ASP_STATUSES = frozenset({"retired", "archived", "completed"})
_HELD_ASP_HINT_LIMIT = 10


def _held_aspiration_ids_hint(items: List[Dict[str, Any]],
                              limit: int = _HELD_ASP_HINT_LIMIT) -> str:
    """Error-path-only suffix naming the aspirations this source HOLDS ().

    A caller that names an id its world lacks (a literal copied from a document
    written for another deployment) was told only which id was missing, so it could
    not retarget without a second discovery call, and 2 of 13 such refusals on
    resident worlds were never re-filed. The refusal now carries the live ids,
    bounded to the first `limit` in file order with the total when there are more.
    Retired, archived and completed aspirations are left out: a listed id must be
    one add-goal accepts. Fail-open: an unreadable record returns "" and the
    refusal keeps its old text.
    """
    try:
        live = [str(a["id"]) for a in items
                if isinstance(a, dict) and a.get("id")
                and str(a.get("status") or "").lower() not in _NON_TARGET_ASP_STATUSES
                and not a.get("archived")]
    except Exception:
        return ""
    if not live:
        return " -- this source holds no live aspiration."
    more = f" (first {limit} of {len(live)})" if len(live) > limit else ""
    return f" -- this source holds: {', '.join(live[:limit])}{more}."


def _find_goal(items: List[Dict[str, Any]], goal_id: str) -> Optional[Tuple[int, int, Dict]]:
    """Return (asp_idx, goal_idx, asp_dict) or None.

    A same-id rehome (rehome_goal, _rehome_recurring_goals) leaves a
    `superseded` POINTER under the id in the source aspiration, and the store
    cannot drop it (guard-6913). When both copies exist the first NON-superseded
    copy wins; first-match would hand every later update / claim / release the
    pointer whenever the source precedes the target in file order (asp-115 is
    first). A lone pointer is still returned. Mirrors aspirations.py
    find_goal_in_aspirations and _sweep_write_guard._find_goal (g-353-65).
    """
    pointer = None
    for ai, asp in enumerate(items):
        for gi, goal in enumerate(asp.get("goals", [])):
            if goal.get("id") == goal_id:
                if goal.get("status") != "superseded":
                    return (ai, gi, asp)
                if pointer is None:
                    pointer = (ai, gi, asp)
    return pointer


def _deferred_outcomes_status_of(ctx, source: str, items: List[Dict[str, Any]]):
    """The lookup the re_deferred_to liveness check () is handed: a goal id -> its
    status, or None when no goal has the id. The queue being written is read as the caller
    already holds it (under its lock), then the OTHER queue (world <-> this agent's). Twin of
    aspirations.py _deferred_outcomes_status_of (guard-742/2323). It raises when it cannot read
    the other queue, which gates.deferred_outcomes turns into its fail-open sentinel."""
    def status_of(goal_id: str):
        found = _find_goal(items, goal_id)
        if found is None:
            other, _base = _resolve_paths(ctx, "agent" if source == "world" else "world")
            if other.exists():
                found = _find_goal(_read_jsonl(other), goal_id)
        if found is None:
            return None
        _ai, gi, asp = found
        return asp["goals"][gi].get("status")
    return status_of


def _recompute_progress(asp: Dict[str, Any]) -> None:
    """Derive `progress` from goals — recurring goals excluded from completion
    counts. Mirror of aspirations.py::recompute_progress.

    Mutates `asp` in place. Recurring goals run perpetually and never
    "complete", so they must not inflate the total or be counted as
    completed. They are tracked separately under `recurring_goals`.
    """
    goals = asp.get("goals", [])
    recurring_count = sum(1 for g in goals if g.get("recurring"))
    # Census-augmented (B9-deep): "non_recurring" total/completed via the shared
    # helper, which folds archived_census back in so goal eviction leaves
    # progress (and fan_out_ratio) byte-identical.
    total, completed_goals = _effective_counts(asp, include_recurring=False)
    # fan_out_ratio: growth from the creation-time seed. None when
    # initial_goal_count is absent (predates the metric — no inferred
    # backfill) or 0 (ratio from an empty seed is undefined).
    igc = asp.get("initial_goal_count")
    fan_out_ratio = (round(total / igc, 2)
                     if isinstance(igc, int) and igc > 0 else None)
    asp["progress"] = {
        "completed_goals": completed_goals,
        "total_goals": total,
        "recurring_goals": recurring_count,
        "fan_out_ratio": fan_out_ratio,
    }


def _emit_e9_skip_observation(ctx, goal_id: str, new_status: str,
                              goal: Dict[str, Any]) -> None:
    """Append a sensory_buffer observation when a goal flips to skipped/expired.
    Mirror of aspirations.py::_emit_e9_skip_observation.

    Routes the skip rationale through the standard encoding pipeline
    (consolidation Step 2 / state-update Phase 8). Fire-and-forget,
    fail-open: any error logs to stderr but never blocks the status-change
    return path. See encoding-triggers.md E9.

    Daemon-specific: MIND_AGENT is passed via env (the daemon process is
    multi-tenant; wm.py reads _paths.AGENT_DIR which derives from
    MIND_AGENT). The subprocess uses sys.executable + wm.py directly per
    the legacy comment — bash wrappers break Windows paths.
    """
    import os
    import subprocess
    import sys

    title = goal.get("title", "")
    desc = goal.get("description", "")
    # Mirrors core/scripts/aspirations.py::_emit_e9_skip_observation — see the
    # long rationale there. Short form: `skip_reason` is a field NO writer sets
    # (measured 2026-08-16, key structurally absent from every goal record), so
    # this chain fell through to the fallback on 100% of skips while
    # `outcome_note` held the actual rationale. outcome_note outranks
    # defer_reason because on a skipped goal the defer is a stale leftover and
    # the note is the skip decision. KEEP THE TWO COPIES IN SYNC.
    # `str(...)` + `.strip()` fix three cases a fresh-eyes probe found in the
    # bare `(x or "")[:300]` form, all introduced by the subscript: a dict
    # raised `KeyError: slice(None, 300, None)` from OUTSIDE the try below (so
    # this fail-open hook failed CLOSED, 500-ing an already-committed write), a
    # list leaked into the f-string as "Reason: ['a', 'b']", and a
    # whitespace-only note is truthy so it short-circuited past defer_reason
    # into "Reason:    .". Keep `outcome_note` INSIDE this chain — the two-copy
    # sync pin asserts on the chain's own text. See the CLI copy for detail.
    skip_reason = (goal.get("skip_reason")
                   or str(goal.get("outcome_note") or "").strip()[:300]
                   or goal.get("defer_reason")
                   or "no reason given")
    # Skip trivial / mechanical goals — no encoding value.
    if len(desc) < 40 and len(title) < 30:
        return
    observation = (
        f"Goal {new_status}: {title}. Reason: {skip_reason}. "
        f"Description: {desc[:400]}"
    )
    payload = {
        "source_goal": goal_id,
        "observation": observation,
        "encoding_score": 0.0,
        "scores": {
            "novelty": 0.3,
            "outcome_impact": 0.2,
            "surprise": 0.4,
            "goal_relevance": 0.5,
            "repetition_strength": 0.1,
        },
        "target_article": None,
        "replay_priority": "routine_observations",
    }
    # wm.py is part of the framework — it always lives at PROJECT_ROOT/core/
    # scripts/wm.py relative to this daemon module (mind_api/src/endpoints/
    # aspirations_write.py → parents[3] is PROJECT_ROOT). Using __file__ rather
    # than ctx.paths.project_root keeps the script lookup stable across:
    #   - production (daemon process is in the project, ctx.project_root
    #     equals daemon-module project — both work)
    #   - tests (fixture's tmp project_root has no core/scripts/wm.py, so
    #     using ctx.paths.project_root would point at a non-existent file)
    wm_script = Path(__file__).resolve().parents[3] / "core" / "scripts" / "wm.py"
    sub_env = os.environ.copy()
    # Route by the CALLER, the way wm_write._wm_path does (, guard-2480).
    # The daemon's own environment belongs to whichever session spawned it: an
    # inherited BODY_WM_PATH sends every caller's observation into that one
    # Body's fork, and a daemon spawned with no fork sends it into the
    # agent-wide mirror, which then leaves its sync baseline and goes
    # three-way. wm.py honors BODY_WM_PATH first, so drop the daemon's and set
    # the caller's fork only when that fork file exists.
    sub_env.pop("BODY_WM_PATH", None)
    _wm_file = ctx.paths.wm_path(_request_sid(ctx))
    if _wm_file != ctx.paths.state_dir / "working-memory.yaml":
        sub_env["BODY_WM_PATH"] = str(_wm_file)
    # MIND_AGENT drives wm.py's _paths.AGENT_NAME resolver.
    sub_env["MIND_AGENT"] = ctx.paths.agent_name
    # MIND_AGENT_DIR is the test-override hatch in _paths.py. In
    # production this is a no-op (AGENT_DIR falls back to PROJECT_ROOT /
    # AGENT_NAME, which equals ctx.paths.agent anyway). In tests, the
    # fixture's tmp agent dir IS ctx.paths.agent — passing it explicitly
    # decouples wm.py's path resolution from its own __file__-based
    # PROJECT_ROOT detection (which would point at the real repo).
    sub_env["MIND_AGENT_DIR"] = str(ctx.paths.agent)
    try:
        subprocess.run(
            [sys.executable, str(wm_script), "append", "sensory_buffer"],
            input=json.dumps(payload),
            capture_output=True, timeout=10,
            encoding="utf-8", errors="replace",
            env=sub_env,
        )
    except Exception as e:
        # Fail-open: never block status change on encoding-hook failure.
        print(f"[daemon update-goal] WARN: E9 skip-encoding failed: {e}",
              file=sys.stderr)


def _clear_stale_blockers_inline(items: List[Dict[str, Any]],
                                 resolved_goal_ids: set,
                                 repo: Optional[Path] = None,
                                 archived: Optional[List[Dict[str, Any]]] = None,
                                 warnings: Optional[List[str]] = None
                                 ) -> None:
    """Remove `blocked_by` references to resolved goals across ALL aspirations.
    Mirror of aspirations.py::_clear_stale_blockers (called from terminal-
    status transitions in cmd_update_goal).

    THE DELIVERY GATE (g-306-442; ported to this twin by g-378-18223). A blocker
    whose registered `commit_sha` is DEFINITIVELY not reachable from origin/main
    keeps its `blocked_by` entry on every dependent, exactly as the CLI twin has
    held it since g-306-442. This daemon path is the one every real close takes,
    and it carried no gate at all: the CLI twin's tests were green while a
    worker-closed goal released its dependents on status alone (guard-547,
    guard-2323: a fix wired into one door is inert on the other). The gate is
    ON only when `repo` names the checkout to probe; the archive sweeps and
    complete-by call without it and release on status, as they always did. Each
    hold is appended to `warnings` (the wrapper re-emits them) and printed to
    stderr. The predicate is core/scripts/_delivery_gate.py's, fail-open on every
    doubt, and it asks WITHOUT fetching: this runs inside the goal store's write
    lock and the prober's fetch can run for minutes (the read-time sweep re-probes
    with a fetch, so a hold on stale local refs is temporary).

    When a goal hits a terminal status, every other goal that listed it in
    `blocked_by` must drop the reference — otherwise dependent goals stay
    blocked long after the actual blocker resolved. Also nulls
    `blocked_since` when the cleanup leaves `blocked_by` empty.

    Tolerates legacy string-shaped `blocked_by` (auto-wrapped to a list
    for the filter, then written back as a list — same shape promotion the
    legacy CLI does).

    STAMPS (g-115-15406). The cascade does not move a dependent's last_modified, so each
    dependent whose blocked_by or blocked_since it changes carries a per-field stamp in
    amended_fields, written in the same mutation: the goal merge orders those two fields
    by it (_goal_field_stamp), and the CLI twin does the same (guard-742).

    THE DELIVERY GATE (g-306-442), as in the CLI twin: a resolved blocker whose
    recorded commit_sha is DEFINITIVELY not reachable from origin/main keeps its
    blocked_by entry. It probes the git repo at `repo`; every endpoint passes
    ctx.paths.project_root. With no `repo` the gate is off. Fails open: any
    error, no sha or an inconclusive probe releases as before.

    `archived`: aspirations that just LEFT `items` (complete, complete_intent,
    retire, archive_sweep pop them before calling). Their goals are the resolved
    blockers, so the gate must see their commit_sha; they join the lookup only,
    and nothing in them is cleaned. Without them the gate found no sha and
    released the dependent (research desk review of g-306-442, 2026-12-11).
    """
    dg = None
    if repo is not None:
        try:
            import _delivery_gate as dg
        except Exception:
            dg = None
    lookup = {}
    if dg is not None:
        for asp in list(archived or []) + list(items):
            for g in asp.get("goals", []) or []:
                gid = g.get("id")
                if gid:
                    lookup[gid] = g
    # One moment for every stamp this call writes.
    now = datetime.now().isoformat(timespec="seconds")
    for asp in items:
        for goal in asp.get("goals", []):
            bb = goal.get("blocked_by", [])
            if isinstance(bb, str):
                bb = [bb]
            if bb:
                held = []
                if dg is not None:
                    resolved_here = [b for b in bb if b in resolved_goal_ids]
                    if resolved_here:
                        try:
                            held, why = dg.held_blocker_ids(
                                lookup, resolved_here, repo=str(repo), do_fetch=False)
                        except Exception:
                            held, why = [], {}
                        for bid, detail in (why or {}).items():
                            line = (f"[aspirations] delivery-hold: {goal.get('id')} keeps "
                                    f"blocked_by {bid} — {detail}")
                            print(line, file=sys.stderr)
                            if warnings is not None:
                                warnings.append(line)
                cleaned = [b for b in bb if b not in resolved_goal_ids or b in held]
                if len(cleaned) != len(bb):
                    _stamp_before = _goal_field_stamp.snapshot(goal)
                    goal["blocked_by"] = cleaned
                    if not cleaned:
                        goal["blocked_since"] = None
                        # : emptying blocked_by must also RESTORE the
                        # status the field's emptiness was supposed to release.
                        # Clearing the reference without it manufactures the
                        # reason-less-blocked state — status="blocked" with
                        # blocked_by=[], blocked_since=None, no blocker_ref —
                        # which is invisible to the selector and to every sweep
                        # keyed on blocked_by. This path fires on EVERY terminal
                        # transition, so it is the one that actually runs on most
                        # closes; dependent-unblock.py Step 1b had the restore and
                        # runs only when verify Phase 5 calls it (a gate is only as
                        # broad as its entry points).
                        #
                        # Same guard triple as dependent-unblock.py Step 1b, and
                        # each is a goal that must NOT be flipped:
                        #   1. blocked_by now empty — enforced by this branch.
                        #   2. status == "blocked" — never touch completed /
                        #      skipped / in-progress / expired; only `blocked` is
                        #      ours to undo.
                        #   3. no blocker_ref — a structured blocker is a SEPARATE
                        #      suppression axis owned by CREATE_BLOCKER and its
                        #      re-probe sweep. blocked_by going empty says nothing
                        #      about whether THAT blocker cleared.
                        # `defer_reason` is deliberately NOT a condition: defer and
                        # status are orthogonal axes, and gating on it would
                        # re-strand exactly the goals that carry both.
                        if (goal.get("status") == "blocked"
                                and not goal.get("blocker_ref")):
                            goal["status"] = "pending"
                    _goal_field_stamp.stamp_changes(goal, _stamp_before, now)
                    # : a released dependent must be VISIBLE —
                    # MIRROR of the release notice in
                    # core/scripts/aspirations.py::_clear_stale_blockers
                    # (guard-547/guard-2323: port the twin in the same
                    # change). The strip above makes a goal selectable
                    # silently, so a hold that stood for an approval lifted
                    # with no signal to the closer. Print one line per
                    # released dependent (id, status, intended_agent, and
                    # whether any block edge remains). What is released is
                    # unchanged; only the notice is new.
                    for _rid in [b for b in bb if b in resolved_goal_ids]:
                        _remain = ("blocked_by remaining: "
                                   + ", ".join(cleaned)) if cleaned else "no edges remain"
                        print(f"[daemon] released: {goal.get('id')} "
                              f"(status {goal.get('status')}, "
                              f"intended_agent {goal.get('intended_agent') or 'unspecified'}) "
                              f"was blocked by {_rid} — {_remain}",
                              file=sys.stderr)


def _find_existing_unblock_for(items: List[Dict[str, Any]],
                               original_goal_id: str,
                               verb: Optional[str],
                               agent_dir: Optional[Path]
                               ) -> Optional[Dict[str, Any]]:
    """Find an existing pending/in-progress Unblock that already covers
    `original_goal_id`. Mirror of aspirations.py::_find_existing_unblock_for.

    Three OR-ed matching strategies (g-257-04):
      (a) origin_signal == 'unblock:{original_goal_id}' — exact framework match,
          and the one place new Unblocks carry the key (goal-titles.md rule 3)
      (b) title matches 'Unblock:.*for {original_goal_id}\\b' — legacy: titles
          filed before 2026-12-11 carried the goal id
      (c) description references both `verb` AND `original_goal_id` within
          80 chars of each other (proximity match) — only when verb provided

    Cross-queue scan: scans the in-memory `items` (the current source —
    typically world) AND the agent queue at `agent_dir/aspirations.jsonl`.
    Fails open on unreadable agent file: skip cross-queue, treat as "no
    existing match" so a missing or corrupt file does not block a legitimate
    Unblock filing.
    """
    from _goal_fields import with_text_fields
    expected_origin = f"unblock:{original_goal_id}"
    title_re = re.compile(
        r"Unblock:.*\bfor\s+" + re.escape(original_goal_id) + r"\b",
        re.IGNORECASE,
    )

    def _scan(asp_iter, source_label):
        for asp in asp_iter:
            asp_id = asp.get("id", "")
            for g in asp.get("goals", []):
                if g.get("status") not in _UNBLOCK_ACTIVE_STATUSES:
                    continue
                g = with_text_fields(g, "unblock-search")
                if g.get("origin_signal") == expected_origin:
                    return {**g, "_aspiration_id": asp_id,
                            "_source": source_label,
                            "_match_strategy": "origin_signal"}
                # Title regex only for goals with no key: a keyed goal's
                # title can quote another goal's title.
                if (_unblock_target(g) is None
                        and title_re.search(g.get("title", "") or "")):
                    return {**g, "_aspiration_id": asp_id,
                            "_source": source_label,
                            "_match_strategy": "title_regex"}
                if verb:
                    desc = (g.get("description", "") or "").lower()
                    verb_lo = verb.lower()
                    gid_lo = original_goal_id.lower()
                    v_idx = desc.find(verb_lo)
                    g_idx = desc.find(gid_lo)
                    if (v_idx >= 0 and g_idx >= 0
                            and abs(v_idx - g_idx) <= 80):
                        return {**g, "_aspiration_id": asp_id,
                                "_source": source_label,
                                "_match_strategy": "description_proximity"}
        return None

    hit = _scan(items, "world")
    if hit is not None:
        return hit

    if agent_dir is not None:
        agent_live = agent_dir / "aspirations.jsonl"
        if agent_live.exists():
            try:
                agent_items = _read_jsonl(agent_live)
                hit = _scan(agent_items, "agent")
                if hit is not None:
                    return hit
            except Exception:
                # Fail-open: unreadable agent file must not block defer-gate.
                pass
    return None


def _route_new_goal(ctx, goal: Dict[str, Any], source: str) -> None:
    """Route a goal minted OUTSIDE _run_add_goal_pipeline exactly as that
    pipeline routes one: the intake decision (Phase C.2, gates.intake_route)
    and the goal_source default (Phase C.5). Every site that appends a NEW
    goal directly calls this before it validates and appends, so no write
    path files a goal the routing check never saw (owner directive
    2026-10-28). Sites that MOVE or RESTORE an existing record do not call
    it: that record keeps the status it already had.
    test_intake_route_gate.py classifies every goal-append site."""
    # P7, as in Phase C.5: the stamp comes FIRST, because intake routing reads it.
    _apply_owner_provenance(goal, _request_session_mode(ctx),
                            cite_check=_owner_cite_check(ctx, source),
                            user_context=_owner_user_context(ctx, source))
    _intake_route_apply(goal, config=_intake_route_config(ctx.paths.project_root,
                                                          getattr(ctx.paths, "world", None)),
                        source=source,
                        agent_name=getattr(ctx.paths, "agent_name", None))
    _apply_goal_source_default(goal)


def _other_queue_live(ctx, source: str) -> Optional[Path]:
    """The aspirations.jsonl of the queue that is NOT `source` (world <-> agent),
    or None when this context has no such store."""
    other = "world" if source == "agent" else "agent"
    if getattr(ctx.paths, other, None) is None:
        return None
    return _resolve_paths(ctx, other)[0]


def _count_resolved_unblocks_inline(items: List[Dict[str, Any]],
                                    original_goal_id: str,
                                    other_live: Optional[Path]) -> int:
    """Count RESOLVED Unblocks for original_goal_id ( breaker signal).
    Mirror of aspirations.py::_count_resolved_unblocks_for, with one fix: it reads
    `items` (the current source) and `other_live`, the queue that is NOT the
    current source, so an agent-source write never counts its own queue twice.
    Matches origin_signal only. Fails open: an unreadable other queue counts 0."""
    expected_origin = f"unblock:{original_goal_id}"

    def _count(asp_iter) -> int:
        return sum(1 for asp in asp_iter for g in asp.get("goals", [])
                   if g.get("origin_signal") == expected_origin
                   and g.get("status") in _UNBLOCK_RESOLVED_STATUSES)

    total = _count(items)
    if other_live is not None and other_live.exists():
        try:
            total += _count(_read_jsonl(other_live))
        except Exception:
            pass  # fail-open: no false escalation on an unreadable queue
    return total


def _escalate_standing_blocker_inline(items: List[Dict[str, Any]],
                                      original_goal_id: str,
                                      resolved_count: int) -> Optional[str]:
    """Promote a churning parent to a tracked standing blocker ().
    Mirror of aspirations.py::_escalate_standing_blocker. Only adds tracking:
    the caller still files the Unblock (guard-487). Idempotent on an existing
    blocker_ref. Returns the external_id on a fresh escalation, else None."""
    found = _find_goal(items, original_goal_id)
    if found is None:
        return None
    parent = found[2]["goals"][found[1]]
    if parent.get("blocker_ref"):
        return None
    from gates.blocker_ref import validate as _validate_blocker_ref
    external_id = f"standing-unblock-churn:{original_goal_id}"
    ok, ref = _validate_blocker_ref({"type": "infrastructure",
                                     "external_id": external_id})
    if not ok:
        return None
    parent["blocker_ref"] = ref
    parent["defer_reason"] = (
        f"Circuit breaker: standing blocker after {resolved_count} resolved "
        f"same-parent Unblocks — escalated to tracked blocker "
        f"({external_id}); churn root-fix g-115-2772"
    )
    parent["defer_reason_set_at"] = datetime.now().isoformat(timespec="seconds")
    return external_id


def _file_unblock_inline(items: List[Dict[str, Any]],
                         original_goal_id: str,
                         gate_result: Dict[str, Any],
                         original_asp: Optional[Dict[str, Any]],
                         agent_dir: Optional[Path],
                         *,
                         route,
                         other_live: Optional[Path] = None
                         ) -> Tuple[Optional[str], str, Optional[str]]:
    """Atomically file an Unblock goal into the caller's `items` list.
    Mirror of aspirations.py::_file_unblock_under_existing_lock, including its
    circuit breaker (g-115-2772). `other_live` is the queue that is not the
    current source, read for the breaker's resolved-Unblock count.

    Returns (filed_goal_id, status_message, routing_strategy):
      - filed_goal_id is None when no goal was added (existing Unblock
        found by dedup, no target aspiration available, validation error).
      - status_message describes the outcome for logging / response body.
      - routing_strategy is one of {asp-001-current-source,
        original-parent-asp, first-active-asp} or None when no filing.

    Three-strategy target-aspiration fallback (rb-655) — first match wins:
      (a) asp-001 in current source
      (b) original goal's parent aspiration (when (a) fails)
      (c) first active aspiration (last-resort defensive fallback)

    Skips origin-signal-gate / goal-duplication-gate by design: the Unblock's
    origin_signal "unblock:<id>" is structurally valid by construction, and
    the cross-queue dedup scan above replaces the duplication check.
    """
    routing_strategy = None
    target = _find_aspiration(items, "asp-001")
    if target is not None:
        routing_strategy = "asp-001-current-source"
    elif original_asp is not None:
        original_asp_id = original_asp.get("id")
        if original_asp_id:
            target = _find_aspiration(items, original_asp_id)
            if target is not None:
                routing_strategy = "original-parent-asp"
    if target is None:
        for idx, asp in enumerate(items):
            if asp.get("status") == "active":
                target = (idx, asp)
                routing_strategy = "first-active-asp"
                break
    if target is None:
        return None, (
            "add-goal failed: no target aspiration available "
            "(asp-001 missing in current source, original_asp not "
            "provided or not found, no active aspirations in items)"
        ), None

    target_idx, target_asp = target
    target_asp_id = target_asp.get("id")

    # Extract verb from gate_result.unblock_title for proximity dedup.
    # The gate suggests "Unblock: <action>", with no goal id (gates.capability).
    verb_for_dedup = None
    title_str = gate_result.get("unblock_title") or ""
    if title_str.startswith("Unblock:"):
        rest = title_str[len("Unblock:"):].strip()
        if rest:
            verb_for_dedup = rest

    existing = _find_existing_unblock_for(items, original_goal_id,
                                          verb=verb_for_dedup,
                                          agent_dir=agent_dir)
    if existing is not None:
        existing_id = existing.get("id")
        existing_asp = existing.get("_aspiration_id")
        existing_src = existing.get("_source")
        match_strategy = existing.get("_match_strategy")
        return None, (f"existing Unblock {existing_id} pending in "
                      f"{existing_asp} ({existing_src} queue, "
                      f"strategy={match_strategy}) — idempotent skip"), None

    # Circuit breaker (): no ACTIVE Unblock, and >= N have RESOLVED, so
    # the block is standing. Escalate the parent to a tracked blocker; the
    # Unblock is STILL filed below (never suppress; guard-487).
    resolved_unblocks = _count_resolved_unblocks_inline(items, original_goal_id, other_live)
    if resolved_unblocks >= _UNBLOCK_CIRCUIT_BREAKER_THRESHOLD:
        _escalate_standing_blocker_inline(items, original_goal_id, resolved_unblocks)

    # The title names the blocked goal by its title, never its id: the id is the
    # origin_signal below, the key the dedup and the parent sweep read.
    _found = _find_goal(items, original_goal_id)
    _blocked = _found[2]["goals"][_found[1]] if _found else {}
    unblock_title = _unblock_goal_title(gate_result.get("unblock_title"),
                                        _blocked.get("title"))
    unblock_description = gate_result.get("unblock_description") or (
        "Defer-gate refused defer_reason — capability-routing matched an "
        f"agent-provisionable action. See capability-gate output for "
        f"{original_goal_id}."
    )

    # Allocate next g-NNN-NN under target_asp via the shared allocator (it
    # counts evicted ids toward max+1 —  tombstone awareness).
    new_goal_id = _allocate_goal_id(target_asp)

    unblock_goal = {
        "id": new_goal_id,
        "title": unblock_title,
        "description": unblock_description,
        "type": "idea",
        "category": "framework-maintenance",
        "priority": "HIGH",
        "participants": ["agent"],
        "status": "pending",
        "blocked_by": [],
        "origin_signal": f"unblock:{original_goal_id}",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        # alloc_nonce () — see add_goal() for the full rationale.
        # This lane MUST mint its own: it appends directly and never passes
        # through add_goal()'s setdefault, and it is the lane that produced 2
        # of the 3 observed same-goal splits.
        "alloc_nonce": uuid.uuid4().hex,
        "tags": ["unblock", "defer-gate-routed", "framework-maintenance"],
        "verification": {"outcomes": [], "checks": [], "preconditions": []},
    }
    route(unblock_goal)

    try:
        _validate_goal(unblock_goal)
    except ValueError as exc:
        return None, f"add-goal failed: validation error: {exc}", None

    target_asp.setdefault("goals", []).append(unblock_goal)
    _recompute_progress(target_asp)
    return (new_goal_id,
            f"Filed Unblock goal {new_goal_id} in {target_asp_id}",
            routing_strategy)


def _gate_log_layer_d(ctx, *, filed_id: str, original_goal_id: str,
                      matched_capability: Dict[str, Any],
                      routing_strategy: Optional[str]) -> None:
    """Emit Layer-D telemetry. Mirror of aspirations.py cmd_update_goal's
    _gate_log call. Daemon variant passes ctx.paths.meta + agent_name
    explicitly so the firing record lands in the CALLING agent's
    gate-firings.jsonl (the module-level _gate_log.META_DIR is frozen at
    daemon startup to whichever agent's local-paths.conf was first found —
    wrong for multi-agent requests).

    target_aspiration is derived from filed_id (parents the goal-id's
    middle three digits, e.g. g-001-NN → asp-001) — matches the
    extraction in cmd_update_goal.
    """
    target_asp = "asp-" + filed_id.split("-")[1]
    _gate_log.log(
        "capability-gate-layer-d",
        "block",
        trigger_matched=str(matched_capability.get("matched_keyword") or ""),
        payload=original_goal_id,
        extra={
            "filed_unblock_id": filed_id,
            "original_goal_id": original_goal_id,
            "matched_capability": matched_capability,
            "target_aspiration": target_asp,
            "routing_strategy": routing_strategy,
            "source": "daemon",
        },
        meta_dir=ctx.paths.meta,
        agent_name=ctx.paths.agent_name or None,
    )


def _log_gate_verdict(ctx, gate_id: str, verdict: Optional[Dict[str, Any]], goal_id: str,
                      text: Any = None, fault: Optional[BaseException] = None,
                      triggered: bool = False) -> None:
    """One gate-firings row for a defer-family gate's decision (). Never raises.

    `verdict` is what the gate's evaluate() returned, None when the layer's own try failed
    (`fault` is then the exception). The label comes from what the gate DID, not from the
    layer that called it (rb-5595): a refusal is block, or override when the caller sent
    X-Mind-Force-Defer; a failure of the gate's own is fail_open; input it declined to judge
    (empty text, a malformed goal id, no goal record to read the claim state from) is
    declined_bad_input; a trigger it matched and allowed (an advisory, a claimed goal under the
    holder lane, or a verdict the caller flags `triggered` because it only asks the gate about
    a trigger it already matched) is pass; anything else is noop. The gates stay pure: they do
    not log."""
    try:
        v = verdict if isinstance(verdict, dict) else {}
        skip = str(v.get("skip_reason") or "")
        forced = _header_override(ctx, "X-Mind-Force-Defer")
        gate_error = None
        if verdict is None or "failed internally" in skip:
            decision = "fail_open"
            gate_error = type(fault).__name__ if fault is not None else (skip or "no verdict")
        elif v.get("refuse"):
            decision = "override" if forced else "block"
        elif skip.startswith("defer does not carry"):
            decision = "noop"
        elif skip.startswith("goal has a live claimant"):
            decision = "pass"
        elif skip and not skip.startswith("no goal record supplied; lane 2"):
            decision = "declined_bad_input"
        else:
            decision = "pass" if (v.get("advisories") or triggered) else "noop"
        first = ((v.get("artifacts") or [{}])[0].get("token")
                 or (v.get("bindings") or [{}])[0].get("ref")
                 or (v.get("phrases") or [None])[0]
                 or (v.get("waits") or v.get("named") or [None])[0])
        _gate_log.log(
            gate_id, decision,
            caller="daemon:update_goal",
            trigger_matched=first,
            payload=text if text is not None else goal_id,
            override_reason=forced if decision == "override" else None,
            gate_error=gate_error,
            extra={"goal_id": goal_id, "skip_reason": skip or None,
                   "advisories": len(v.get("advisories") or [])},
            meta_dir=ctx.paths.meta,
            agent_name=ctx.paths.agent_name or None,
        )
    except Exception:
        pass


def _log_defer_date_extraction(ctx, goal_id: str, defer_reason_text: str,
                               extraction: Dict[str, Any]) -> None:
    """Append a defer-date extraction record to
    `world/defer-date-extractions.jsonl`. Mirror of
    aspirations.py::_log_defer_date_extraction.

    Audit trail for the daemon-path narrative→deferred_until auto-pair.
    Without this call the audit goes silent whenever the daemon writes the
    cascade (which is the hot path now). Convention requires it — see
    `core/config/conventions/goal-schemas.md` "Auto-pairing" section.

    Fail-silent: any write error logs to stderr but never blocks the defer
    write. Same contract as the legacy CLI's logger.
    """
    import sys
    from _fileops import locked_append_jsonl
    if ctx.paths.world is None:
        return
    log_path = ctx.paths.world / "defer-date-extractions.jsonl"
    try:
        record = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "agent": ctx.paths.agent_name or "unknown",
            "goal_id": goal_id,
            "defer_reason": str(defer_reason_text)[:200],
            "extracted_deferred_until": extraction.get("deferred_until"),
            "pattern": extraction.get("pattern"),
            "match_text": extraction.get("match_text"),
        }
        locked_append_jsonl(str(log_path), record)
    except Exception as e:
        print(f"[daemon defer-date-extractor] WARN: log append failed: {e}",
              file=sys.stderr)


def _credential_enum_guard(ctx, goal_id: str, raw_ref: Any,
                           context_text: str):
    """Door-B credential-enumeration gate (). Returns a 400 Response
    to refuse, or None to allow.

    `raw_ref` MUST be the un-normalized header payload: `blocker_ref.validate()`
    rebuilds a 5-key envelope and drops `credential_source_enumeration`, so
    passing its output here would refuse every credentials-required blocker.

    Runs the SAME predicate as blocker-create-gate check #5 — the whole point of
    the shared module is that the two doors cannot drift apart. Non-credentials
    blocker types pass through untouched, so every other write is unchanged.

    Escape hatch: `X-Mind-Override-Blocker-Gate: <justification>` bypasses and
    appends to `world/blocker-gate-overrides.jsonl`, matching the CLI's
    `--override-blocker-gate` and the Door-A ledger.
    """
    # Local import — every endpoint in this package does the same; a
    # module-level `from ..server import Response` would close an import cycle
    # at load time. Omitting it raised NameError on the first LIVE refusal while
    # 64 structural/predicate tests stayed green: none executed this function's
    # runtime path. test_daemon_guard_executes_and_refuses now does.
    from ..server import Response

    result = _check_credential_enum(raw_ref)
    if result.get("passed"):
        return None

    override = _header_override(ctx, "X-Mind-Override-Blocker-Gate")
    if override:
        _log_unstructured_override(
            ctx.paths.world,
            goal_id=goal_id,
            defer_reason_text=context_text,
            justification=override,
            agent_name=ctx.paths.agent_name,
            source="daemon:update_goal:credential-enumeration-override",
            which_checks_bypassed=["credential_enumeration"],
        )
        return None

    return Response.json({
        "error": "credential_enumeration_failed",
        # Names the gate that FIRED (Door B). The shared-predicate lineage with
        # blocker-create-gate check #5 is stated in "message" — putting Door A's
        # name here would misroute anyone pivoting on this field.
        "gate": "credential-enumeration-gate",
        "reason": result.get("reason"),
        "message": _credential_enum_refusal(
            goal_id, result.get("reason", ""),
            flag_hint=("pass header X-Mind-Override-Blocker-Gate: "
                       "'<justification>' (audited)"),
        ),
    }, status=400)


# The width at and above which a sequence crossing is worth announcing. Below
# it, crossings are routine (every aspiration passes 2->3 and 3->4 digits) and a
# warning would be pure noise. At 5+ it is the real frontier: asp-115 crossed
# 4->5 at  and the NEXT crossing (5->6) is the first one that can
# break a bounded sibling living OUTSIDE this tree.
_SEQ_WIDTH_WARN_AT = 5


def _warn_on_seq_width_growth(asp_id: str, max_seq: int, new_seq: int) -> None:
    """Emit a degraded-band signal when a goal-id sequence GAINS A DIGIT.

    F-002 of g-115-10003, and the half that decides whether there is a fourth
    outage. Under an open-ended ``\\d+`` this allocator has no ceiling of its
    own, so a "headroom to the limit" check has nothing to measure. What is
    still worth watching is the GROWTH CURVE: the remaining hazard is a bounded
    SIBLING somewhere this tree does not reach — world/scripts (not git-carried,
    read ``\\d{1,5}`` as of 2026-09-15), a downstream seed, a peer deployment
    not yet widened. A width crossing is the earliest moment any of those can
    break, and it is precisely the signal both prior outages lacked: g-115-999
    (2026-05-19) and g-115-9999 (2026-09-15) each arrived with NO degraded band,
    so the first symptom was a fleet-wide filing refusal.

    Warns on the CROSSING only, never on every mint at a width, so asp-115 --
    already past 10,000 -- stays silent until g-115-100000.

    Stderr only, and never raises: a mint must not fail because a warning could
    not be written (guard-1562 -- stopping a healthy path on a plumbing fault is
    worse than the disease).
    """
    try:
        old_w, new_w = len(str(max_seq)), len(str(new_seq))
        if new_w > old_w and new_w >= _SEQ_WIDTH_WARN_AT:
            print(
                f"[goal-id-width] {asp_id}: sequence crossed into {new_w} digits "
                f"(previous max {max_seq}, minting {new_seq}). Goal-id SEQUENCE "
                f"regexes must be open-ended \\d+ (guard-1161). Re-run "
                f"core/scripts/tests/test_goal_id_five_digit_seq.py and sweep for "
                f"bounded siblings outside the framework tree (world/scripts, "
                f"downstream seeds, peer deployments).",
                file=sys.stderr,
            )
    except Exception:  # noqa: BLE001 - a warning must never break allocation
        pass


def _allocate_goal_id(asp: Dict[str, Any]) -> str:
    """Allocate next g-NNN-NN id for the aspiration. Mirrors aspirations.py's
    max-seq-plus-one logic; uses two-digit zero-padding (NN). Evicted ids count
    toward max+1 (g-115-2430): re-minting an evicted seq would collide with the
    merge-layer resurrection tombstone, which drops any goal carrying an
    evicted id."""
    asp_id = asp["id"]
    if not _ASP_ID_RE.match(asp_id):
        raise ValueError(f"Invalid aspiration ID format: {asp_id}")
    asp_num = asp_id[len("asp-"):]
    max_seq = 0
    live_ids = [g.get("id", "") for g in asp.get("goals", [])]
    for gid in live_ids + _all_evicted_ids(asp):
        m = goal_id_patterns.MINT_SEQ_RE.match(gid)  # OPEN-ENDED, and load-bearing (guard-2414):
        # a capped capture on a LONGER id does not fail, it reads the leading digits as a
        # smaller number — `(\d{2,5})` on  returns 10000, so max+1 re-mints a
        # live id onto the shared store. Must never be narrower than _GOAL_ID_RE.
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    _warn_on_seq_width_growth(asp_id, max_seq, max_seq + 1)
    return f"g-{asp_num}-{max_seq + 1:02d}"


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------

def _resolve_paths(ctx, source: str) -> Tuple[Path, Path]:
    """Return (live_path, base_dir) for the requested source.

    INVARIANT: the live_path must equal `aspirations.py:_resolve_paths`'s
    live_path for the same (source, agent). jsonl_cache keys on the Path
    object — divergent construction here vs there silently desyncs the
    invalidate (write) from the get (read), reverting us to the
    eventual-consistency window this PR closed.
    """
    if source == "agent":
        base = ctx.paths.agent
    else:
        base = ctx.paths.world
    return (base / "aspirations.jsonl", base)


def _sibling_aspiration_stores(ctx, source: str) -> List[Path]:
    """Every OTHER aspiration store (live + archive) that shares this deployment's
    ``asp-NNN`` id space with the store ``source`` names.

    The world file and each agent's file are one id space — goal ids, claims and the
    selector key on the number alone — so an auto-minted id must clear all of them.
    ``source == "agent"`` → the world pair; ``source == "world"`` → every agent dir's pair
    (via ``agents_root``, never a project-root glob — g-115-1405). Missing files are
    simply absent from the list; the caller reads each with ``_read_jsonl``.
    """
    stores: List[Path] = []
    if source == "agent":
        bases = [ctx.paths.world]
    else:
        try:
            root = ctx.paths.agents_root
            bases = sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
        except OSError:
            bases = []
    for base in bases:
        for name in ("aspirations.jsonl", "aspirations-archive.jsonl"):
            candidate = base / name
            if candidate.is_file():
                stores.append(candidate)
    return stores


def _agent_name(ctx) -> str:
    """Read X-Mind-Agent. Required for write paths — history and changelog
    record which agent made the change."""
    return (ctx.headers.get("x-mind-agent") or "").strip() or "system"


_CLOSE_PATHS = ("worker", "reducer", "session")


def _stamp_closed_via(ctx, goal: Dict[str, Any]) -> None:
    """closed_via: which path performed this close (), from the
    client's close-path.sh through X-Mind-Close-Path. Call only on a write that
    closes. A close whose path is unknown clears an older value (null, not key
    removal, which a cross-box merge would undo) instead of keeping it."""
    via = (ctx.headers.get("x-mind-close-path") or "").strip()
    via = via if via in _CLOSE_PATHS else None
    if via or goal.get("closed_via"):
        goal["closed_via"] = via


def _require_explicit_agent(ctx, source: str) -> Optional["Response"]:  # type: ignore[name-defined]
    """Refuse agent-scoped goal writes when X-Mind-Agent is missing/empty.

    Mirrors store.py:_require_agent_header (g-115-957). When source == "agent",
    the live queue path is ctx.paths.agent, resolved centrally in server.py
    from the X-Mind-Agent header. An empty header makes AgentPathResolver
    fall back to _first_available_agent() (alphabetically-first agent with a
    local-paths.conf — typically "alpha"), so a write meant for the caller's
    OWN agent queue silently targets alpha's queue, while _agent_name() falls
    back to "system" for attribution — the exact mismatch bravo hit on
    2026-05-25 (nearly set alpha's completed g-001-240 -> pending). World-source
    writes target the shared world queue and are agent-agnostic, so they are
    NOT gated here. Read endpoints with no agent context never call this.
    FW-2 (7-agent feedback distillation). See store.py precedent + g-115-957.
    """
    from ..server import Response
    if source != "agent":
        return None
    agent = (ctx.headers.get("x-mind-agent") or "").strip()
    if not agent:
        return Response.error(
            400, "missing_agent_header",
            "X-Mind-Agent header required for agent-scoped goal writes "
            "(source=agent). Caller environment likely has MIND_AGENT "
            "empty/unset — the wrapper omits the header, and the daemon must "
            "not silently fall back to the alphabetically-first agent (would "
            "target the wrong agent's queue; FW-2 / g-115-957). Set "
            "MIND_AGENT explicitly before invoking the wrapper.",
        )
    return None


def _parse_body_json(body: bytes) -> Any:
    if not body:
        raise ValueError("empty body")
    return json.loads(body.decode("utf-8"))


# ---------------------------------------------------------------------------
# Gate runners
# ---------------------------------------------------------------------------
#
# Each runner returns either None (gate passed; continue) or a Response that
# the handler must return verbatim. Override values come from headers so the
# JSON body stays the same shape callers already use.
#
# The gates are PURE — same evaluate() functions invoked from the CLI
# wrappers. Daemon-vs-CLI equivalence tests in core/tests/gates/ guarantee
# identical block/pass decisions for identical inputs. Do NOT re-implement
# any gate logic here — that's what PR 7a was for.

def _header_override(ctx, header_name: str) -> Optional[str]:
    """Read an override justification from a request header. Empty → None.

    The gates treat empty-string justifications as no-override. Returning
    None lets us pass through the explicit-default semantics of evaluate().
    """
    val = (ctx.headers.get(header_name.lower()) or "").strip()
    return val or None


def _request_session_mode(ctx) -> Optional[str]:
    """The binding mode of the calling session (x-mind-sid) when that session is bound
    to the calling agent (x-mind-agent), else None (P7). The header, never
    ctx.paths.agent_name, which falls back to the first agent when the header is absent."""
    return _session_binding.binding_mode(_request_sid(ctx), ctx.paths.project_root,
                                         agent=_header_override(ctx, "x-mind-agent"))


def _request_session_dir(ctx):
    """The directory of the calling session when it is bound to the calling agent, else
    None (P7): where its owner-prompt log lives (_owner_prompt)."""
    return _session_binding.session_dir(_request_sid(ctx), ctx.paths.project_root,
                                        agent=_header_override(ctx, "x-mind-agent"))


def _owner_cite_check(ctx, source: str, asp_id: Optional[str] = None):
    """The cite check owner_ask_provenance runs for this request (P7): a (proves, why)
    pair. A goal or booking cite binds to the store the goal is filed into and to its
    aspiration (asp_id, else the one the goal's id names); a prompt cite to the log of the
    calling session (x-mind-sid) when that session is bound to the calling agent."""
    if source not in ("world", "agent"):
        # A helper cannot answer 400 as a handler does, so it fails closed: _resolve_paths has no error arm and
        # would read this value as the WORLD queue, binding a cite to a store its goal is not filed into. The
        # check it returns proves nothing ().
        refusal = f"invalid_source: source must be 'world' or 'agent', got '{source}'"
        return lambda goal: (False, refusal)
    store = _resolve_paths(ctx, source)[1]

    def check(goal):
        return _owner_cite.check(goal, project_root=ctx.paths.project_root,
                                 store_dir=store, asp_id=asp_id,
                                 session_dir=_request_session_dir(ctx))
    return check


def _owner_user_context(ctx, source: str) -> bool:
    """The owner's own context for this filing, read as intake routing reads it (P7)."""
    from gates.origin_signal import world_user_context  # noqa: PLC0415
    return world_user_context(source, getattr(ctx.paths, "agent_name", None))


def _owner_proof(ctx):
    """What proves an agent's promoted_by owner on this request (P5,
    gates.candidate_transition.promote_check): the owner's interactive session, or a
    cite naming a goal the owner filed whose title or description names the promoted
    goal (_owner_cite.names_goal)."""
    def proof(goal, cites) -> bool:
        if (_request_session_mode(ctx) or "") in _OWNER_INTERACTIVE_MODES:
            return True
        return _owner_cite.names_goal(goal.get("id"), cites, world_dir=ctx.paths.world,
                                      agents_root=getattr(ctx.paths, "agents_root", None))
    return proof


def _request_sid(ctx) -> Optional[str]:
    """The calling session's id, from the `x-mind-sid` header rt_call sends; None if absent.

    What this module hands the override ledger as `session_id`. Never the
    daemon's own MIND_SID, which belongs to whichever session spawned it
    (guard-2480; `_completed_by_sid` below carries the measured case). Gate
    firings need no argument: the dispatcher names the session for them.
    """
    return _header_override(ctx, "x-mind-sid")


def _is_forge_goal(goal: Dict[str, Any]) -> bool:
    """True when a goal will invoke /forge-skill — by explicit skill, the
    canonical 'Forge skill:' title prefix, or the 'idea:forge-ready-' origin
    signal the evolve/spark forge-check filing sites stamp. See g-115-2514."""
    if (goal.get("skill") or "") == "/forge-skill":
        return True
    if str(goal.get("title") or "").startswith("Forge skill:"):
        return True
    if str(goal.get("origin_signal") or "").startswith("idea:forge-ready-"):
        return True
    return False


def _ensure_forge_curriculum_precondition(goal: Dict[str, Any]) -> bool:
    """Guarantee a /forge-skill goal carries the pc-curriculum-forge structured
    precondition, attaching the canonical form if absent. Returns True on mutate.

    Why (g-115-2514): forging requires the EXECUTING agent be past the curriculum
    Growth gate (allow_forge_skill). The four forge-filing sites (aspirations-evolve
    Step 9, aspirations-spark Phase 6.5, respond, reflect-on-outcome) route a forge
    goal to a domain-owner intended_agent but historically curriculum-checked only
    the FILING agent, never the TARGET (g-315-383 routed to echo at cur-01). The
    canonical guard is this precondition: goal-selector.py evaluates structured
    preconditions via predicate.command_succeeds, whose subprocess inherits the
    SELECTING agent's MIND_AGENT — so the check runs against the ACTUAL executor
    and a routed forge goal is filtered from a below-Growth target's candidates
    until it can forge. Guaranteeing the precondition here makes the target-agent
    check structural (script-enforced across all filing sites) instead of relying
    on each LLM filing site to add it. Non-refusing (the forge signal is preserved)
    and strictly more correct than a filing-time curriculum snapshot, which would
    go stale as curriculum stages advance between filing and execution."""
    verification = goal.get("verification")
    if not isinstance(verification, dict):
        verification = {}
        goal["verification"] = verification
    pcs = verification.get("preconditions")
    if not isinstance(pcs, list):
        pcs = []
        verification["preconditions"] = pcs
    for p in pcs:
        if isinstance(p, dict) and (
            p.get("id") == "pc-curriculum-forge"
            or "allow_forge_skill" in str(p.get("command") or "")
        ):
            return False  # already gated — respect a caller-supplied precondition
    pcs.append({
        "id": "pc-curriculum-forge",
        "type": "command_succeeds",
        "command": "bash core/scripts/curriculum-contract-check.sh --action allow_forge_skill",
        "timeout_seconds": 30,
        "description": (
            "Curriculum contract permits forge_skill for the EXECUTING agent "
            "(exit 0 = permitted; unlocks at Growth). Auto-attached by the "
            "forge-curriculum gate (g-115-2514) so a forge goal routed to a "
            "below-Growth agent is filtered from that agent's selection "
            "candidates until it can forge."
        ),
    })
    return True


def _goal_title_check(ctx, title: Any, *, source: str, site: str,
                      goal_id: Optional[str] = None,
                      exclude_id: Optional[str] = None,
                      origin_signal: Any = None,
                      override: Optional[str] = None,
                      extra_siblings: Tuple[str, ...] = ()) -> Dict[str, Any]:
    """The goal-title standard (core/config/conventions/goal-titles.md) on one title.

    Called once per title write: add-goal, each seed goal of a new aspiration,
    and update-goal with field=title. Rule 6 (look-alike) compares the title with
    the OPEN goals of the store being written (the shared cache, read only) plus
    `extra_siblings`; an update passes exclude_id so a goal never matches itself.
    Never raises: the gate fails open on its own errors and this wrapper on the
    rest, so a broken check never blocks a goal write.
    """
    try:
        if source in ("world", "agent"):
            items = _jsonl_cache().get(_resolve_paths(ctx, source)[0])
        else:
            # _resolve_paths has no error arm and would read this value as the WORLD
            # queue (). The handlers answer 400 before this runs; here the
            # store is not read, so rule 6 compares only extra_siblings.
            print(f"[daemon {site}] WARN: invalid_source {source!r}: goal-title check "
                  f"skips the open-goal comparison", file=sys.stderr)
            items = []
        siblings = _goal_title_open_siblings(items, exclude_id=exclude_id)
        siblings.extend(t for t in extra_siblings if isinstance(t, str))
        return _goal_title_eval(
            title, sibling_titles=siblings,
            config=_goal_title_config(ctx.paths.project_root),
            override=override, site=site, source=source,
            origin_signal=origin_signal, goal_id=goal_id, meta_dir=ctx.paths.meta)
    except Exception as exc:  # noqa: BLE001 - an advisory must never break a durable write
        print(f"[daemon {site}] WARN: goal-title check raised, write proceeds "
              f"unchecked: {type(exc).__name__}: {exc}", file=sys.stderr)
        return {"decision": "fail_open", "refuse": False, "message": None}


def _goal_title_refusal(result: Dict[str, Any],
                        blocked_goal: Optional[str] = None) -> "Response":  # type: ignore[name-defined]
    """The 400 for a title that breaks a rule listed in refuse_rules."""
    from ..server import Response
    body: Dict[str, Any] = {
        "error": "goal_title_blocked",
        "gate": "goal-title",
        "gate_output": {
            "would_block": True,
            "refusing_rules": result.get("refusing_rules") or [],
            "findings": result.get("findings") or [],
            "suggestion": result.get("suggestion"),
            "message": result.get("message"),
        },
    }
    if blocked_goal is not None:
        body["blocked_goal"] = blocked_goal
    return Response.json(body, status=400)


def _run_born_defer_gates(ctx, goal: Dict[str, Any], source: str
                          ) -> Tuple[Optional["Response"], Optional[Dict[str, Any]]]:  # type: ignore[name-defined]
    """Run the update-path defer layer set on a goal FILED with a defer_reason
    already set (g-378-19523).

    The add path used to run none of them: defer_reason is an allowed field, so
    a goal could be born deferred and skip every defer refusal the update path
    enforces — the born-defer backdoor guard-330 names for the update path, in
    its add-path form. This runs the SAME layers in the SAME order with the
    SAME override (X-Mind-Force-Defer) and the SAME verdict log rows:
    routing-target (Layer 0), self-artifact (0b), self-budget (0c),
    self-holder (0d), unread-goal-wait (0i), then — for NARRATIVE defers only,
    via gates.defer_classifier — the capability gate (Layer 1) and the
    blocker_ref requirement (Layer 2). Structured prefixes
    (precondition_unmet:, blocked_on_dependency, Circuit breaker:,
    human_blocked:, member_paused:) bypass Layers 1-2 exactly as on update, so
    a born precondition_unmet time gate of the g-363-400 shape is accepted.

    Layer-D auto-Unblock filing is NOT mirrored here: at add the goal does not
    exist yet, so there is no record to file an Unblock against; the refusal
    body still carries the gate output and the suggested Unblock fields.

    Fail-open per layer, same as the update path: a gate that cannot run must
    not block the filing. Returns (400 Response or None, cap_block_for_layer_d
    or None — the latter is always None on this path; kept for symmetry).
    """
    from ..server import Response

    value = goal.get("defer_reason")
    if value in (None, ""):
        return None, None

    goal_id = goal.get("id") or "<unassigned>"
    # The goal is not stored yet, so the goal-record reads the 0b/0d/0i layers
    # do (claim state, own notes, stored preconditions) come back empty; every
    # one of those gates takes goal_record=None and degrades to no-op there,
    # exactly as on the update path when the cache read fails.
    goal_record = None
    force = _header_override(ctx, "X-Mind-Force-Defer")

    # Layer 0: routing-target validation () — trigger on the FIELD.
    # Local aliases are _born_*-suffixed on purpose: the update path's structural
    # pins (test_defer_self_artifact/budget/holder) locate their own lane with
    # src.find() on the import strings, and this helper sits EARLIER in the file,
    # so a shared alias would make those finds resolve to the add path.
    _rt_error = None
    try:
        from gates.defer_routing_target import evaluate as _born_routing_eval
        _rt = _born_routing_eval(goal_id, value, world_dir=ctx.paths.world)
    except Exception as _exc:
        _rt = None  # fail OPEN — a gate that cannot run must not block
        _rt_error = _exc
    try:
        from gates.defer_routing_target import log_decision as _born_routing_log
        _born_routing_log(goal_id, _rt, override=force, error=_rt_error,
                          caller="aspirations_write.py:add_goal",
                          meta_dir=getattr(ctx.paths, "meta", None),
                          agent_name=getattr(ctx.paths, "agent_name", None) or None)
    except Exception:
        pass  # telemetry must never break a write
    if _rt and _rt.get("refuse") and not force:
        return Response.json({
            "error": "defer_routing_target_invalid",
            "gate": "defer-routing-target",
            "gate_output": _rt,
        }, status=400), None

    # Layer 0b: self-artifact ().
    try:
        from gates.defer_self_artifact import evaluate as _born_self_eval
        _sa = _born_self_eval(goal_id, value, goal_record=goal_record)
    except Exception as _sa_exc:
        _sa = None  # fail OPEN
        _log_gate_verdict(ctx, "defer-self-artifact", None, goal_id, value, _sa_exc)
    else:
        _log_gate_verdict(ctx, "defer-self-artifact", _sa, goal_id, value)
    if _sa and _sa.get("refuse") and not force:
        return Response.json({
            "error": "defer_self_artifact",
            "gate": "defer-self-artifact",
            "gate_output": _sa,
        }, status=400), None

    # Layer 0c: self-budget ().
    try:
        from gates.defer_self_budget import evaluate as _born_budget_eval
        _sb = _born_budget_eval(goal_id, value, goal_record=goal_record)
    except Exception:
        _sb = None  # fail OPEN
    if _sb and _sb.get("refuse") and not force:
        return Response.json({
            "error": "defer_self_budget",
            "gate": "defer-self-budget",
            "gate_output": _sb,
        }, status=400), None

    # Layer 0d: self-holder ().
    try:
        from gates.defer_self_holder import evaluate as _born_holder_eval
        _shout = _born_holder_eval(goal_id, value, goal_record=goal_record)
    except Exception as _sh_exc:
        _shout = None  # fail OPEN
        _log_gate_verdict(ctx, "defer-self-holder", None, goal_id, value, _sh_exc)
    else:
        _log_gate_verdict(ctx, "defer-self-holder", _shout, goal_id, value)
    if _shout and _shout.get("refuse") and not force:
        return Response.json({
            "error": "defer_self_holder",
            "gate": "defer-self-holder",
            "gate_output": _shout,
        }, status=400), None

    # Layer 0i: unread goal wait ().
    try:
        from gates.defer_unread_goal_wait import evaluate as _born_unread_eval

        def _uw_status(gid):
            from gates.defer_names_goal import goal_index_for
            idx = goal_index_for(ctx.paths.world, ctx.paths.agents_root)
            return (idx.get(gid) or {}).get("status")

        _uw = _born_unread_eval(goal_id, value, goal_record=goal_record,
                                status_of=_uw_status)
    except Exception as _uw_exc:
        _uw = None  # fail OPEN
        _log_gate_verdict(ctx, "defer-unread-goal-wait", None, goal_id, value, _uw_exc)
    else:
        _log_gate_verdict(ctx, "defer-unread-goal-wait", _uw, goal_id, value,
                          triggered=bool(_uw.get("named")))
    if _uw and _uw.get("refuse") and not force:
        return Response.json({
            "error": "defer_unread_goal_wait",
            "gate": "defer-unread-goal-wait",
            "gate_output": _uw,
        }, status=400), None

    # Layers 1-2: NARRATIVE defers only (structured prefixes bypass, same
    # predicate as the update path). ORDER IS LOAD-BEARING: Layer 1 before
    # Layer 2; X-Mind-Force-Defer bypasses ONLY Layer 1, not Layer 2.
    if _is_narrative_defer("defer_reason", value):
        # Layer 1: capability gate.
        cap_result = _capability_eval(
            str(value),
            intended_participants="user",
            override_agent_match=force,
            for_goal_id=goal_id,
            suggest_unblock=True,
            agent_name=ctx.paths.agent_name,
            world_dir=ctx.paths.world,
            caller_context="defer",
        )
        if cap_result.get("would_block"):
            # No Layer-D filing at add (the goal does not exist yet); the
            # refusal carries the suggestion instead.
            return Response.json({
                "error": "capability_blocked",
                "gate": "capability-gate",
                "gate_output": cap_result,
            }, status=400), None

        # Layer 2: blocker_ref requirement.
        ref_header = _header_override(ctx, "X-Mind-Blocker-Ref")
        force_unstructured = _header_override(
            ctx, "X-Mind-Force-Unstructured-Defer")
        if ref_header:
            ok, parsed = _validate_blocker_ref(ref_header)
            if not ok:
                return Response.json({
                    "error": "blocker_ref_invalid",
                    "gate": "blocker-ref-gate",
                    "reason": parsed,
                }, status=400), None
            # Door B credential-enumeration check () — same as the
            # update path: reads the RAW header, NOT `parsed` (validate() drops
            # credential_source_enumeration from its rebuilt envelope).
            cred_err = _credential_enum_guard(ctx, goal_id, ref_header, str(value))
            if cred_err is not None:
                return cred_err, None
            # Persist the validated ref on the goal so the in-lock cascade's
            # blocker_ref shape check sees a dict, not the raw header.
            goal["blocker_ref"] = parsed
        elif force_unstructured:
            _log_unstructured_override(
                ctx.paths.world,
                goal_id=goal_id,
                defer_reason_text=str(value),
                justification=force_unstructured,
                agent_name=ctx.paths.agent_name,
                source="daemon:add_goal:unstructured-defer",
            )
        else:
            return Response.json({
                "error": "blocker_ref_required",
                "gate": "blocker-ref-gate",
                "reason": (
                    f"defer_reason on a goal filed at add requires a structured "
                    f"blocker_ref. Pass X-Mind-Blocker-Ref with a JSON payload, "
                    f"use a structured defer prefix "
                    f"({' / '.join(_STRUCTURED_DEFER_PREFIXES)}), or pass "
                    f"X-Mind-Force-Unstructured-Defer for an audited override "
                    f"(disqualifies the goal from quiescence). "
                    f"(g-378-19523)"
                ),
            }, status=400), None

    return None, None


def _run_add_goal_pipeline(ctx, goal: Dict[str, Any], source: str,
                           asp_id: Optional[str] = None
                           ) -> Tuple[Optional["Response"], List[str], Optional[Tuple[str, List[str]]]]:  # type: ignore[name-defined]
    """Run the full add-goal pipeline: advisories → mutators → blockers.

    Mutates `goal` in place for category/work_class/intended_agent stamps
    and origin-signal auto-derive.

    Returns (Response if blocked else None, warning messages, bulk_audit).
    bulk_audit is (justification, slots_filled) when X-Mind-Override-All
    fanned into at least one unset per-gate slot, else None — the caller
    audits it to override-bypass-ledger.jsonl AFTER the write lands (as
    add(ctx) does).
    """
    from ..server import Response
    warnings: List[str] = []

    # Bulk override fan-out (mirrors _override_helpers.apply_override_all and
    # the add(ctx) sibling endpoint). Legacy cmd_add_goal fanned --override-all
    # into exactly these four slots; per-gate headers ALWAYS win — bulk only
    # fills slots the caller left unset. _header_override normalizes empty →
    # None, so `is None` and `or` agree (no empty-string ambiguity here,
    # unlike argparse's apply_override_all).
    bulk_override = _header_override(ctx, "X-Mind-Override-All")
    raw_sig = _header_override(ctx, "X-Mind-Override-Signal")
    raw_dup = _header_override(ctx, "X-Mind-Override-Duplication")
    raw_ni = _header_override(ctx, "X-Mind-Override-No-Investigate")
    raw_off = _header_override(ctx, "X-Mind-Override-Offload")
    raw_dl = _header_override(ctx, "X-Mind-Override-Deadline")
    raw_title = _header_override(ctx, "X-Mind-Override-Title")
    bulk_slots_filled: List[str] = []
    if bulk_override:
        if raw_sig is None:
            bulk_slots_filled.append("override_signal")
        if raw_dup is None:
            bulk_slots_filled.append("override_duplication")
        if raw_ni is None:
            bulk_slots_filled.append("override_no_investigate")
        if raw_off is None:
            bulk_slots_filled.append("override_offload")
        if raw_dl is None:
            bulk_slots_filled.append("override_deadline")
        if raw_title is None:
            bulk_slots_filled.append("override_title")
    eff_sig = raw_sig or bulk_override
    eff_dup = raw_dup or bulk_override
    eff_ni = raw_ni or bulk_override
    eff_off = raw_off or bulk_override
    eff_dl = raw_dl or bulk_override
    eff_title = raw_title or bulk_override
    bulk_audit: Optional[Tuple[str, List[str]]] = (
        (bulk_override, bulk_slots_filled)
        if (bulk_override and bulk_slots_filled) else None
    )

    # === Phase A: advisories (warn-only) ===

    # 1. user_leg_scope advisory
    uls_result = _user_leg_scope_eval(
        goal_id=goal.get("id") or "<unassigned>",
        participants=goal.get("participants"),
        user_leg_scope=goal.get("user_leg_scope"),
    )
    if uls_result["warned"]:
        warnings.append(uls_result["message"])

    # 2. description-length advisory (+ telemetry to META_DIR)
    dl_result = _desc_len_eval(
        goal, source=source, meta_dir=ctx.paths.meta,
    )
    if dl_result["warned"]:
        warnings.append(dl_result["message"])

    # 2b. approval-reference advisory (+ telemetry to META_DIR) — .
    # Warns on the fabricated-approval shape (rb-4517/rb-4513/guard-1328): a
    # high-blast-radius goal that asserts prior approval but carries no
    # verifiable reference. WARN-only — telemetry validates detector precision
    # before any promotion to a hard block (description_length.py precedent).
    ar_result = _approval_ref_eval(
        goal, source=source, meta_dir=ctx.paths.meta,
    )
    if ar_result["warned"]:
        warnings.append(ar_result["message"])

    # 2c. absent-verification-outcomes advisory — . A goal filed with
    # no verification.outcomes can only ever be ASSERTED complete: Phase-5
    # verify, the learning gate and pre-completion review all read the
    # structured field, so with none present they degrade to narrative and the
    # executor writes the acceptance criteria at close time, when they are
    # least impartial. WARN-only and deliberately so — fast-capture paths
    # (from-followup, watchdog probes) file thin goals on purpose, and blocking
    # capture to enforce rigor loses more than it gains.
    #
    # Goals whose description ADVERTISES criteria are suppressed inside the
    # gate and left to the prose-verification blocker below, so one defect is
    # never reported twice (see gates/verification_outcomes.py).
    vo_result = _verification_outcomes_eval(goal)
    if vo_result["warned"]:
        warnings.append(vo_result["message"])

    # 2d. proving-lane-without-serves-outcome advisory — . The
    # selector's prove_weight lift keys on LANE MEMBERSHIP, so a goal filed
    # into an OPEN outcome's proven_by lane with no serves_outcome rides the
    # proof's lift without serving it. WARN-only: the goal is still filed, and
    # the selector is untouched (changing live ranking of a mandated lane is
    # the lane owner's call). Fail-open on an absent/unreadable ledger.
    pls_result = _proving_lane_serves_eval(
        goal, asp_id=asp_id, world_dir=ctx.paths.world, source=source,
        caller="add_goal",
        agent_name=(ctx.paths.agent_name or None) if ctx is not None else None,
        meta_dir=(ctx.paths.meta if ctx is not None else None),
    )
    if pls_result["warned"]:
        warnings.append(pls_result["message"])

    # 2e. independent-read exclusion advisory (). A read goal whose
    # text excludes an agent ("not alpha", "a non-alpha read") but carries no
    # not_by is open to that agent: the claim gate refuses only on not_by, and
    # text never refuses because a phrase can be conditional ("a non-alpha read
    # where the diff is risk class"). WARN-only. not_by [] says "nobody is
    # excluded" and silences it. Fail-open, like every advisory here.
    try:
        if _ir_not_by_list(goal) is None and _ir_is_read_goal(goal):
            _ir_hits = _ir_text_exclusions(goal, sorted(_valid_intended_agents()))
            if _ir_hits:
                _ir_names = [a for a, _ in _ir_hits]
                warnings.append(
                    f"independent-read-gate: this read's text excludes "
                    f"{', '.join(_ir_names)} (\"...{_ir_hits[0][1]}...\") but it "
                    f"has no not_by, so nothing stops an excluded agent from "
                    f"claiming it. If the exclusion always applies, set not_by "
                    f"{json.dumps(_ir_names)}; if it is conditional, set not_by [] "
                    f"(g-378-18924).")
    except Exception as _ir_adv_err:
        print(f"[daemon add-goal] WARN: independent-read advisory raised: "
              f"{type(_ir_adv_err).__name__}: {_ir_adv_err}", file=sys.stderr)

    # === Phase B: mutators (run BEFORE blockers that read these fields) ===

    # 3. category — a goal filed without one says so, and the filer is told. A fuzzy
    # match against the tree nodes used to fill it in: measured 2026-12-17 on 616
    # records, it named the label their author had chosen in 0 to 1% of cases, and the
    # wrong label then keyed routing, the lane pin and retrieval ().
    if not goal.get("category"):
        goal["category"] = "uncategorized"
        warnings.append(
            "category: none was given, so the goal is stored as 'uncategorized'. If a "
            "label fits: aspirations-update-goal.sh <goal-id> category <label>")

    # 4. work_class resolver — only when caller didn't pick one. Pure
    # in-process call; no I/O beyond _work_class's own lru_cache.
    if not goal.get("work_class"):
        goal["work_class"] = _resolve_work_class(goal.get("category"))

    # === Phase C: blocker — origin-signal (run first; failing fast saves
    # the duplication gate's network calls) ===
    sig_payload = {
        "title": goal.get("title", ""),
        "description": goal.get("description", ""),
        "origin_signal": goal.get("origin_signal"),
        "source": source,
    }
    sig_result = _origin_signal_eval(
        sig_payload,
        override_signal=eff_sig,
        agent_name=ctx.paths.agent_name,
        world_dir=ctx.paths.world,
    )
    if sig_result.get("would_block"):
        return Response.json({
            "error": "origin_signal_blocked",
            "gate": "origin-signal-gate",
            "gate_output": sig_result,
        }, status=400), warnings, None
    # Layer-D auto-derive (): patch goal.origin_signal so the
    # stored signal matches what the gate accepted.
    if sig_result.get("auto_derived") and sig_result.get("origin_signal"):
        goal["origin_signal"] = sig_result["origin_signal"]

    # P7 (2026-11-30; enforced 2026-12-01): stamp what this path saw behind an owner
    # label (the calling session's binding mode, the owner's own context, an
    # owner_cites that proves the ask on this store and aspiration, or nothing:
    # _goal_source.apply_owner_provenance), BEFORE Phase C.2, which parks a `none`
    # filing as a candidate.
    _apply_owner_provenance(goal, _request_session_mode(ctx),
                            cite_check=_owner_cite_check(ctx, source, asp_id),
                            user_context=_owner_user_context(ctx, source))

    # === Phase C.2: intake routing (; goal-intake-management.md §3) ===
    # After the origin-signal gate, so a Layer-D auto-derived signal is the one
    # routed. Only a "candidate" verdict changes the goal, and with
    # candidate_tier.enabled false (the shipped default) nothing changes at all.
    _intake_route_apply(goal, config=_intake_route_config(ctx.paths.project_root,
                                                          ctx.paths.world),
                        source=source, agent_name=ctx.paths.agent_name)

    # === Phase C.5: goal-source default (, applied 2026-05-19) ===
    # The asp-creation pipeline in add() calls _apply_goal_source_default
    # for every goal; the add-goal hot path here did NOT, so
    # goals filed via /v1/aspirations/add-goal landed with goal_source=null
    # until a subsequent backfill run. Wire the same SSOT helper here so
    # both paths produce the same metadata. In-process pure helper, no I/O.
    _apply_goal_source_default(goal)

    # === Phase D: capability-route mutator (sets intended_agent) ===
    # Skipped when caller explicitly set intended_agent — caller's choice
    # wins; gate never overrides.
    if not goal.get("intended_agent"):
        route_to = _header_override(ctx, "X-Mind-Route-To")
        handoff_to = goal.get("handoff_to")
        if (not route_to) and _recurring_routes_to_either(goal):
            # RECURRING GOALS DEFAULT TO "either" (, measured
            # 2026-09-02). A recurring goal is a CADENCE obligation, not a piece
            # of owned work: what matters is that it fires on time, not who
            # fires it. Single-agent routing converts the owner's queue depth
            # into the goal's cadence, and when that owner is busy the goal is
            # unreachable by anyone —  stopped for 144h and 
            # for 9h exactly this way, both sitting at 1097/1180 on bravo's
            # ranking with recurring_urgency already at the urgency_max clamp
            # while every peer was excluded by block_reason=routed_to_agent.
            #
            # This branch fires ONLY where the classifier would otherwise guess.
            # It is deliberately placed ABOVE the handoff_to branch but BELOW
            # every caller-explicit signal, because those three are not the same
            # kind of thing: `route_to` (the X-Mind-Route-To header) and a
            # pre-set `intended_agent` are the caller SAYING where this goes,
            # while `handoff_to` on a recurring goal is a hand-off of THIS
            # firing, not a permanent cadence owner — treating it as routing is
            # what re-creates the defect one filing later. A caller that really
            # does want a permanent owner sets intended_agent, which never
            # reaches this block at all.
            goal["intended_agent"] = "either"
            warnings.append(
                "recurring-route-default: intended_agent set to 'either' "
                "(g-115-8700) — a recurring goal routed to one agent starves "
                "when that agent is merely busy. Set intended_agent explicitly, "
                "or declare requires_capability, to pin an owner.")
        elif (not route_to) and isinstance(handoff_to, str) \
                and handoff_to in _valid_intended_agents():
            # An explicit handoff_to is ALSO the caller's routing choice
            # (): without this, the title-verb classifier can stamp a
            # THIRD agent and the selector's intended_agent filter then hides
            # the goal from the very agent the handoff named — handoff_bonus
            # unreachable (observed: "Apply:" slices with handoff_to=zeta
            # stamped intended_agent=alpha, invisible to zeta across 3
            # consecutive selector runs). The X-Mind-Route-To header remains
            # the stronger per-call override when present.
            goal["intended_agent"] = handoff_to
        else:
            def _lane_veto(agent):
                # : the claim gate's own question, asked at filing
                # time, so a category route never stamps an owner whose standing
                # lane rule forbids this goal. Fail open and loud (guard-1977);
                # the try also wraps the argument evaluation (guard-3001).
                try:
                    return bool(_lane_pin_eval(
                        agent, goal,
                        world_dir=getattr(ctx.paths, "world", None),
                        meta_dir=getattr(ctx.paths, "meta", None),
                        caller="aspirations-add-goal",
                    ).get("would_block"))
                except Exception as _lv_err:
                    print(f"[daemon add-goal] WARN: lane-rule veto raised, "
                          f"keeping the category route for {agent}: "
                          f"{type(_lv_err).__name__}: {_lv_err}", file=sys.stderr)
                    return False

            route_result = _cap_route_eval(
                goal.get("title", "") or "",
                category=goal.get("category", "") or "",
                description=goal.get("description", "") or "",
                route_to=route_to,
                lane_veto=_lane_veto,
            )
            ia = route_result.get("intended_agent")
            # : routing never hands a goal to an agent its own not_by
            # refuses, since nobody could then claim it. A router pick falls
            # back to 'either'; an explicit X-Mind-Route-To is the caller's
            # choice and is left for Phase D.7 to refuse.
            if ia and ia != route_to and ia in (_ir_not_by_list(goal) or ()):
                warnings.append(
                    f"independent-read-gate: routing chose '{ia}', which this "
                    f"goal's not_by excludes, so intended_agent is 'either' "
                    f"(g-378-18924).")
                ia = "either"
            if ia in _valid_intended_agents():
                goal["intended_agent"] = ia

    # === Phase D.5: forge-curriculum precondition guarantee () ===
    # A /forge-skill goal is executable only by an agent past the curriculum
    # Growth gate. Guarantee the pc-curriculum-forge precondition so the
    # goal-selector's per-executor check (predicate.command_succeeds inherits the
    # selecting agent's MIND_AGENT) gates the TARGET agent — closing the
    # filing-site gap where only the FILING agent's curriculum was checked
    # ( was routed to echo at cur-01, which cannot forge). Pure
    # in-process mutation; no I/O. Non-refusing — preserves the forge signal.
    if _is_forge_goal(goal):
        if _ensure_forge_curriculum_precondition(goal):
            warnings.append(
                "forge-curriculum-gate: attached pc-curriculum-forge precondition "
                "(g-115-2514) — this forge goal is selectable only by an agent whose "
                "curriculum permits allow_forge_skill (Growth+)."
            )

    # === Phase D.6: agent-queue routing blocker () ===
    # Refuse a --source agent filing whose intended_agent routes AWAY from the
    # queue owner: that row is unclaimable by construction and stays rankable
    # forever. See _agent_queue_routing_violation for the full rationale.
    #
    # ORDER IS LOAD-BEARING — this MUST stay after Phase D, which is the
    # capability-route MUTATOR that SETS intended_agent. Placed before Phase D
    # it would read the pre-mutation value and miss every goal whose routing the
    # router assigns, which is the majority of them. That is guard-4238's
    # adjacent trap (the first gate to return hides every gate behind it) in its
    # other form: a gate placed before the mutator it depends on reads a field
    # that does not exist yet and silently passes.
    aqr_message = _agent_queue_routing_violation(goal, source, ctx.paths.agent_name)
    if aqr_message:
        return Response.json({
            "error": "agent_queue_routing_blocked",
            "gate": "agent-queue-routing-gate",
            "gate_output": {
                "would_block": True,
                "source": source,
                "queue_owner": ctx.paths.agent_name,
                "intended_agent": goal.get("intended_agent"),
                "message": aqr_message,
            },
        }, status=400), warnings, None

    # === Phase D.7: not_by refusal () ===
    # not_by names the agents an independent read must NOT come from, and the
    # claim gate refuses them. Refuse a malformed value, and one that leaves no
    # agent able to claim the goal: its intended_agent is in it, or every
    # active agent is. After Phase D for Phase D.6's reason: it reads
    # intended_agent, which the router may have just set.
    nb_problem = _ir_not_by_problem(
        goal.get("not_by"),
        intended_agent=goal.get("intended_agent"),
        active_agents=_valid_intended_agents(),
    )
    if nb_problem:
        return Response.json({
            "error": "not_by_invalid",
            "gate": "independent-read-gate",
            "detail": nb_problem,
        }, status=400), warnings, None

    # === Phase E: goal-duplication blocker ===
    dup_result = _goal_duplication_eval(
        goal,
        override_duplication=eff_dup,
        agent_name=ctx.paths.agent_name,
        world_dir=ctx.paths.world,
        project_root=ctx.paths.project_root,
    )
    if dup_result.get("would_block"):
        return Response.json({
            "error": "goal_duplication_blocked",
            "gate": "goal-duplication-gate",
            "gate_output": dup_result,
        }, status=400), warnings, None

    # === Phase E.5: operator-offload blocker — only when recurring ===
    # Layer-B backstop for gh-005 (meta/aspiration-generation-strategy.yaml):
    # a recurring goal must carry an `offload_decision` explaining why the
    # work stays on the LLM loop instead of becoming an operator job.
    # Pure no-op for non-recurring goals. user-directed 2026-07-13 (mc-066).
    off_result = _operator_offload_eval(
        goal,
        override_offload=eff_off,
        meta_dir=ctx.paths.meta,
        agent_name=ctx.paths.agent_name,
        world_dir=ctx.paths.world,
    )
    if off_result.get("would_block"):
        return Response.json({
            "error": "operator_offload_blocked",
            "gate": "operator-offload-gate",
            "gate_output": off_result,
        }, status=400), warnings, None

    # === Phase G: scaffolded-exploration blocker (Apply: + product cat) ===
    scaff_result = _scaff_eval(
        goal,
        override_no_investigate=eff_ni,
    )
    if scaff_result.get("would_block"):
        return Response.json({
            "error": "scaffolded_exploration_blocked",
            "gate": "scaffolded-exploration-gate",
            "gate_output": scaff_result,
        }, status=400), warnings, None

    # === Phase H: deadline-date blocker () ===
    # User directive 2026-09-04: "you get an error if you add something
    # without a date." A record whose TEXT promises a deadline but whose
    # FIELDS carry none is invisible to every deadline alarm — the alarm can
    # only see what the write recorded, so filing time is the only place this
    # is fixable. ADD-path only, never the update path (guard-2475: a
    # whole-record rule added after the fact wedges every pre-existing record
    # out of all future writes). Measured on the live corpus at 0.87% of
    # goals; fail-open on its own errors (guard-142).
    dl_result = _deadline_date_eval(
        goal,
        override_deadline=eff_dl,
        agent_name=ctx.paths.agent_name,
        world_dir=ctx.paths.world,
    )
    if dl_result.get("would_block"):
        return Response.json({
            "error": "deadline_date_blocked",
            "gate": "deadline-date-gate",
            "gate_output": dl_result,
        }, status=400), warnings, None

    # === Phase I: goal-title standard (owner directive 2026-12-10) ===
    # LAST, after every blocker: the first gate to return hides the ones behind
    # it (guard-4238). Warn-only until core/config/goal-titles.yaml lists a rule
    # in refuse_rules; a refusing rule then yields to X-Mind-Override-Title, or
    # to the bulk X-Mind-Override-All (fanned into the override_title slot above).
    gt_result = _goal_title_check(
        ctx, goal.get("title"), source=source, site="add-goal",
        goal_id=goal.get("id"), origin_signal=goal.get("origin_signal"),
        override=eff_title)
    if gt_result.get("refuse"):
        return _goal_title_refusal(gt_result), warnings, None
    if gt_result.get("message"):
        warnings.append(gt_result["message"])
    # === Phase I: constraint-satisfiable blocker () ===
    # Refuses goals no actor could ever finish: host_is on a non-reducer box
    # + executable_by_role: reducer (contradiction), or two host_is pins
    # naming different hosts (impossible). Advisory for undeclared
    # requires_capability (belt-and-suspenders over capability_vocab).
    cs_result = _constraint_satisfiable_eval(
        goal,
        agent_name=ctx.paths.agent_name,
        meta_dir=ctx.paths.meta,
        agent_dir=ctx.paths.agent,
    )
    if cs_result.get("would_block"):
        return Response.json({
            "error": "constraint_satisfiable_blocked",
            "gate": "constraint-satisfiable-gate",
            "gate_output": cs_result,
        }, status=400), warnings, None
    if cs_result.get("decision") == "warn":
        warnings.append(cs_result["message"])
    # === Born-defer gates () ===
    # A goal filed WITH a defer_reason already set used to skip every defer
    # refusal the update path enforces — the born-defer backdoor, the add-path
    # form of what guard-330 names. Run the same layer set here, LAST (first
    # gate to return hides the ones behind it, guard-4238). Only fires when a
    # defer_reason is present; structured prefixes pass through exactly as on
    # the update path, so a born precondition_unmet time gate is accepted.
    born_resp, _born_layer_d = _run_born_defer_gates(ctx, goal, source)
    if born_resp is not None:
        return born_resp, warnings, None

    return None, warnings, bulk_audit


def _superseded_direct_set_message(goal_id: str) -> str:
    """SSOT for the superseded direct-set refusal text (, B1c).

    TWO daemon sites share it: the pre-lock fail-fast in
    _run_update_goal_gates and the AUTHORITATIVE in-lock recheck in
    update_goal (a peer transition landing between the pre-lock read and
    the write lock can only be caught by the in-lock form). The CLI twin in
    core/scripts/aspirations.py cmd_update_goal carries its own copy —
    guard-984: the two message texts must be changed TOGETHER (the daemon
    does not reload its modules; a green suite is not evidence the caller-
    visible text changed).
    """
    return (
        f"Cannot set status=superseded directly on {goal_id}. Pick the "
        f"route that matches what is true: (1) THE WHOLE ASPIRATION's "
        f"intent is satisfied -- aspirations-complete-intent.sh <asp-id> "
        f"with intent_satisfaction JSON listing this goal in "
        f"superseded_goal_ids; note its evidence gate requires every "
        f"non-recurring goal in the aspiration to be terminal after the "
        f"supersession, so this route is unavailable for ONE goal in a "
        f"live aspiration. (2) THIS GOAL ALONE is moot because a sibling "
        f"shipped its scope -- write the supersession evidence (the "
        f"sibling's goal id + what it delivered) to outcome_note FIRST, "
        f"then set status=skipped; that is the order and the status "
        f"unblock-parent-status-sweep.py::_mark_skipped already uses for "
        f"the structurally identical case. (3) The work is still WANTED "
        f"and merely waiting on another goal -- use status=blocked, NOT "
        f"skipped: skipped is invisible to the blocked-signal sweeps "
        f"(precheck 0.5b.11/0.5b.12 scan status=blocked), so nothing will "
        f"resurface it when the dependency lands (guard-1690)."
    )


def _run_update_goal_gates(ctx, goal_id: str, field: str, value,
                           scan_warnings: Optional[List[str]] = None,
                           ) -> Tuple[Optional["Response"], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:  # type: ignore[name-defined]
    """Run pre-lock gates: uncommitted-work (status→completed), capability
    (narrative defer_reason), blocker_ref requirement (narrative defer
    that passed the capability gate).

    Returns (response_or_none, normalized_blocker_ref_or_none,
             cap_block_for_layer_d_or_none).

    - response_or_none: 400 Response when any gate blocks; caller propagates.
      For the capability-blocked-with-suggestion case the response is built
      here as a partial — the caller updates the body with filed_unblock_id
      after running Layer-D filing.
    - normalized_blocker_ref_or_none: validated blocker_ref from the
      X-Mind-Blocker-Ref header (Layer 2). None when no narrative defer or
      no ref supplied.
    - cap_block_for_layer_d_or_none: carries the cap_result when the
      capability gate blocked AND suggested an Unblock. The caller uses this
      to drive Layer-D auto-Unblock filing (PR 7j) — atomically file the
      Unblock under the live aspirations.jsonl lock, then return 400 with
      `filed_unblock_id` in the response body. None when Layer-D filing is
      not warranted (gate didn't block, or blocked without a suggestion).
    """
    from ..server import Response

    # MALFORMED-JSON REFUSAL (). Both value encoders keep the raw string
    # when JSON does not parse; for a list or object field that stores a typo as
    # text. Ahead of the per-field shape gates so the answer names the JSON error.
    # The wrapper and the CLI twin call the same helper in _goal_fields.
    from _goal_fields import malformed_structured_error as _malformed_error
    _malformed = _malformed_error(field, value)
    if _malformed:
        return Response.json({
            "error": "malformed_structured_value",
            "gate": "structured-field-json",
            "field": field,
            "detail": _malformed,
        }, status=400), None, None

    # PLAIN TEXT FIELDS: title and description take a string only. One stored object made
    # the duplication gate raise on every filing. The CLI twin calls the same helper.
    from _goal_fields import non_text_error as _non_text_error
    _non_text = _non_text_error(field, value)
    if _non_text:
        return Response.json({
            "error": "non_text_value",
            "gate": "text-field-type",
            "field": field,
            "detail": _non_text,
        }, status=400), None, None

    # OWNER-ASK REFUSALS (P7, enforced 2026-12-01). The add path stamps
    # owner_ask_provenance and routes on it, so a write here could launder either
    # half: rewrite the stamp, or relabel a goal the gate already routed. The CLI
    # twin (aspirations.cmd_update_goal) refuses the same two through the same helper.
    _owner_refusal = _owner_field_refusal(
        field, value,
        _request_session_mode(ctx) if field in ("origin_signal", "owner_approval") else None,
        session_dir=_request_session_dir(ctx) if field == "owner_approval" else None)
    if _owner_refusal:
        return Response.json({
            "error": "owner_ask_field_refused",
            "gate": "owner-ask-provenance",
            "field": field,
            "detail": _owner_refusal,
        }, status=400), None, None

    # blocker_ref SHAPE REFUSAL (). A blocker_ref must be absent,
    # empty, or a dict -- never a scalar. add-goal already routes its ref
    # through gates.blocker_ref.validate; this generic field-update path wrote
    # whatever the wrapper's parse_value mirror encoded, so
    # `aspirations-update-goal.sh <g> blocker_ref "<anything>"` stored a bare
    # string.
    #
    # THIS IS THE LIVE HALF OF THE FIX, and the CLI twin in
    # core/scripts/aspirations.py::cmd_update_goal carries the same refusal
    # (guard-2323: port a core/scripts fix to its mind_api twin in the SAME
    # change). Per the comment ~30 lines below, the framework is daemon-only, so
    # every real invocation arrives HERE -- a refusal added only to the CLI copy
    # would have been inert on the exact path that admits the defect
    # (guard-742).
    #
    # WHY A REFUSAL rather than an advisory: a bare string is not a judgement
    # call an author might defend, it is unreadable by every consumer. The
    # read-side guards test `isinstance(br, dict) and br.get("type")`, so a
    # scalar is SKIPPED rather than flagged; and no expires_at can be stored on
    # a string, so the TTL that would force a re-probe never arms. The value
    # gates work silently and indefinitely.
    #
    # MEASURED THREE TIMES, WHICH IS THE ACTUAL FINDING. The population is tiny
    # and self-clearing (a ref disappears when its goal unblocks or completes),
    # so every sweep reports "exactly ONE bare string" and looks stable while
    # naming a DIFFERENT record each time:  (2026-07-29), 
    # (2026-08-07),  (2026-08-11, a multi-sentence prose narrative --
    # a third distinct malformed shape). A count that stays arithmetically true
    # while its referent is replaced is invisible to exactly the check a careful
    # reader would run ("is it still 1?"), which is why backfilling the named
    # record was never the fix: the writer is live, so the residue regenerates.
    #
    # Clearing stays open (None / "" / {}) -- that is how the earlier instances
    # were legitimately retired, and refusing it would break the unblock path.
    if field == "blocker_ref" and value not in (None, "", {}):
        if not isinstance(value, dict):
            return Response.json({
                "error": "blocker_ref_shape",
                "gate": "blocker-ref-shape-gate",
                "detail": (
                    f"blocker_ref must be a JSON object, got "
                    f"{type(value).__name__}. A scalar is unreadable by every "
                    f"consumer: the read-side guards require a dict before any "
                    f"branch acts, so it is silently skipped, and no expires_at "
                    f"can be stored on it so the TTL never arms. Pass the "
                    f"canonical shape, e.g. {{\"type\": \"partner-response\", "
                    f"\"external_id\": \"<msg-or-goal-id>\"}}. To CLEAR it, "
                    f"pass null. (g-115-3843)"
                ),
                "received_type": type(value).__name__,
                "received_preview": repr(value)[:200],
            }, status=400), None, None

    # requires_capability VOCABULARY REFUSAL on the UPDATE path ().
    #
    #  built gates/capability_vocab.py for exactly this class and wired
    # it at the ADD sites ONLY. Its docstring says why, and that reasoning is
    # correct and preserved here: update_goal validates its in-lock candidate
    # through _validate_goal, so a check THERE would wedge status changes on any
    # legacy carrier that arrived by merge from another box -- and those carriers
    # are precisely the rows a reader must still be able to EDIT to unstick them.
    # The consequence, unstated at the time, is that the UPDATE path was ungated,
    # so a value written onto an EXISTING goal fenced it fleet-wide. The gate was
    # not failing; it was never on this road.
    #
    # THIS CHECK IS FIELD-SCOPED, NOT RECORD-SCOPED, and that distinction is the
    # whole design: it evaluates the INCOMING VALUE as a synthetic one-field goal,
    # never the stored record. A legacy carrier's `status` write does not reach
    # this branch at all, so the blast radius _validate_goal would have had does
    # not exist here. Same shape as the blocker_ref and user_leg_scope refusals
    # around it, and the same reason (guard-330: "Add-path validation alone is
    # insufficient, update-field paths are backdoors"; guard-2218: the ADD path
    # runs content-based gates and the UPDATE path runs none).
    #
    # MEASURED, alpha 2026-09-21, one variable at a time. Census over 3035
    # non-terminal goals: 32 carried the field, 5 distinct VALID tokens were in
    # live use (the positive control that the reader was not returning empty for
    # everything), and exactly TWO carried an unknown token -- both HIGH, both
    # multi-paragraph PROSE, both written by UPDATE days after the goal was filed:
    #  (885 chars, in a directive-boosted lane) and  (1317
    # chars). Flipping ONLY that field to null moved goal_is_locally_executable
    # False -> True on each. ZERO of 2558 ranked candidates came from the owner's
    # six boosted lanes while those two were hidden.
    #
    # NO OVERRIDE FLAG, matching the gate module's own deliberate choice: the
    # sanctioned fix is to correct the token or register a real one in
    # KNOWN_CAPABILITIES (an agent-editable framework file), so there is no
    # invariant here the author lacks the authority to resolve.
    #
    # Clearing stays open (None / "" / []) -- that is exactly how the two live
    # carriers were legitimately retired, and refusing it would wedge the unstick
    # path this gate exists to protect.
    #
    # LIVE HALF. The framework is daemon-only, so every real invocation arrives
    # HERE; the CLI twin in core/scripts/aspirations.py::cmd_update_goal carries
    # the same refusal in this same change (guard-2323/guard-742), and both read
    # the one SSOT hint rather than a hand-typed copy.
    if field == "requires_capability" and value not in (None, "", []):
        try:
            _cap_verdict = _capability_vocab_eval(
                {"id": goal_id, "requires_capability": value},
                meta_dir=(ctx.paths.meta if ctx is not None else None),
                agent_name=((ctx.paths.agent_name or None) if ctx is not None else None),
            )
        except Exception:
            _cap_verdict = None  # fail OPEN — a gate that cannot run must not block
        if _cap_verdict and _cap_verdict.get("would_block"):
            return Response.json({
                "error": "unknown_capability_token",
                "gate": "capability-vocab",
                "detail": (_cap_verdict.get("message") or "") + _CAP_LOCUS_HINT,
                "received_preview": repr(value)[:300],
            }, status=400), None, None

    # intended_agent VOCABULARY REFUSAL on the UPDATE path ().
    #
    # gates/intended_agent_vocab.py is wired at the ADD sites only (see
    # _assert_intended_agent_vocab), so this generic field write stored a quoted
    # '"foxtrot"' or a misspelled name with rc 0 and the goal routed to nobody
    # (measured 2026-12-12: , about 50 minutes). Field-scoped twin of the
    # requires_capability refusal above: the INCOMING VALUE is evaluated as a
    # one-field goal, never the stored record, so a legacy carrier's status write
    # never reaches it. Clearing (None / "") stays open: that is the unstick path.
    # The gate fails open on an unresolvable or either-only roster. CLI twin:
    # core/scripts/aspirations.py::cmd_update_goal (guard-547).
    if field == "intended_agent" and value not in (None, ""):
        try:
            _ia_verdict = _intended_agent_vocab_eval(
                {"id": goal_id, "intended_agent": value},
                meta_dir=(ctx.paths.meta if ctx is not None else None),
                agent_name=((ctx.paths.agent_name or None) if ctx is not None else None),
            )
        except Exception:
            _ia_verdict = None  # fail OPEN — a gate that cannot run must not block
        if _ia_verdict and _ia_verdict.get("would_block"):
            return Response.json({
                "error": "unknown_intended_agent",
                "gate": "intended-agent-vocab",
                "detail": _ia_verdict.get("message") or "",
                "received_preview": repr(value)[:300],
            }, status=400), None, None

    # user_leg_scope MEMBERSHIP REFUSAL ( / guard-6104). The field is
    # an EXACT-MEMBERSHIP key, not a description field: every consumer tests
    # whole-value membership (`audit-user-to-agent.py::_assess_user_leg` does
    # `if scope not in VALID_USER_LEG_SCOPES`), so a canonical head followed by
    # prose -- "principal-identity: a VirusTotal free-tier key. Creating the
    # account requires..." -- classifies as `scope-unrecognized` (it read
    # `undeclared`, IDENTICALLY to an empty field, before the verdict split).
    # No standing grant can key it and no reclaim sweep can re-derive it
    # (reclaim-routed-work.md rule 4).
    #
    # WHY THIS IS THE PLACE. add-goal ALREADY raises on a non-canonical value
    # (`aspirations.py::_validate_goal`); this generic field-update path
    # validated NOTHING, so the identical value was refused at add and accepted
    # in silence at update. That asymmetry IS the defect -- guard-330: "Every
    # write path on a JSONL store MUST call its full-record validator... Add-path
    # validation alone is insufficient, update-field paths are backdoors."
    # The framework is daemon-only, so every real invocation arrives HERE; the
    # CLI twin in core/scripts/aspirations.py::cmd_update_goal carries the same
    # refusal in this same change (guard-2323/guard-742), and both read the one
    # SSOT set rather than a hand-typed copy.
    #
    # WHY A REFUSAL AND NOT AN ADVISORY -- the blocker_ref reasoning above,
    # applied to this field, plus a measured RECURRENCE. guard-6104 was written
    # 2026-09-06 against a live population of 2 undeclared of 13 [agent,user]
    # goals. On 2026-09-15 the same audit read 3 undeclared of 16 -- the
    # guardrail was active the whole nine days and the defect came back, because
    # the field gives NO SIGNAL AT WRITE TIME: it accepts arbitrary prose with no
    # error, and the goals most likely to carry it are the ones whose author took
    # the trouble to EXPLAIN the human leg. An advisory has already been tried
    # here (the missing-scope WARN on participants writes, ~30 lines below) and
    # does not reach this case at all. Refuse at the write, and the backfill
    # becomes a consequence rather than the remedy.
    #
    # Clearing stays open (None / "") -- retiring a user leg must not need a
    # vocabulary token. The dot-prefix form is matched too (guard-354): bare
    # equality is bypassable by a dotted path that writes the same key. Here
    # that arm is defence-in-depth rather than live — this path runs its
    # dotted-path check FIRST — and the CLI twin deliberately omits it so the
    # dedicated dotted check keeps emitting the `BLOCKED:` contract message.
    if (field == "user_leg_scope" or field.startswith("user_leg_scope.")) \
            and value not in (None, ""):
        if value not in _VALID_USER_LEG_SCOPES:
            return Response.json({
                "error": "user_leg_scope_not_canonical",
                "gate": "user-leg-scope-membership-gate",
                "detail": (
                    f"user_leg_scope is an exact-membership key, not a "
                    f"description field. Every consumer tests whole-value "
                    f"membership, so this value classifies as `scope-unrecognized` "
                    f"-- written down, but no standing grant can key it and no "
                    f"reclaim sweep can re-derive it. "
                    f"Write the BARE token and put every word of explanation in "
                    f"progress_note. Valid: "
                    f"{', '.join(sorted(_VALID_USER_LEG_SCOPES))}. To CLEAR it, "
                    f"pass null. (guard-6104)"
                ),
                "received_preview": repr(value)[:200],
                "valid_scopes": sorted(_VALID_USER_LEG_SCOPES),
            }, status=400), None, None

    # skip_kind MEMBERSHIP REFUSAL (). cmd_cycles reads any kind other
    # than 'failed' as a skip that is not failure evidence, so a value outside the
    # closed set must never be stored. CLI twin in cmd_update_goal (guard-742).
    if field == "skip_kind":
        problem = _skip_kind_problem(value)
        if problem:
            return Response.json({
                "error": "skip_kind_not_canonical",
                "gate": "skip-kind-membership-gate",
                "detail": problem,
                "received_preview": repr(value)[:200],
            }, status=400), None, None

    # not_by SHAPE REFUSAL (). The exclusion list the independent-read
    # claim gate reads: null clears it, otherwise a JSON list of agent names. Like
    # skip_kind, only the INCOMING VALUE is checked. The add path also refuses a
    # not_by that names the goal's own intended_agent or every agent; this
    # one-field write does not read the stored record, so a later update can
    # still pair them, and the goal then shows blocked to every agent with a
    # reason. CLI twin in cmd_update_goal (guard-742).
    if field == "not_by":
        problem = _ir_not_by_problem(value)
        if problem:
            return Response.json({
                "error": "not_by_invalid",
                "gate": "independent-read-gate",
                "detail": problem,
                "received_preview": repr(value)[:200],
            }, status=400), None, None

    # interval_hours and recurring: the rules _validate_goal applies when a goal is filed and
    # at every status write. A value that breaks them ("24h", "yes") was stored here with a
    # 200, and from then on every status write of the goal was refused. CLI twin in
    # cmd_update_goal.
    if field in ("interval_hours", "recurring"):
        try:
            _validate_goal({"id": goal_id, "status": "pending", field: value})
        except ValueError as e:
            return Response.error(400, "validation_failed", str(e)), None, None

    if field == "status" and value == "completed":
        unc_result = _uncommitted_work_eval(
            goal_id=goal_id,
            override=_header_override(ctx, "X-Mind-Override-Uncommitted"),
            repo_path=ctx.paths.project_root,
            world_dir=ctx.paths.world,
            agent_name=ctx.paths.agent_name,
            # : WITHOUT THIS THE DELIVERY HALF OF THE GATE IS INERT.
            # The gate blocks a committed-but-unpushed close only for the role
            # contractually responsible for pushing (a worker Body does not
            # push -- ). This framework is daemon-only, so EVERY real
            # `aspirations-update-goal.sh <id> status completed` arrives here;
            # the CLI wrapper's own $BODY_ROLE read is not on the production
            # path. Read inline rather than via _header_override, whose
            # contract is specifically an override JUSTIFICATION -- the
            # empty-to-None coercion is identical, the meaning is not.
            body_role=(ctx.headers.get("x-mind-body-role") or "").strip() or None,
            # : the CLOSING Body's sid, so the override-evidence check
            # can read sessions/<sid>/body-manifest.yaml and test an attribution
            # claim against the Body's started_at. Without it the check is inert
            # on the daemon path (the production path for every real close).
            sid=_request_sid(ctx),
        )
        if unc_result.get("would_block"):
            # : the caller reads a summary, not the full census. It is
            # built AFTER the decision, and a failure while building it falls
            # back to the raw payload, still a 400 -- never an approval
            # (guard-3803).
            try:
                body = _uncommitted_work_refusal(goal_id, unc_result)
            except Exception as exc:  # noqa: BLE001
                body = {"error": "uncommitted_work_blocked",
                        "gate": "uncommitted-work-gate",
                        "gate_output": unc_result,
                        "summary_error": f"{type(exc).__name__}: {exc}"[:200]}
            return Response.json(body, status=400), None, None
        # : a PASS under a capped scan must not read as a pass on
        # the whole census. The refusal path names what the budget cut off;
        # this is the twin on the pass path — the entry lands in the caller's
        # `warnings` list (a plain list of strings the wrapper re-emits to
        # stderr), so the 200 still says what the census did not probe.
        if scan_warnings is not None:
            from gates.uncommitted_work import scan_incomplete_warning
            _w = scan_incomplete_warning(unc_result.get("scan_incomplete"))
            if _w:
                scan_warnings.append(_w)

    # Layer 0: routing-target validation (). Fires on the FIELD, and
    # runs BEFORE the narrative branch below precisely because that branch is
    # where the coverage hole is: `_is_narrative_defer` is False for every
    # STRUCTURED_DEFER_PREFIXES value, and measured on the live corpus
    # 2026-09-04, of 131 non-terminal goals carrying a defer_reason **131 were
    # structured and 0 were narrative**. Every gate hanging off that predicate
    # therefore sees none of the real population. Same guard-1802 shape as the
    # defer-target advisory below, and the same remedy: trigger on the field.
    #
    # What it refuses: a defer routing work to a named agent whose standing lane
    # pin EXCLUDES that work class, and a defer citing a grant id that does not
    # exist in the registry. Both are claims the writer asserted and the registry
    # contradicts. Everything softer — an `ambiguous` pin verdict, a prose
    # ownership claim naming no addressable target — is an ADVISORY appended in
    # the warnings block below, never a refusal (guard-1470: refusing on prose is
    # the false-positive shape).
    #
    # Override is `X-Mind-Force-Defer` — the SAME header/flag Layer 1 honours.
    # No second override exists by design: a gate with its own private bypass
    # teaches the caller to reach for whichever one is nearest.
    if field == "defer_reason" and value not in (None, ""):
        _rt_error = None
        try:
            from gates.defer_routing_target import evaluate as _routing_eval
            _rt = _routing_eval(goal_id, value, world_dir=ctx.paths.world)
        except Exception as _exc:
            _rt = None  # fail OPEN — a gate that cannot run must not block
            _rt_error = _exc
        _rt_force = _header_override(ctx, "X-Mind-Force-Defer")
        # : this gate logged nothing on the live path. ONE firing row per
        # evaluation, written HERE where the decision is taken: evaluate() runs again
        # below for the advisories, so a log inside it would count every write twice.
        try:
            from gates.defer_routing_target import log_decision as _routing_log
            _routing_log(goal_id, _rt, override=_rt_force, error=_rt_error,
                         caller="aspirations_write.py:update_goal",
                         meta_dir=getattr(ctx.paths, "meta", None),
                         agent_name=getattr(ctx.paths, "agent_name", None) or None)
        except Exception:
            pass  # telemetry must never break a write
        if _rt and _rt.get("refuse") and not _rt_force:
            return Response.json({
                "error": "defer_routing_target_invalid",
                "gate": "defer-routing-target",
                "gate_output": _rt,
            }, status=400), None, None

    # Layer 0b: self-artifact (). Every other defer gate asks whether
    # work is handed to a HUMAN; a defer that waits on the goal's OWN unlanded
    # artifact (its branch, its PR, its commit) hands it to NOBODY and passes
    # them all —  froze behind its own clean, unmerged PR. Same trigger
    # (the FIELD) and the same single override as Layer 0. The goal record is
    # read from the cache: lane 2 needs the goal's own notes to know that
    # "PR #528" is its artifact, and a read failure only skips that lane.
    if field == "defer_reason" and value not in (None, ""):
        try:
            from gates.defer_self_artifact import evaluate as _self_eval
            _own = None
            try:
                _src = (ctx.query.get("source") or "world").lower()
                _found = _find_goal(
                    _jsonl_cache().get(_resolve_paths(ctx, _src)[0]), goal_id)
                if _found is not None:
                    _own = _found[2]["goals"][_found[1]]
            except Exception:
                _own = None
            _sa = _self_eval(goal_id, value, goal_record=_own)
        except Exception as _sa_exc:
            _sa = None  # fail OPEN — a gate that cannot run must not block
            _log_gate_verdict(ctx, "defer-self-artifact", None, goal_id, value, _sa_exc)
        else:
            _log_gate_verdict(ctx, "defer-self-artifact", _sa, goal_id, value)
        if _sa and _sa.get("refuse") and not _header_override(
                ctx, "X-Mind-Force-Defer"):
            return Response.json({
                "error": "defer_self_artifact",
                "gate": "defer-self-artifact",
                "gate_output": _sa,
            }, status=400), None, None

    # Layer 0c: self-budget (follows ). A defer whose premise is the
    # WRITER's own context budget hides the goal from every Body until
    # defer_reason_set_at + 120 h once its time passes, and each not-due release
    # renews that clock; the worker loop's tool for that release is
    # --reason-kind other. Same trigger (the FIELD), the same single override
    # and fail-open as Layers 0 and 0b. Refusal only: no advisory half below.
    if field == "defer_reason" and value not in (None, ""):
        try:
            from gates.defer_self_budget import evaluate as _budget_eval
            _sb = _budget_eval(goal_id, value)
        except Exception:
            _sb = None  # fail OPEN — a gate that cannot run must not block
        if _sb and _sb.get("refuse") and not _header_override(
                ctx, "X-Mind-Force-Defer"):
            return Response.json({
                "error": "defer_self_budget",
                "gate": "defer-self-budget",
                "gate_output": _sb,
            }, status=400), None, None

    # Layer 0d: self-holder (, rb-102207) — follows the self-budget
    # lane; the protected-close lane below keeps its own 0d label. A
    # precondition_unmet defer
    # that names THIS goal's own (or an unnamed) holder as the actor of the awaited
    # step, on a goal nobody claims, is a deadlock by construction: the defer hides
    # the goal from every selector, so no holder can ever exist to act. Same
    # trigger (the FIELD), the same single override and fail-open as Layers 0/0b/0c.
    # The goal record is read from the cache: the claim state decides whether the
    # holder can exist, and a read failure only skips the check (no-op ALLOW).
    if field == "defer_reason" and value not in (None, ""):
        try:
            from gates.defer_self_holder import evaluate as _holder_eval
            _sh = None
            try:
                _shsrc = (ctx.query.get("source") or "world").lower()
                _shfound = _find_goal(
                    _jsonl_cache().get(_resolve_paths(ctx, _shsrc)[0]), goal_id)
                if _shfound is not None:
                    _sh = _shfound[2]["goals"][_shfound[1]]
            except Exception:
                _sh = None
            _shout = _holder_eval(goal_id, value, goal_record=_sh)
        except Exception as _sh_exc:
            _shout = None  # fail OPEN — a gate that cannot run must not block
            _log_gate_verdict(ctx, "defer-self-holder", None, goal_id, value, _sh_exc)
        else:
            _log_gate_verdict(ctx, "defer-self-holder", _shout, goal_id, value)
        if _shout and _shout.get("refuse") and not _header_override(
                ctx, "X-Mind-Force-Defer"):
            return Response.json({
                "error": "defer_self_holder",
                "gate": "defer-self-holder",
                "gate_output": _shout,
            }, status=400), None, None

    # Layer 0i: unread goal wait (). A precondition_unmet defer that
    # waits on another LIVE goal in words nothing reads is released by nothing
    # when that goal closes: precondition-defer-recheck will not clear a defer
    # naming an id no stored precondition covers, defer-recheck clears only the
    # ids its extractor reads, and the selector's defer clock is the only exit.
    # Same trigger (the FIELD), the same single override and fail-open as Layers
    # 0/0b/0c/0d; it sits before the capability gate, so a refusal files no
    # Unblock. The goal record (its stored preconditions) is read from the cache;
    # the live-goal index is built only when the text leaves an unread id to look up.
    if field == "defer_reason" and value not in (None, ""):
        _uw_index = {}

        def _uw_status(gid):
            if "idx" not in _uw_index:
                from gates.defer_names_goal import goal_index_for
                _uw_index["idx"] = goal_index_for(ctx.paths.world, ctx.paths.agents_root)
            return (_uw_index["idx"].get(gid) or {}).get("status")

        try:
            from gates.defer_unread_goal_wait import evaluate as _unread_eval
            _uwrec = None
            try:
                _uwsrc = (ctx.query.get("source") or "world").lower()
                _uwfound = _find_goal(
                    _jsonl_cache().get(_resolve_paths(ctx, _uwsrc)[0]), goal_id)
                if _uwfound is not None:
                    _uwrec = _uwfound[2]["goals"][_uwfound[1]]
            except Exception:
                _uwrec = None
            _uw = _unread_eval(goal_id, value, goal_record=_uwrec, status_of=_uw_status)
        except Exception as _uw_exc:
            _uw = None  # fail OPEN — a gate that cannot run must not block
            _log_gate_verdict(ctx, "defer-unread-goal-wait", None, goal_id, value, _uw_exc)
        else:
            _log_gate_verdict(ctx, "defer-unread-goal-wait", _uw, goal_id, value,
                              triggered=bool(_uw.get("named")))
        if _uw and _uw.get("refuse") and not _header_override(
                ctx, "X-Mind-Force-Defer"):
            return Response.json({
                "error": "defer_unread_goal_wait",
                "gate": "defer-unread-goal-wait",
                "gate_output": _uw,
            }, status=400), None, None

    # Layer 0d: protected close (). A goal tagged protect_class is not closed moot
    # (skipped / superseded / expired) by anyone but its own claim holder: the bulk and class
    # closes of the cleanup (groom-verdict, a field-keyed class script) reach the goal through
    # THIS write. The only way out is clearing the field, which is its own visible write, so
    # there is no override header. Fail OPEN: a gate that cannot run must not block a close.
    if field == "status" and value in ("skipped", "superseded", "expired"):
        try:
            from gates.protected_close import evaluate as _protect_eval
            _pown = None
            try:
                _psrc = (ctx.query.get("source") or "world").lower()
                _pfound = _find_goal(
                    _jsonl_cache().get(_resolve_paths(ctx, _psrc)[0]), goal_id)
                if _pfound is not None:
                    _pown = _pfound[2]["goals"][_pfound[1]]
            except Exception:
                _pown = None
            _pc = _protect_eval(_pown, value, ctx.query.get("sid")) if _pown else None
        except Exception:
            _pc = None  # fail OPEN
        if _pc and _pc.get("refuse"):
            return Response.json({
                "error": "protected_goal_close_refused",
                "gate": "protected-close",
                "gate_output": _pc,
            }, status=400), None, None

    # Layer 0e: self-artifact wait (). The structured twin of Layer 0b: a
    # verification.preconditions entry whose clearing event is the goal's OWN pull request
    # landing. The selector withholds a goal whose stored wait is unmet, so when its merge
    # turn opened no Body could claim  and the turn passed unstarted. Triggers on
    # the FIELD, and tests only the entries THIS write introduces (the rule of the
    # structured-check schema gate in update_goal: a goal that already carries one can still
    # have its outcomes edited), against the goal record read from the cache. The same single
    # override as Layers 0b and 0c, and fail-open for the same reason.
    if field == "verification" and isinstance(value, dict):
        _wait_refusals: List[Dict[str, Any]] = []
        try:
            from gates.defer_self_artifact import (
                evaluate_precondition as _wait_eval, landing_prs as _landing_prs)
            _new_waits = [e for e in (value.get("preconditions") or [])
                          if isinstance(e, dict) and _landing_prs(e)]
            if _new_waits:
                _wown = None
                try:
                    _wsrc = (ctx.query.get("source") or "world").lower()
                    _wfound = _find_goal(
                        _jsonl_cache().get(_resolve_paths(ctx, _wsrc)[0]), goal_id)
                    if _wfound is not None:
                        _wown = _wfound[2]["goals"][_wfound[1]]
                except Exception:
                    _wown = None
                _stored_waits = ((_wown or {}).get("verification") or {}).get("preconditions")
                if not isinstance(_stored_waits, list):
                    _stored_waits = []
                for _w in _new_waits:
                    if _w in _stored_waits:
                        continue  # already stored as given: this write introduces nothing
                    _wr = _wait_eval(goal_id, _w, goal_record=_wown)
                    _log_gate_verdict(ctx, "precondition-self-artifact", _wr, goal_id, _w,
                                      triggered=True)
                    if _wr.get("refuse"):
                        _wait_refusals.append(_wr)
        except Exception as _wait_exc:
            _wait_refusals = []  # fail OPEN — a gate that cannot run must not block
            _log_gate_verdict(ctx, "precondition-self-artifact", None, goal_id, None, _wait_exc)
        if _wait_refusals and not _header_override(ctx, "X-Mind-Force-Defer"):
            return Response.json({
                "error": "precondition_self_artifact",
                "gate": "precondition-self-artifact",
                "gate_output": _wait_refusals[0],
                "refused_waits": [r["bindings"][0]["wait"] for r in _wait_refusals],
            }, status=400), None, None

    # Layer 0f: stored-wait cap (). A verification write that leaves the goal with more LIVE
    # preconditions (not yet spent, gates.stored_waits) than stored_waits.max_per_goal AND more than it held.
    # INTRODUCED-ONLY, the shape _paid_probe_introduced uses: a goal already over the cap can still be edited,
    # shrunk and cleaned, and nothing is evicted to make room. Triggers on the FIELD, reads the stored goal from
    # the cache as Layer 0e does, and reads neither the config nor the store unless the incoming list is longer
    # than 1 and then longer than the cap, so a common write costs one len(). goal-precondition-set.py tests the
    # same thing client-side (a daemon that predates this layer answers 200, rb-3051). No override: a cap one
    # write can waive is not a cap (rb-12905). A goal the cache cannot read is let through (the in-lock 404 below
    # is authoritative), and so is any error: a gate that cannot run must not block (guard-142).
    if field == "verification" and isinstance(value, dict):
        _wait_cap_verdict = None
        try:
            _cap_pcs = value.get("preconditions")
            if isinstance(_cap_pcs, list) and len(_cap_pcs) > 1:
                from _config_overlay import merged_config as _merged_cfg
                _cap = _wait_hygiene.cap_from_config(_merged_cfg("aspirations.yaml"))
                if _cap is not None and len(_cap_pcs) > _cap:
                    _cap_own = None
                    try:
                        _cap_src = (ctx.query.get("source") or "world").lower()
                        _cap_found = _find_goal(
                            _jsonl_cache().get(_resolve_paths(ctx, _cap_src)[0]), goal_id)
                        if _cap_found is not None:
                            _cap_own = _cap_found[2]["goals"][_cap_found[1]]
                    except Exception:
                        _cap_own = None
                    if _cap_own is not None:
                        _wait_cap_verdict = _wait_hygiene.evaluate_cap(
                            _cap_own.get("verification"), value, _cap,
                            claimed_at=_cap_own.get("claimed_at"), goal_id=goal_id)
        except Exception:
            _wait_cap_verdict = None  # fail OPEN
        if _wait_cap_verdict is not None and _wait_cap_verdict.get("refuse"):
            return Response.json({
                "error": "stored_wait_cap",
                "gate": "stored-wait-cap",
                "gate_output": _wait_cap_verdict,
            }, status=400), None, None

    # Layer 0g: net backoff (). A stored wait that opens on a TIME (--safety-after
    # inside a command_succeeds, or an after_time with no event behind it) re-offers its goal on
    # the clock, not on the event, and the selector's 12 h not-due hold does not bound it:
    # wait_anchors reads after_time.anchor and --after, NOT --safety-after, so any anchor at or
    # after the release LIFTS the hold. gates/net_backoff.py bounds the net itself: the newest
    # not-due hand-back + a ladder (24/48/96 h by hand-back count since the last progress entry).
    # A whole-object verification write bypasses goal-precondition-set.py, so the same check runs
    # here: every introduced entry (not already stored as given) whose earliest clock is inside
    # the goal's backoff is refused. A recurring goal's interval IS its gate, so it is exempt.
    # Introduced-only, the rule of the structured-check schema gate: a goal that already carries
    # the entry can still have its outcomes edited. Override: X-Mind-Override-Net-Backoff
    # "<why this clock IS the real gate>" — one line, like every other override. A goal the
    # cache cannot read is let through (the in-lock 404 below is authoritative), and so is any
    # error: a gate that cannot run must not block (guard-142).
    if field == "verification" and isinstance(value, dict):
        _net_verdicts: List[Dict[str, Any]] = []
        try:
            _nb_pcs = value.get("preconditions")
            if isinstance(_nb_pcs, list) and _nb_pcs:
                _nb_own = None
                try:
                    _nb_src = (ctx.query.get("source") or "world").lower()
                    _nb_found = _find_goal(
                        _jsonl_cache().get(_resolve_paths(ctx, _nb_src)[0]), goal_id)
                    if _nb_found is not None:
                        _nb_own = _nb_found[2]["goals"][_nb_found[1]]
                except Exception:
                    _nb_own = None
                if _nb_own is not None:
                    _nb_stored = ((_nb_own.get("verification") or {}).get("preconditions")
                                  if isinstance(_nb_own.get("verification"), dict) else [])
                    _nb_stored = _nb_stored if isinstance(_nb_stored, list) else []
                    _nb_recurring = bool(_nb_own.get("recurring"))
                    _nb_history = _nb_own.get("release_negatives")
                    for _w in _nb_pcs:
                        if not isinstance(_w, dict) or _w in _nb_stored:
                            continue  # already stored as given: this write introduces nothing
                        _nb_v = _net_backoff.evaluate_net_backoff(
                            _w, _nb_history, recurring=_nb_recurring, goal_id=goal_id)
                        if _nb_v.get("refuse"):
                            _net_verdicts.append(_nb_v)
        except Exception:
            _net_verdicts = []  # fail OPEN
        if _net_verdicts and not _header_override(ctx, "X-Mind-Override-Net-Backoff"):
            _log_gate_verdict(ctx, "precondition-net-backoff", _net_verdicts[0], goal_id,
                              _net_verdicts[0].get("earliest_net_label"))
            return Response.json({
                "error": "net_backoff",
                "gate": "precondition-net-backoff",
                "gate_output": _net_verdicts[0],
            }, status=400), None, None

    # Layer 0h: command allowlist (). A verification.preconditions
    # entry whose command is outside predicate.py's ALLOWED_COMMAND_PREFIXES is
    # stored fine and refused at EVERY evaluation, so the goal waits behind a
    # condition no sweep can clear. Refuse it here instead, introduced-only: a
    # goal that already carries the entry can still have its outcomes edited
    # (the rule of Layers 0e/0f/0g). Same SSOT as the add seam and the CLI twin
    # (predicate via _goal_fields). Introduced entries only — stored entries are
    # compared as-given, exactly like Layers 0e/0g. Fail open for the same
    # reason: a gate that cannot run must not block (guard-142).
    if field == "verification" and isinstance(value, dict):
        try:
            from _goal_fields import command_succeeds_allowlist_error as _allowlist_error
            _al_own = None
            try:
                _al_src = (ctx.query.get("source") or "world").lower()
                _al_found = _find_goal(
                    _jsonl_cache().get(_resolve_paths(ctx, _al_src)[0]), goal_id)
                if _al_found is not None:
                    _al_own = _al_found[2]["goals"][_al_found[1]]
            except Exception:
                _al_own = None
            _al_stored = ((_al_own.get("verification") or {}).get("preconditions")
                          if isinstance(_al_own.get("verification"), dict) else [])
            _al_stored = _al_stored if isinstance(_al_stored, list) else []
            _al_err = _allowlist_error(value, goal_id, stored_preconditions=_al_stored)
        except Exception:
            _al_err = None  # fail OPEN
        if _al_err:
            _log_gate_verdict(ctx, "precondition-command-allowlist", None, goal_id, None, _al_err)
            return Response.json({
                "error": "command_succeeds_outside_allowlist",
                "gate": "precondition-command-allowlist",
                "field": "verification.preconditions",
                "detail": _al_err,
            }, status=400), None, None

    # Capability gate fires ONLY on NARRATIVE defer_reason writes. Structured
    # internal markers (precondition_unmet:, blocked_on_dependency, Circuit
    # breaker:) bypass the gate — they're machine-written state, not claims
    # about external signals, and the keyword scan would collide with forged
    # skills. is_narrative_defer is the single source of truth for this
    # predicate (gates.defer_classifier).
    normalized_ref: Optional[Dict[str, Any]] = None
    if _is_narrative_defer(field, value):
        # ORDER IS LOAD-BEARING: Layer 1 (capability) runs BEFORE Layer 2
        # (blocker_ref). X-Mind-Force-Defer bypasses ONLY Layer 1, not
        # Layer 2 — same two-flag contract as the legacy CLI's
        # --force-defer + --force-unstructured-defer. Do NOT reorder for
        # readability; a reorder silently changes which gate
        # X-Mind-Force-Defer bypasses.
        # Layer 1: capability gate. suggest_unblock=True populates Unblock
        # title/description fields in cap_result — when this gate blocks
        # AND emits a suggestion, the caller runs Layer-D auto-Unblock
        # filing (PR 7j) inside the live aspirations.jsonl lock so the
        # action the agent should perform is queued atomically with the
        # defer refusal. No wrapper fallback is needed.
        cap_result = _capability_eval(
            str(value),
            intended_participants="user",
            override_agent_match=_header_override(ctx, "X-Mind-Force-Defer"),
            for_goal_id=goal_id,
            suggest_unblock=True,
            agent_name=ctx.paths.agent_name,
            world_dir=ctx.paths.world,
            # : THIS IS THE DEFER PATH — say so, or the gate's refusal
            # text recommends a flag this path ignores. gates.capability computes
            # `bypass_flag_hint` from caller_context ( GAP 2): "defer"
            # yields --force-defer (the flag honoured here — note the
            # X-Mind-Force-Defer header read two lines up), anything else yields
            # --override-agent-match, which aspirations-update-goal.sh plumbs ONLY
            # so argparse can redirect and explicitly does NOT honour on this path
            # (). Omitting this defaulted to "create-blocker", so a
            # caller following the message verbatim got override_applied=null and
            # a second refusal with no working escape named anywhere.
            #  fixed exactly this in aspirations.py
            # _run_capability_gate_for_defer (--caller-context defer) but not
            # here — and under daemon-only architecture (35 wrappers, no CLI
            # fallback) THIS is the only path that runs, so the fix landed
            # entirely on dead code. Measured 2026-07-29 on .
            caller_context="defer",
        )
        if cap_result.get("would_block"):
            cap_block_for_layer_d = (
                cap_result if cap_result.get("unblock_suggested") else None
            )
            return Response.json({
                "error": "capability_blocked",
                "gate": "capability-gate",
                "gate_output": cap_result,
            }, status=400), None, cap_block_for_layer_d

        # Layer 2: blocker_ref requirement ( + Change 1). Every
        # narrative defer MUST cite a structured blocker_ref so the
        # quiescence gate can distinguish genuine external gating from
        # narrative laundering. Three accept paths:
        #   (a) X-Mind-Blocker-Ref header with valid JSON payload
        #   (b) X-Mind-Force-Unstructured-Defer override (audited)
        #   (c) [CLI-only — daemon has no third path here yet]
        ref_header = _header_override(ctx, "X-Mind-Blocker-Ref")
        force_unstructured = _header_override(
            ctx, "X-Mind-Force-Unstructured-Defer")
        if ref_header:
            ok, parsed = _validate_blocker_ref(ref_header)
            if not ok:
                return Response.json({
                    "error": "blocker_ref_invalid",
                    "gate": "blocker-ref-gate",
                    "reason": parsed,
                }, status=400), None, None
            # Door B credential-enumeration check (). Reads the RAW
            # header, NOT `parsed` — validate() rebuilds a 5-key envelope and
            # silently drops credential_source_enumeration, so checking its
            # output would refuse every credentials-required blocker.
            cred_err = _credential_enum_guard(ctx, goal_id, ref_header, str(value))
            if cred_err is not None:
                return cred_err, None, None
            normalized_ref = parsed
        elif force_unstructured:
            # Override granted — log to audit ledger (best-effort).
            # log_unstructured_override returns None on failure; we don't
            # surface that to the client (override was already granted).
            _log_unstructured_override(
                ctx.paths.world,
                goal_id=goal_id,
                defer_reason_text=str(value),
                justification=force_unstructured,
                agent_name=ctx.paths.agent_name,
                source="daemon:update_goal:unstructured-defer",
            )
        else:
            return Response.json({
                "error": "blocker_ref_required",
                "gate": "blocker-ref-gate",
                "reason": (
                    f"defer_reason on {goal_id} requires a structured "
                    f"blocker_ref. Pass X-Mind-Blocker-Ref with a JSON "
                    f"payload, use a structured defer prefix "
                    f"({' / '.join(_STRUCTURED_DEFER_PREFIXES)}), or pass "
                    f"X-Mind-Force-Unstructured-Defer for an audited "
                    f"override (disqualifies the goal from quiescence)."
                ),
            }, status=400), None, None

    return None, normalized_ref, None


def _file_routing_audit_investigate(ctx, goal: Dict[str, Any]) -> Optional[str]:
    """Phase D.5 (): post-decompose Self.md routing audit.

    After Phase D stamps intended_agent and the main goal persists, this
    helper runs the audit (`core/scripts/post-decompose-routing-audit.py`).
    When a significant mismatch is detected, it files a single Investigate
    goal into asp-115 (world source) with idempotent dedup against existing
    routing-mismatch:<id> origin_signals.

    Returns the filed Investigate goal id, or None when:
      - audit module can't be imported (fail-open),
      - audit decision is no_file,
      - dedup found an existing pending/in-progress Investigate,
      - the file write failed.

    Side-effect-free on errors. Never raises. Bypasses _run_add_goal_pipeline
    intentionally — the Investigate is system-generated, well-formed, and
    routing it back through goal-duplication-gate would falsely block on
    "Investigate:" verb overlap.

    Recursion guard: the audit module bails on origin_signal starting with
    "routing-mismatch:", so the Investigate filed here won't re-trigger.
    """
    try:
        import importlib.util
        from pathlib import Path as _Path
        core_scripts = _Path(ctx.paths.project_root) / "core" / "scripts"
        audit_path = core_scripts / "post-decompose-routing-audit.py"
        spec = importlib.util.spec_from_file_location(
            "post_decompose_routing_audit_loaded", str(audit_path))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        audit_fn = mod.audit
    except Exception:  # pylint: disable=broad-except
        return None

    try:
        result = audit_fn(goal, project_root=_Path(ctx.paths.project_root))
    except Exception:  # pylint: disable=broad-except
        return None

    if result.get("decision") != "file":
        return None
    invest_spec = result.get("investigate_spec")
    if not invest_spec or not isinstance(invest_spec, dict):
        return None

    # : honour the aspiration the audit module RESOLVED for this
    # deployment (it routes through _escalation_target), and file into whichever
    # queue actually holds it. Hardcoding "asp-115" + the world store reproduced
    # the original bug in a new costume: on any deployment without asp-115 the
    # id does not resolve, _find_aspiration returns None, and this function
    # returns None — dropping the escalation SILENTLY, with no error anywhere.
    asp_id = str(invest_spec.get("aspiration_id") or "asp-115")
    store_live, store_base = _resolve_paths(ctx, "world")
    # : which store this resolved to decides whether a foreign
    # intended_agent below would strand the row. See the mint site.
    filed_into_agent_queue = False
    try:
        if _find_aspiration(_read_jsonl(store_live), asp_id) is None:
            agent_live, agent_base = _resolve_paths(ctx, "agent")
            if _find_aspiration(_read_jsonl(agent_live), asp_id) is not None:
                store_live, store_base = agent_live, agent_base
                filed_into_agent_queue = True
    except (OSError, ValueError):
        pass  # fail-open to world — preserves the prior behaviour exactly
    # This probe is deliberately outside the lock: it only SELECTS a store. If
    # the queue changes between probe and lock, the locked _find_aspiration
    # below still returns None and we fall back to the pre-existing behaviour,
    # so the race can only reproduce the old outcome, never a wrong write.
    agent = _agent_name(ctx)
    origin_signal_val = invest_spec.get("origin_signal", "")

    try:
        with file_locks.locked(store_live):
            items = _read_jsonl(store_live)
            found = _find_aspiration(items, asp_id)
            if found is None:
                return None
            _, asp = found

            # Idempotent dedup: skip if a pending/in-progress Investigate
            # with the same origin_signal already exists in that aspiration.
            for existing in asp.get("goals", []) or []:
                if (existing.get("origin_signal") == origin_signal_val
                        and existing.get("status") in (
                            "pending", "in-progress")):
                    return None

            # : reconcile the route against the queue THIS function
            # selected. The Phase D.6 blocker cannot see this site -- it appends
            # directly rather than routing through _run_add_goal_pipeline -- and
            # a gate is only as broad as its entry points (guard-3448), so the
            # same reconciliation is applied here at mint time instead.
            #
            # The agent-store branch above is a PRIVATE queue: no other agent
            # can write it, and its owner's selector routes a foreign
            # intended_agent away, so a foreign name there mints exactly the
            # permanently-unclaimable row the blocker refuses on the add path.
            # Degrading to "either" leaves the row claimable by the one agent
            # that can reach it. The predicate is the blocker's, not a second
            # rule. The world-store path -- the normal one -- is unchanged.
            invest_route = ("bravo" if "bravo" in _valid_intended_agents()
                            else "either")
            if filed_into_agent_queue and _routes_away_from(
                    invest_route, agent):
                invest_route = "either"

            invest_goal: Dict[str, Any] = {
                "id": _allocate_goal_id(asp),
                "title": invest_spec.get("title", ""),
                "description": invest_spec.get("description", ""),
                "priority": invest_spec.get("priority", "MEDIUM"),
                "status": "pending",
                "participants": invest_spec.get("participants", ["agent"]),
                "origin_signal": origin_signal_val,
                "category": invest_spec.get(
                    "category", "framework-decomposition"),
                "discovered_by": invest_spec.get(
                    "discovered_by", "post-decompose-routing-audit"),
                "created_at": datetime.now().isoformat(timespec="seconds"),
                # alloc_nonce () — third mint site; appends directly,
                # so it needs its own stamp. See add_goal() for rationale.
                "alloc_nonce": uuid.uuid4().hex,
                # Roster-aware: this direct append bypasses the add-path vocab
                # gate, and a literal "bravo" is off-vocab on deployments
                # without one (e.g. single-agent prod). Queue-reconciled just
                # above ().
                "intended_agent": invest_route,
                "work_class": "framework",
            }
            _route_new_goal(ctx, invest_goal,
                            "agent" if filed_into_agent_queue else "world")
            try:
                _validate_goal(invest_goal)
            except ValueError:
                return None

            asp.setdefault("goals", []).append(invest_goal)
            # progress.total_goals must be recomputed on APPEND, not only on
            # close (). recompute_progress fired on goal COMPLETE
            # only, so an aspiration accumulating appends without a close
            # drifted until its next close reset it — worst on aspirations
            # that never close (asp-360: 0 of 11, largest fleet deficit).
            # This audit path is the second of the two unrecomputed appends;
            # patching only add_goal would leave it drifting, and it fires
            # from an AUDIT into exactly the never-closing aspirations that
            # maximise drift. MUST precede _atomic_write_jsonl or the new
            # value never reaches disk.
            _recompute_progress(asp)
            history.snapshot(
                store_live, store_base, agent,
                summary=f"add-goal {invest_goal['id']} (routing-audit)")
            _atomic_write_jsonl(store_live, items)
            changelog.append(
                store_base, agent, store_live, "edit",
                summary=f"add-goal {invest_goal['id']} (routing-audit)",
                lines_changed=len(items))
            _jsonl_cache().invalidate(store_live)
        return invest_goal["id"]
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

# The escape line names a GOAL id, so the id grammar here must be the goal-id
# grammar itself — a narrower copy (e.g. g-\d+-\d+) would silently fail the
# rule-2 escape for a suffixed id (g-NNN-NNN-a — hyphen + ONE letter, per
# _GOAL_ID_RE) or a cross-world id, and reroute a filing that was allowed to
# stay. Derive it from _GOAL_ID_RE (strip the anchors) rather than retyping
# it, so the two cannot drift (guard-742/547 class). The trailing \b keeps a
# word character glued to the outcome number (…outcome 3y) from matching:
# the prescribed line ends at the number.
_CLOSING_SET_ESCAPE_RE = re.compile(
    r"WHICH CLOSING-SET OUTCOME THIS UNBLOCKS:\s*"
    + _GOAL_ID_RE.pattern[1:-1]
    + r"\s+outcome\s+\d+\b",
    re.I,
)


def _closing_lane_routing(asp, goal) -> Optional[str]:
    """ file-time routing check (guard-7084): a lane that carries a
    non-empty closing_set takes strays for the whole life of the freeze, and
    only the sweep finds them — by which point some are already completed
    in-lane and drew the lane's strategic_focus boost (the dilution the
    closing protocol's GOVERNANCE clause forbids; measured 32 non-set goals
    in asp-326 in 33h, 9 completed before the 24h sweep). So membership is
    tested at the moment work is FILED, not only at sweep time.

    A filing into such a lane is closing work if — and only if — it IS a
    closing-set member (its final id, explicit or allocated, is in the set),
    or it carries guard-7084 rule 2's escape line naming the closing-set
    outcome it unblocks. A lane with a closing_set but no
    ``follow_on_aspiration`` field is NOT one this gate routes for: there is
    nowhere named to move the filing to, and refusing it would wed every
    filing against the lane with no remedy — so it is a no-op (the
    sweep-time check keeps covering it).

    This endpoint is ADD only: aspirations-move-goals.py re-homes existing
    goals without routing through it, so a move can never be refused here —
    the moves exclusion the goal requires.

    Domain-free by construction (core names no lane): the lane is keyed on
    the generic ``closing_set`` field and the target is the lane's own
    ``follow_on_aspiration`` field, which the world fills. A Pattern B hook
    slot would not fit here: a slot is a convention file a caller LOADS, and
    the daemon has no convention-loading path in a write endpoint.

    Returns the follow-on asp_id when the filing must be rerouted, else
    None (the filing may stay in ``asp``). The re-match that a rerouted
    filing passes against the follow-on lane is guaranteed to terminate:
    the follow-on lane (the park lane) carries no closing_set of its own,
    so the check is a no-op there; a follow-on lane that did carry one is a
    world config error the caller sees as a second reroute, not a loop.
    """
    closing_set = asp.get("closing_set")
    if not isinstance(closing_set, list) or not closing_set:
        return None
    follow_on = asp.get("follow_on_aspiration")
    if not isinstance(follow_on, str) or not follow_on:
        return None
    if goal.get("id") in closing_set:
        return None
    text = " ".join(
        str(goal.get(k) or "") for k in ("title", "description")
    )
    if _CLOSING_SET_ESCAPE_RE.search(text):
        return None
    return follow_on


def _filing_freeze_routing(asp, goal, items, today) -> Tuple[Optional[str], Optional[str]]:
    """ filing-time freeze: a lane carrying a ``filing_freeze`` object
    takes NO new filings until its ``until`` date, and a filing aimed at it is
    RE-HOMED to the Triage Inbox. Without this a freeze is a directive followed by
    hand, and every script that picks its own target (the shared escalation
    resolver's users, a detector that names the lane) keeps filing into the
    frozen lane, because nothing at the filing seam reads the directive.

    The field is world data on the frozen lane; core names no lane and no origin:

        filing_freeze: {"until": "YYYY-MM-DD",           # first day it no longer applies
                        "exempt_recurring": true,         # optional: recurring goals stay
                        "exempt_origin_heads": ["<head>"]}  # optional: these origin heads stay

    The destination is the live aspiration flagged ``triage_inbox: true``, found by
    the flag and never by id, the way the grooming sweep finds it (the lowest id
    when several are live). Creation is never refused (intake invariant I2), so
    when the freeze cannot be applied the filing stays in the lane it named and
    the second return value says why, for the caller to make loud.

    The freeze is date-bound and self-expiring. It is INERT, silently, once
    ``until`` has passed: the day it ends needs no cleanup to stop binding. It is
    inert AND loud when the field is not an object, ``until`` is missing or not a
    date (an undated freeze would divert filings for ever), or an exemption key is
    malformed (a half-read freeze is worse than none).

    This is the add seam only. aspirations-move-goals.py re-homes existing goals
    without add_goal, so a move is never re-homed here, and
    ``_file_routing_audit_investigate`` appends its Investigate goal directly.

    Pure: reads ``asp``, ``goal`` and ``items``, mutates none of them, and takes
    the caller's ``today`` (a date) so it carries no clock.

    Returns (inbox_asp_id, None) when the filing must be re-homed, (None, problem)
    when the lane is frozen on paper but the freeze could not be applied, and
    (None, None) when the filing may stay in ``asp``.
    """
    lane = asp.get("id")
    freeze = asp.get("filing_freeze")
    if freeze is None:
        return None, None
    if not isinstance(freeze, dict):
        return None, (f"filing_freeze on {lane} ignored: it must be an object with "
                      f"an ISO until date, got {type(freeze).__name__}")
    try:
        until = datetime.strptime(freeze.get("until"), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None, (f"filing_freeze on {lane} ignored: until must be a "
                      f"YYYY-MM-DD date (an undated freeze would never end), "
                      f"got {freeze.get('until')!r}")
    if today >= until:
        return None, None
    exempt_recurring = freeze.get("exempt_recurring", False)
    heads = freeze.get("exempt_origin_heads", [])
    if (not isinstance(exempt_recurring, bool) or not isinstance(heads, list)
            or not all(isinstance(h, str) for h in heads)):
        return None, (f"filing_freeze on {lane} ignored: exempt_recurring must be "
                      f"a boolean and exempt_origin_heads a list of strings")
    if exempt_recurring and goal.get("recurring"):
        return None, None
    if str(goal.get("origin_signal") or "").split(":")[0] in heads:
        return None, None
    inboxes = sorted(a["id"] for a in items
                     if a.get("triage_inbox") is True and a.get("id")
                     and a.get("status") not in ("completed", "retired")
                     and not a.get("archived"))
    if not inboxes:
        return None, (f"filing_freeze on {lane} not applied: no live aspiration "
                      f"is flagged triage_inbox: true to re-home the filing to")
    return (None, None) if inboxes[0] == lane else (inboxes[0], None)


# ── add-goal idempotent replay ( outcome 2) ───────────────────────
# A caller that dies mid-call and re-sends the SAME request must get the goal the
# first call filed, not a second one. The duplication gate cannot promise that:
# it runs OUTSIDE the file lock (a TOCTOU window by design) and the server is
# threaded, so two identical requests in flight can both pass it and both write;
# a re-send after the first lands meets goal_duplication_blocked (a 400 that reads
# like a failed write, guard-1578) or, under an override, files the twin (rb-12060).
# So the request itself is the identity: the store, the filing agent and the exact
# body. Identical requests run one at a time; a success is remembered for
# _ADD_GOAL_REPLAY_TTL_S and replayed with a warning. Only a 200 is remembered, so
# a refused call is evaluated afresh. In-memory per daemon: a restart forgets,
# which only restores today's behavior. Any failure in this layer falls through to
# the normal call; it never decides whether a request is valid.
_ADD_GOAL_REPLAY_TTL_S = 600
_ADD_GOAL_REPLAY_MAX = 256
_add_goal_replay: Dict[str, Tuple[float, Dict[str, Any]]] = {}  # key -> (monotonic_at, 200 body)
_add_goal_key_locks: Dict[str, List[Any]] = {}  # key -> [lock, requests holding or waiting]
_add_goal_guard = threading.Lock()  # guards the two dicts above, never held across a call


def _add_goal_replay_key(ctx) -> Optional[str]:
    try:
        source = (ctx.query.get("source") or "world").lower()
        if source not in ("world", "agent"):
            return None  # the add-goal call itself answers invalid_source
        live_path, _base = _resolve_paths(ctx, source)
        h = hashlib.sha256()
        for part in (str(live_path), (ctx.query.get("asp_id") or "").strip(), source,
                     _agent_name(ctx) or ""):
            h.update(part.encode("utf-8", "surrogatepass") + b"\0")
        h.update(ctx.body or b"")
        return h.hexdigest()
    except Exception:  # noqa: BLE001 — see the comment block above
        return None


def _log_add_goal_timing(ctx, marks: List[Tuple[str, float]], resp, cpu0: float) -> None:
    """One stderr line per add-goal call that got past request validation, so the access
    log's single duration_ms can be split by phase (g-115-6676 outcome 1: the p90 tail
    of 25-40 s was never decomposed). Each phase value is the time since the previous
    mark; "lock" is the wait to take the store lock and "write"/"unlock" are where a
    fenced PUT would show. The line ends with "cpu" (this request thread's own CPU
    seconds since cpu0, a time.thread_time() reading; children and other threads are
    not in it) and "load1" (the host's 1-minute load average, "na" where the platform
    has none): a call whose total is far above its cpu while load1 is above the core
    count was starved of CPU, not waiting on the lock or the object store. Telemetry
    only: it never raises and never touches resp."""
    import os
    import sys
    try:
        if len(marks) < 2:
            return
        phases = " ".join(f"{name}={at - prev:.2f}"
                          for (_, prev), (name, at) in zip(marks, marks[1:]))
        goal_id = ""
        if resp.status == 200:
            goal_id = json.loads(resp.body.decode("utf-8")).get("goal_id") or ""
        try:
            load1 = f"{os.getloadavg()[0]:.2f}"
        except (AttributeError, OSError):  # Windows has no getloadavg; "na" keeps absent = old build
            load1 = "na"
        print(f"[daemon add_goal] timing status={resp.status} "
              f"asp={ctx.query.get('asp_id') or ''} goal={goal_id} "
              f"total={time.monotonic() - marks[0][1]:.2f}s {phases} "
              f"cpu={time.thread_time() - cpu0:.2f} load1={load1}", file=sys.stderr)
    except Exception:  # noqa: BLE001 — telemetry must not decide a request
        pass


def add_goal(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response

    marks: List[Tuple[str, float]] = []
    cpu0 = time.thread_time()
    key = _add_goal_replay_key(ctx)
    if key is None:
        resp = _add_goal_once(ctx, marks)
        _log_add_goal_timing(ctx, marks, resp, cpu0)
        return resp
    with _add_goal_guard:
        entry = _add_goal_key_locks.setdefault(key, [threading.Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            with _add_goal_guard:
                hit = _add_goal_replay.get(key)
                age = (time.monotonic() - hit[0]) if hit is not None else None
                if hit is not None and age > _ADD_GOAL_REPLAY_TTL_S:
                    del _add_goal_replay[key]
                    hit = None
            if hit is not None:
                body = dict(hit[1])
                body["idempotent_replay"] = True
                body["warnings"] = [
                    f"IDEMPOTENT REPLAY (g-115-6676): an identical add-goal request for "
                    f"{body.get('aspiration_id')} succeeded {int(age)}s ago as "
                    f"{body.get('goal_id')}; this call filed NOTHING and returns that "
                    f"goal. To file a second goal, change the request body."
                ] + list(body.get("warnings") or [])
                return Response.json(body)
            resp = _add_goal_once(ctx, marks)
            _log_add_goal_timing(ctx, marks, resp, cpu0)
            if resp.status == 200:
                try:
                    done = json.loads(resp.body.decode("utf-8"))
                    with _add_goal_guard:
                        _add_goal_replay[key] = (time.monotonic(), done)
                        for old in sorted(_add_goal_replay, key=lambda k: _add_goal_replay[k][0])[
                                :max(0, len(_add_goal_replay) - _ADD_GOAL_REPLAY_MAX)]:
                            del _add_goal_replay[old]
                except Exception:  # noqa: BLE001 — remembering is best-effort
                    pass
            return resp
    finally:
        with _add_goal_guard:
            entry[1] -= 1
            if entry[1] == 0:
                _add_goal_key_locks.pop(key, None)


def _add_goal_once(ctx, marks: Optional[List[Tuple[str, float]]] = None
                   ) -> "Response":  # type: ignore[name-defined]
    import sys  # local-import convention (this module imports sys per-function)
    from ..server import Response

    def _mark(phase: str) -> None:
        # : phase boundaries for _log_add_goal_timing; a no-op without a list.
        if marks is not None:
            marks.append((phase, time.monotonic()))

    _mark("start")
    asp_id = (ctx.query.get("asp_id") or "").strip()
    if not asp_id:
        return Response.error(400, "missing_param", "query parameter 'asp_id' required")
    if not _ASP_ID_RE.match(asp_id):
        return Response.error(400, "invalid_asp_id", f"expected asp-NNN, got {asp_id!r}")

    source = (ctx.query.get("source") or "world").lower()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", "source must be world or agent")

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    try:
        goal = _parse_body_json(ctx.body)
    except (ValueError, json.JSONDecodeError) as e:
        return Response.error(400, "invalid_body", f"body must be JSON goal object: {e}")
    if not isinstance(goal, dict):
        return Response.error(400, "invalid_body", "body must be a JSON object")
    # Shape check BEFORE the pipeline: every later reader of ``verification`` assumes a
    # dict (``(g.get("verification") or {}).get(...)`` passes a non-empty STRING straight
    # through to ``.get``), so a string here used to surface as ``internal_error:
    # AttributeError: 'str' object has no attribute 'get'`` — which a served small model
    # read as "the daemon is broken" and answered by hand-writing the JSONL store
    # (coach, 2026-08-28). A shape error must name the shape.
    if "verification" in goal and not isinstance(goal.get("verification"), dict):
        return Response.error(
            400, "validation_failed",
            "verification must be an object, e.g. {\"outcomes\": [\"<criterion>\"], "
            "\"checks\": [], \"preconditions\": []} — a bare string is not accepted "
            f"(got {type(goal.get('verification')).__name__})")

    # STRUCTURED-FIELD SHAPE CHECK, ADD half (). The update endpoint
    # refuses a string for a list/object field through _goal_fields.
    # malformed_structured_error (see _run_update_goal_gates), but a brand-new
    # goal could be BORN with a bare string for blocked_by (or any sibling
    # structured field) — the same silent-corruption shape the add half of the
    # unknown-field gate closes, one type layer down. Measured at HEAD
    # 2026-12-12: a goal filed with blocked_by=" waiting on X" stored
    # the string verbatim; the read side wraps the whole string as ONE dependency
    # id that matches nothing, so the dependency never resolves and nothing says
    # so. Checked on the CALLER's payload before the pipeline, same seam as the
    # verification shape check above and the unknown-field gate below.
    from _goal_fields import GOAL_STRUCTURED_FIELDS as _structured_fields, \
        malformed_structured_error as _structured_shape_error
    for _sf in sorted(_structured_fields):
        if _sf in goal:
            _sf_err = _structured_shape_error(_sf, goal[_sf])
            if _sf_err:
                return Response.json({
                    "error": "malformed_structured_value",
                    "gate": "structured-field-shape",
                    "field": _sf,
                    "detail": _sf_err,
                }, status=400)

    # PLAIN TEXT FIELDS, ADD half: same helper as _run_update_goal_gates.
    from _goal_fields import GOAL_TEXT_FIELDS as _text_fields, \
        non_text_error as _non_text_error
    for _tf in sorted(_text_fields & set(goal)):
        _tf_err = _non_text_error(_tf, goal[_tf])
        if _tf_err:
            return Response.json({
                "error": "non_text_value",
                "gate": "text-field-type",
                "field": _tf,
                "detail": _tf_err,
            }, status=400)

    # COMMAND_SUCCEEDS ALLOWLIST, ADD half (). A precondition whose
    # command predicate.py can never evaluate (outside ALLOWED_COMMAND_PREFIXES)
    # is accepted here with 200 and then refused at EVERY evaluation, so the goal
    # waits behind a condition no sweep can clear. Refuse it at the write from
    # the same SSOT the CLI twin and the update layer use (predicate via
    # _goal_fields.command_succeeds_allowlist_error), so all three seams say the
    # same thing. The whole record is new here, so every entry is checked —
    # introduced-only applies to the update layer, not this add seam.
    from _goal_fields import command_succeeds_allowlist_error as _allowlist_error
    _allow_err = _allowlist_error(goal.get("verification"), goal.get("id"))
    if _allow_err:
        return Response.json({
            "error": "command_succeeds_outside_allowlist",
            "gate": "command-allowlist",
            "field": "verification.preconditions",
            "detail": _allow_err,
        }, status=400)

    # UNKNOWN-FIELD GATE, ADD half ( item 3 — selection-stack review
    # 2026-08-21). The update endpoint has refused unknown field names since
    # item 1 (see update_goal), but a brand-new goal could still be BORN with
    # arbitrary keys — the allowlist was enforced everywhere except the moment
    # a record is created. Same SSOT (_goal_fields), same header override, same
    # audit trail. Checked on the CALLER's payload before the daemon stamps its
    # own defaults (all of which are registered names), and before path
    # resolution so a keystroke slip costs nothing. Scoped to THIS endpoint —
    # the bulk aspiration add (_validate_aspiration) is framework-constructed
    # and, on a cross-deployment transplant, may legitimately carry fields a
    # lagging local allowlist has not learned yet; refusing there, where no ctx
    # (and so no override header) exists, would wedge seed plants with no
    # escape hatch.
    _unknown_fields = [k for k in goal if not _is_known_goal_field(k)]
    if _unknown_fields:
        override = _header_override(ctx, "X-Mind-Allow-New-Field")
        if not override:
            return Response.json({
                "error": "unknown_goal_field",
                "gate": "goal-field-allowlist",
                "field": _unknown_fields[0],
                "unknown_fields": _unknown_fields,
                "message": _unknown_goal_field_error(_unknown_fields[0]) + (
                    f" ({len(_unknown_fields)} unknown fields in this add: "
                    f"{_unknown_fields})" if len(_unknown_fields) > 1 else ""),
            }, status=400)
        # Overridden: a genuinely new field is a DELIBERATE act with a
        # justification on the audit ledger rather than a keystroke slip.
        _log_unstructured_override(
            ctx.paths.world,
            goal_id=goal.get("id") or "<auto>",
            defer_reason_text=f"new goal field(s) {_unknown_fields!r} at add",
            justification=override,
            agent_name=ctx.paths.agent_name,
            source="daemon:add_goal:allow-new-field",
            which_checks_bypassed=["goal_field_allowlist"],
        )

    live_path, base_dir = _resolve_paths(ctx, source)
    agent = _agent_name(ctx)

    # Status/timestamp defaults applied outside the lock — they don't depend
    # on file state. ID allocation MUST happen inside the lock (below) so two
    # concurrent writers can't allocate the same g-NNN-NN sequence.
    goal.setdefault("status", "pending")
    if goal["status"] == "completed":  # filed already done ()
        _stamp_closed_via(ctx, goal)
    goal.setdefault("created_at", datetime.now().isoformat(timespec="seconds"))
    # alloc_nonce (): an IMMUTABLE, UNIQUE allocation stamp — the only
    # thing a goal carries that is both. It exists so coordination_merge can tell
    # "the same logical goal, edited on two boxes" from "two distinct goals that
    # collided on an id", without keying on anything a later edit can change.
    #
    # WHY NOTHING ELSE WORKS (the trade  had to decide). `created_at`
    # is immutable but only second-precision, so it is not unique. `id` is unique
    # within a store but MUTABLE — the collision path re-ids goals, which is the
    # whole reason identity could not key on it. `title` is neither: keying on it
    # (the pre-fix behaviour) meant a title edit racing a stale snapshot gave the
    # two copies different identities, so they never collapsed and one was
    # displaced to a fresh id — one goal silently became two (proven live:
    #  carries displaced_from=). Two of the three confirmed
    # instances were `Apply:` -> `Unblock:` retitles, so it is a systematic shape,
    # not a freak race. A random nonce is immutable by construction and unique
    # without needing precision, which is why it is the fix rather than a wider
    # tuple of existing fields.
    #
    # setdefault, matching created_at/filed_by_agent: an explicit caller value is
    # preserved, and goals written before this field simply lack it — merge falls
    # back to the previous (created_at, title) identity for them, so this is a
    # no-op for every existing goal (see coordination_merge._goal_identity).
    goal.setdefault("alloc_nonce", uuid.uuid4().hex)
    # filed_by_agent (): stamp the filing agent at add time so the
    # per-agent contribution-vs-harm scorecard can attribute churn ("who filed
    # the goal that later expired?") without git-blame / which-queue heuristics.
    # setdefault preserves an explicit caller-supplied value (e.g. a goal filed
    # on behalf of another agent). Backward-compat: goals written before this
    # field default to "unknown" at read time (no field requirement). Validated
    # (null-or-string) in aspirations.py::validate_goal. `agent` resolved above
    # via _agent_name(ctx); guard against an empty resolution (leave unset →
    # read-time "unknown") rather than stamping a blank attribution.
    if agent:
        goal.setdefault("filed_by_agent", agent)
    # handoff_created_at / handoff_from: a goal filed with handoff_to starts a
    # handoff here, so it carries both (setdefault; _goal_fields.stamp_handoff
    # has the readers that need them).
    _stamp_handoff(goal, agent, goal["created_at"])
    # blocked_since auto-stamp on add: parity with add(ctx) (full-aspiration
    # add) and cmd_update_goal's blocked_by cascade. A goal added WITH
    # blocked_by MUST carry blocked_since: the stamp starts the dependency
    # timeout clock. Since  goal-selector reads a null timestamp
    # as blocked (fail-closed), so an unstamped goal never times out, even
    # after every dependency has ended without completing. Before
    #  the null read as an EXPIRED dependency (fail-open) and the
    # blocked goal leaked into the executable ranked list, where another
    # agent could be handed a goal whose prerequisites had not run.
    # Single-goal add was the one blocked_by-write path missing this stamp
    # (observed then: HTN decomposition children added with inline
    # blocked_by surfaced as top-ranked executable while genuinely blocked).
    # Applied outside the lock with the other no-file-state defaults.
    if goal.get("blocked_by") and not goal.get("blocked_since"):
        goal["blocked_since"] = datetime.now().isoformat(timespec="seconds")

    # --- Full pipeline (advisories + mutators + blockers) runs BEFORE the
    # lock so slow I/O (git log, target-state probe, tree YAML read) does
    # not hold other writers. Override headers carry caller-supplied
    # justifications; gates audit them to world/*-overrides.jsonl when they
    # would have blocked (aspirations-add-goal.sh maps its --override-* flags).
    # DO NOT move this call inside the `file_locks.locked` block below —
    # gates do slow external I/O (git log, target-state file probe, tree
    # YAML read, override-ledger writes). Serializing all writers behind
    # gate evaluation would collapse daemon write throughput. The TOCTOU
    # window between gate evaluation and the write is accepted (legacy CLI
    # has the same window). ---
    gate_resp, warnings, bulk_audit = _run_add_goal_pipeline(ctx, goal, source, asp_id=asp_id)
    _mark("gate")
    if gate_resp is not None:
        return gate_resp

    try:
        with file_locks.locked(live_path):
            _mark("lock")
            items = _read_jsonl(live_path)
            _mark("read")
            found = _find_aspiration(items, asp_id)
            if found is None:
                return Response.error(
                    404, "aspiration_not_found",
                    f"Aspiration {asp_id} not found in {source}"
                    + _archived_aspiration_hint(base_dir, asp_id)
                    + _held_aspiration_ids_hint(items))
            asp_idx, asp = found

            #  file-time routing check, evaluated INSIDE the lock
            # after the target is found so a closing_set written
            # concurrently is not missed (the same reason the uniqueness
            # guard below sits here rather than in the pre-lock pipeline).
            # A reroute is REWRITTEN, not refused: the filing lands in the
            # follow-on lane it would have been swept to within 24h anyway,
            # and the success body + a warnings[] entry (re-emitted to
            # stderr by aspirations-add-goal.sh) are loud enough that a
            # caller cannot mistake it for a filing in the lane it named
            # (outcome 2). A hard refusal would drop the goal in the
            # callers that ignore the wrapper's exit code — the spark
            # handlers and the fixed-target detectors are exactly the leak
            # this goal closes. The goal record itself is NOT stamped:
            # routing is a fact about WHERE the filing landed, not about
            # the goal, and the response carries it.
            _follow_on = _closing_lane_routing(asp, goal)
            _closing_lane_origin = None
            if _follow_on is not None:
                if _find_aspiration(items, _follow_on) is None:
                    return Response.error(
                        400, "closing_lane_no_follow_on",
                        f"closing lane {asp_id} routes new work to "
                        f"{_follow_on}, which is not in {source}; the "
                        f"filing is REFUSED, not lost — fix the lane's "
                        f"follow_on_aspiration or file it elsewhere")
                _closing_lane_origin = asp_id
                asp_idx, asp = _find_aspiration(items, _follow_on)
                asp_id = _follow_on

            #  filing-time freeze, evaluated INSIDE the lock for the
            # same reason, AFTER the closing-lane check (so the lane it reads is
            # the one the filing would otherwise land in) and BEFORE the id is
            # allocated (so the id comes from the destination lane's sequence).
            # Like the closing-lane reroute it REWRITES the target and never
            # refuses: the goal lands in the Triage Inbox and warnings[] says so.
            _freeze_origin = None
            _freeze_until = None
            _freeze_target, _freeze_problem = _filing_freeze_routing(
                asp, goal, items, datetime.now().date())
            if _freeze_target is not None:
                _freeze_origin = asp_id
                _freeze_until = asp["filing_freeze"]["until"]
                asp_idx, asp = _find_aspiration(items, _freeze_target)
                asp_id = _freeze_target

            if "id" not in goal:
                goal["id"] = _allocate_goal_id(asp)
            # Uniqueness guard (): a caller-supplied id can collide
            # with an existing goal in this aspiration — INCLUDING a completed
            # one — the cross-Mind-promotion-injection corruption class that
            # produced two distinct goals both id . Every id-based op
            # (claim / update / complete-by) then targets the FIRST match and
            # silently corrupts the wrong record. _allocate_goal_id returns
            # max-seq+1 (strictly greater than every existing seq), so
            # reassigning through it yields a fresh unique id. Reassign + warn
            # rather than overwrite the colliding record or reject the add.
            existing_ids = {g.get("id") for g in asp.get("goals", []) if g.get("id")}
            if goal["id"] in existing_ids:
                _collided_id = goal["id"]
                goal["id"] = _allocate_goal_id(asp)
                print(
                    f"[daemon add_goal] WARN: goal id {_collided_id!r} already "
                    f"exists in {asp_id}; reassigned to {goal['id']!r} "
                    f"(uniqueness guard, g-115-1544)",
                    file=sys.stderr,
                )

            try:
                _validate_goal(goal)
                # Prose-verification-drift parity (): the daemon
                # _validate_goal subset omits this check that the CLI runs;
                # without it a daemon-added prose-only goal (markers present,
                # verification.checks empty) slips through. ctx routes the
                # firing telemetry to the calling agent.
                _assert_no_prose_drift(goal, ctx=ctx)
                # Structured-check schema parity (). Prose-drift asks
                # whether checks EXIST; this asks whether they can be EVALUATED.
                # A goal passes the first and fails this one whenever it carries
                # a plausible-looking type name that predicate.py cannot dispatch
                # — the shape of 18 of the 19 invalid checks now in the queue.
                _assert_no_invalid_checks(goal, ctx=ctx)
                # Paid-probe cache parity ( / guard-7798): a selector
                # gate whose command the world registered as paid must carry a
                # cache_ttl_minutes of at least its floor. The same module is
                # the CLI half's, and predicate.py applies the floor at
                # evaluation for goals that never pass this seam.
                _assert_paid_probes_cached(goal, ctx=ctx)
                # depends_on/blocked_by parity (). Third instance of
                # the same CLI-only-check orphaning: a goal carrying depends_on
                # with no matching blocked_by is invisible to the selector's
                # sequencing predicate and gets offered as if unblocked.
                _assert_depends_on_consistency(goal, ctx=ctx)
                # intended_agent vocabulary parity (selection-stack review
                # 2026-08-21). Fourth instance: an off-vocab routing hint
                # ("any"/"reducer"/a typo) names nobody, misleads readers,
                # and routes nondeterministically per box.
                _assert_intended_agent_vocab(goal, ctx=ctx)
                _assert_capability_vocab(goal, ctx=ctx)  # 
            except ValueError as e:
                return Response.error(400, "validation_failed", str(e))

            # asp is the same dict object as items[asp_idx] (see _find_aspiration);
            # mutating asp's goals list is sufficient — no rebind needed.
            asp.setdefault("goals", []).append(goal)
            # Recompute progress on APPEND (). add_goal is the main
            # goal-append endpoint and never recomputed; update_goal did, which
            # is why the counter tracked closes correctly while total_goals went
            # stale. Verified 2026-09-07 that add_goal reaches no _recompute_
            # progress indirectly via any helper, so this is a fix, not a
            # double-count. MUST precede _atomic_write_jsonl.
            _recompute_progress(asp)

            # History snapshot BEFORE write so a daemon crash leaves a
            # recoverable copy.
            history.snapshot(live_path, base_dir, agent, summary=f"add-goal {goal['id']}")
            _mark("snapshot")
            _atomic_write_jsonl(live_path, items)
            _mark("write")
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=f"add-goal {goal['id']}",
                             lines_changed=len(items))
            _mark("changelog")
            # Invalidate while the lock is held — keeps the cache flip inside
            # the same critical section as the write. Out-of-lock invalidate
            # leaves a narrow window where a reader can stat the new mtime,
            # miss the size-or-mtime check on a pathological tick collision,
            # and serve stale data. See jsonl-read-modify-write-race.
            _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))
    _mark("unlock")

    # never-success-without-persistence invariant (): the write above
    # returned without raising, but under own-cloud a bare-locked() write can
    # report success while the fenced PUT never reached S3 (stale-mirror /
    # silent no-conflict loss — the 2026-07-14 forensic specimen: HTTP 200,
    # id from a 34h-stale mirror, zero trace in S3). Confirm the goal is in the
    # authoritative store BEFORE the post-write audits (which record blast
    # radius only for goals that persisted) and BEFORE returning success;
    # refuse the false 200 otherwise so the caller retries instead of silently
    # losing the goal. Conservative fail-open (see _verify_goal_persisted): a
    # real success can never become a false failure.
    if not _verify_goal_persisted(live_path, asp_id, goal["id"]):
        print(f"[daemon add_goal] WRITE-LOSS DETECTED: {goal['id']} in {asp_id} "
              f"returned success-shaped but is ABSENT from the authoritative "
              f"store after write (own-cloud silent write-loss, g-115-2208)",
              file=sys.stderr)
        return Response.error(
            500, "write_not_persisted",
            f"add-goal for {goal['id']} did not persist to the authoritative "
            f"store (own-cloud write-loss, g-115-2208); retry the add")
    _mark("verify")

    # Audit bulk override AFTER the goal lands (as add(ctx) does: it records
    # blast radius only for goals that actually persisted). Best-effort:
    # helper never raises.
    if bulk_audit is not None:
        bulk_just, bulk_slots = bulk_audit
        import hashlib as _hashlib
        bulk_token = _hashlib.sha1(
            bulk_just.encode("utf-8", errors="replace")
        ).hexdigest()[:12]
        _audit_bulk_override(
            bulk_token, bulk_just, bulk_slots,
            context={"caller": "aspirations_write.py:add_goal",
                     "goal_id": goal["id"],
                     "asp_id": asp_id,
                     "source": source},
            world_dir=ctx.paths.world,
            agent_name=ctx.paths.agent_name or None,
            session_id=_request_sid(ctx))

    # Phase D.5 (): Routing-audit after main goal persists.
    # Outside the original lock — the audit reads each agent's Self.md and
    # files a separate Investigate goal in asp-115 if a significant mismatch
    # is detected. Fail-open: returns None on any error.
    routing_audit_investigate_id = _file_routing_audit_investigate(ctx, goal)
    _mark("audit")

    response_body: Dict[str, Any] = {
        "ok": True,
        "goal_id": goal["id"],
        "aspiration_id": asp_id,
        "source": source,
        # Full persisted goal — wrappers print this to stdout to match the
        # legacy CLI's `json.dumps(goal, indent=2)` output. Includes daemon-
        # side mutations (category, work_class, intended_agent, origin_signal
        # auto-derive) so the caller sees what actually landed on disk.
        "goal": goal,
    }
    if routing_audit_investigate_id:
        response_body["routing_audit_investigate_id"] = routing_audit_investigate_id
    # Surface advisory warnings on 200 — wrappers (when migrated) can
    # re-emit them to stderr to match the legacy CLI experience.
    #
    # Backfill the goal id first (). Every Phase-A advisory runs
    # BEFORE _allocate_goal_id stamps `goal["id"]`, so each one renders the id
    # it was asked to name as the literal "<unassigned>" — a warning the reader
    # cannot act on without correlating it to stdout by hand. The id exists by
    # the time the response is assembled, so substitute it here rather than
    # reordering the pipeline (advisories run early on purpose: they must not
    # depend on allocation succeeding). Applies to every advisory, not just the
    # verification-outcomes one, because they all share the placeholder.
    # : a rerouted filing MUST be loud. The wrapper re-emits
    # warnings[] to stderr, so this line reaches the caller even when the
    # HTTP 200 body is only skimmed — and it names the lane the caller
    # asked for, the lane the goal landed in, and the reason (outcome 2).
    if _closing_lane_origin is not None:
        warnings = list(warnings or [])
        warnings.append(
            f"CLOSING-LANE REROUTE (g-353-161 / guard-7084): filed into "
            f"{_closing_lane_origin}, a lane with a frozen closing_set; "
            f"goal {goal.get('id', '<unassigned>')} is not a closing-set "
            f"member and carries no rule-2 'WHICH CLOSING-SET OUTCOME "
            f"THIS UNBLOCKS: <goal-id> outcome <n>' line — REROUTED to the "
            f"follow-on lane {asp_id} (not {_closing_lane_origin})")
    # : a freeze that rerouted, or that could not be applied, MUST be
    # loud for the same reason the closing-lane reroute is (warnings[] reaches the
    # caller's stderr through aspirations-add-goal.sh).
    if _freeze_problem:
        warnings = list(warnings or [])
        warnings.append(
            f"FILING-FREEZE NOT APPLIED (g-353-13630): {_freeze_problem}; "
            f"the filing stays in {asp_id}")
    if _freeze_origin is not None:
        warnings = list(warnings or [])
        warnings.append(
            f"FILING-FREEZE REROUTE (g-353-13630): filed into {_freeze_origin}, a "
            f"lane whose filing_freeze runs until {_freeze_until}; goal "
            f"{goal.get('id', '<unassigned>')} is not exempt under that field — "
            f"REROUTED to the Triage Inbox {asp_id} (not {_freeze_origin}). "
            f"Creation is never refused, only routed")
    if warnings:
        _gid = goal.get("id")
        if _gid:
            warnings = [w.replace("<unassigned>", _gid) for w in warnings]
        response_body["warnings"] = warnings
    return Response.json(response_body)


def update_goal(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response

    goal_id = (ctx.query.get("id") or "").strip()
    if not goal_id:
        return Response.error(400, "missing_param", "query parameter 'id' required")
    if not _GOAL_ID_RE.match(goal_id):
        return Response.error(400, "invalid_goal_id", f"expected g-NNN-NN[N[N[N]]], got {goal_id!r}")

    field = (ctx.query.get("field") or "").strip()
    if not field:
        return Response.error(400, "missing_param", "query parameter 'field' required")
    # `field` is treated as a flat top-level key — dotted paths are REJECTED.
    # Mirror of cmd_update_goal's same check in aspirations.py. Pre-fix,
    # a dotted name silently created a LITERAL "verification.outcomes" string
    # key on the goal dict instead of nesting into goal["verification"]
    # ["outcomes"]. For nested writes pass the parent field with full nested
    # JSON; for dotted-path navigation use team-state.py.
    if "." in field:
        return Response.error(
            400, "dotted_field_rejected",
            f"dotted field name {field!r} is not supported by update_goal. "
            f"This endpoint writes flat top-level keys only. To write a "
            f"nested value, pass the parent field with full nested JSON "
            f"(e.g., field=verification value={{\"outcomes\":[...]}}). "
            f"For dotted-path navigation, use team-state.py.",
        )

    # UNKNOWN-FIELD GATE (). Direct sibling of the dotted-path check
    # above — both refuse a name that would silently create a key on the shared
    # goal record that no consumer reads. Measured before the gate: 147 distinct
    # top-level keys across 2,791 live goals, 27 of them strays, including a
    # `precondition_unmet` FIELD (that string is a defer_reason PREFIX) on a goal
    # whose author believed it had been deferred. It never was, and nothing said so.
    #
    # Placed AFTER the dotted check and BEFORE source/agent resolution so a bad
    # field name costs nothing: no path resolution, no gates, no lock.
    if not _is_known_goal_field(field):
        override = _header_override(ctx, "X-Mind-Allow-New-Field")
        if not override:
            return Response.json({
                "error": "unknown_goal_field",
                "gate": "goal-field-allowlist",
                "field": field,
                "message": _unknown_goal_field_error(field),
            }, status=400)
        # Overridden: the write proceeds, but a genuinely new field is now a
        # DELIBERATE act with a justification on the audit ledger rather than a
        # keystroke slip nobody ever sees.
        _log_unstructured_override(
            ctx.paths.world,
            goal_id=goal_id,
            defer_reason_text=f"new goal field {field!r}",
            justification=override,
            agent_name=ctx.paths.agent_name,
            source="daemon:update_goal:allow-new-field",
            which_checks_bypassed=["goal_field_allowlist"],
        )

    source = (ctx.query.get("source") or "world").lower()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", "source must be world or agent")

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    try:
        value = _parse_body_json(ctx.body)
    except (ValueError, json.JSONDecodeError) as e:
        return Response.error(400, "invalid_body", f"body must be JSON value: {e}")

    # : companion outcome_note on a status write — one locked RMW
    # instead of the measured 2-call close ritual (outcome_note PUT, then
    # status PUT: 42/43 completions in a 3d changelog sample were exactly
    # that pair, and on own-cloud each logical write costs ~23x in sync-layer
    # echo versions). For field=status the body MAY be
    # {"value": <status>, "outcome_note": <text>}; unwrap HERE so every gate
    # and cascade below sees the plain status string. Backward-compatible:
    # a bare-string body is untouched, and a dict body for status was
    # previously always an invalid-status refusal, so no caller relied on it.
    companion_note = None
    companion_ledger_evidence = None
    companion_ledger_verdict = None
    companion_progress = None
    companion_commit_sha = None
    if field == "status" and isinstance(value, dict) and "value" in value:
        _cn = value.get("outcome_note")
        if _cn is not None and not isinstance(_cn, str):
            return Response.error(
                400, "invalid_companion",
                f"outcome_note companion on the status write must be a "
                f"string, got {type(_cn).__name__} (goal {goal_id})")
        companion_note = _cn
        # : the writer's half of the §5 candidate ledger row. Shape
        # is validated by gates.candidate_transition.caller_channel inside the
        # lock, and only when a row is due. The CLI twin unwraps the same keys.
        companion_ledger_evidence = value.get("ledger_evidence")
        companion_ledger_verdict = value.get("ledger_verdict")
        # : the APPEND companion for a transition that leaves the
        # goal open (a promote's audit block). Applied last in the lock; a
        # daemon without this key ignores it, so the writer reads the stored
        # goal back (guard-5505).
        from gates.candidate_transition import (
            progress_companion as _ct_progress_companion)
        companion_progress, _cp_err = _ct_progress_companion(
            value.get("progress_note"))
        if _cp_err:
            return Response.error(
                400, "invalid_companion", f"{_cp_err} (goal {goal_id})")
        # : the deliverable sha of a worker's close rides the terminal
        # status write itself. iteration-close.sh used to stamp it in a flush AFTER
        # this write, so the delivery gate in step 9 below never saw it and the
        # close released its dependents on status alone. Validated here so a bad
        # value costs no lock; applied in the lock just before the cascade. A daemon
        # without this key ignores it (guard-5505), and the close's own later stamp
        # then lands the same value, as it did before.
        _csha = value.get("commit_sha")
        if _csha is not None:
            from _delivery_gate import normalize_commit_sha as _norm_commit_sha
            companion_commit_sha, _cs_err = _norm_commit_sha(_csha)
            if _cs_err:
                return Response.error(
                    400, "invalid_companion", f"{_cs_err} (goal {goal_id})")
            if value.get("value") != "completed":
                return Response.error(
                    400, "invalid_companion",
                    f"commit_sha rides only a status=completed write, not "
                    f"{value.get('value')!r} (goal {goal_id})")
        value = value["value"]

    # FIELD PRECONDITION (). A caller that composes the new value
    # from its own earlier read of the field (read -> transform -> replace)
    # cannot close the window between that read and this write from its side:
    # a peer write landing there is overwritten, and no read the caller takes
    # afterwards can see the loss, because the clobbered store is byte-identical
    # to the value it meant to write. X-Mind-Expect-Field-Sha256 carries the
    # sha256 of the text the caller composed from; the compare runs INSIDE the
    # write lock below, the only place it is atomic with the write. Validated
    # here so a malformed hash costs no gate, no path resolution and no lock.
    expect_sha = _header_override(ctx, "X-Mind-Expect-Field-Sha256")
    if expect_sha is not None:
        expect_sha = expect_sha.lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expect_sha):
            return Response.error(
                400, "invalid_expect_sha256",
                "X-Mind-Expect-Field-Sha256 must be 64 hex chars (the sha256 "
                f"of the field's UTF-8 text), got {expect_sha[:80]!r}")

    live_path, base_dir = _resolve_paths(ctx, source)
    agent = _agent_name(ctx)

    # : capped-scan pass warnings collected by the gate chain below
    # (status→completed under a budget-cut cross-repo scan). Merged into
    # `warnings` once the response body is built, so a 200 on a partial census
    # names what was not probed instead of reading as a whole-census pass.
    _gate_scan_warnings: List[str] = []

    # --- Gates (run BEFORE the lock — slow I/O must not hold writers).
    # uncommitted-work fires on status→completed; capability + blocker_ref
    # fire on NARRATIVE defer_reason writes (gates.defer_classifier filters
    # structured prefixes). normalized_ref carries a validated blocker_ref
    # payload from X-Mind-Blocker-Ref so the in-lock cascade can persist
    # it without re-parsing the header. cap_block_for_layer_d carries the
    # capability-gate result when the gate blocked AND suggested an Unblock
    # — the Layer-D filing below runs under a brief, dedicated lock around
    # the aspirations.jsonl write so the suggested action lands atomically
    # with the defer refusal.
    gate_resp, normalized_ref, cap_block_for_layer_d = (
        _run_update_goal_gates(ctx, goal_id, field, value,
                               scan_warnings=_gate_scan_warnings)
    )
    if gate_resp is not None:
        # PR 7j Layer-D auto-Unblock filing — mirror of aspirations.py
        # cmd_update_goal. Fires ONLY when the capability
        # gate blocked AND emitted a suggestion; other refusals (uncommitted,
        # blocker_ref_invalid, blocker_ref_required) propagate the 400 as-is.
        # Takes the aspirations.jsonl lock for the duration of dedup + write
        # only — the gate evaluation itself already ran pre-lock, so the
        # critical section here is short. The original defer_reason write is
        # NEVER committed (the original goal stays pending); only the new
        # Unblock goal is persisted, queueing the action the agent should
        # perform instead. The response body then carries filed_unblock_id
        # so the wrapper / caller can surface it without a second read.
        if cap_block_for_layer_d is not None:
            try:
                with file_locks.locked(live_path):
                    items = _read_jsonl(live_path)
                    original_found = _find_goal(items, goal_id)
                    original_asp = (
                        original_found[2] if original_found is not None
                        else None
                    )
                    filed_id, filing_status, routing_strategy = (
                        _file_unblock_inline(
                            items,
                            original_goal_id=goal_id,
                            gate_result=cap_block_for_layer_d,
                            original_asp=original_asp,
                            agent_dir=ctx.paths.agent,
                            route=lambda g: _route_new_goal(ctx, g, source),
                            other_live=_other_queue_live(ctx, source),
                        )
                    )
                    if filed_id is not None:
                        history.snapshot(
                            live_path, base_dir, agent,
                            summary=(f"defer-gate filed Unblock {filed_id} "
                                     f"for {goal_id}"),
                        )
                        _atomic_write_jsonl(live_path, items)
                        changelog.append(
                            base_dir, agent, live_path, "edit",
                            summary=(f"defer-gate filed Unblock {filed_id} "
                                     f"for {goal_id}: {filing_status}"),
                            lines_changed=len(items),
                        )
                        _jsonl_cache().invalidate(live_path)
            except OSError as e:
                # Fail-open: filing the audit goal is best-effort. The
                # original refusal still stands — the user gets the 400.
                filed_id = None
                filing_status = f"add-goal write failed: {e}"
                routing_strategy = None

            # Telemetry: Layer-D firing (mirror of aspirations.py cmd_update_goal).
            # Only the success case emits "block" — when filing was skipped
            # (existing Unblock found, no target asp, validation error), the
            # gate still refused but the routing decision is informational.
            matches = cap_block_for_layer_d.get("matches") or []
            first = matches[0] if matches else {}
            if filed_id is not None:
                _gate_log_layer_d(
                    ctx,
                    filed_id=filed_id,
                    original_goal_id=goal_id,
                    matched_capability={
                        "skill": first.get("skill"),
                        "matched_keyword": first.get("matched_keyword"),
                        "row": first.get("row"),
                    },
                    routing_strategy=routing_strategy,
                )

            # Mutate the response body in place so the wrapper sees
            # filing_status without an extra round-trip. The 400 is preserved.
            try:
                body = json.loads(gate_resp.body.decode("utf-8"))
            except Exception:
                body = {}
            body["filed_unblock_id"] = filed_id
            body["unblock_filing_status"] = filing_status
            body["unblock_routing_strategy"] = routing_strategy
            gate_resp = Response.json(body, status=400)
        return gate_resp

    # === PR 7i pre-lock status guards ===
    # Pure-on-input checks (no goal state needed) fail fast before the lock.
    # Guards that need goal.recurring / goal.status remain inside the lock.
    #
    # Superseded direct-set block. THIS is the live path (the running daemon
    # serves it); core/scripts/aspirations.py cmd_update_goal carries the
    # mirror, and the two message texts must be changed TOGETHER — a fix to
    # the CLI copy alone is inert in production (guard-984: the daemon
    # imported its module at startup and does not reload, so a green test
    # suite is not evidence the message a caller sees has changed).
    # Deliberately no line numbers here: the reference this comment used to
    # carry had drifted, and so had the one in 's own description —
    # grep the `value == "superseded"` guard in cmd_update_goal instead.
    # superseded transitions go through the intent-satisfaction evidence gate
    # in aspirations-complete-intent.sh — never via direct update-goal.
    #
    # CANDIDATE CARVE-OUT (, B1c): §2's transition table (BINDING,
    # goal-intake-management.md) has a `candidate -> superseded` row (grooming
    # MERGE), so the table gate is the authoritative check for candidate
    # prev-status and this blanket refusal applies to every OTHER prev-status
    # only. The prev read is pre-lock, but this is a REFUSAL gate whose
    # fail-safe is the in-lock table guard (below, PR 7i in-lock section): a
    # peer transition that this stale read would misread can only make the
    # in-lock guard run a DIFFERENT (also table-checked) row, never an
    # ungated write. See the in-lock guard for the authoritative form.
    _prev_status_for_superseded_guard: Optional[str] = None
    if field == "status" and value == "superseded":
        try:
            _prev_items = _read_jsonl(live_path)
            _prev_found = _find_goal(_prev_items, goal_id)
            if _prev_found is not None:
                _prev_status_for_superseded_guard = (
                    _prev_found[2]["goals"][_prev_found[1]].get("status"))
        except Exception:                       # noqa: BLE001
            _prev_status_for_superseded_guard = None  # conservative: refuse
        if _prev_status_for_superseded_guard != "candidate":
            return Response.error(
                400, "invalid_status_transition",
                _superseded_direct_set_message(goal_id),
            )

    # X-Mind-Blocker-Ref parsing for status=blocked writes. The header is
    # request-level (not goal-state), so we parse + validate it pre-lock and
    # carry the result into the lock for the requirement check and the
    # persist cascade. blocker_ref_for_blocked_status is None when no header
    # was supplied; the in-lock requirement check then looks for alternative
    # evidence (existing blocker_ref or non-empty blocked_by).
    blocker_ref_for_blocked_status: Optional[Dict[str, Any]] = None
    if field == "status" and value == "blocked":
        ref_header = _header_override(ctx, "X-Mind-Blocker-Ref")
        if ref_header:
            ok, parsed = _validate_blocker_ref(ref_header)
            if not ok:
                return Response.error(
                    400, "blocker_ref_invalid",
                    f"--blocker-ref validation failed on {goal_id}: {parsed}",
                )
            # Door B credential-enumeration check () — RAW header,
            # same reason as the defer site above.
            cred_err = _credential_enum_guard(ctx, goal_id, ref_header,
                                              "status=blocked")
            if cred_err is not None:
                return cred_err
            blocker_ref_for_blocked_status = parsed

    # Warnings collected during the write — surfaced on the 200 response so
    # wrappers can re-emit to stderr (matches add_goal). Pure-logic advisories
    # only here; gates that block live in _run_update_goal_gates above.
    warnings: List[str] = list(_gate_scan_warnings)

    # Goal-title standard (owner directive 2026-12-10), on a TITLE write only: a
    # rule added after the fact must not wedge pre-existing records out of
    # unrelated writes (guard-2475). Pre-lock, as every refusal here; warn-only
    # until core/config/goal-titles.yaml lists a rule in refuse_rules.
    if field == "title":
        _gt = _goal_title_check(
            ctx, value, source=source, site="update-goal", goal_id=goal_id,
            exclude_id=goal_id, override=_header_override(ctx, "X-Mind-Override-Title"))
        if _gt.get("refuse"):
            return _goal_title_refusal(_gt)
        if _gt.get("message"):
            warnings.append(_gt["message"])

    # Capability-absence advisory (). MIRROR of the CLI-side advisory
    # in core/scripts/aspirations.py cmd_update_goal — guard-742: this logic
    # lives on BOTH sides, keep them in sync or it is half-applied.
    #
    # THIS is the live half. aspirations-update-goal.sh is DAEMON-ONLY (no CLI
    # fallback since the 2026-05-14 cutover), so every agent write lands here;
    # the CLI entry serves only the rb-428 sweeps, which invoke aspirations.py
    # directly as a subprocess. Wiring the CLI alone would have produced an
    # advisory that never fires on the path that matters — the same defect this
    # goal exists to fix, since exhaustive-search-gate (5 firings, all noop) and
    # verify-before-assuming-gate (0 firings) are inert for exactly that reason.
    #
    # Appending to `warnings` rather than printing is what makes it REACHABLE:
    # daemon stderr goes to the daemon log, not to the caller, but the wrapper
    # re-emits resp["warnings"] to stderr (aspirations-update-goal.sh),
    # which does reach the model.
    if field in ("defer_reason", "description", "outcome_note"):
        try:
            from _capability_absence_patterns import advise as _cap_advise
            _cap_msg = _cap_advise(value, field=field, goal_id=goal_id)
            if _cap_msg:
                warnings.append(_cap_msg)
        except Exception:
            pass  # advisory must never break a durable write

    # Defer-target existence advisory (). Same twin shape as the
    # capability-absence advisory directly above, and THIS is the live half for
    # the same reason: a version of this check that lived only in
    # core/scripts/aspirations.py emitted nothing through the wrapper on an
    # end-to-end probe (guard-742/guard-2323 re-derived by measurement).
    #
    # Fires on the FIELD, deliberately NOT on `_is_narrative_defer`. That
    # predicate is False for every STRUCTURED_DEFER_PREFIXES value, and
    # structured defers are where dependency ids live: measured 2026-08-22, of
    # the 79 non-terminal defers citing a goal id, 79 were structured and 0 were
    # narrative. Gating on it would have fired on zero of the real population
    # while reviewing as correct — the guard-1802 class.
    #
    # Advisory, never a refusal: of 51 cited ids resolving nowhere, 41 still
    # have a world-surface footprint and 20 appear in committed framework files,
    # so the citations were mostly RIGHT and the store lost the records.
    # Refusing would block correct writes to punish a defect elsewhere.
    if field == "defer_reason" and value not in (None, ""):
        try:
            from gates.defer_target_existence import (
                evaluate as _defer_target_eval,
                sources_for as _defer_target_sources,
            )
            _dt = _defer_target_eval(
                goal_id, value,
                _defer_target_sources(ctx.paths.world, ctx.paths.agents_root),
            )
            if _dt.get("message"):
                warnings.append(_dt["message"])
        except Exception:
            pass  # advisory must never break a durable write

    # Defer-names-goal advisory (): warn when a precondition_unmet
    # defer names another goal id as a dependency. The cycle checker cannot see
    # a wait written as prose — it reads blocked_by edges. Advisory only; never
    # refuses. The writer may have a reason to keep the wait as prose (e.g., the
    # dependency is a PR, not a goal; or the goal is being decomposed).
    if field == "defer_reason" and value not in (None, ""):
        try:
            from gates.defer_names_goal import evaluate as _names_goal_eval, goal_index_for as _names_goal_index
            # : pass the live goal index so the gate can detect the
            # cross-field wait cycle (A's prose defer names B; B's blocked_by
            # already holds A). The index read is the same store enumeration the
            # sibling defer_target_existence advisory uses. If it fails, the gate
            # degrades to its original prose-wait advisory — never a refusal.
            _ng_index = _names_goal_index(ctx.paths.world, ctx.paths.agents_root)
            _ng = _names_goal_eval(goal_id, value, _ng_index)
            if _ng.get("message"):
                warnings.append(_ng["message"])
        except Exception:
            pass  # advisory must never break a durable write

    # Routing-target advisories () — the non-refusing half of the
    # Layer-0 gate in _run_update_goal_gates. Recomputed rather than threaded
    # through the gate's return tuple: evaluate() is pure in
    # (goal_id, text, goal, world_dir), so a second call cannot diverge from the
    # first, and this keeps the file's own architecture intact (blocking gates
    # pre-lock, advisories here). It takes no goal record — see the gate module. A refusal already returned 400 upstream, so
    # anything reaching this point advises only.
    if field == "defer_reason" and value not in (None, ""):
        try:
            from gates.defer_routing_target import evaluate as _routing_eval2
            _rt2 = _routing_eval2(goal_id, value, world_dir=ctx.paths.world)
            for _adv in (_rt2.get("advisories") or []):
                warnings.append(_adv)
        except Exception:
            pass  # advisory must never break a durable write

    # Self-artifact advisory ( outcome 4): a defer naming a
    # standing-grant action with no probe cited is asked WHY NOT NOW. Same
    # recompute-here architecture as the routing-target advisories above; the
    # refusal already ran in Layer 0b, so this call only ever advises.
    if field == "defer_reason" and value not in (None, ""):
        try:
            from gates.defer_self_artifact import evaluate as _self_eval2
            for _adv in (_self_eval2(goal_id, value).get("advisories") or []):
                warnings.append(_adv)
        except Exception:
            pass  # advisory must never break a durable write

    # Structured-check schema on the verification-EDIT path — PRE-LOCK by
    # . This ran INSIDE the lock until 2026-08-08, violating this
    # function's own rule at the top ("Gates (run BEFORE the lock — slow I/O
    # must not hold writers)"). _check_schema_eval -> classify() ->
    # predicate.evaluate() reaches the subprocess calls of
    # core/scripts/predicate.py: command_succeeds and
    # metric_threshold (an arbitrary shell command, up to MAX_COMMAND_TIMEOUT
    # =120s each), plus resolve_after_ref (git show),
    # vcs_commits_since (git), and the pull-request checks (`gh pr view` — a NETWORK
    # round-trip to GitHub). Measured on the two shell handlers alone: a
    # command_succeeds check at timeout_seconds=20 cost 20.0s + 20.0s = 40.0s
    # of lock-held subprocess, and at the 120s ceiling one verification edit
    # held world/aspirations.jsonl for up to 240s — blocking EVERY agent's
    # goal write fleet-wide for that duration. The cost is doubled BY
    # CONSTRUCTION, not incidentally: a no-regression policy must compare
    # before against after, so it pays the command cost twice.
    #
    # THE ASYMMETRY THAT MAKES THIS SAFE. `new` needs NO goal load at all —
    # check_schema.evaluate reads only goal["verification"]["checks"], so a
    # synthetic {"verification": value} is byte-equivalent to the old
    # candidate-overlay and carries ZERO TOCTOU. Only `cur` needs the stored
    # record, and reading it unlocked is a BENIGN race in one direction only:
    # a stale `cur` can list FEWER pre-existing invalid checks than the goal
    # really has, which can only make `introduced` larger — i.e. the gate
    # errs toward refusing, never toward wrongly admitting a regression. It
    # cannot produce a false PASS.
    if field == "verification":
        try:
            _pre_items = _read_jsonl(live_path)
            _pre_found = _find_goal(_pre_items, goal_id)
        except Exception:
            _pre_found = None  # fail-open: the in-lock 404 below is authoritative
        if _pre_found is not None:
            _pre_goal = _pre_found[2]["goals"][_pre_found[1]]
            cur = _check_schema_eval(_pre_goal, meta_dir=ctx.paths.meta,
                                     agent_name=ctx.paths.agent_name or None)
            new = _check_schema_eval({"verification": value},
                                     meta_dir=ctx.paths.meta,
                                     agent_name=ctx.paths.agent_name or None)
            sig = lambda r: {(c["type"], c["reason"]) for c in r["invalid"]}  # noqa: E731
            introduced = sig(new) - sig(cur)
            if introduced:
                return Response.error(
                    400, "validation_failed",
                    new["message"] + "\n  (verification edit refused: it "
                    f"introduces {len(introduced)} NEW schema-invalid check(s). "
                    "Pre-existing invalid checks on this goal are not blocking "
                    "this edit — only the new one(s) are.)")
            if new["warning"]:
                import sys  # local-import convention (see _assert_no_prose_drift)

                print(f"[daemon] {new['warning']}", file=sys.stderr)

            # Paid-probe cache gate on the same edit ( / guard-7798).
            # INTRODUCED-ONLY, never retroactive: a defer or release write that
            # carries the whole verification object over a goal that already holds
            # an uncached entry must still land. Reuses _pre_goal above, so the
            # common case costs no second read of the store.
            _pp = _paid_probe_introduced(
                _pre_goal, {"verification": value}, meta_dir=ctx.paths.meta,
                agent_name=ctx.paths.agent_name or None)
            if _pp["warning"]:
                import sys  # local-import convention (see _assert_no_prose_drift)

                print(f"[daemon] {_pp['warning']}", file=sys.stderr)
            if _pp["would_block"]:
                return Response.error(400, "validation_failed", _pp["message"])

    # fire_when is the other field the selector evaluates on every pass; its edit
    # gets the same introduced-only check (). Rare field, so it reads for
    # itself rather than widening the verification block above.
    if field == "fire_when":
        try:
            _fw_found = _find_goal(_read_jsonl(live_path), goal_id)
        except Exception:
            _fw_found = None  # fail-open: the in-lock 404 below is authoritative
        if _fw_found is not None:
            _pp = _paid_probe_introduced(
                _fw_found[2]["goals"][_fw_found[1]], {"fire_when": value},
                meta_dir=ctx.paths.meta, agent_name=ctx.paths.agent_name or None)
            if _pp["warning"]:
                import sys  # local-import convention (see _assert_no_prose_drift)

                print(f"[daemon] {_pp['warning']}", file=sys.stderr)
            if _pp["would_block"]:
                return Response.error(400, "validation_failed", _pp["message"])

    _cwb_obs = None   # : set in-lock on a real status->completed, recorded post-write
    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)

            # Cross-call goal-count census (). REPORT ONLY — this
            # block can never refuse the write, and the whole call is wrapped
            # fail-open because a census must not abort the fleet's hot write
            # path. It compares THIS read against the count persisted by the
            # previous successful write, which is the only place a SHORT BUT
            # WELL-FORMED read is visible: an in-call before/after check reads
            # the same short `items` the write uses and conserves perfectly.
            # Logged only on the anomalous branch, mirroring field-shrink-guard
            # — a noop-heavy spool would cost every agent on every write.
            _census_observed = None
            # This module has NO module-level `import sys` — it imports sys
            # PER FUNCTION by convention (10 local imports). update_goal's own
            # two sit inside conditionals, so `sys` is unbound here on any path
            # where those branches did not fire. Binding it OUTSIDE the try is
            # deliberate: the except handler below also writes to sys.stderr,
            # so an unbound name would raise INSIDE the fail-open handler and
            # propagate out of this block — aborting the write this census
            # exists to observe. Caught pre-ship by checking the import scope
            # rather than trusting that a neighbouring line's `sys.stderr`
            # proves the name is in scope at mine.
            import sys  # local-import convention (see _assert_no_prose_drift)
            try:
                _census_observed = _census_count_goals(items)
                _census = _census_eval(_census_observed,
                                       _census_expected(base_dir))
                if _census["anomalous"]:
                    _gate_log.log(
                        "goal-count-census",
                        "pass",          # report-only stage: evaluated, allowed
                        caller="daemon:update_goal",
                        trigger_matched=_census["decision_path"],
                        payload=goal_id,
                        extra={"observed": _census["observed"],
                               "expected": _census["expected"],
                               "delta": _census["delta"],
                               "field": field},
                        meta_dir=ctx.paths.meta,
                        agent_name=ctx.paths.agent_name,
                    )
                    print(f"[daemon] {_census['message']}", file=sys.stderr)
            except Exception as _census_err:      # noqa: BLE001 - fail-open
                print(f"[daemon] goal_count_census skipped: {_census_err}",
                      file=sys.stderr)

            found = _find_goal(items, goal_id)
            if found is None:
                return Response.error(404, "goal_not_found",
                                      f"Goal {goal_id} not found in any aspiration ({source})")
            asp_idx, goal_idx, asp = found

            # Field precondition (; header validated pre-lock).
            # Compared against THIS locked read, before any validation or
            # cascade, so a refusal writes nothing at all. An absent field
            # hashes as the empty string, matching a caller that read None.
            if expect_sha is not None:
                _cur = asp["goals"][goal_idx].get(field)
                if _cur is not None and not isinstance(_cur, str):
                    return Response.error(
                        409, "field_precondition_failed",
                        f"{field} on {goal_id} holds a non-text value "
                        f"({type(_cur).__name__}); a field-sha256 precondition "
                        "applies only to text fields. NOTHING WAS WRITTEN.")
                _cur_sha = hashlib.sha256(
                    (_cur or "").encode("utf-8")).hexdigest()
                if _cur_sha != expect_sha:
                    return Response.error(
                        409, "field_precondition_failed",
                        f"refusing to write {field} on {goal_id}: it changed "
                        f"since the caller read it (expected sha256 "
                        f"{expect_sha[:12]}..., stored {_cur_sha[:12]}..., "
                        f"stored length {len(_cur or '')}). NOTHING WAS "
                        "WRITTEN - re-read the field and recompose.")

            # Validate against a candidate state BEFORE mutating the canonical
            # record. _read_jsonl currently returns a fresh list, so a mutate-
            # then-error-return is safe — items goes out of scope undisturbed.
            # If _read_jsonl ever switches to returning the cached reference
            # (jsonl_cache.get explicitly returns the shared copy by contract),
            # the old mutate-first form would leak partial state into the
            # cache on the early-return path. Validating first removes that
            # entire failure mode regardless of which read shape is in use.
            if field == "status":
                candidate = dict(asp["goals"][goal_idx])
                candidate[field] = value
                try:
                    _validate_goal(candidate)
                except ValueError as e:
                    return Response.error(400, "validation_failed", str(e))

            # : plan the re-point of a decomposed parent's live
            # dependents on the same validate-before-mutate footing, so a
            # refusal writes nothing. Applied in step 9, ahead of the strip.
            # Twin of the CLI's cmd_update_goal; both call _decomposed_dependents.
            _decomp_plan = None
            if field == "status" and value == "decomposed":
                _decomp_plan = _decomposed_dependents.plan(items, goal_id)
                if _decomp_plan["refuse"]:
                    return Response.error(409, "decomposed_dependents_unrepointable",
                                          _decomp_plan["message"])

            goal = asp["goals"][goal_idx]

            # : a session whose claim was taken over used to learn
            # nothing here and keep working. This is the earliest point at
            # which the displaced Body reliably touches the daemon, so it is
            # where it finds out. Appended to `warnings` (not printed) because
            # daemon stderr goes to the daemon log while the wrapper re-emits
            # resp["warnings"] to the caller's stderr -- the reachability the
            # stderr-only take-over log never had.
            _disp = _displaced_claim_warning(ctx, goal, goal_id)
            if _disp:
                warnings.append(_disp)

            # Prose-verification-drift on description / verification edits
            # (): the add path validates via _assert_no_prose_drift,
            # but the description / verification edit path does not — catch
            # post-add prose injection here. Build the post-write candidate
            # (new value overlaid on the current goal) and re-use the shared
            # gate so a goal whose description gains the markers without a
            # structured verification.checks is rejected. Scoped to these two
            # fields so status / other edits on a legacy drift goal are not
            # retroactively blocked.
            if field in ("description", "verification"):
                candidate = dict(goal)
                candidate[field] = value
                pv = _prose_verification_eval(
                    candidate, meta_dir=ctx.paths.meta,
                    agent_name=ctx.paths.agent_name or None,
                )
                if pv["would_block"]:
                    return Response.error(400, "validation_failed", pv["message"])

            # Structured-check schema on the verification-EDIT path (),
            # under a NO-REGRESSION policy rather than the ADD path's flat refusal.
            #
            # The difference is forced by the live queue, not by taste. 19 of 29
            # structured checks on open world goals are already schema-invalid. A
            # flat refusal here would mean that editing `verification.outcomes` on
            # any of those 19 goals -- an edit that touches nothing wrong -- fails
            # validation until someone first repairs a check they did not come to
            # touch. That converts a filing-time validator into a blocker on
            # unrelated live work, which is the one outcome that would get this
            # gate turned off.
            #
            # So the test is DIRECTIONAL: block only when the edit makes the
            # invalid set WORSE than what the goal already carried. Fixing checks
            # passes, leaving them alone passes, adding a new broken one does not.
            # Signatures are (type, reason) pairs so a re-ordered checks list is
            # not mistaken for a regression.
            #
            # THE EVALUATION ITSELF NOW RUNS PRE-LOCK () — see the
            # `if field == "verification":` block just above the `try:` that
            # opens this lock. It stays OUT of here permanently: classify()
            # shells out at five sites in predicate.py, one of them a network
            # call to GitHub, and holding this lock across that blocks every
            # agent's goal write fleet-wide. Do NOT move it back in for the
            # convenience of having `goal` already loaded — `new` needs no goal
            # at all, and a pre-lock `cur` can only err toward refusing.

            # === PR 7i in-lock status guards ===
            # Guards that need goal state run AFTER the goal load and BEFORE
            # any mutation. Order mirrors cmd_update_goal: cross-lane TAKEOVER
            # first, recurring-completed second, blocker-ref requirement third.

            # === candidate transition table (, B1c) ===
            # AUTHORITATIVE form of the §2 transition table (goal-intake-
            # management.md, BINDING) for this path. MIRROR of the in-lock
            # guard in core/scripts/aspirations.py cmd_update_goal
            # (guard-742/2323); both call the same gates.candidate_transition
            # module — a second CALL SITE, never a second copy of the policy.
            #
            # INSIDE the lock against the locked goal read: the table is
            # keyed on the STORED prev status, and a pre-lock read would race
            # a peer write. Fail-closed by construction: if the table cannot
            # be evaluated, the write is refused rather than silently passing
            # an ungated candidate (the hole  was filed to close).
            # Invalid statuses never reach here — the candidate-state
            # _validate_goal above already refused them.
            #
            # _ct_row_due defers the §5 ledger append to the commit site
            # below: a row is written ONLY for a transition whose store write
            # actually committed (a refusal or a failed write leaves no row).
            # The pre-lock superseded carve-out (above) defers to this guard
            # for the candidate row; this is the check it names.
            _ct_row_due = None
            if field == "status":
                from gates.candidate_transition import (
                    evaluate as _ct_eval, append_ledger as _ct_ledger,
                    caller_channel as _ct_channel)
                _ct = _ct_eval(goal.get("status"), value)
                if not _ct["allowed"]:
                    return Response.error(
                        400, "candidate_transition_forbidden", _ct["message"])
                if _ct["ledger"]:
                    _eff_note = (companion_note if companion_note is not None
                                 else goal.get("outcome_note"))
                    # : the writer may name its verdict and stamp its
                    # own evidence (promoted_by); one shared validator, both
                    # paths.
                    _cc_verdict, _cc_evidence, _cc_err = _ct_channel(
                        value, companion_ledger_evidence,
                        companion_ledger_verdict)
                    if _cc_err:
                        return Response.error(
                            400, "invalid_ledger_channel", _cc_err)
                    # P5 (2026-11-29): a promote names its promoter and its
                    # reason. MIRROR of cmd_update_goal's call (guard-742). The
                    # owner's own context reads the caller's X-Mind-Agent
                    # header, never ctx.paths.agent_name, which falls back to the
                    # first agent when the header is absent.
                    if value == "pending":
                        from gates.candidate_transition import (
                            promote_check as _ct_promote_check)
                        from gates.origin_signal import (
                            world_user_context as _ct_owner_context)
                        _cc_evidence, _pc_err = _ct_promote_check(
                            goal, _cc_evidence, companion_progress,
                            _ct_owner_context(
                                source,
                                (ctx.headers.get("x-mind-agent") or "").strip()),
                            owner_proof=_owner_proof(ctx))
                        if _pc_err:
                            return Response.error(
                                400, "candidate_promote_refused", _pc_err)
                    _ct_row_due = {
                        "verdict": _cc_verdict or _ct["verdict"],
                        "new_status": value,
                        "agent": agent or "unknown",
                        "evidence": {"outcome_note": _eff_note,
                                     **_cc_evidence,
                                     **({"progress_note": companion_progress}
                                        if companion_progress is not None
                                        else {})},
                        "ledger": _ct_ledger,
                    }

            # The priority door (): a HIGH priority write on a
            # candidate takes the §2 candidate -> pending row in this same
            # locked write (goal-intake-management.md §3a: HIGH is never parked).
            # The decision is gates.candidate_transition.priority_route. MIRROR
            # of cmd_update_goal in core/scripts/aspirations.py (guard-742/2323).
            # The status and the ledger row land with the priority, so a refusal
            # further down leaves neither.
            _pr = None
            if field == "priority":
                from gates.candidate_transition import (
                    priority_route as _ct_priority_route,
                    append_ledger as _ct_ledger)
                _pr = _ct_priority_route(
                    goal.get("status"), goal.get("priority"), field, value)
                if _pr["promote"]:
                    _ct_row_due = {
                        "verdict": _pr["verdict"],
                        "new_status": _pr["status"],
                        "agent": agent or "unknown",
                        "evidence": _pr["evidence"],
                        "ledger": _ct_ledger,
                    }

            # AUTHORITATIVE superseded direct-set recheck (, B1c).
            # The pre-lock form above is a fail-fast copy keyed on a PRE-LOCK
            # prev-status read; a peer write landing between that read and
            # this lock (e.g. a grooming promote: candidate -> pending) would
            # otherwise let a pending -> superseded write pass BOTH checks,
            # because the table gate only applies to candidate prev-status.
            # The original blanket guard was state-independent and therefore
            # race-free — this recheck restores that property against the
            # LOCKED read, scoped to the candidate carve-out: candidate prev
            # is owned by the table gate above (the §2 merge row), every
            # other prev-status keeps the blanket refusal. The message text
            # is shared with the pre-lock form via
            # _superseded_direct_set_message (one copy, not two).
            if (field == "status" and value == "superseded"
                    and goal.get("status") != "candidate"):
                return Response.error(
                    400, "invalid_status_transition",
                    _superseded_direct_set_message(goal_id),
                )

            # Cross-lane / cross-BODY TAKEOVER guard (). MIRROR of
            # cmd_update_goal in core/scripts/aspirations.py (the guard sitting
            # directly above its recurring-completed block). guard-742: this
            # logic lives on BOTH sides — keep them in sync or it is
            # half-applied.
            #
            # THIS SIDE IS THE LIVE PATH AND HAD NO TAKEOVER GUARD AT ALL until
            # . `aspirations-update-goal.sh` is a daemon-only wrapper
            # (no CLI fallback since the 2026-05-14 cutover), so every wrapper
            # write lands HERE — while the only takeover guard in the system sat
            # in cmd_update_goal, which the wrapper never reaches. The CLI-side
            # comment asserting a mirror "in the PR 7i in-lock block" described
            # a mirror that did not exist; measured 2026-08-06, when
            # `_routes_away_from` had exactly one call site in this file, inside
            # claim(). That asymmetry is the whole mechanism of the 2026-08-05
            # incident: claim() REFUSED the goal and the very next
            # update-goal write LANDED, because the refusal and the write were
            # enforced by different code and only one of them existed on the
            # path the wrapper takes.
            #
            # THREE conditions, any one refuses. The SID condition is PRIMARY:
            # a worker Body and its reducer are BOTH `alpha`, so an agent-name
            # comparison is FALSE for the two-body collision and only the
            # session id separates them (foxtrot, 2026-08-06 09:11).
            #
            # SCOPE IS DELIBERATELY NARROW — takeover only (status->in-progress,
            # claimed_by). Do NOT widen to all status writes: the rb-428 sweeps
            # mutate foreign-lane goals BY DESIGN (skipped / completed /
            # defer_reason / lastAchievedAt), and a blanket cross-lane refusal
            # breaks every one of them (the  over-fix trap).
            if ((field == "status" and value == "in-progress")
                    or field == "claimed_by"):
                _caller = _agent_name(ctx)
                _req_sid = (ctx.query.get("sid") or "").strip() or None
                _held_by = goal.get("claimed_by")
                _held_sid = goal.get("claimed_by_sid")
                _intended = goal.get("intended_agent")
                _xl = (ctx.query.get("cross_lane") or "").strip() or None

                # MISSING-SID SEMANTICS — the two missing-sid cases are NOT
                # symmetric, and collapsing them is how this guard would end up
                # bypassable. Stated explicitly because the fail direction is a
                # real trade, not an oversight to be rediscovered later.
                #
                #   STORED sid absent (`claimed_by_sid` unset) -> ABSTAIN.
                #     Pre- records legitimately carry no claim sid (see
                #     _completed_by_sid). Refusing them would wedge real work to
                #     close a hole, so the sid axis simply does not vote.
                #
                #   REQUEST sid absent while a STORED one exists -> REFUSE.
                #     This is the bypass vector, not an abstention: if the guard
                #     goes quiet whenever the caller omits `sid`, then unsetting
                #     MIND_SID defeats it entirely. claim() reached the same
                #     conclusion the hard way — its case 5b (-b) had
                #     previously ALLOWED a no-sid claim, "which left the guard
                #     bypassable by omitting a param". The holder demonstrably
                #     had a sid, so a caller writing over it should too.
                #
                # Residual cost, named rather than hidden: when NEITHER side has
                # a sid, a same-agent two-body collision is undetectable here and
                # PASSES. Cross-AGENT collisions need no sid and are still caught
                # by _agent_conflict. The refusal is loud and carries the
                # cross_lane override, so a hook-timeout that drops MIND_SID
                # surfaces as a clear message with an escape hatch rather than as
                # silent corruption.
                _sid_conflict = bool(_held_sid and _req_sid
                                     and _held_sid != _req_sid)
                _sid_unprovable = bool(_held_sid and not _req_sid)
                _agent_conflict = bool(_held_by and _held_by != _caller)
                # The LANE axis does not vote on the claim's own HOLDER
                # (). A holder got there through claim(), whose lane
                # check can GRANT (the reallocation exemption, , and
                # the audited cross_lane override), and this axis can express
                # neither, so it re-refused a lane decision claim() had already
                # made. Measured 2026-09-23: bravo claimed  with
                # cross_lane at 05:05:54, this axis refused the Phase 4
                # in-progress write, and a SECOND ledger row for the same
                # decision landed at 05:08:22. On an exempt claim the same
                # refusal forces the first ledger row a routine rescue must
                # never write (guard-4817). "Holds" is proven through the sid
                # axis, so omitting the sid can never reach this abstention.
                _holds_claim = bool(_held_by and _held_by == _caller
                                    and not _sid_conflict
                                    and not _sid_unprovable)
                _lane_conflict = (not _holds_claim
                                  and _routes_away_from(_intended, _caller))

                if (_sid_conflict or _sid_unprovable
                        or _agent_conflict or _lane_conflict):
                    if not _xl:
                        # REASON ORDER != CHECK ORDER, deliberately. All three
                        # conditions refuse; this picks which one to NAME. The
                        # agent fact is named first because the sid wording
                        # ("two Bodies of X") is only TRUE when the holder and
                        # the caller are the same agent — on a cross-agent
                        # takeover both axes differ, and naming the sid there
                        # would assert a two-body collision that is not
                        # happening, sending the next reader after the wrong
                        # mechanism entirely.
                        if _agent_conflict:
                            _why = (f"claimed by '{_held_by}' but the caller "
                                    f"is '{_caller}'")
                        elif _sid_conflict:
                            _why = (f"held by session '{_held_sid}' but this "
                                    f"request is session '{_req_sid}' — two "
                                    f"Bodies of '{_caller}'")
                        elif _sid_unprovable:
                            _why = (f"held by session '{_held_sid}' but this "
                                    f"request carries NO session id, so it "
                                    f"cannot be shown to be the same Body of "
                                    f"'{_caller}'")
                        else:
                            _why = (f"routed to '{_intended}' but the caller "
                                    f"is '{_caller}'")
                        _at = goal.get("claimed_at") or "an unrecorded time"
                        return Response.error(
                            400, "takeover_refused",
                            f"Goal {goal_id} is {_why} (claimed at {_at}). "
                            f"Refusing the TAKEOVER write (field={field}). "
                            f"Pass cross_lane=<justification> to override "
                            f"(logged to override-bypass-ledger.jsonl). "
                            f"Non-takeover cross-lane writes (skipped / "
                            f"completed / defer_reason) are unaffected.")
                    _audit_cross_lane_claim_inline(
                        ctx, goal_id=goal_id, agent_claiming=_caller,
                        intended_agent=(
                            f"{_held_by or _intended or 'unknown'}@{_held_sid}"
                            if (_sid_conflict or _sid_unprovable)
                            else (_held_by or _intended or "unknown")),
                        justification=_xl,
                        category=goal.get("category"),
                        title=goal.get("title"))
            #
            # Recurring + completed block (mirror of cmd_update_goal lines
            # 1779-1784). Recurring goals run perpetually — closing one as
            # completed is LLM drift. Use complete-by for cycle tracking, or
            # set recurring=false first to permanently retire it.
            if (field == "status" and value == "completed"
                    and goal.get("recurring")):
                return Response.error(
                    400, "invalid_status_transition",
                    f"Cannot set status=completed on recurring goal {goal_id}. "
                    f"Recurring goals stay 'pending'. Use complete-by for cycle "
                    f"tracking, or set recurring=false first to permanently "
                    f"stop it.",
                )

            # status=blocked blocker_ref requirement (mirror of
            # cmd_update_goal). Fires only on TRANSITION into blocked (current
            # status != blocked) — idempotent re-writes are no-op. Accepted
            # evidence (any one passes):
            #   1. blocker_ref_for_blocked_status from X-Mind-Blocker-Ref
            #      header (parsed + validated pre-lock above)
            #   2. existing goal.blocker_ref from a prior defer_reason write
            #   3. non-empty goal.blocked_by (goal-chain dependencies are
            #      their own evidence)
            #
            # Without this, status=blocked writes bypass the schema entirely
            # and dependent goals stay blocked long after their actual blocker
            # resolves ( /  found 2026-04-24).
            if (field == "status" and value == "blocked"
                    and goal.get("status") != "blocked"):
                has_existing = goal.get("blocker_ref") is not None
                has_blocked_by = bool(goal.get("blocked_by"))
                if (blocker_ref_for_blocked_status is None
                        and not (has_existing or has_blocked_by)):
                    return Response.error(
                        400, "blocker_ref_required_for_blocked_status",
                        f"status=blocked on {goal_id} requires blocker evidence. "
                        f"This goal has no existing blocker_ref and no "
                        f"blocked_by entries. Pass X-Mind-Blocker-Ref with a "
                        f"JSON payload, set blocked_by first (non-empty list), "
                        f"or ensure blocker_ref is already populated via a "
                        f"prior defer_reason write.",
                    )

            # : apply the companion outcome_note BEFORE the
            # completed-only gates so the residual-work gate evaluates the
            # INCOMING note — the same note the old 2-call ritual would have
            # landed first. Guarded by the same field-shrink predicate the
            # note would face on its own write (honoring the same override
            # header); a shrink refusal aborts the whole RMW, so neither the
            # note nor the status flip lands — atomic by construction.
            #  (guard-742/guard-2323 — CLI twin in
            # core/scripts/aspirations.py cmd_update_goal): the pre-call
            # note, captured ONCE before the apply below, so the residual-
            # gate refusal branch can restore it. Identity when no companion
            # rides the write — harmless, and it keeps the restore below
            # defined on every refusal path.
            _pre_call_note = goal.get("outcome_note")
            if companion_note is not None:
                _c_shrink = _field_shrink_eval(
                    "outcome_note", goal.get("outcome_note"), companion_note)
                if _c_shrink["blocked"]:
                    _c_shrink_override = _header_override(
                        ctx, "X-Mind-Override-Shrink")
                    _gate_log.log(
                        "field-shrink-guard",
                        "override" if _c_shrink_override else "block",
                        caller="daemon:update_goal:companion",
                        trigger_matched=_c_shrink["decision_path"],
                        payload=goal_id,
                        override_reason=_c_shrink_override,
                        extra={"field": "outcome_note",
                               "old_len": _c_shrink["old_len"],
                               "new_len": _c_shrink["new_len"],
                               "ratio": _c_shrink["ratio"]},
                        meta_dir=ctx.paths.meta,
                        agent_name=ctx.paths.agent_name,
                    )
                    if not _c_shrink_override:
                        return Response.json({
                            "error": "field_shrink_blocked",
                            "gate": "field-shrink-guard",
                            "field": "outcome_note",
                            "old_len": _c_shrink["old_len"],
                            "new_len": _c_shrink["new_len"],
                            "ratio": _c_shrink["ratio"],
                            "detail": f"{_c_shrink['message']} (companion "
                                      f"outcome_note on status write, goal "
                                      f"{goal_id})",
                        }, status=400)
                goal["outcome_note"] = companion_note

            # Pre-completion artifact-existence gate (, 2026-05-14).
            # Mirror of aspirations.py cmd_update_goal.
            # Action-prefix goals that reference concrete file paths in
            # title/description must have those files on disk at close
            # time. Fires BEFORE the (pre-lock) uncommitted-work gate by
            # virtue of running in-lock; in practice the two are mutually
            # exclusive (missing artifact ≠ uncommitted artifact). Override
            # header X-Mind-Override-Missing-Artifact logs to
            # world/missing-artifact-overrides.jsonl. In-process call
            # (pure regex + file-existence checks, no subprocess) so safe
            # inside the lock.
            if field == "status" and value == "completed":
                ca_override = _header_override(
                    ctx, "X-Mind-Override-Missing-Artifact")
                ca_result = _completion_artifact_eval(
                    goal_id=goal_id,
                    goal_title=goal.get("title", "") or "",
                    goal_description=goal.get("description", "") or "",
                    override=ca_override,
                    project_root=ctx.paths.project_root,
                    world_dir=ctx.paths.world,
                    meta_dir=ctx.paths.meta,
                    agent_name=ctx.paths.agent_name or "",
                )
                if ca_result.get("would_block"):
                    return Response.json({
                        "error": "missing_artifact_blocked",
                        "gate": "completion-artifact-gate",
                        "gate_output": ca_result,
                    }, status=400)

            # Layer-B residual-work gate (; Layer A = Step 8.55 in
            # aspirations-state-update + guard-3601, honor-system). Refuses
            # status=completed when the goal's outcome_note names undone work
            # (deliberate scope narrowing — the  class: a spec on a
            # COMPLETED record is invisible to every selector) and no LIVE
            # carrier is cited. Accept paths: a cited pending/in-progress
            # carrier goal id, an explicit owner decline, or the audited
            # X-Mind-Override-Residual header. Runs in-lock because it reads
            # goal.outcome_note; pure regex + in-memory scans, safe here.
            #
            # Layer D (mirror of the defer-gate auto-Unblock above): on block,
            # file the suggested successor UNDER THIS SAME HELD LOCK before
            # returning the 400, so the refusal never strands the agent at
            # the same decision point. The status flip itself is NEVER
            # committed (we are before `goal[field] = value`); only the
            # successor is persisted. The agent's escape is one update: cite
            # the filed id in outcome_note ("residual carried by g-NNN-NN"),
            # then retry the close — accept path 1 then passes against the
            # now-live successor.
            if field == "status" and value == "completed":
                rw_override = _header_override(
                    ctx, "X-Mind-Override-Residual")
                # THE OTHER QUEUE — the one that is NOT the ?source target
                # (). `items` is the target queue, so this must be
                # selected BY SOURCE: reading the agent queue unconditionally
                # made both arguments identical on a `source=agent` close and
                # the world queue was never loaded, so every world carrier
                # reported live:false / status:null and the gate auto-filed
                # duplicates for work already owned. Ported in the same change
                # as the CLI twin in core/scripts/aspirations.py per
                # guard-2323 — the daemon is the LIVE path, so a CLI-only fix
                # would have been inert in production from the moment it
                # landed.
                _rw_other_items = None
                if source == "agent":
                    _rw_other_live = ctx.paths.world / "aspirations.jsonl"
                else:
                    _rw_other_live = (
                        ctx.paths.agent / "aspirations.jsonl"
                        if ctx.paths.agent is not None else None)
                if _rw_other_live is not None and _rw_other_live.exists():
                    try:
                        _rw_other_items = _read_jsonl(_rw_other_live)
                    except Exception:
                        _rw_other_items = None  # fail-open cross-queue
                rw_result = _residual_work_eval(
                    goal_id=goal_id,
                    outcome_note=str(goal.get("outcome_note") or ""),
                    override=rw_override,
                    items=items,
                    other_items=_rw_other_items,
                    world_dir=ctx.paths.world,
                    agent_name=ctx.paths.agent_name or "",
                    goal_priority=goal.get("priority"),
                    goal_category=goal.get("category"),
                )
                if rw_result.get("would_block"):
                    # : a REFUSAL is a non-mutation. The apply
                    # above already swapped the record's outcome_note to the
                    # INCOMING note so the gate could evaluate it — restore
                    # the pre-call note BEFORE the Layer-D persist below
                    # commits `items`, or the record would land carrying the
                    # very text this gate just refused (every later plain
                    # close refused again for it — guard-3738 carrier
                    # pollution). Only the successor is persisted; the
                    # caller's note simply never landed.
                    goal["outcome_note"] = _pre_call_note
                    filed_successor_id = None
                    filing_status = "not_attempted"
                    existing = _rw_find_existing_successor(
                        items, goal_id, _rw_other_items)
                    if existing is not None:
                        filing_status = (
                            f"existing successor {existing.get('id')} "
                            f"pending in {existing.get('_aspiration_id')} "
                            f"({existing.get('_source')} queue, strategy="
                            f"{existing.get('_match_strategy')}) — "
                            f"idempotent skip; cite it in outcome_note")
                    elif rw_result.get("candidate_carriers"):
                        # A cited carrier already exists, in status candidate:
                        # one promote makes it live, so a twin would duplicate
                        # it. Mirror of the CLI twin in core/scripts/aspirations.py.
                        filing_status = (
                            f"no successor filed — cited carrier(s) "
                            f"{', '.join(rw_result['candidate_carriers'])} in "
                            f"status candidate; promote one (see detail)")
                    else:
                        # Target routing: the original goal's own aspiration
                        # first (a residual continues that aspiration's work
                        # — consolidate-before-expand tail pull), then the
                        # first active aspiration.
                        _rw_target = asp
                        if _rw_target is None or _rw_target.get(
                                "status") not in (None, "active"):
                            _rw_target = next(
                                (a for a in items
                                 if a.get("status") == "active"), None)
                        if _rw_target is None:
                            filing_status = ("no target aspiration "
                                             "available — filing skipped")
                        else:
                            _rw_new_id = _allocate_goal_id(_rw_target)
                            _rw_goal = _rw_build_successor(
                                goal_id, rw_result, _rw_new_id)
                            _route_new_goal(ctx, _rw_goal, source)
                            try:
                                _validate_goal(_rw_goal)
                                _rw_target.setdefault("goals", []).append(
                                    _rw_goal)
                                history.snapshot(
                                    live_path, base_dir, agent,
                                    summary=(f"residual-gate filed successor "
                                             f"{_rw_new_id} for {goal_id}"))
                                _atomic_write_jsonl(live_path, items)
                                changelog.append(
                                    base_dir, agent, live_path, "edit",
                                    summary=(f"residual-gate filed successor "
                                             f"{_rw_new_id} for {goal_id}"),
                                    lines_changed=len(items))
                                _jsonl_cache().invalidate(live_path)
                                filed_successor_id = _rw_new_id
                                filing_status = "filed"
                            except (ValueError, OSError) as exc:
                                # Fail-open: the refusal still stands; the
                                # successor is best-effort.
                                filing_status = f"filing failed: {exc}"
                    _rw_remedy = _rw_candidate_remedy(rw_result, source)
                    _rw_remedy_tail = (f" Or: {_rw_remedy}."
                                       if _rw_remedy else "")
                    return Response.json({
                        "error": "residual_work_blocked",
                        "gate": "residual-work-gate",
                        "gate_output": rw_result,
                        "filed_successor_id": filed_successor_id,
                        "successor_filing_status": filing_status,
                        "detail": (
                            f"outcome_note on {goal_id} names undone work "
                            f"(markers: "
                            f"{', '.join(rw_result['matched_markers'])}) "
                            f"with no live carrier cited. Nothing on this "
                            f"write landed — a refusal is a non-mutation "
                            f"(g-115-12735): the record keeps its pre-"
                            f"call note, so revise THAT and retry. A "
                            f"companion note rides the status write via "
                            f"--outcome-note/--outcome-note-file "
                            f"(g-358-36). Either cite a live carrier in "
                            f"outcome_note (e.g. 'residual carried by "
                            f"{filed_successor_id or 'g-NNN-NN'}'), "
                            f"record an explicit owner decline, or pass "
                            f"--override-residual \"<justification>\" "
                            f"(audited to residual-work-overrides.jsonl)."
                            f"{_rw_remedy_tail}"),
                    }, status=400)

            # Deferred-outcomes gate (). Refuses status=completed while this
            # goal's deferred_outcomes field holds an entry with no disposition:
            # verification another goal pushed into this one is owed HERE, and nothing
            # else makes this goal answer for it. Reads the STORED field, so the entries
            # are addressed by a prior field write (validated by the write check below).
            # No override header, on purpose: the remedy is data (set the disposition),
            # so there is no second remedy to plumb through iteration-close.sh
            # (exp-). Pure and in-memory, safe in-lock; NOT wrapped in a
            # fail-open handler for the field-shrink reason (guard-3803). CLI twin:
            # core/scripts/aspirations.py cmd_update_goal (guard-742/2323: this daemon
            # is the LIVE path).
            if field == "status" and value == "completed":
                _do_result = _deferred_outcomes_eval(goal)
                if _do_result.get("would_block"):
                    # A refusal is a non-mutation, as for the residual gate above
                    # (): put back the note the companion apply swapped in.
                    goal["outcome_note"] = _pre_call_note
                    return Response.json({
                        "error": "deferred_outcomes_unaddressed",
                        "gate": "deferred-outcomes-gate",
                        "gate_output": _do_result,
                        "detail": _deferred_outcomes_refusal(goal_id, _do_result, source),
                    }, status=400)

            # Closure would-block observation (). REPORT ONLY: it
            # computes what a closure-evidence gate would decide for this close
            # and stashes it; nothing below reads it to refuse, and the row is
            # written after the store write persisted (see the record site). It
            # sits after every completion refusal above so only closes that go
            # through are counted, and before step 9 pops the claim the
            # population is read from. A transition only: a repeat status write
            # on an already-completed goal is not a close (recurring goals were
            # refused above, so this is the one-shot close).
            if (field == "status" and value == "completed"
                    and goal.get("status") != "completed"):
                _cwb_obs = _cwb_observe(ctx, goal, _CWB_PATH_UPDATE_GOAL)

            # === Pre-mutation advisories (PR 7h) ===
            # Read pre-update state for advisories whose result depends on
            # the existing record (e.g., user_leg_scope on the current goal,
            # not the incoming write). Must run BEFORE goal[field] = value so
            # the gate sees the "did this write leave user_leg_scope unset?"
            # question with the correct pre-update reference.
            #
            # field=participants → user_leg_scope advisory.
            # Mirror of cmd_update_goal. Pure evaluate() with
            # no I/O — safe inside the lock; runtime is microseconds. Warning
            # text is identical to legacy CLI (gate is single source of truth).
            if field == "participants":
                uls_result = _user_leg_scope_eval(
                    goal_id=goal_id,
                    participants=value,
                    user_leg_scope=goal.get("user_leg_scope"),
                )
                if uls_result["warned"]:
                    warnings.append(uls_result["message"])

            # : mirror of the cmd_update_goal normalization. A DIRECT
            # `blocker_ref` field write reached this generic assignment with no
            # validation, no alias normalization and no TTL — _validate_blocker_ref
            # was reachable only via the X-Mind-Blocker-Ref HEADER path above.
            # Both writers must normalize or the CLI and daemon disagree on the
            # stored shape (guard-330). DICTS ONLY: a bare-string ref is a live
            # reader-supported shape tracked separately ().
            if field == "blocker_ref" and value not in (None, ""):
                _candidate_ref = value
                if isinstance(_candidate_ref, str):
                    try:
                        _candidate_ref = json.loads(_candidate_ref)
                    except (json.JSONDecodeError, TypeError):
                        _candidate_ref = None      # bare string ref — out of scope
                if isinstance(_candidate_ref, dict):
                    _ok_ref, _norm_ref = _validate_blocker_ref(_candidate_ref)
                    if not _ok_ref:
                        return Response.error(
                            400, "blocker_ref_invalid",
                            f"{_norm_ref} (goal {goal_id}; a direct blocker_ref "
                            f"field write is normalized by the same validator as "
                            f"the X-Mind-Blocker-Ref header — g-115-3532)",
                        )
                    value = _norm_ref

            # === field-shrink guard () — DAEMON HALF ===
            # MUST run here: the predicate needs the OLD value, so it cannot
            # live in the pre-lock _run_update_goal_gates chain (which sees only
            # the incoming write). Byte-parallel with the cmd_update_goal half
            # (guard-547) — both import the same gates.field_shrink predicate
            # rather than re-deriving the thresholds, so CLI and daemon cannot
            # disagree about what a catastrophic shrink is (guard-330).
            #
            # NOT wrapped in try/except, deliberately: the predicate is pure
            # length arithmetic with no dependency to fail, and a fail-open
            # handler here would also cover the refusal-message construction —
            # turning a compose-time bug into a silent approval (guard-3803).
            _shrink = _field_shrink_eval(field, goal.get(field), value)
            if _shrink["blocked"]:
                _shrink_override = _header_override(
                    ctx, "X-Mind-Override-Shrink")
                _gate_log.log(
                    "field-shrink-guard",
                    "override" if _shrink_override else "block",
                    caller="daemon:update_goal",
                    trigger_matched=_shrink["decision_path"],
                    payload=goal_id,
                    override_reason=_shrink_override,
                    extra={"field": field, "old_len": _shrink["old_len"],
                           "new_len": _shrink["new_len"],
                           "ratio": _shrink["ratio"]},
                    meta_dir=ctx.paths.meta,
                    agent_name=ctx.paths.agent_name,
                )
                if not _shrink_override:
                    return Response.json({
                        "error": "field_shrink_blocked",
                        "gate": "field-shrink-guard",
                        "field": field,
                        "old_len": _shrink["old_len"],
                        "new_len": _shrink["new_len"],
                        "ratio": _shrink["ratio"],
                        "detail": f"{_shrink['message']} (goal {goal_id})",
                    }, status=400)
            else:
                _gate_log.log(
                    "field-shrink-guard", "noop",
                    caller="daemon:update_goal",
                    trigger_matched=_shrink["decision_path"],
                    payload=goal_id,
                    extra={"field": field, "old_len": _shrink["old_len"],
                           "new_len": _shrink["new_len"],
                           "ratio": _shrink["ratio"]},
                    meta_dir=ctx.paths.meta,
                    agent_name=ctx.paths.agent_name,
                )

            # deferred_outcomes write check (), DAEMON HALF. It needs the OLD
            # value (an entry is never dropped: it is answered by a disposition), so it sits
            # here in-lock beside the field-shrink guard, not in the pre-lock chain. CLI
            # twin: core/scripts/aspirations.py cmd_update_goal (guard-742/2323). A refusal
            # names each wrong entry; there is no override, the write is retried corrected.
            if field == "deferred_outcomes":
                # : {"append": <entry>} adds one entry to the stored list HERE, in-lock, so
                # two appenders cannot overwrite one another. Any other value is judged as before.
                # Twin: core/scripts/aspirations.py.
                value, _do_problems = _deferred_outcomes_resolve_append(value, goal.get(field))
                if not _do_problems:
                    _do_problems = _deferred_outcomes_validate(value, goal.get(field))
                if not _do_problems:
                    # : a re-deferral must name a goal that can still carry the
                    # outcome. Looked up in-lock; a lookup that fails is a sentinel line and the
                    # write proceeds (guard-142). Twin: core/scripts/aspirations.py.
                    _do_problems, _do_notes = _deferred_outcomes_liveness(
                        value, goal.get(field), goal_id,
                        _deferred_outcomes_status_of(ctx, source, items))
                    for _do_note in _do_notes:
                        print(f"[deferred-outcomes-gate] {goal_id}: {_do_note}", file=sys.stderr)
                if _do_problems:
                    return Response.json({
                        "error": "deferred_outcomes_invalid",
                        "gate": "deferred-outcomes-gate",
                        "field": field,
                        "problems": _do_problems,
                        "detail": (f"{field} write on {goal_id} refused, nothing landed. "
                                   + "; ".join(_do_problems)),
                    }, status=400)

            # Capture old_status BEFORE the mutation — the selection_count
            # cascade compares old vs new to stay idempotent on redundant
            # in-progress writes. Moving this read below `goal[field] = value`
            # would inflate selection_count on every resume/retry of the same
            # in-progress goal (mirror of the same invariant in cmd_update_goal).
            old_status = goal.get("status")
            # : capture pre-update interval_hours BEFORE the write so the
            # anchor-persist cascade below records the ORIGINAL cadence, not the
            # incoming (possibly already-extended) value. Mirror of cmd_update_goal.
            _prev_interval_hours = goal.get("interval_hours")
            # : the stamped goal fields (blocked_by, blocked_since) as they
            # stand BEFORE the write; the stamp after the last cascade covers the field
            # write and both blocked_since cascades. Byte-parallel with cmd_update_goal
            # (guard-742).
            _stamp_before = _goal_field_stamp.snapshot(goal)
            # : the deferred_until this write replaces, for the not-due hold check below.
            _prev_deferred_until = goal.get("deferred_until")
            _prev_handoff_to = goal.get("handoff_to")

            # : a capability stamp from a runner that lacks the token must not
            # leave the goal fenced to one seat (guard-2980). CLI twin: cmd_update_goal.
            # Ahead of the field write so the promote below still follows it closely.
            if field == "requires_capability" and value not in (None, "", []):
                try:
                    from gates.capability_vocab import stamp_route_widening as _stamp_widen
                    _sw = _stamp_widen(goal, value)
                except Exception:
                    _sw = None  # fail OPEN
                if _sw:
                    goal["intended_agent"] = "either"
                    warnings.append(_sw["message"])
            goal[field] = value
            if _pr is not None and _pr["promote"]:
                # The priority door (), the other half of the gate
                # block above: the status rides the priority write. Tell the
                # writer, because a priority raise that unparks its goal is an
                # effect the caller did not ask for by name (guard-5957).
                goal["status"] = _pr["status"]
                warnings.append(
                    f"{goal_id}: priority {value} on a candidate also promoted it "
                    f"candidate -> {_pr['status']} (goal-intake-management.md §3a: "
                    f"HIGH is never parked; ledger verdict {_pr['verdict']}, "
                    f"promoted_by {_pr['evidence']['promoted_by']})")
            # asp is items[asp_idx] (same dict reference); mutation above
            # already persists. No rebind needed.

            #  (unbounded interval-ratchet fix — DAEMON MIRROR of the
            # aspirations.py cmd_update_goal anchor-persist; guard-742 byte-parallel).
            # The LIVE batch-calibrate and manual apply paths flow through THIS daemon
            # endpoint and never persisted original_interval_hours, so cargo-cult-
            # detector's 3x cap read orig=None, treated the already-extended value as
            # "original", and ratcheted UNBOUNDED ( root-cause, zeta 2026-07-12).
            # Persist the anchor here (the single daemon write site) to the PRE-update
            # cadence when absent; skip a fresh goal's first interval set (_prev None/0);
            # no-op when the anchor already exists (update_interval_hours wrote it first).
            if (
                field == "interval_hours"
                and goal.get("original_interval_hours") in (None, "")
                and isinstance(_prev_interval_hours, (int, float))
                and not isinstance(_prev_interval_hours, bool)
                and _prev_interval_hours > 0
            ):
                goal["original_interval_hours"] = _prev_interval_hours

            #  (DAEMON MIRROR of the aspirations.py cmd_update_goal
            # deliberate-raise re-base; guard-742 byte-parallel). THIS is the live
            # batch/manual apply path, so a CLI-only fix here is the half that
            # never runs.
            #
            # The write-once branch above is correct for the CAP consumer
            # (cargo-cult-detector: proposed = min(interval*multiplier,
            # original*cap_ratio)) — a freely-mutable anchor there is the
            #  unbounded ratchet it exists to stop. But the FLOOR consumer
            # reads the SAME field (contract: floor = original*contract_floor_ratio)
            # and goes stale-LOW when a cadence is deliberately raised: a goal
            # widened 24h -> 168h kept floor = 24*0.33 = 7.92h, so a deep-outcome
            # streak could walk a weekly cadence back toward ~8h. One field, two
            # consumers, opposite requirements.
            #
            # Discriminator, needing no new field and no caller flag: an
            # auto-extension is bounded BY CONSTRUCTION at original*cap_ratio, so a
            # write STRICTLY ABOVE that bound provably did not come from one — only
            # a manual or batch cadence edit can land there. The anchor therefore
            # stays immutable for every automatic path and the cap cannot ratchet.
            #
            # Measured 2026-08-13 (zeta): of 50 recurring goals
            # carrying both fields, 25 had interval > original and 6 sat ABOVE the
            # cap bound (up to 7.0x). The 4 sitting EXACTLY at 3.0x are
            # auto-extensions at their cap and are left alone by the strict >.
            elif field == "interval_hours":
                _anchor = goal.get("original_interval_hours")
                _new_interval = goal.get("interval_hours")
                if _is_deliberate_raise(_anchor, _new_interval):
                    goal["original_interval_hours"] = _new_interval

            # === Cascade mutations (PR 7e/3) ===
            # All cascades happen INSIDE the lock so a concurrent read sees
            # either pre-write or fully-cascaded state — never a partial
            # mutation. Cascade order is load-bearing: stamp last_modified
            # FIRST so consumers reading any of the auto-managed fields can
            # rely on a single timestamp moment per write.

            # 1. last_modified — stamped on every successful write.
            # A general last-touched timestamp (originally added for the
            # stale-read gate, retired ). Single timestamp per call;
            # auto-cascades below share this moment (defer_reason_set_at,
            # blocker_ref, etc.).
            goal["last_modified"] = datetime.now().isoformat(timespec="seconds")

            # 1a. reopen stamp (). A status write that moves a goal
            # that is not recurring OUT of a terminal status is a deliberate
            # reopen. Stamp it with this write's moment so the goal merge can
            # tell it from a copy that never saw the close
            # (coordination_merge._merge_goal; _reopen_stamp says why). Never
            # cleared: a later re-close keeps the stamp and stays in its epoch.
            # Byte-parallel with cmd_update_goal (guard-742).
            if (
                field == "status"
                and old_status in _TERMINAL_GOAL_STATUSES
                and goal.get("status") not in _TERMINAL_GOAL_STATUSES
                and not goal.get("recurring")
            ):
                goal[_reopen_stamp.FIELD] = _reopen_stamp.next_stamp(
                    goal, goal["last_modified"])

            # 2. defer_reason cascade.
            # SET path: stamp defer_reason_set_at, auto-pair deferred_until
            #           from narrative date extraction, persist validated
            #           blocker_ref from header.
            # CLEAR path: clear defer_reason_set_at, drop blocker_ref so
            #             quiescence-gate never sees an orphan ref on an
            #             un-deferred goal.
            if field == "defer_reason":
                if value not in (None, ""):
                    goal["defer_reason_set_at"] = (
                        datetime.now().isoformat(timespec="seconds"))
                    # : the FIRST defer stamp is sticky.
                    # defer_reason_set_at re-stamps on every defer write (the
                    # 120 h expiry reads it), so a restated defer re-aged a goal
                    # the stalled-goal ratchet counted on that clock alone (12 of
                    # 23 counted rows on 2026-11-08: re-affirm sweeps and
                    # guard-7853 rewrites both restated reasons through this one
                    # line). defer_first_set_at is stamped exactly once — same
                    # set-once shape as blocked_since — cleared only when the
                    # defer clears, and read by
                    # stalled-goal-ratchet.STALL_CLOCK_FIELDS so a re-affirmation
                    # can no longer shorten a measured stall.
                    # Byte-parallel with cmd_update_goal (guard-742).
                    if not goal.get("defer_first_set_at"):
                        goal["defer_first_set_at"] = goal["last_modified"]
                    # Auto-pair narrative defer_reason with structured
                    # deferred_until. Skipped when caller-supplied
                    # deferred_until is already set (caller wins).
                    # : a gate that has already LAPSED is re-derived
                    # from the new text, or cleared (gates.defer_date.regate).
                    _rg = _regate_defer_until(
                        goal.get("deferred_until"), str(value))
                    if _rg["action"] == "clear":
                        goal["deferred_until"] = None
                    if _rg["action"] in ("set", "replace"):
                        extracted = _rg["extracted"]
                        if extracted.get("matched"):
                            goal["deferred_until"] = extracted["deferred_until"]
                            # Audit trail (PR 7j housekeeping). Mirror of
                            # aspirations.py cmd_update_goal — every narrative→
                            # deferred_until conversion writes one record to
                            # world/defer-date-extractions.jsonl so a reviewer
                            # can spot mis-extractions. Without this the
                            # audit was silent on the daemon hot path. Best-
                            # effort: never blocks the defer write.
                            _log_defer_date_extraction(
                                ctx, goal_id, value, extracted)
                    # Persist validated blocker_ref alongside defer_reason.
                    # normalized_ref is None when the caller used a
                    # structured-prefix defer (gate didn't fire) or used
                    # the unstructured-defer override.
                    if normalized_ref is not None:
                        goal["blocker_ref"] = normalized_ref
                else:
                    goal["defer_reason_set_at"] = None
                    # : the sticky first defer stamp ends with the defer
                    # it started. A later defer is a NEW episode and stamps a fresh
                    # one. Byte-parallel with cmd_update_goal (guard-742).
                    goal["defer_first_set_at"] = None
                    # Clearing defer_reason drops its structured companion.
                    # Keep the pair consistent -- EXCEPT when that ref is a
                    # still-live LEASE (). Mirror of cmd_update_goal's
                    # branch; read its comment there for the full rationale.
                    # THIS is the copy that runs for every
                    # aspirations-update-goal.sh call (the wrapper is
                    # daemon-only, no CLI fallback), so a fix applied only to
                    # aspirations.py would be inert while looking correct.
                    # Both sites call the SAME gates.blocker_ref predicate so
                    # they cannot drift apart.
                    # Cleared to None, never popped (): a popped key
                    # comes back from any peer copy that still holds it at the
                    # next merge (coordination_merge keeps one-sided keys).
                    if ("blocker_ref" in goal
                            and not _is_live_lease(goal.get("blocker_ref"))):
                        goal["blocker_ref"] = None
                    # Ending the defer ends a not-due hold on the goal too (). A Body's
                    # not-due release holds the goal out of every box's walk for 12 h, and the hold
                    # reads release_negatives, deferred_until, the stored waits and a recurring
                    # goal's live pull_signal (), so a clear that wrote none of them left
                    # it standing after what the goal waited for had come. When the selector's own
                    # reader still reads a hold, set deferred_until
                    # to this write's moment: due at once, naive ISO, never a future date
                    # (rb-101937). Any other goal keeps every field it had.
                    # Byte-parallel with cmd_update_goal (guard-742).
                    _held_at = reducer_selection_policy.goal_not_due_release_at(
                        goal, datetime.now())
                    if _held_at:
                        goal["deferred_until"] = goal["last_modified"]
                        warnings.append(
                            f"{goal_id}: defer cleared inside the not-due release of {_held_at}: "
                            f"deferred_until set to {goal['last_modified']} so the goal is due "
                            f"at once (g-391-49)")

            # 2b. deferred_until clear (). A deferred_until at or after a not-due
            # release also ends that release's 12 h hold, so clearing defer_reason while such a
            # date stands stamps nothing above (no hold reads). Nulling deferred_until next took
            # that end away and the hold came back over a goal nothing else deferred: the order of
            # , and the order pending-agents.py _clear_pending_agent_defer writes. When the
            # clear leaves no defer_reason and restarts a hold its old value had ended, set
            # deferred_until to this write's moment: due at once, naive ISO, never a future date
            # (rb-101937). A goal still deferred is left to the defer_reason clear above, so a past
            # date never sits on a deferred goal; a goal its old value did not free (no date, or a
            # date before the release) keeps its hold: this never starts one (as
            # _retire_spent_waits). Byte-parallel with cmd_update_goal (guard-742).
            if (field == "deferred_until" and value in (None, "")
                    and not goal.get("defer_reason")):
                _now = datetime.now()
                _held_at = reducer_selection_policy.goal_not_due_release_at(goal, _now)
                if _held_at and reducer_selection_policy.goal_not_due_release_at(
                        dict(goal, deferred_until=_prev_deferred_until), _now) is None:
                    goal["deferred_until"] = goal["last_modified"]
                    warnings.append(
                        f"{goal_id}: deferred_until cleared inside the not-due release of "
                        f"{_held_at}, which its old value {_prev_deferred_until} had ended: "
                        f"deferred_until set to {goal['last_modified']} so the hold does not "
                        f"restart (g-378-18689)")

            # 3. recurring=false cascade (PR 7g).
            # Mirror of cmd_update_goal. When recurring flips
            # to falsy, interval_hours and lastAchievedAt MUST be cleared here so
            # goal-selector's `hours_since(lastAchievedAt) < interval_hours`
            # filter doesn't treat the dead goal as "not yet due" until the
            # next archive-sweep safety-net catches it. History fields
            # (achievedCount, currentStreak, longestStreak) are preserved as
            # factual record.
            # Cleared to None, never popped (): a pop came back from
            # any pre-retirement peer copy at the next merge and rebuilt the
            # rb-295 shape. _merge_goal lets this clear beat an older
            # lastAchievedAt.
            if field == "recurring" and not value:
                for key in ("interval_hours", "lastAchievedAt"):
                    if key in goal:
                        goal[key] = None

            # 4. blocked_by → blocked_since auto-management (PR 7g).
            # Mirror of cmd_update_goal. blocked_since is the
            # "how long has this been blocked?" signal consumed by proactive
            # escalation and defer-recheck. Without this, blocked_by writes
            # leave blocked_since null and age-based sweeps miss the goal.
            # parse_value at the daemon contract already converted "[]" → [],
            # so `if value` (truthy = non-empty list) suffices.
            if field == "blocked_by":
                if value:
                    if not goal.get("blocked_since"):
                        goal["blocked_since"] = (
                            datetime.now().isoformat(timespec="seconds"))
                else:
                    goal["blocked_since"] = None

            # 4a. A handoff_to write that routes the goal somewhere new starts a
            # new handoff: its clock resets (_goal_fields.stamp_handoff).
            # Byte-parallel with cmd_update_goal (guard-742).
            if field == "handoff_to":
                _stamp_handoff(goal, agent, goal["last_modified"],
                               replaced=_prev_handoff_to)

            # 4b. skip_kind names why the goal is skipped (). A status
            # write to anything else ends that skip, so a reopened goal that is
            # later skipped without a kind counts as failure evidence again.
            # Cleared to None, never popped (): a popped key comes
            # back from any peer copy that still holds it at the next merge.
            # Byte-parallel with cmd_update_goal (guard-742).
            if (field == "status" and value != "skipped"
                    and goal.get("skip_kind") is not None):
                goal["skip_kind"] = None

            # === PR 7i status cascades ===
            # All five fire on field == "status". Order mirrors
            # cmd_update_goal so anyone reading both files
            # sees them line up.

            # 5. selection_count + last_selected bump (mirror).
            # Fires on the TRANSITION into in-progress so
            # selection_count surfaces "which aspirations have actually been
            # worked on" without inflation from resume/retry writes. The
            # idempotency guard (old_status != "in-progress") is load-bearing.
            if (field == "status" and value == "in-progress"
                    and old_status != "in-progress"):
                asp["selection_count"] = int(
                    asp.get("selection_count", 0) or 0) + 1
                asp["last_selected"] = datetime.now().isoformat(timespec="seconds")

            # 6. completed_at auto-stamp on terminal status (mirror).
            # Idempotent: only stamps when None — legitimate
            # back-stamps from aspirations-complete-by or external backfill
            # are preserved.
            if (field == "status" and value in _TERMINAL_GOAL_STATUSES
                    and goal.get("completed_at") is None):
                goal["completed_at"] = datetime.now().isoformat(timespec="seconds")

            # 6a. completed_date auto-stamp on completion (). This
            # cascade stamped completed_at (6) but NOT completed_date, while
            # the achieve path below (~3588) stamps both — so the field
            # recorded WHICH CLOSE PATH RAN, not whether the goal completed.
            # Measured 2026-08-10 (world+agent): 616/4346 completed goals
            # carried no completed_date, still accruing (471 on 08-05 -> 556
            # on 08-08 -> 616 on 08-10). Read that 616 as TWO populations, not
            # one: 383 carry completed_by, so they are real closes that lost
            # the stamp — the defect this stamp fixes. The other ~233 are
            # mostly the `Maintain:` primitive (252 of the 616 are Maintain-
            # titled, only 54 with completed_by), which CLAUDE.md files with
            # status:completed AT CREATION. Those never transition, so they
            # never reach this cascade and correctly have no completion date.
            # Every window-filtered lane/compliance measurement filters on
            # this field, so the real-close half was invisible to all of them.
            # Scoped to "completed" (not all terminal statuses) — a skipped or
            # expired goal has no completion date. Matches the completed_by
            # scoping in 6b below. Idempotent: only stamps when None, so a
            # back-stamp from aspirations-complete-by survives.
            # DATE shape, not datetime: the canonical iteration-close path
            # writes $TODAY, and 95% of the live store (3557/3743) is
            # date-only. The 5% datetime-shaped minority already breaks a
            # date-string comparison; do not grow it.
            if (field == "status" and value == "completed"
                    and goal.get("completed_date") is None):
                goal["completed_date"] = datetime.now().strftime("%Y-%m-%d")

            # 6b. completed_by auto-stamp on completion (). Daemon
            # mirror of the CLI completed_by stamp (aspirations.py cmd_update_goal,
            # right after its completed_at stamp). The completion chokepoint:
            # every non-recurring status->completed flows here (recurring is
            # blocked above). Pre-fix only ~11% of completed world goals carried
            # completed_by, so agent-attribution audits + the cross_queue
            # graduation count () undercounted. Scoped to
            # value=="completed"; agent from _agent_name(ctx) (the per-request
            # caller — NOT the daemon's env, which the CLI sibling uses).
            # Idempotent: only when unset, preserving complete-by / backfill.
            # : `_stamped_completed_by` carries THIS write's decision
            # down to the completed_by_sid stamp in step 9, so the pair lands
            # together or not at all. Both halves were first-wins on their OWN
            # guard — coherent per-field, wrong for a pair: on a goal that
            # already carries the name and not the sid, this arm skips while the
            # sid arm fires, filling the empty half from whoever issues the next
            # write. Measured 2026-08-09 over the full store: 4239 completed
            # goals in exactly that state, and 6 of 14 completion-SIDs already
            # carrying more than one completed_by. Leaving the sid absent on
            # those is the intended outcome — "an absent sid beats a wrong one"
            # (_completed_by_sid, below).
            _stamped_completed_by = False
            if (field == "status" and value == "completed"
                    and not goal.get("completed_by") and agent):
                goal["completed_by"] = agent
                _stamped_completed_by = True

            # 6c. closed_via (): the write that closes records its
            # path. A repeat completed write keeps the path of the close that
            # happened; a real close after a reopen records its own.
            if (field == "status" and value == "completed"
                    and old_status != "completed"):
                _stamp_closed_via(ctx, goal)

            # 7. blocker_ref persist for status=blocked (mirror of lines
            # 2131-2136). The pre-lock header parse staged the validated ref
            # in blocker_ref_for_blocked_status; persist it under the canonical
            # key so goal-selector, quiescence-gate, and aspirations-precheck
            # Phase 0.5b all read consistent payload regardless of which
            # entry point transitioned the goal to blocked.
            if (field == "status" and value == "blocked"
                    and blocker_ref_for_blocked_status is not None):
                goal["blocker_ref"] = blocker_ref_for_blocked_status

            # 8. blocked_since auto-stamp on status=blocked (mirror).
            # Matches the blocked_by → blocked_since cascade
            # pattern: stamp only when previously unset, never overwrite.
            if (field == "status" and value == "blocked"
                    and not goal.get("blocked_since")):
                goal["blocked_since"] = datetime.now().isoformat(timespec="seconds")

            # 8.5. : register the deliverable sha in THIS write, ahead of the
            # cascade below, so the delivery gate reads it (see the companion unwrap
            # above). Twin: core/scripts/aspirations.py cmd_update_goal (guard-742).
            if (companion_commit_sha is not None
                    and field == "status" and value == "completed"):
                goal["commit_sha"] = companion_commit_sha

            # 9. Terminal-status cleanup (mirror).
            # When a goal hits a terminal status: (a) every other goal
            # listing it in blocked_by must drop the reference (otherwise
            # dependents stay blocked forever); (b) the claim — if any —
            # is cleared per convention Rule 3.
            if field == "status" and value in _TERMINAL_GOAL_STATUSES:
                if _decomp_plan is not None:
                    warnings.extend(_decomposed_dependents.apply(
                        items, _decomp_plan, goal_id, goal["last_modified"]))
                _clear_stale_blockers_inline(
                    items, {goal_id}, repo=ctx.paths.project_root, warnings=warnings)
                # : a terminal status ends the claim too; retire what it crossed first.
                _retire_note = _retire_spent_waits(goal, goal.get("claimed_at"))
                if _retire_note:
                    warnings.append(_retire_note)
                goal.pop("claimed_by", None)
                goal.pop("claimed_at", None)
                # : the session stamp is part of the claim and must
                # not outlive it (see release()). THIS is the path every
                # NON-recurring closure takes — iteration-close.sh routes
                # recurring goals to complete-by but everything else to
                # update-goal status=<terminal> — so it is the most-travelled
                # of the four claim-clearing sites, and the one whose omission
                # was caught on a live close rather than by a test.
                #
                #  fix set B part 2: preserve WHICH BODY closed it
                # before the sid is popped. `aspirations-update-goal.sh` now
                # sends `&sid=` (same change), so the helper normally resolves
                # to the REQUEST sid — the body that actually closed the goal.
                # The claim-sid fallback still covers an un-hooked launch with
                # no MIND_SID, and every non-wrapper caller of this endpoint.
                # Order is load-bearing: compute BEFORE the pop.
                #
                # : scope AND idempotency now mirror `completed_by`
                # (step 6b above) exactly. The stamp shipped keyed off the whole
                # terminal set and assigning unconditionally — diverging from the
                # very field it was modelled on, in two directions at once:
                #   * completed -> reopened (a deliberate reopen, stamped
                #     reopened_at since ; the stranded-claim sweep
                #     did this by design until ) -> re-completed by
                #     another body left completion #1's agent beside the session
                #     of completion #2, so joining the pair read a combination
                #     that never occurred;
                #   * a SKIPPED goal received a field named completed_by_sid with
                #     no completed_by beside it (4 such rows measured live
                #     2026-08-03, of 37 carrying the field at all).
                # completed_at / completed_by / completed_by_sid are now one
                # coherent triple: all first-wins, all scoped to `completed`.
                # WHICH body skipped or expired a claimed goal is deliberately
                # NOT recovered here — that is a different fact and would need its
                # own name, not a widening of this one. The pop stays
                # unconditional: the claim triple clears at EVERY terminal
                # transition (guard-151).
                #
                # : "one coherent triple" was true field-by-field and
                # false as a PAIR — each half guarded itself, so a write could
                # fill one and skip the other. `_stamped_completed_by` is the
                # join: the sid stamps only on the write that also stamped the
                # name. Deliberately stricter than "completed_by was unset" — an
                # unset name with no resolvable `agent` stamps nothing, and that
                # must not license a sid, because a sid with no name beside it is
                # exactly the shape this step was filed to remove.
                if (value == "completed" and _stamped_completed_by
                        and not goal.get("completed_by_sid")):
                    _cbs = _completed_by_sid(ctx, goal)
                    if _cbs:
                        goal["completed_by_sid"] = _cbs
                goal.pop("claimed_by_sid", None)

            # : apply the companion progress_note LAST, after every
            # refusal point above, so a refused write leaves the field as it
            # was (the outcome_note companion applies early only because the
            # completed-only gates must see the incoming note). Twin: the CLI
            # in core/scripts/aspirations.py cmd_update_goal (guard-742).
            if companion_progress is not None:
                from gates.candidate_transition import (
                    append_progress as _ct_append_progress)
                _pn_value, _pn_err = _ct_append_progress(
                    goal.get("progress_note"), companion_progress)
                if _pn_err:
                    return Response.error(
                        400, "invalid_companion", f"{_pn_err} (goal {goal_id})")
                goal["progress_note"] = _pn_value

            # : stamp every stamped goal field this write changed, in the same
            # mutation (guard-2872). The generic write above and the two blocked_since
            # cascades (steps 4 and 8) are all done by here; the dependents cascade of
            # step 9 stamps its own goals. The stamp is this write's own moment.
            # Byte-parallel with cmd_update_goal (guard-742).
            _goal_field_stamp.stamp_changes(goal, _stamp_before, goal["last_modified"])

            # 10. recompute_progress (mirror). Fires on EVERY
            # successful write, not just status. For non-status writes this
            # is a no-op recompute (same goals[] in, same progress out) but
            # is cheap (linear over goal count) so the parity with legacy is
            # worth more than the micro-opt. asp is items[asp_idx] (same
            # dict reference) so the mutation persists into items.
            _recompute_progress(asp)

            # : the close path's owed deferrals. When this write moves
            # a goal to completed (a real transition, not a repeat close), any
            # NOT MET outcome row that defers to another goal owes that carrier a
            # deferred_outcomes entry — the carrier's closer then answers it. The
            # enumeration reads the SAME structural rows the closure-evidence gate
            # reads (gates.closure_evidence.owed_deferral_pairs), so the entry
            # names exactly the rows the gate saw. The carrier-side gate
            # (gates.deferred_outcomes, ) stays the enforcement: it
            # refuses the carrier's own status=completed while its entries hold no
            # disposition. This write APPENDS under the lock this path already
            # holds; it never refuses the deferring close for a carrier-side
            # problem (a repeat entry, a malformed carrier field) — the carrier
            # answers or fails at ITS close, not here.
            #
            # SAME-QUEUE ONLY, deliberately. update_goal holds ONE lock (the queue
            # being written). A carrier in the OTHER queue (world <-> this agent's)
            # is read WITHOUT its lock elsewhere on this path, so writing it here
            # would be an unlocked read-modify-write — a lost-update race with a
            # peer box, and a second lock acquisition inside the held lock is a
            # deadlock hazard. Cross-queue carriers keep their existing remedy:
            # goal-deferred-outcome-append.sh sends the append to the daemon, which
            # resolves it under the carrier's OWN lock. A cross-queue carrier is
            # therefore skipped here with a stderr note, never silently dropped.
            # Twin: core/scripts/aspirations.py cmd_update_goal (guard-742/2323).
            if (field == "status" and value == "completed"
                    and old_status != "completed"):
                _owed_note = goal.get("outcome_note") or ""
                for _carrier_id, _owed_entry in _owed_deferral_pairs(goal, _owed_note):
                    _cfound = _find_goal(items, _carrier_id)
                    if _cfound is None:
                        print(
                            f"[owed-deferrals] {goal_id}: carrier {_carrier_id} "
                            f"not in this queue — left to "
                            f"goal-deferred-outcome-append.sh (cross-queue remedy)",
                            file=sys.stderr)
                        continue
                    _cai, _cgi, _cas = _cfound
                    _cgoal = _cas["goals"][_cgi]
                    _new_list, _do_problems = _deferred_outcomes_resolve_append(
                        _owed_entry, _cgoal.get("deferred_outcomes"))
                    if _do_problems:
                        # A carrier-side problem (repeat entry, malformed field) is
                        # the carrier's to answer at ITS close; never refuse here.
                        print(
                            f"[owed-deferrals] {goal_id}: carrier {_carrier_id} "
                            f"entry not appended ({'; '.join(_do_problems)}) — "
                            f"carrier answers at its own close",
                            file=sys.stderr)
                        continue
                    _cgoal["deferred_outcomes"] = _new_list

            # : name the companion in the summary so changelog-based
            # writes-per-completion measurements can see the consolidated shape.
            _write_summary = (f"update-goal {goal_id} {field}"
                              + ("+outcome_note" if companion_note is not None
                                 else "")
                              + ("+progress_note"
                                 if companion_progress is not None else "")
                              + ("+commit_sha"
                                 if companion_commit_sha is not None else "")
                              + ("+promote"
                                 if _pr is not None and _pr["promote"] else ""))
            history.snapshot(live_path, base_dir, agent,
                             summary=_write_summary)
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=_write_summary,
                             lines_changed=len(items))
            # §5 ledger (): append the candidate-transition row ONLY
            # after the store write committed — a refusal or a failed write
            # leaves no row. Fail-open: append_ledger logs the error to
            # stderr, never raises (the audit row is best-effort; the
            # transition itself is done). Mirror of the CLI commit-site append
            # in cmd_update_goal (guard-742/2323).
            if _ct_row_due is not None:
                _ct_row_due["ledger"](
                    base_dir, goal_id=goal_id,
                    new_status=_ct_row_due["new_status"],
                    agent=_ct_row_due["agent"],
                    verdict=_ct_row_due["verdict"],
                    evidence=_ct_row_due["evidence"],
                )
            # Record the post-write goal count as the NEXT call's expectation
            # (). AFTER the store write, never before: a crash
            # between the two leaves the expectation stale-LOW, which reads as
            # an increase and never reports — the safe direction. `items` is
            # unchanged in count by update_goal (it mutates one goal in place),
            # so the observed count computed above is still correct here;
            # recomputing would only re-walk the same list.
            if _census_observed is not None:
                _census_persist(base_dir, _census_observed)
            # Invalidate while the lock is held — same rationale as add_goal:
            # close the eventual-consistency window on the write-then-cache-
            # flip sequence. See jsonl-read-modify-write-race.
            _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # never-success-without-persistence for critical transitions (;
    # siblings: add_goal , claim ). Runs BEFORE the E9
    # post-lock hook and the success return — a swallowed status/defer_reason
    # PUT is the  time-travel shape; detect it in THIS writing
    # iteration, not 7h later at the next re-sync. Conservative fail-open
    # (see _verify_transition_persisted): a real success can never become a
    # false failure.
    # : a priority write that carried the candidate -> pending promote
    # is a status transition too, so the status is verified like one.
    _promoted = _pr is not None and _pr["promote"]
    if field in _CRITICAL_TRANSITION_FIELDS or _promoted:
        expected = {field: goal.get(field)}
        if _promoted:
            expected["status"] = goal.get("status")
        if field == "status" and value in _TERMINAL_GOAL_STATUSES:
            expected["claimed_by"] = None  # step 9 popped the claim in-lock
        _ok, _mm = _verify_transition_persisted(live_path, asp["id"], goal_id,
                                                expected)
        if not _ok:
            import sys
            _detail = _format_transition_mismatches(_mm)
            print(f"[daemon update_goal] WRITE-LOSS DETECTED: {field} "
                  f"transition on {goal_id} returned success-shaped but the "
                  f"authoritative store does not carry it (own-cloud silent "
                  f"write-loss, g-115-2429) — {_detail}", file=sys.stderr)
            return Response.error(
                500, "update_not_persisted",
                f"update-goal {goal_id} {field} did not persist to the "
                f"authoritative store (own-cloud write-loss, g-115-2429); "
                f"retry the update [{_detail}]")

    # Closure would-block row (). After the transition persisted and
    # read back, outside the aspirations lock: a refused, failed or lost close
    # has no row, and the log append never holds the store.
    if _cwb_obs is not None:
        _cwb_record(ctx, goal_id, _cwb_obs)

    # === PR 7i post-lock E9 skip observation ===
    # Fires AFTER the lock releases so the wm-append doesn't hold
    # aspirations.jsonl. Mirror of the end of cmd_update_goal + the
    # _emit_e9_skip_observation hook. Skip rationale is sometimes tree-worthy
    # ("X became moot because Y replaced it"); without this hook the rationale
    # dies on the goal record alone. Fail-open: any subprocess error logs to
    # stderr but never affects the 200 response.
    if field == "status" and value in ("skipped", "expired"):
        _emit_e9_skip_observation(ctx, goal_id, value, goal)

    response_body: Dict[str, Any] = {
        "ok": True,
        "goal_id": goal_id,
        "aspiration_id": asp["id"],
        "field": field,
        "source": source,
        # Full persisted goal — wrappers print this to stdout to match the
        # legacy CLI's `json.dumps(goal, indent=2)` output. Includes the
        # in-lock cascades (last_modified, defer_reason_set_at, deferred_until
        # auto-pair, blocker_ref persist/drop) so the caller sees what
        # actually landed on disk. Mirrors add_goal's response shape.
        "goal": goal,
    }
    # Surface advisory warnings on 200 — wrappers re-emit to stderr to match
    # the legacy CLI experience. Same shape as add_goal's response.
    if warnings:
        response_body["warnings"] = warnings
    # Echo the checked precondition so a caller can tell a daemon that ran the
    # compare from one that predates it: an older daemon ignores the unknown
    # header and still answers 200 (guard-5505).
    if expect_sha is not None:
        response_body["precondition"] = {
            "checked": True, "field": field, "sha256": expect_sha}
    return Response.json(response_body)


# ---------------------------------------------------------------------------
# PR 9a — `complete` endpoint (POST /v1/aspirations/complete)
# ---------------------------------------------------------------------------
#
# The only `complete` path: aspirations.py has no such command any more.
# The helpers below are `complete`-specific; they DO NOT duplicate
# `_clear_stale_blockers_inline` or `_recompute_progress` defined earlier in
# this module — both are reused as the single source of truth for that
# behavior.


def _find_recurring_goals(asp: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return goals with recurring=true in an aspiration."""
    return [g for g in asp.get("goals", []) if g.get("recurring")]


def _find_unfinished_goals(asp: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return non-recurring goals not in a terminal status."""
    return [g for g in asp.get("goals", [])
            if not g.get("recurring") and g.get("status") not in _TERMINAL_GOAL_STATUSES]


def _disposition_open_goals_on_retire(asp: Dict[str, Any],
                                      asp_id: str) -> List[str]:
    """Flip open (non-recurring, non-terminal) goals to 'skipped' at the
    retired-archive boundary. Idempotent; returns the dispositioned goal ids.

    g-115-2860: retiring/archiving an aspiration means "abandonment is
    intentional" — but leaving its open goals non-terminal inside the archive
    strands them as invisible-pending, because no read path or the goal
    selector scans aspirations-archive.jsonl. The completed-path already keeps
    completed-with-open-goals aspirations LIVE via its recovery guard; the
    RETIRED path had no equivalent, so its open goals rode into the archive
    still pending/blocked and could never be reached, completed, or surfaced.
    Aligning the stored status with the already-intended abandonment keeps the
    archive honest and prevents the stray-goal class this goal was filed to
    fix. Recurring goals are left untouched (retire/archive_sweep handle those
    via their own recovery paths). Call BEFORE _normalize_terminal_goals_in so
    the newly-skipped goals also get their defer/blocker state cleared.
    """
    dispositioned: List[str] = []
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    for g in asp.get("goals", []) or []:
        if g.get("recurring"):
            continue
        if g.get("status") in _TERMINAL_GOAL_STATUSES:
            continue
        g["status"] = "skipped"
        g["skipped_at"] = now
        g["stranded_on_retire"] = True
        g["disposition_reason"] = (
            f"parent aspiration {asp_id} retired/archived with this goal open; "
            f"auto-dispositioned to terminal to prevent invisible-pending "
            f"stranding (g-115-2860)")
        dispositioned.append(g.get("id"))
    return dispositioned


def _load_rehome_container(project_root: Path) -> Optional[str]:
    """`recurring.rehome_container` from core/config/aspirations.yaml — None
    when unset or unreadable (auto-detect then applies; the config is advisory)."""
    try:
        cfg_path = project_root / "core" / "config" / "aspirations.yaml"
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _yaml_safe_load(f) or {}
        val = (cfg.get("recurring") or {}).get("rehome_container")
        return str(val).strip() if val else None
    except Exception:  # noqa: BLE001
        return None


def _find_recurring_pending(asp: Dict[str, Any]) -> List[Dict[str, Any]]:
    """recurring=true goals that are still LIVE (non-terminal) — exactly the
    goals an archive would strand (g-357-31)."""
    return [g for g in (asp.get("goals") or [])
            if isinstance(g, dict) and g.get("recurring")
            and g.get("status") not in _TERMINAL_GOAL_STATUSES]


def _recurring_rehome_target(items: List[Dict[str, Any]], asp_id: str,
                             requested: Optional[str],
                             configured: Optional[str]) -> Tuple[Optional[Dict[str, Any]], str]:
    """The live container that adopts stranded recurring goals ().

    Precedence: explicit `requested` (query/flag) > configured
    `recurring.rehome_container` > the live aspiration flagged
    `recurring_home: true` > the live ACTIVE aspiration holding the most
    recurring goals (the world's de-facto standing container). The archiving
    aspiration itself is never a candidate. Returns (target, how) on a hit,
    (None, reason) on a miss — an explicitly named target that is not live is
    a miss, never silently replaced by a weaker rule."""
    def _live(a: Any) -> bool:
        return (isinstance(a, dict) and a.get("id") != asp_id
                and a.get("status") not in ("completed", "retired")
                and not a.get("archived"))
    by_id = {a.get("id"): a for a in items if isinstance(a, dict)}
    for cand, how in ((requested, "requested"), (configured, "configured")):
        if not cand:
            continue
        a = by_id.get(cand)
        if a is None or not _live(a):
            return None, f"{how} rehome target {cand} is not a live aspiration"
        return a, how
    flagged = [a for a in items if _live(a) and a.get("recurring_home") is True]
    if flagged:
        return flagged[0], "recurring_home flag"
    ranked = sorted((a for a in items if _live(a) and a.get("status") == "active"
                     and _find_recurring_goals(a)),
                    key=lambda a: (-len(_find_recurring_goals(a)), str(a.get("id"))))
    if ranked:
        return ranked[0], "most recurring goals"
    return None, "no live aspiration carries recurring goals or a recurring_home flag"


def _rehome_recurring_goals(asp: Dict[str, Any], asp_id: str,
                            target: Dict[str, Any], warnings: List[str],
                            reason: str) -> List[str]:
    """Move every live recurring goal of `asp` into `target` (SAME goal id —
    the id is the record's identity across the fleet) and turn the copy left
    behind into a `superseded` pointer (`rehomed_to`) with recurring=false, so
    no sweep ever reads the archived copy as a live ritual again. Idempotent:
    a goal the target already holds is not duplicated. Returns the moved ids.

    Why re-home rather than disposition (g-357-31, measured 2026-08-30 on a
    downstream deployment): the selector never reads the archive and all three
    cadence instruments (cadence canary, precondition sweep, overdue_ratio) are
    scoped to the selectable queue, so a recurring goal that rides into the
    archive is undetectably dead — the archive-time invariant is the ONLY
    possible detector."""
    moved: List[str] = []
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    have = {g.get("id") for g in (target.get("goals") or []) if isinstance(g, dict)}
    for g in _find_recurring_pending(asp):
        gid = g.get("id")
        if gid not in have:
            adopted = dict(g)
            # A rehomed recurring goal is WORKABLE work, not a candidate: it
            # rides into the live container to keep firing its ritual, so it
            # must land SELECTABLE (pending), never at whatever status the
            # source copy carried (). Measured:  was
            # rehomed out of an archived parent at status candidate, landed
            # candidate in the live container, and the starvation detector then
            # read it as merely unpicked for 9 days — a candidate is outside the
            # selector's pool, so "rehomed, still firing" was false from the
            # first hour. The source status is preserved in rehome_reason for
            # the audit trail; the live copy is pending.
            prior_status = adopted.get("status")
            adopted["status"] = "pending"
            adopted["rehomed_from"] = asp_id
            adopted["rehomed_at"] = now
            adopted["rehome_reason"] = reason
            if prior_status and prior_status != "pending":
                adopted["rehome_source_status"] = prior_status
            target.setdefault("goals", []).append(adopted)
            have.add(gid)
        g["status"] = "superseded"
        g["recurring"] = False
        g["rehomed_to"] = target.get("id")
        g["rehomed_at"] = now
        g["superseded_by_goal"] = gid
        g["disposition_reason"] = reason
        moved.append(str(gid))
    if moved:
        _recompute_progress(target)
        _recompute_progress(asp)
        warnings.append(
            f"REHOMED {len(moved)} recurring goal(s) from {asp_id} to "
            f"{target.get('id')} (un-strandable recurring invariant, g-357-31): "
            f"{', '.join(moved)}.")
    return moved


def _rehome_or_refuse(items: List[Dict[str, Any]], asp: Dict[str, Any],
                      asp_id: str, ctx, warnings: List[str], verb: str):
    """Archive-time guard shared by complete / complete-intent / retire: re-home
    the aspiration's live recurring goals into a live container, or return the
    400 that REFUSES the archive. None = nothing to do or re-homed."""
    from ..server import Response
    pending = _find_recurring_pending(asp)
    if not pending:
        return None
    requested = (ctx.query.get("rehome_target") or "").strip() or None
    configured = _load_rehome_container(ctx.paths.project_root)
    target, how = _recurring_rehome_target(items, asp_id, requested, configured)
    if target is None:
        rg_ids = ", ".join(str(g.get("id")) for g in pending)
        return Response.error(400, "recurring_rehome_target_missing",
            f"{asp_id} still carries {len(pending)} live recurring goal(s): {rg_ids}. "
            f"Refusing to {verb}: an archived recurring goal is unreachable by the "
            f"selector and every cadence instrument (g-357-31), and no live container "
            f"can adopt them ({how}). Pass rehome_target=<live asp id>, flag a live "
            f"aspiration `recurring_home: true`, set recurring.rehome_container in "
            f"core/config/aspirations.yaml, or set recurring=false on the goals.")
    _rehome_recurring_goals(
        asp, asp_id, target, warnings,
        f"parent {asp_id} archived via {verb}; recurring goals are un-strandable — "
        f"re-homed to {target.get('id')} ({how}) (g-357-31)")
    return None


def _find_shape_recurring_corrupted(asp: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return goals with recurring-shape fields (interval_hours +
    lastAchievedAt) but recurring=false AND status=completed.

    Mirrors aspirations.py — these goals would otherwise drift into archive
    via the completed-status path while still carrying recurring metadata.
    A goal with a non-empty ``retired_at`` was retired on purpose and is not
    this shape (g-115-11537).
    """
    return [g for g in asp.get("goals", [])
            if g.get("status") == "completed"
            and not g.get("recurring")
            and g.get("interval_hours")
            and g.get("lastAchievedAt")
            and not g.get("retired_at")]


def _normalize_terminal_goals_in(asp: Dict[str, Any]) -> None:
    """Clear defer/blocker state on terminal-status goals. Idempotent.

    Mirrors aspirations.py _normalize_terminal_goals_in for a single asp.
    """
    for g in asp.get("goals", []) or []:
        if g.get("status") in _TERMINAL_GOAL_STATUSES:
            # completed_at stamp
            if g.get("status") == "completed" and "completed_at" not in g:
                g["completed_at"] = datetime.now().isoformat(timespec="seconds")
            # Clear defer/blocker state
            for key in ("defer_reason", "defer_reason_set_at", "deferred_until",
                        "blocked_by", "blocked_since", "blocker_ref",
                        "defer_first_set_at"):
                if key in g:
                    g[key] = None


def _motivation_tokens(text: str) -> set:
    """Lowercase alphanumeric tokens of >=4 chars from a string."""
    if not text:
        return set()
    return {t for t in re.split(r"[^a-zA-Z0-9]+", text.lower()) if len(t) >= 4}


def _load_idle_supply_config(project_root: Path) -> Dict[str, Any]:
    """`idle_supply` block of core/config/aspirations.yaml over the gate's
    defaults. Tolerates a missing block or file (older checkouts) — the gate
    then runs on DEFAULT_CONFIG rather than silently disabling itself."""
    import yaml
    cfg: Dict[str, Any] = dict(_SUPPLY_DEFAULT_CONFIG)
    try:
        cfg_path = project_root / "core" / "config" / "aspirations.yaml"
        with open(cfg_path, "r", encoding="utf-8") as f:
            block = (_yaml_safe_load(f) or {}).get("idle_supply") or {}
        if isinstance(block, dict):
            cfg.update({k: v for k, v in block.items() if v is not None})
    except (OSError, yaml.YAMLError):
        pass
    return cfg


def _load_plan_check_config(project_root: Path) -> Dict[str, Any]:
    """`plan_check` block of core/config/aspirations.yaml over the gate's
    defaults, plus `enforce` (the write-side switch; g-306-731). Tolerates a
    missing block or file (older checkouts) — the check then runs on
    DEFAULT_CONFIG rather than silently disabling itself; `enforce` defaults
    to False, so a record is never blocked until it is set true on purpose."""
    cfg: Dict[str, Any] = dict(_PLAN_DEFAULT_CONFIG)
    cfg.setdefault("enforce", False)
    try:
        cfg_path = project_root / "core" / "config" / "aspirations.yaml"
        with open(cfg_path, "r", encoding="utf-8") as f:
            block = (_yaml_safe_load(f) or {}).get("plan_check") or {}
        if isinstance(block, dict):
            cfg.update({k: v for k, v in block.items() if v is not None})
    except (OSError, Exception):
        pass
    return cfg


def _load_intent_satisfaction_config(project_root: Path) -> Dict[str, Any]:
    """Load intent_satisfaction config from core/config/aspirations.yaml."""
    cfg_path = project_root / "core" / "config" / "aspirations.yaml"
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = _yaml_safe_load(f) or {}
    return cfg["intent_satisfaction"]


def _load_streak_mult_config(project_root: Path) -> float:
    """Load recurring.streak_mult from core/config/aspirations.yaml.

    Single source of truth for the "streak reset" multiplier — the same
    constant that defines (a) the elapsed window past which a recurring
    goal's currentStreak resets to 1 (this function's reader, complete_by),
    AND (b) the "recovered cadence" envelope used by
    core/scripts/streak-break-reflector.py _auto_resolve_recovered_canaries
    to close transient session-gap canaries. Sync is now structural —
    both readers pull from this key, so a drift between them is
    impossible (g-115-929, 2026-05-18).

    Fail-open: any read/parse error falls back to 2.0 (the historical
    literal). Bounded by `modifiable.recurring.streak_mult: {min: 1.5,
    max: 5.0}` in aspirations.yaml.
    """
    import yaml
    cfg_path = project_root / "core" / "config" / "aspirations.yaml"
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _yaml_safe_load(f) or {}
        v = (cfg.get("recurring") or {}).get("streak_mult")
        if v is None:
            return 2.0
        return float(v)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return 2.0


def _qualifies_as_intent_evidence(g):
    """Single source of truth for "may this goal serve as intent-satisfaction evidence".

    THE COUPLING CONTRACT (g-115-4189). This predicate builds the qualifying POOL
    that caps the evidence threshold. The quality loop in
    _validate_intent_satisfaction re-tests the SAME membership conditions ~15 lines
    below, deliberately NOT by calling this function: it must emit a distinct,
    goal-naming message per condition, and collapsing it into one boolean would
    trade real diagnostic quality for a cosmetic dedup.

    So the two halves are kept in agreement by a TEST, not by shared control flow --
    `test_qualifying_pool_agrees_with_quality_loop` drives both halves over a common
    corpus and fails on any per-goal disagreement. rb-6012's advice is that the
    halves must AGREE, not that they must share code (cf. rb-1915: pin both sides to
    a shared fixture).

    ADDING A CONDITION? Add it HERE and to the quality loop in the SAME change, or
    the pool over-counts and the gate becomes unsatisfiable for records failing only
    the new condition -- which is exactly the g-115-4164 defect this file already
    carries a fix for, reproduced one level down. The test is what makes forgetting
    loud. And this function is MIRRORED in mind_api/src/endpoints/aspirations_write.py
    (guard-547 / guard-2078): change both copies or the daemon -- the LIVE path --
    keeps the old behaviour.
    """
    return (not g.get("recurring")
            and g.get("status") == "completed"
            and bool((g.get("verification") or {}).get("outcomes") or []))


def _validate_intent_satisfaction(
    asp: Dict[str, Any],
    intent_block: Dict[str, Any],
    config: Dict[str, Any],
) -> Tuple[bool, Optional[str]]:
    """Validate an intent_satisfaction block against an aspiration.

    Returns (ok, error_message). Does NOT mutate the aspiration.
    Mirrors aspirations.py _validate_intent_satisfaction.
    """
    import math
    required_keys = {"evidence_goal_ids", "rationale", "superseded_goal_ids"}
    missing = required_keys - set(intent_block.keys())
    if missing:
        return False, f"intent_satisfaction missing required keys: {sorted(missing)}"

    ev_ids = intent_block.get("evidence_goal_ids") or []
    sup_ids = intent_block.get("superseded_goal_ids") or []
    rationale = intent_block.get("rationale") or ""

    if not isinstance(ev_ids, list) or not isinstance(sup_ids, list):
        return False, "evidence_goal_ids and superseded_goal_ids must be lists"

    # Cross-contamination check
    overlap = set(ev_ids) & set(sup_ids)
    if overlap:
        return False, f"goals cannot be both evidence and superseded: {sorted(overlap)}"

    # Build goal lookup
    goals_by_id = {g.get("id"): g for g in asp.get("goals", [])}
    non_recurring = [g for g in asp.get("goals", []) if not g.get("recurring")]

    # Evidence cardinality
    scope = asp.get("scope", "project")
    scope_min = config["min_evidence_by_scope"].get(scope, 3)
    # Cap the ceiling by the QUALIFYING pool — keep byte-identical in intent with
    # aspirations.py::_validate_intent_satisfaction, which carries the full rationale
    # (). Short version: the quality loop below accepts only completed,
    # non-recurring goals carrying verification.outcomes, so demanding
    # ceil(0.5 * ALL non-recurring) is unsatisfiable whenever outcome coverage is
    # under 50%. THIS copy is the one that produced the measured refusals — the
    # daemon serves aspirations-complete-intent.sh, and the incident's quoted error
    # matched this function's wording, not the CLI's.
    qualifying = [g for g in non_recurring if _qualifies_as_intent_evidence(g)]
    required = max(scope_min, min(math.ceil(0.5 * len(non_recurring)), len(qualifying)))
    if len(ev_ids) < required:
        if len(qualifying) < scope_min:
            return False, (
                f"aspiration {asp.get('id')} cannot be intent-closed: only "
                f"{len(qualifying)} of {len(non_recurring)} non-recurring goals are "
                f"completed with verification.outcomes, below the scope={scope} floor of "
                f"{scope_min}. Supplying more evidence_goal_ids cannot satisfy this. "
                f"Reachable exits: retire it (aspirations-retire.sh), or make every "
                f"non-recurring goal terminal and close it normally "
                f"(aspirations-complete.sh)."
            )
        return False, (
            f"evidence_goal_ids has {len(ev_ids)}, scope={scope} requires "
            f">={required} (max of {scope_min}-by-scope and "
            f"min(ceil(0.5 * {len(non_recurring)} non-recurring), {len(qualifying)} qualifying))"
        )

    # Evidence quality
    for gid in ev_ids:
        g = goals_by_id.get(gid)
        if g is None:
            return False, f"evidence goal {gid} not in aspiration {asp.get('id')}"
        if g.get("recurring"):
            return False, f"evidence goal {gid} is recurring; cannot count toward intent satisfaction"
        if g.get("status") != "completed":
            return False, f"evidence goal {gid} has status={g.get('status')}; must be completed"
        outcomes = (g.get("verification") or {}).get("outcomes") or []
        if not outcomes:
            return False, f"evidence goal {gid} has no verification.outcomes"

    # Superseded goals validation
    for gid in sup_ids:
        g = goals_by_id.get(gid)
        if g is None:
            return False, f"superseded goal {gid} not in aspiration {asp.get('id')}"
        if g.get("recurring"):
            return False, f"superseded goal {gid} is recurring; recurring goals cannot be superseded"
        if g.get("status") in _TERMINAL_GOAL_STATUSES:
            return False, f"superseded goal {gid} already terminal (status={g.get('status')})"

    # After supersession completeness
    sup_set = set(sup_ids)
    remaining_unfinished = [
        g for g in non_recurring
        if g.get("status") not in _TERMINAL_GOAL_STATUSES
        and g.get("id") not in sup_set
    ]
    if remaining_unfinished:
        ids = ", ".join(g.get("id", "?") for g in remaining_unfinished)
        return False, (
            f"after supersession, these non-recurring goals would still be unfinished: {ids}. "
            f"Add them to superseded_goal_ids or complete them first."
        )

    # Rationale length
    if len(rationale) < 40:
        return False, f"rationale too short ({len(rationale)} chars); need >=40"

    # Motivation overlap
    motivation = asp.get("motivation") or ""
    mtokens = _motivation_tokens(motivation)
    if not mtokens:
        return False, (
            f"aspiration {asp.get('id')} has no motivation; "
            f"intent-satisfaction requires a non-empty motivation"
        )
    rtokens = _motivation_tokens(rationale)
    if not (mtokens & rtokens):
        return False, (
            f"rationale shares no tokens with motivation; "
            f"quote the motivation text explicitly. "
            f"Motivation tokens: {sorted(mtokens)[:10]}..."
        )

    return True, None


def _append_jsonl(path: Path, item: Dict[str, Any]) -> None:
    """Append a single record to a JSONL file (for archive writes)."""
    assert_not_cruft(path.parent, "mkdir (_append_jsonl)")
    path.parent.mkdir(parents=True, exist_ok=True)
    # aspirations-archive.jsonl is S3-backed. Every caller reads the LIVE file
    # and appends here, so the archive itself is never pulled and the append
    # extends a stale mirror (). Fail-open.
    from storage_backend import ensure_local_before_append
    ensure_local_before_append(path)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=True) + "\n")


def _archive_replace_row(existing: Dict[str, Any],
                         incoming: Dict[str, Any]) -> Dict[str, Any]:
    """The archive row that results from archiving `incoming` when the archive
    ALREADY holds `existing` for the same id. Aspiration-level fields: incoming
    wins (it is the newest state). Goals: UNION by id, incoming wins on a
    same-id clash, and a goal only the EXISTING row holds is KEPT.

    The keep clause is the whole point. An archive row is the LAST home a
    terminal goal record has (eviction re-homes nothing — see
    aspirations-evict-completed.py "WHERE THE RECORDS GO"), and a resurrected
    live copy is a stale SNAPSHOT that can carry FEWER goals than the row it
    replaces. Measured 2026-08-16 on the first live run of the resurrection
    reconcile: asp-240's live copy carried 2 goals, its archive row 7; a
    wholesale replace dropped g-240-102/103/104/105/47 from the archive
    (recovered from the S3 object version). Wholesale replace was
    g-115-2604's shape; the union is what it should have been."""
    out = dict(incoming)
    incoming_goals = [g for g in (incoming.get("goals") or []) if isinstance(g, dict)]
    have = {g.get("id") for g in incoming_goals}
    kept = [g for g in (existing.get("goals") or [])
            if isinstance(g, dict) and g.get("id") not in have]
    if kept:
        out["goals"] = incoming_goals + kept
    return out


def _archive_upsert(archive_path: Path, asp: Dict[str, Any]) -> str:
    """Write `asp` into the archive: REPLACE the row that already carries its
    id (via _archive_replace_row — goals unioned, never dropped), else append.
    Returns "replaced" | "appended".

    g-115-2604 gave archive_sweep replace-by-id because a record can already
    sit in the archive when it is archived again — the live copy was
    RESURRECTED (merge_aspirations is a union by id: an aspiration retired on
    one box is re-added the next time a box that still holds it merges a stale
    live file; a delete has no representation in that union) and then
    re-completed / re-retired. The three single-record boundaries
    (complete, complete-intent, retire) kept a bare append, so exactly the
    aspirations most likely to be archived twice were the ones that doubled
    their archive row (goal-completion audit, 2026-08-16). Same lock, same
    fenced write path as archive_sweep; a miss is a plain append."""
    archive = _read_jsonl(archive_path)
    for i, existing in enumerate(archive):
        if isinstance(existing, dict) and existing.get("id") == asp.get("id"):
            archive[i] = _archive_replace_row(existing, asp)
            _atomic_write_jsonl(archive_path, archive)
            return "replaced"
    _append_jsonl(archive_path, asp)
    return "appended"


def _reconcile_resurrected(items: List[Dict[str, Any]],
                           archive: List[Dict[str, Any]],
                           warnings: List[str]) -> List[str]:
    """Re-apply the archive's disposition to RESURRECTED live copies.

    THE CLASS (goal-completion audit, 2026-08-16 — measured 9 of 29 live
    aspirations also present in the archive; 8 were resurrected retirements,
    7 of them cross-world asp-xw-* stubs the 2026-08-10 sprint had retired as
    duplicates of native goals): merge_aspirations is a UNION by aspiration
    id, so removing a record from the live file (retire / complete /
    archive_sweep) has no representation a peer's merge can see. Any box that
    still holds the pre-retirement copy re-adds it, PRISTINE — goals back to
    pending, no outcome_note, no last_modified — and the stub is selectable,
    digest-emailed, and zombie-flagged again while the archive says it was
    dispositioned. Same shape as write-loss lane (l) in the
    daemon-only-architecture tree node ("a local delete having no
    representation in the sync protocol so a read-through overlay resurrects
    it"), one store up.

    THE PREDICATE lives in core/scripts/_aspirations_resurrection.py — the
    single source of truth shared with the read-only detector behind the
    /verify-learning check (aspirations-resurrection-scan.py), so the sweep
    and the alarm can never disagree about what a resurrection is. This
    function is the APPLY side: for each (live goal, archived goal) pair the
    predicate returns, the archive's disposition comes back — status + the
    outcome fields the archive recorded — and when every remaining live goal
    is terminal and nothing post-dates the archive, the aspiration is
    re-marked with the archive's status so the classification loop below
    archives it (replace-by-id, goals unioned) and drops it from the live
    file. Left alone, on purpose (the predicate's post_archive_work): a live
    goal the archive never saw (asp-328 shape: new goals filed against a
    completed aspiration), a claim, or a last_modified past the stamp — a
    sweep never overrules a live hand. Report-first is unnecessary for a stale
    copy: the disposition this writes is one the archive records. It is NOT a
    decision about the goal when the retirement itself auto-dispositioned it
    (stranded_on_retire), so a WHOLESALE re-application, or one that would
    leave a lane with no live monitor, is refused by the predicate's guards
    (g-306-627, _aspirations_resurrection THE GUARDS) and reported above.

    A RECURRING pair is applied differently (g-115-13424). That stale copy is
    not pristine: it carries counters and notes up to the day it went stale,
    and the archived twin is the LATER state of the same record. So the copy
    BECOMES the twin, field for field, with recurring forced false.
    Field-by-field adoption would let the older copy win the replace-by-id
    below and roll the archive row's twin back, and a goal left recurring
    would trip the recovery pass below, which un-archives the lane and resets
    the goal to pending. Returns the ids of the re-dispositioned goals."""
    by_id = _resurrection.archive_by_id(archive)
    homes = _resurrection.open_homes(items)
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    touched: List[str] = []
    for a in items:
        arch = by_id.get(a.get("id"))
        if not arch:
            continue
        res = _resurrection.assess(a, arch, homes)
        pairs, post_archive_work = res.pairs, res.post_archive_work
        if res.guard:
            warnings.append(
                f"RESURRECTION RECONCILE REFUSED: {a['id']} is archived "
                f"(status={arch.get('status')}, "
                f"{_resurrection.archive_terminal_stamp(arch) or 'undated'}) and its live "
                f"copy ({a.get('status')}) pairs with {res.pair_count} archived goal(s), "
                f"more than the {_resurrection.WHOLESALE_PAIR_LIMIT} a stale copy can carry; "
                f"left untouched"
                + (f" - the live copy has work since the row ({'; '.join(res.life)}), so "
                   f"the archive row is the stale side (g-306-627)."
                   if res.life else
                   " - no work since the row, so this needs a person: re-run complete or "
                   "retire to re-archive it, or reopen it (g-306-627)."))
        elif res.kept_recurring:
            warnings.append(
                f"RESURRECTION RECONCILE KEPT: {a['id']} has work since its archive row, so "
                f"{len(res.kept_recurring)} recurring goal(s) whose copy is the lane's only "
                f"live monitor were left alone: {', '.join(res.kept_recurring[:5])}"
                + (" ..." if len(res.kept_recurring) > 5 else "") + " (g-306-627).")
        if not pairs:
            continue
        stamp = _resurrection.archive_terminal_stamp(arch)
        redispositioned: List[str] = []
        for g, ag in pairs:
            if g.get("recurring"):
                g.clear()
                g.update(copy.deepcopy(ag))
                g["recurring"] = False
            else:
                g["status"] = ag["status"]
                for f in ("outcome_note", "key_finding", "completed_date",
                          "completed_by", "closed_via", "outcome_class",
                          "skipped_at", "disposition_reason",
                          "stranded_on_retire"):
                    if ag.get(f) is not None and g.get(f) in (None, ""):
                        g[f] = ag[f]
            g["resurrection_reconciled_at"] = now
            redispositioned.append(g["id"])
        # The pairs just above were overwritten in place (a recurring copy BECOMES its terminal
        # archive twin), so the homes map built before the loop is stale: the next aspiration
        # would still count this one as a second live home and overwrite its own copy too,
        # leaving a recurring monitor with none ( F-A).
        homes = _resurrection.open_homes(items)
        _recompute_progress(a)
        touched.extend(redispositioned)
        still_open = [g["id"] for g in a.get("goals") or []
                      if not g.get("recurring")
                      and g.get("status") not in _TERMINAL_GOAL_STATUSES]
        rearchived = False
        if not post_archive_work and not still_open:
            a["status"] = arch["status"]
            a["archived"] = True
            for key in ("retired_at", "completed_at"):
                if arch.get(key) and not a.get(key):
                    a[key] = arch[key]
            rearchived = True
        warnings.append(
            f"RESURRECTION RECONCILE: {a['id']} is archived "
            f"(status={arch.get('status')}, {stamp or 'undated'}) but a live "
            f"copy resurfaced carrying {len(redispositioned)} goal(s) the "
            f"archive had already dispositioned; re-applied the archived "
            f"disposition to {', '.join(redispositioned)}"
            + (" — aspiration re-marked for archival." if rearchived
               else f" — aspiration kept live (post-archive work: "
                    f"{'new/claimed/modified goals' if post_archive_work else 'open goals ' + ', '.join(still_open)})."))
    return touched


def complete(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/complete?asp_id=<a>&source=<world|agent>

    Steps:
      1. Parse params (asp_id, source, force, intent_satisfied + body)
      2. Lock → read → guards → archive → remove → write → unlock
      3. Return completed aspiration JSON

    Query params:
      asp_id   (required) — aspiration ID (asp-NNN)
      source   (optional, default "world") — "world" or "agent"
      force    (optional, default "false") — skip recurring/unfinished guards

    Headers:
      X-Mind-Agent — agent name for history/changelog

    Body (JSON, optional):
      When intent_satisfied=true in query, body is the intent_satisfaction
      block: {evidence_goal_ids, rationale, superseded_goal_ids}
    """
    from ..server import Response

    # --- Parse query params ---
    asp_id = (ctx.query.get("asp_id") or "").strip()
    if not asp_id:
        return Response.error(400, "missing_asp_id", "asp_id query param is required")
    if not _ASP_ID_RE.match(asp_id):
        return Response.error(400, "invalid_asp_id", f"Invalid aspiration ID: {asp_id}")

    source = (ctx.query.get("source") or "world").strip()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", f"source must be 'world' or 'agent', got '{source}'")

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    force = (ctx.query.get("force") or "").strip().lower() in ("true", "1", "yes")
    intent_satisfied = (ctx.query.get("intent_satisfied") or "").strip().lower() in ("true", "1", "yes")
    # : the closer's needle block rides the body under needle_satisfied=true
    # (mutually exclusive with intent_satisfied — the intent block is the
    # statement in that case, rationale mode).
    needle_satisfied = (ctx.query.get("needle_satisfied") or "").strip().lower() in ("true", "1", "yes")

    # : closure-gate override (per-gate header wins; --override-all
    # fans into the slot when unset, mirroring add()).
    bulk_override = _header_override(ctx, "X-Mind-Override-All")
    raw_override_close = _header_override(ctx, "X-Mind-Override-Supply-Close")
    close_bulk_slots: List[str] = []
    if bulk_override and raw_override_close is None:
        close_bulk_slots.append("override_supply_close")
    override_close = raw_override_close or bulk_override
    # Outcome-ledger close gate: same precedence (per-gate header wins).
    raw_override_proof = _header_override(ctx, _OUTCOME_PROOF_HEADER)
    if bulk_override and raw_override_proof is None:
        close_bulk_slots.append("override_outcome_proof")
    override_proof = raw_override_proof or bulk_override

    agent = _agent_name(ctx)
    live_path, base_dir = _resolve_paths(ctx, source)
    archive_path = base_dir / "aspirations-archive.jsonl"

    # Parse intent_satisfaction body BEFORE lock (mirrors CLI stdin read)
    intent_block = None
    needle_block = None
    if intent_satisfied:
        try:
            intent_block = _parse_body_json(ctx.body)
        except (ValueError, json.JSONDecodeError) as e:
            return Response.error(400, "invalid_body",
                                  f"intent_satisfied requires JSON body: {e}")
        if not isinstance(intent_block, dict):
            return Response.error(400, "invalid_body",
                                  "intent_satisfaction body must be a JSON object")
    elif needle_satisfied:
        try:
            needle_block = _parse_body_json(ctx.body)
        except (ValueError, json.JSONDecodeError) as e:
            return Response.error(400, "invalid_body",
                                  f"needle_satisfied requires JSON body: {e}")
        if not isinstance(needle_block, dict):
            return Response.error(400, "invalid_body",
                                  "needle_satisfaction body must be a JSON object "
                                  '{"statement": str, "artifacts": [str, ...]}')

    warnings: List[str] = []

    # --- Lock + read-modify-write ---
    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            result = _find_aspiration(items, asp_id)
            if result is None:
                return Response.error(404, "aspiration_not_found",
                                      f"Aspiration {asp_id} not found")
            idx, asp = result

            # Guard: refuse recurring goals (unless force)
            recurring = _find_recurring_goals(asp)
            if recurring and not force:
                rg_ids = ", ".join(g["id"] for g in recurring)
                return Response.error(400, "recurring_goals_present",
                    f"{asp_id} contains {len(recurring)} recurring goal(s): {rg_ids}. "
                    f"Recurring goals run perpetually and must not be archived. "
                    f"Set recurring=false on goals to stop, or use force=true.")
            # : force=true may archive the aspiration but must NOT strand
            # its live recurring goals — re-home them into a live container, or
            # refuse the archive outright (force does not override this).
            rehome_err = _rehome_or_refuse(items, asp, asp_id, ctx, warnings, "complete")
            if rehome_err is not None:
                return rehome_err

            # : force skips the recurring and unfinished guards but must not
            # archive an aspiration that is LIVE right now: one that holds a claimed or
            # in-progress goal, or was selected in the last 2 hours. The 2026-11-06
            # force-complete of asp-115 landed 6 min after its last selection while it
            # held a worker's claim. The audited bypass is --confirm-active "<reason>".
            if force:
                confirm_active = _header_override(ctx, "X-Mind-Confirm-Active")
                live_held = [
                    g for g in asp.get("goals", [])
                    if g.get("status") not in _TERMINAL_GOAL_STATUSES
                    and (g.get("status") == "in-progress" or g.get("claimed_by"))
                ]
                recently_selected = False
                try:
                    _ls = asp.get("last_selected")
                    if _ls:
                        recently_selected = (datetime.now() - datetime.fromisoformat(str(_ls))).total_seconds() < 7200
                except (ValueError, TypeError):
                    recently_selected = False
                if (live_held or recently_selected) and not confirm_active:
                    held_ids = ", ".join(g.get("id", "?") for g in live_held) or "none"
                    return Response.error(409, "force_on_active_aspiration",
                        f"{asp_id} is live: claimed or in-progress goals [{held_ids}], "
                        f"selected within the last 2 hours: {recently_selected}. "
                        f"force=true would archive it under a running Body. "
                        f"Pass --confirm-active \"<reason>\" (audited) if this is intended.")
                if (live_held or recently_selected) and confirm_active:
                    warnings.append(f"force-complete of live {asp_id} confirmed: {confirm_active}")

            # Intent-satisfied pathway
            if intent_block is not None:
                config = _load_intent_satisfaction_config(ctx.paths.project_root)
                ok, err = _validate_intent_satisfaction(asp, intent_block, config)
                if not ok:
                    return Response.error(400, "intent_validation_failed", err)
                # Stamp and persist
                intent_block = dict(intent_block)
                intent_block["claimed_at"] = datetime.now().isoformat(timespec="seconds")
                asp["intent_satisfaction"] = intent_block
                # Transition superseded goals
                sup_set = set(intent_block["superseded_goal_ids"])
                for g in asp.get("goals", []):
                    if g.get("id") in sup_set:
                        g["status"] = "superseded"
                        g["superseded_by_aspiration"] = asp["id"]
                _recompute_progress(asp)

            # Guard: refuse unfinished goals (unless force)
            unfinished = _find_unfinished_goals(asp)
            if unfinished and not force:
                uf_summary = "; ".join(
                    f"{g['id']} ({g.get('status', '?')})" for g in unfinished)
                return Response.error(400, "unfinished_goals_present",
                    f"{asp_id} has {len(unfinished)} unfinished goal(s): {uf_summary}. "
                    f"All non-recurring goals must be terminal before archival. "
                    f"Use force=true to override, or intent_satisfied=true.")

            # : closure gate — a record carrying supply_evidence.needle
            # (self-generated under the supply gate) may not close on goal
            # COUNT. The closer states how the delivered work meets the needle
            # (needle_satisfied body, or the intent block's rationale) and
            # names one artifact the operator can use; otherwise the remedy is
            # the NEXT goal, not an archive row. force=true does NOT bypass —
            # only the audited X-Mind-Override-Supply-Close / --override-all.
            close_result = _aspiration_supply_close_eval(
                asp,
                satisfaction=(needle_block if needle_block is not None else intent_block),
                mode=("intent" if (needle_block is None and intent_block is not None) else "needle"),
                override_close=override_close,
                tree_keys=_supply_tree_keys(ctx.paths.world),
                agent_name=ctx.paths.agent_name or "",
                world_dir=ctx.paths.world,
                project_root=ctx.paths.project_root,
                meta_dir=ctx.paths.meta,
                agent_dir=(ctx.paths.agent if getattr(ctx.paths, "agent", None) else None),
                config=_load_idle_supply_config(ctx.paths.project_root),
            )
            if close_result.get("would_block"):
                return Response.json({
                    "error": "aspiration_needle_unmet",
                    "gate": _SUPPLY_CLOSE_GATE_ID,
                    "gate_output": close_result,
                }, status=400)
            if close_result.get("override_applied"):
                warnings.append(
                    f"{_SUPPLY_CLOSE_GATE_ID}: refusal overridden "
                    f"({close_result['override_applied']}) — failures: "
                    + ", ".join(f["check"] for f in close_result.get("failures", []))
                )
            if needle_block is not None and close_result.get("gated"):
                stamped = dict(needle_block)
                stamped["claimed_at"] = datetime.now().isoformat(timespec="seconds")
                asp["needle_satisfaction"] = stamped

            # Outcome-ledger close gate: an aspiration in proven_by of an OPEN
            # outcome (world/knowledge/outcomes.yaml) may not close on goal count. force=true
            # does NOT bypass; only the audited header or --override-all. The
            # ledger queue match (): an agent-queue write never gates on
            # a world-queue lane sharing the same bare asp id.
            proof_result = _outcome_proof_close_eval(
                asp_id, world_dir=ctx.paths.world, override=override_proof,
                agent_name=ctx.paths.agent_name or "", meta_dir=ctx.paths.meta,
                caller="aspirations_write.py:complete", session_id=_request_sid(ctx),
                source=source)
            if proof_result.get("would_block"):
                return _outcome_unproven_response(proof_result)
            warnings.extend(_outcome_proof_warnings(proof_result))

            # Maturity warning (advisory, not blocking)
            scope = asp.get("scope", "project")
            sessions_active = asp.get("sessions_active", 0)
            min_sessions_map = {"sprint": 1, "project": 2, "initiative": 4}
            min_sessions = min_sessions_map.get(scope, 2)
            if sessions_active < min_sessions and scope != "sprint":
                warnings.append(
                    f"MATURITY WARNING: {asp['id']} completing after {sessions_active} "
                    f"session(s) but scope={scope} expects {min_sessions}. "
                    f"Consider adding depth goals.")

            # Mark completed + archived
            asp["status"] = "completed"
            asp["completed_at"] = datetime.now().strftime("%Y-%m-%d")
            asp["archived"] = True

            archived_goal_ids = {g["id"] for g in asp.get("goals", [])}

            # : disposition any open non-terminal goals to 'skipped'
            # BEFORE archiving (mirror retire()/archive_sweep). complete(force=true)
            # falls through the not-force refuse above and would otherwise archive
            # open goals that strand as invisible-pending — no read path or the
            # selector scans aspirations-archive.jsonl (). Idempotent
            # no-op on the normal path where all goals are already terminal.
            _dispositioned = _disposition_open_goals_on_retire(asp, asp_id)
            if _dispositioned:
                warnings.append(
                    f"COMPLETION NOTE: {asp_id} archived with "
                    f"{len(_dispositioned)} open goal(s) auto-dispositioned to "
                    f"'skipped' to prevent invisible-pending stranding "
                    f"(g-115-2882): {', '.join(_dispositioned)}.")

            # Normalize terminal goals before archive (clears stale defer state)
            _normalize_terminal_goals_in(asp)

            # Archive BEFORE removing from live — crash safety:
            # aspiration exists in both (benign) rather than neither (data loss).
            # Upsert, not append: a resurrected copy re-completed here must
            # replace its existing archive row (see _archive_upsert).
            _archive_upsert(archive_path, asp)

            # Remove from live
            items.pop(idx)

            # Clean up blocked_by references to archived goals — reuses the
            # SSoT helper defined alongside update_goal (single definition,
            # both endpoints call it).
            _clear_stale_blockers_inline(items, archived_goal_ids,
                                         repo=ctx.paths.project_root,
                                         archived=[asp])

            # Write live file
            history.snapshot(live_path, base_dir, agent,
                             summary=f"complete {asp_id}")
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=f"complete {asp_id}",
                             lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # : audit a bulk override that reached the closure slot (mirror of
    # add()'s blast-radius record). Best-effort; the helper never raises.
    if bulk_override and close_bulk_slots:
        import hashlib as _hashlib
        bulk_token = _hashlib.sha1(
            bulk_override.encode("utf-8", errors="replace")
        ).hexdigest()[:12]
        _audit_bulk_override(
            bulk_token, bulk_override, close_bulk_slots,
            context={"caller": "aspirations_write.py:complete",
                     "asp_id": asp_id, "source": source},
            world_dir=ctx.paths.world,
            agent_name=ctx.paths.agent_name or None,
            session_id=_request_sid(ctx))

    return Response.json({
        "ok": True,
        "aspiration": asp,
        "warnings": warnings if warnings else None,
    })


def _outcome_unproven_response(proof_result: Dict[str, Any]) -> "Response":  # type: ignore[name-defined]
    """400 body for an outcome-proof-close-gate refusal (three call sites)."""
    from ..server import Response
    return Response.json({
        "error": "outcome_unproven",
        "gate": _OUTCOME_PROOF_GATE_ID,
        "message": proof_result.get("message"),
        "remedy": proof_result.get("remedy"),
        "gate_output": proof_result,
    }, status=400)


def _outcome_proof_warnings(proof_result: Dict[str, Any]) -> List[str]:
    """Warnings a passing outcome-proof evaluation adds to the response."""
    out = list(proof_result.get("warnings") or [])
    if proof_result.get("override_applied"):
        out.append(f"{_OUTCOME_PROOF_GATE_ID}: refusal overridden "
                   f"({proof_result['override_applied']}) — open outcome(s): "
                   + ", ".join(o.get("id") or "unreadable ledger"
                               for o in proof_result.get("outcomes", [])))
    return out


_MAX_RECENT_COMPLETIONS = 50


def complete_intent(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/complete-intent?asp_id=<a>&source=<world|agent>

    Dedicated intent-satisfaction completion endpoint. Always requires the
    intent_satisfaction JSON body — unlike ``complete`` which accepts it as
    an optional ``intent_satisfied=true`` query param.

    Mirrors the intent-satisfied branch of ``complete`` but:
      - No ``force`` flag (intent pathway handles its own guards)
      - No ``intent_satisfied`` query param (always on)
      - Body is REQUIRED (400 on empty/missing)

    Query params:
      asp_id   (required) — aspiration ID (asp-NNN)
      source   (optional, default "world") — "world" or "agent"

    Headers:
      X-Mind-Agent — agent name for history/changelog

    Body (JSON, required):
      {
        "evidence_goal_ids":   ["g-XXX-NN", ...],
        "rationale":           ">=40 chars, must overlap motivation text",
        "superseded_goal_ids": ["g-XXX-NN", ...]
      }
    """
    from ..server import Response

    # --- Parse query params ---
    asp_id = (ctx.query.get("asp_id") or "").strip()
    if not asp_id:
        return Response.error(400, "missing_asp_id", "asp_id query param is required")
    if not _ASP_ID_RE.match(asp_id):
        return Response.error(400, "invalid_asp_id", f"Invalid aspiration ID: {asp_id}")

    source = (ctx.query.get("source") or "world").strip()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", f"source must be 'world' or 'agent', got '{source}'")

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    agent = _agent_name(ctx)
    live_path, base_dir = _resolve_paths(ctx, source)
    archive_path = base_dir / "aspirations-archive.jsonl"

    # Parse intent_satisfaction body (REQUIRED for this endpoint)
    try:
        intent_block = _parse_body_json(ctx.body)
    except (ValueError, json.JSONDecodeError) as e:
        return Response.error(400, "invalid_body",
                              f"JSON body required: {e}")
    if not isinstance(intent_block, dict):
        return Response.error(400, "invalid_body",
                              "body must be a JSON object")

    warnings: List[str] = []

    # --- Lock + read-modify-write ---
    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            result = _find_aspiration(items, asp_id)
            if result is None:
                return Response.error(404, "aspiration_not_found",
                                      f"Aspiration {asp_id} not found")
            idx, asp = result

            # : the intent sweep is the archive path that stranded LIVE
            # recurring goals on a downstream deployment (2026-08-30). Re-home
            # them into a live container before the intent validation; when no
            # container can adopt them the completion is REFUSED — never
            # archived with recurring goals aboard.
            rehome_err = _rehome_or_refuse(items, asp, asp_id, ctx, warnings, "complete-intent")
            if rehome_err is not None:
                return rehome_err

            # Intent-satisfied validation
            config = _load_intent_satisfaction_config(ctx.paths.project_root)
            ok, err = _validate_intent_satisfaction(asp, intent_block, config)
            if not ok:
                return Response.error(400, "intent_validation_failed", err)

            # : closure gate, rationale mode — on a record carrying
            # supply_evidence.needle the rationale must address the NEEDLE in
            # its own terms (the intent validation only checks it against the
            # motivation). No artifact is required here: this path already
            # demands >= N completed evidence goals.
            close_result = _aspiration_supply_close_eval(
                asp, satisfaction=intent_block, mode="intent",
                override_close=(_header_override(ctx, "X-Mind-Override-Supply-Close")
                                or _header_override(ctx, "X-Mind-Override-All")),
                agent_name=ctx.paths.agent_name or "",
                world_dir=ctx.paths.world, project_root=ctx.paths.project_root,
                meta_dir=ctx.paths.meta,
                config=_load_idle_supply_config(ctx.paths.project_root),
            )
            if close_result.get("would_block"):
                return Response.json({
                    "error": "aspiration_needle_unmet",
                    "gate": _SUPPLY_CLOSE_GATE_ID,
                    "gate_output": close_result,
                }, status=400)
            if close_result.get("override_applied"):
                warnings.append(
                    f"{_SUPPLY_CLOSE_GATE_ID}: refusal overridden "
                    f"({close_result['override_applied']}) — failures: "
                    + ", ".join(f["check"] for f in close_result.get("failures", []))
                )

            # Outcome-ledger close gate, the same predicate as complete().
            proof_result = _outcome_proof_close_eval(
                asp_id, world_dir=ctx.paths.world,
                override=(_header_override(ctx, _OUTCOME_PROOF_HEADER)
                          or _header_override(ctx, "X-Mind-Override-All")),
                agent_name=ctx.paths.agent_name or "", meta_dir=ctx.paths.meta,
                caller="aspirations_write.py:complete_intent", session_id=_request_sid(ctx),
                source=source)
            if proof_result.get("would_block"):
                return _outcome_unproven_response(proof_result)
            warnings.extend(_outcome_proof_warnings(proof_result))

            # Stamp and persist
            intent_block = dict(intent_block)
            intent_block["claimed_at"] = datetime.now().isoformat(timespec="seconds")
            asp["intent_satisfaction"] = intent_block

            # Transition superseded goals
            sup_set = set(intent_block["superseded_goal_ids"])
            for g in asp.get("goals", []):
                if g.get("id") in sup_set:
                    g["status"] = "superseded"
                    g["superseded_by_aspiration"] = asp["id"]
            _recompute_progress(asp)

            # Maturity warning (advisory, not blocking)
            scope = asp.get("scope", "project")
            sessions_active = asp.get("sessions_active", 0)
            min_sessions_map = {"sprint": 1, "project": 2, "initiative": 4}
            min_sessions = min_sessions_map.get(scope, 2)
            if sessions_active < min_sessions and scope != "sprint":
                warnings.append(
                    f"MATURITY WARNING: {asp['id']} completing after {sessions_active} "
                    f"session(s) but scope={scope} expects {min_sessions}. "
                    f"Consider adding depth goals.")

            # Mark completed + archived
            asp["status"] = "completed"
            asp["completed_at"] = datetime.now().strftime("%Y-%m-%d")
            asp["archived"] = True

            archived_goal_ids = {g["id"] for g in asp.get("goals", [])}

            # : NO _disposition_open_goals_on_retire call is needed
            # here, unlike complete(force=true)/retire()/archive_sweep(). This
            # path CANNOT strand an open goal: _validate_intent_satisfaction's
            # `remaining_unfinished` guard (above) refuses the completion unless
            # EVERY non-recurring open goal is listed in superseded_goal_ids, and
            # the supersession transition then flips each to status="superseded",
            # which is in _TERMINAL_GOAL_STATUSES. So every non-recurring goal is
            # already terminal by this point (evidence goals were completed;
            # superseded goals are now "superseded"). Adding a disposition call
            # here would be a guaranteed no-op. Analysis recorded so a future
            # fresh-eyes review does not re-flag this as "the uncovered site."

            # Normalize terminal goals before archive (clears stale defer state)
            _normalize_terminal_goals_in(asp)

            # Archive BEFORE removing from live — crash safety (upsert: a
            # resurrected copy re-completed here replaces its archive row).
            _archive_upsert(archive_path, asp)

            # Remove from live
            items.pop(idx)

            # Clean up blocked_by references to archived goals
            _clear_stale_blockers_inline(items, archived_goal_ids,
                                         repo=ctx.paths.project_root,
                                         archived=[asp])

            # Write live file
            history.snapshot(live_path, base_dir, agent,
                             summary=f"complete-intent {asp_id}")
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=f"complete-intent {asp_id}",
                             lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)

    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    return Response.json({
        "ok": True,
        "aspiration": asp,
        "warnings": warnings if warnings else None,
    })


def _team_state_append_completion(world_dir: Path, record: dict,
                                  agent: str) -> Optional[str]:
    """Append a completion record to team-state.yaml recent_completions[].

    Uses locked_modify_yaml directly in-process (saves ~400ms subprocess
    overhead vs shelling out to team-state.py). Returns None on success,
    error string on failure. Ring buffer enforced at MAX_RECENT_COMPLETIONS.
    """
    from _fileops import locked_modify_yaml
    import yaml  # noqa: F811 — local to this rarely-called path

    ts_path = world_dir / "team-state.yaml"
    try:
        def _modifier(state):
            if "recent_completions" not in state:
                state["recent_completions"] = []
            state["recent_completions"].append(record)
            state["recent_completions"] = \
                state["recent_completions"][-_MAX_RECENT_COMPLETIONS:]
            state["last_updated"] = datetime.now().isoformat(timespec="seconds")
            state["last_updated_by"] = agent
            return state

        locked_modify_yaml(ts_path, _modifier, initial={})
        return None
    except Exception as e:
        return str(e)


def _recent_break_actuals(log_path: Path, goal_id: str,
                          window: int = 5) -> List[float]:
    """Last `window` actual_elapsed_hours for goal_id from streak-breaks.jsonl.

    Read-side twin of cargo-cult-detector.py::_recent_actual_cadence (same
    file, same field, same skip-corrupt-lines posture). Fail-open: a missing
    or unreadable file returns [] — the canary basis falls back to the raw
    interval, so a broken read can only make the canary fire MORE, never
    silently suppress it.
    """
    vals: List[float] = []
    try:
        if not log_path.exists():
            return []
        with open(log_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("goal_id") != goal_id:
                    continue
                v = rec.get("actual_elapsed_hours")
                if isinstance(v, (int, float)) and v > 0:
                    vals.append(float(v))
    except OSError:
        return []
    return vals[-window:]


def _streak_break_canary_fields(interval: float, elapsed: float,
                                streak_mult: float,
                                recent_actuals: List[float],
                                signal_gated: bool,
                                min_samples: int = 3) -> Dict[str, Any]:
    """Classify a streak-break emission as canary-worthy vs informational.

    g-115-2310 (g-115-2300 item b): the break RECORD is still emitted
    unconditionally on the raw interval basis — cargo-cult-detector's
    contract-suppression predicate reads actual_elapsed_hours from every
    record and must never starve. These fields only tell
    streak-break-reflector.py which records deserve an Investigate canary:

      canary=False — signal-gated source (fire_when set: interval_hours is
        vestigial, "late" has no meaning), or the recent ACTUAL cadence
        (p50 of the last N same-goal breaks) explains the elapsed window —
        the rb-1391 chronic-late class where a low-priority selection-gated
        goal's interval_hours << its selector-driven effective cadence, so
        a break records on nearly EVERY fire (g-001-01: 25/25).
      canary=True — elapsed exceeds streak_mult x max(interval, recent p50):
        late even by the goal's own demonstrated cadence. Real drift signal.

    Pure function — no I/O; unit-tested in
    core/scripts/tests/test_streak_break_canary_basis.py.
    """
    import statistics
    if signal_gated:
        return {"canary": False,
                "canary_basis_hours": None,
                "basis_reason": "signal_gated"}
    basis = interval
    reason = "interval"
    vals = [float(v) for v in (recent_actuals or [])
            if isinstance(v, (int, float)) and v > 0]
    if len(vals) >= min_samples:
        p50 = statistics.median(vals)
        if p50 > basis:
            basis = p50
            reason = "recent_actual_p50"
    return {"canary": bool(elapsed > streak_mult * basis),
            "canary_basis_hours": round(basis, 2),
            "basis_reason": reason}


def _emit_streak_break_signal_daemon(ctx, goal_id: str,
                                     interval: float,
                                     elapsed: float,
                                     aspiration_id: Optional[str],
                                     streak_mult: float = 2.0,
                                     signal_gated: bool = False) -> None:
    """Append a streak-break event to <agent>/session/streak-breaks.jsonl.

    The sole emission site. Fail-silent so the recurring close path is never
    blocked.

    g-115-2310: emission is UNCONDITIONAL on the raw-interval break test the
    caller already ran — the record additionally carries canary/basis fields
    (see _streak_break_canary_fields) so the reflector can skip filing
    Investigates for informational breaks without starving the cargo-cult
    contract-suppression predicate that reads actual_elapsed_hours here.

    KNOWN RACE (accept-with-doc, g-115-1595): this append shares NO lock with
    the reflector's full-file rewrite (streak-break-reflector.py _write_signals,
    os.replace). An interleave can leave a signal `processed: false` whose
    canary was already filed. Impact is COSMETIC (48h dedup prevents duplicate
    canaries); a lock was deliberately NOT added. Full analysis + revisit
    trigger live in streak-break-reflector.py::_write_signals.
    """
    import sys
    session_dir = ctx.paths.agent / "session"
    assert_not_cruft(session_dir, "mkdir (streak-break session dir)")
    session_dir.mkdir(parents=True, exist_ok=True)
    log_path = session_dir / "streak-breaks.jsonl"
    canary_fields = _streak_break_canary_fields(
        interval, elapsed, streak_mult,
        _recent_break_actuals(log_path, goal_id), signal_gated)
    record = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "goal_id": goal_id,
        "aspiration_id": aspiration_id,
        "expected_interval_hours": interval,
        "actual_elapsed_hours": round(elapsed, 2),
        "lateness_ratio": round(elapsed / interval, 2)
                          if interval > 0 else None,
        **canary_fields,
        "processed": False,
    }
    try:
        # streak-breaks.jsonl lives under agents/<a>/session/, which is NOT
        # machine-local: _EXCLUDE_DIRS carries "sessions" (the per-SID dirs), not
        # "session", so this file syncs to S3 (). It has no merge
        # handler either, which makes a stale-base append costlier here than on a
        # registered store. Fail-open — this block is already best-effort.
        from storage_backend import ensure_local_before_append
        ensure_local_before_append(log_path)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[daemon complete-by] WARN: streak-break signal failed: {e}",
              file=sys.stderr)


def complete_by(ctx):
    """POST /v1/aspirations/complete-by?goal_id=<g>&source=<s>[&agent_name=<a>][&key_finding=<k>]

    Mark a goal completed with agent attribution. The only complete-by path:
    aspirations.py has no such command any more.
    """
    import sys
    from ..server import Response

    params = ctx.query
    goal_id = params.get("goal_id", "")
    if not goal_id:
        return Response.error(400, "missing_goal_id",
                              "goal_id query parameter is required")

    source = params.get("source", "world")
    # : _resolve_paths branches `if source == "agent" else world` with
    # NO error arm, so any value that is not exactly "agent" — a typo (`agnet`),
    # a case variant (`Agent`), a shell-mangled empty string — silently resolves
    # to the WORLD queue and completes a goal there, reporting success. Every
    # sibling write handler rejects here; this one and `retire` did not.
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", f"source must be 'world' or 'agent', got '{source}'")

    agent = params.get("agent_name", "").strip() or _agent_name(ctx)
    # Reject flag-shaped or otherwise malformed agent names. Catches the
    # 2026-05-14 failure mode (.completed_by = '--completed-by'
    # literal).
    if not _AGENT_NAME_RE.match(agent):
        return Response.error(400, "invalid_agent_name",
                              f"agent_name {agent!r} must match "
                              f"[a-z][a-z0-9_-]* (looks like a flag or empty)")
    key_finding = params.get("key_finding", "").strip() or None

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    live_path, base_dir = _resolve_paths(ctx, source)
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    warnings: List[str] = []

    # : a one-shot close here is a close like update_goal's, so it owes the
    # same landing answer: a commit naming this goal that has not reached its branch
    # refuses the close unless the override says who lands it (carried-by: / never-lands:).
    # Only that half of the uncommitted-work gate runs. Dirty framework files and other
    # goals' commits stay off this path, as for the recurring branch (), and a
    # one-shot call on a goal already completed is the reducer's attribution re-call,
    # not a close. Read outside the lock: the gate runs git.
    try:
        _pre = _find_goal(_read_jsonl(live_path), goal_id)
    except OSError:
        _pre = None   # the in-lock read below reports it
    if _pre is not None:
        _pre_goal = _pre[2]["goals"][_pre[1]]
        if not _pre_goal.get("recurring") and _pre_goal.get("status") != "completed":
            unc_result = _uncommitted_work_eval(
                goal_id=goal_id,
                override=_header_override(ctx, "X-Mind-Override-Uncommitted"),
                repo_path=ctx.paths.project_root,
                world_dir=ctx.paths.world,
                agent_name=ctx.paths.agent_name,
                body_role=(ctx.headers.get("x-mind-body-role") or "").strip() or None,
                sid=_request_sid(ctx),
            ) or {}
            own = unc_result.get("own_stranded_repos") or []
            if own:
                scoped = dict(unc_result, stranded_repos=own, dirty_framework_files=[],
                              delivery_would_block=False, undelivered_framework_files=[])
                try:
                    body = _uncommitted_work_refusal(goal_id, scoped)
                except Exception as exc:  # noqa: BLE001 — never an approval (guard-3803)
                    body = {"error": "uncommitted_work_blocked",
                            "gate": "uncommitted-work-gate",
                            "gate_output": scoped,
                            "summary_error": f"{type(exc).__name__}: {exc}"[:200]}
                return Response.json(body, status=400)

    _cwb_obs = None   # : set in-lock on a real close, recorded post-write
    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            result = _find_goal(items, goal_id)
            if result is None:
                return Response.error(404, "goal_not_found",
                                      f"Goal {goal_id} not found")

            asp_idx, goal_idx, asp = result
            goal = asp["goals"][goal_idx]
            _claimed_at_ending = goal.get("claimed_at")  # : read BEFORE either branch pops it
            goal["completed_by"] = agent
            # Persist the caller's one-line finding ON THE GOAL RECORD. Until
            # 2026-08-16 () it was read into a local and forwarded
            # only to team-state's 50-row ring buffer, so the durable, shared,
            # queryable artifact — the record every triage/drain lane reads —
            # never carried it, and the same value evaporated from the world
            # after 50 completions. Set for both branches (a recurring cycle's
            # finding is as real as a one-shot's); never cleared on a re-run
            # without a value, so an earlier finding is not blanked by a bare
            # attribution call. Optional by design — see the team-state note
            # below for why the ring-buffer append stays gated on it.
            if key_finding:
                goal["key_finding"] = key_finding

            #  outcome 5 — compute BEFORE either pop path clears the
            # holder fields this reads. Warn-only; see _nonholder_claim_warning
            # for why completing/releasing must not refuse a non-holder.
            nonholder_warning = _nonholder_claim_warning(
                ctx, goal, goal_id, "complete-by")
            if nonholder_warning:
                warnings.append(nonholder_warning)
                print(f"[daemon complete-by] NON-HOLDER: {nonholder_warning}",
                      file=sys.stderr)

            # Closure would-block observation (). REPORT ONLY, and
            # read before either branch pops the claim. complete-by has NO
            # closure gate: its one-shot branch sets status=completed outright.
            # A recurring call is one cycle close. A one-shot call on a goal that
            # is already completed is the reducer's attribution re-call after
            # update-goal closed it (see the team-state note below), not a close.
            if goal.get("recurring") or goal.get("status") != "completed":
                _cwb_obs = _cwb_observe(ctx, goal, _CWB_PATH_COMPLETE_BY)
                _stamp_closed_via(ctx, goal)  # : this call closes

            if goal.get("recurring"):
                # Recurring: cycle back to pending, update tracking fields.
                goal.pop("claimed_by", None)
                goal.pop("claimed_at", None)
                #  part 2 — stamp BEFORE the pop. Recurring cycles
                # back to pending rather than a terminal status, but this IS
                # the completion of a cycle: it mirrors `completed_by` above,
                # which is stamped unconditionally for both branches.
                _cbs = _completed_by_sid(ctx, goal)
                if _cbs:
                    goal["completed_by_sid"] = _cbs
                goal.pop("claimed_by_sid", None)  # : see release()

                # Compute elapsed BEFORE updating lastAchievedAt
                # A cleared interval_hours (None, ) reads as absent.
                interval = goal.get("interval_hours")
                if interval is None:
                    interval = (goal["remind_days"] * 24 if "remind_days" in goal
                                else 24)
                elapsed = None
                la_str = goal.get("lastAchievedAt")
                if la_str:
                    try:
                        past = datetime.fromisoformat(str(la_str))
                        elapsed = (datetime.now() - past).total_seconds() / 3600.0
                    except (ValueError, TypeError):
                        pass

                goal["lastAchievedAt"] = now
                goal["achievedCount"] = goal.get("achievedCount", 0) + 1

                # : the cycle this stamp records IS the run a
                # dependency pull asked for, so retire the pull in the SAME
                # write that stamps it. recurring-close.sh clears it as the LAST
                # write of a close, after four phases: 4m19s on 2026-09-23
                # (, from the closer's own log), and for that whole window
                # the goal read "just achieved" AND "still pulled". A live signal
                # admits a goal regardless of schedule, so a second run was one
                # selection away. Null, never key removal (: a removal
                # is resurrected by the cross-box merge). Gated, so a goal with
                # no signal gains no key (absence stays the no-op path).
                if goal.get("pull_signal") is not None:
                    goal["pull_signal"] = None

                # Streak reset: missed interval (>streak_mult x) resets to 1.
                # streak_mult lives in core/config/aspirations.yaml
                # recurring.streak_mult — single source of truth shared with
                # core/scripts/streak-break-reflector.py
                # _auto_resolve_recovered_canaries (, 2026-05-18).
                streak_mult = _load_streak_mult_config(ctx.paths.project_root)
                streak_broken = (elapsed is not None
                                 and elapsed > streak_mult * interval)
                if streak_broken:
                    goal["currentStreak"] = 1
                else:
                    goal["currentStreak"] = goal.get("currentStreak", 0) + 1
                goal["longestStreak"] = max(
                    goal.get("longestStreak", 0), goal["currentStreak"])

                # Window streak
                window_mult = goal.get("windowStreakMultiplier", 7)
                window_broken = (elapsed is not None
                                 and elapsed > window_mult * interval)
                if window_broken:
                    goal["windowStreak"] = 1
                else:
                    goal["windowStreak"] = goal.get("windowStreak", 0) + 1
                goal["longestWindowStreak"] = max(
                    goal.get("longestWindowStreak", 0), goal["windowStreak"])

                # Streak-break signal (: streak_mult + fire_when
                # pass through so the record's canary classification uses
                # the same knob as the break test above)
                if streak_broken:
                    # A gate is a fire_when DICT, as every evaluator reads it. Clearing one
                    # writes null (no write path removes a key), and a presence test kept
                    # that goal's canary muted after its gate was gone.
                    _fw = goal.get("fire_when")
                    _emit_streak_break_signal_daemon(
                        ctx, goal_id, interval, elapsed, asp.get("id"),
                        streak_mult=streak_mult,
                        signal_gated=isinstance(_fw, dict) and "type" in _fw)

                goal["status"] = "pending"
            else:
                goal["status"] = "completed"
                goal["completed_date"] = now
                goal["completed_at"] = now
                goal.pop("claimed_by", None)
                goal.pop("claimed_at", None)
                #  part 2 — stamp BEFORE the pop.
                _cbs = _completed_by_sid(ctx, goal)
                if _cbs:
                    goal["completed_by_sid"] = _cbs
                goal.pop("claimed_by_sid", None)  # : see release()

            # : the stored waits this close crossed go in the same write as the claim pop,
            # for a recurring cycle as for a one-shot (a recurring goal carries its waits into the next cycle).
            _retire_note = _retire_spent_waits(goal, _claimed_at_ending)
            if _retire_note:
                warnings.append(_retire_note)

            # : both branches above pop the claim triple, so both owe
            # the recency stamp — see the claim() write site for why an
            # unstamped claim-triple mutation is invisible to
            # coordination_merge._merge_goal. Placed after the branch join
            # rather than inside each arm so a future third branch cannot miss
            # it; still inside the same lock and the same mutation.
            goal["last_modified"] = datetime.now().isoformat(timespec="seconds")

            _recompute_progress(asp)
            items[asp_idx] = asp
            _clear_stale_blockers_inline(items, {goal_id},
                                         repo=ctx.paths.project_root)

            history.snapshot(live_path, base_dir, agent,
                             summary=f"complete-by {goal_id}")
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=f"complete-by {goal_id}",
                             lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # never-success-without-persistence for complete-by (): a
    # swallowed completion PUT re-serves the goal to the selector later (the
    #  reversion class applied to completions). Verify the final
    # in-memory state landed — status for one-shot goals, lastAchievedAt for
    # recurring (whose status stays pending by design). Runs BEFORE the
    # team-state cross-write so downstream records only persisted completions
    # (mirror of add_goal's audit ordering). Conservative fail-open.
    _cb_expected: Dict[str, Any] = {"status": goal.get("status")}
    if goal.get("lastAchievedAt") is not None:
        _cb_expected["lastAchievedAt"] = goal.get("lastAchievedAt")
    if goal.get("recurring"):
        # : the recurring branch cycles status back to `pending`, so
        # `status` is UNCHANGED by this write and cannot witness the claim pop
        # above; `lastAchievedAt` is monotonic ("strictly-newer wins") in
        # coordination_merge._merge_goal, so it survives a reconcile
        # INDEPENDENTLY of the claim fields and cannot witness it either. A
        # lost PUT therefore leaves the goal pending AND still claimed, with
        # nothing read back — the residual-claim shape guard-4775 measures.
        # The NON-recurring branch needs no equivalent: its status IS terminal,
        # and _merge_goal clears the whole claim triple whenever the merged
        # status is terminal, so verifying `status` witnesses it transitively.
        # claimed_by_sid is omitted for the same reason it is omitted from
        # release()'s check below: the triple moves as a UNIT at every merge
        # branch and every write site, so the pair witnesses the sid.
        _cb_expected["claimed_by"] = None
        _cb_expected["claimed_at"] = None
    _cb_ok, _cb_mm = _verify_transition_persisted(live_path, asp["id"],
                                                  goal_id, _cb_expected)
    if not _cb_ok:
        import sys
        # : THIS is the site that produced six un-diagnosable 500s
        # while every write landed. "retry the completion" below is advice the
        # measured failure mode makes ACTIVELY HARMFUL for a recurring goal —
        # each retry re-advances lastAchievedAt and achievedCount, resets the
        # cadence timer, and poisons every downstream freshness reader
        # (guard-5708). Read the mismatch detail before retrying anything.
        _cb_detail = _format_transition_mismatches(_cb_mm)
        print(f"[daemon complete_by] WRITE-LOSS DETECTED: completion of "
              f"{goal_id} returned success-shaped but the authoritative "
              f"store does not carry it (own-cloud silent write-loss, "
              f"g-115-2429) — {_cb_detail}", file=sys.stderr)
        return Response.error(
            500, "complete_not_persisted",
            f"complete-by for {goal_id} did not persist to the "
            f"authoritative store (own-cloud write-loss, g-115-2429); "
            f"retry the completion [{_cb_detail}]")

    # Closure would-block row (): the completion persisted and read
    # back, outside the aspirations lock. See the update_goal record site.
    if _cwb_obs is not None:
        _cwb_record(ctx, goal_id, _cwb_obs)

    # Team-state cross-write AFTER aspirations lock released.
    #
    # BOUND, stated deliberately ( scope item 1). `completed_by` here
    # is the CALLER, exactly as on the goal record — so this surface cannot on
    # its own distinguish the agent that executed a goal from the one that
    # closed it, and nothing pops it, so the contamination persists. That is a
    # KNOWN limit of this store, not an oversight.
    #
    # `executed_by` is deliberately NOT copied in. This record is a derived
    # observability surface; the goal record is the authority and now carries
    # BOTH fields. Duplicating agent attribution into a second store would
    # create a third place to drift, and the sibling writer
    # (iteration-close.sh do_state_update) reaches the value by a different
    # mechanism — so a partial copy would leave rows where the field's absence
    # means "written by the other writer" rather than "no executor", which is
    # precisely the un-auditable ambiguity this goal exists to remove.
    # A reader wanting the executor JOINS on goal_id against the goal record.
    #
    # WHY THIS STAYS GATED ON key_finding (decided 2026-08-16,  Q1,
    # after measuring the reducer's close sequence rather than assuming it):
    # the reducer path already appends this record UNCONDITIONALLY in
    # iteration-close.sh do_state_update (key_finding defaults to "completed"),
    # and it reaches complete-by TWICE per iteration without a key_finding —
    # do_verify's IS_RECURRING branch, then aspirations Phase 5.3 attribution
    # for one-shots — so an unconditional append here would write every reducer
    # close two or three times into a 50-row ring buffer and halve its horizon.
    # The invariant is ONE team-state writer per close path: reducer close ->
    # do_state_update; direct closers (drain / triage / worker retrospective /
    # any caller for whom THIS call is the close of record) -> pass
    # --key-finding and this branch writes the row. Do not "fix" the gate by
    # deduplicating on goal_id instead: recurring goals legitimately recur in
    # the buffer once per cycle, and a goal_id dedup would erase that history.
    if key_finding:
        completion_record = {
            "goal_id": goal_id,
            "completed_by": agent,
            "completed_at": now,
            "key_finding": key_finding,
        }
        err = _team_state_append_completion(
            ctx.paths.world, completion_record, agent)
        if err:
            warnings.append(f"team-state append failed: {err}")

    return Response.json({
        "ok": True,
        "goal": goal,
        "warnings": warnings if warnings else None,
    })


def retire(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/retire?asp_id=<a>&source=<world|agent>[&force=true]"""
    from ..server import Response

    asp_id = (ctx.query.get("asp_id") or "").strip()
    if not asp_id:
        return Response.error(400, "missing_asp_id", "query parameter 'asp_id' required")

    source = (ctx.query.get("source") or "world").strip()
    # : see the identical guard in complete_by. Without it an invalid
    # source resolves to WORLD and archives an aspiration in the wrong queue,
    # reporting success. Retire is the higher-cost half of the pair — it moves a
    # whole aspiration, not one goal.
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", f"source must be 'world' or 'agent', got '{source}'")

    force = (ctx.query.get("force") or "").lower() == "true"
    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard
    live_path, base_dir = _resolve_paths(ctx, source)
    archive_path = base_dir / "aspirations-archive.jsonl"
    agent = _agent_name(ctx)
    warnings: List[str] = []

    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            found = _find_aspiration(items, asp_id)
            if found is None:
                return Response.error(404, "aspiration_not_found",
                                      f"Aspiration {asp_id} not found")

            idx, asp = found

            recurring = _find_recurring_goals(asp)
            if recurring and not force:
                rg_ids = ", ".join(g["id"] for g in recurring)
                return Response.error(400, "recurring_goals_present",
                    f"{asp_id} contains {len(recurring)} recurring goal(s): {rg_ids}. "
                    f"Recurring goals run perpetually and must not be archived. "
                    f"Set recurring=false on goals to stop, or use force=true.")

            # : a forced retire must NOT strand live recurring goals —
            # re-home them into a live container, or refuse the archive.
            rehome_err = _rehome_or_refuse(items, asp, asp_id, ctx, warnings, "retire")
            if rehome_err is not None:
                return rehome_err

            # Outcome-ledger close gate on retire (, finding
            # alpha-fec-retire-path-bypasses-close-gate): retiring an
            # aspiration that proves an OPEN outcome lane in this queue is a
            # way out of the lane, so it is gated exactly like completion.
            # force=true does NOT bypass; only the audited header or
            # --override-all. Placed BEFORE the unfinished-goals disposition so
            # a refused retire mutates nothing.
            proof_result = _outcome_proof_close_eval(
                asp_id, world_dir=ctx.paths.world,
                override=(_header_override(ctx, _OUTCOME_PROOF_HEADER)
                          or _header_override(ctx, "X-Mind-Override-All")),
                agent_name=ctx.paths.agent_name or "", meta_dir=ctx.paths.meta,
                caller="aspirations_write.py:retire", session_id=_request_sid(ctx),
                source=source, action="retire")
            if proof_result.get("would_block"):
                return _outcome_unproven_response(proof_result)
            warnings.extend(_outcome_proof_warnings(proof_result))

            unfinished = _find_unfinished_goals(asp)
            if unfinished:
                uf_summary = "; ".join(
                    f"{g['id']} ({g.get('status', '?')})" for g in unfinished)
                # : disposition open goals to a terminal status BEFORE
                # archiving. Retirement already means "abandonment is
                # intentional" — but leaving these goals non-terminal inside the
                # archive strands them as invisible-pending (no read path or the
                # selector scans aspirations-archive.jsonl), the exact stray
                # class this goal was filed to fix.
                _disposition_open_goals_on_retire(asp, asp_id)
                warnings.append(
                    f"RETIREMENT NOTE: {asp_id} had {len(unfinished)} unfinished "
                    f"goal(s): {uf_summary}. Auto-dispositioned to 'skipped' "
                    f"(abandonment is intentional; prevents invisible-pending "
                    f"stranding in archive — g-115-2860).")

            asp["status"] = "retired"
            asp["completed_at"] = None
            asp["retired_at"] = datetime.now().strftime("%Y-%m-%d")
            asp["archived"] = True

            archived_goal_ids = {g["id"] for g in asp.get("goals", [])}
            _normalize_terminal_goals_in(asp)
            # Upsert: a RESURRECTED copy re-retired here (the sprint-retired
            # asp-xw stubs that came back pristine, 2026-08-16) must replace
            # its archive row, not double it.
            _archive_upsert(archive_path, asp)
            items.pop(idx)
            _clear_stale_blockers_inline(items, archived_goal_ids,
                                         repo=ctx.paths.project_root,
                                         archived=[asp])

            history.snapshot(live_path, base_dir, agent,
                             summary=f"retire {asp_id}")
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=f"retire {asp_id}",
                             lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    return Response.json({
        "ok": True,
        "aspiration": asp,
        "warnings": warnings if warnings else None,
    })


def release(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/release?id=<goal_id>&source=<world|agent>"""
    from ..server import Response

    goal_id = (ctx.query.get("id") or "").strip()
    if not goal_id:
        return Response.error(400, "missing_goal_id",
                              "query parameter 'id' required")

    source = (ctx.query.get("source") or "world").strip()
    # Parity with claim() (). Without this, source=agent, source=bogus
    # and no-source were BYTE-IDENTICAL from outside, which removed the only
    # black-box discriminator for which queue release actually resolved — so a
    # test could not tell a working --source from one the wrapper silently
    # dropped. Newly REFUSED set is exactly the complement of {world, agent}
    # (guard-1562: enumerate what a tightened gate turns away); the wrapper only
    # ever sends those two, so no production caller changes.
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source",
                              "source must be world or agent")
    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard
    live_path, base_dir = _resolve_paths(ctx, source)
    agent = _agent_name(ctx)
    had_claim = False
    nonholder_warning = None
    budget_retype_note = None
    retire_note = None
    waits_to_measure = None

    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            found = _find_goal(items, goal_id)
            if found is None:
                # GATED ON SOURCE (), mirroring claim():4559.
                #
                # THIS GATE IS BEHAVIOR-NEUTRAL TODAY — stated plainly because
                #  prescribed it as a fix and it is not one. MEASURED:
                # the new source=agent release test passes against pre-fix HEAD.
                # The mechanism is that `_resolve_paths(ctx, "agent")` returns
                # the SAME file this fallback re-reads, so reaching here under
                # source=agent means the goal was already absent from that exact
                # path; the second read finds nothing and falls to the same 404.
                # It is kept for parity and as a structural invariant — the
                # refusal below tells the caller to "re-issue with &source=agent",
                # advice that would be absurd if it could ever fire under
                # source=agent. The gate makes that impossible by construction
                # rather than by accident. Do NOT cite it as the fix for the
                # agent-queue release path; that path already worked.
                if source == "world":
                    agent_live = ctx.paths.agent / "aspirations.jsonl"
                    if agent_live.exists():
                        try:
                            agent_items = _read_jsonl(agent_live)
                            if _find_goal(agent_items, goal_id) is not None:
                                # STILL A REFUSAL, on a corrected premise. The
                                # old text — "Agent-queue goals do not carry
                                # claims, so there is nothing to release" —
                                # became FALSE when  taught claim() to
                                # accept source=agent. Acting on it strands a
                                # real claim, and the loop digest reads any
                                # error field as journal-abort, so the caller
                                # never retries. What is true is narrower: this
                                # call did not NAME the agent queue.
                                return Response.error(400, "agent_queue_goal",
                                    f"Goal {goal_id} is in the agent queue, but "
                                    f"this release did not request it "
                                    f"(source=world). Re-issue with "
                                    f"&source=agent to release it. Do NOT read "
                                    f"this as 'agent goals carry no claims' — "
                                    f"they have since g-306-238, and a claim "
                                    f"left unreleased outlives the session that "
                                    f"took it.")
                        except Exception:
                            pass
                return Response.error(404, "goal_not_found",
                    f"Goal {goal_id} not found in {source} queue")

            asp_idx, goal_idx, asp = found
            goal = asp["goals"][goal_idx]
            had_claim = "claimed_by" in goal or "claimed_at" in goal
            # DELIBERATELY NARROWER THAN THE POPS BELOW, which include
            # claimed_by_sid (). Do NOT "fix" this to match them on
            # the strength of the clear_stale_claims comment ~1700 lines below
            # — that comment is about a SWEEPER's SELECTION predicate, and this
            # is not a selection predicate at all. release() is handed a goal
            # by id, so it never has to FIND anything; had_claim has exactly
            # two consumers (the touch_peer_signals("goal-claim-released")
            # block and the response field), and its question is "was this
            # claimed in the sense peers can observe?". goal-selector.py keys
            # availability on `not goal.get("claimed_by")` alone (grep that
            # predicate rather than trusting a line number — this goal was
            # filed citing L3517 for the assignment above, which had already
            # drifted to L3812 by the time it ran); claimed_by_sid appears in
            # the selector only for sibling-body discrimination, so a goal
            # carrying ONLY an orphaned sid was already selectable and nothing
            # becomes newly available on release. Widening the predicate would
            # wake every peer for a no-op. The one real cost of the narrowness
            # is cosmetic and accepted: the response can report had_claim
            # false for a call that did pop a field.
            # : a worker Body never releases a claim it does not
            # hold. Nothing is written: the claim, the status and
            # last_modified stay exactly as the holder left them. `released`
            # appears only on this path, so every other response is unchanged;
            # aspirations-release.sh reads it to clear only the worker's own
            # in-flight records.
            kept_for = _worker_release_keeps_claim(ctx, goal)
            if kept_for == _RELEASE_UNCLAIMED:
                skip_note = (
                    f"release of {goal_id} SKIPPED: nobody holds its claim, so "
                    f"there was nothing to release and nothing was written. Do "
                    f"not retry the release; move on to your next unit "
                    f"(g-115-14968).")
            elif kept_for is not None:
                skip_note = (
                    f"release of {goal_id} SKIPPED: this worker session "
                    f"(sid={(ctx.query.get('sid') or '').strip()}) does not "
                    f"hold the claim. It is held by {kept_for} since "
                    f"{goal.get('claimed_at')}, so the claim was left in place "
                    f"and nothing was written. Do not retry the release; your "
                    f"own in-flight records are cleared, so move on to your "
                    f"next unit (g-115-12306).")
            if kept_for is not None:
                import sys
                print(f"[daemon release] WORKER-SKIP: {skip_note}",
                      file=sys.stderr)
                return Response.json({"ok": True, "goal": goal,
                                      "had_claim": had_claim,
                                      "released": False,
                                      "warnings": [skip_note]})
            # Compute BEFORE the pops — the warning reads the holder fields.
            nonholder_warning = _nonholder_claim_warning(
                ctx, goal, goal_id, "release")
            # : the warning fires only for a LIVE holder (a dormant holder's
            # claim is ordinary cleanup, so the sweeps never reach this branch). A
            # release of a live holder's claim is refused unless the caller states why.
            if nonholder_warning and not (ctx.query.get("force_release") or "").strip():
                return Response.error(
                    409, "release_refused_live_holder",
                    nonholder_warning + " REFUSED, nothing was written. Pass "
                    "--force-release \"<why>\" only for a genuine hand-off (g-115-8196).")
            _claimed_at_ending = goal.get("claimed_at")  # : read BEFORE the pop, for the retire below
            goal.pop("claimed_by", None)
            goal.pop("claimed_at", None)
            # : clear the session stamp WITH the claim it belongs to.
            # Leaving it behind outlives its claim, so the next claimer that
            # sends no sid inherits the previous holder's SID label — making a
            # later collision LESS diagnosable than before slice 1 added the
            # field. The stamp must not survive the claim it describes.
            goal.pop("claimed_by_sid", None)
            # : advance the recency clock in the SAME mutation as the
            # pop, for the reason given at the claim() write site. A cleared
            # claim that does not move last_modified is as invisible to
            # coordination_merge._merge_goal as an unstamped claim was — a peer
            # snapshot still carrying the claim wins LWW and RESURRECTS it,
            # which is the reverted-release failure this goal was filed for.
            goal["last_modified"] = datetime.now().isoformat(timespec="seconds")

            # : CAPTURE THE RELEASE REASON. Optional and additive —
            # with no `reason` query param this block is a no-op and release()
            # behaves byte-identically to before.
            #
            # WHY THIS EXISTS. Release was the ONE exit that recorded nothing
            # about why. The schema carries defer_reason, skip_reason,
            # last_shelve_reason and cross_world_reason — a reason for every
            # other way a goal leaves an agent's hands — and had no released_*
            # counterpart to the claimed_by/claimed_at/claimed_by_sid triple.
            # So when an agent claims a goal, discovers it cannot run HERE, and
            # releases, that measured negative was destroyed at exactly the
            # moment it was produced. Observed on : two agents claimed
            # and released it, the signal was generated twice and lost twice,
            # and every later box re-derived it from scratch.
            #
            # ACCUMULATE, NEVER OVERWRITE. The useful object is the SET of boxes
            # that have tried and failed, so a second box's release must not
            # erase the first's — a scalar here would have recorded exactly one
            # row for the two-agent  case and lost the fact that two
            # DISTINCT boxes failed, which is the whole signal.
            #
            # Consumers must FAIL OPEN: absence of a negative means unmeasured,
            # never "runnable nowhere". Nothing scores off this field yet, by
            # design — the capture accumulates first.
            release_reason = (ctx.query.get("reason") or "").strip()
            if release_reason:
                import socket
                try:
                    box = socket.gethostname() or "unknown"
                except Exception:
                    box = "unknown"
                negatives = goal.get("release_negatives")
                if not isinstance(negatives, list):
                    negatives = []
                # : the TYPED half of the negative. `reason` below is
                # prose and cannot be classified back into a category at usable
                # precision — measured 2026-09-02 (alpha) over the 52 live
                # reason strings: an over-matching locus regex returns 8 with 3
                # true positives (62.5% FP), and an under-matching one misses the
                # Studio-gated rows entirely because they name no host. One live
                # row reading "this box can still run this goal ... NOT FOR LOCUS"
                # MATCHES the locus regex, which is the whole argument in one line.
                #
                # The releasing agent knows the category; asking it for a token
                # removes the inference instead of relocating it. Unrecognised
                # tokens are DROPPED rather than stored, so a consumer can trust
                # that any present `kind` is vocabulary — the wrapper refuses them
                # at rc=1 first, and this is the defence for a direct API caller.
                #
                # ABSENT IS THE NORM AND MUST STAY MEANINGFUL: every row written
                # before this field lacks it, so consumers MUST read absence as
                # UNMEASURED (no penalty), never as "runnable nowhere".
                # Kept in sync with _REASON_KINDS in core/scripts/aspirations-release.sh
                # by test_release_reason_kind.py::test_wrapper_and_daemon_token_sets_agree.
                reason_kind = (ctx.query.get("reason_kind") or "").strip()
                entry_kind = reason_kind if reason_kind in RELEASE_REASON_KINDS else None
                # : a lane-pinned Body's decline is a LANE choice, and kind
                # role hides the row from EVERY worker walk for 24 h. Retype it to locus
                # (hidden per box only) when the claim gate's own question says the
                # standing lane rule excludes this goal for the releasing agent.
                entry_kind = _lane_decline_kind(entry_kind, agent, goal, ctx)
                requested_kind = entry_kind
                entry_kind, budget_retype_note = _self_budget_release_kind(
                    entry_kind, release_reason)
                # : a not-due release with no hold on the goal renews nothing and hides it for
                # 12 h from every box; it is recorded as other, and the note says what to store first.
                entry_kind, no_hold_note = _no_hold_release_kind(entry_kind, goal)
                # : an agent letting go of a read that excludes it says WHICH AGENT may not read,
                # never which Body role: recorded as other, so other agents' workers still see the read.
                entry_kind, reader_note = _excluded_reader_kind(entry_kind, agent, goal)
                budget_retype_note = budget_retype_note or no_hold_note or reader_note
                released_at = datetime.now().isoformat(timespec="seconds")

                # : TYPE THE RELEASE WITH THE RELEASER'S ROLE. A worker's
                # role decline should hold the goal from workers; a reducer's says
                # nothing about them and must not. The wrapper sends
                # X-Mind-Body-Role only for a worker today, so absence is "unknown"
                # and the reader keeps it worker-equivalent (a headerless release must
                # not silently drop its hold); an explicit non-worker value excludes it.
                releaser_role = (
                    (ctx.headers.get("x-mind-body-role") or "").strip().lower()
                    or "unknown")

                # : a worker's role release names the reserved act it rests on, or it
                # is recorded as other. A token outside the vocabulary is dropped like a bad kind.
                role_act = (ctx.query.get("role_act") or "").strip()
                if role_act not in reducer_selection_policy.ROLE_RELEASE_ACTS:
                    role_act = None
                entry_kind, no_act_note = _unnamed_role_release_kind(
                    entry_kind, goal, role_act, releaser_role)
                budget_retype_note = budget_retype_note or no_act_note

                # : a role release from a worker stamps
                # executable_by_role: reducer on an unstamped goal so the
                # reducer floor takes it durably (the 24 h role-release key
                # alone would leave the goal orphaned). Does not strip a
                # host_is pin; fails open per guard-1977.
                goal, stamp_note = _role_release_stamp(
                    entry_kind, goal, releaser_role)
                if stamp_note:
                    budget_retype_note = (budget_retype_note + "; " + stamp_note
                                          if budget_retype_note else stamp_note)

                negatives.append({
                    "box": box,
                    "agent": agent,
                    "kind": entry_kind,
                    "role": releaser_role,
                    **({"kind_requested": requested_kind}
                       if entry_kind != requested_kind else {}),
                    **({"act": role_act} if role_act and entry_kind == "role" else {}),
                    #  (echo, 2026-09-01): cap raised 500 -> 2000
                    # AND truncation made VISIBLE. The list is ALREADY bounded to
                    # 20 entries below, so this per-entry cap was redundant growth
                    # protection whose real effect was destroying executor handoff
                    # notes. MEASURED over 2,759 goals: 15 of 49 live entries
                    # (30.6%) sat exactly at 500 -- every one clipped mid-sentence,
                    # 3 agents, 5 days.  lost two of three design findings
                    # an agent wrote explicitly "for the next executor"; 
                    # was cut WHILE NAMING where its full analysis lived. The
                    # silence is the defect: a reader cannot distinguish a clipped
                    # note from a complete one (rb-654 -- a cap set from an
                    # estimate rather than observed lengths, hiding DATA LOSS;
                    # rb-7994 -- never leave a degraded channel looking clean).
                    # Observed length p50 is 345, so 2000 clears the real
                    # distribution with headroom and the 20-entry bound still caps
                    # total growth.
                    "reason": (
                        release_reason[:2000]
                        + "\u2026[TRUNCATED at 2000 chars \u2014 the rest of this note was NOT stored;"
                        + " long handoffs belong in progress_note]"
                    ) if len(release_reason) > 2000 else release_reason,
                    "at": released_at,
                })
                # Bounded so a goal repeatedly released cannot grow without
                # limit; the newest entries are the ones a consumer wants.
                goal["release_negatives"] = negatives[-20:]

                # : a not-due release of a goal that carries a
                # structured defer says its gate still holds, which is the
                # re-probe the 120 h fail-open waits for. So it renews the
                # defer's clock in this same write. Without this the verdict
                # was thrown away:  drew 7 not-due worker releases
                # and an 8th claim in 13 h (2026-10-16/17), and 
                # 3 claims in under 90 min (2026-11-19), each re-offered at
                # once because defer_reason_set_at stayed past the window.
                # Same predicate as the defer-write gates; a narrative or
                # absent defer is left alone.
                _defer = goal.get("defer_reason")
                if (entry_kind == "not-due" and _defer
                        and not _is_narrative_defer("defer_reason", _defer)):
                    goal["defer_reason_set_at"] = released_at

                # : a not-due release is a measured verdict that the
                # goal's gate still holds. It never evaluated the goal's OWN
                # stored waits, so when a wait already passes the release text
                # is stale, the goal is re-offered at once, the next Body
                # re-derives the same verdict, and the not-due kind stops being
                # honoured. MEASURED on  pass 12: released not-due at
                # 2026-12-11T21:34:13 while pc-370-09-r27-seat-start-or-vwa-
                # verdict returned rc 0; claimed again at 21:35:23. So evaluate
                # the goal's verification.preconditions at this exact moment —
                # command_cache=False, because the whole point is to measure
                # NOW, not reuse a verdict from before the work — and warn,
                # naming each wait that already passes. The warning is
                # non-blocking: the release still happens, because the caller
                # owns the verdict, and a passing wait is evidence the caller
                # should act on, not a refusal. Fail-open throughout: an
                # unevaluable wait is named but not counted as passing.
                if entry_kind == "not-due":
                    # : a wait this claim crossed passes by construction,
                    # so it is not measured: counting it would make every re-park of
                    # a parked goal warn. The write below retires the crossed ones,
                    # except box_local ones, which stay ().
                    stored_waits = [
                        w for w in _wait_hygiene.live_entries(
                            goal.get("verification"), _claimed_at_ending)
                        if not _wait_hygiene.is_crossed(w, _claimed_at_ending)]
                    # Measured AFTER the lock is released (below): each wait runs
                    # live, up to 120 s, and inside the lock N waits held every
                    # world aspiration write for up to N x 120 s.
                    if isinstance(stored_waits, list) and stored_waits:
                        waits_to_measure = list(stored_waits)

            # : the stored waits this claim crossed go in the write that drops the claim,
            # whatever the release kind (a wait stored DURING the claim, before this release, stays).
            retire_note = _retire_spent_waits(goal, _claimed_at_ending)

            # : return in-progress work to the pool. goal-selector.py
            # treats `in-progress` as a SKIP status, so dropping the claim
            # WITHOUT this left the goal unclaimed AND unselectable — released
            # from its holder without returning to the pool, invisible to every
            # agent including the one that released it.
            #
            # This does add a lifecycle write to what is otherwise an ownership
            # primitive, and that deserves the justification the filing asked
            # for: release means "this holder is giving up the work", and work
            # nobody holds is not in progress. The two facts are orthogonal in
            # general (a claimed goal sits at `pending` for its whole execution
            # — the normal resting shape), but they are NOT independent at this
            # exact transition. stranded-claim-sweep.py did both until
            #  removed its own status write, and a caller
            # hand-repairing state after calling release is the tell.
            #
            # Guarded on the exact status so the other callers of release (stop,
            # retire, take-back) cannot launder a `blocked` or terminal goal
            # into `pending` — only work that was actually advanced is reversed.
            #
            # THE SELECTOR-SIDE ALTERNATIVE WAS MEASURED AND IS WRONG, recorded
            # so it is not re-proposed: making the selector skip `in-progress`
            # only when a claim is present looks more principled (it keeps
            # ownership and lifecycle apart) and fixes every path that can
            # strand a goal, not just this one. But collect_candidates runs over
            # the AGENT queue too (source="agent"), and agent-queue goals then
            # carried no claims at all (both queues claim since ).
            # Every in-progress agent-queue goal would therefore have read as
            # orphaned and been re-offered while it was being worked. Live
            # population when measured was 0, so the defect would have shipped
            # silent.
            if goal.get("status") == "in-progress":
                goal["status"] = "pending"

            if nonholder_warning:
                import sys
                print(f"[daemon release] NON-HOLDER: {nonholder_warning}",
                      file=sys.stderr)

            history.snapshot(live_path, base_dir, agent,
                             summary=f"release {goal_id}")
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=f"release {goal_id}",
                             lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # never-success-without-persistence for release (): a swallowed
    # release PUT leaves claimed_by set in the authoritative store — the goal
    # stays claimed on every other box and time-travels back to claimed on
    # THIS one at the next re-sync (the  specimen: an 11:53 release
    # verified against the local mirror, reverted by the 18:21 restart
    # re-sync). Verified unconditionally (not just had_claim): the store copy
    # may carry a claim the stale local mirror lacked. Conservative fail-open
    # (see _verify_transition_persisted).
    _rel_ok, _rel_mm = _verify_transition_persisted(
        live_path, asp["id"], goal_id,
        {"claimed_by": None, "claimed_at": None})
    if not _rel_ok:
        import sys
        _rel_detail = _format_transition_mismatches(_rel_mm)
        print(f"[daemon release] WRITE-LOSS DETECTED: release of {goal_id} "
              f"returned success-shaped but a claim persists in the "
              f"authoritative store (own-cloud silent write-loss, "
              f"g-115-2429) — {_rel_detail}", file=sys.stderr)
        return Response.error(
            500, "release_not_persisted",
            f"release of {goal_id} did not persist to the authoritative "
            f"store (own-cloud write-loss, g-115-2429); retry the release "
            f"[{_rel_detail}]")

    if had_claim:
        try:
            from _wake_signals import touch_peer_signals
            touch_peer_signals("goal-claim-released",
                               agents_root=ctx.paths.agents_root,
                               self_agent=ctx.paths.agent_name)
        except Exception:
            pass

    if waits_to_measure:
        _wait_note = _passing_stored_waits_note(goal_id, waits_to_measure)
        if _wait_note:
            budget_retype_note = (budget_retype_note + "; " if budget_retype_note
                                  else "") + _wait_note

    _warnings = [w for w in (nonholder_warning, budget_retype_note, retire_note) if w]
    return Response.json({"ok": True, "goal": goal, "had_claim": had_claim,
                          "warnings": _warnings or None})


def _passing_stored_waits_note(goal_id: str, stored_waits: list) -> Optional[str]:
    """The STORED-WAIT WARNING for a not-due release (), or None.

    Evaluates each stored wait NOW (command_cache=False: the point is to measure
    this moment, not reuse a verdict from before the work) and names each that
    already passes. Called by release() after its write, outside the aspirations
    lock, because a command wait may run up to 120 s. Advisory and fail-open: an
    unevaluable wait is not counted as passing, and any error gives None."""
    try:
        import predicate as _predicate_mod
        passing = []
        for _w in stored_waits:
            try:
                _r = _predicate_mod.evaluate(_w, command_cache=False)
            except Exception:
                continue  # a broken wait is not a verdict
            if _r.passed and getattr(_r, "evaluable", True):
                _wid = _r.predicate_id
                if not isinstance(_wid, str) or not _wid:
                    _wid = (_w.get("id") if isinstance(_w, dict) else None) or "wait"
                passing.append((_wid, _r.type))
        if not passing:
            return None
        _names = ", ".join(f"{_w} ({_t})" for _w, _t in passing)
        return (
            f"STORED-WAIT WARNING: released not-due, but "
            f"{len(passing)} of {len(stored_waits)} stored "
            f"wait(s) of {goal_id} already PASS at this "
            f"moment: {_names}. The release reason may be "
            f"stale — the wait's gate has opened, so the "
            f"goal may be due now (g-378-18266). Re-check "
            f"the wait before releasing again; if it "
            f"holds, record the measured reason as the "
            f"release --reason, or re-key the wait with "
            f"goal-precondition-set.sh.")
    except Exception:
        return None  # warning is advisory; never block a release


def _retire_spent_waits(goal: Dict[str, Any], claimed_at: Any,
                        now: Optional[datetime] = None) -> Optional[str]:
    """Retire the stored waits the ending claim has crossed, in the caller's lock ().

    gates.stored_waits holds the rule: a stamped wait stored before the claim began is spent, because
    the selector withholds a goal whose stored wait is unmet, so the claim was granted only once it
    held. Called by release(), complete_by() and update_goal()'s terminal-status block, each with the
    claimed_at it read BEFORE popping the claim. Mutates goal["verification"] and returns the one-line
    note for its warnings, or None when nothing was retired. No command is run here: a write path
    cannot evaluate one, and the selector already did.

    DO NO HARM TO THE HOLD. goal_not_due_release_at lifts a not-due release's 12 h hold while a stored
    wait is anchored at or after that release (g-378-17382). A spent wait can carry such an anchor (a
    Body stored it after an earlier not-due release), so retiring it could START a hold the goal was
    not under: a progress release hours later would hide the goal for the rest of the window. When the
    retire would do that nothing is retired and the note says so; a later release retires them.

    Fail-open (guard-142): a goal this cannot read keeps every wait it had.
    """
    import sys  # local-import convention (see _assert_no_prose_drift)

    try:
        new_v, retired = _wait_hygiene.retire_spent(goal.get("verification"), claimed_at)
        if not retired:
            return None
        when = now or datetime.now()
        if (reducer_selection_policy.goal_not_due_release_at(goal, when) is None
                and reducer_selection_policy.goal_not_due_release_at(
                    dict(goal, verification=new_v), when) is not None):
            note = ("kept " + str(len(retired)) + " spent stored wait(s) (" + ", ".join(retired)
                    + "): retiring them would restart the not-due hold of this goal's last release (g-353-13715)")
        else:
            goal["verification"] = new_v
            note = ("retired " + str(len(retired)) + " spent stored wait(s): " + ", ".join(retired)
                    + " (g-353-13715)")
        print("[daemon] " + note, file=sys.stderr)
        return note
    except Exception as err:  # noqa: BLE001 - fail open, the claim still ends
        print(f"[daemon] stored-wait retire skipped: {type(err).__name__}: {err}", file=sys.stderr)
        return None


def _recurring_not_due(goal):
    """The shared due rule, with the same pull-signal bypass goal-selector applies."""
    from _config_overlay import merged_config
    from _recurring_due import not_due_yet
    pull = (merged_config("aspirations.yaml") or {}).get("pull_boost") or {}
    return not_due_yet(goal, pull_enabled=bool(pull.get("enabled", True)),
                       pull_max_age_hours=float(pull.get("max_age_hours", 24.0)))


def _claim_defer_precondition_refusal(goal):
    """Why this deferred goal must NOT be claimed now, or None to let it through.

    g-115-15070: claim() is the chokepoint under the write lock; a selector
    snapshot is stale by construction (a --top 10 walk measures minutes), so a
    Body whose walk ranked a goal BEFORE a release-pair was stored could still
    claim it AFTER — the g-384-27 shape, replayed by g-353-13713 on
    2026-12-14. Two refusals, both read from the goal record this claim is
    about to change, with the SAME SSOT predicates the selector and the two
    defer sweeps use so no two readers ever disagree about "still deferred":

      (a) deferred_until in the FUTURE — the structural time gate, via
          _deferred_until.has_future_deferred_until (the one helper; a past or
          unparseable date is no gate and falls through, so the defer arm decides).
      (b) defer_reason carrying a STRUCTURED_DEFER_PREFIXES prefix (gates.
          defer_classifier) WHILE the goal's stored preconditions still fail —
          the goal was deferred on a world condition that has not come true.
          Pre-filter mirrors the selector's struct_pcs build (dict predicates
          with a "type"); evaluation mirrors _eval_staged_preconditions
          (predicate.evaluate_all, fail_fast, include_skippable=False) but with
          command_cache=False: this is the pre-claim re-check, the exact case
          predicate.evaluate() documents for measuring NOW (g-374-920). A
          structured defer with NO evaluable preconditions refuses nothing —
          vacuous-truth defers (free-form LLM judgment, precondition-defer-
          recheck.py's SKIP class) stay claimable, matching the selector.

    Unevaluable predicates (evaluable=False: allowlist refusal, unsupported
    type) count as failing — the selector filters them the same way (the
    third-verdict field makes the refusal VISIBLE, the fail direction is
    unchanged, guard-3328). The caller wraps this in a fail-open try/except:
    a broken re-check must not wedge the queue.
    """
    if _has_future_deferred_until(goal):
        return (f"deferred_until={goal.get('deferred_until')!r} is in the future "
                f"(structural time gate)")
    reason = (goal.get("defer_reason") or "").strip()
    if not reason or not reason.lower().startswith(
            tuple(p.lower() for p in _STRUCTURED_DEFER_PREFIXES)):
        return None
    pcs = [p for p in (goal.get("verification") or {}).get("preconditions") or []
           if isinstance(p, dict) and "type" in p]
    if not pcs:
        return None  # vacuous truth: nothing structured to re-measure
    try:
        import predicate as _predicate_mod
        results = _predicate_mod.evaluate_all(pcs, mode="fail_fast",
                                              include_skippable=False,
                                              command_cache=False)
    except Exception:
        raise  # the caller's fail-open owns this
    for r in results:
        if not r.passed:
            return (f"defer_reason {reason[:160]!r} carries a structured prefix "
                    f"and precondition {r.predicate_id or r.type!r} still fails "
                    f"(evaluable={r.evaluable}, reason={r.reason[:120]!r})")
    return None


def _audit_cross_lane_claim_inline(ctx, *, goal_id: str,
                                   agent_claiming: str,
                                   intended_agent: str,
                                   justification: str,
                                   category: Optional[str] = None,
                                   title: Optional[str] = None) -> None:
    """Log cross-lane claim override to override-bypass-ledger.jsonl.

    Daemon-specific variant of _override_helpers.audit_cross_lane_claim
    that uses ctx.paths.world instead of module-level WORLD_DIR.
    """
    import hashlib
    import sys
    if not justification or not goal_id:
        return
    token = hashlib.sha1(
        justification.encode("utf-8", errors="replace")).hexdigest()[:12]
    merged_context = {
        "goal_id": goal_id,
        "agent_claiming": agent_claiming,
        "intended_agent": intended_agent,
    }
    if category:
        merged_context["category"] = category
    if title:
        merged_context["title"] = title[:200]
    record = {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "override_token": token,
        "justification": (justification or "")[:1000],
        "gate": "capability-route-gate",
        "agent": ctx.paths.agent_name or None,
        "session_id": None,
        "context": merged_context,
    }
    try:
        from _fileops import locked_append_jsonl
        ledger_path = ctx.paths.world / "override-bypass-ledger.jsonl"
        locked_append_jsonl(str(ledger_path), record)
    except Exception as e:
        print(f"[daemon claim] WARN: cross-lane ledger write failed: {e}",
              file=sys.stderr)


_NO_SID_ENV = "MIND_CLAIM_ALLOW_NO_SID"


def _no_sid_bypass() -> Optional[str]:
    """Escape hatch for audited sid-less claim callers (-b).

    Returns the justification when MIND_CLAIM_ALLOW_NO_SID is set non-empty,
    else None (meaning: refuse).

    FAIL-OPEN (guard-142): if reading the environment raises for ANY reason,
    return a sentinel justification so the claim PROCEEDS. A gate that cannot
    read its own dependency must never wedge the world queue — the failure mode
    of a broken gate is "let the work happen and leave a trace", never "freeze
    the fleet". The sentinel is distinguishable in the ledger from a real
    operator justification, so a rash of them is visible rather than silent.
    """
    import os
    try:
        return (os.environ.get(_NO_SID_ENV) or "").strip() or None
    except Exception:
        return f"gate-dependency-error: {_NO_SID_ENV} read failed, failing open (guard-142)"


def _realloc_config(project_root: Path):
    """`(reallocation_hours, cadence_threshold)` from core/config/aspirations.yaml.

    Returns `(None, None)` on ANY read failure, and a None CLOSES the door it
    governs — an unreadable config must never widen an exemption (guard-3024).
    This also keeps daemon test fixtures on the pre-existing refusal path: their
    tmp project_root carries no core/config, so both doors stay shut and the
    endpoint behaves exactly as it did before this gate existed.
    """
    try:
        cfg_path = project_root / "core" / "config" / "aspirations.yaml"
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _yaml_safe_load(f) or {}
        return ((cfg.get("multi_agent") or {}).get("reallocation_hours"),
                (cfg.get("recurring") or {}).get("realloc_overdue_ratio"))
    except Exception:  # noqa: BLE001
        return None, None


def _realloc_agent_status(ctx) -> Dict[str, Any]:
    """Composed team-state `agent_status` rows, or {} when unreadable.

    Routed through `_team_state.compose_state` — the sharded-row composition
    SSOT — rather than reading the core doc alone, because a per-agent shard row
    holds the authoritative `last_active` and the bare core doc can lag it.
    Fail-open to {}: no rows means no idle agents means no exemption.
    """
    try:
        from _team_state import compose_state
        with open(ctx.paths.world / "team-state.yaml", "r", encoding="utf-8") as f:
            core_doc = _yaml_safe_load(f) or {}
        composed = compose_state(core_doc, ctx.paths.world) or {}
        return composed.get("agent_status") or {}
    except Exception:  # noqa: BLE001
        return {}


def _log_reallocation_exemption(ctx, *, goal_id: str, agent_claiming: str,
                                intended_agent: str,
                                result: Dict[str, Any]) -> None:
    """Record the exemption decision to gate-firings.

    DELIBERATELY NOT override-bypass-ledger.jsonl. An exemption is not a bypass:
    writing it to the ledger would make a gate that never needed overriding
    indistinguishable, in the telemetry used for retirement, from one that was
    overridden (guard-4817) — which is exactly what g-115-3492's outcome 3
    forbids. The trace still exists, so an allowed claim is distinguishable from
    a gate that never fired; it just lands in the store meant for firings.

    Daemon variant passes ctx.paths.meta + agent_name explicitly (the
    module-level _gate_log.META_DIR is frozen at daemon startup).
    """
    try:
        _gate_log.log(
            "reallocation-exempt-gate",
            "pass" if result.get("exempt") else "block",
            caller="aspirations_write.claim()",
            trigger_matched=str(result.get("door") or ""),
            payload=goal_id,
            extra={
                "goal_id": goal_id,
                "agent_claiming": agent_claiming,
                "intended_agent": intended_agent,
                "door": result.get("door"),
                "failed_conjuncts": result.get("failed"),
                "reason": result.get("reason"),
                "source": "daemon",
            },
            meta_dir=ctx.paths.meta,
            agent_name=ctx.paths.agent_name or None,
        )
    except Exception:  # noqa: BLE001 — telemetry must never break a claim
        pass


def _audit_no_sid_claim_inline(ctx, *, goal_id: str, agent_claiming: str,
                               justification: str,
                               title: Optional[str] = None) -> None:
    """Log a sid-less claim bypass to override-bypass-ledger.jsonl.

    Same shape and sink as _audit_cross_lane_claim_inline; distinct `gate` so
    the two bypass classes are separable when auditing the ledger.
    """
    import hashlib
    import sys
    if not justification or not goal_id:
        return
    token = hashlib.sha1(
        justification.encode("utf-8", errors="replace")).hexdigest()[:12]
    context = {"goal_id": goal_id, "agent_claiming": agent_claiming}
    if title:
        context["title"] = title[:200]
    record = {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "override_token": token,
        "justification": (justification or "")[:1000],
        "gate": "claim-sid-gate",
        "agent": ctx.paths.agent_name or None,
        "session_id": None,
        "context": context,
    }
    try:
        from _fileops import locked_append_jsonl
        ledger_path = ctx.paths.world / "override-bypass-ledger.jsonl"
        locked_append_jsonl(str(ledger_path), record)
    except Exception as e:
        print(f"[daemon claim] WARN: no-sid ledger write failed: {e}",
              file=sys.stderr)


def _lane_decline_kind(entry_kind, agent, goal, ctx):
    """: `role` -> `locus` when the releasing agent's standing lane rule
    excludes the goal. Fails open (guard-1977): any error keeps the kind as given."""
    if entry_kind != "role":
        return entry_kind
    try:
        verdict = _lane_pin_eval(
            agent, goal,
            world_dir=getattr(ctx.paths, "world", None),
            meta_dir=getattr(ctx.paths, "meta", None),
            caller="aspirations-release", telemetry=False)
        return "locus" if verdict.get("would_block") else entry_kind
    except Exception as err:
        print(f"[daemon release] WARN: lane-decline retype raised, keeping kind "
              f"{entry_kind}: {type(err).__name__}: {err}", file=sys.stderr)
        return entry_kind


def _excluded_reader_kind(entry_kind, agent, goal):
    """: `role` -> `other` when the goal is a read that excludes the releasing agent, by its text,
    its not_by or its marker tag (gates.independent_read, the claim gate's question). Returns (kind, note|None).

    Text only warns at claim time, so the author's own worker can claim the read, see the warning and let go.
    Role means worker or reducer: typed role, that release stamped executable_by_role=reducer and hid a read
    only alpha could not do from every agent's workers (g-370-12520, 2026-12-22 02:32Z). `other` skips the
    releasing box for 1 h. The goal's own fields are not touched, because the text can be conditional: the note
    names not_by. Fails open (guard-1977): any error keeps the kind as given."""
    if entry_kind != "role":
        return entry_kind, None
    try:
        if _independent_read_eval(agent, goal, caller="aspirations-release",
                                  telemetry=False).get("verdict") == "no-tag":
            return entry_kind, None
    except Exception as err:
        print(f"[daemon release] WARN: excluded-reader retype raised, keeping kind "
              f"{entry_kind}: {type(err).__name__}: {err}", file=sys.stderr)
        return entry_kind, None
    return "other", (
        f"release kind role was recorded as other: the claim gate reads this read as one that excludes "
        f"'{agent}', and role is about worker or reducer, not about which agent. This box skips the goal for "
        f"1 h. If the exclusion always applies and not_by is not set, set it to every agent the read excludes.")


def _no_hold_release_kind(entry_kind, goal):
    """: `not-due` -> `other` when the goal carries no hold at all. Returns (kind, note|None).

    A not-due release says a gate in the world still holds. The release itself keeps the goal out of
    every walk for 12 h (reducer_selection_policy.latest_not_due_release_at) and renews a structured
    defer's clock, but when the goal has no stored wait, no blocked_by, no defer, no deferred_until and
    no fire_when, nothing says WHEN it is due, so the next Body finds the same goal at the end of the
    12 h and releases it again: g-374-2914 was put back 5 times in 8 days by 5 Bodies on 5 boxes
    (2026-12-07, relayed in g-378-17847). A recurring goal is exempt: its interval is its gate. `other`
    skips only the releasing box for 1 h. Fails open (guard-1977): any error keeps the kind as given."""
    if entry_kind != "not-due":
        return entry_kind, None
    try:
        if goal.get("recurring") or goal.get("blocked_by") or goal.get("defer_reason") \
                or goal.get("deferred_until") or goal.get("fire_when"):
            return entry_kind, None
        verification = goal.get("verification")
        if isinstance(verification, dict) and verification.get("preconditions"):
            return entry_kind, None
    except Exception as err:
        print(f"[daemon release] WARN: no-hold retype raised, keeping kind "
              f"{entry_kind}: {type(err).__name__}: {err}", file=sys.stderr)
        return entry_kind, None
    return "other", (
        "release kind not-due was recorded as other: the goal carries no hold (no stored precondition, "
        "blocked_by, defer_reason, deferred_until or fire_when), so nothing says when it is due and a not-due "
        "hold would only re-offer it after 12 h. This box skips the goal for 1 h. Store the gate first "
        "(goal-precondition-set.sh <goal> --entry-stdin, or blocked_by), then release with not-due.")


def _unnamed_role_release_kind(entry_kind, goal, role_act, releaser_role):
    """: `role` -> `other` when a worker's role release names no reserved act. Returns (kind, note|None).

    A role release hides the goal from EVERY worker for 24 h (reducer_selection_policy.latest_role_release_at),
    and _role_release_stamp then reserves it for the reducer until someone clears the field. The reason's prose
    cannot be classified back into a category (62.5% false positives, g-115-8163), so the releaser names the act
    as a token of reducer_selection_policy.ROLE_RELEASE_ACTS, and this asks only whether one is there. Counted
    over 2026-12-08..22: 53 of 146 role releases rested on none of the six acts (another box, a lane, "I may not
    review my own work", a long job), and g-115-817, an hourly alert sweep, was reserved that way.

    Kept as role: a named act; a reducer's own decline, which holds no worker (g-378-17388); and a goal already
    marked executable_by_role: reducer, where the release adds nothing. A goal only its skill reserves reads
    other: the skill keeps every worker off it whatever the release says, and asking the skill bridge would load
    worker_execute and seven modules behind it into the daemon. None of the 146 was such a goal. `other` skips
    only the releasing box, for 1 h. Never refuses a release."""
    if entry_kind != "role" or role_act:
        return entry_kind, None
    if (releaser_role or "").strip().lower() == reducer_selection_policy.ROLE_REDUCER:
        return entry_kind, None
    if reducer_selection_policy.is_reducer_only_row(goal):
        return entry_kind, None
    acts = "; ".join(f"{token} ({what})" for token, what
                     in reducer_selection_policy.ROLE_RELEASE_ACTS.items())
    return "other", (
        "release kind role was recorded as other: it names no act a worker must leave to the reducer, and the "
        "goal is not marked executable_by_role: reducer, so a role hold would only hide it from every worker. "
        "This box skips the goal for 1 h; every other box may take it now. A role release names its act with "
        "--role-act: "
        + acts + ". Any other reason is other, not-due, locus or capability.")


def _self_budget_release_kind(entry_kind, reason):
    """: `not-due` -> `other` when the release reason names the releaser's
    own context budget (the defer-self-budget phrases). Returns (kind, note|None).

    A not-due release hides the goal from EVERY box for 12 h
    (reducer_selection_policy.latest_not_due_release_at) and renews a structured
    defer's clock. A Body's window is a fact about that Body, not the goal: `other`
    skips only the releasing box for 1 h. Measured 2026-11-24: one box wrote 182 of
    the 195 budget-phrased not-due reasons on record, 7 of them in 9 minutes after
    the defer gate (gates/defer_self_budget.py) refused the defer half. Fails open
    (guard-1977): any error keeps the kind as given."""
    if entry_kind != "not-due":
        return entry_kind, None
    try:
        from gates.defer_self_budget import budget_phrases
        phrases = budget_phrases(reason)
    except Exception as err:
        print(f"[daemon release] WARN: self-budget retype raised, keeping kind "
              f"{entry_kind}: {type(err).__name__}: {err}", file=sys.stderr)
        return entry_kind, None
    if not phrases:
        return entry_kind, None
    return "other", (
        "release kind not-due was recorded as other: the reason names this Body's own "
        "context (" + ", ".join("'" + p + "'" for p in phrases) + "), and the next Body "
        "starts with a fresh window. This box skips the goal for 1 h; every other box may "
        "take it now. Use --reason-kind other for a release like this; not-due is for a "
        "gate in the world, named without the budget premise.")


def _role_release_stamp(entry_kind, goal, releaser_role):
    """: on kind=role from a worker, stamp executable_by_role: reducer
    when the field is unset, so the reducer floor takes the goal durably.

    A role release (worker-loop Phase 2.9) records the worker's decline as a
    derived key that ages out in 24 h (reducer_selection_policy.latest_role_release_at).
    The goal then sits unclaimed: on its own box the worker walk drops it
    (worker_execute._walk_drop reads the role-release key), and on another box
    a host_is pin prevents it from reaching the reducer floor. MEASURED 2026-12-16:
    55 goals handed back role in 7 days, only 2 carry executable_by_role.

    The stamp makes the decline durable: executable_by_role=reducer is read by
    the selector's score_goal (reducer_selection_policy clause 1), which hoists
    the goal to the reducer floor regardless of the 24 h window.

    DOES NOT STAMP a goal that carries a host_is pin, and never strips the pin:
    one Body's word must not widen a goal across the fleet, and the releasing
    box cannot tell whether the pin names the reducer's box. Stamping a goal
    pinned to another box would make the contradiction the filing gate
    (gates/constraint_satisfiable.py) refuses, and that gate runs only at
    add-goal, so nothing would catch it later (fixed 2026-12-17).

    Only stamps when the releaser's role is NOT reducer (a reducer's decline says
    nothing about worker eligibility, g-378-17388). Keeps the stamp clearable:
    a later substantive edit or an explicit update-goal can remove it.

    Returns (goal, stamp_note | None). Fail open (guard-1977): any error keeps
    the goal unchanged and returns None."""
    if entry_kind != "role":
        return goal, None
    # A reducer's role decline says nothing about worker eligibility and must
    # not stamp. "unknown" is worker-equivalent (: a headerless
    # release must not silently drop its hold), so it stamps.
    if (releaser_role or "").strip().lower() == "reducer":
        return goal, None
    try:
        existing = str(goal.get("executable_by_role") or "").strip().lower()
        if existing:
            return goal, None  # already stamped, do not overwrite
        gid = goal.get("id") or goal.get("goal_id") or "<unassigned>"
        _ver = goal.get("verification")
        _pcs = _ver.get("preconditions") if isinstance(_ver, dict) else None
        if isinstance(_pcs, list) and any(
                isinstance(p, dict) and p.get("type") == "host_is" for p in _pcs):
            return goal, (
                f"Role release of {gid} did NOT stamp executable_by_role=reducer: "
                f"the goal carries a host_is pin, and a reducer role on a goal "
                f"pinned to another box is a goal no actor can claim. Remove the "
                f"pin, or name the role that runs on the pinned box.")
        goal["executable_by_role"] = "reducer"
        return goal, (
            f"Role release of {gid} stamped executable_by_role=reducer: the "
            f"worker declined on role grounds and the goal had no role declaration, "
            f"so the reducer floor now takes it durably (24 h role-release key "
            f"would have aged out). A host_is pin was NOT stripped. The stamp is "
            f"clearable: a substantive edit or explicit update-goal can remove it.")
    except Exception as err:
        print(f"[daemon release] WARN: role-release stamp raised, goal unchanged: "
              f"{type(err).__name__}: {err}", file=sys.stderr)
        return goal, None


def _audit_lane_pin_override_inline(ctx, *, goal_id: str, agent_claiming: str,
                                    pin_id: Optional[str],
                                    evidence: Optional[list],
                                    justification: str,
                                    category: Optional[str] = None,
                                    title: Optional[str] = None) -> None:
    """Log a lane-pin override to override-bypass-ledger.jsonl ().

    Same shape and sink as the two siblings above; distinct `gate` so the bypass
    classes stay separable when auditing the ledger. `evidence` carries the
    out-of-lane hits the gate matched on, so a reviewer can judge the override
    without re-running the classifier against a registry that may since have
    been re-worded.
    """
    import hashlib
    import sys
    if not justification or not goal_id:
        return
    token = hashlib.sha1(
        justification.encode("utf-8", errors="replace")).hexdigest()[:12]
    context = {"goal_id": goal_id, "agent_claiming": agent_claiming}
    if pin_id:
        context["pin_id"] = pin_id
    if evidence:
        context["out_of_lane_evidence"] = [str(e)[:80] for e in evidence[:4]]
    if category:
        context["category"] = category
    if title:
        context["title"] = title[:200]
    record = {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "override_token": token,
        "justification": (justification or "")[:1000],
        "gate": "lane-pin-gate",
        "agent": ctx.paths.agent_name or None,
        "session_id": None,
        "context": context,
    }
    try:
        from _fileops import locked_append_jsonl
        ledger_path = ctx.paths.world / "override-bypass-ledger.jsonl"
        locked_append_jsonl(str(ledger_path), record)
    except Exception as e:
        print(f"[daemon claim] WARN: lane-pin ledger write failed: {e}",
              file=sys.stderr)


def _load_claim_timeout_hours(project_root: Path) -> Optional[float]:
    """Load multi_agent.claim_timeout_hours from core/config/aspirations.yaml.

    Single source of truth SHARED with goal-selector.py's claim-visibility
    contract: the selector makes a stale-claimed world goal visible again once
    claim_age exceeds this value, and claim() must mirror it (else the two
    disagree and the world queue livelocks — g-115-1841). Fail-open to the
    historical literal 4.0 on any read/parse error OR a missing key; returns
    None ONLY when the key is explicitly null (parity with the selector's
    `claim_timeout_hours is None` legacy branch — no expiry configured -> no
    take-back). Mirrors the fail-open shape of _load_streak_mult_config.
    """
    import yaml
    cfg_path = project_root / "core" / "config" / "aspirations.yaml"
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _yaml_safe_load(f) or {}
        ma = cfg.get("multi_agent") or {}
        if "claim_timeout_hours" not in ma:
            return 4.0
        v = ma["claim_timeout_hours"]
        return None if v is None else float(v)
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        return 4.0


def _hours_since(iso_ts) -> Optional[float]:
    """Hours between now and an ISO-8601 LOCAL timestamp; None on missing or
    unparseable input. Mirrors goal-selector.py hours_since — callers treat a
    None result as 'age unknown'."""
    if not iso_ts:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_ts))
    except (ValueError, TypeError):
        return None
    return (datetime.now() - dt).total_seconds() / 3600.0


# A claim by another session of the SAME agent that is younger than this is treated
# as live whatever the liveness probes say (). The claim record is the
# first thing to reach another box; the holder's heartbeat and in-flight row follow
# later, so the probes read a Body as dormant exactly when it has just claimed. Five
# measured double-claims by two Bodies of one agent fell 3 to 32 s apart and each
# ended in a take-over of a "dormant" holder that was working. The take-over of a
# genuinely dormant holder still happens, once its claim is older than this.
_FRESH_CLAIM_GRACE_S = 300


def _audit_stale_claim_takeback_inline(ctx, *, goal_id: str,
                                       agent_claiming: str,
                                       prior_claimer: str,
                                       claim_age_hours: Optional[float],
                                       effective_timeout_hours: float,
                                       category: Optional[str] = None,
                                       title: Optional[str] = None) -> None:
    """Log a stale-claim take-back to override-bypass-ledger.jsonl.

    When claim() re-assigns a world goal whose prior claim has expired
    (claim_age > effective_timeout, mirroring goal-selector.py's visibility
    contract — g-115-1841), record the steal to the shared audit ledger so
    claim-contention is debuggable (parity with _audit_cross_lane_claim_inline).
    A take-back is sanctioned auto-recovery, NOT a guard bypass, so it carries a
    distinct gate tag ('claim-staleness-takeback') for filtering. Fail-open:
    a ledger write failure never blocks the claim (warn to stderr only)."""
    import sys
    if not goal_id or not prior_claimer:
        return
    age_str = "unknown" if claim_age_hours is None else round(claim_age_hours, 2)
    context = {
        "goal_id": goal_id,
        "agent_claiming": agent_claiming,
        "prior_claimer": prior_claimer,
        "claim_age_hours": (None if claim_age_hours is None
                            else round(claim_age_hours, 2)),
        "effective_timeout_hours": round(effective_timeout_hours, 2),
    }
    if category:
        context["category"] = category
    if title:
        context["title"] = title[:200]
    record = {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "override_token": None,
        "justification": (
            f"stale-claim take-back: prior claim by {prior_claimer} aged "
            f"{age_str}h > {round(effective_timeout_hours, 2)}h timeout")[:1000],
        "gate": "claim-staleness-takeback",
        "agent": agent_claiming or (ctx.paths.agent_name or None),
        "session_id": None,
        "context": context,
    }
    try:
        from _fileops import locked_append_jsonl
        ledger_path = ctx.paths.world / "override-bypass-ledger.jsonl"
        locked_append_jsonl(str(ledger_path), record)
    except Exception as e:
        print(f"[daemon claim] WARN: stale-claim-takeback ledger write "
              f"failed: {e}", file=sys.stderr)


def _audit_cross_session_takeover_inline(ctx, *, goal_id: str,
                                         agent_name: str,
                                         holder_sid: str,
                                         claim_sid: str,
                                         category: Optional[str] = None,
                                         title: Optional[str] = None,
                                         claim_age_s: Optional[float] = None) -> None:
    """Log a same-agent cross-session take-over to override-bypass-ledger.jsonl.

    g-306-329. The take-over was ALREADY logged before this existed — with
    print(file=sys.stderr), from inside the daemon, which no session can read.
    So two things were true at once: the code's own comment claimed the event
    "must leave a trace", and the trace reached nobody. The displaced Body
    learned nothing (measured 2026-08-19: the loser found out at commit-gate
    time, 34 minutes later), and the take-over rate was unmeasurable, so nobody
    could tell whether g-306-328 had reduced it.

    THIS IS THE AUDIT HALF ONLY, AND SHIPPING IT ALONE IS DELIBERATE. g-306-329
    forbids closing the reader-side question by adding a durable field with no
    consumer. This one has a consumer that already exists: the ledger is
    registered merge-append-only in coordination_merge.py, so records from every
    box accumulate rather than colliding, and the established read is a grep by
    gate tag (the same shape hot-path-size-budget.md documents for its own gate):

        grep -c '"gate": "claim-cross-session-takeover"' \\
            "$WORLD_PATH/override-bypass-ledger.jsonl"

    NOTIFYING the displaced session is a separate and much harder problem — no
    channel exists that a worker polls mid-unit (it reads no board between claim
    and close, and its preamble runs only BETWEEN units). That half is NOT
    solved here and must not be reported as solved.

    A take-over of a DORMANT holder is sanctioned recovery, not a guard bypass,
    so it carries its own gate tag for filtering — same reasoning as
    'claim-staleness-takeback' above. Fail-open: a ledger write failure never
    blocks the claim (warn to stderr only)."""
    import sys
    if not goal_id or not holder_sid or not claim_sid:
        return
    context = {
        "goal_id": goal_id,
        "agent": agent_name,
        "displaced_sid": holder_sid,
        "claiming_sid": claim_sid,
    }
    if claim_age_s is not None:
        # : the take-over of a claim younger than _FRESH_CLAIM_GRACE_S is
        # what the grace refuses, so a row below that age after a daemon restart is
        # the grace failing.
        context["displaced_claim_age_s"] = round(claim_age_s, 1)
    if category:
        context["category"] = category
    if title:
        context["title"] = title[:200]
    record = {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "override_token": None,
        "justification": (
            f"cross-session take-over: dormant sid={holder_sid} -> "
            f"sid={claim_sid} (agent {agent_name})")[:1000],
        "gate": "claim-cross-session-takeover",
        "agent": agent_name or (ctx.paths.agent_name or None),
        "session_id": claim_sid,
        "context": context,
    }
    try:
        from _fileops import locked_append_jsonl
        ledger_path = ctx.paths.world / "override-bypass-ledger.jsonl"
        locked_append_jsonl(str(ledger_path), record)
    except Exception as e:
        print(f"[daemon claim] WARN: cross-session-takeover ledger write "
              f"failed: {e}", file=sys.stderr)


def _cross_box_holder_is_live(ctx, agent_name: str, goal_id: str,
                              stale_minutes: float) -> bool:
    """Is this agent's mind LIVE on ANOTHER box and holding `goal_id`?

    Cross-BOX fallback for `_holder_session_is_live_runner` (g-306-132-a,
    trace T2 of the cross-box-two-bodies design). Only consulted when the
    local session evidence is UNANSWERABLE — see that function's docstring.

    WHY A SEPARATE SIGNAL IS REQUIRED. `running-session-id` is
    `sync_tier: machine_local`, so it is ABSENT on every box except the one
    running the loop. guard-2418: a cross-box condition that reads a
    machine_local file another box owns does not error — it silently
    evaluates False, and the absent-file path is indistinguishable from the
    legitimately-false path. That is exactly how a LIVE reducer's claim on
    box B was being taken over from box A with no signal at all.

    WHY GOAL-SCOPED, NOT JUST "IS THE MIND ALIVE". The shard carries NO
    session id (measured: its keys are beliefs / current_focus / in_flight /
    last_active / live_phase / row_updated / session_ended /
    session_goals_completed — `session_ended` and `session_goals_completed`
    are a timestamp and a count, not identifiers). So it cannot answer the
    session-level question directly, and refusing on bare `last_active`
    freshness would refuse whenever the mind is alive ANYWHERE — including
    while it works a DIFFERENT goal, which would break this fix's own
    requirement that "a genuinely dormant cross-box holder is still taken
    over". `in_flight.goal_id` restores the precision: it is positive
    evidence that the live mind is working THIS goal.

    guard-997 is respected by DIRECTION, not worked around. It says
    `in_flight` showing NONE does not prove a goal is unclaimed elsewhere —
    the ABSENCE direction. This reads the PRESENCE direction (in_flight
    present, matching, and fresh), which is the same fresh-is-evidence /
    stale-is-ambiguous asymmetry the caller is built on. guard-997 also
    predates the authoritative single-shard read used here; the staleness it
    warns about is the LOCAL mirror's (guard-980), which
    `read_shard_authoritative(force_fresh=True)` is what finally answers.

    Returns True ONLY on positive confirmation. Every other path — no
    goal_id, unreadable shard, unparseable or stale `last_active`, absent or
    non-matching `in_flight` — returns False, i.e. permits the claim.
    """
    # This module imports sys PER-FUNCTION (see the convention comments at the
    # other `import sys` sites) — it is NOT module-scope. Relying on a bare
    # `sys` here raises NameError, which the except-clause below would swallow
    # into `return False`, leaving this fallback permanently dead while still
    # compiling and passing every test that does not reach the cross-box
    # branch. That is the same silent-False failure this whole function exists
    # to eliminate, so the local import is load-bearing.
    #
    # HOISTED ABOVE THE TRY (F-003 of ). It used to sit after the
    # first guard clause INSIDE the try, so the except-clause's own diagnostic
    # could not reference `sys` for any exception raised before that line —
    # the logging added to make this path visible would itself have raised
    # NameError and been swallowed, restoring the silence it was added to end.
    import sys
    try:
        if not goal_id or not agent_name:
            return False
        scripts_dir = str(ctx.paths.project_root / "core" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from _team_state import LAST_ACTIVE_WRITE_FLOOR_S, read_shard_authoritative
        # Fails open to the LOCAL mirror on any backend error (documented
        # contract). That degradation cannot manufacture a refusal on its
        # own: a stale mirror fails the freshness gate below and permits the
        # claim, which is the direction this function must err in.
        row = read_shard_authoritative(ctx.paths.world, agent_name)
        if not isinstance(row, dict):
            return False
        last_active = row.get("last_active")
        if not last_active:
            return False
        try:
            la = datetime.strptime(str(last_active).strip()[:19],
                                   "%Y-%m-%dT%H:%M:%S")
        except (ValueError, TypeError):
            return False  # unparseable -> ambiguous -> never refuse
        age_s = (datetime.now() - la).total_seconds()
        # The writer floors last_active (): a live holder's stored
        # stamp can trail its latest heartbeat by up to the floor. Without this
        # allowance a holder silent for stale_minutes minus 10 would already
        # read as stale here and lose its in-flight goal to a takeover.
        if age_s > (float(stale_minutes) * 60.0 + LAST_ACTIVE_WRITE_FLOOR_S):
            return False  # STALE is ambiguous, never grounds to refuse
        in_flight = row.get("in_flight")
        if not isinstance(in_flight, dict):
            return False
        return str(in_flight.get("goal_id") or "") == str(goal_id)
    except Exception as e:  # noqa: BLE001 — fail-open, but never silently
        print(f"[daemon claim] WARN: cross-box holder liveness probe for "
              f"{agent_name!r}/{goal_id!r} failed ({type(e).__name__}: {e}); "
              f"treating as not-live", file=sys.stderr)
        return False


def _same_box_body_is_live(ctx, holder_sid: str,
                           stale_minutes: float,
                           agent_name: str) -> bool:
    """Is `holder_sid` a LIVE non-reducer Body of `agent_name` on THIS box?

    Same-BOX sibling of `_cross_box_holder_is_live` (g-306-140), consulted from
    `_holder_session_is_live_runner` when `running-session-id` is readable and
    names a DIFFERENT session than the holder.

    WHY THAT BRANCH NEEDED A SIGNAL AT ALL. Its original reading — "present and
    != holder_sid -> the holder is positively a dormant PRIOR session" — is
    true under one-Body-per-box and FALSE under the Mind/Body split, because
    `running-session-id` names only the REDUCER (body-manifest.py: "the reducer
    is the worker Body holding running-session-id"). So a LIVE worker Body
    lands in exactly the same branch as a dead prior session, and its claim was
    taken over as benign "dormant session" recovery — the worker-vs-worker
    blindness this function closes. Worker-vs-REDUCER was already guarded; only
    worker-vs-worker fell through.

    WHY A HEARTBEAT AND NOT `body_state`. body-manifest.yaml carries a
    `body_state` field, but nothing clears it when a Body crashes, so refusing
    on state alone would convert a transient crash into a PERMANENT wedge —
    the stale-status-field class (rb-4081: an API reported TERMINATED servers
    as status=active). Freshness decays on its own; a state field does not.
    The writer is `core/scripts/heartbeat-tick.sh`, which is supervisor-emitted
    and unconditional (once per loop iteration, once from /start, and every 60s
    from interruptible-sleep.sh during long waits) rather than piggybacked on a
    discretionary step — rb-4589.

    `agent_name` is REQUIRED and names WHOSE Body this is (g-306-148). It was
    absent until the cross-agent caller was added, and the omission was not
    cosmetic: `ctx.paths.session_dir` roots at `ctx.paths.agent`, the BOUND
    agent's dir, so calling this for a FOREIGN holder without it probes
    `agents/<CALLER>/sessions/<foreign-sid>/body-heartbeat` — a path that
    essentially never exists, so the consult returns False every time and the
    branch it was added to guard stays exactly as silent as before. That is the
    bound-agent-only hazard `_cross_agent_holder_is_live` exists as a separate
    function to avoid, reintroduced one layer down. Making the parameter
    REQUIRED rather than optional-with-default is the same F-002 remedy already
    applied twice in this module: a future call site that forgets it fails with
    a TypeError at import instead of silently disabling a safety path.

    Returns True ONLY on positive confirmation. Every other path — no
    holder_sid, no session dir, absent heartbeat (an older Body predating the
    writer, or a crashed one), unreadable stat, or a STALE mtime — returns
    False, i.e. permits the claim. That preserves the caller's documented
    asymmetry exactly: a wrong False merely permits a claim that is already
    possible today; a wrong True would wedge the goal for every session of the
    agent.
    """
    try:
        if not holder_sid:
            return False
        # Routed through ctx.paths.session_dir / SESSIONS_DIRNAME, never a
        # literal "sessions" segment — CLAUDE.md "Agent-dir Resolution" calls
        # hardcoded copies of that constant out as a class its own audit greps
        # cannot see.
        #
        # The bound-agent arm is kept byte-identical to the pre- path
        # rather than folded into the general form: `ctx.paths.agent` is INJECTED
        # into AgentPaths, not derived from agents_root, so the two are equal by
        # convention and not by construction. Re-deriving it here would silently
        # change the existing caller's resolution wherever a fixture injects a
        # different agent dir.
        # `ctx.paths.agent_name` DIRECTLY, never getattr-with-default. AgentPaths
        # declares agent_name in __slots__ and __init__ always assigns it, so a
        # default is unreachable — and its failure DIRECTION is wrong: an empty
        # default makes this comparison False, which silently routes the
        # BOUND-agent caller down the re-derived agents_root arm, i.e. exactly the
        # substitution the comment above says was deliberately avoided. Reading the
        # attribute directly raises AttributeError instead, which the enclosing
        # except turns into the DOCUMENTED fail-open False. (guard-2601, found by
        # /fresh-eyes-code on this same change.)
        if str(agent_name) == str(ctx.paths.agent_name):
            sess_dir = ctx.paths.session_dir(str(holder_sid))
        else:
            sess_dir = (ctx.paths.agents_root / str(agent_name)
                        / SESSIONS_DIRNAME / str(holder_sid))
        hb_path = sess_dir / "body-heartbeat"
        if not hb_path.exists():
            return False
        import time as _time  # not imported at module scope
        age_s = _time.time() - hb_path.stat().st_mtime
        return age_s <= (float(stale_minutes) * 60.0)
    except Exception:
        return False


# The tri-state core's `None` reasons that mean ABSENCE OF EVIDENCE — the only
# ones `_cross_box_body_is_live` escalates to the heartbeat carrier (,
# re-landed by ). Deliberately NOT every `None`: `shard_unreadable`,
# `no_claimed_at`, `unparseable_claimed_at` and `probe_error:*` are also
# unanswered but were left permitting the claim by the original fix, and
# widening here would change behaviour that fix never touched. `no_ids` is
# excluded because `_body_carrier_is_fresh` cannot act without those ids anyway.
_ABSENT_ROW_REASONS = frozenset({"no_bodies_map", "no_row_for_sid"})


def _read_body_carrier(ctx, agent_name: str, holder_sid: str):
    """`holder_sid`'s decoded body-heartbeat carrier, read AUTHORITATIVELY
    (guard-980). Raises on any failure: each caller owns its own fail-open.
    Shared by `_body_carrier_is_fresh` and `_cross_box_body_long_hold`, so the
    two paths that consult the carrier cannot resolve different files."""
    # Same bound-agent-vs-foreign split as `_same_box_body_is_live`, and for
    # the same  reason: `ctx.paths.agent` is INJECTED, not derived
    # from agents_root, so re-deriving it would silently change the bound
    # caller's resolution wherever a fixture injects a different agent dir.
    # `SESSION_DIRNAME` (singular, the agent-wide state dir) is the
    # constant, never a literal "session" segment — CLAUDE.md "Agent-dir
    # Resolution" names hardcoded copies as a class its audit greps miss.
    if str(agent_name) == str(ctx.paths.agent_name):
        state_dir = ctx.paths.state_dir
    else:
        state_dir = (ctx.paths.agents_root / str(agent_name)
                     / SESSION_DIRNAME)
    carrier = state_dir / f"body-heartbeat-{holder_sid}.json"
    return json.loads(
        get_backend().read_authoritative_bytes(carrier).decode("utf-8"))


def _body_carrier_is_fresh(ctx, agent_name: str, holder_sid: str) -> bool:
    """Is `holder_sid` emitting a FRESH cross-box body heartbeat? ()

    The SECOND, INDEPENDENT-WRITER signal, consulted ONLY where
    `_cross_box_body_liveness` found no `in_flight_bodies[<sid>]` row at all.

    WHY A SECOND SIGNAL EXISTS HERE. The per-SID row is written FAIL-OPEN
    (`coordination.md`, the in_flight field — "a failed body-row write logs a WARN and does NOT
    fail the claim (visibility is not correctness)"; with no `MIND_SID` it
    writes no row at all). g-306-318 later promoted that same row to the SOLE
    EVIDENCE for a claim REFUSAL without revisiting its writer's posture, so at
    the consumer "the write failed" and "the Body is dormant" became
    byte-identical — and the fall-through asserted the second. Two Bodies of one
    agent then built one goal (2026-08-19T08:20:59 vs 08:23:02; 34 min of work
    discarded). A predicate is only as sound as the write that feeds it.

    THE DOCTRINE IS ALREADY THE FRAMEWORK'S, for the sibling field.
    `.claude/rules/check-team-state-before-silent.md` rules 5-6: a FRESH stamp
    is positive evidence of life, a STALE/ABSENT one is AMBIGUOUS and never
    evidence of death, and the remedy is corroboration from a signal with an
    INDEPENDENT WRITER. This carries that across: absent row => UNANSWERED.

    WHY THIS CARRIER IS GENUINELY INDEPENDENT (the `guard-4390` test, run at
    re-land time rather than assumed). The row is written by
    `team-state-in-flight.sh` at claim time; the carrier by `heartbeat-tick.sh`
    at the top of every worker cycle — verified 2026-08-21 that heartbeat-tick
    never writes `in_flight_bodies`, so this is writer diversity and not merely
    label diversity. Crucially the carrier's writer does NOT survive the failure
    being tested for: if the Body is dead, heartbeat-tick stops, so a FRESH
    carrier discriminates rather than agreeing under both hypotheses.

    READ AUTHORITATIVELY, never off the local mirror (guard-980): under
    own-cloud the local tree is a read-through cache, so `Path.exists()` on a
    peer's carrier proves nothing. `read_authoritative_bytes` is the backend's
    generic primitive for exactly this and is implemented by BOTH backends.

    ONE CARRIER VERDICT (g-375-50). The judgement is `gates.body_hold.
    evaluate_carrier`, the conjuncts the selector, the `stale` branch and the
    stranded-claim sweep apply to the same file: `ts` within CARRIER_FRESH_MINUTES
    (100), or the provider reset the Body recorded within it (g-115-12841), the
    embedded `sid` the holder's own (guard-358), `body_state` not
    closed. This door used to take the endpoint's `stale_minutes` (60) and skip
    the `sid` check, so a live Body whose carrier had gone 61-100 min between
    refreshes (62.5 min measured, one long goal) read as gone here while the
    other doors kept it.

    POSITIVE CONFIRMATION ONLY — this can never manufacture a refusal on its
    own. It is consulted only where the caller already returned False, so every
    failure path here (missing ids, unreadable carrier, malformed doc, absent or
    unparseable `ts`, a stale `ts`, a carrier another session wrote, a CLOSED
    `body_state`) returns False and leaves today's take-over behaviour
    byte-identical. That direction is
    deliberate: refusing a claim because a telemetry read failed is the
    `guard-1562` trade and could wedge every claim on a box whose team-state
    writes are broken. This can only NARROW the take-over window, never widen it.

    `body_state` IS consulted, but only to WITHDRAW liveness: a Body in the
    CLOSED SET is not live however fresh its last stamp, and its claim should
    remain takeable. It is never used to ASSERT liveness — nothing clears that
    field on a crash, so refusing on state alone would convert a transient crash
    into a permanent wedge (the rb-4081 stale-status-field class).
    """
    import sys
    try:
        if not agent_name or not holder_sid:
            return False
        doc = _read_body_carrier(ctx, agent_name, holder_sid)
        # The CLOSED SET, never "not active": `parked` is RESUMABLE and a parked
        # Body is alive (). This was the SIXTH partition site of that set
        # (); it now reads body_hold's copy, which
        # core/scripts/tests/test_graceful_body_close.py pins against
        # body-manifest.CLOSED_STATES. A non-dict doc or an unparseable `ts` fails
        # its conjunct, so it permits the claim as before.
        return _body_carrier_eval(doc, sid=holder_sid, now=datetime.now())["live"]
    except Exception as e:  # noqa: BLE001 — fail-open, but never silently
        print(f"[daemon claim] WARN: cross-box BODY carrier probe for "
              f"{agent_name!r}/{holder_sid!r} failed "
              f"({type(e).__name__}: {e}); treating as not-live",
              file=sys.stderr)
        return False


def _cross_box_body_is_live(ctx, agent_name: str, holder_sid: str,
                            goal_id: str, stale_minutes: float) -> bool:
    """Is `holder_sid` a LIVE worker Body of `agent_name` on ANOTHER box,
    holding `goal_id`?

    Cross-BOX sibling of `_same_box_body_is_live` (g-306-318). This is the last
    cell of the holder-liveness matrix: g-306-140 closed worker-vs-worker on the
    SAME box, g-306-132-a closed the absent-`running-session-id` cross-box case,
    and what remained unguarded was the pairing that matters most under the
    Mind/Body split — the REDUCER versus its own REMOTE workers. Measured
    2026-08-18 07:20: a worker Body claimed a goal and the reducer on another
    box claimed the SAME goal 14 s later, logged as a benign "dormant" takeover.

    WHY NOT REUSE `_cross_box_holder_is_live`, which already reads this shard.
    That helper keys on the AGENT-level `in_flight` row, which carries no
    session id — and `_holder_session_is_live_runner`'s docstring rejects it
    here for exactly that reason: it "would refuse a legitimate same-box
    takeover whenever the mind happened to be alive elsewhere". The SID-keyed
    `in_flight_bodies[<holder_sid>]` row answers the session-level question the
    calling branch actually asks, so the objection does not reach it. That is a
    behavioural difference, not a stylistic one, and it is pinned by
    test_claim_cross_box_body_holder.py case D (a fresh agent-keyed `in_flight`
    naming this very goal must STILL permit the takeover).

    WHY `claimed_at` AND NOT `last_active` (guard-3604). `last_active` has a
    known false-positive generator: `team-state-clear-in-flight.sh` BUMPS a
    peer's `last_active` when policing it, so a dormant peer reads fresh for the
    full window — and here a wrong "fresh" produces a wrong REFUSAL, which
    wedges the goal. `claimed_at` on the per-SID row is written once by the Body
    itself at claim time and no cross-agent maintenance write touches it.

    KNOWN LIMIT, recorded rather than left to be rediscovered: `claimed_at` is
    never refreshed, so a Body legitimately working ONE goal for longer than
    `stale_minutes` ages out of this protection. That lands in the documented
    fail-open direction (a wrong False merely permits a claim that is already
    possible today).

    g-375-42 LIFTED THAT LIMIT, as the separate judgement about how long one
    Body may hold one goal that this paragraph used to say it was. A `stale`
    row says only that `claimed_at` is old; it is not evidence the Body left
    the goal, and goals on the local-inference fleet run 6-17 h per Body. So
    `stale` escalates to `_cross_box_body_long_hold`, which applies the shared
    `gates.body_hold` policy: the Body keeps the goal while its row names it
    with a readable `claimed_at` and its own carrier is fresh and not closed,
    however long it has held it (past MAX_BODY_HOLD_HOURS the hold is
    flagged, not released: g-115-12671). The goal selector skips the goal on
    the same predicate, so it never offers a goal this function refuses.

    Returns True ONLY on positive confirmation. Every other path — missing
    ids, unreadable shard, absent/!dict `in_flight_bodies`, no row for this sid,
    a row naming a different goal, an unparseable or stale `claimed_at` —
    returns False, i.e. permits the claim.

    THE RETURN IS BOOLEAN; THE EVIDENCE IS TRI-STATE. The real distinction —
    POSITIVE evidence the Body is not on this goal, versus NO EVIDENCE EITHER
    WAY — lives in `_cross_box_body_liveness` below, whose third state (`None`)
    is the `unknown` verdict `guard-2223` requires of any predicate that can
    fail to reach its store.

    THE TWO ABSENT-ROW REASONS ARE NOW ACTED ON (g-306-328, re-landed by
    g-115-6943 inside the tri-state contract). `no_bodies_map` and
    `no_row_for_sid` escalate to `_body_carrier_is_fresh` — a SECOND signal with
    an INDEPENDENT WRITER — and refuse ONLY on a FRESH carrier. This is NOT
    "refusing on unanswered" (the `guard-1562` objection, which correctly still
    stands): a stale, absent or unreadable carrier permits the claim exactly as
    before, so the change can only NARROW the take-over window. The two paths
    that produce a missing row — a body-row write that failed and only WARNed,
    and a Body with no `MIND_SID` that never attempted one — remain
    indistinguishable from here and STILL point at opposite remedies; the
    escalation sidesteps that by not needing to tell them apart. It asks a
    different question (is that session alive?) of a different writer.

    EVERY OTHER `None` REASON STILL COLLAPSES TO `False`: `shard_unreadable`,
    `no_ids`, `no_claimed_at`, `unparseable_claimed_at` and `probe_error:*` are
    unanswered too, but the original fix deliberately left them permitting the
    claim and this re-land does not widen past it. `row_other_goal` is `False`
    because it is EVIDENCE: the Body's own row names a different goal. `stale`
    is evidence only of the claim's AGE, so it escalates (g-375-42, above).
    """
    verdict, reason = _cross_box_body_liveness(
        ctx, agent_name, holder_sid, goal_id, stale_minutes)
    # decision is chosen by the CALLER's observable control-flow effect, per
    # guard-1743: True refuses the claim (`block`); every other verdict permits
    # it (`pass`). `fail_open` is reserved for the branch that actually RAISED,
    # because gate-retirement-eval has an investigate-on-fail_open rule and a
    # mislabel manufactures HIGH investigations into events that never
    # happened. The semantic class rides in `extra`, never in `decision`.
    _log_cross_box_body_liveness(ctx, agent_name=agent_name,
                                 holder_sid=holder_sid, goal_id=goal_id,
                                 verdict=verdict, reason=reason)
    if verdict is True:
        return True
    if reason in _ABSENT_ROW_REASONS:
        # THE ABSENT-ROW CASES ARE **UNANSWERED**, NOT DORMANT (,
        # re-landed by  inside the tri-state contract).
        # Reaching one means the FAIL-OPEN writer left no evidence — it never
        # ran, its write only WARNed, or the caller had no `MIND_SID`
        # (`coordination.md`, the in_flight field) — which says nothing about the Body. The
        # goal record has ALREADY told us `holder_sid` holds THIS goal, so the
        # only open question is whether that session is alive, and the carrier
        # answers exactly that with an INDEPENDENT WRITER.
        #
        # SCOPED BY REASON, NOT BY BARE `verdict is None`. The core returns
        # `None` for seven reasons; only these two are absence-of-evidence.
        # `shard_unreadable`, `no_claimed_at`, `unparseable_claimed_at` and
        # `probe_error` keep permitting the claim exactly as before — widening
        # to every `None` would change behaviour the reverted commit
        # deliberately left alone. `row_other_goal` is already `False`: the
        # Body's own row names another goal, which is EVIDENCE, and overriding
        # it with a liveness ping would refuse take-overs that are legitimate.
        # `stale` has its own branch below ().
        #
        # ONE CARRIER VERDICT (): `_body_carrier_is_fresh` judges the
        # carrier by `gates.body_hold.evaluate_carrier`, the same conjuncts the
        # `stale` branch and the stranded-claim sweep apply. Until then this
        # branch took stale_minutes and skipped the embedded-sid check, and it
        # read a live Body's 62.5-min-old carrier as gone while they kept it.
        #
        # guard-4390 CHECK, run before trusting this as corroboration: the
        # carrier's writer is `heartbeat-tick.sh` (every cycle), the row's is
        # `team-state-in-flight.sh` (once, at claim). Different writer,
        # different trigger, and heartbeat-tick STOPS when the Body dies — so
        # a FRESH carrier genuinely discriminates the failure being tested for
        # rather than agreeing under both hypotheses.
        #
        # A stale/absent/unreadable carrier still returns False, so take-over
        # behaviour on no-evidence is unchanged and this can only NARROW the
        # window, never widen it (the `guard-1562` fail-open direction).
        return _body_carrier_is_fresh(ctx, agent_name, holder_sid)
    if reason == "stale":
        # A LONG HOLD IS NOT A DEAD HOLD (). `claimed_at` is stamped
        # once and never refreshed, so every Body that works one goal past
        # stale_minutes lands here while alive. The shared policy decides.
        return _cross_box_body_long_hold(ctx, agent_name, holder_sid, goal_id)
    return False


def _cross_box_body_long_hold(ctx, agent_name: str, holder_sid: str,
                              goal_id: str) -> bool:
    """Does `holder_sid` still hold `goal_id` although its row's `claimed_at`
    has aged past stale_minutes? (g-375-42)

    The DECISION is `gates.body_hold.evaluate`, the SSOT the goal selector
    applies too; this wrapper only reads its two inputs, the SID-keyed row and
    the holder's carrier, both authoritatively (guard-980), and records the
    outcome under the `cross-box-body-long-hold` gate.

    Returns True ONLY when every conjunct holds. A failed read leaves that
    input None, the predicate fails its conjunct, and the claim is permitted
    exactly as before (the guard-1562 fail-open direction). The hold's age is
    no conjunct: a live holder is kept past MAX_BODY_HOLD_HOURS, and the ledger
    row says so (`trigger_matched="holds-past-cap"`), where a cap release and a
    dead carrier used to read alike. The alert on such a hold is the watchdog's
    BodyHoldCapProbe, not this wrapper (g-115-12671).
    """
    import sys
    row = carrier = None
    try:
        scripts_dir = str(ctx.paths.project_root / "core" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from _team_state import read_shard_authoritative
        shard = read_shard_authoritative(ctx.paths.world, agent_name)
        bodies = shard.get("in_flight_bodies") if isinstance(shard, dict) else None
        row = bodies.get(str(holder_sid)) if isinstance(bodies, dict) else None
        carrier = _read_body_carrier(ctx, agent_name, holder_sid)
    except Exception as e:  # noqa: BLE001 — fail-open, but never silently
        print(f"[daemon claim] WARN: long-hold probe for {agent_name!r}/"
              f"{holder_sid!r}/{goal_id!r} could not read an input "
              f"({type(e).__name__}: {e}); judging on what was read",
              file=sys.stderr)
    result = _body_hold_eval(row, carrier, goal_id=goal_id, sid=holder_sid,
                             now=datetime.now())
    _gate_log.log(
        "cross-box-body-long-hold",
        "block" if result["holds"] else "pass",
        trigger_matched=(("holds-past-cap" if result["past_cap"] else "holds")
                         if result["holds"] else result["failed"][0]),
        payload=goal_id,
        extra={
            "failed": result["failed"],
            "past_cap": result["past_cap"],
            "hold_hours": (None if result["hold_hours"] is None
                           else round(result["hold_hours"], 2)),
            "holder_sid": holder_sid,
            "holder_agent": agent_name,
            "source": "daemon",
        },
        meta_dir=ctx.paths.meta,
        agent_name=ctx.paths.agent_name or None,
    )
    return bool(result["holds"])


def _cross_box_body_liveness(ctx, agent_name: str, holder_sid: str,
                             goal_id: str, stale_minutes: float):
    """Tri-state core of `_cross_box_body_is_live` ().

    Returns `(verdict, reason)`:
      `(True,  "live")`   — positive confirmation: a fresh row for this SID
                            names this goal. The caller REFUSES the claim.
      `(False, reason)`   — POSITIVE evidence this Body is not working this
                            goal: its row names a DIFFERENT goal, or its row
                            for this goal has aged past `stale_minutes`.
      `(None,  reason)`   — UNANSWERED: the store could not be reached, or it
                            was reached and simply has no row for this SID.
                            An absent row is NOT evidence of dormancy — the
                            writer is fail-open by contract
                            (`coordination.md`: "a failed body-row write
                            logs a WARN and does NOT fail the claim").

    The `False`/`None` split is the whole point: only the `False` reasons are
    grounded in something the store actually said.
    """
    # Per-function `import sys`, hoisted ABOVE the try, for the reason spelled
    # out at `_cross_box_holder_is_live`: this module does not import sys at
    # module scope, so a bare `sys` in the except-clause raises NameError and
    # the clause swallows it into `return False` — leaving this fallback
    # permanently dead while still compiling and passing every test that does
    # not reach it. That is the same silent-False class this helper exists to
    # remove (F-003 of ).
    import sys
    try:
        if not goal_id or not agent_name or not holder_sid:
            return None, "no_ids"
        scripts_dir = str(ctx.paths.project_root / "core" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from _team_state import read_shard_authoritative
        # Fails open to the LOCAL mirror on any backend error (documented
        # contract). That degradation cannot manufacture a refusal on its own:
        # a stale mirror fails the freshness gate below and permits the claim.
        row = read_shard_authoritative(ctx.paths.world, agent_name)
        if not isinstance(row, dict):
            return None, "shard_unreadable"
        bodies = row.get("in_flight_bodies")
        if not isinstance(bodies, dict):
            return None, "no_bodies_map"
        body = bodies.get(str(holder_sid))
        if not isinstance(body, dict):
            # THE STRUCTURAL CASE. Absent row != dormant Body: it is also what
            # a failed fail-open row write and an absent MIND_SID both look
            # like from here. Counted, not acted on.
            return None, "no_row_for_sid"
        if str(body.get("goal_id") or "") != str(goal_id):
            return False, "row_other_goal"  # store SAID: on a different goal
        claimed_at = body.get("claimed_at")
        if not claimed_at:
            return None, "no_claimed_at"
        try:
            ca = datetime.strptime(str(claimed_at).strip()[:19],
                                   "%Y-%m-%dT%H:%M:%S")
        except (ValueError, TypeError):
            return None, "unparseable_claimed_at"
        age_s = (datetime.now() - ca).total_seconds()
        if age_s <= (float(stale_minutes) * 60.0):
            return True, "live"
        return False, "stale"  # store SAID: this claim has aged out
    except Exception as e:  # noqa: BLE001 — fail-open, but never silently
        print(f"[daemon claim] WARN: cross-box BODY liveness probe for "
              f"{agent_name!r}/{holder_sid!r}/{goal_id!r} failed "
              f"({type(e).__name__}: {e}); treating as not-live",
              file=sys.stderr)
        return None, f"probe_error:{type(e).__name__}: {e}"


def _log_cross_box_body_liveness(ctx, *, agent_name: str, holder_sid: str,
                                 goal_id: str, verdict, reason: str) -> None:
    """Emit one `cross-box-body-liveness` firing per probe ().

    Why a durable sink and not another `print` to daemon stderr: the defect
    this instrumentation serves is precisely that a daemon-side observation
    lands where its audience cannot read it (the `guard-2352` class). Firings
    go to the CALLING agent's `meta/gate-firings.jsonl` — same `ctx.paths.meta`
    + `agent_name` override `_gate_log_layer_d` uses, and for the same reason
    (the module-level `META_DIR` is frozen at daemon startup to whichever
    agent's `local-paths.conf` was first found).

    ALL FOUR OUTCOMES ARE LOGGED, not just the refusal. A telemetry surface
    that records only the escape path cannot answer "how often did this
    predicate have no evidence?" — which is the one question the next decision
    on `g-306-328` turns on (`guard-2293`).
    """
    if verdict is True:
        decision, klass = "block", "live"
    elif verdict is False:
        decision, klass = "pass", "dormant"
    elif str(reason).startswith("probe_error"):
        decision, klass = "fail_open", "unanswered"
    else:
        decision, klass = "pass", "unanswered"
    _gate_log.log(
        "cross-box-body-liveness",
        decision,
        trigger_matched=str(reason).split(":", 1)[0],
        payload=goal_id,
        gate_error=(str(reason).split(":", 1)[1].strip()
                    if decision == "fail_open" and ":" in str(reason)
                    else None),
        extra={
            "verdict_class": klass,
            "reason": reason,
            "holder_sid": holder_sid,
            "holder_agent": agent_name,
            "source": "daemon",
        },
        meta_dir=ctx.paths.meta,
        agent_name=ctx.paths.agent_name or None,
    )


def _holder_session_is_live_runner(ctx, agent_name: str,
                                   holder_sid: str,
                                   goal_id: str) -> bool:
    """Is `holder_sid` this agent's CURRENTLY-RUNNING autonomous runner?

    Used by claim() to refuse a same-agent claim from a DIFFERENT session
    (g-115-3176). Returns True ONLY on positive confirmation; every ambiguous
    or error path returns False.

    Why liveness-check.sh is the WRONG instrument here: it answers *agent*
    liveness and cannot distinguish two sessions of ONE agent — which is
    precisely this case. The session-level signals are `running-session-id`
    (which SID owns the loop) plus `runner-heartbeat`, whose liveness model is
    pure mtime (see core/scripts/heartbeat-tick.sh).

    FAIL-OPEN is load-bearing and asymmetric, mirroring
    .claude/rules/check-team-state-before-silent.md: a FRESH heartbeat is
    positive evidence of life, but a STALE one is AMBIGUOUS (an idle session
    and a broken heartbeat writer look identical — observed 2026-07-14, a live
    agent read 59h stale). So we gate the REFUSAL on freshness and never gate
    the ALLOW on staleness. A wrong False merely permits a claim that is
    already possible today; a wrong True would wedge the goal for every
    session of the agent.

    CROSS-BOX (g-306-132-a). `running-session-id` is machine_local, so the
    three cases below are NOT interchangeable and the middle one is the whole
    bug:
      - present and == holder_sid -> THIS box runs the loop and the holder IS
        it. Local heartbeat decides. (unchanged)
      - present and != holder_sid -> the holder is not the REDUCER. This branch
        USED to read that as "positively a dormant PRIOR session" and allow the
        takeover; under the Mind/Body split that is false, because
        `running-session-id` names only the reducer, so a LIVE non-reducer
        worker Body is indistinguishable from a dead prior session here. It now
        consults the per-Body heartbeat via _same_box_body_is_live (g-306-140).
        This branch USED to carry "still deliberately NO cross-box fallback",
        and that was correct only about ONE helper. `_cross_box_holder_is_live`
        is STILL not consulted here, for the reason that sentence gave: it is
        goal-scoped on the AGENT-keyed `in_flight` row, which carries no session
        id, so it would refuse a legitimate same-box takeover whenever the mind
        happened to be alive elsewhere. But "no cross-box signal exists for a
        SESSION" was never true — it just had not been wired. Absent a
        heartbeat on THIS box the holder is not dormant, it is UNANSWERED, and a
        remote worker Body never writes a heartbeat here at all, so the
        same-box probe returns False for a perfectly live Body and the claim
        fell through as a "dormant" takeover (measured 2026-08-18 07:20:
        reducer took a worker Body's 14-second-old claim). So a SID-keyed
        cross-box consult now follows it: `_cross_box_body_is_live` reads
        `in_flight_bodies[holder_sid]` and refuses only on a FRESH row naming
        THIS goal (g-306-318). Both consulted signals are SID-scoped, which is
        what makes them answer the session-level question this branch asks.
      - absent/empty -> this box does not run this agent's loop, so the file
        is not stale, it is UNANSWERABLE (guard-2418). Previously this fell
        straight to False and a LIVE reducer on another box was silently
        taken over. It now consults the two SID-keyed Body probes FIRST and
        only then the agent-keyed goal-scoped signal (g-306-412). Reading
        this bullet as "the reducer-on-another-box case" is what left the
        gap: an absent `running-session-id` is the NORMAL state on a WORKER
        box, so this is the branch every worker-vs-worker claim takes, and
        the agent-keyed `in_flight` row it used to consult alone is
        reducer-written and session-less -- blind to two worker Bodies by
        construction.
    `goal_id` is REQUIRED (F-002 of g-306-141). It was `Optional[str] = None`,
    an explicit opt-in — but every caller already passed it, so the default was
    reachable only by a NEW call site, and reaching it would silently disable
    the cross-box fallback above while still compiling and passing every test
    that never enters the absent-rsid branch. That is the same silent-False
    class this fallback exists to remove, so the parameter is now required and
    the hazard is a TypeError at import rather than a dead safety path.
    """
    import sys
    try:
        if not holder_sid:
            return False
        # ctx.paths.agent is the BOUND agent's dir. Only trust it when the
        # claimer IS the bound agent; a cross-agent probe would read the wrong
        # session dir and could refuse on a foreign agent's runner.
        if agent_name != _agent_name(ctx):
            return False
        cfg_path = (ctx.paths.project_root / "core" / "config"
                    / "aspirations.yaml")
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _yaml_safe_load(f) or {}
        stale_minutes = (cfg.get("runner_heartbeat") or {}).get("stale_minutes")
        if not stale_minutes:
            return False  # misconfig -> fail open, never refuse
        sess = ctx.paths.agent / "session"
        rsid_path = sess / "running-session-id"
        hb_path = sess / "runner-heartbeat"
        running_sid = ""
        if rsid_path.exists():
            running_sid = rsid_path.read_text(encoding="utf-8").strip()
        if not running_sid:
            # UNANSWERABLE locally -> SID-KEYED probes FIRST, agent-keyed last
            # ( item 1).
            #
            # THIS IS THE BRANCH EVERY WORKER BOX TAKES, and until now it was
            # the only branch with no session-level signal at all. A worker
            # Body never writes `running-session-id` (/start W0: the worker
            # variant "MUST NOT touch running-session-id or latest-session-id;
            # those are reducer-owned"), so on a worker box the file is ABSENT
            # and control arrives here -- while all three SID-keyed probes
            # built for exactly this question (_same_box_body_is_live
            # , _cross_box_body_is_live , and the carrier
            # escalation ) were wired ONLY into the
            # `running_sid != holder_sid` branch below, which only a REDUCER
            # box can reach. The machinery existed and was structurally
            # unreachable from the boxes that need it -- guard-3448 ("a gate is
            # only as broad as its entry points") landing on a predicate whose
            # own sibling docstring called that branch "the last cell of the
            # holder-liveness matrix". It was not the last cell.
            #
            # MEASURED 2026-09-03 (, the goal this closes). Two alpha
            # worker Bodies claimed  32 s apart and both built the same
            # IAM role. The world override-bypass ledger carries the
            # fall-through TWICE, in both directions: "cross-session take-over:
            # dormant sid=94c0ad1f -> sid=2fda1f3e" at 00:31:12 and the exact
            # reverse at 00:52:42. Corroboration that control came through HERE
            # rather than the branch below: `_cross_box_body_is_live` logs a
            # `cross-box-body-liveness` firing on EVERY outcome, and that gate
            # has ZERO firings on 2026-09-03 (8 blocks 08-27..09-01, all from a
            # box where `running-session-id` is present).
            #
            # WHY THE AGENT-KEYED PROBE CANNOT COVER THIS, so re-ordering is
            # not enough on its own: its own docstring says the shard "carries
            # NO session id ... so it cannot answer the session-level question
            # directly", and the `in_flight` row it reads is written for the
            # REDUCER Body ONLY (coordination.md). Two worker Bodies are
            # invisible to it by construction, whatever it returns.
            #
            # ORDER MIRRORS THE SIBLING BRANCH: local mtime stat first (free),
            # then the SID-keyed shard row, then the agent-keyed row as the
            # last resort it has always been. Each added probe returns True
            # ONLY on positive confirmation, so this can only NARROW the
            # take-over window: the documented fail-open asymmetry is untouched
            # and a holder with neither a heartbeat nor a body row still falls
            # through exactly as before.
            #
            # THE SIBLING `_cross_agent_holder_is_live` HAS THE SAME GAP in its
            # own absent-`running_sid` branch and is deliberately NOT changed
            # here (guard-4622 -- naming the non-adopter rather than silently
            # leaving it): that path only WARNS, so its gap costs one missing
            # log line, not a duplicated execution, and this goal's scope says
            # do not widen.
            if _same_box_body_is_live(ctx, holder_sid, stale_minutes,
                                      agent_name):
                return True
            if _cross_box_body_is_live(ctx, agent_name, holder_sid,
                                       goal_id or "", stale_minutes):
                return True
            return _cross_box_holder_is_live(ctx, agent_name, goal_id or "",
                                             stale_minutes)
        if running_sid != holder_sid:
            # The holder is not the REDUCER. That is NOT the same as dormant:
            # running-session-id names only the reducer, so a live non-reducer
            # worker Body lands here too (). Consult the per-Body
            # heartbeat; absent/stale still permits the takeover. agent_name is
            # provably the bound agent here — the guard clause above returns
            # False unless agent_name == _agent_name(ctx) — so this resolves the
            # same session dir it always did ().
            if _same_box_body_is_live(ctx, holder_sid, stale_minutes,
                                      agent_name):
                return True
            # ...and if the holder has no heartbeat on THIS box, that is not
            # evidence it is dormant — it is the cross-box shape (). A
            # remote worker Body never writes a heartbeat here, so the same-box
            # probe above returns False for a perfectly live Body and the claim
            # used to fall through as a "dormant" takeover. Consult the SID-
            # keyed `in_flight_bodies[holder_sid]` row, which is fleet-shared
            # and answers the session-level question; the AGENT-keyed
            # `in_flight` row is still NOT consulted here (see the docstring).
            return _cross_box_body_is_live(ctx, agent_name, holder_sid,
                                           goal_id or "", stale_minutes)
        if not hb_path.exists():
            return False
        import time as _time  # not imported at module scope
        age_s = _time.time() - hb_path.stat().st_mtime
        return age_s <= (float(stale_minutes) * 60.0)
    except Exception as e:  # noqa: BLE001 — fail-open, but never silently
        print(f"[daemon claim] WARN: same-agent holder liveness probe for "
              f"{agent_name!r}/{goal_id!r} failed ({type(e).__name__}: {e}); "
              f"permitting the claim", file=sys.stderr)
        return False


def _cross_agent_holder_is_live(ctx, agent_name: str,
                                holder_sid: str,
                                goal_id: str) -> bool:
    """Is `holder_sid` the live runner of ANOTHER agent (`agent_name`)?

    Cross-agent sibling of _holder_session_is_live_runner, which is
    deliberately bound-agent-only (its ctx.paths.agent read would resolve the
    CALLER's session dir for a foreign holder). This one roots the probe at
    ctx.paths.agents_root / <holder> so the running-session-id + heartbeat
    checks read the HOLDER's session dir. Same positive-confirmation posture:
    every ambiguous or error path returns False, which here means "stay
    quiet" — a wrong False reproduces today's silence, a wrong True costs one
    spurious warn-only line. (g-115-4232)

    CROSS-BOX (g-306-141). `running-session-id` is `sync_tier: machine_local`
    (core/config/session-manifest.yaml), so for a FOREIGN holder it is absent
    on every box except the one running that agent's loop — which is the
    normal case, not the exception. This function previously folded that
    absence into the same `return False` as a genuine mismatch, so the warning
    was inert for 100% of foreign holders on any box (measured 4-of-4 foreign
    agents inert on one fleet box by the review that filed this, independently
    reproduced 4-of-4 on a second box before the fix). That is guard-2418 exactly,
    and it left the warning silent for the very incident its docstring cites:
    foxtrot (laptop-host) and bravo (a fleet box) are DIFFERENT BOXES.

    PRESENT-AND-STALE IS A THIRD STATE (g-306-148). g-306-141 split ABSENT
    (unanswerable) from PRESENT (answered), and case 2 below then read every
    PRESENT-but-mismatched rsid as a positive answer. It is not one. Note the
    asymmetry that made this visible: the MATCH branch demands a FRESH heartbeat
    before concluding "live", while the MISMATCH branch used to trust a file of
    arbitrary age to conclude "dormant". Freshness was required of the positive
    claim and not of the negative one, which is backwards. Two reachable cases
    were silent:
      (a) WORKER BODY, same box — `running-session-id` names only the REDUCER,
          so a live non-reducer Body of the foreign agent lands in the mismatch
          branch (g-306-140, already learned on the sibling).
      (b) STALE LOCAL RSID, cross box — the file is `sync_tier: machine_local`
          and PERSISTS after an agent moves boxes. A foreign agent that ran here
          yesterday leaves its old sid on disk; running elsewhere today under a
          new sid, it lands in the mismatch branch and the cross-box fallback is
          never consulted. That reproduces the exact silence g-306-141 was filed
          to fix, through the "answered" branch instead of the absent one.

    The three cases and what each consults:
      - present and == holder_sid -> the holder's box is THIS box and the
        holder IS its runner. Local heartbeat decides. (unchanged)
      - present and != holder_sid -> the holder is not that agent's REDUCER,
        which is NOT the same as dormant. Consult the holder's per-Body
        heartbeat (case a), then fall through to the goal-scoped shard (case b).
        This is where it diverges from `_holder_session_is_live_runner`, and the
        divergence is deliberate: the sibling stops after the Body probe because
        a wrong True there WEDGES a goal for every session of the agent, so it
        cannot afford a signal that reports "alive somewhere". This path only
        WARNS, so a wrong True costs one line — and `_cross_box_holder_is_live`
        is goal-scoped on `in_flight.goal_id`, not bare liveness, so it fires
        only when the peer's authoritative row says it is working THIS goal.
        A peer alive on unrelated work stays quiet and the recovery sweeps are
        not nagged (test cases 2 and 4).
      - absent/empty -> this box does not run that agent's loop, so the file
        is not false, it is UNANSWERABLE. Consult the authoritative,
        goal-scoped shard signal instead.

    `goal_id` is REQUIRED, not optional, and that is deliberate: the shard
    carries no session id, so `in_flight.goal_id` is the only thing that can
    make the cross-box answer goal-scoped rather than "is this mind alive
    anywhere". An optional-with-default parameter would let a future call site
    silently disable the fallback while still compiling (the F-002 hazard,
    fixed on the sibling in the same change).

    Reading a PEER's shard is the documented purpose of
    `read_shard_authoritative`, not a widening of it — its docstring names
    "a caller that needs exactly one peer's row" and cites `liveness_check`
    as that caller (core/scripts/liveness_check.py calls its `_with_provenance` form).
    Confirmed by reading the primitive, not assumed.
    """
    import sys
    try:
        if not holder_sid or not agent_name:
            return False
        cfg_path = (ctx.paths.project_root / "core" / "config"
                    / "aspirations.yaml")
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _yaml_safe_load(f) or {}
        stale_minutes = (cfg.get("runner_heartbeat") or {}).get("stale_minutes")
        if not stale_minutes:
            return False  # misconfig -> fail open, never warn
        sess = ctx.paths.agents_root / agent_name / "session"
        rsid_path = sess / "running-session-id"
        hb_path = sess / "runner-heartbeat"
        running_sid = ""
        if rsid_path.exists():
            running_sid = rsid_path.read_text(encoding="utf-8").strip()
        if not running_sid:
            # UNANSWERABLE locally -> cross-box fallback (see above). Its own
            # fail-open degrades to the local mirror, whose staleness fails the
            # freshness gate and returns False — i.e. today's silence. So the
            # worst case of this branch is exactly the behavior it replaces.
            return _cross_box_holder_is_live(ctx, agent_name, goal_id or "",
                                             stale_minutes)
        if running_sid != holder_sid:
            # PRESENT-AND-STALE is not an answer (). The holder is not
            # this agent's REDUCER; that is not the same as dormant. Case (a):
            # a live non-reducer Body on THIS box — ask the holder's own
            # per-Body heartbeat, rooted at the HOLDER's dir, never the
            # caller's. Case (b): the rsid is a machine_local leftover from
            # when this agent ran here — fall through to the goal-scoped shard,
            # which is the only signal that can see another box at all. Both
            # decline -> False, i.e. today's silence, so the worst case of this
            # branch is exactly the behavior it replaces.
            if _same_box_body_is_live(ctx, holder_sid, stale_minutes,
                                      agent_name):
                return True
            return _cross_box_holder_is_live(ctx, agent_name, goal_id or "",
                                             stale_minutes)
        if not hb_path.exists():
            return False
        import time as _time
        age_s = _time.time() - hb_path.stat().st_mtime
        return age_s <= (float(stale_minutes) * 60.0)
    except Exception as e:  # noqa: BLE001 — fail-open, but never silently
        print(f"[daemon claim] WARN: cross-agent holder liveness probe for "
              f"{agent_name!r}/{goal_id!r} failed ({type(e).__name__}: {e}); "
              f"staying quiet", file=sys.stderr)
        return False


def _completed_by_sid(ctx, goal: dict) -> Optional[str]:
    """Which BODY performed this close ( fix set B part 2).

    Resolves the session id only — WHEN to stamp belongs to each call site, and
    the three sites do not agree by accident (g-306-157): update-goal stamps on
    `completed` alone and only when unset, mirroring `completed_by`; complete-by
    stamps unconditionally on both of its arms, mirroring `completed_by` THERE,
    which is likewise unconditional and likewise covers the recurring arm's
    cycle back to `pending`. Each site matches its own neighbour, so the pair is
    joinable everywhere.

    The claim triple is popped at every terminal transition, so before this
    stamp the completing body was forensically unrecoverable — the g-115-3176
    timeline had to be rebuilt from board posts.

    Prefer the PER-REQUEST sid: the caller that actually performed the
    transition. On a non-holder completion that differs from the holder, and
    that is precisely the interesting case (`_nonholder_claim_warning` exists
    to flag it) — so preferring the request sid records who acted, while the
    warning records who held.

    Fall back to the claim's sid. Both shipped wrappers now send `&sid=`
    (`aspirations-complete-by.sh` already did; `aspirations-update-goal.sh`
    was the asymmetric half and was fixed in this same change — before it,
    the most-travelled terminal door sent none, so a request-sid-only design
    would have silently skipped every non-recurring close while looking
    complete). The fallback is still load-bearing for two live populations:
    an un-hooked launch where MIND_SID is unset, and any non-wrapper caller
    posting to this endpoint directly. Absent both, no field is written —
    an absent sid beats a wrong one.

    NEVER read os.environ["MIND_SID"] here. The daemon is long-lived and
    carries the MIND_SID of whichever session SPAWNED it (measured on a fleet box:
    pid 3155606 holding zeta's SID), and every agent's writes route through
    that one process — so an env read would stamp EVERY daemon-routed close
    with one arbitrary session's id for the process lifetime. That is
    systematically wrong attribution presented as fact: strictly worse than
    an absent field, and the same defect class this fix set exists to remove.
    The CLI sibling (aspirations.py) DOES use env, correctly — there the
    process IS the session. Same asymmetry as `completed_by` (g-115-1562).
    """
    return (ctx.query.get("sid") or "").strip() or goal.get("claimed_by_sid")


def _displaced_claim_warning(ctx, goal: dict, goal_id: str) -> Optional[str]:
    """Tell a session AT ITS NEXT WRITE that its own claim was taken over.

    g-306-329, the notify half. Its sibling `_nonholder_claim_warning` below
    warns the INTRUDER ("you are acting on a goal someone else holds"). Nothing
    warned the DISPLACED party, so a Body whose claim was taken kept working and
    found out at commit-gate time -- measured 2026-08-19, 34 minutes later.

    WHY THE SIBLING DOES NOT ALREADY COVER THIS, which is the whole reason this
    function exists rather than a flag on that one. Its same-agent branch returns
    None unless `_holder_session_is_live_runner(...)` is True. A worker Body is
    NOT its agent's autonomous runner, so when a worker takes the claim the
    sibling goes quiet for the very session that just lost it. That is the same
    conditional-on-runner logic rb-8513 found in the claim path ("exclusivity is
    CONDITIONAL, the takeover is SANCTIONED"), reaching one layer further than
    anyone had noticed.

    That gate is RIGHT for the sibling and WRONG here, and the asymmetry is the
    design: the sibling stays quiet for a dormant holder because releasing a dead
    session's claim is ordinary cleanup and the recovery sweeps must never be
    nagged. But the fact THIS function reports -- "your claim is gone" -- is true
    regardless of who holds it now or whether they are live, so gating it on the
    new holder's liveness suppresses it exactly when a worker did the taking.

    PURE BY CONTRACT: reads only the goal dict already in hand. No liveness
    probe, no I/O, no network. That is what makes it safe to call on the hot
    update_goal path, where the sibling (which probes) deliberately is not.

    ABSENCE-SAFE (guard-4500): returns None whenever either sid is missing. A
    fail-open writer means `claimed_by_sid` is absent both when there is no
    claiming session AND when a legacy caller sent none, and those are the same
    read here -- so absence must never be reported as displacement. WARN-ONLY,
    never a refusal: it reports a fact the caller needs, and a wrong warning
    costs a confused reader while a wrong refusal would wedge live work.

    THE MESSAGE ADDRESSES TWO AUDIENCES ON PURPOSE, AND THAT IS WHY IT DOES NOT
    LEAD WITH "your claim was taken". This condition -- caller sid != holder sid
    -- is reached by two different callers and the goal record cannot tell them
    apart: a genuinely displaced executor, and a legitimate out-of-band writer
    that never held the claim. stranded-claim-sweep.py POSTs update-goal to set
    status=pending when clearing a dead session's claim (and
    parent-supersession-sweep / routing-audit-target-status-sweep write
    similarly), so an unconditional "YOUR CLAIM IS GONE" would assert
    displacement to a sweep that was never displaced -- a false statement, and
    exactly the nagging the sibling's docstring warns recovery paths must not
    get. So the headline states only the OBSERVED fact (ownership mismatch) and
    the displacement reading is offered conditionally, with the sweep case named
    as expected. If you ever want the unconditional wording, you need the
    displaced identity from a source that records it -- the
    claim-cross-session-takeover ledger rows carry `displaced_sid` -- not from
    this dict.
    """
    try:
        caller_sid = (ctx.query.get("sid") or "").strip() or None
        holder_sid = goal.get("claimed_by_sid")
        holder = goal.get("claimed_by")
        if not caller_sid or not holder_sid or not holder:
            return None
        if holder_sid == caller_sid:
            return None            # caller still holds it -- nothing to say
        if holder != _agent_name(ctx):
            return None            # cross-agent is the sibling's branch
        return (f"CLAIM-OWNERSHIP MISMATCH on {goal_id}: this write came from "
                f"sid={caller_sid}, but the claim is held by sid={holder_sid} "
                f"(same agent {holder}, claimed_at={goal.get('claimed_at')}). "
                f"The write was APPLIED (warn-only). "
                f"IF YOU WERE EXECUTING THIS GOAL you have been DISPLACED by a "
                f"cross-session take-over: another session is working it now, "
                f"so stop executing on the assumption you own it -- duplicated "
                f"side effects are the cost. Confirm with: grep "
                f"'\"gate\": \"claim-cross-session-takeover\"' "
                f"world/override-bypass-ledger.jsonl. "
                f"IF YOU ARE A RECOVERY SWEEP or other out-of-band writer "
                f"(stranded-claim-sweep, parent-supersession-sweep, ...), this "
                f"is EXPECTED and needs no action (g-306-329).")
    except Exception:
        return None


def _nonholder_claim_warning(ctx, goal: dict, goal_id: str,
                             op: str) -> Optional[str]:
    """Warn when `op` is invoked by a session that does NOT hold the claim.

    Outcome 5 of g-115-3176. WARN, never refuse — and that is a deliberate
    asymmetry, not a weaker version of the claim-side refusal:

    `stranded-claim-sweep.py --apply` exists to release claims left behind by
    DEAD sessions, so it necessarily runs from a different session than the
    (dead) holder. Every recovery path has that shape. A refusal here would
    break the sweep fleet-wide and wedge exactly the stranded goals it repairs
    — the failure g-115-3176 exists to prevent, inverted. The claim side can
    afford to refuse because the caller can simply pick another goal; the
    release side cannot, because there is no alternative path to un-wedge a
    goal.

    So the non-holder path stays PERMITTED and merely becomes VISIBLE. Returns
    None (no warning) whenever the situation is routine: no SID on either side,
    same session, or a DORMANT holder — releasing a dormant session's claim is
    ordinary cleanup, not a collision. Fail-open on any error.

    CROSS-AGENT branch (g-115-4232): a holder that is a DIFFERENT agent used
    to early-return None here, deferring to "a separate concern with its own
    handling" — but no such handling existed anywhere on the complete/release
    path (the claim side refuses cross-agent claims; the close side had zero
    coverage). Measured incident: foxtrot's claim was falsely swept mid-
    execution, bravo claimed legitimately, and foxtrot's unaware session then
    completed the goal over bravo's LIVE claim with no signal at all. Now:
    warn when the foreign holder's claim-holding session is that agent's live
    runner (they are likely still working it); stay quiet for dormant/dead
    foreign holders — completing an abandoned goal is ordinary supersession,
    and the recovery sweeps must never be nagged.
    """
    try:
        holder = goal.get("claimed_by")
        holder_sid = goal.get("claimed_by_sid")
        caller_sid = (ctx.query.get("sid") or "").strip() or None
        if not holder:
            return None
        caller_agent = _agent_name(ctx)
        if holder != caller_agent:
            if not _cross_agent_holder_is_live(ctx, holder, holder_sid or "",
                                               goal_id):
                return None
            return (f"{op} of {goal_id} was invoked by {caller_agent} — but "
                    f"the claim is held by a DIFFERENT AGENT's LIVE session "
                    f"({holder}, sid={holder_sid}, claimed_at="
                    f"{goal.get('claimed_at')}). {holder}'s running loop is "
                    f"likely still working this goal. The {op} was applied "
                    f"anyway (warn-only) — coordinate on the board before "
                    f"building on this outcome; legitimate for supersession "
                    f"or hand-off, wrong for a race (g-115-4232).")
        if not holder_sid or not caller_sid:
            return None
        if holder_sid == caller_sid:
            return None
        if not _holder_session_is_live_runner(ctx, holder, holder_sid,
                                              goal_id):
            return None
        return (f"{op} of {goal_id} was invoked by a session that does NOT "
                f"hold the claim: the claim is held by a DIFFERENT LIVE "
                f"session of {holder} (holding sid={holder_sid}, claimed_at="
                f"{goal.get('claimed_at')}; your sid={caller_sid}), which is "
                f"this agent's running autonomous loop. The {op} was applied "
                f"anyway, but that session is likely still working this goal "
                f"— check before proceeding (g-115-3176).")
    except Exception:
        return None


#: _worker_release_keeps_claim's answer when the goal has no holder at all ().
_RELEASE_UNCLAIMED = "UNCLAIMED (no claimed_by)"


def _worker_release_keeps_claim(ctx, goal: dict) -> Optional[str]:
    """Name the holder when a WORKER Body's release would clear a claim it does not hold.

    g-115-12306. A worker Body releases at the end of every unit it did not
    finish (worker-loop step 4a), and that release took the claim with it no
    matter who held the claim by then. Measured on g-335-1718: box A took the
    goal over at 2026-10-08T16:41:44 (the sanctioned 24 h hold-cap takeover of
    a stuck box B), box B's unit kept running, and its end-of-unit release at
    2026-10-09T05:01:34 cleared the claim box A held. guard-7486 already tells
    a caller to confirm its own session holds the claim before releasing; a
    Body ending a long unit does not re-check, so the check lives here, under
    the same lock as the write.

    Returns a label for the holder when the caller says it is a worker
    (X-Mind-Body-Role, forwarded by aspirations-release.sh) and the claim
    belongs to someone else: another agent, or another session of this agent.
    release() then skips the release and writes nothing.

    WORKER-SCOPED ON PURPOSE. Every other caller keeps the warn-only path in
    `_nonholder_claim_warning` above, because the recovery paths release
    claims they never held and that is how a dead session's claim gets
    cleared (g-115-3176). None of them is a worker Body: stranded-claim-sweep
    posts with no role header, body-claims-release releases as the holder's
    own sid, and the abandoned-claim lane runs only on the reducer.

    NO LIVENESS CHECK, BY CHOICE. A worker never needs to clear a claim it
    does not hold, so whether the holder is alive does not change the answer;
    a dead holder's claim is the stranded-claim sweep's to clear. A liveness
    probe would also fail toward clearing the claim whenever its evidence is
    missing, and clearing it is the harm this exists to stop.

    Absent evidence keeps the old behaviour: with no caller sid, or a
    same-agent claim that carries no sid, this returns None and the release
    runs as it always has. A goal with no claim at all returns
    _RELEASE_UNCLAIMED (g-115-14968): there is nothing to release, so
    release() skips and writes nothing.
    """
    # No try/except, unlike the warning helpers above: an error here should
    # fail the release loudly, never fall through to clearing the claim.
    role = (ctx.headers.get("x-mind-body-role") or "").strip().lower()
    if role != "worker":
        return None
    caller_sid = (ctx.query.get("sid") or "").strip()
    holder = goal.get("claimed_by")
    # : split the two absent-evidence cases.  When the goal has no
    # holder at all, a worker releasing it is a no-op — nothing to release,
    # and writing a release_negatives row pollutes the 20-entry window and
    # sets role_release_at, holding the goal out of worker hoists for 24 h.
    # Return a label so the skip path fires.  The caller_sid-absent case
    # keeps the old "absent evidence → proceed" behaviour.
    if not holder:
        return _RELEASE_UNCLAIMED
    if not caller_sid:
        return None
    holder_sid = str(goal.get("claimed_by_sid") or "").strip()
    if holder != _agent_name(ctx):
        # Another agent's claim is never this worker's to give back, sid or not.
        return f"{holder} sid={holder_sid or 'unrecorded'}"
    if holder_sid and holder_sid != caller_sid:
        return f"{holder} sid={holder_sid}"
    return None


def claim(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/claim?id=<goal_id>&agent=<name>
    [&cross_lane=<reason>][&override_lane_pin=<reason>][&sid=<sid>][&source=<q>]
    [&renew=1]
    """
    from ..server import Response

    goal_id = (ctx.query.get("id") or "").strip()
    if not goal_id:
        return Response.error(400, "missing_goal_id",
                              "query parameter 'id' required")

    agent_name = (ctx.query.get("agent") or "").strip()
    if not agent_name:
        return Response.error(400, "missing_agent",
                              "query parameter 'agent' required")

    cross_lane = (ctx.query.get("cross_lane") or "").strip() or None
    # Early re-run of a recurring goal (): the value is the stated reason,
    # recorded in the claim's history summary.
    allow_early = (ctx.query.get("allow_early") or "").strip() or None
    # Deferred/precondition override (): the value is the stated reason
    # the reducer gives for claiming a goal the store still withholds (a stored
    # defer whose precondition the selector has not re-measured, a deferred_until
    # the owner lifts by hand). Recorded in the claim's history summary, exactly
    # as allow_early is.
    allow_deferred = (ctx.query.get("allow_deferred") or "").strip() or None
    # Lane-pin override (). A pin is a USER directive, so the escape
    # hatch is deliberately a justification string rather than a bare boolean:
    # the value is what lands in override-bypass-ledger.jsonl, and an override
    # with no stated reason is exactly the honor-system bypass the gate removes.
    override_lane_pin = (ctx.query.get("override_lane_pin") or "").strip() or None
    # Claiming SESSION identity ( slice 1, ADDITIVE — recorded only,
    # no refusal behavior depends on it yet). A claim's identity is the AGENT
    # NAME alone, so the `existing != agent_name` test below treats a claim from
    # a DIFFERENT session of the SAME agent as an idempotent no-op: two sessions
    # both "succeed" and neither is warned. Observed live 2026-07-25 (two
    # sessions of one agent held the same world goal 16min apart; the second was
    # one write away from creating duplicate credentials in an external
    # service). Recording the SID
    # makes the collision DIAGNOSABLE now — `claimed_by_sid` names which session
    # holds a claim — and is the prerequisite for the session-scoped refusal
    # (remaining outcomes of ). Optional: callers that do not send it
    # behave exactly as before.
    claim_sid = (ctx.query.get("sid") or "").strip() or None
    # Advisories returned with a successful claim (): the
    # independent-read gate's text flag rides back here, never as a refusal.
    claim_warnings: List[str] = []

    # START (, Unit 3): the unit-start status write rides the claim.
    # A start used to be two whole-store rewrites -- this claim, then a separate
    # `update-goal status in-progress` (3 on 2026-10-02, before `started` became
    # claim-owned: , ). On a whole-object-PUT store each
    # rewrite is a full PUT. `&start=true` lands the pending -> in-progress flip,
    # and the aspiration-level selection cascade that flip fires, in the SAME
    # locked write as the claim triple, after every claim gate has passed -- so a
    # refused claim can no longer be followed by a stray in-progress write onto
    # another agent's goal (guard-2793, guard-923, guard-5550). OPT-IN: a caller
    # that does not send it gets the byte-identical claim it always got, because
    # a claim is also used to hold a goal that is not being started (a pre-claim,
    # a cross-agent take-back: rb-3673).
    start = (ctx.query.get("start") or "").strip().lower() in ("1", "true", "yes")
    # A RENEWAL: the session that holds the goal moves its own claimed_at forward
    # (seat-claim-renew.py). It never takes a goal: any other caller gets 409
    # not_holder below, and nothing is written.
    renew = (ctx.query.get("renew") or "").strip().lower() in ("1", "true", "yes")

    # QUEUE SELECTION (). Was hardcoded `"world"`, which is why the
    # agent queue had no claim protocol at all: the world path below carries
    # `same_agent_other_session` (), `_holder_session_is_live_runner`
    # + `_same_box_body_is_live` / `_cross_box_holder_is_live` (), and
    # the SID-less refusal (-b) — every one of them Mind/Body-aware and
    # every one unreachable for source=agent, which returned 400 `agent_queue_goal`
    # ~50 lines down instead. That exemption's stated premise is "SINGLE-AGENT
    # ACCESS"; asp-306 falsified it, because a reducer and N worker Bodies are all
    # executors of ONE agent selecting from one pool. Measured 2026-08-06: worker
    # and reducer both executed  from one cadence fire, producing
    # five hypotheses; neither could see the other.
    #
    # So this is NOT "build claiming for agent goals" — the mechanism was already
    # here. It is "stop exempting one queue from a protocol that already solves
    # this in both shapes" (communication-clarity rule 5: one claim protocol,
    # not two).
    #
    # DEFAULT IS "world": a caller that names no queue is served as before. The
    # wrapper (aspirations-claim.sh) sends `&source=` when it is given --source,
    # and the loop digest gives it on both queues since .
    #
    # A DIGEST EDIT THAT NEEDS A CHANGE HERE GOES **AFTER** IT, NEVER WITH IT. The
    # digest is LLM-read markdown, so a change there takes effect on every
    # agent's very NEXT iteration, while this module is only picked up when the
    # daemon recycles (no autoreload — verified: PID 325497 had held the old
    # module 10h). Flipping both together therefore opens exactly the window the
    # landmine in aspirations-claim.sh warns about: iterations calling a daemon
    # that still 400s, which the digest reads as "journal abort + LOOP_CONTINUE"
    # — silently halting the entire recurring cadence (.. all
    # live in the agent queue). Order: land this -> commit (post-commit recycles
    # the daemon) -> verify live -> only then the digest.
    #
    # Did the caller NAME a queue, or merely receive the "world" default? The two
    # are the same string in `source`, and the collision 409 below must tell them
    # apart: it exists to make a caller name a queue, so a caller who has named
    # one must not be refused again with advice already followed.
    source_named = bool((ctx.query.get("source") or "").strip())
    source = (ctx.query.get("source") or "world").strip()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source",
                              "source must be world or agent")
    # FW-2 / guard-620: agent-scoped writes MUST carry an explicit X-Mind-Agent
    # header — never silently fall back to the alphabetically-first agent's
    # queue. release() already does this for its own source param; claim() never
    # needed it while it was world-only.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard
    live_path, base_dir = _resolve_paths(ctx, source)
    agent = _agent_name(ctx)

    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            found = _find_goal(items, goal_id)
            # Detect goal-ID collision across queues.
            # When the same goal_id exists in BOTH world and agent queues,
            # claim previously resolved to the world copy silently regardless
            # of caller intent. Now: if collision detected, refuse with 409
            # so the caller picks a queue explicitly by re-issuing with
            # &source=agent or &source=world. This comment previously carried
            # the same falsified premise as the 409 body below it -- that
            # agent-queue goals need no claim -- which  disproved and
            #  removed from the loop. Both are corrected together
            # (): a stale comment misleads the next EDITOR exactly as
            # the stale string misled the next CALLER.
            #
            # Scoped to an UNNAMED source: this 409 exists to force the caller to
            # name a queue, so it is exactly redundant once they have. 
            # scoped it to source=="world" so an explicit `&source=agent` would
            # pass -- but "world" is also the DEFAULT, so an explicit
            # `&source=world` still drew the 409 and the body's own advice
            # ("&source=world claims the world copy") could never succeed.
            # Measured 2026-09-18 on a fresh seed world: the loop digest makes
            # `--source` mandatory, the two initial templates ship  in
            # BOTH queues, and a model that follows instructions literally
            # re-issued `--source world` four ways and never claimed its first
            # goal. `source_named` is the discriminator the string cannot be.
            if found is not None and source == "world" and not source_named:
                agent_live = ctx.paths.agent / "aspirations.jsonl"
                if agent_live.exists():
                    try:
                        agent_items = _read_jsonl(agent_live)
                        if _find_goal(agent_items, goal_id) is not None:
                            return Response.error(409, "goal_id_collision",
                                f"Goal {goal_id} exists in BOTH world and "
                                f"agent queues. Claim is ambiguous — name the "
                                f"queue explicitly and re-issue: &source=agent "
                                f"claims the agent-queue copy under the same "
                                f"session-scoped guards world goals get, "
                                f"&source=world claims the world copy. "
                                f"Renaming one queue's copy also resolves it. "
                                f"Do NOT read this as 'agent goals don't "
                                f"require claims' — they have carried claims "
                                f"since g-306-238, and a reducer and its "
                                f"worker Bodies are separate sessions of one "
                                f"agent that have double-executed the same "
                                f"goal.")
                    except Exception:
                        pass
            if found is None:
                if source == "world":
                    agent_live = ctx.paths.agent / "aspirations.jsonl"
                    if agent_live.exists():
                        try:
                            agent_items = _read_jsonl(agent_live)
                            if _find_goal(agent_items, goal_id) is not None:
                                # STILL A REFUSAL, but no longer on the old
                                # premise (). The prior text said
                                # agent-queue goals "do not require claims
                                # (single-agent access)" and told the caller to
                                # "proceed directly to execution" — advice that
                                # is now measurably wrong under the Mind/Body
                                # split. What is actually true is narrower: this
                                # call did not NAME the agent queue, and claim()
                                # must not silently cross queues. Say that, and
                                # point at the capability that now exists.
                                return Response.error(400, "agent_queue_goal",
                                    f"Goal {goal_id} is in the agent queue, but "
                                    f"this claim did not request it "
                                    f"(source=world). Re-issue with "
                                    f"&source=agent to claim it under the same "
                                    f"session-scoped guards world goals get. Do "
                                    f"NOT read this as 'agent goals need no "
                                    f"claim' — a reducer and its worker Bodies "
                                    f"are separate sessions of one agent and "
                                    f"have double-executed the same goal "
                                    f"(g-306-238).")
                        except Exception:
                            pass
                return Response.error(404, "goal_not_found",
                    f"Goal {goal_id} not found in {source} queue")

            asp_idx, goal_idx, asp = found
            goal = asp["goals"][goal_idx]
            claimed_asp_id = asp.get("id")  # for the post-write persistence read-back

            # Terminal-status refusal (). Claiming an already-closed
            # goal is never correct: the work is done, and the claimer both stamps
            # a claimant onto a closed record and — if it proceeds to execute —
            # risks overwriting the closer's outcome_note (the  clobber
            # class). This is a missing BRANCH, not missing data: the success
            # payload already returns `status`, so the endpoint was handing back
            # the very field it should have refused on.
            #
            # Ordered FIRST among the record-level refusals, ahead of cross_lane
            # and already_claimed, because terminality does not depend on lane or
            # claim state. Ordering it later produces actively misleading advice —
            # a terminal cross-lane goal would return cross_lane_refused, telling
            # the caller to pass cross_lane, which would then let them claim a
            # finished goal.
            #
            # NOT the selector's bug: a selector snapshot is stale by construction
            # (measured twice — bravo/ skipped 31s before the claim,
            # echo/ completed 23s before it), which is exactly why the
            # claim is the right chokepoint. Widening the selector only shrinks
            # the window.
            goal_status = (goal.get("status") or "").strip().lower()
            if goal_status in _TERMINAL_STATUSES:
                return Response.error(409, "goal_terminal",
                    f"Goal {goal_id} is already '{goal_status}' and cannot be "
                    f"claimed (completed_by={goal.get('completed_by')!r}, "
                    f"completed_at={goal.get('completed_at')!r}, "
                    f"outcome_note={goal.get('outcome_note')!r}). The work is "
                    f"done — do NOT execute it and do NOT write an outcome_note "
                    f"onto this record. Re-run goal-selector.sh for a fresh "
                    f"candidate.")

            if renew and not (claim_sid and goal.get("claimed_by") == agent_name
                              and goal.get("claimed_by_sid") == claim_sid):
                return Response.error(409, "not_holder",
                    f"Goal {goal_id} is not held by this session (claimed_by="
                    f"{goal.get('claimed_by')!r}, claimed_by_sid="
                    f"{goal.get('claimed_by_sid')!r}; your sid={claim_sid}), so there "
                    f"is no claim of yours to renew. Nothing was written.")

            # Not-due refusal for a recurring goal (). A close resets it
            # to pending, so the branch above cannot see a close that landed seconds
            # ago, and the same unit then runs twice. Read here, under the write
            # lock, from the record this claim is about to change. A session that
            # already holds the goal is not claiming it again. Fails open on its own
            # error: a broken due check must not wedge the queue.
            early = None
            open_turn_admitted = False
            if not (claim_sid and goal.get("claimed_by") == agent_name
                    and goal.get("claimed_by_sid") == claim_sid):
                try:
                    early = _recurring_not_due(goal)
                except Exception as exc:  # noqa: BLE001
                    print(f"[claim] recurring due check failed open for {goal_id}: "
                          f"{exc}", file=sys.stderr)
            # Open-merge-TURN admission (): the selector's floor and
            # claim walk admit a not-yet-due recurring goal whose merge TURN is
            # OPEN and unstarted; this endpoint must EXPRESS the same condition or
            # it keeps refusing the very claim the selector surfaced (the miss this
            # goal was filed for: PR 1470's TURN lapsed unstarted, handoff-watch
            # cause 'open'). The predicate is turn_open.goal_has_open_turn — the
            # SSOT the selector and claim walk share — and it FAILS OPEN: a board
            # fault returns False and the pre-fix 409 stands. An explicit
            # --allow-early is honoured as before; the open turn is the automatic
            # admission, and it is recorded in the claim summary below.
            if early is not None and not allow_early:
                try:
                    if _goal_open_turn(goal_id, ctx.paths.world):
                        early = None
                        open_turn_admitted = True
                    else:
                        open_turn_admitted = False
                except Exception as exc:  # noqa: BLE001 — fail open to the pre-fix refusal
                    print(f"[claim] open-turn admission failed open for {goal_id}: "
                          f"{exc}", file=sys.stderr)
                    open_turn_admitted = False
            if early is not None and not allow_early:
                return Response.error(409, "recurring_not_due",
                    f"Goal {goal_id} is recurring and not due: it was last achieved "
                    f"{early[0]:.2f}h ago and its interval is {early[1]:g}h "
                    f"(lastAchievedAt={goal.get('lastAchievedAt')!r}, "
                    f"completed_by={goal.get('completed_by')!r}). Another run just "
                    f"covered it: do NOT execute it; take another goal. To run it "
                    f"early on purpose, claim again with --allow-early '<reason>'.")

            # Deferred/precondition refusal (). A selector snapshot is
            # stale by construction — a --top 10 walk measures minutes — so a Body
            # whose walk ranked a goal BEFORE a release-pair was stored could still
            # claim it AFTER (the  shape, replayed by  on
            # 2026-12-14). claim() is the chokepoint under the write lock: it
            # re-reads the record this claim is about to change and refuses while
            # the goal's own stored gate still holds. Fail-open on its own error:
            # a broken re-check must not wedge the queue. The override is the
            # reducer's explicit justification, recorded in the claim summary below.
            if not allow_deferred:
                try:
                    _defer_refusal = _claim_defer_precondition_refusal(goal)
                except Exception as exc:  # noqa: BLE001
                    print(f"[claim] defer/precondition re-check failed open for "
                          f"{goal_id}: {exc}", file=sys.stderr)
                    _defer_refusal = None
                if _defer_refusal is not None:
                    return Response.error(409, "defer_or_precondition_unmet",
                        f"Goal {goal_id} is still withheld: {_defer_refusal}. "
                        f"The selector's snapshot predates this gate, so do NOT "
                        f"execute it; take another goal. To claim it anyway, the "
                        f"reducer must pass --allow-deferred '<reason>'.")

            # SID-less claim refusal (-b). The same-agent/other-session
            # guard below requires BOTH holder_sid AND claim_sid; a claim that
            # sends no `sid` skips it entirely and falls through to the
            # idempotent no-op path. That is the exact collision  was
            # filed to close, reachable by omitting one query param — and it
            # also leaves claimed_by_sid unstamped, so the NEXT session's guard
            # cannot fire either. Refused unconditionally for world goals,
            # regardless of current claim state, because the unstamped record is
            # the durable half of the harm.
            #
            # Reached only when the caller genuinely sent no sid. This comment
            # used to add "so `goal` is a world goal by construction" — that is
            # FALSE as of , because a claim may now name the agent
            # queue explicitly. The refusal itself needs no change and is if
            # anything MORE load-bearing there: session identity is the entire
            # mechanism by which a reducer and its worker Bodies are told apart,
            # so an agent-queue claim without a sid would reinstate exactly the
            # double-execution this change exists to stop.
            #
            # COVERAGE AUDIT — measured 2026-08-03 (alpha, Linux
            # 6.8.0-136-generic) BEFORE this refusal was written, per guard-1562.
            # Full detail in the knowledge tree:
            # system/system-constraints-loop/eighth-witness-sid-collision-gate.
            #   * `core/scripts/aspirations-claim.sh` (L290-291) is the ONLY
            #     production caller and appends `&sid=$MIND_SID` whenever the
            #     var is non-empty. `bash-agent-inject.py` (L362-365, L478)
            #     injects MIND_SID into EVERY Bash tool call and its own
            #     comment forbids making it conditional — so every LLM-driven
            #     claim carries one. No executable script calls the wrapper
            #     (grep of core/ + mind_api/ returned comments and docs only),
            #     so no cron/background/CI path reaches it sid-less either.
            #   * LIVE world queue at audit time: 5008 goals, 6 currently
            #     holding a claim, 6/6 (100%) carrying claimed_by_sid, 0
            #     without. That counts CURRENTLY-HELD claims (claimed_by is
            #     cleared at close), which is the right population for "who
            #     would newly be refused" — not an all-time claim census.
            #   * The set this refusal DOES newly reject is 13 direct endpoint
            #     POSTs across 3 TEST files that bypass the wrapper:
            #     core/scripts/tests/test_cross_lane_claim.py and
            #     test_claim_staleness_takeback.py (both claim world goals),
            #     and mind_api/tests/test_runtime_aspirations_retire_release_claim.py
            #     (11 POSTs). Tests can supply a sid trivially, so they are NOT
            #     "callers that cannot" — the hatch below covers them only while
            #     they deliberately exercise the legacy shape, plus any future
            #     genuinely un-hooked context.
            if not claim_sid:
                no_sid_justification = _no_sid_bypass()
                if no_sid_justification is None:
                    return Response.error(400, "missing_claim_sid",
                        f"Claim of {source} goal {goal_id} carries no 'sid' query "
                        f"parameter, so the same-agent/other-session guard "
                        f"cannot run and claimed_by_sid would be left unstamped. "
                        f"Callers reach this endpoint through "
                        f"core/scripts/aspirations-claim.sh, which sends "
                        f"&sid=$MIND_SID automatically — MIND_SID is injected "
                        f"into every Bash tool call by bash-agent-inject.py. If "
                        f"you are seeing this, either the claim bypassed that "
                        f"wrapper or MIND_SID was empty in an un-hooked launch "
                        f"context (background/cron/CI). Fix the caller to send a "
                        f"sid; if it genuinely cannot, set "
                        f"{_NO_SID_ENV}='<why>' (logged to "
                        f"override-bypass-ledger.jsonl under gate "
                        f"'claim-sid-gate').")
                _audit_no_sid_claim_inline(
                    ctx, goal_id=goal_id, agent_claiming=agent_name,
                    justification=no_sid_justification,
                    title=goal.get("title"))

            # LANE-PIN GATE () — Layer B for the Standing Lane Pins
            # registry in world/conventions/capability-routing.md. A pin is a
            # durable USER directive fixing ONE agent's work surface; the gate
            # parses the registry table LIVE, so deleting the row lifts the pin
            # with no code change (outcome 2).
            #
            # Placed BEFORE the cross-lane check deliberately. A pin governs the
            # agent's WHOLE surface, while cross_lane governs one goal's routing
            # preference. If cross_lane refused first, the caller would supply a
            # cross_lane reason, pass, and then hit the pin anyway — a two-step
            # refusal whose first message names the wrong cause. It stays AFTER
            # the terminal-status and SID-less refusals, which are about whether
            # this claim is coherent at all rather than about who may make it.
            #
            # FAIL-OPEN at every path inside the gate (guard-142): unreadable
            # registry, no pin for this agent, goal matching BOTH lanes, or any
            # exception all allow. It refuses only on out-of-lane evidence with
            # NO in-lane evidence, because a false refusal wedges a legitimate
            # claim while a false allow merely leaves the Layer-A honor system
            # where the fleet already was.
            # THE CALL SITE MUST FAIL OPEN TOO, not just evaluate()'s body.
            # Arguments are evaluated BEFORE the gate is entered, so anything
            # raised while building them escapes the gate's own bare-except and
            # 500s the claim — a broken gate wedging the fleet, the one thing
            # requirement (3) forbids. Measured, not hypothetical: this landed
            # as 3 reds in test_verify_goal_persisted, whose fake ctx.paths
            # carries no `meta` (the real PathSet has one; that fake was already
            # missing a slot, and reading a NEW attribute is what surfaced it).
            # Loud on the way out (guard-1977) — a gate that silently declines
            # to run reports success by default, so the WARN is what keeps a
            # permanently-disabled gate distinguishable from a passing one.
            try:
                lane_pin_result = _lane_pin_eval(
                    agent_name, goal,
                    world_dir=getattr(ctx.paths, "world", None),
                    override_lane_pin=override_lane_pin,
                    meta_dir=getattr(ctx.paths, "meta", None),
                )
            except Exception as _lp_err:
                print(f"[daemon claim] WARN: lane-pin gate raised, allowing "
                      f"claim of {goal_id} by {agent_name}: "
                      f"{type(_lp_err).__name__}: {_lp_err}", file=sys.stderr)
                lane_pin_result = {}
            if lane_pin_result.get("would_block"):
                return Response.error(400, "lane_pin_refused",
                                      lane_pin_result.get("reason")
                                      or f"Goal {goal_id} is outside the lane "
                                         f"pinned for '{agent_name}'.")
            if lane_pin_result.get("override"):
                _audit_lane_pin_override_inline(
                    ctx, goal_id=goal_id, agent_claiming=agent_name,
                    pin_id=lane_pin_result.get("pin_id"),
                    evidence=lane_pin_result.get("evidence"),
                    justification=lane_pin_result["override"],
                    category=goal.get("category"), title=goal.get("title"))

            # INDEPENDENT-READ GATE (, widened ) — refuses
            # an agent named in the goal's not_by, and ALPHA on a goal tagged
            # 'independent-read' or with a tag ending '-independent-read'. A read
            # goal whose TEXT names the agent as excluded is only FLAGGED: the
            # claim goes ahead and the flag rides back in the response's
            # "warnings", because a phrase can be conditional (see the gate's
            # docstring). This is deliberately NOT the generic intended_agent
            # refusal below: _routes_away_from returns False for an unset /
            # 'either' / self / off-roster intended_agent, so it cannot catch a
            # read goal left open to every agent.
            #
            # FAIL-OPEN at every path inside the gate (guard-142): a malformed
            # not_by, a non-dict goal, or any exception all allow. It refuses
            # ONLY on a not_by naming the agent, or alpha plus the marker tag.
            # THE CALL SITE FAILS OPEN TOO, not just evaluate()'s body — the
            # same reasoning the lane-pin gate above records (guard-142):
            # arguments are built BEFORE the gate is entered, so anything raised
            # while assembling them escapes the gate's own bare-except and would
            # 500 the claim — a broken gate wedging the fleet, the one thing
            # requirement (3) forbids. Loud on the way out (guard-1977).
            try:
                independent_read_result = _independent_read_eval(
                    agent_name, goal,
                    meta_dir=getattr(ctx.paths, "meta", None),
                )
            except Exception as _ir_err:
                print(f"[daemon claim] WARN: independent-read gate raised, "
                      f"allowing claim of {goal_id} by {agent_name}: "
                      f"{type(_ir_err).__name__}: {_ir_err}", file=sys.stderr)
                independent_read_result = {}
            if independent_read_result.get("flag"):
                claim_warnings.append(independent_read_result["flag"])
            if independent_read_result.get("would_block"):
                return Response.error(400, "independent_read_refused",
                                      independent_read_result.get("reason")
                                      or f"Goal {goal_id} is tagged "
                                         f"'independent-read' and '{agent_name}' "
                                         f"is the author lane; the claim is "
                                         f"refused — an independent read must "
                                         f"come from a non-author agent.")

            intended = goal.get("intended_agent")
            # A renewal is not a new crossing: the claim it renews was justified, and
            # audited, when it was made.
            if _routes_away_from(intended, agent_name) and not renew:
                # Reallocation exemption (). goal-selector.py
                # DELIBERATELY surfaces this goal to a running agent when the
                # reallocation condition holds ("fall through so a running
                # capable agent can pick up otherwise-stranded work"), and this
                # endpoint then refused that very goal — a rescue path that
                # surfaced work it could not deliver, terminating in a gate only
                # an audited bypass could pass. The two components never
                # disagreed about POLICY; this one simply could not EXPRESS the
                # selector's exception. gates.reallocation_exempt IS that
                # expression, imported by BOTH, so a future change to the
                # condition cannot desync them (guard-547, guard-2184).
                #
                # THE CALL SITE FAILS OPEN TOO, not just the gate's body — the
                # same reasoning the lane-pin gate above records (guard-142).
                # Arguments are built BEFORE the gate is entered, so anything
                # raised while assembling them would escape the gate's own
                # except and 500 the claim; a broken gate must never wedge the
                # fleet. Note "fails open" here means falling back to the
                # PRE-EXISTING refusal — for an exemption gate the conservative
                # direction is to grant nothing (guard-3024).
                try:
                    _rh, _ct = _realloc_config(Path(ctx.paths.project_root))
                    _realloc = _realloc_exempt_eval(
                        goal, intended_agent=intended,
                        idle_agents=_realloc_idle_agents(
                            _realloc_agent_status(ctx),
                            reallocation_hours=_rh,
                            # Same probe the selector runs, via the shared gate.
                            # No memo here on purpose: a claim handles ONE goal,
                            # so there is nothing to amortise, and a daemon-
                            # lifetime cache would pin a liveness verdict across
                            # requests — the opposite of what a claim needs.
                            confirm=lambda _n, _la: _realloc_confirms_dormant(
                                _n, _la, threshold_hours=_rh,
                                world_dir=ctx.paths.world)),
                        cadence_threshold=_ct)
                except Exception as _re_err:
                    print(f"[daemon claim] WARN: reallocation-exempt gate "
                          f"raised, falling back to the cross_lane refusal for "
                          f"{goal_id} by {agent_name}: "
                          f"{type(_re_err).__name__}: {_re_err}",
                          file=sys.stderr)
                    _realloc = {}

                _log_reallocation_exemption(
                    ctx, goal_id=goal_id, agent_claiming=agent_name,
                    intended_agent=intended, result=_realloc)

                if _realloc.get("exempt"):
                    # Claims cleanly: NO override flag, NO ledger entry. That is
                    # outcome 3 of  — a routine cross_lane override
                    # would poison override-bypass-ledger.jsonl as retirement
                    # evidence (guard-4817). The trace lives in gate-firings.
                    pass
                elif not cross_lane:
                    # Message and error code kept BYTE-IDENTICAL: callers match
                    # on `cross_lane_refused` and on this text, and the gate's
                    # own reason is already recorded above (guard-2184 — never
                    # change the shape a downstream matcher consumes).
                    return Response.error(400, "cross_lane_refused",
                        f"Goal {goal_id} routed to '{intended}' but claimer "
                        f"is '{agent_name}'. Pass cross_lane query param to "
                        f"override (justification logged to "
                        f"override-bypass-ledger.jsonl).")
                else:
                    _audit_cross_lane_claim_inline(
                        ctx, goal_id=goal_id, agent_claiming=agent_name,
                        intended_agent=intended, justification=cross_lane,
                        category=goal.get("category"), title=goal.get("title"))

            existing = goal.get("claimed_by")
            # Orphan-sid claim (, guard-4434): a record whose
            # claimed_by is EMPTY while claimed_by_sid names a session IS a
            # claim — own-cloud fenced-PUT reconcile damage (rb-3636, class
            # ) produces exactly this shape. goal-selector.py's
            # orphan_sid_claim block () already WITHHOLDS such a
            # record from candidates until the claim ages past the same
            # expiry ladder; claim() must agree, or the two doors disagree
            # (rb-12192's lesson). A sid-less caller counts as a different
            # session, as in the selector. A caller whose own sid matches:
            # its own claim, unchanged (falls through as an idempotent no-op
            # exactly as before this branch existed).
            holder_sid = goal.get("claimed_by_sid")
            orphan_sid_claim = (
                not existing
                and isinstance(holder_sid, str) and bool(holder_sid)
                and holder_sid != (claim_sid or ""))
            claim_summary = f"{'renew ' if renew else ''}claim {goal_id}"
            if open_turn_admitted:
                # : an open merge TURN admitted this not-yet-due claim;
                # the reason rides the history summary so an early claim is always
                # traceable to its TURN, the same the --allow-early path records.
                claim_summary += " (open-turn: not-yet-due recurring admitted by an open merge TURN)"
            if (existing and existing != agent_name) or orphan_sid_claim:
                # Staleness take-back (): mirror goal-selector.py's
                # claim-visibility contract. The selector makes a
                # stale-claimed world goal VISIBLE again once its claim expires;
                # if claim() keeps hard-409ing, selector and endpoint DISAGREE
                # and the world queue LIVELOCKS (goal offered to the agent, which
                # then cannot claim it). A claim is stale when
                # claim_age > effective_timeout, where effective_timeout is
                # claim_timeout_hours capped at 2x interval_hours for recurring
                # goals (a short-interval goal must not stay claimed for the full
                # window). Selector-parity on the edge cases:
                #   - claim_timeout_hours is None (no expiry configured) -> NEVER
                #     take back (selector's legacy `continue`).
                #   - claimed_at missing/unparseable (claim_age is None) -> treat
                #     as expired and take back (selector falls through to include).
                #     Safe: claim() ALWAYS stamps claimed_at under this same lock
                #     (below), so a live in-flight claim always carries a
                #     parseable timestamp; a timestamp-less claim is legacy/manual
                #     residue and stealing it is the correct recovery.
                claim_timeout_hours = _load_claim_timeout_hours(
                    ctx.paths.project_root)
                claim_age = None
                effective_timeout = None
                if claim_timeout_hours is not None:
                    effective_timeout = claim_timeout_hours
                    if goal.get("recurring"):
                        interval = goal.get("interval_hours")
                        if not interval:
                            rd = goal.get("remind_days")
                            interval = (rd * 24) if rd else 24
                        effective_timeout = min(claim_timeout_hours, 2 * interval)
                    claim_age = _hours_since(goal.get("claimed_at"))
                    stale = (claim_age is None) or (claim_age > effective_timeout)
                else:
                    stale = False  # no expiry configured -> keep the claim
                # : an orphan-s record carries NO claimed_by to
                # name. Name the holder anyway — "unnamed session" + the first
                # 8 chars of its sid — never None or empty, so the refusal and
                # the ledger row stay diagnosable. (holder_sid is truthy here
                # by construction: the orphan predicate requires it.)
                prior_display = (existing or
                                 f"unnamed session {holder_sid[:8]}")
                if not stale:
                    return Response.error(409, "already_claimed",
                        f"Goal {goal_id} already claimed by {prior_display}")
                # Expired claim -> take it back. Audit the steal to the bypass
                # ledger (like cross_lane) so claim contention is debuggable.
                # prior_display carries the orphan-s name () so the
                # ledger row names the holder the same way the refusal does.
                _audit_stale_claim_takeback_inline(
                    ctx, goal_id=goal_id, agent_claiming=agent_name,
                    prior_claimer=prior_display, claim_age_hours=claim_age,
                    effective_timeout_hours=effective_timeout,
                    category=goal.get("category"), title=goal.get("title"))
                claim_summary = (f"claim {goal_id} (take-back from "
                                 f"{prior_display})")
            elif existing == agent_name:
                # SAME-AGENT, possibly DIFFERENT SESSION ().
                # The branch above only fires for a DIFFERENT agent, so this
                # case previously fell straight through as an idempotent no-op:
                # two sessions of one agent both "succeeded" and neither was
                # warned. Refuse ONLY on positive confirmation that the holder
                # is the agent's live autonomous runner — that is the dangerous
                # shape (an observer/assistant session claiming what the running
                # loop already holds). Every other case still falls through
                # unchanged, preserving:
                #   - same-session re-claim  -> idempotent no-op (sids equal)
                #   - legacy claim, no sid   -> no-op (holder_sid falsy)
                #   - caller sent no sid     -> no-op (claim_sid falsy)
                #   - dormant/previous session -> allowed takeover
                holder_sid = goal.get("claimed_by_sid")
                _other_sid = bool(holder_sid and claim_sid
                                  and holder_sid != claim_sid)
                _holder_live = _other_sid and _holder_session_is_live_runner(
                    ctx, agent_name, holder_sid, goal_id)
                # : a claim this young is live whatever the probes say
                # (_FRESH_CLAIM_GRACE_S). First writer wins: the second claimant
                # learns here, in one call, not at its first commit a unit later.
                try:
                    _age_h = _hours_since(goal.get("claimed_at"))
                except TypeError:  # an offset-aware stamp: unreadable here, so unparseable
                    _age_h = None
                _claim_age_s = None if _age_h is None else _age_h * 3600.0
                _fresh = (_other_sid and not _holder_live
                          and _claim_age_s is not None
                          and abs(_claim_age_s) < _FRESH_CLAIM_GRACE_S)
                if _holder_live or _fresh:
                    # : the detail must name the holder CORRECTLY.
                    # _holder_session_is_live_runner has returned True for a
                    # live non-reducer worker Body since -a/,
                    # but this text still said "this agent's running
                    # autonomous loop ... stop the other session first" for
                    # EVERY refusal. The running-loop reading is only true in
                    # the one case where `running-session-id` is readable on
                    # THIS box and names the holder; the predicate's docstring
                    # says that file names only the reducer, and a worker Body
                    # never writes it (/start W0). A caller that read the old
                    # text for a worker-holder refusal was told a second
                    # runner exists (contradicting its own
                    # runner-identity-check) and invited to STOP a live
                    # worker Body — which would destroy that Body's in-flight
                    # work, when the only correct action is to pick a
                    # different goal. So branch on which case fired:
                    #   - holder_sid == local running-session-id -> the holder
                    #     IS the running loop; keep today's wording verbatim.
                    #   - otherwise (same-box body heartbeat, cross-box
                    #     in_flight_bodies row, or the absent-rsid branch a
                    #     worker box always takes) -> the holder is a live
                    #     non-reducer Body; name it as a worker Body and drop
                    #     the stop-it advice.
                    # The 409 CODE same_agent_other_session is unchanged --
                    # tests and callers key on it (the goal's own instruction),
                    # so only the human-readable detail differs by case.
                    import os as _os
                    _rsid_file = (ctx.paths.agent / "session"
                                  / "running-session-id")
                    _running_sid = ""
                    try:
                        if _os.path.exists(_rsid_file):
                            with open(_rsid_file, "r", encoding="utf-8") as _f:
                                _running_sid = _f.read().strip()
                    except Exception:  # noqa: BLE001 -- fail to the safe text
                        _running_sid = ""
                    if _fresh:
                        _holder_clause = (
                            f"That claim is {_claim_age_s:.0f}s old, inside the "
                            f"{_FRESH_CLAIM_GRACE_S}s window in which a claim is "
                            f"treated as live: its holder's heartbeat and "
                            f"in-flight row reach other boxes more slowly than "
                            f"the claim does. Two Bodies working one goal "
                            f"duplicates side effects — do NOT proceed. Pick a "
                            f"different goal; once the claim is older than the "
                            f"window a holder with no liveness signal is taken "
                            f"over.")
                    elif _running_sid == holder_sid:
                        _holder_clause = (
                            f"That session is this agent's running autonomous "
                            f"loop. Two sessions working one goal duplicates "
                            f"side effects — do NOT proceed. Pick a different "
                            f"goal, or stop the other session first.")
                    else:
                        _holder_clause = (
                            f"That session is a live worker Body of "
                            f"{agent_name} (sid={holder_sid}), not the "
                            f"reducer. Two Bodies working one goal "
                            f"duplicates side effects — do NOT proceed. "
                            f"Pick a different goal; the holder's in-flight "
                            f"work must not be stopped.")
                    return Response.error(
                        409, "same_agent_other_session",
                        f"Goal {goal_id} is already claimed by a DIFFERENT "
                        f"LIVE session of {agent_name} "
                        f"(holding sid={holder_sid}, claimed_at="
                        f"{goal.get('claimed_at')}; your sid={claim_sid}). "
                        f"{_holder_clause}")
                if _other_sid:
                    # Fell through the refusal above => the holder is DORMANT.
                    # Outcome 4 requires the takeover be logged, not silent:
                    # this is the one path where a claim legitimately changes
                    # hands between two sessions of one agent, so it must leave
                    # a trace for the same reason the collision did not.
                    import sys as _sys
                    print(f"[daemon claim] cross-session take-over of "
                          f"{goal_id}: dormant sid={holder_sid} -> "
                          f"sid={claim_sid} (agent {agent_name})",
                          file=_sys.stderr)
                    # : the line above is written INSIDE the daemon,
                    # so the displaced session cannot read it and the event was
                    # invisible to audit. Emit the same fact durably, to the
                    # ledger four sibling claim-events already use. This makes
                    # take-overs COUNTABLE; it does not notify the loser, which
                    # is the separate half  leaves open.
                    _audit_cross_session_takeover_inline(
                        ctx, goal_id=goal_id, agent_name=agent_name,
                        holder_sid=holder_sid, claim_sid=claim_sid,
                        category=goal.get("category"),
                        title=goal.get("title"),
                        claim_age_s=_claim_age_s)
                    # : record WHAT this claim displaced ON THE GOAL
                    # itself, not only in the ledger. The merge reads goal
                    # records, and without this it cannot tell a sanctioned
                    # take-over from a race: coordination_merge._merge_goal's
                    # same-agent branch picks "older claimed_at stands", so a
                    # take-over record merged with a peer copy still holding the
                    # displaced claim reverts to the DISPLACED session's triple
                    # (claimed_by_sid/claimed_at) while keeping the taker's
                    # last_modified and executed_by_sid -- the two-owner shape
                    # this goal names. The listing side stands over a claim it
                    # lists (the merge-side half of the fix); two takers of the
                    # same dormant claim list nothing and stay first-claim-wins.
                    # Each entry names the displaced session and the stamp of
                    # the claim it held; the take-over moment is this record's
                    # own claimed_at, stamped below. Bounded to the most recent
                    # 5 displacements.
                    _displaced = goal.get("displaced_claims")
                    if not isinstance(_displaced, list):
                        _displaced = []
                    _displaced.append({
                        "sid": holder_sid,
                        "claimed_at": goal.get("claimed_at"),
                    })
                    goal["displaced_claims"] = _displaced[-5:]
                    claim_summary = (f"claim {goal_id} (cross-session "
                                     f"take-over from dormant {holder_sid})")

            goal["claimed_by"] = agent_name
            goal["claimed_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            # : stamp the recency clock in the SAME mutation as the
            # claim triple. coordination_merge._merge_goal picks its LWW base by
            # last_modified and moves claimed_by/claimed_by_sid/claimed_at as a
            # UNIT, so a claim that does not advance this field is INVISIBLE to
            # the merge: a peer snapshot carrying the pre-claim state wins and
            # overwrites it, and the later release REVERTS (measured twice on
            # , 2026-09-13). guard-2872 states the general rule and
            # update_goal already honours it at its cascade; this path did not.
            # Reuse claimed_at rather than taking a second clock reading -- the
            # invariant consumers check is last_modified >= claimed_at, and two
            # reads can straddle a second boundary and produce the very skew
            # this line exists to remove.
            goal["last_modified"] = goal["claimed_at"]
            #  slice 1: stamp the claiming session so a same-agent
            # cross-session collision is visible after the fact. Only written
            # when the caller supplied one — never clobber a prior SID with a
            # None from a caller that does not send it, since a take-back or a
            # legacy caller would otherwise erase the holding session's identity
            # and make the collision LESS diagnosable than before.
            if claim_sid:
                goal["claimed_by_sid"] = claim_sid
            # Attempt marker (): a CLAIM is the goal's first real
            # attempt signal. `started` already rides _COMPACT_GOAL_KEEP but had
            # NO writer on the goal path, so precheck-eval cmd_cycles could not
            # tell a WITHDRAWN skip (never attempted — 96.5% of skips, e.g. a
            # dedup sweep skipping a pending duplicate straight from pending)
            # from genuine attempted-then-failed work, and a dedup sweep could
            # trip a phantom repeated_failure Investigate (it hit asp-335, the
            # team's primary strategic aspiration). setdefault → idempotent
            # (never overwrite an existing marker; a stale-claim take-back keeps
            # the original attempt time). Zero hot-path tax: `started` is already
            # in the compact projection both sides read.
            goal.setdefault("started", goal["claimed_at"])
            # : executor identity that SURVIVES completion.
            # `completed_by` is derived from the CALLER at close time by all
            # three of its writers, so it records who ISSUED the close, not who
            # did the work — and it is unfalsifiable, because guard-151 pops
            # `claimed_by`/`claimed_at`/`claimed_by_sid` on every terminal
            # transition. Measured: of 4178 completed world goals, 3872 carry
            # completed_by and ZERO also carry claimed_by, so the obvious audit
            # ("flag completed_by != claimed_by") returns 0 forever on every box
            # no matter how wrong the field is. The SID pair is popped
            # identically (633 carry completed_by_sid, 0 carry both), so there
            # is no SID-shaped way out either.
            #
            # The fix is a SIBLING field, never a repair of the pop (rb-2148 —
            # add an optional sibling, never break the locked field). guard-151
            # is a designed, convention-backed, anchor-commented invariant;
            # preserving claimed_by through completion would violate it at two
            # anchored sites. `executed_by` survives BY CONSTRUCTION: every pop
            # in this module and in aspirations.py is explicit-key, so nothing
            # reaches a field they do not name.
            #
            # WRITTEN HERE, inside the claim, under the same lock — never as a
            # caller-side follow-on update-goal (guard-2793 / guard-2309: never
            # chain aspirations-claim.sh with a follow-on goal write).
            #
            # UNCONDITIONAL, mirroring `claimed_by` above — deliberately NOT
            # `setdefault` like `started` on the line before, and this is the
            # one judgment call in the change. The two differ on the take-back
            # path: `started` answers "when was this FIRST attempted", so it
            # must keep the original; `executed_by` answers "who did the work",
            # and on a stale-claim take-back the original holder is by
            # definition the one who went dormant. setdefault would durably
            # record an ABANDONER as the executor, defeating the field's whole
            # purpose. The residual ambiguity is real and is not fixed here: if
            # A claims, executes substantially, dies, and B takes over only to
            # close, this records B. That case is rarer than plain abandonment
            # and no claim-time write can distinguish them.
            #
            # Note this does NOT contradict the goal's "never overwrite it":
            # the evil that spec names is CLOSE-path clobbering (the complete-by
            # endpoint's unconditional completed_by write, which destroys a
            # correct prior value). No non-claim path writes executed_by at all.
            goal["executed_by"] = agent_name
            # The SID half CLEARS on a no-sid claim rather than persisting —
            # and this DELIBERATELY diverges from the `claimed_by_sid` write
            # above, which keeps a prior value. Do not "restore consistency"
            # with that neighbour: its comment's rationale ("never clobber a
            # prior SID with a None") holds only because guard-151 pops the
            # whole claim triple at every terminal transition, so a stale
            # claimed_by/claimed_by_sid pair lives at most until close.
            # executed_by is designed to SURVIVE completion, so the identical
            # code shape here would make the divergence PERMANENT: a reclaim
            # through the `_no_sid_bypass()` hatch would leave the new agent
            # beside the previous holder's sid, forever. A permanently
            # contradictory attribution pair is worse than a missing one — an
            # absent executed_by_sid reads honestly as "not recorded", a stale
            # one reads as a confident wrong answer, which is the exact
            # un-auditability this field exists to remove.
            # (echo-fec-executed-by-sid-can-go-stale-202608081700; guard-3116 —
            # derive the write-guard from the question the field answers, never
            # by mirroring the adjacent field.)
            if claim_sid:
                goal["executed_by_sid"] = claim_sid
            else:
                goal.pop("executed_by_sid", None)

            # START (, Unit 3). The end state of the separate
            # `update-goal status in-progress` this replaces -- the status, and
            # the selection_count / last_selected bump update_goal fires on the
            # TRANSITION into in-progress (the goal-selector's aspiration cooldown
            # reads last_selected) -- in this one write. Only a `pending` goal
            # starts. An `in-progress` one is already started (a resume or a
            # take-back): no second bump, update_goal's own idempotency guard.
            # Any other non-terminal status keeps the claim and its status and
            # hands the reason back: a start that cannot apply must not refuse a
            # claim that is valid on those goals today.
            start_result = None
            if start:
                _was = goal.get("status")
                if agent_name != agent:
                    # A claimer working a PARTNER's queue never starts the goal:
                    # the partner's own stranded-claim sweep reads a claimless
                    # in-progress as stranded and flips it back, clobbering the
                    # later terminal write (rb-3673, ).
                    start_result = (f"not-applied: cross-agent claim ({agent_name} "
                                    f"on {agent}'s queue), rb-3673")
                elif _was == "in-progress":
                    start_result = "already-in-progress"
                elif _was != "pending":
                    start_result = (f"not-applied: status is {_was!r}, "
                                    "only pending starts")
                else:
                    _cand = dict(goal)
                    _cand["status"] = "in-progress"
                    try:
                        _validate_goal(_cand)
                    except ValueError as _ve:
                        start_result = f"not-applied: {_ve}"
                    else:
                        goal["status"] = "in-progress"
                        asp["selection_count"] = int(
                            asp.get("selection_count", 0) or 0) + 1
                        asp["last_selected"] = datetime.now().isoformat(
                            timespec="seconds")
                        _recompute_progress(asp)
                        claim_summary += " +start"
                        start_result = "applied"

            if early is not None:
                claim_summary += f" (early: {allow_early[:200]})"
            if allow_deferred:
                claim_summary += f" (deferred: {allow_deferred[:200]})"

            history.snapshot(live_path, base_dir, agent,
                             summary=claim_summary)
            # : the merge layer arbitrates two live claims by first-claim-wins
            # on claimed_at, so the stamp must be the moment of the PERSIST, not of the
            # decision. The snapshot above is the slow step (a directory listing and file
            # reads on the history store): a shared-disk stall held it for 1104 s on
            # 2026-11-22, and the stamp taken before it then outranked a claim that had
            # landed meanwhile. last_modified rides the same reading, as at the first stamp.
            goal["claimed_at"] = goal["last_modified"] = datetime.now().strftime(
                "%Y-%m-%dT%H:%M:%S")
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=claim_summary,
                             lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)
    except OSError as e:
        _detail = str(e)
        if isinstance(e, TimeoutError):
            # A lock timeout reads as "unclaimed, retry", and hid a peer's live claim
            # for a 25-minute unclaimed pass (): name the holder from a
            # lock-free read. A read that fails only drops this note.
            try:
                _hit = _find_goal(_read_jsonl(live_path), goal_id)
                if _hit is not None:
                    _g = _hit[2]["goals"][_hit[1]]
                    _detail += (
                        f" [lock-free read of {goal_id} after the failure: "
                        f"status={_g.get('status')} claimed_by={_g.get('claimed_by')} "
                        f"claimed_by_sid={_g.get('claimed_by_sid')} "
                        f"claimed_at={_g.get('claimed_at')}; a holder other than "
                        f"you means the goal is taken, none means no claim on this "
                        f"daemon's copy, so retry]")
            except Exception:  # noqa: BLE001 -- a note must never replace the error
                pass
        return Response.error(500, "write_failed", _detail)

    # never-success-without-persistence invariant extended to claim()
    # (; add_goal-pattern ). Two live specimens on a fleet box
    # 2026-07-16 ( ~03:29 +  04:34): claim returned a
    # complete success JSON with claimed_by set, raw-store read-back showed
    # claimed_by=None moments later — the bare-locked write's fenced PUT
    # resolved away against stale mirror state. A silent claim loss is a
    # cross-agent DOUBLE-CLAIM hazard (two agents both believing they own the
    # goal). Verify claimed_by landed in the authoritative store BEFORE
    # returning success; refuse the false 200 on definitive absence so the
    # wrapper/caller retries. Conservative fail-open (see
    # _verify_claim_persisted): a real success can never become a false failure.
    if start_result == "applied":
        # The start rides the claim's one write, so ONE authoritative lookup
        # confirms both fields ( outcome 3): a swallowed PUT that kept
        # the claim and lost the status, or the reverse, fails the call and
        # names exactly the field(s) the store does not carry. A retry is safe:
        # the same agent and sid re-claim idempotently and the start then reads
        # already-in-progress.
        _persisted, _mismatches = _verify_transition_persisted(
            live_path, claimed_asp_id, goal_id,
            {"claimed_by": agent_name, "status": "in-progress",
             **({"claimed_by_sid": claim_sid} if claim_sid else {})})
        if not _persisted:
            _detail = _format_transition_mismatches(_mismatches)
            print(f"[daemon claim] WRITE-LOSS DETECTED: claim+start of "
                  f"{goal_id} by {agent_name} returned success-shaped but the "
                  f"authoritative store does not carry it (own-cloud silent "
                  f"write-loss, g-115-2306) -- {_detail}", file=sys.stderr)
            return Response.error(
                500, "claim_not_persisted",
                f"claim of {goal_id} by {agent_name} with start did not persist "
                f"to the authoritative store (own-cloud claim-loss, g-115-2306); "
                f"retry the claim [{_detail}]")
    elif not _verify_claim_persisted(live_path, claimed_asp_id, goal_id,
                                     agent_name, claim_sid):
        print(f"[daemon claim] WRITE-LOSS DETECTED: claim of {goal_id} by "
              f"{agent_name} returned success-shaped but claimed_by is absent "
              f"from the authoritative store after write (own-cloud silent "
              f"claim-loss, g-115-2306)", file=sys.stderr)
        return Response.error(
            500, "claim_not_persisted",
            f"claim of {goal_id} by {agent_name} did not persist to the "
            f"authoritative store (own-cloud claim-loss, g-115-2306); retry "
            f"the claim")

    # `start` is present ONLY when the caller asked for it: a plain claim answers
    # byte-identically, and a caller that asked reads its fate here -- "applied",
    # "already-in-progress" or "not-applied: <why>". A daemon that predates the
    # flag sends no `start` key at all, which the wrapper reports as skew.
    _claim_resp = {"ok": True, "goal": goal}
    if start_result is not None:
        _claim_resp["start"] = start_result
    if claim_warnings:
        _claim_resp["warnings"] = claim_warnings
    return Response.json(_claim_resp)


def rehome_recurring_backfill(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/rehome-recurring-backfill?source=<world|agent>
        [&rehome_target=<asp-id>][&dry_run=true]

    One-shot sweep over ALREADY-ARCHIVED aspirations (g-357-31): every archived
    row still carrying a live (non-terminal) recurring=true goal has that goal
    re-homed into the live container — same target rules as the archive-time
    guard (_recurring_rehome_target) — and the archived copy becomes a
    `superseded` pointer. Idempotent: a second run moves nothing. `dry_run=true`
    reports the plan without writing either file. Archive rows are mutated IN
    PLACE and the whole list is written back — no row is dropped or replaced
    wholesale (guard-4066 / _archive_replace_row's keep clause).
    """
    from ..server import Response
    source = (ctx.query.get("source") or "world").strip()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source",
                              "source must be world or agent")
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard
    agent = _agent_name(ctx)
    live_path, base_dir = _resolve_paths(ctx, source)
    archive_path = base_dir / "aspirations-archive.jsonl"
    dry_run = (ctx.query.get("dry_run") or "").strip().lower() in ("true", "1", "yes")
    requested = (ctx.query.get("rehome_target") or "").strip() or None
    configured = _load_rehome_container(ctx.paths.project_root)
    warnings: List[str] = []
    moved_by_asp: Dict[str, List[str]] = {}
    target_id: Optional[str] = None
    target_how = ""
    archive_scanned = 0
    stranded_count = 0
    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            archive = _read_jsonl(archive_path)
            archive_scanned = len(archive)
            stranded = [a for a in archive
                        if isinstance(a, dict) and _find_recurring_pending(a)]
            stranded_count = len(stranded)
            if stranded:
                target, target_how = _recurring_rehome_target(
                    items, "", requested, configured)
                if target is None:
                    ids = ", ".join(
                        f"{a.get('id')}({len(_find_recurring_pending(a))})"
                        for a in stranded)
                    return Response.error(400, "recurring_rehome_target_missing",
                        f"{len(stranded)} archived aspiration(s) carry live recurring "
                        f"goal(s): {ids}; no live container can adopt them ({target_how}). "
                        f"Pass rehome_target=<live asp id> or flag a live aspiration "
                        f"`recurring_home: true`.")
                target_id = str(target.get("id"))
                for a in stranded:
                    aid = str(a.get("id"))
                    moved = _rehome_recurring_goals(
                        a, aid, target, warnings,
                        f"stranded in the archive under {aid}; re-homed to {target_id} "
                        f"({target_how}) by the g-357-31 backfill sweep")
                    if moved:
                        moved_by_asp[aid] = moved
                if moved_by_asp and not dry_run:
                    _atomic_write_jsonl(archive_path, archive)
                    n = sum(len(v) for v in moved_by_asp.values())
                    history.snapshot(live_path, base_dir, agent,
                                     summary=f"rehome-recurring-backfill ({n} -> {target_id})")
                    _atomic_write_jsonl(live_path, items)
                    changelog.append(base_dir, agent, live_path, "edit",
                                     summary=f"rehome-recurring-backfill ({n} goal(s) -> {target_id})",
                                     lines_changed=len(items))
                    _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))
    return Response.json({
        "ok": True,
        "dry_run": dry_run,
        "archived_scanned": archive_scanned,
        "stranded_aspirations": stranded_count,
        "moved": moved_by_asp,
        "moved_count": sum(len(v) for v in moved_by_asp.values()),
        "target": target_id,
        "target_how": target_how or None,
        "warnings": warnings if warnings else None,
    })


def rehome_goal(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/rehome-goal?source=<world|agent>&goal_id=<id>
        &to_asp=<asp-id>[&reason=<text>][&dry_run=true]

    Move ONE goal into a live aspiration under its SAME id (g-353-65, B4
    move-on-touch: world/conventions/goal-intake-management.md §5-6, I6). Same
    shape _rehome_recurring_goals writes: the target adopts a copy stamped
    rehomed_from / rehomed_at / rehome_reason, and the copy left behind becomes a
    `superseded` pointer (rehomed_to, superseded_by_goal = the same id). The
    pointer IS the tombstone: the live store union-merges with no deletion
    (guard-1072), so a popped record would be resurrected by any peer. Never
    renumbers — aspirations-move-goals.py does, and a new id breaks every
    blocked_by / reply / ledger reference to the goal (guard-1690). Idempotent:
    a target already holding the id adopts nothing and the source pointer is
    re-asserted; a goal whose only live copy is already in the target is a
    no-op (already_rehomed). The pointer is stamped last_modified=now and
    recurring=false (guard-6913): `superseded` is NOT a merge-terminal status,
    so a pointer that does not out-date a peer's stale live copy loses LWW and
    the move comes back as a duplicate.
    """
    from ..server import Response
    source = (ctx.query.get("source") or "world").strip()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source",
                              "source must be world or agent")
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard
    goal_id = (ctx.query.get("goal_id") or "").strip()
    to_asp = (ctx.query.get("to_asp") or "").strip()
    if not goal_id or not to_asp:
        return Response.error(400, "missing_params", "goal_id and to_asp are required")
    reason = (ctx.query.get("reason") or "").strip() or "move-on-touch (g-353-65)"
    dry_run = (ctx.query.get("dry_run") or "").strip().lower() in ("true", "1", "yes")
    agent = _agent_name(ctx)
    live_path, base_dir = _resolve_paths(ctx, source)
    adopted_new = False
    from_asp = None
    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            live = [(a, g) for a in items if isinstance(a, dict)
                    for g in (a.get("goals") or [])
                    if isinstance(g, dict) and g.get("id") == goal_id
                    and g.get("status") != "superseded"]
            if not live:
                return Response.error(404, "goal_not_found",
                                      f"{goal_id}: no live copy in the {source} store")
            outside = [(a, g) for a, g in live if a.get("id") != to_asp]
            if not outside:
                # Idempotent ONLY when a pointer proves an earlier move here; a
                # goal that merely lives in to_asp has nothing to move.
                moved_here = any(
                    g.get("status") == "superseded" and g.get("rehomed_to") == to_asp
                    for a in items if isinstance(a, dict) and a.get("id") != to_asp
                    for g in (a.get("goals") or [])
                    if isinstance(g, dict) and g.get("id") == goal_id)
                if not moved_here:
                    return Response.error(400, "invalid_target",
                                          f"{goal_id} already lives in {to_asp}; nothing to move")
                return Response.json({"ok": True, "dry_run": dry_run, "goal_id": goal_id,
                                      "from_asp": None, "to_asp": to_asp,
                                      "adopted_new": False, "already_rehomed": True})
            holder, goal = outside[0]
            from_asp = str(holder.get("id"))
            target = next((a for a in items if isinstance(a, dict)
                           and a.get("id") == to_asp), None)
            if (target is None or to_asp == from_asp
                    or target.get("status") in ("completed", "retired")
                    or target.get("archived")):
                return Response.error(400, "invalid_target",
                                      f"{to_asp} is not a live aspiration other than {from_asp}")
            now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            if goal_id not in {g.get("id") for g in (target.get("goals") or [])
                               if isinstance(g, dict)}:
                adopted = dict(goal)
                adopted["rehomed_from"] = from_asp
                adopted["rehomed_at"] = now
                adopted["rehome_reason"] = reason
                adopted["last_modified"] = now
                target.setdefault("goals", []).append(adopted)
                adopted_new = True
            prior_note = goal.get("outcome_note") or ""
            goal["status"] = "superseded"
            goal["recurring"] = False
            goal["rehomed_to"] = to_asp
            goal["rehomed_at"] = now
            goal["superseded_by_goal"] = goal_id
            goal["disposition_reason"] = reason
            goal["outcome_note"] = (f"REHOMED {now}: the live copy is {goal_id} in {to_asp} "
                                    f"({reason})." + (f"\n\n{prior_note}" if prior_note else ""))
            goal["last_modified"] = now
            _recompute_progress(target)
            _recompute_progress(holder)
            if not dry_run:
                history.snapshot(live_path, base_dir, agent,
                                 summary=f"rehome-goal {goal_id} {from_asp} -> {to_asp}")
                _atomic_write_jsonl(live_path, items)
                changelog.append(base_dir, agent, live_path, "edit",
                                 summary=f"rehome-goal {goal_id} {from_asp} -> {to_asp}",
                                 lines_changed=len(items))
                _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))
    return Response.json({"ok": True, "dry_run": dry_run, "goal_id": goal_id,
                          "from_asp": from_asp, "to_asp": to_asp,
                          "adopted_new": adopted_new})


def archive_sweep(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/archive-sweep?source=<world|agent>

    Batch operation: classify all aspirations, archive completed/retired,
    recover corrupted recurring goals.
    """
    from ..server import Response

    source = (ctx.query.get("source") or "world").strip()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source",
                              "source must be world or agent")

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    agent = _agent_name(ctx)
    live_path, base_dir = _resolve_paths(ctx, source)
    archive_path = base_dir / "aspirations-archive.jsonl"
    warnings: List[str] = []

    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            to_archive: List[Dict[str, Any]] = []
            remaining: List[Dict[str, Any]] = []
            recovered = 0

            # Resurrection reconcile FIRST (goal-completion audit 2026-08-16):
            # a live copy of an aspiration the archive already holds as
            # terminal gets the archive's disposition back on the goals the
            # archive dispositioned, and — when nothing post-dates the
            # archive — is re-marked so the classification below archives it
            # (replace-by-id) instead of leaving a pristine pending zombie
            # live forever. Reads the archive under the live lock; the
            # classification loop re-reads it only when there is something
            # to archive, so this is the one archive read on the no-op path.
            resurrected_goal_ids = _reconcile_resurrected(
                items, _read_jsonl(archive_path), warnings)

            for a in items:
                if a.get("status") in ("completed", "retired"):
                    recurring = _find_recurring_goals(a)
                    if recurring:
                        rg_ids = ", ".join(g["id"] for g in recurring)
                        warnings.append(
                            f"Recovering {a['id']} -- has {len(recurring)} recurring "
                            f"goal(s): {rg_ids}. Resetting to active.")
                        a["status"] = "active"
                        a["archived"] = False
                        a.pop("completed_at", None)
                        for g in recurring:
                            if g.get("status") == "completed":
                                g["status"] = "pending"
                        _recompute_progress(a)
                        remaining.append(a)
                        recovered += 1
                    else:
                        if a.get("status") == "completed":
                            unfinished = _find_unfinished_goals(a)
                            if unfinished:
                                uf_ids = ", ".join(g["id"] for g in unfinished)
                                warnings.append(
                                    f"Recovering {a['id']} -- has {len(unfinished)} "
                                    f"unfinished goal(s): {uf_ids}. Resetting to active.")
                                a["status"] = "active"
                                a["archived"] = False
                                a.pop("completed_at", None)
                                _recompute_progress(a)
                                remaining.append(a)
                                recovered += 1
                                continue
                        # : disposition open goals BEFORE archiving.
                        # The completed-path guard above keeps
                        # completed-with-unfinished aspirations live, but the
                        # RETIRED path has no such guard — its open goals would
                        # ride into the archive still non-terminal and strand as
                        # invisible-pending (no read path / the selector scans
                        # the archive). No-op for completed-with-no-unfinished
                        # (they reach here only after the guard found none).
                        stranded = _disposition_open_goals_on_retire(a, a["id"])
                        if stranded:
                            warnings.append(
                                f"Archived {a['id']} (retired): auto-dispositioned "
                                f"{len(stranded)} open goal(s) to 'skipped' to "
                                f"prevent invisible-pending stranding (g-115-2860): "
                                f"{', '.join(stranded)}.")
                        to_archive.append(a)
                else:
                    recurring = _find_recurring_goals(a)
                    if recurring:
                        corrupted = [g for g in recurring
                                     if g.get("status") == "completed"]
                        if corrupted:
                            c_ids = ", ".join(g["id"] for g in corrupted)
                            warnings.append(
                                f"Recovering {len(corrupted)} corrupted recurring "
                                f"goal(s) in {a['id']}: {c_ids}. Resetting to pending.")
                            for g in corrupted:
                                g["status"] = "pending"
                            _recompute_progress(a)
                            recovered += 1
                    shape_corrupted = _find_shape_recurring_corrupted(a)
                    if shape_corrupted:
                        s_ids = ", ".join(g["id"] for g in shape_corrupted)
                        warnings.append(
                            f"Recovering {len(shape_corrupted)} shape-recurring "
                            f"goal(s) in {a['id']} (recurring=false but "
                            f"interval_hours+lastAchievedAt set): {s_ids}. "
                            f"Resetting to pending.")
                        for g in shape_corrupted:
                            g["status"] = "pending"
                            # A goal that is not recurring leaving completed
                            # is a reopen: stamp it as update_goal does
                            # ().
                            g[_reopen_stamp.FIELD] = _reopen_stamp.next_stamp(
                                g, datetime.now().isoformat(timespec="seconds"))
                        _recompute_progress(a)
                        recovered += 1
                    remaining.append(a)

            if not to_archive:
                if recovered or resurrected_goal_ids:
                    history.snapshot(live_path, base_dir, agent,
                                    summary="archive-sweep (recovery only)")
                    _atomic_write_jsonl(live_path, remaining)
                    changelog.append(base_dir, agent, live_path, "edit",
                                     summary="archive-sweep (recovery only)",
                                     lines_changed=len(remaining))
                    _jsonl_cache().invalidate(live_path)
                return Response.json({
                    "ok": True,
                    "archived_count": 0,
                    "recovered": recovered,
                    "resurrected_reconciled": resurrected_goal_ids,
                    "warnings": warnings if warnings else None,
                })

            archived_goal_ids: set = set()
            for asp in to_archive:
                for g in asp.get("goals", []):
                    archived_goal_ids.add(g["id"])

            # Read existing archive, extend, normalize each, write the whole list back.
            # Replace-by-id on collision (): a record already present in
            # the archive (e.g. resurrected into the live file by an own-cloud
            # partial write, then re-retired) must NOT append a duplicate — the
            # incoming copy carries the newest state, so it replaces the stale
            # archive copy in place. Extend-only here appended a second copy per
            # re-sweep (observed: asp-344 archived as completed, resurrected,
            # retired in live — a plain extend would have doubled it).
            # Replace = aspiration-level fields from the incoming copy, goals
            # UNIONED (_archive_replace_row) — a resurrected snapshot can carry
            # fewer goals than the archive row it supersedes, and the archive
            # is the last home those records have (2026-08-16, asp-240).
            archive = _read_jsonl(archive_path)
            incoming_by_id = {a.get("id"): a for a in to_archive}
            deduped_replaced = 0
            for i, existing in enumerate(archive):
                eid = existing.get("id")
                if eid in incoming_by_id:
                    archive[i] = _archive_replace_row(
                        existing, incoming_by_id.pop(eid))
                    deduped_replaced += 1
            archive.extend(incoming_by_id.values())
            for asp in archive:
                _normalize_terminal_goals_in(asp)
            _atomic_write_jsonl(archive_path, archive)

            _clear_stale_blockers_inline(remaining, archived_goal_ids,
                                         repo=ctx.paths.project_root,
                                         archived=to_archive)

            history.snapshot(live_path, base_dir, agent,
                            summary=f"archive-sweep ({len(to_archive)} archived)")
            _atomic_write_jsonl(live_path, remaining)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=f"archive-sweep ({len(to_archive)} archived)",
                             lines_changed=len(remaining))
            _jsonl_cache().invalidate(live_path)

    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    return Response.json({
        "ok": True,
        "archived_count": len(to_archive),
        "deduped_replaced": deduped_replaced,
        "recovered": recovered,
        "resurrected_reconciled": resurrected_goal_ids,
        "warnings": warnings if warnings else None,
    })


def meta_update(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/meta-update?source=<world|agent>

    Body: JSON object of {field: value, ...} pairs to set on aspirations-meta.json.
    Locked read of the JSON file, apply field updates, atomic write back.
    Dotted field names are rejected (flat
    top-level keys only — use nested JSON values for sub-objects).

    The meta file is plain JSON (not JSONL), so we use json.load / json.dump
    with the same indent/ensure_ascii as _fileops.locked_write_json.
    """
    from ..server import Response

    source = (ctx.query.get("source") or "world").strip()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source",
                              "source must be world or agent")

    agent = _agent_name(ctx)

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    # Resolve meta-json path from the same base_dir as aspirations.jsonl.
    _, base_dir = _resolve_paths(ctx, source)
    meta_path = base_dir / "aspirations-meta.json"

    # Parse body — expects {field: value, ...} pairs.
    try:
        updates = _parse_body_json(ctx.body)
    except (ValueError, json.JSONDecodeError) as e:
        return Response.error(400, "invalid_body", str(e))

    if not isinstance(updates, dict):
        return Response.error(400, "invalid_body",
                              "body must be a JSON object of {field: value} pairs")
    if not updates:
        return Response.error(400, "empty_body",
                              "body must contain at least one field to update")

    # Reject dotted field names ().
    for field in updates:
        if "." in field:
            return Response.error(400, "dotted_field_rejected",
                f"Dotted field name '{field}' is not supported. "
                f"This endpoint writes flat top-level keys only. To write a "
                f"nested value, pass the parent field with a full nested JSON "
                f"object as the value.")

    _DEFAULT_META = {
        "last_updated": None,
        "last_evolution": None,
        "session_count": 0,
        "readiness_gates": {},
    }

    try:
        with file_locks.locked(meta_path):
            # #38 own-cloud: force-fresh BEFORE the raw read so the read sees a
            # peer's committed meta and the backend records the If-Match fence
            # etag — without it the _atomic_write below issues an UNCONDITIONAL
            # PUT (fence=None) that silently clobbers a concurrent peer's meta
            # update on a stale-lock-break race. No-op on LocalBackend.
            get_backend().refresh(meta_path)
            # Read existing or create default.
            if meta_path.exists():
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                before = json.dumps(data, sort_keys=True)
            else:
                data = dict(_DEFAULT_META)
                before = None

            # Apply updates.
            for field, value in updates.items():
                data[field] = value

            #  (f): an update that changes no field writes nothing:
            # no rewrite, no history snapshot, no changelog row. Under
            # own-cloud every rewrite is a new store version, and 67 of 275
            # versions of this key in one day carried no change (most from the
            # date-only last_updated in iteration-close). Compared as canonical
            # JSON, not with ==, because Python's == treats true as 1 and 5 as
            # 5.0. A missing file still materializes.
            if before is not None and json.dumps(data, sort_keys=True) == before:
                return Response.json({"ok": True, "data": data})

            # Atomic write via _fileops helper (same retry policy as
            # locked_write_json but we already hold the lock).
            assert_not_cruft(meta_path.parent, "mkdir (meta_update)")
            meta_path.parent.mkdir(parents=True, exist_ok=True)

            def _write(handle):
                json.dump(data, handle, indent=2, ensure_ascii=True)
                handle.write("\n")

            _atomic_write_with_fallback(
                meta_path, _write,
                fallback_counter_key="daemon_aspirations_meta_update")

            # History + changelog — meta.json is structural data worth versioning.
            history.snapshot(meta_path, base_dir, agent,
                             summary="meta-update")
            changelog.append(base_dir, agent, meta_path, "edit",
                             summary="meta-update",
                             lines_changed=1)

    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    return Response.json({"ok": True, "data": data})


def clear_stale_claims(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/clear-stale-claims?source=<world|agent>[&dry_run=true]

    Sweep the live aspirations store and clear the claim TRIPLE (claimed_by,
    claimed_at, claimed_by_sid) from any goal whose status is terminal.
    Idempotent — safe to re-run; zero-effect when there is no residue.
    Self-heal tool if any writer regresses on claim clearing.

    NOTE: this docstring previously read "Mirrors cmd_clear_stale_claims
    exactly." That function does not exist anywhere in the tree (measured
    g-306-145: the only occurrence of the name was this line), so the
    sentence asserted a parity relationship with nothing. It is worth
    recording rather than silently deleting: a stale mirror-claim on a
    self-heal sweeper invites a reader to go fix "the other side" and find
    no other side — the CLI twin that DOES exist is aspirations.py
    cmd_update_goal's terminal-status hook, which is a different function
    with a different name and was itself missing the sid pop.

    Query params:
      source   (optional, default "world") — "world" or "agent"
      dry_run  (optional, default "false") — "true" to report without writing

    Headers:
      X-Mind-Agent — agent name for history/changelog
    """
    from ..server import Response

    source = (ctx.query.get("source") or "world").strip()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source",
                              "source must be world or agent")

    dry_run = (ctx.query.get("dry_run") or "").strip().lower() == "true"
    agent = _agent_name(ctx)
    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard
    live_path, base_dir = _resolve_paths(ctx, source)
    cleared: List[str] = []

    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)

            for asp in items:
                for goal in asp.get("goals", []):
                    # The claim is a TRIPLE (claimed_by, claimed_at,
                    # claimed_by_sid) and all three must clear together —
                    #  added the sid to the four other pop sites in
                    # this file and missed this one ().
                    #
                    # SCOPED TO THIS SWEEPER (): the sid belongs in
                    # the SELECTION predicate of anything whose job is to FIND
                    # residue — it is not a universal rule for every predicate
                    # that reads the triple. Without the disjunct a terminal
                    # goal carrying ONLY an orphaned sid never matches, so it
                    # is permanently invisible to the sweeper that exists to
                    # clean it up — and this sweeper is the self-heal path for
                    # exactly that residue. The disjunct is what makes the fix
                    # retroactive for orphans already on disk, rather than only
                    # stopping new ones.
                    #
                    # The qualifier is load-bearing because release() in this
                    # same file deliberately does NOT carry the disjunct, for a
                    # reason documented at its had_claim assignment: it is
                    # handed a goal by id, so it selects nothing, and its
                    # narrow predicate gates a peer wake-up that an orphaned
                    # sid must not trigger. Read the local context before
                    # propagating this shape (guard-1561).
                    if (goal.get("status") in _TERMINAL_GOAL_STATUSES
                            and ("claimed_by" in goal or "claimed_at" in goal
                                 or "claimed_by_sid" in goal)):
                        cleared.append(goal.get("id"))
                        if not dry_run:
                            goal.pop("claimed_by", None)
                            goal.pop("claimed_at", None)
                            goal.pop("claimed_by_sid", None)
                            # : the recency stamp travels with the
                            # claim triple — see the claim() write site. A
                            # swept-clean orphan that does not move
                            # last_modified loses LWW to any peer snapshot
                            # still carrying the stale claim, so the sweep
                            # silently un-sweeps itself.
                            goal["last_modified"] = (
                                datetime.now().isoformat(timespec="seconds"))

            if cleared and not dry_run:
                history.snapshot(live_path, base_dir, agent,
                                summary=f"clear-stale-claims ({len(cleared)} goals)")
                _atomic_write_jsonl(live_path, items)
                changelog.append(base_dir, agent, live_path, "edit",
                                 summary=f"clear-stale-claims ({len(cleared)} goals)",
                                 lines_changed=len(items))
                _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    return Response.json({
        "ok": True,
        "cleared_count": len(cleared),
        "cleared_ids": cleared,
        "dry_run": dry_run,
    })


# ---------------------------------------------------------------------------
# Aspiration-level validation (mirrors aspirations.py::validate_aspiration)
# ---------------------------------------------------------------------------

def _validate_aspiration(asp: Dict[str, Any], *, auto_id: bool = False) -> None:
    """Validate an aspiration dict. Raises ValueError on invalid.

    Mirror of aspirations.py::validate_aspiration — duplicated per
    DECISIONS.md #3 (no cross-import from script module).

    auto_id=True (g-328-29): the add endpoint mints asp + goal ids in-lock
    AFTER this runs, so the id field is legally absent here and embedded
    goals are validated with require_id=False.
    """
    required = {"id", "title", "status", "goals", "priority", "archived"}
    if auto_id:
        required = required - {"id"}
    missing = required - set(asp.keys())
    if missing:
        raise ValueError(f"Missing required fields: {missing}")

    if "id" in asp and not _ASP_ID_RE.match(asp["id"]):
        raise ValueError(f"Invalid aspiration ID format: {asp['id']} (expected asp-NNN)")

    if asp["status"] not in _VALID_ASP_STATUSES:
        raise ValueError(f"Invalid aspiration status: {asp['status']}")

    if asp["priority"] not in _VALID_PRIORITIES:
        raise ValueError(f"Invalid priority: {asp['priority']}")

    if not isinstance(asp["goals"], list):
        raise ValueError("goals must be a list")

    if not isinstance(asp["archived"], bool):
        raise ValueError("archived must be a boolean")

    if "scope" in asp and asp["scope"] not in _VALID_SCOPES:
        raise ValueError(f"Invalid scope: {asp['scope']} (expected one of {_VALID_SCOPES})")

    if "coordination_mode" in asp and asp["coordination_mode"] not in _VALID_COORDINATION_MODES:
        raise ValueError(
            f"Invalid coordination_mode: {asp['coordination_mode']} "
            f"(expected one of {_VALID_COORDINATION_MODES})")

    if "sessions_active" in asp and not isinstance(asp["sessions_active"], (int, float)):
        raise ValueError("sessions_active must be a number")

    for goal in asp["goals"]:
        _validate_goal(goal, require_id=not auto_id)
        # Prose-verification-drift parity on the bulk aspiration-add path
        # () — mirrors the CLI validate_aspiration, which runs the
        # check via validate_goal on every embedded goal. No ctx here (pure
        # validator); telemetry falls back to the module-default meta_dir.
        _assert_no_prose_drift(goal)
        _assert_no_invalid_checks(goal)  # , same ADD-path parity
        _assert_paid_probes_cached(goal)  #  / guard-7798, same ADD-path parity
        _assert_depends_on_consistency(goal)  # , same ADD-path parity
        _assert_intended_agent_vocab(goal)  # selection-stack review 2026-08-21, same ADD-path parity
        _assert_capability_vocab(goal)  # , same ADD-path parity
        _nb_problem = _ir_not_by_problem(  # , same ADD-path parity as Phase D.7
            goal.get("not_by"), intended_agent=goal.get("intended_agent"),
            active_agents=_valid_intended_agents())
        if _nb_problem:
            raise ValueError(_nb_problem)
        # Structured-field shape check, same ADD-path parity (). The
        # single-goal add (_add_goal_once) and the CLI validate_aspiration refuse
        # a string for a list/object field; this bulk path was left out, so a
        # goal born inside a new aspiration could still store
        # blocked_by=" waiting on X" verbatim (RSI desk, 2026-12-13).
        # Here and not in _validate_goal, which also validates update candidates
        # and would wedge status changes on goals already stored that way.
        from _goal_fields import GOAL_STRUCTURED_FIELDS as _structured_fields, \
            GOAL_TEXT_FIELDS as _text_fields, \
            malformed_structured_error as _structured_shape_error, \
            non_text_error as _non_text_error
        for _sf in sorted(_structured_fields | _text_fields):
            if _sf in goal:
                _sf_err = (_structured_shape_error(_sf, goal[_sf])
                           or _non_text_error(_sf, goal[_sf]))
                if _sf_err:
                    raise ValueError(_sf_err)


# ---------------------------------------------------------------------------
# POST /v1/aspirations/add — add a full aspiration record
# ---------------------------------------------------------------------------

def add(ctx) -> "Response":  # type: ignore[name-defined]
    """Create a new aspiration (with embedded goals).

    Steps:
      1. Parse body JSON (the aspiration dict)
      2. Apply defaults (archived, status, goals, blocked_since)
      3. Validate aspiration + embedded goals
      3.5 Run the aspiration-supply gate (aspiration-level; fires only for
          self-generated origins / successor-shaped motivations — g-357-82)
      4. Run origin-signal gate per goal (batch)
      5. Apply goal-source auto-derive per goal
      6. Run goal-duplication gate per goal
      7. Lock: mint asp/goal ids if omitted (g-328-29) + archive-check +
         dup-check + recompute_progress + write

    Query params:
      source  — "world" (default) or "agent"

    Override headers:
      X-Mind-Override-Signal       — origin-signal gate bypass (per-gate)
      X-Mind-Override-Duplication  — goal-duplication gate bypass (per-gate)
      X-Mind-Override-Supply       — aspiration-supply gate bypass (per-gate)
      X-Mind-Override-All          — bulk bypass (fans into any unset
                                       per-gate slot; per-gate ALWAYS wins;
                                       audited to world/override-bypass-ledger.jsonl)
    """
    from ..server import Response

    source = (ctx.query.get("source") or "world").lower()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", "source must be world or agent")

    try:
        asp = _parse_body_json(ctx.body)
    except (ValueError, json.JSONDecodeError) as e:
        return Response.error(400, "invalid_body", f"body must be JSON aspiration object: {e}")
    if not isinstance(asp, dict):
        return Response.error(400, "invalid_body", "body must be a JSON object")

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    live_path, base_dir = _resolve_paths(ctx, source)
    agent = _agent_name(ctx)

    # goals is iterated below BEFORE validation, so a null, a non-list or a
    # non-object goal raised TypeError there and answered 500 internal_error
    # (measured 2026-11-27 with "goals": null). Refuse it as validation would.
    goals_in = asp.get("goals", [])
    if not isinstance(goals_in, list) or not all(isinstance(g, dict) for g in goals_in):
        return Response.error(400, "validation_failed",
                              "goals must be a list of goal objects")

    # --- : server-side ID allocation ---------------------------------
    # The id field is OPTIONAL. When absent (or "auto"/""), the daemon mints
    # the next asp-NNN INSIDE the write lock below — max+1 across live ∪
    # archive of the target queue. Client-side minting (SKILL-layer max+1
    # computed outside any lock) was the asp-334/asp-335 double-mint race.
    # Explicit ids remain supported (transplant/migration callers).
    auto_id = str(asp.get("id") or "").strip().lower() in ("", "auto")
    if auto_id:
        asp.pop("id", None)
        conflicted = [g.get("id") for g in asp.get("goals", []) if g.get("id")]
        if conflicted:
            return Response.error(
                400, "auto_id_goal_conflict",
                "aspiration id omitted (auto allocation) but embedded goals "
                f"carry ids ({', '.join(map(str, conflicted))}) — the caller "
                "cannot know the asp number yet. Omit goal ids too; they are "
                "minted server-side as g-NNN-01.. in array order.")

    # --- Defaults (outside lock — no file-state dependency) ---
    asp.setdefault("archived", False)
    # status and goals (2026-11-27): the documented schema (aspirations-add.sh
    # --schema) gives status as "active (default)" and says goals are usually
    # added separately via aspirations-add-goal.sh, but _validate_aspiration
    # requires both keys, so a body written to that schema came back 400
    # validation_failed "Missing required fields" (the workaround rb-4391
    # recorded). Default them here, as archived already is. Only an ABSENT key
    # is defaulted: an explicit value is kept and still validated. An existing
    # id is refused below (duplicate_id), so the empty default can never stand
    # in for a live record's goals.
    asp.setdefault("status", "active")
    asp.setdefault("goals", [])
    # initial_goal_count: non-recurring goal count at creation, stamped
    # once. Idempotent (never overwritten on a re-add) so fan_out_ratio
    # in _recompute_progress can express growth from the seed. Non-recurring
    # to stay consistent with progress.total_goals.
    if "initial_goal_count" not in asp:
        asp["initial_goal_count"] = sum(
            1 for g in asp.get("goals", []) if not g.get("recurring")
        )
    now_ts = datetime.now().isoformat(timespec="seconds")
    # Aspiration-level created_at / created_by_agent (): the record
    # had no creation stamp at all, so nothing could count "self-generated
    # aspirations filed today" — the supply gate's daily cap keys on both.
    # setdefault: a transplant/migration caller's own values are preserved.
    asp.setdefault("created_at", now_ts)
    if agent:
        asp.setdefault("created_by_agent", agent)
    for g in asp.get("goals", []):
        if g.get("blocked_by") and not g.get("blocked_since"):
            g["blocked_since"] = now_ts
        # created_at / alloc_nonce / filed_by_agent parity with add_goal
        # (). This loop stamped ONLY blocked_since, so every goal
        # embedded in an aspiration at CREATION time was born without the
        # three fields the single-goal path stamps — while any goal added to
        # the same aspiration later, via add_goal, got all three.
        #
        # MEASURED, and the id ordering is the proof: the unstamped goals are
        # always the LOWEST-numbered ones in their aspiration. asp-369's
        # /04/08/09 lack all three;  onward carry all three.
        # asp-326 is the same shape at 126 goals — only  is bare.
        #
        # THIS IS NOT A USER-DIRECTIVE DEFECT, which is how it was originally
        # framed. goal_source correlated (13 of the first 14 found were
        # goal_source=user) only because user-supplied plans arrive as a whole
        # aspiration while agent work appends goals one at a time.  is
        # goal_source=agent-self and unstamped;  is goal_source=user
        # and stamped. The discriminating fact is the WRITE PATH, not the
        # source — which also settles the "is there a second producer?"
        # question: there is one producer, and this is it.
        #
        # WHY created_at MATTERS MOST: it is the age input to
        # apply_starvation_boost, which fail-opens to NO boost on a missing
        # timestamp, so these goals can never be starvation-rescued. Confirmed
        # on a live victim —  sat 1,878h (78 days) at the tail of a
        # working agent's queue, ~2.4x older than anything else it held. A
        # second consumer is user-facing: user-blocker-escalation-check renders
        # an ageless goal into the user's blocked-goals digest with age
        # "unknown".
        #
        # setdefault, matching add_goal exactly: an explicit caller value is
        # preserved (a plan may legitimately carry its own created_at), and
        # this is a no-op for every goal that already has one.
        g.setdefault("created_at", now_ts)
        g.setdefault("alloc_nonce", uuid.uuid4().hex)
        if agent:
            g.setdefault("filed_by_agent", agent)
        _stamp_handoff(g, agent, g["created_at"])  # parity with add_goal

    # --- Validate ---
    try:
        _validate_aspiration(asp, auto_id=auto_id)
    except ValueError as e:
        return Response.error(400, "validation_failed", str(e))

    # --- Gates (outside lock — slow I/O) ---
    warnings: List[str] = []

    # user_leg_scope advisory per goal
    for g in asp.get("goals", []):
        uls_result = _user_leg_scope_eval(
            goal_id=g.get("id") or "<unassigned>",
            participants=g.get("participants"),
            user_leg_scope=g.get("user_leg_scope"),
        )
        if uls_result["warned"]:
            warnings.append(uls_result["message"])

    # Bulk override fan-out (mirrors _override_helpers.apply_override_all).
    # Per-gate headers ALWAYS win — X-Mind-Override-All only fills slots
    # the caller did not explicitly set. Track which slots received the
    # bulk so audit_bulk_override below can record the blast radius.
    bulk_override = _header_override(ctx, "X-Mind-Override-All")
    raw_override_deadline = _header_override(ctx, "X-Mind-Override-Deadline")
    raw_override_signal = _header_override(ctx, "X-Mind-Override-Signal")
    raw_override_dup = _header_override(ctx, "X-Mind-Override-Duplication")
    raw_override_off = _header_override(ctx, "X-Mind-Override-Offload")
    raw_override_supply = _header_override(ctx, "X-Mind-Override-Supply")
    raw_override_title = _header_override(ctx, "X-Mind-Override-Title")
    bulk_slots_filled: List[str] = []
    if bulk_override:
        if raw_override_signal is None:
            bulk_slots_filled.append("override_signal")
        if raw_override_dup is None:
            bulk_slots_filled.append("override_duplication")
        if raw_override_off is None:
            bulk_slots_filled.append("override_offload")
        if raw_override_supply is None:
            bulk_slots_filled.append("override_supply")
        if raw_override_title is None:
            bulk_slots_filled.append("override_title")
    override_signal = raw_override_signal or bulk_override
    override_dup = raw_override_dup or bulk_override
    override_off = raw_override_off or bulk_override
    override_supply = raw_override_supply or bulk_override

    # Aspiration-supply gate ( / ) — aspiration-level, BEFORE
    # the per-goal gates. Fires only for self-generated origins (idle path,
    # blocker synthesis, replacement generation) or a successor-shaped
    # motivation; user-directed records return gated=False and pass. The
    # existing set is live ∪ archive of the TARGET queue, read outside the
    # lock (the in-lock re-read below is authoritative for id minting; the
    # gate needs the archive only for overlap and the daily cap, where a
    # concurrent add can at worst let one extra record through).
    supply_result = _aspiration_supply_eval(
        asp,
        existing=(_read_jsonl(live_path)
                  + _read_jsonl(live_path.parent / "aspirations-archive.jsonl")),
        tree_keys=_supply_tree_keys(ctx.paths.world),
        override_supply=override_supply,
        agent_name=ctx.paths.agent_name or "",
        world_dir=ctx.paths.world,
        project_root=ctx.paths.project_root,
        meta_dir=ctx.paths.meta,
        agent_dir=(ctx.paths.agent if getattr(ctx.paths, "agent", None) else None),
        config=_load_idle_supply_config(ctx.paths.project_root),
    )
    if supply_result.get("would_block"):
        return Response.json({
            "error": "aspiration_supply_blocked",
            "gate": "aspiration-supply-gate",
            "gate_output": supply_result,
        }, status=400)
    if supply_result.get("override_applied"):
        warnings.append(
            "aspiration-supply-gate: refusal overridden "
            f"({supply_result['override_applied']}) — failures: "
            + ", ".join(f["check"] for f in supply_result.get("failures", []))
        )

    # Aspiration plan check () — a project (scope project/initiative) filed
    # without a plan is flagged at the write. Report-only until plan_check.enforce is
    # true: the warning and the telemetry row say what the check WOULD block on; the
    # record is written anyway. Records with no scope are never checked (the daemon
    # reads a missing scope as project — the check must not inherit that reading).
    try:
        from _risk_lines import risk_list as _plan_risk_list
        from _fileops import locked_append_jsonl as _plan_locked_append
        plan_cfg = _load_plan_check_config(ctx.paths.project_root)
        scope = str(asp.get("scope") or "").strip().lower()
        if scope and scope in {str(s).lower() for s in plan_cfg.get("scopes", [])}:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            active_lines, in_trouble = _plan_risk_list(ctx.paths.world, now)
            plan_result = _aspiration_plan_eval(
                asp,
                active_lines=active_lines,
                in_trouble=in_trouble,
                config=plan_cfg,
            )
            if plan_result.get("gated") and plan_result.get("would_block"):
                checks = [f["check"] for f in plan_result.get("failures", [])]
                warnings.append(
                    "aspiration-plan-check: a %s is filed with a plan, and this record "
                    "has none — %s" % (scope, ", ".join(checks))
                )
                try:
                    tele_path = ctx.paths.world / "telemetry" / (
                        "plan-check-blocked-%s.jsonl" % now.strftime("%Y-%m-%d"))
                    _plan_locked_append(str(tele_path), {
                        "ts": now.isoformat(timespec="seconds"),
                        "goal_id": None,  # the id is minted further down; the row is
                        # about the filing, not the record
                        "asp_id": asp.get("id"),
                        "scope": scope,
                        "source": source,
                        "checks": checks,
                        "enforce": bool(plan_cfg.get("enforce", False)),
                    })
                except Exception as exc:  # telemetry is a report, never a write failure
                    warnings.append(
                        "aspiration-plan-check: telemetry row failed (%s: %s)"
                        % (type(exc).__name__, exc)
                    )
                if plan_cfg.get("enforce", False):
                    return Response.json({
                        "error": "aspiration_plan_blocked",
                        "gate": "aspiration-plan-check",
                        "gate_output": plan_result,
                    }, status=400)
    except Exception as exc:  # the check must never break the write
        warnings.append(
            "aspiration-plan-check: check did not run (%s: %s)" % (type(exc).__name__, exc)
        )

    # Origin-signal gate per goal (batch — any block rejects the whole asp)
    for g in asp.get("goals", []):
        sig_payload = {
            "title": g.get("title", ""),
            "description": g.get("description", ""),
            "origin_signal": g.get("origin_signal"),
            "source": source,
        }
        sig_result = _origin_signal_eval(
            sig_payload,
            override_signal=override_signal,
            agent_name=ctx.paths.agent_name,
            world_dir=ctx.paths.world,
        )
        if sig_result.get("would_block"):
            return Response.json({
                "error": "origin_signal_blocked",
                "gate": "origin-signal-gate",
                "blocked_goal": g.get("id"),
                "gate_output": sig_result,
            }, status=400)
        if sig_result.get("auto_derived") and sig_result.get("origin_signal"):
            g["origin_signal"] = sig_result["origin_signal"]

    # P7 owner_ask_provenance per goal, BEFORE intake routing reads it.
    _session_mode = _request_session_mode(ctx)
    _cite_check = _owner_cite_check(ctx, source, asp.get("id"))
    _user_ctx = _owner_user_context(ctx, source)
    for g in asp.get("goals", []):
        _apply_owner_provenance(g, _session_mode, cite_check=_cite_check,
                                user_context=_user_ctx)

    # Intake routing per goal (; goal-intake-management.md §3) —
    # AFTER the origin-signal gate, exactly as in _run_add_goal_pipeline.
    intake_cfg = _intake_route_config(ctx.paths.project_root, ctx.paths.world)
    for g in asp.get("goals", []):
        _intake_route_apply(g, config=intake_cfg, source=source,
                            agent_name=ctx.paths.agent_name)

    # Goal-source auto-derive (AFTER origin-signal gate — order matters)
    for g in asp.get("goals", []):
        _apply_goal_source_default(g)

    # Goal-duplication gate per goal (any block rejects the whole asp)
    # override_dup was set above with bulk-fan-out (per-gate wins over bulk).
    for g in asp.get("goals", []):
        dup_result = _goal_duplication_eval(
            g,
            override_duplication=override_dup,
            agent_name=ctx.paths.agent_name,
            world_dir=ctx.paths.world,
            project_root=ctx.paths.project_root,
        )
        if dup_result.get("would_block"):
            return Response.json({
                "error": "goal_duplication_blocked",
                "gate": "goal-duplication-gate",
                "blocked_goal": g.get("id"),
                "gate_output": dup_result,
            }, status=400)

    # Operator-offload gate per goal (any block rejects the whole asp) —
    # Layer-B backstop for gh-005: recurring goals must carry an
    # offload_decision. Pure no-op for non-recurring goals (the common case).
    # override_off was set above with bulk-fan-out (per-gate wins over bulk).
    for g in asp.get("goals", []):
        off_result = _operator_offload_eval(
            g,
            override_offload=override_off,
            meta_dir=ctx.paths.meta,
            agent_name=ctx.paths.agent_name,
            world_dir=ctx.paths.world,
        )
        if off_result.get("would_block"):
            return Response.json({
                "error": "operator_offload_blocked",
                "gate": "operator-offload-gate",
                "blocked_goal": g.get("id"),
                "gate_output": off_result,
            }, status=400)

    # Deadline-date gate per goal (any block rejects the whole asp) —
    # . See the twin call in _run_add_goal_gates for rationale.
    override_deadline = raw_override_deadline or bulk_override
    for g in asp.get("goals", []):
        dl_result = _deadline_date_eval(
            g,
            override_deadline=override_deadline,
            agent_name=ctx.paths.agent_name,
            world_dir=ctx.paths.world,
        )
        if dl_result.get("would_block"):
            return Response.json({
                "error": "deadline_date_blocked",
                "gate": "deadline-date-gate",
                "blocked_goal": g.get("id"),
                "gate_output": dl_result,
            }, status=400)

    # Goal-title standard per goal (owner directive 2026-12-10) — LAST, after
    # every per-goal blocker (guard-4238), as in _run_add_goal_pipeline. Each seed
    # goal is compared with the store's open goals AND the seeds before it (rule
    # 6). Warn-only until core/config/goal-titles.yaml lists a rule in
    # refuse_rules; a refusal then rejects the whole aspiration, like the other
    # per-goal blockers, unless X-Mind-Override-Title (or the bulk) says why.
    override_title = raw_override_title or bulk_override
    seed_titles: List[str] = []
    for g in asp.get("goals", []):
        gt_result = _goal_title_check(
            ctx, g.get("title"), source=source, site="add-aspiration",
            goal_id=g.get("id"), origin_signal=g.get("origin_signal"),
            override=override_title, extra_siblings=tuple(seed_titles))
        if gt_result.get("refuse"):
            return _goal_title_refusal(gt_result, blocked_goal=g.get("id"))
        if gt_result.get("message"):
            warnings.append(gt_result["message"])
        if isinstance(g.get("title"), str):
            seed_titles.append(g["title"])

    # --- Lock: archive-check + dup-check + recompute + write ---
    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)

            # Archive check — refuse reused archived IDs.
            archive_path = live_path.parent / "aspirations-archive.jsonl"
            archived = _read_jsonl(archive_path)

            #  in-lock mint: max+1 across live ∪ archive, BOTH read
            # under THIS lock — two concurrent auto adds serialize here and
            # get distinct sequential ids. \d{3,} so a future 4-digit id
            # still counts toward max (the minted format grows past 999
            # naturally via :03d). Embedded goal ids are minted g-NNN-01..
            # in array order (their absence was enforced pre-lock).
            if auto_id:
                # max+1 across live ∪ archive of THIS store AND every sibling store
                # ( lineage): the world file and each agent file allocate
                # from one id space, because goal ids (g-NNN-NN), claims, scores
                # and the selector all key on the number alone. Two allocators
                # scanning only their own file minted the same asp-002 twice on
                # coach (world "Operating Rhythm" vs agent-level "Build Fantasy
                # Football Data Infrastructure", 2026-08-28) and the selector
                # aggregated both. Sibling stores are read outside their own lock:
                # a concurrent add there can at worst hand out the same number
                # once, which the archive/live checks below still refuse.
                max_n = 0
                for rec in items:
                    m = re.match(r"^asp-(\d{3,})$", str(rec.get("id") or ""))
                    if m:
                        max_n = max(max_n, int(m.group(1)))
                for rec in archived:
                    m = re.match(r"^asp-(\d{3,})$", str(rec.get("id") or ""))
                    if m:
                        max_n = max(max_n, int(m.group(1)))
                for sibling in _sibling_aspiration_stores(ctx, source):
                    for rec in _read_jsonl(sibling):
                        m = re.match(r"^asp-(\d{3,})$", str(rec.get("id") or ""))
                        if m:
                            max_n = max(max_n, int(m.group(1)))
                asp["id"] = f"asp-{max_n + 1:03d}"
                asp_num = asp["id"][len("asp-"):]
                for seq, g in enumerate(asp.get("goals", []), start=1):
                    g["id"] = f"g-{asp_num}-{seq:02d}"

            if any(a.get("id") == asp["id"] for a in archived):
                return Response.error(
                    400, "archived_id_reuse",
                    f"{asp['id']} already exists in archive — pick a higher ID")

            # Duplicate check — refuse IDs already in the live file.
            if _find_aspiration(items, asp["id"]) is not None:
                return Response.error(
                    400, "duplicate_id",
                    f"Aspiration {asp['id']} already exists in {source}")

            # Explicit-id sibling check ( Part B, guard-815 tail):
            # the auto-mint path above scans sibling stores because "the world
            # file and each agent file allocate from one id space" — but an
            # EXPLICIT id (transplant/migration caller) bypassed that scan and
            # could land in one queue while a sibling already holds the number
            # (the 2026-08-28 asp-002 double-mint shape). Uniqueness-check any
            # caller-supplied id at the write path before honoring it, against
            # every store that shares the id space.
            for sibling in _sibling_aspiration_stores(ctx, source):
                for rec in _read_jsonl(sibling):
                    if str(rec.get("id") or "") == asp["id"]:
                        return Response.error(
                            400, "duplicate_id",
                            f"Aspiration {asp['id']} already exists in sibling "
                            f"store {sibling} — the id space is shared across "
                            f"world and agent queues (guard-815)")

            _recompute_progress(asp)
            items.append(asp)

            history.snapshot(live_path, base_dir, agent,
                            summary=f"add {asp['id']}")
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=f"add {asp['id']}",
                             lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)

    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # Audit bulk override.
    # Records the blast radius (which gates were silenced) so retrospective
    # review can spot vague justifications suppressing too many checks.
    # Best-effort: helper has internal try/except — never raises.
    if bulk_override and bulk_slots_filled:
        import hashlib as _hashlib
        bulk_token = _hashlib.sha1(
            bulk_override.encode("utf-8", errors="replace")
        ).hexdigest()[:12]
        _audit_bulk_override(
            bulk_token, bulk_override, bulk_slots_filled,
            context={"caller": "aspirations_write.py:add",
                     "asp_id": asp.get("id"),
                     "goals_count": len(asp.get("goals", [])),
                     "source": source},
            world_dir=ctx.paths.world,
            agent_name=ctx.paths.agent_name or None,
            session_id=_request_sid(ctx))

    response_body: Dict[str, Any] = {
        "ok": True,
        "aspiration_id": asp["id"],
        "source": source,
        "aspiration": asp,
    }
    if auto_id:
        # : tell the caller the id was minted server-side — the
        # SKILL layer reads aspiration_id back instead of pre-computing it.
        response_body["id_allocated"] = True
    if warnings:
        response_body["warnings"] = warnings
    return Response.json(response_body)


def recover_recurring(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/recover-recurring?source=<world|agent>

    One-off recovery sweep for corrupted recurring goals.  Three cases, no
    archival:
      Case 1: recurring=true + status=completed → reset to pending
      Case 2: shape-recurring corrupted (recurring=false + status=completed
              + interval_hours + lastAchievedAt) → reset to pending
      Case 3: recurring goal pointing to an archived hypothesis → retire
              (recurring=false, status=completed, outcome_note)
    Skips terminal aspirations (completed/retired).
    """
    from ..server import Response

    source = (ctx.query.get("source") or "world").strip()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source",
                              "source must be world or agent")

    agent = _agent_name(ctx)
    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard
    live_path, base_dir = _resolve_paths(ctx, source)

    # --- Pipeline reads (Case 3): outside lock, read-only, fail-open ---
    world_dir = ctx.paths.world
    archived_hypothesis_ids: set = set()
    for pname in ("pipeline.jsonl", "pipeline-archive.jsonl"):
        ppath = world_dir / pname
        if not ppath.exists():
            continue
        try:
            for h in _read_jsonl(ppath):
                if h.get("stage") == "archived" and h.get("id"):
                    archived_hypothesis_ids.add(h["id"])
        except Exception:
            pass  # fail-open: missing/corrupt pipeline disables Case 3

    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            recovered_goals: List[Dict[str, Any]] = []
            changed = False
            today_iso = datetime.now().strftime("%Y-%m-%d")

            for a in items:
                if a.get("status") in ("completed", "retired"):
                    continue
                asp_touched = False

                # Case 1: recurring=true + status=completed → reset to pending
                recurring = _find_recurring_goals(a)
                if recurring:
                    for g in recurring:
                        if g.get("status") == "completed":
                            g["status"] = "pending"
                            recovered_goals.append({
                                "asp": a["id"], "goal": g["id"],
                                "pattern": "recurring-completed"})
                            changed = True
                            asp_touched = True

                # Case 2: shape-recurring corrupted → reset to pending
                shape_corrupted = _find_shape_recurring_corrupted(a)
                for g in shape_corrupted:
                    g["status"] = "pending"
                    # A goal that is not recurring leaving completed is a
                    # reopen: stamp it as update_goal does ().
                    g[_reopen_stamp.FIELD] = _reopen_stamp.next_stamp(
                        g, datetime.now().isoformat(timespec="seconds"))
                    recovered_goals.append({
                        "asp": a["id"], "goal": g["id"],
                        "pattern": "shape-recurring"})
                    changed = True
                    asp_touched = True

                # Case 3: recurring goal → archived hypothesis → retire
                if archived_hypothesis_ids:
                    for g in a.get("goals", []):
                        if not g.get("recurring"):
                            continue
                        hyp_id = g.get("hypothesis_id")
                        if not hyp_id or hyp_id not in archived_hypothesis_ids:
                            continue
                        if g.get("status") not in ("pending", "completed"):
                            continue
                        g["recurring"] = False
                        g["status"] = "completed"
                        _stamp_closed_via(ctx, g)  # : a retirement is a close
                        g["completed_date"] = today_iso
                        g["completed_at"] = datetime.now().isoformat(
                            timespec="seconds")
                        g["outcome_note"] = (
                            f"hypothesis {hyp_id} stage=archived (auto-retired "
                            "by recover-recurring Case 3 — g-115-236)")
                        recovered_goals.append({
                            "asp": a["id"], "goal": g["id"],
                            "pattern": "hypothesis-archived",
                            "hypothesis_id": hyp_id})
                        changed = True
                        asp_touched = True

                if asp_touched:
                    _recompute_progress(a)

            if changed:
                history.snapshot(live_path, base_dir, agent,
                                summary="recover-recurring")
                _atomic_write_jsonl(live_path, items)
                changelog.append(base_dir, agent, live_path, "edit",
                                 summary="recover-recurring",
                                 lines_changed=len(items))
                _jsonl_cache().invalidate(live_path)

    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # R2 (BRD 2026-05-14): response shape is server's responsibility.
    # No "ok" wrapper — caller reads recovered + goals directly.
    return Response.json({
        "recovered": len(recovered_goals),
        "goals": recovered_goals,
    })


# NOTE (2026-05-14 cutover): this endpoint is STRICTER than the legacy
# cmd_update. Specifically: (1) dotted field paths are rejected with 400
# (cmd_update accepted full-record stdin JSON with no per-field validation);
# (2) known-enum fields (status, priority, scope, coordination_mode,
# archived) are validated individually against their enums — cmd_update
# deferred to validate_aspiration() which was looser on partial updates;
# (3) body must be a JSON object mapping field->value, not a full aspiration
# record (cmd_update replaced the entire record). Callers may see 400 where
# the CLI would have silently accepted. Safe direction — see BRD section 9 T2.3.
def update_aspiration(ctx) -> "Response":  # type: ignore[name-defined]
    """Update one or more fields on an aspiration record.

    Mirrors aspirations.py::cmd_update_asp_field — lightweight single-field
    (or multi-field via JSON body) update without full aspiration revalidation.
    Used for additive metadata fields like chronic_friction.

    Query params:
        asp_id  — required, asp-NNN format
        source  — "world" (default) or "agent"

    Body: JSON object mapping field→value. Each field is set on the matched
    aspiration. Validation fires for known-enum fields (status, priority,
    scope, coordination_mode, archived).
    """
    from ..server import Response

    asp_id = (ctx.query.get("asp_id") or "").strip()
    source = (ctx.query.get("source") or "world").strip()

    if not asp_id:
        return Response.error(400, "missing_asp_id",
                              "Query parameter 'asp_id' is required")
    if _GOAL_ID_RE.match(asp_id):
        # A GOAL id where an aspiration id belongs is the first step of a measured
        # data-loss chain (coach-w4, 2026-08-29): the refusal read as "wrong format",
        # the caller re-issued the write against the parent aspiration's `goals`
        # field with {goal_id,status} stubs, and 2 full goal records became 15 stubs.
        # Name the right door instead of the wrong format.
        return Response.error(400, "goal_id_not_aspiration",
                              f"{asp_id} is a GOAL id; this endpoint updates an ASPIRATION "
                              f"(asp-NNN). To change one field of a goal use "
                              f"aspirations-update-goal.sh {asp_id} <field> <value>; to close "
                              f"a goal use iteration-close.sh --phase verify --goal {asp_id} "
                              f"--status <completed|blocked|skipped> --source <world|agent>. "
                              f"Never rewrite an aspiration's 'goals' field to change one goal.")
    if not _ASP_ID_RE.match(asp_id):
        return Response.error(400, "invalid_asp_id",
                              f"Invalid asp_id format: {asp_id} (expected asp-NNN)")
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source",
                              f"Invalid source: {source!r}")

    # Parse body
    try:
        body = _parse_body_json(ctx.body)
    except Exception:
        return Response.error(400, "invalid_body", "Body must be a JSON object")

    if not isinstance(body, dict):
        return Response.error(400, "invalid_body", "Body must be a JSON object")
    if not body:
        return Response.error(400, "empty_body", "Body must contain at least one field")

    # Validate known-enum fields
    for field, value in body.items():
        if "." in field:
            return Response.error(400, "dotted_field_rejected",
                                  f"Dotted field paths not supported: {field}")
        if field == "status" and value not in _VALID_ASP_STATUSES:
            return Response.error(400, "invalid_status",
                                  f"Invalid aspiration status: {value!r}. "
                                  f"Valid: {sorted(_VALID_ASP_STATUSES)}")
        if field == "priority" and value not in _VALID_PRIORITIES:
            return Response.error(400, "invalid_priority",
                                  f"Invalid priority: {value!r}. "
                                  f"Valid: {sorted(_VALID_PRIORITIES)}")
        if field == "scope" and value not in _VALID_SCOPES:
            return Response.error(400, "invalid_scope",
                                  f"Invalid scope: {value!r}. "
                                  f"Valid: {sorted(_VALID_SCOPES)}")
        if field == "coordination_mode" and value not in _VALID_COORDINATION_MODES:
            return Response.error(400, "invalid_coordination_mode",
                                  f"Invalid coordination_mode: {value!r}. "
                                  f"Valid: {sorted(_VALID_COORDINATION_MODES)}")
        if field == "archived" and not isinstance(value, bool):
            return Response.error(400, "invalid_archived",
                                  f"'archived' must be a boolean, got {type(value).__name__}")
        if field == "goals":
            problem = _goals_field_problem(value)
            if problem is not None:
                return Response.error(400, "invalid_goals", problem)

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    live_path, base_dir = _resolve_paths(ctx, source)
    agent = _agent_name(ctx)
    proof_warnings: List[str] = []

    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            found = _find_aspiration(items, asp_id)
            if found is None:
                return Response.error(404, "aspiration_not_found",
                                      f"Aspiration {asp_id} not found")

            idx, asp = found

            # Outcome-ledger close gate: a status=completed OR status=retired
            # write through this generic writer is a close path too
            # (gates/outcome_proof.py). Retiring a proving lane is a way out of
            # the lane as much as completing it is (finding
            # alpha-fec-retire-path-bypasses-close-gate, ).
            if body.get("status") in ("completed", "retired") and asp.get("status") not in ("completed", "retired"):
                proof_result = _outcome_proof_close_eval(
                    asp_id, world_dir=ctx.paths.world,
                    override=(_header_override(ctx, _OUTCOME_PROOF_HEADER)
                              or _header_override(ctx, "X-Mind-Override-All")),
                    agent_name=ctx.paths.agent_name or "", meta_dir=ctx.paths.meta,
                    caller="aspirations_write.py:update_aspiration",
                    session_id=_request_sid(ctx),
                    source=source,
                    action="retire" if body.get("status") == "retired" else "complete")
                if proof_result.get("would_block"):
                    return _outcome_unproven_response(proof_result)
                proof_warnings.extend(_outcome_proof_warnings(proof_result))

            routed_new: List[str] = []
            if "goals" in body:
                # A wholesale 'goals' write may add, reorder or edit goals; it may
                # never LOSE one. Removal has its own doors (skip / archive / the
                # decompose + supersede paths), each of which records why.
                have = [g.get("id") for g in (asp.get("goals") or [])
                        if isinstance(g, dict) and g.get("id")]
                keep = {g["id"] for g in body["goals"]}
                lost = [gid for gid in have if gid not in keep]
                if lost:
                    return Response.error(
                        400, "goals_removed",
                        f"A 'goals' rewrite of {asp_id} would drop {len(lost)} existing "
                        f"goal(s): {', '.join(lost)}. A rewrite may add, reorder or edit "
                        f"goals but never remove one — to retire a goal close it "
                        f"(iteration-close.sh --phase verify --goal <id> --status skipped) "
                        f"or archive it; to change one goal use aspirations-update-goal.sh.")
                # A goal whose id is on NO aspiration in this queue was filed
                # through the rewrite instead of aspirations-add-goal.sh, so it
                # skipped the add-goal gates: route it as add-goal would. A goal
                # already on some aspiration is an edit or a move and keeps the
                # status it has.
                on_queue = {g.get("id") for a in items
                            for g in (a.get("goals") or [])
                            if isinstance(g, dict) and g.get("id")}
                # P7: before routing, so a new goal is stamped by _route_new_goal and
                # an edited one keeps its stored stamp (both twins, one helper).
                owner_refusal = _guard_goals_rewrite(
                    [g for a in items for g in (a.get("goals") or [])],
                    body["goals"], _request_session_mode(ctx))
                if owner_refusal:
                    return Response.error(400, "owner_ask_field_refused", owner_refusal)
                # A string in a list/object goal field: refused here as add-goal
                # and update-goal refuse it (RSI desk 2026-12-17, finding 3).
                shape_refusal = _goals_rewrite_structured_error(
                    [g for a in items for g in (a.get("goals") or [])], body["goals"])
                if shape_refusal:
                    return Response.error(400, "malformed_structured_value", shape_refusal)
                for g in body["goals"]:
                    if g.get("id") not in on_queue:
                        _route_new_goal(ctx, g, source)
                        routed_new.append(g.get("id"))

            # Apply each field
            for field, value in body.items():
                asp[field] = value

            items[idx] = asp

            summary = (f"update-aspiration {asp_id} "
                       f"{','.join(body.keys())}")
            history.snapshot(live_path, base_dir, agent, summary=summary)
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=summary, lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)

    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    resp: Dict[str, Any] = {"ok": True, "aspiration": asp}
    _warnings: List[str] = list(proof_warnings)
    if routed_new:
        _warnings.append(
            f"update-aspiration: {len(routed_new)} new goal(s) ({', '.join(routed_new)}) "
            f"arrived through a whole-aspiration rewrite; they were routed by the intake "
            f"gate but skipped the origin-signal and duplication gates. File new goals "
            f"with aspirations-add-goal.sh, the gated single-goal writer.")
    if _warnings:
        resp["warnings"] = _warnings
    return Response.json(resp)


# ---------------------------------------------------------------------------
# Bulk maintenance + evolution log (Batch 4)
# ---------------------------------------------------------------------------

# Mirror of aspirations.py::DATE_RE, used by evolution-append's
# validate_evolution_event replica.
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def recompute_all_progress(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/recompute-all-progress?source=world|agent

    Mirrors aspirations.py cmd_recompute_all_progress: recompute progress for
    EVERY aspiration in the source's aspirations.jsonl, then full-rewrite the
    file. recompute_progress excludes recurring goals from completion counts;
    _recompute_progress is the mirror used here. The
    full rewrite is byte-identical to write_jsonl -> locked_write_jsonl
    (`json.dumps(item, ensure_ascii=True) + "\\n"`).
    """
    from ..server import Response

    source = (ctx.query.get("source") or "world").lower()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", "source must be world or agent")

    # FW-2: agent-scoped writes MUST carry an explicit X-Mind-Agent header —
    # never silently fall back to the alphabetically-first agent's queue.
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard

    live_path, base_dir = _resolve_paths(ctx, source)
    agent = _agent_name(ctx)

    if not live_path.exists():
        return Response.error(404, "file_not_found",
                              f"{source} aspirations.jsonl not found at {live_path}")

    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            for asp in items:
                _recompute_progress(asp)
            history.snapshot(live_path, base_dir, agent,
                             summary="recompute-all-progress")
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary="recompute-all-progress",
                             lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    return Response.json({"ok": True, "source": source,
                          "aspirations_recomputed": len(items)})


def evolution_append(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/evolution-append   body: JSON evolution event.

    Mirrors aspirations.py cmd_evolution_append: validate {date,event,details},
    then single-line append to META_DIR/evolution-log.jsonl. The append is
    byte-identical to _fileops.locked_append_jsonl (validate -> history snapshot
    -> append-only `json.dumps(evt, ensure_ascii=True) + "\\n"` -> changelog).
    base_dir = ctx.paths.meta (evolution-log.jsonl
    lives under META_DIR).
    """
    from ..server import Response
    from _fileops import _validate_no_surrogates

    try:
        evt = _parse_body_json(ctx.body)
    except (ValueError, json.JSONDecodeError) as e:
        return Response.error(400, "invalid_body", f"body must be JSON event: {e}")
    if not isinstance(evt, dict):
        return Response.error(400, "invalid_body", "body must be a JSON object")

    # validate_evolution_event (aspirations.py) — required fields + date.
    missing = {"date", "event", "details"} - set(evt.keys())
    if missing:
        return Response.error(400, "validation_failed",
                              f"Missing required evolution event fields: {missing}")
    if not _DATE_RE.match(str(evt["date"])):
        return Response.error(400, "validation_failed",
                              f"Invalid date format: {evt['date']} (expected YYYY-MM-DD)")

    log_path = ctx.paths.meta / "evolution-log.jsonl"
    base_dir = ctx.paths.meta
    agent = _agent_name(ctx)

    try:
        _validate_no_surrogates(evt, log_path)
        assert_not_cruft(log_path.parent, "mkdir (evolution-append)")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with file_locks.locked(log_path):
            # The log is on the shared storage too, and an append never reads it, so nothing else
            # here fetches a newer copy (). Before the snapshot, which copies it. Fail-open.
            from storage_backend import ensure_local_before_append
            stale_base = ensure_local_before_append(log_path)
            history.snapshot(log_path, base_dir, agent, summary="evolution-append")
            with log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(evt, ensure_ascii=True) + "\n")
            changelog.append(base_dir, agent, log_path, "edit",
                             summary="evolution-append", lines_changed=1)
            _jsonl_cache().invalidate(log_path)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    body = {"ok": True, "event": evt}
    if stale_base is not None:
        body["stale_base"] = stale_base
    return Response.json(body)


# ---------------------------------------------------------------------------
# POST /v1/aspirations/update-goal-fields  ()
# ---------------------------------------------------------------------------
#
# Several flat fields of ONE goal in ONE locked rewrite of the store. The
# recurring-close counter block wrote its seven fields as up to eight separate
# `aspirations.py update-goal` calls, and on a whole-object-PUT store each call
# is a full-object PUT of aspirations.jsonl (: 23-97 such rewrites a
# day on a ~34 MB object; one close made eight to one goal in 37 s).
#
# NARROW ON PURPOSE. update_goal runs a per-field gate and cascade pipeline;
# this route applies its fields BENEATH all of it, and a bulk write is blind to
# the refusals the per-field path would have produced (rb-7387). So it admits
# only fields that carry neither a gate nor a cascade and refuses every other
# name by name. Widening the allowlist means proving the new field carries none.
_BATCH_INT_FIELDS = frozenset({
    "consecutive_routine", "consecutive_deep", "substantive_runs", "substantive_hits"})
_BATCH_STR_FIELDS = frozenset({
    "last_outcome_origin", "last_substantive_at",
    # The deliverable-verify verdict recurring-close.sh stamps on every close
    # (). A plain string stamp: no gate and no cascade branch of
    # update_goal names it, and it carries no dependent field. Registered in
    # _goal_fields.GOAL_KNOWN_FIELDS alongside the writer.
    "last_deliverable_verdict",
    # The stamps iteration-close.sh writes after the status commit, one update-goal
    # call (one whole-store rewrite) each today (). Admitted because no
    # gate or cascade branch of update_goal names them; the AST tripwire in
    # test_update_goal_fields.py fails the day one does.
    "outcome_class", "key_finding", "completed_by_role", "completed_by_harness",
    "commit_sha"})
# verify_verdict is the close's one structured stamp: a JSON object, replaced whole, or
# null to clear it (). A recurring goal reuses its id every occurrence, so a
# close that harvests no verdict must be able to drop the previous occurrence's; null,
# never key removal, as for pull_signal below.
_BATCH_DICT_FIELDS = frozenset({"verify_verdict"})
# pull_signal is CLEAR-ONLY here: its producer sets it through update_goal, and a
# close only nulls it (null, never key removal -- ).
_BATCH_CLEAR_ONLY_FIELDS = frozenset({"pull_signal"})
_BATCH_ALLOWED_FIELDS = (_BATCH_INT_FIELDS | _BATCH_STR_FIELDS | _BATCH_DICT_FIELDS
                         | _BATCH_CLEAR_ONLY_FIELDS)
# The fields whose VALUES the changelog row carries, not just their names. A
# recurring close's call is readable from them (consecutive_routine is 0 after a
# deep close and at least 1 after a routine one) and its origin is
# last_outcome_origin, so a reader can count closes by call and origin from the
# changelog alone, without the goal store, which keeps only the latest close.
# Short values only: key_finding and verify_verdict stay names.
_CHANGELOG_VALUE_FIELDS = ("consecutive_routine", "consecutive_deep",
                           "last_outcome_origin", "outcome_class",
                           "last_deliverable_verdict")


def _batch_changelog_summary(goal_id: str, fields: Dict[str, Any]) -> str:
    """The changelog/history summary of one update-goal-fields write: the field
    names as before, then `[name=value ...]` for the label fields it wrote."""
    summary = f"update-goal-fields {goal_id} {','.join(fields)}"
    labels = [f"{n}={str(fields[n])[:24]}" for n in _CHANGELOG_VALUE_FIELDS if n in fields]
    return f"{summary} [{' '.join(labels)}]" if labels else summary


def _batch_field_problem(name: str, value: Any) -> Optional[str]:
    """Why `name=value` may not go through update-goal-fields, or None."""
    if name not in _BATCH_ALLOWED_FIELDS:
        return (f"{name!r} is not writable through update-goal-fields "
                f"(allowed: {', '.join(sorted(_BATCH_ALLOWED_FIELDS))}); "
                f"use update-goal for any other field")
    if name in _BATCH_INT_FIELDS:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return f"{name!r} must be a non-negative integer, got {value!r}"
    elif name in _BATCH_STR_FIELDS:
        if not isinstance(value, str) or not value:
            return f"{name!r} must be a non-empty string, got {value!r}"
    elif name in _BATCH_DICT_FIELDS:
        if value is not None and (not isinstance(value, dict) or not value):
            return f"{name!r} must be a non-empty JSON object or null (clear), got {value!r}"
    elif value is not None:
        return f"{name!r} can only be cleared (null) here, got {value!r}"
    return None


def _normalize_terminal_goals_cli_parity(items: List[Dict[str, Any]]) -> None:
    """aspirations.py `_normalize_terminal_goals_in`, over the whole store.

    The counter writes this route replaces went through the CLI writer, which
    runs that normalizer at every disk write; it is what backfills completed_at
    and clears stale defer state as a side effect of those writes (g-115-10145).
    A batch write must keep running it, so this is the CLI's semantics and NOT
    `_normalize_terminal_goals_in` above: that twin nulls blocked_by, which the
    CLI preserves as dependency lineage, and stamps completed_at only when the
    key is missing, not when it is null. Parity is pinned against the CLI
    function itself in test_update_goal_fields.py.
    """
    for asp in items:
        for g in asp.get("goals", []) or []:
            if g.get("status") not in _TERMINAL_GOAL_STATUSES:
                continue
            for key in ("defer_reason", "defer_reason_set_at"):
                if g.get(key) is not None:
                    g[key] = None
            for key in ("deferred_until", "blocker_ref", "blocked_since",
                        "defer_first_set_at"):
                if key in g:
                    g[key] = None
            if g.get("completed_at") is None:
                cd = g.get("completed_date")
                if isinstance(cd, str) and cd:
                    g["completed_at"] = cd if "T" in cd else f"{cd}T00:00:00"
                else:
                    g["completed_at"] = datetime.now().isoformat(timespec="seconds")


def update_goal_fields(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/aspirations/update-goal-fields?id=<goal>[&source=world|agent]
    body {"fields": {"<name>": <value>, ...}}

    Applies every field in ONE locked rewrite (one history snapshot, one store
    write, one changelog row), then reads each one back from the authoritative
    store. A refusal (bad name, bad value, unknown goal) writes nothing and
    lists every field in `unwritten`. A field the read-back does not find as
    written fails the call with 500 `update_not_persisted` and names exactly
    those fields in `unwritten`; it never answers 200 over a field it could not
    confirm (the partial-apply-while-printing-success shape, ZDS guard-920).
    """
    from ..server import Response

    goal_id = (ctx.query.get("id") or "").strip()
    if not goal_id:
        return Response.error(400, "missing_param", "query parameter 'id' required")
    if not _GOAL_ID_RE.match(goal_id):
        return Response.error(400, "invalid_goal_id",
                              f"expected g-NNN-NN[N[N[N]]], got {goal_id!r}")
    source = (ctx.query.get("source") or "world").lower()
    if source not in ("world", "agent"):
        return Response.error(400, "invalid_source", "source must be world or agent")
    agent_guard = _require_explicit_agent(ctx, source)
    if agent_guard is not None:
        return agent_guard
    try:
        body = _parse_body_json(ctx.body)
    except (ValueError, json.JSONDecodeError) as e:
        return Response.error(400, "invalid_body", f"body must be JSON: {e}")
    fields = body.get("fields") if isinstance(body, dict) else None
    if not isinstance(fields, dict) or not fields:
        return Response.error(
            400, "invalid_body",
            "body must be a JSON object with a non-empty 'fields' object")
    problems = [p for p in (_batch_field_problem(n, v) for n, v in fields.items()) if p]
    if problems:
        return Response.json({"error": "invalid_fields", "detail": "; ".join(problems),
                              "unwritten": list(fields)}, status=400)

    live_path, base_dir = _resolve_paths(ctx, source)
    agent = _agent_name(ctx)
    try:
        with file_locks.locked(live_path):
            items = _read_jsonl(live_path)
            found = _find_goal(items, goal_id)
            if found is None:
                return Response.json({
                    "error": "goal_not_found",
                    "detail": f"goal {goal_id} not found in the {source} queue",
                    "unwritten": list(fields)}, status=404)
            asp_idx, goal_idx, asp = found
            goal = asp["goals"][goal_idx]
            for name, value in fields.items():
                goal[name] = value
            goal["last_modified"] = datetime.now().isoformat(timespec="seconds")
            _recompute_progress(asp)
            _normalize_terminal_goals_cli_parity(items)
            summary = _batch_changelog_summary(goal_id, fields)
            history.snapshot(live_path, base_dir, agent, summary=summary)
            _atomic_write_jsonl(live_path, items)
            changelog.append(base_dir, agent, live_path, "edit",
                             summary=summary, lines_changed=len(items))
            _jsonl_cache().invalidate(live_path)
    except OSError as e:
        return Response.json({"error": "write_failed", "detail": str(e),
                              "unwritten": list(fields)}, status=500)

    ok, mismatches = _verify_transition_persisted(
        live_path, asp["id"], goal_id, {n: goal.get(n) for n in fields})
    if not ok:
        import sys
        # A goal absent from the authoritative store means NO field persisted.
        absent = any(m["field"] == "<goal>" for m in mismatches)
        unwritten = list(fields) if absent else [
            m["field"] for m in mismatches if m["field"] in fields]
        detail = _format_transition_mismatches(mismatches)
        print(f"[daemon update_goal_fields] WRITE-LOSS DETECTED on {goal_id}: "
              f"{', '.join(unwritten)} did not persist -- {detail}", file=sys.stderr)
        return Response.json({
            "error": "update_not_persisted",
            "detail": (f"update-goal-fields {goal_id}: {', '.join(unwritten)} did "
                       f"not read back as written from the authoritative store "
                       f"[{detail}]; retry the update"),
            "unwritten": unwritten}, status=500)

    # : the outcome_class stamp a close writes AFTER its status commit,
    # so the close row (written at the status write) can be joined to it.
    _cwb_record_outcome_class(ctx, goal_id, goal, fields)

    return Response.json({"ok": True, "goal_id": goal_id, "aspiration_id": asp["id"],
                          "source": source, "fields": list(fields), "goal": goal})


def register(routes) -> None:
    routes[("POST", "/v1/aspirations/add-goal")] = add_goal
    routes[("POST", "/v1/aspirations/update-goal")] = update_goal
    routes[("POST", "/v1/aspirations/update-goal-fields")] = update_goal_fields
    routes[("POST", "/v1/aspirations/complete")] = complete
    routes[("POST", "/v1/aspirations/complete-intent")] = complete_intent
    routes[("POST", "/v1/aspirations/complete-by")] = complete_by
    routes[("POST", "/v1/aspirations/retire")] = retire
    routes[("POST", "/v1/aspirations/release")] = release
    routes[("POST", "/v1/aspirations/claim")] = claim
    routes[("POST", "/v1/aspirations/archive-sweep")] = archive_sweep
    routes[("POST", "/v1/aspirations/rehome-recurring-backfill")] = rehome_recurring_backfill
    routes[("POST", "/v1/aspirations/rehome-goal")] = rehome_goal
    routes[("POST", "/v1/aspirations/meta-update")] = meta_update
    routes[("POST", "/v1/aspirations/clear-stale-claims")] = clear_stale_claims
    routes[("POST", "/v1/aspirations/add")] = add
    routes[("POST", "/v1/aspirations/recover-recurring")] = recover_recurring
    routes[("POST", "/v1/aspirations/update")] = update_aspiration
    routes[("POST", "/v1/aspirations/recompute-all-progress")] = recompute_all_progress
    routes[("POST", "/v1/aspirations/evolution-append")] = evolution_append
