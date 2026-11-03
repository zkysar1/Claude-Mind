"""Paid-probe cache gate: a paid or rate-limited selector gate must carry a result cache (guard-7798, ).

THE RULE. The selector evaluates ``verification.preconditions`` and ``fire_when`` on
EVERY pass, before its eligibility filter, so a ``command_succeeds`` gate whose command
reaches a per-call-billed, rate-limited or slow external service runs at the fleet's pass
rate unless it opts into ``cache_ttl_minutes`` (g-374-920). Measured once at about 700
paid calls a day from a single gate whose 120 h defer had lapsed (g-374-842). guard-7798
stated the rule; its utilization reads retrieval_count 4, times_helpful 0 -- a rule that
arrives as retrieval does not reach the moment a goal is filed (rb-840). This module is
that moment.

WHAT IS PAID IS WORLD DATA. Whether a command reaches a billed service cannot be read off
its text, and the incident shows it cannot be read off its script either: the gate was a
shell script that execs a Python helper that rides a remote-shell lane to the billed API,
three hops from any string a scan could match. So the command is matched against a
registry the world owns, ``world/config/paid-probe-patterns.yaml`` (read through
``_world_config``: absent, empty or malformed is INERT, like every world overlay). Core
ships the mechanism and no domain names.

TWO ENFORCEMENT POINTS, ONE REGISTRY.
  filing / edit   ``evaluate`` and ``introduced``, wired at the same ADD seams as
                  ``check_schema`` (CLI + daemon) and the daemon's verification/fire_when
                  edit. Fails loud while the author is present.
  evaluation      ``floor_minutes``, applied by ``predicate._eval_command_succeeds``: a
                  registered command is never re-run inside its floor, whatever the stored
                  TTL says. The filing gate cannot be total (a goal rewritten through
                  ``update_aspiration``, or filed before this gate existed, never passes
                  it -- guard-3448); the evaluator is the one place every gate passes.

NO OVERRIDE FLAG, ON PURPOSE. The remedy is a field the filer controls and that costs
nothing to add, so a waiver would only be the cheaper way to skip it. ``min_ttl_minutes``
is what keeps ``cache_ttl_minutes: 1`` from being that waiver.

SCOPE IS THE SELECTOR'S POPULATION. ``verification.checks`` run once per close and the
evaluator reads no memo for them (``command_cache=False``), so they are not in scope
(guard-7798's own 2026-10-29 correction). ``metric_threshold`` has no cache at all, so a
registered command inside one can never be made safe: it is refused outright.

NEVER RETROACTIVE. ``evaluate`` is for ADD seams only, as ``check_schema`` is: run from the
update candidate it would wedge every status change on a goal that already carries an
uncached entry. The edit seam asks ``introduced`` instead, which refuses only a violation
the stored goal did not already have, so a release or defer write on a legacy goal passes.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REGISTRY_NAME = "paid-probe-patterns"
DEFAULT_MIN_TTL_MINUTES = 1.0
CACHEABLE_TYPE = "command_succeeds"
UNCACHEABLE_TYPE = "metric_threshold"


def ttl_minutes(raw: Any) -> Tuple[str, Optional[float]]:
    """Classify a ``cache_ttl_minutes`` value as ``(missing|invalid|ok, minutes)``.

    MIRRORS ``predicate._eval_command_succeeds``: a boolean, a non-numeric value, a
    negative, NaN or infinite number is unusable; a numeric string is read as its number.
    ``test_paid_probe_gate.py`` pins the two against each other, because a second copy of
    a parser drifts silently the day the first one changes."""
    if raw is None:
        return "missing", None
    if isinstance(raw, bool):
        return "invalid", None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):  # a 400-digit integer overflows float()
        return "invalid", None
    if not 0 <= value < float("inf"):
        return "invalid", None
    return "ok", value


def parse_patterns(raw: Any) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Registry ``patterns:`` value -> (usable patterns, problems). Never raises.

    A broken entry is skipped and named in ``problems``; it must not take the whole
    registry down with it, and it must not be read as clean either."""
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [f"patterns must be a list, got {type(raw).__name__}"]
    patterns: List[Dict[str, Any]] = []
    problems: List[str] = []
    for i, ent in enumerate(raw):
        label = f"patterns[{i}]"
        if not isinstance(ent, dict):
            problems.append(f"{label}: not a mapping")
            continue
        pid = ent.get("id")
        if not isinstance(pid, str) or not pid.strip():
            problems.append(f"{label}: missing id")
            continue
        label = f"{label} ({pid.strip()})"
        rx = ent.get("regex")
        if not isinstance(rx, str) or not rx:
            problems.append(f"{label}: missing regex")
            continue
        try:
            compiled = re.compile(rx)
        except re.error as exc:
            problems.append(f"{label}: regex does not compile: {exc}")
            continue
        floor_raw = ent.get("min_ttl_minutes", DEFAULT_MIN_TTL_MINUTES)
        kind, floor = ttl_minutes(floor_raw)
        if kind != "ok" or not floor or floor <= 0:
            problems.append(f"{label}: min_ttl_minutes must be a finite number > 0, got {floor_raw!r}")
            continue
        patterns.append({"id": pid.strip(), "regex": compiled, "min_ttl_minutes": floor,
                         "reason": str(ent.get("reason") or "").strip(),
                         "evidence": str(ent.get("evidence") or "").strip()})
    return patterns, problems


