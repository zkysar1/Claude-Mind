"""Intake routing gate (, B2) — goal-intake-management.md §3 + §8.

The candidate tier's front door. The head of a NEW goal's origin_signal
decides whether the goal is filed as an ordinary work item or parked as a
`candidate` for grooming (spec §5). It is a MUTATOR in the daemon add-goal
battery, slotted right AFTER the origin-signal gate (whose Layer-D
auto-derive may have just filled origin_signal), at both write sites:

  - mind_api/src/endpoints/aspirations_write.py :: _run_add_goal_pipeline
  - mind_api/src/endpoints/aspirations_write.py :: add (per goal of a batch)

Every other site that appends a new goal calls it through _route_new_goal
(aspirations_write.py, and its CLI twin in aspirations.py).

THE TABLE (§3, BINDING):

  flag off                            -> the filer's status, else pending
  world-source user context           -> pending    (the owner never queues)
  owner_ask_provenance kind none      -> candidate  (P7: an owner label nothing backs,
                                                     HIGH included; the stamp is written
                                                     just before this gate, _goal_source)
  head in exempt_origins              -> pending    (I3: detection lanes)
  head maintain + status completed    -> completed  (inline-fix bookkeeping)
  head in candidate_origins AND a resolve goal (hypothesis_id, or skill
  /review-hypotheses as its first token) -> pending  (g-353-185: time-gated)
  head in candidate_origins AND HIGH  -> pending    (owner 2026-10-28: HIGH is never parked)
  head in candidate_origins           -> candidate
  PRESSURED and head in park_origins, filed pending, not HIGH, naming no
  user, not a resolve goal            -> candidate  (§3a: intake pressure)
  any other head                      -> pending    (I1: unknown fails open)

PRESSURED is read from the shared intake-pressure reading (intake_pressure.py)
and only while it is fresh; every problem reading it reads as not pressured.

ONLY `candidate` CHANGES A GOAL. apply() writes the verdict back only when it
is "candidate"; every other verdict leaves the filer's status exactly as it
arrived (I2: creation is never refused, only routed). With the flag off no
verdict is ever "candidate", so nothing is written at all, which is what makes
flag-off byte-identical to the battery without this step.

CONFIG (§8): the `candidate_tier` block of core/config/aspirations.yaml is the
only source of the flag and of the two origin lists. A missing file, block or
`enabled` key reads as OFF, silently (rb-1918: a gate that ships before its flag
is turned on must read the missing key as False). A config that cannot be USED
also reads as OFF but says so on stderr, so it is not byte-identical to a flag
that is off (I1 fails open; guard-424, rb-6115): a file that cannot be read or
parsed, a document that is not a mapping, or an `enabled: true` whose origin
lists are not lists. Only a literal `enabled: true` turns the gate on. Its
`pressure` sub-block is parsed by intake_pressure.parse_config, and a problem
there switches off pressure alone, never the tier.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

import body_manners
import intake_pressure
from gates.origin_signal import world_user_context
# load_config parses the whole 214 KB core/config/aspirations.yaml on every add-goal:
# 0.564 s pure-Python against 0.038 s through libyaml, identical objects (measured
# 2026-10-28, ). _yaml_load says why it falls back.
from _yaml_load import safe_load as _yaml_safe_load  # type: ignore

CANDIDATE = "candidate"

OFF: Dict[str, Any] = {
    "enabled": False,
    "candidate_origins": frozenset(),
    "exempt_origins": frozenset(),
    "park_origins": frozenset(),
    "pressured": False,
}


def _degraded(cfg_path: Path, why: str) -> Dict[str, Any]:
    """OFF, with one stderr line saying why. The gate fails open (I1), but a config it
    could not use must not be byte-identical to a flag that is simply off (guard-424,
    rb-6115): once B6 flips the flag, a broken file would otherwise read as a kill
    switch nobody pulled."""
    print(f"[intake-route] WARN: {cfg_path.name} {why}: the candidate tier reads OFF "
          f"(I1, fail open)", file=sys.stderr)
    return dict(OFF)


def load_config(project_root, world_dir=None) -> Dict[str, Any]:
    """The `candidate_tier` block of core/config/aspirations.yaml, or OFF. With a
    world_dir and the pressure block on, `pressured` is the shared reading's state.

    OFF as well in a Mind with a body (g-386-07): a candidate waits for a groom pass, and
    there a goal its resident filed for itself was never offered (measured 2026-12-22)."""
    if body_manners.body_present(project_root):
        return dict(OFF)
    cfg_path = Path(project_root) / "core" / "config" / "aspirations.yaml"
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            doc = _yaml_safe_load(f)
    except FileNotFoundError:
        return dict(OFF)   # a config that predates the block: the documented dark default
    except Exception as exc:  # noqa: BLE001 - OSError, YAMLError, UnicodeDecodeError: all OFF
        return _degraded(cfg_path, f"cannot be read ({type(exc).__name__})")
    # This runs on EVERY add-goal, to read the flag, so a document that is not a
    # mapping (a list, a scalar) must read as OFF too and never raise (I1).
    if doc is not None and not isinstance(doc, dict):
        return _degraded(cfg_path, f"is a {type(doc).__name__}, not a mapping")
    block = (doc or {}).get("candidate_tier")
    if not isinstance(block, dict) or block.get("enabled") is not True:
        return dict(OFF)
    cand = block.get("candidate_origins")
    exempt = block.get("exempt_origins")
    if not isinstance(cand, list) or not isinstance(exempt, list):
        return _degraded(cfg_path, "enables the tier but its origin lists are not lists")
    cfg = {
        "enabled": True,
        "candidate_origins": frozenset(str(x) for x in cand),
        "exempt_origins": frozenset(str(x) for x in exempt),
        "park_origins": frozenset(),
        "pressured": False,
        "world_dir": str(world_dir) if world_dir is not None else None,
    }
    pressure = intake_pressure.parse_config(block, doc.get("aspirations_eviction"))
    if pressure["enabled"]:
        cfg["park_origins"] = pressure["park_origins"]
        if world_dir is not None:
            cfg["pressured"] = (intake_pressure.current_state(world_dir, pressure)["state"]
                                == intake_pressure.PRESSURED)
    return cfg


def _is_resolve_goal(goal: Dict[str, Any]) -> bool:
    """A resolve goal is time-gated by its own window: a candidate sits past
    resolves_by with no reviewer (g-353-185). The sq-009 handler files `skill`
    WITH args ("/review-hypotheses --hypothesis <id>"; 21 of 21 candidates on
    2026-10-06), so match its first token, never the whole string."""
    skill = str(goal.get("skill") or "").split()
    return bool(goal.get("hypothesis_id")) or skill[:1] == ["/review-hypotheses"]


def _is_high(goal: Dict[str, Any]) -> bool:
    return str(goal.get("priority") or "").upper() == "HIGH"


def _names_user(goal: Dict[str, Any]) -> bool:
    parts = goal.get("participants")
    if isinstance(parts, str):
        parts = [parts]
    return isinstance(parts, list) and any(str(p).strip().lower() == "user" for p in parts)


DECOMPOSITION_HEAD = "decomposition"
UNREADABLE_PARENT = "unreadable"


def _decomposition_parent(goal: Dict[str, Any]) -> str:
    """The parent id of a `decomposition:<goal>` origin, or "" for any other head."""
    head, _, rest = str(goal.get("origin_signal") or "").partition(":")
    return rest.strip() if head == DECOMPOSITION_HEAD else ""


def parent_goal_status(parent_id: str, config: Dict[str, Any], agent_name) -> str:
    """The status of `parent_id` in the world queue, then the agent's own, or
    UNREADABLE_PARENT when neither queue holds it or a read fails (a parent nobody
    can read earns no exemption). Reads only for a decomposition: head."""
    import json
    paths = []
    if config.get("world_dir"):
        paths.append(Path(config["world_dir"]) / "aspirations.jsonl")
    if agent_name:
        try:
            from _paths import agent_dir  # type: ignore
            paths.append(Path(agent_dir(str(agent_name))) / "aspirations.jsonl")
        except Exception:  # noqa: BLE001 - an unresolvable agent dir reads as no queue
            pass
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    if parent_id not in line:   # cheap skip: most rows never name the parent
                        continue
                    try:
                        asp = json.loads(line)
                    except ValueError:
                        continue
                    for g in asp.get("goals", []) or []:
                        if g.get("id") == parent_id:
                            return str(g.get("status") or UNREADABLE_PARENT)
        except Exception:  # noqa: BLE001 - fail closed on the exemption, never on the filing
            continue
    return UNREADABLE_PARENT


def route_intake(goal: Dict[str, Any], *, config: Dict[str, Any],
                 user_context: bool, parent_status: Optional[str] = None) -> str:
    """The status `goal` should be filed with: the §3 pseudocode, row for row.
    `parent_status` is the status of a decomposition: goal's parent. None means it was
    not read and keeps the label exempt; any value but "decomposed" (the /decompose
    path) takes the label away, so the filing routes like a residual: one (g-115-16777
    item 4)."""
    status = goal.get("status")
    if not config.get("enabled"):
        return status or "pending"
    if user_context:
        return "pending"
    head = str(goal.get("origin_signal") or "").split(":")[0]
    # P7 (enforced 2026-12-01): an owner head is exempt below only when the add path saw
    # an interactive session or a cite that resolves. Priority is the filer's word as
    # much as the label is, so HIGH does not lift it. No stamp (a site that never
    # stamps) fails open to the rows below (I1).
    prov = goal.get("owner_ask_provenance")
    if isinstance(prov, dict) and prov.get("kind") == "none":
        # A goal filed already completed (an inline correction recorded done) is a
        # record, not queue work: parking it would reopen it as a candidate.
        return "completed" if status == "completed" else CANDIDATE
    if head in config["exempt_origins"] and not (
            head == DECOMPOSITION_HEAD and parent_status not in (None, "decomposed")):
        return "pending"
    if head in config["candidate_origins"]:
        if head == "maintain" and status == "completed":
            return "completed"
        if _is_resolve_goal(goal) or _is_high(goal):
            return "pending"
        return CANDIDATE
    # §3a: while the queue holds too many days of work, optional self-generated
    # work parks too. HIGH and anything naming the user stay visible.
    if (config.get("pressured") and head in config.get("park_origins", ())
            and status in (None, "", "pending")
            and not _is_high(goal)
            and not _names_user(goal) and not _is_resolve_goal(goal)):
        return CANDIDATE
    return "pending"


def apply(goal: Dict[str, Any], *, config: Dict[str, Any], source,
          agent_name) -> str:
    """Route one goal in place and return the verdict. Only "candidate" is written."""
    parent_status = None
    parent_id = _decomposition_parent(goal)
    if parent_id and config.get("enabled"):
        parent_status = parent_goal_status(parent_id, config, agent_name)
    verdict = route_intake(goal, config=config,
                           user_context=world_user_context(source, agent_name),
                           parent_status=parent_status)
    if verdict == CANDIDATE:
        goal["status"] = CANDIDATE
    return verdict
