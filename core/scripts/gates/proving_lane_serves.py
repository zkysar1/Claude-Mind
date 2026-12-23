"""proving_lane_serves.py -- filing-time advisory for proving-lane goals ().

The selector's prove_weight lift keys on LANE MEMBERSHIP (goal-selector.py
outcome_alignment: +prove_weight when the goal's aspiration is in proven_by of
an OPEN outcome), so a framework-hygiene goal filed into a proving lane rides
the proof's lift without serving the outcome. The outcome ledger's status
detector already keys on ``serves_outcome`` (g-391-63); this gate makes the
filing path surface the same disagreement at the moment the goal lands.

WARN-ONLY, NEVER BLOCKS. A goal filed into an open outcome's ``proven_by``
lane with no ``serves_outcome`` gets one warning naming the outcome id(s) and
the lane; the goal is still filed. The selector is deliberately UNTOUCHED:
changing live ranking of a mandated lane is the lane owner's call (designs A/B
of g-378-18444), and this is design C -- the warning branch of outcome 1.

``serves_outcome`` is an OPTIONAL free-form goal field on this codebase: it is
not registered in _goal_fields.py until g-391-63 lands, so the gate reads it
with ``goal.get`` and never requires registration. A goal that carries it
(any non-empty value, a list or a string) is silent.

Fail direction: an ABSENT or UNREADABLE ledger is inert (no warning); the
caller's filing is never affected. Telemetry via _gate_log is optional.

Public API:
    evaluate(goal, *, asp_id, world_dir, source="world", caller="",
             agent_name="", meta_dir=None) -> dict

Return shape:
    {"warned": bool, "message": str | None, "outcomes": [ids], "basis": str}

Daemon safety: reads no env; every path is an explicit argument.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import _outcome_ledger as _ol

try:
    from _gate_log import log as _gate_log
except Exception:  # pragma: no cover - telemetry is optional
    def _gate_log(*_a, **_k):  # type: ignore[misc]
        return None

GATE_ID = "proving-lane-serves-advisory"


def _refresh(path: Path) -> Optional[str]:
    """Pull the authoritative copy before deciding: under own-cloud the local
    tree is a read-through cache (same posture as outcome_proof.py)."""
    try:
        from storage_backend import get_backend
        get_backend().refresh(path)
        return None
    except Exception:  # the local copy is still evaluated
        return None


def _serves(goal: Dict[str, Any], oc_id: str) -> bool:
    """True when the goal's serves_outcome names oc_id (string or list form)."""
    raw = goal.get("serves_outcome")
    if raw is None:
        return False
    if isinstance(raw, str):
        return raw.strip() == oc_id
    if isinstance(raw, (list, tuple)):
        return oc_id in [str(x).strip() for x in raw]
    return False


def evaluate(goal: Dict[str, Any], *, asp_id: str, world_dir,
             source: str = "world", caller: str = "", agent_name: str = "",
             meta_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Run the advisory. See module docstring. Never raises, never blocks.

    Args:
        goal: The goal dict being filed.
        asp_id: The aspiration the goal is filed under (the lane).
        world_dir: The world directory holding knowledge/outcomes.yaml.
        source: The queue the write comes from (world|agent); an outcome
            matches only when its queue equals it (g-391-25 posture).
        caller/agent_name/meta_dir: telemetry only.
    """
    result: Dict[str, Any] = {"warned": False, "message": None,
                              "outcomes": [], "basis": "not-a-proving-lane"}
    if not asp_id or world_dir is None:
        return result

    path = _ol.ledger_path(world_dir)
    _refresh(path)
    led = _ol.load(path)
    if not led["present"] or led["error"]:
        result["basis"] = "ledger-absent" if not led["present"] else "ledger-unreadable"
        return result

    queue = str(source or "world").strip().lower()
    lanes = [o for o in led["outcomes"]
             if o.get("open")
             and o.get("queue", _ol.DEFAULT_QUEUE) == queue
             and asp_id in o.get("proven_by", [])]
    if not lanes:
        return result

    # A goal that names ANY of the lane's open outcomes serves the lane; only
    # goals naming none of them warn.
    if any(_serves(goal, o["id"]) for o in lanes):
        return result

    ids = [o["id"] for o in lanes if o.get("id")]
    result["outcomes"] = ids
    result["warned"] = True
    result["basis"] = "open-proving-lane-without-serves-outcome"
    named = ", ".join(ids) or "(unnamed outcome)"
    goal_id = str(goal.get("id") or "<unassigned>")
    result["message"] = (
        f"{GATE_ID}: goal {goal_id} is filed into {asp_id}, a proving lane of "
        f"the OPEN outcome(s) {named}, but carries no serves_outcome. The "
        f"selector's prove_weight lift keys on lane membership, so this goal "
        f"rides the proof's lift without serving it (g-378-18444). If this "
        f"goal does serve {named}, set serves_outcome to the outcome id; if "
        f"it does not, it belongs in the lane that owns the mechanism. "
        f"Filed anyway -- warn-only.")

    # : the advisory is a non-blocking warning, not a fault. It
    # previously emitted the non-canonical decision string
    # "advisory_proving_lane_without_serves_outcome", which _gate_log coerced
    # to "fail_open" (extra._invalid_decision_received kept the original only),
    # so a warn-only advisory that fired read as a gate fault in gate-stats
    # (measured 2026-12-13..18: 100 rows, 7.2% of 1383 fail_open rows). Emit a
    # member of the valid set with the advisory named on decision_path, the
    # pattern gates/origin_signal.py established for its auto_derive branch
    # (rb-921 /  coercion class).
    _gate_log(GATE_ID, "pass",
              caller=caller or None, payload=asp_id or None,
              agent_name=agent_name or None, meta_dir=meta_dir,
              extra={"gated": False, "basis": result["basis"],
                     "outcomes": ids,
                     "decision_path": "advisory_proving_lane_without_serves_outcome"})
    return result