def load_patterns() -> Tuple[List[Dict[str, Any]], List[str]]:
    """The world's registry as (patterns, problems). Never raises; absent -> ([], [])."""
    try:
        from _world_config import load_world_config  # noqa: PLC0415
        cfg = load_world_config(REGISTRY_NAME, default={})
        return parse_patterns(cfg.get("patterns"))
    except Exception as exc:
        return [], [f"registry unreadable: {type(exc).__name__}: {exc}"]


def floor_minutes(command: Any, patterns: Optional[List[Dict[str, Any]]] = None) -> float:
    """Smallest ``cache_ttl_minutes`` the registry allows for ``command``; 0.0 if unregistered.

    The evaluator's seam. FAILS OPEN to 0.0: a registry fault must never stop a precondition
    from being evaluated, only from being bounded."""
    try:
        if not isinstance(command, str) or not command:
            return 0.0
        if patterns is None:
            patterns, _ = load_patterns()
        floors = [p["min_ttl_minutes"] for p in patterns if p["regex"].search(command)]
        return max(floors) if floors else 0.0
    except Exception:
        return 0.0


def gated_entries(goal: Any) -> List[Tuple[str, Optional[int], dict]]:
    """The entries the selector evaluates on every pass: (where, index, entry).

    ``verification.preconditions`` items and the single ``fire_when`` dict, the exact
    population goal-selector.py hands to ``predicate.evaluate_all``."""
    goal = goal if isinstance(goal, dict) else {}
    found: List[Tuple[str, Optional[int], dict]] = []
    verification = goal.get("verification")
    preconditions = verification.get("preconditions") if isinstance(verification, dict) else None
    if isinstance(preconditions, list):
        for i, entry in enumerate(preconditions):
            if isinstance(entry, dict) and entry.get("type") in (CACHEABLE_TYPE, UNCACHEABLE_TYPE):
                found.append(("preconditions", i, entry))
    fire_when = goal.get("fire_when")
    if isinstance(fire_when, dict) and fire_when.get("type") in (CACHEABLE_TYPE, UNCACHEABLE_TYPE):
        found.append(("fire_when", None, fire_when))
    return found


def scan(goal: Any, patterns: List[Dict[str, Any]]) -> Tuple[int, List[Dict[str, Any]]]:
    """(entries matching a registered pattern, the ones that violate it)."""
    matched = 0
    violations: List[Dict[str, Any]] = []
    for where, index, entry in gated_entries(goal):
        command = entry.get("command")
        if not isinstance(command, str) or not command:
            continue
        hits = [p for p in patterns if p["regex"].search(command)]
        if not hits:
            continue
        matched += 1
        lead = max(hits, key=lambda p: p["min_ttl_minutes"])
        row = {"where": where, "index": index, "id": entry.get("id"), "type": entry.get("type"),
               "command": command, "pattern": lead["id"], "reason": lead["reason"],
               "evidence": lead["evidence"], "floor": lead["min_ttl_minutes"]}
        if entry.get("type") == UNCACHEABLE_TYPE:
            violations.append({**row, "ttl_state": "uncacheable", "ttl": None})
            continue
        state, ttl = ttl_minutes(entry.get("cache_ttl_minutes"))
        if state == "ok" and ttl >= lead["min_ttl_minutes"]:
            continue
        violations.append({**row, "ttl_state": state, "ttl": entry.get("cache_ttl_minutes")})
    return matched, violations


def _num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _format(v: Dict[str, Any]) -> str:
    where = v["where"] if v["index"] is None else f"{v['where']}[{v['index']}]"
    ident = f" id={v['id']!r}" if v.get("id") else ""
    command = v["command"] if len(v["command"]) <= 120 else v["command"][:117] + "..."
    why = f" ({v['reason']})" if v["reason"] else ""
    evidence = f" [{v['evidence']}]" if v["evidence"] else ""
    head = f"  {where}{ident}: `{command}` matches paid-probe pattern {v['pattern']!r}{why}{evidence}; "
    if v["ttl_state"] == "uncacheable":
        return head + (f"a {UNCACHEABLE_TYPE} gate has no result cache, so it would run on every selector "
                       f"pass. Move the probe into a {CACHEABLE_TYPE} gate with "
                       f"\"cache_ttl_minutes\": {_num(v['floor'])} or more.")
    have = {"missing": "it has no cache_ttl_minutes",
            "invalid": f"its cache_ttl_minutes {v['ttl']!r} is not a usable number"}.get(
        v["ttl_state"], f"its cache_ttl_minutes {v['ttl']!r} is below the floor")
    return head + f"{have}. Set \"cache_ttl_minutes\": {_num(v['floor'])} or more."


