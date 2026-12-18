"""Constraint-satisfiability gate — refuses goals no actor could ever finish ().

WHY THIS EXISTS. A goal carrying `host_is` on a non-reducer box together with
`executable_by_role: reducer` is contradictory: the host pin prevents the goal
from reaching the reducer floor (goal-selector `collect_candidates` evaluates
`host_is` before scoring, so a goal pinned to another box never reaches
`is_reducer_only_row`), and the role declaration tells the reducer it should
take it. Nobody can claim it. Similarly, two `host_is` preconditions naming
different hosts is impossible: a box passes only ONE host pin. MEASURED
2026-12-16: 55 goals handed back role/locus in 7 days, 19 bounced 3+ times,
only 2 carry `executable_by_role`. Host-pinned orphans: g-378-17703 (a worker box,
185 h), g-378-18290 (another worker box, still open).

THREE SHAPES CHECKED:
  1. BLOCK: `host_is` on a non-reducer box + `executable_by_role: reducer`.
     The pin hides the goal from the reducer floor; the role declaration says
     the reducer should run it. Contradiction — no actor can finish it.
  2. BLOCK: two `host_is` preconditions naming different hosts. A box passes
     only one `host_is` pin; two pins naming different hosts is unsatisfiable.
  3. ADVISORY (warn-only): `requires_capability` token that no runner declares
     (not in `KNOWN_CAPABILITIES` or in `NEVER_AUTO_PROVIDED`). The goal would
     be filtered out of the ranked pool on every box. This is already caught by
     `gates/capability_vocab.py` at the add site; this gate's advisory is a
     belt-and-suspenders second surface that fires when the vocab gate was
     overridden or bypassed.

BOX IDENTITY. The reducer box is named from `_session_telemetry._machine_id()`
(the fleet SSOT), never a constant, and ONLY when the reducer runs on this box:
this box holds a non-empty `agents/<agent>/session/running-session-id` (the
reducer SOT, body-manifest `_read_running_sid`). That file is machine-local, so
a box that does not run the reducer cannot name the reducer's box at all. When
the reducer runs elsewhere, or this box's identity is "unknown", the reducer box
is unknown: shape 1 then WARNS and does not refuse. Before 2026-12-17 the gate
took the filing box's own name as the reducer's, so the same goal pinned to
one box passed when filed on that box and was refused when filed elsewhere.

FAIL-OPEN (guard-1977): an absent field, a null, an unreadable shape, or an
unimportable box-identity helper all SKIP. A gate that cannot read its own
inputs must never refuse every filing fleet-wide.

OVERRIDE: `X-Mind-Override-All` (bulk) or `X-Mind-Override-Constraint`
(per-gate). The caller audits overrides to `override-bypass-ledger.jsonl`.

Public API:
    evaluate(goal, *, meta_dir=None, agent_name=None, agent_dir=None) -> dict

Return shape (mirrors gates.capability_vocab):
    {
      "would_block": bool,
      "decision": str,          # "noop" | "pass" | "block" | "warn"
      "violations": list[str],
      "message": str | None,    # populated when would_block is True or decision is "warn"
    }

The CALLER decides the side effect: the CLI raises ValueError(message); the
daemon returns Response.error(400, ...). evaluate() NEVER raises for control
flow. Telemetry via _gate_log.log is fail-open.

WIRE AT THE ADD SITES ONLY, never inside `_validate_goal` — same blast-radius
reasoning as the sibling gates: update_goal validates its in-lock candidate
through `_validate_goal`, so a check there would wedge status changes on any
legacy carrier that arrives via merge from another box.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

# gate_id MUST match core/config/gates.yaml id.
GATE_ID = "constraint-satisfiable"

# Override header for this gate specifically.
OVERRIDE_HEADER = "X-Mind-Override-Constraint"


def _reducer_runs_here(agent_dir=None, agent_name: Optional[str] = None) -> bool:
    """True iff this box holds the reducer: a non-empty running-session-id in the
    agent's cross-session state dir (the reducer SOT). Never raises; any read or
    path failure is False (the reducer box is then unknown, and shape 1 warns)."""
    try:
        from pathlib import Path
        if agent_dir is not None:
            try:
                from _paths import SESSION_DIRNAME
            except Exception:
                SESSION_DIRNAME = "session"
            state_dir = Path(agent_dir) / SESSION_DIRNAME
        elif agent_name:
            from _paths import agent_state_dir
            state_dir = agent_state_dir(agent_name)
        else:
            return False
        p = state_dir / "running-session-id"
        return bool(p.read_text(encoding="utf-8").strip())
    except Exception:
        return False


def _get_reducer_box(agent_dir=None, agent_name: Optional[str] = None) -> Optional[str]:
    """The reducer's box name, or None when it cannot be known from this box.

    Never raises (total by contract, same as agent-watchdog._box_id). Returns
    this box's fleet SSOT identity only when the reducer runs here; otherwise
    None (the reducer runs on some other box, or this box's identity is
    unresolvable), and the gate does not refuse on a box it cannot name."""
    try:
        if not _reducer_runs_here(agent_dir, agent_name):
            return None
        from _session_telemetry import _machine_id
        mid = _machine_id()
        if not mid or mid.strip().lower() == "unknown":
            return None
        return mid.strip()
    except Exception:
        return None


def _extract_host_is_preconditions(goal: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Pull host_is entries from verification.preconditions. Fail-open on
    absent/malformed verification or preconditions."""
    try:
        verification = goal.get("verification")
        if not isinstance(verification, dict):
            return []
        preconditions = verification.get("preconditions")
        if not isinstance(preconditions, list):
            return []
        return [p for p in preconditions
                if isinstance(p, dict) and p.get("type") == "host_is"]
    except Exception:
        return []


