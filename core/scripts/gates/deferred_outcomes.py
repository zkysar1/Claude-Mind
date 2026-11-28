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

THE LIVENESS CHECK (g-115-15631). `liveness_problems(new, old, own_id, status_of)` is the
second write check: an entry that re-defers an outcome must name a goal that can still carry
it (pending or in-progress, the closing side's live set). `evaluate` reads only the id's
SHAPE, so a typo, a goal that does not exist and a goal already closed all pass it as
addressed, and the outcome sits un-owned (g-382-59 to g-382-111, 14 h 46 min). This check
tells them apart at the write, while the closer is still there to fix it. The module stays
free of I/O: each write path hands in `status_of`, its own lookup, and a lookup that raises
is the fail-open case (guard-142): the write proceeds and a sentinel line says the check did
not run.

THE APPEND FORM (g-115-15631). A write whose value is {"append": <entry>} adds that one entry to the
stored list: `resolve_append(value, stored)` composes it and `append_problems` is its check (a malformed
entry, an entry born answered, and a repeat of an obligation the record already holds are refused). The
write path runs it while it holds the goal lock, so two goals deferring to one carrier at the same moment
both land, and neither overwrites an answer the carrier's closer is writing. The other way to add an entry,
read the list and write it back whole, loses exactly that: `validate_value` sees a DROPPED entry, and
cannot see an answer reverted to unanswered. core/scripts/goal-deferred-outcome-append.sh is the script.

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

from typing import Any, Callable, Dict, List, Optional, Tuple

from gates.closure_evidence import CARRIER_ID_RE  # type: ignore  # the goal-id grammar has one home

FIELD = "deferred_outcomes"
DISPOSITIONS = ("met", "not-met", "re-deferred")
REQUIRED_KEYS = ("from_goal", "text", "deferred_at", "deferred_by")
OPTIONAL_KEYS = ("outcome_index", "disposition", "evidence", "re_deferred_to",
                 "addressed_at", "addressed_by")
ALLOWED_KEYS = REQUIRED_KEYS + OPTIONAL_KEYS
ANSWER_KEYS = tuple(k for k in OPTIONAL_KEYS if k != "outcome_index")  # the carrier's closer sets these, never the deferrer
APPEND_KEY = "append"
EXCERPT = 120
_UNREAD = object()  # a lookup that raised: told apart from None, which means "no goal has the id"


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


def append_problems(entry: Any, stored: Any) -> List[str]:
    """What is wrong with ONE entry about to be added to the stored list. [] means it may be added.

    A new entry is an obligation, not its answer: the closer-side keys stay absent until the carrier's
    own closer sets them. A repeat of an obligation already held is refused, never stacked or merged: the
    identity is the one `validate_value` keeps entries by, so a retry that differs only in its timestamp
    is the same obligation."""
    problems = entry_problems(entry)
    if problems:
        return problems
    answered = [key for key in ANSWER_KEYS if key in entry]
    if answered:
        return [f"a new entry carries no answer yet, but this one has {answered}. The carrier's closer sets those"]
    if isinstance(stored, list):
        for held in stored:
            if isinstance(held, dict) and _identity(held) == _identity(entry):
                index = entry.get("outcome_index")
                which = f"outcome {index}" if index is not None else "this text"
                return [f"{FIELD} already holds an entry from {entry['from_goal']} ({which}). Nothing was added: "
                        f"answer that one, or add a different outcome"]
    return []


def resolve_append(value: Any, stored: Any) -> Tuple[Any, List[str]]:
    """The append form of the write: -> (the value to store, problems). [] problems means it may land.

    A value of {"append": <entry>} is not a replacement: the one entry joins the stored list. The write
    path calls this while it holds the goal lock, which is the only place the composition is atomic with the
    write. Any other value comes back as it came with no problems, and `validate_value` judges it."""
    if not (isinstance(value, dict) and APPEND_KEY in value):
        return value, []
    if set(value) != {APPEND_KEY}:
        return value, [f"an append write carries the one key '{APPEND_KEY}', got {sorted(value)}"]
    if stored is not None and not isinstance(stored, list):
        return value, [f"{FIELD} holds a {type(stored).__name__}, not a list, so an append would replace it. "
                       "Repair the record by hand"]
    problems = append_problems(value[APPEND_KEY], stored)
    if problems:
        return value, [f"append: {p}" for p in problems]
    return list(stored or []) + [value[APPEND_KEY]], []


def liveness_problems(new: Any, old: Any, own_id: str,
                      status_of: Callable[[str], Optional[str]]) -> Tuple[List[str], List[str]]:
    """The write check on `re_deferred_to`: -> (problems, notes). [] problems means the write may land.

    Only an entry this write ADDS or CHANGES is looked up, so an unrelated write to the field
    never trips over a target that closed since its entry was accepted. `status_of(goal_id)`
    returns that goal's status, or None when no goal has the id, and may raise when it cannot
    look. A lookup that raised, or the live set being unreadable, is never a refusal
    (guard-142): the entry passes and `notes` carries the sentinel the caller logs, so a
    check that did not run does not read as one that passed. An entry with no goal-id-shaped
    target, or one naming this goal itself, has nothing to look up: `evaluate` names both.
    """
    try:
        from gates.residual_work import ACTIVE_STATUSES  # the live set has one definition
    except Exception as e:  # our own fault: never a refusal (guard-142)
        return [], [f"re_deferred_to liveness NOT CHECKED, the live statuses could not be read ({str(e)[:80]}); "
                    "the write proceeds"]
    if not isinstance(new, list):
        return [], []
    try:
        stored = {_identity(e): e for e in old if isinstance(e, dict)} if isinstance(old, list) else {}
    except TypeError:  # a stored entry with an unhashable identity: nothing to compare, so each re-deferral is looked up
        stored = {}
    problems: List[str] = []
    notes: List[str] = []
    looked: Dict[str, Any] = {}
    for number, entry in enumerate(new, start=1):
        if not isinstance(entry, dict) or entry.get("disposition") != "re-deferred":
            continue
        target = entry.get("re_deferred_to")
        if not _is_goal_id(target) or target == own_id:
            continue
        before = stored.get(_identity(entry)) or {}
        if before.get("disposition") == "re-deferred" and before.get("re_deferred_to") == target:
            continue
        if target not in looked:
            try:
                looked[target] = status_of(target)
            except Exception as e:  # our own fault: never a refusal (guard-142)
                looked[target] = _UNREAD
                notes.append(f"re_deferred_to liveness NOT CHECKED for {target}, its lookup failed "
                             f"({type(e).__name__}: {str(e)[:80]}); the write proceeds")
        status = looked[target]
        if status is _UNREAD or status in ACTIVE_STATUSES:
            continue
        what = ("names no goal in the world or agent queue" if status is None
                else f"is {status}, which is not live (pending or in-progress)")
        problems.append(
            f"entry {number}: re_deferred_to {target} {what}, so nothing owns this outcome. Name a live "
            f"goal that carries it, or answer the entry not-met with its evidence")
    return problems, notes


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


def remedy_lines(goal_id: str, source: str = "world") -> List[str]:
    """The commands that answer every entry on a carrier, one per line. refusal_text prints them
    under the completion refusal and the verify pre-flight under its FAIL line: one home."""
    return [
        "Address every entry on THIS goal's record, then retry the close:",
        f"  1. Read the whole list: bash core/scripts/aspirations-query.sh --goal-field goal_id {goal_id} --full",
        f"  2. Write it back whole, each entry given its disposition (a list that drops an entry is refused):",
        f"     bash core/scripts/aspirations-update-goal.sh --source {source} {goal_id} {FIELD} '<the full list as one JSON array>'",
        '       met         -> "disposition": "met", "evidence": "<measured value. Source: ...>"',
        '       not-met     -> "disposition": "not-met", "evidence": "<what is missing, and why this goal closes anyway>"',
        '       re-deferred -> "disposition": "re-deferred", "re_deferred_to": "g-NNN-NN"',
    ]


def unaddressed_lines(result: Dict[str, Any]) -> List[str]:
    """One line per unaddressed entry of an evaluate() result. refusal_text prints them under the
    completion refusal and the verify pre-flight lists them as its findings: one home."""
    return [f"entry {r['entry']}: from {r.get('from_goal')} outcome {r.get('outcome_index')}: "
            f"{r['reason']}. \"{r.get('text', '')}\"" for r in result["unaddressed"]]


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
        rows = [f"  {line}" for line in unaddressed_lines(result)]
    return "\n".join([head] + rows + [""] + remedy_lines(goal_id, source))