def _message(goal_id: Any, violations: List[Dict[str, Any]]) -> str:
    return (
        f"Goal {goal_id}: {len(violations)} selector gate(s) call a paid or rate-limited service "
        f"without a result cache:\n"
        + "\n".join(_format(v) for v in violations)
        + "\n  The selector evaluates preconditions and fire_when on every pass, so an uncached paid "
          "probe bills at the fleet's pass rate (guard-7798, g-374-842). The TTL is the fix and there "
          "is no waiver. Put it on the gate only: a verification check runs once per close.")


def _log(decision: str, goal_id: Any, extra: Dict[str, Any], caller: str,
         meta_dir=None, agent_name: Optional[str] = None) -> None:
    try:
        import _gate_log  # noqa: PLC0415
        _gate_log.log("paid-probe-ttl", decision, caller=caller, payload=str(goal_id)[:120],
                      extra=extra, meta_dir=meta_dir, agent_name=agent_name)
    except Exception:
        pass  # telemetry must never break a filing


def _unavailable(goal_id: Any, exc: Exception, caller: str, meta_dir, agent_name) -> Dict[str, Any]:
    """The gate's OWN fault. It fails OPEN, because a refusal blocks work, and LOUD, because
    the write went unchecked and must not read as clean."""
    _log("fail_open", goal_id, {"error": type(exc).__name__}, caller, meta_dir, agent_name)
    return {"would_block": False, "violations": [], "message": None,
            "warning": f"Goal {goal_id}: the paid-probe gate raised {type(exc).__name__}: {exc}; "
                       f"this write was NOT checked"}


def evaluate(goal: Any, *, meta_dir=None, agent_name: Optional[str] = None,
             patterns: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Judge a goal being FILED. ``would_block`` is True when a registered command sits in a
    selector gate without a usable cache of at least its floor.

    Returns {"would_block", "violations", "message", "warning"}. ``warning`` names registry
    entries that were skipped, so a typo in the world file is visible and not read as clean."""
    problems: List[str] = []
    if patterns is None:
        patterns, problems = load_patterns()
    goal_id = (goal.get("id") if isinstance(goal, dict) else None) or "<new>"
    try:
        matched, violations = scan(goal, patterns) if patterns else (0, [])
    except Exception as exc:
        return _unavailable(goal_id, exc, "gates.paid_probe.evaluate", meta_dir, agent_name)
    warning = (f"Goal {goal_id}: paid-probe registry entries were skipped: " + "; ".join(problems)
               if problems else None)
    _log("block" if violations else ("pass" if matched else "noop"), goal_id,
         {"patterns": len(patterns), "matched": matched, "violations": len(violations),
          "registry_problems": len(problems)}, "gates.paid_probe.evaluate", meta_dir, agent_name)
    return {"would_block": bool(violations), "violations": violations,
            "message": _message(goal_id, violations) if violations else None, "warning": warning}


def _signature(v: Dict[str, Any]) -> Tuple[Any, Any, Any]:
    # Index-independent: reordering the list is not a new violation.
    return (v["where"], v["pattern"], v["command"])


def introduced(stored_goal: Any, new_fragment: Dict[str, Any], *, meta_dir=None,
               agent_name: Optional[str] = None,
               patterns: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Judge an EDIT: ``new_fragment`` (``{"verification": ...}`` or ``{"fire_when": ...}``)
    against the stored goal. Blocks only on a violation the stored goal did not already have."""
    problems: List[str] = []
    if patterns is None:
        patterns, problems = load_patterns()
    goal_id = (stored_goal.get("id") if isinstance(stored_goal, dict) else None) or "<unknown>"
    fresh: List[Dict[str, Any]] = []
    try:
        if patterns:
            before = {_signature(v) for v in scan(stored_goal, patterns)[1]}
            fresh = [v for v in scan(new_fragment, patterns)[1] if _signature(v) not in before]
    except Exception as exc:
        return _unavailable(goal_id, exc, "gates.paid_probe.introduced", meta_dir, agent_name)
    message = None
    if fresh:
        message = (_message(goal_id, fresh) + f"\n  (edit refused: it introduces {len(fresh)} new "
                   "uncached entr" + ("y" if len(fresh) == 1 else "ies") + ". Entries this goal "
                   "already carried are not blocking this edit.)")
    _log("block" if fresh else "noop", goal_id,
         {"patterns": len(patterns), "introduced": len(fresh), "registry_problems": len(problems)},
         "gates.paid_probe.introduced", meta_dir, agent_name)
    return {"would_block": bool(fresh), "violations": fresh, "message": message,
            "warning": (f"Goal {goal_id}: paid-probe registry entries were skipped: " + "; ".join(problems)
                        if problems else None)}
