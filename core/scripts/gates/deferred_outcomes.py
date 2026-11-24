"""Deferred-outcomes completion gate ().

A goal that closes with an outcome it could not measure pushes that outcome into
a later goal, the CARRIER. The closing side is already gated: a `NOT MET ...
deferred to <goal-id>` row must name a live goal (closure_evidence.py, g-375-162).
The carrier side was not. Nothing on the carrier counted what it now owed, and
nothing made it answer for it before it closed.

Measured. 2026-09-26, a pilot-run carrier (g-377-16): three closed goals
(g-377-07, g-377-12, g-377-15) had pushed 7 residual outcomes into it as prose
markers appended to its progress_note. Its own verification.outcomes never grew,
so no check at its close could see them. 2026-10-30 (g-382-59 deferring to
g-382-111): the carrier closed on unrelated work and the deferred edit sat
un-owned for 14 h 46 min (g-115-13725 holds the closing-side half of that).

THE FIELD. `deferred_outcomes` on the CARRIER goal: a list of entries, written
when a goal defers an outcome to it (schema:
goal-schemas.md, "Deferred Outcomes", g-115-11058). An entry is
UNADDRESSED until the carrier's own closer gives it a disposition: `met` (with
evidence), `not-met` (with what is missing), or `re-deferred` (to a named goal).

THE GATE (g-115-11058). `evaluate(goal)` is the completion check: status -> completed on a
goal that carries an unaddressed entry is refused. `validate_value(new, old)` is
the write check on the field itself, so the completion check never reads
garbage and an entry cannot be dropped to get past it.

NO OVERRIDE FLAG, ON PURPOSE. The remedy is data: set the entry's disposition
(`not-met` with its evidence is always available), then retry the close. A flag
would be a second remedy to plumb through iteration-close.sh, and a remedy a
refusal names but the close wrapper cannot carry is a dead end (exp-g-335-1216,
the residual-work gate's --override-residual).

Pure functions, no I/O. The daemon (mind_api/src/endpoints/aspirations_write.py,
the LIVE path) and the CLI mirror (core/scripts/aspirations.py cmd_update_goal)
import this one module, so the two cannot disagree (guard-742, guard-2323).
Recurring goals are not checked: they complete per cycle, not once.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from gates.closure_evidence import CARRIER_ID_RE  # type: ignore  # the goal-id grammar has one home

FIELD = "deferred_outcomes"
DISPOSITIONS = ("met", "not-met", "re-deferred")
REQUIRED_KEYS = ("from_goal", "text", "deferred_at", "deferred_by")
OPTIONAL_KEYS = ("outcome_index", "disposition", "evidence", "re_deferred_to",
                 "addressed_at", "addressed_by")
ALLOWED_KEYS = REQUIRED_KEYS + OPTIONAL_KEYS
EXCERPT = 120


def _is_goal_id(value: Any) -> bool:
    return isinstance(value, str) and CARRIER_ID_RE.fullmatch(value) is not None


def _blank(value: Any) -> bool:
    return not isinstance(value, str) or not value.strip()


def _identity(entry: Dict[str, Any]) -> tuple:
    """What makes two entries the same obligation: the goal it came from and which
    of that goal's outcomes (the text, when the deferral had no outcome index)."""
    index = entry.get("outcome_index")
    return (entry.get("from_goal"), index if index is not None else entry.get("text"))


def entry_problems(entry: Any) -> List[str]:
    """What is malformed about ONE entry. Shape only: says nothing about its disposition."""
    if not isinstance(entry, dict):
        return [f"is a {type(entry).__name__}, not an object"]
    problems: List[str] = []
    unknown = sorted(set(entry) - set(ALLOWED_KEYS))
    if unknown:
        problems.append(f"unknown key(s) {unknown} (allowed: {list(ALLOWED_KEYS)})")
    for key in REQUIRED_KEYS:
        if _blank(entry.get(key)):
            problems.append(f"{key} is missing or empty")
    from_goal = entry.get("from_goal")
    if not _blank(from_goal) and not _is_goal_id(from_goal):
        problems.append(f"from_goal {from_goal!r} is not a goal id")
    index = entry.get("outcome_index")
    if index is not None and not (isinstance(index, int) and not isinstance(index, bool) and index >= 1):
        problems.append(f"outcome_index {index!r} must be a 1-based integer or null")
    disposition = entry.get("disposition")
    if disposition is not None and disposition not in DISPOSITIONS:
        problems.append(f"disposition {disposition!r} is not one of {list(DISPOSITIONS)}")
    return problems


