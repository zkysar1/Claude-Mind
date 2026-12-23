"""outcome_proof.py -- the close gate of the outcome ledger (world/knowledge/outcomes.yaml).

An aspiration listed in `proven_by` of an OPEN outcome (level below its
required_level) exists to DEMONSTRATE that outcome. Completing it on goal count
is the failure this gate closes: every goal done, the outcome still unproven.

This module is the ONE predicate every aspiration-completion path calls: the
daemon's complete and complete-intent endpoints, its generic update endpoint
when a write sets status=completed, and the aspirations.py update-asp-field CLI.
A refusal names the outcome, its level against the required one, and its
acceptance. Ledger reads go through _outcome_ledger (convention:
core/config/conventions/outcome-ledger.md).

Override: header X-Mind-Override-Outcome-Proof (wrapper flag
--override-outcome-proof "<why>"), or the bulk --override-all, which fills this
slot only when the per-gate value is unset (gate-overrides.md precedence). An
override that bypasses a real refusal is audited to
world/override-bypass-ledger.jsonl as a `gate` record with no slots_filled (one
gate), and to meta/gate-firings.jsonl as decision=override.

Queue (g-391-25): every ledger entry carries a `queue` (world by default). The
gate matches a lane only when the entry's queue equals the queue of the write
being closed (`source` argument, default "world"), so an agent-queue aspiration
sharing a bare asp-NNN with a proving world entry is NOT gated.

Retire (g-391-25): retire() and an update setting status=retired are a way out
of a proving lane too, so they call this same predicate; `action` only changes
the wording of the refusal.

Schema slips (g-391-25): a lane item that fails ASP_ID_RE, an invalid queue or
a duplicate mapping key is surfaced as a WARNING by every close (a duplicate key
makes the ledger unreadable and follows the unreadable direction above). A
PRESENT ledger holding ZERO outcomes is also an advisory every close prints: an
empty owner-authored ledger is more likely damage than intent.

Fail direction: an ABSENT ledger is inert. An UNREADABLE ledger holds only an
aspiration its raw text names (the owner listed it and the gate cannot tell in
which lane) and passes every other close with a warning, so a broken file does
not freeze every close in the fleet (guard-142 direction).
Daemon safety: reads no env; every path is an explicit argument.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import _outcome_ledger as _ol

try:
    from _gate_log import log as _gate_log
except Exception:  # pragma: no cover - telemetry is optional
    def _gate_log(*_a, **_k):  # type: ignore[misc]
        return None

GATE_ID = "outcome-proof-close-gate"
OVERRIDE_SLOT = "override_outcome_proof"
OVERRIDE_HEADER = "X-Mind-Override-Outcome-Proof"
OVERRIDE_FLAG = "--override-outcome-proof"
OVERRIDE_LEDGER = "override-bypass-ledger.jsonl"


def _summary(o: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": o["id"], "statement": o["statement"], "acceptance": o["acceptance"],
            "level": o["level"], "required_level": o["required_level"]}


def _refresh(path: Path) -> Optional[str]:
    """Pull the authoritative copy before deciding: under own-cloud the local
    tree is a read-through cache. Returns a warning on failure, else None."""
    try:
        from storage_backend import get_backend
        get_backend().refresh(path)
        return None
    except Exception as e:  # the local copy is still evaluated
        return f"{GATE_ID}: ledger refresh failed ({type(e).__name__}); evaluated the local copy"


def _message(asp_id: str, blocking: List[Dict[str, Any]], action: str = "complete") -> str:
    parts = []
    for b in blocking:
        if not b["id"]:
            parts.append(b["statement"])
            continue
        parts.append(f"{b['id']} is OPEN (level {b['level'] or 'unset'} < required "
                     f"{b['required_level'] or 'unset'}): {b['statement']} | acceptance: "
                     f"{b['acceptance'] or '(none stated)'}")
    verb = "Completing" if action == "complete" else "Retiring"
    return (f"{GATE_ID}: {asp_id} is a proving lane of " + "; ".join(parts)
            + f". {verb} {asp_id} would close the lane on goal count while the outcome is unproven.")


def _remedy(asp_id: str, ids: List[str], action: str = "complete") -> str:
    which = ", ".join(ids) or "the outcome"
    doors = (f"{OVERRIDE_FLAG} \"<why>\" on aspirations-complete.sh "
             f"or aspirations-complete-intent.sh (or --override-all)"
             if action == "complete"
             else f"{OVERRIDE_FLAG} \"<why>\" or --override-all on aspirations-retire.sh")
    return (f"Prove it first: add the evidence and raise {which}'s level in world/knowledge/outcomes.yaml "
            f"(check with: bash core/scripts/outcome-ledger.sh validate), or file the next proving "
            f"goal in {asp_id}. To do it anyway: {doors}, audited to world/{OVERRIDE_LEDGER}.")


def _append_override(world_dir, record: Dict[str, Any]) -> Optional[str]:
    """Audit a used override. Returns None, or a warning saying the audit row was lost."""
    try:
        from _fileops import locked_append_jsonl
        locked_append_jsonl(Path(world_dir) / OVERRIDE_LEDGER, record)
    except Exception as e:  # the override still applies; the caller surfaces the lost row
        return (f"{GATE_ID}: override applied, but its audit row was not written to "
                f"world/{OVERRIDE_LEDGER} ({type(e).__name__}: {e})")
    return None


def _lanes(outcomes: List[Dict[str, Any]], asp_id: str, queue: str, lane: str) -> List[Dict[str, Any]]:
    """Entries whose `lane` lists asp_id IN THIS QUEUE. An entry with no stated
    queue is a world entry (DEFAULT_QUEUE), so an agent-queue write matches only
    entries stating queue: agent (g-391-25, finding alpha-fec-bare-asp-id-collides)."""
    out = []
    for o in outcomes:
        if not o.get("open"):
            continue
        if o.get("queue", _ol.DEFAULT_QUEUE) != queue:
            continue
        if asp_id in o.get(lane) or []:
            out.append(o)
    return out


def empty_ledger_advisory(
        world_dir, asp_id: str = "", caller: str = "",
        agent_name: str = "", meta_dir=None) -> Optional[str]:
    """ (finding alpha-fec-empty-ledger-silent): a ledger FILE that
    parses but carries zero outcome entries is advisory, never a silent no-op.
    Returns a one-line advisory string, or None when there is no ledger, the
    ledger is unreadable, or it carries at least one entry. Callers print it as
    a warning; it never blocks and never raises.
    """
    path = _ol.ledger_path(world_dir)
    led = _ol.load(path)
    if not led["present"] or led["error"]:
        return None
    adv = _ol.empty_ledger_advisory(led)
    if not adv:
        return None
    # : the empty-ledger advisory is a non-blocking warning, not a
    # fault. It previously emitted the non-canonical decision string
    # "advisory_empty_ledger", which _gate_log coerced to "fail_open" (the
    # original kept only in extra._invalid_decision_received), so a warn-only
    # advisory read as a gate fault in gate-stats — the same coercion class
    #  records on domain-suite-gate. Emit a member of the valid set
    # with the advisory named on decision_path, the pattern
    # gates/origin_signal.py established for its auto_derive branch (rb-921).
    _gate_log(GATE_ID, "pass", caller=caller or None,
              payload=asp_id or None, agent_name=agent_name or None,
              meta_dir=meta_dir,
              extra={"gated": False, "basis": "ledger-empty",
                     "decision_path": "advisory_empty_ledger"})
    return f"{GATE_ID}: {adv}"


def evaluate_close(asp_id: str, *, world_dir, override: Optional[str] = None,
                   agent_name: str = "", meta_dir=None, caller: str = "",
                   session_id: Optional[str] = None, refresh: bool = True,
                   now: Optional[datetime] = None, source: str = "world",
                   action: str = "complete") -> Dict[str, Any]:
    """Decide whether completing (or retiring) asp_id may proceed.

    `source` is the queue the write comes from (world|agent; default world): a
    lane entry matches only when its `queue` equals it. `action` ("complete" or
    "retire") only words the refusal.

    Returns {gate, asp_id, gated, would_block, override_applied, outcomes,
    basis, warnings, message, remedy}. gated=True when the aspiration proves an
    OPEN outcome in this queue (or an unreadable ledger names it);
    would_block=True when gated and no override was given. Never raises.
    """
    result: Dict[str, Any] = {
        "gate": GATE_ID, "asp_id": asp_id, "gated": False, "would_block": False,
        "override_applied": None, "outcomes": [], "basis": "ledger-absent",
        "warnings": [], "message": None, "remedy": None,
    }
    if not asp_id or world_dir is None:
        return result
    queue = (source or "world").strip().lower()
    if queue not in _ol.VALID_QUEUES:
        queue = "world"
    path = _ol.ledger_path(world_dir)
    if refresh:
        warn = _refresh(path)
        if warn:
            result["warnings"].append(warn)
    led = _ol.load(path)
    if not led["present"]:
        return result  # inert: no ledger, nothing to prove
    if led["error"]:
        result["basis"] = "ledger-unreadable"
        named = _ol.mentions(led["raw_text"], asp_id)
        result["warnings"].append(
            f"{GATE_ID}: outcome ledger unreadable ({led['error']}); it "
            + (f"names {asp_id}, so the close is held" if named else f"does not name {asp_id}; close passed"))
        if not named:
            _gate_log(GATE_ID, "fail_open", caller=caller or None, payload=asp_id,
                      agent_name=agent_name or None, meta_dir=meta_dir,
                      extra={"gated": False, "basis": result["basis"]})
            return result
        blocking = [{"id": None, "acceptance": "", "level": None, "required_level": None,
                     "statement": f"an unreadable outcome ledger that names {asp_id} "
                                  f"(fix it: bash core/scripts/outcome-ledger.sh validate)"}]
    else:
        result["basis"] = "ledger"
        # : a present ledger with zero outcomes is advisory, not silence.
        adv = _ol.empty_ledger_advisory(led)
        if adv:
            result["warnings"].append(f"{GATE_ID}: {adv}")
        # : schema slips (bad lane ids, invalid queue) are warnings on
        # every close, never a silent ungating.
        for o in led["outcomes"]:
            for flag in o.get("flagged") or []:
                result["warnings"].append(
                    f"{GATE_ID}: outcome {o.get('id') or '?'}: {flag}")
        blocking = [_summary(o) for o in _lanes(led["outcomes"], asp_id, queue, "proven_by")]
        if not blocking:
            _gate_log(GATE_ID, "noop", caller=caller or None, payload=asp_id,
                      agent_name=agent_name or None, meta_dir=meta_dir, extra={"gated": False})
            return result
    ids = [b["id"] for b in blocking if b["id"]]
    result["gated"] = True
    result["outcomes"] = blocking
    if override:
        result["override_applied"] = override
        decision = "override"
        audit_warn = _append_override(world_dir, {
            "ts": (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S"),
            "gate": GATE_ID, "agent": agent_name or None, "session_id": session_id,
            "asp_id": asp_id, "outcome_ids": ids, "justification": override,
            "override_token": hashlib.sha1(
                override.encode("utf-8", errors="replace")).hexdigest()[:12],
            "context": {"caller": caller, "basis": result["basis"], "action": action},
        })
        if audit_warn:
            result["warnings"].append(audit_warn)
    else:
        result["would_block"] = True
        decision = "block"
        result["message"] = _message(asp_id, blocking, action)
        result["remedy"] = _remedy(asp_id, ids, action)
    _gate_log(GATE_ID, decision, caller=caller or None,
              trigger_matched=(",".join(ids) or result["basis"]),
              payload=asp_id, override_reason=override if override else None,
              agent_name=agent_name or None, meta_dir=meta_dir,
              extra={"gated": True, "outcome_ids": ids})
    return result