def _extract_host_names(host_pins: List[Dict[str, Any]]) -> List[str]:
    """Pull the host string from each host_is pin. Skips malformed entries."""
    hosts = []
    for pin in host_pins:
        host = pin.get("host")
        if isinstance(host, str) and host.strip():
            hosts.append(host.strip().lower())
    return hosts


def _get_executable_by_role(goal: Dict[str, Any]) -> Optional[str]:
    """Read executable_by_role from the goal. Returns the lowercased value or
    None when unset/absent/malformed."""
    raw = goal.get("executable_by_role")
    if not isinstance(raw, str):
        return None
    val = raw.strip().lower()
    return val if val else None


def evaluate(goal: Dict[str, Any], *, meta_dir=None,
             agent_name: Optional[str] = None,
             agent_dir=None) -> Dict[str, Any]:
    """Check constraint satisfiability. See module docstring."""
    gid = goal.get("id", "<unassigned>") if isinstance(goal, dict) else "<unassigned>"

    def _log(decision: str, *, trigger_matched=None, payload=None, extra=None):
        try:
            import _gate_log
            _gate_log.log(
                GATE_ID, decision,
                caller=f"gates.constraint_satisfiable.evaluate goal={gid}",
                trigger_matched=trigger_matched, payload=payload, extra=extra,
                meta_dir=meta_dir, agent_name=agent_name,
            )
        except Exception:
            pass

    def _verdict(decision: str, violations: List[str],
                 message: Optional[str]) -> Dict[str, Any]:
        return {
            "would_block": decision == "block",
            "decision": decision,
            "violations": violations,
            "message": message,
        }

    if not isinstance(goal, dict):
        _log("noop", extra={"reason": "goal not a dict"})
        return _verdict("noop", [], None)

    host_pins = _extract_host_is_preconditions(goal)
    role = _get_executable_by_role(goal)
    reducer_box = _get_reducer_box(agent_dir, agent_name)

    violations: List[str] = []
    messages: List[str] = []

    # Shape 1: host_is on a non-reducer box + executable_by_role: reducer.
    # The pin prevents the goal from reaching the reducer floor; the role
    # declaration says the reducer should run it. Contradiction.
    unknown_box_warn: Optional[str] = None
    if host_pins and role == "reducer":
        hosts = _extract_host_names(host_pins)
        if reducer_box is None:
            # The reducer runs on another box (or this box cannot name itself):
            # this box cannot tell whether the pin names the reducer's box, so
            # it does not refuse (guard-1977). Advisory only.
            if hosts:
                unknown_box_warn = (
                    f"Goal {gid}: has executable_by_role='reducer' and a host_is "
                    f"pin ({', '.join(repr(h) for h in hosts)}), but the reducer "
                    f"does not run on this box, so this box cannot tell whether "
                    f"the pin names the reducer's box. If it does not, no actor "
                    f"can claim the goal.")
        else:
            # A pin naming THIS box (the reducer's own box) is satisfiable: the
            # reducer runs on this box, so the pin passes and the goal is
            # offered. A pin naming a DIFFERENT box is the contradiction.
            non_reducer_pins = [h for h in hosts if h != reducer_box.lower()]
            if non_reducer_pins:
                violations.append("host_pin_reducer_contradiction")
                pin_list = ", ".join(repr(h) for h in non_reducer_pins)
                messages.append(
                    f"Goal {gid}: has executable_by_role='reducer' but a host_is "
                    f"pin on a non-reducer box ({pin_list}). The host pin is "
                    f"evaluated by goal-selector collect_candidates BEFORE scoring, "
                    f"so the goal never reaches the reducer floor (is_reducer_only_row "
                    f"checks executable_by_role, but the pin has already hidden the "
                    f"goal). No actor can claim it. Remove the host_is pin, or change "
                    f"executable_by_role to match the pinned box's role."
                )

    # Shape 2: two host_is preconditions naming different hosts.
    # A box passes only one host_is pin; two pins naming different hosts is
    # unsatisfiable — the goal can never pass both.
    if len(host_pins) >= 2:
        hosts = _extract_host_names(host_pins)
        unique_hosts = set(hosts)
        if len(unique_hosts) > 1:
            violations.append("conflicting_host_pins")
            host_list = ", ".join(repr(h) for h in sorted(unique_hosts))
            messages.append(
                f"Goal {gid}: has {len(host_pins)} host_is preconditions naming "
                f"different hosts ({host_list}). A box passes only one host_is "
                f"pin, so the goal can never satisfy both. Keep the single "
                f"correct host pin, or remove the pins if the goal is not "
                f"box-local."
            )

    if violations:
        _log("block", trigger_matched=violations[0],
             payload=",".join(violations)[:200],
             extra={"would_block": True})
        return _verdict("block", violations, " ".join(messages))

    # Shape 3 (advisory): requires_capability token no runner declares.
    # Already caught by capability_vocab.py at the add site; this is a
    # belt-and-suspenders second surface. Warn-only.
    warns: List[str] = []
    if unknown_box_warn:
        warns.append("host_pin_reducer_box_unknown")
        messages.append(unknown_box_warn)
    raw_cap = goal.get("requires_capability")
    if raw_cap is not None and isinstance(raw_cap, (str, list, tuple, set)):
        try:
            from _runner_capabilities import (
                KNOWN_CAPABILITIES, NEVER_AUTO_PROVIDED,
                unknown_capability_tokens)
            unknown = sorted(unknown_capability_tokens(raw_cap))
            if unknown:
                warns.append("undeclared_capability")
                msg = (
                    f"Goal {gid}: requires_capability {unknown!r} is not in "
                    f"KNOWN_CAPABILITIES {sorted(KNOWN_CAPABILITIES)}. No "
                    f"runner can provide an off-contract token — the goal would "
                    f"be filtered out of the ranked pool on every box, "
                    f"permanently. (capability_vocab should have caught this "
                    f"at the add site; this is a second surface.)"
                )
                if set(unknown) & NEVER_AUTO_PROVIDED:
                    msg += (
                        f" Note: {sorted(set(unknown) & NEVER_AUTO_PROVIDED)} "
                        f"are in KNOWN_CAPABILITIES but are NEVER_AUTO_PROVIDED "
                        f"— only a box that hand-declares them in "
                        f"runner_capabilities.provides can run this goal."
                    )
                messages.append(msg)
        except Exception:
            pass  # fail-open: cannot read vocabulary, skip advisory

    if warns:
        _log("warn", trigger_matched=warns[0],
             payload=",".join(warns)[:200],
             extra={"would_block": False})
        return _verdict("warn", warns, " ".join(messages))

    _log("pass")
    return _verdict("pass", [], None)