def validate_value(new: Any, old: Any = None) -> List[str]:
    """The write check for the field itself. [] means the write may land.

    `old` is the stored value. A write that omits an entry the record already holds
    is refused: an obligation is answered by giving it a disposition, never removed.
    """
    if new is None:
        new = []
    if not isinstance(new, list):
        return [f"{FIELD} must be a list of entry objects, got {type(new).__name__}"]
    problems = [f"entry {i}: {p}" for i, entry in enumerate(new, start=1) for p in entry_problems(entry)]
    if problems:
        return problems
    kept = {_identity(entry) for entry in new}
    if isinstance(old, list):
        for entry in old:
            if isinstance(entry, dict) and _identity(entry) not in kept:
                problems.append(
                    f"the entry from {entry.get('from_goal')} (outcome {entry.get('outcome_index')}) is "
                    f"missing from the new list. Entries are never removed: give it a disposition instead")
    return problems


def _unaddressed_reason(entry: Dict[str, Any], own_id: str) -> Optional[str]:
    disposition = entry.get("disposition")
    if disposition not in DISPOSITIONS:
        return "no disposition yet"
    if disposition == "met" and _blank(entry.get("evidence")):
        return "met needs evidence: the measured value and where it came from"
    if disposition == "not-met" and _blank(entry.get("evidence")):
        return "not-met needs evidence: what is missing, and why this goal closes anyway"
    if disposition == "re-deferred":
        target = entry.get("re_deferred_to")
        if not _is_goal_id(target):
            return "re-deferred needs re_deferred_to: the goal that now carries it"
        if target == own_id:
            return "re-deferred to this goal itself"
    return None


def evaluate(goal: Dict[str, Any]) -> Dict[str, Any]:
    """The completion check. would_block is True when the goal holds an unaddressed entry."""
    result: Dict[str, Any] = {"would_block": False, "decision_path": "no-entries",
                              "entry_count": 0, "unaddressed": []}
    entries = goal.get(FIELD) if isinstance(goal, dict) else None
    if entries is None or entries == []:
        return result
    if goal.get("recurring"):
        result["decision_path"] = "recurring-skip"
        return result
    if not isinstance(entries, list):
        result.update(would_block=True, decision_path="malformed",
                      problem=f"{FIELD} is a {type(entries).__name__}, not a list of entries")
        return result
    own_id = str(goal.get("id") or "")
    result["entry_count"] = len(entries)
    for number, entry in enumerate(entries, start=1):
        shape = entry_problems(entry)
        reason = "; ".join(shape) if shape else _unaddressed_reason(entry, own_id)
        if reason:
            row: Dict[str, Any] = {"entry": number, "reason": reason}
            if isinstance(entry, dict):
                row.update(from_goal=entry.get("from_goal"), outcome_index=entry.get("outcome_index"),
                           text=str(entry.get("text") or "")[:EXCERPT])
            result["unaddressed"].append(row)
    result["would_block"] = bool(result["unaddressed"])
    result["decision_path"] = "unaddressed" if result["would_block"] else "all-addressed"
    return result


def refusal_text(goal_id: str, result: Dict[str, Any], source: str = "world") -> str:
    """The refusal both write paths print. It names the remedy as commands that exist."""
    if result.get("decision_path") == "malformed":
        head = (f"BLOCKED: closing {goal_id} as 'completed' but {result['problem']}. "
                f"Nothing on this write landed.")
        rows = []
    else:
        count = len(result["unaddressed"])
        head = (f"BLOCKED: closing {goal_id} as 'completed' while its {FIELD} field holds {count} "
                f"unaddressed entr{'y' if count == 1 else 'ies'} of {result['entry_count']}. "
                f"Another goal pushed that verification into this one; it is owed here. "
                f"Nothing on this write landed.")
        rows = [f"  entry {r['entry']}: from {r.get('from_goal')} outcome {r.get('outcome_index')}: "
                f"{r['reason']}. \"{r.get('text', '')}\"" for r in result["unaddressed"]]
    fix = [
        "Address every entry on THIS goal's record, then retry the close:",
        f"  1. Read the whole list: bash core/scripts/aspirations-query.sh --goal-field goal_id {goal_id} --full",
        f"  2. Write it back whole, each entry given its disposition (a list that drops an entry is refused):",
        f"     bash core/scripts/aspirations-update-goal.sh --source {source} {goal_id} {FIELD} '<the full list as one JSON array>'",
        '       met         -> "disposition": "met", "evidence": "<measured value. Source: ...>"',
        '       not-met     -> "disposition": "not-met", "evidence": "<what is missing, and why this goal closes anyway>"',
        '       re-deferred -> "disposition": "re-deferred", "re_deferred_to": "g-NNN-NN"',
    ]
    return "\n".join([head] + rows + [""] + fix)
