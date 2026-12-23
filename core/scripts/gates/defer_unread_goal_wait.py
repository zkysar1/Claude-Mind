"""Defer-unread-goal-wait: refuse a precondition_unmet defer that waits on a live
goal in words nothing reads (g-378-19518).

THE DEFECT. A `precondition_unmet:` defer whose text names another goal as the
thing it waits for records the wait only in prose. When that goal closes,
nothing releases the deferring goal:

- precondition-defer-recheck clears a precondition_unmet defer only when the
  goal's stored preconditions all pass AND every goal id in the text is covered
  by one of them (`_uncovered_gate_refs`, g-115-10231). An id no stored
  precondition names stops that clear for good (guard-8005).
- defer-recheck clears a defer only when every goal id its dependency extractor
  reads ("depends on:", "blocked on", "awaiting", "until", "<id> completes",
  "gated on ...") has completed. An id written any other way is invisible to it.
- the selector's defer arm re-offers the goal only when the defer clock
  (defer_reason_timeout_hours from defer_reason_set_at) runs out: days after the
  named goal closed, or while it is still open.

Measured 2026-12-21 08:45Z over the live stores: 119 precondition_unmet defers,
5 of this shape, 4 of them real waits (stored as goal_completed_after by hand)
and 1 narration (an id named as the parent that carries the instructions).

THE RULE. Refuse a precondition_unmet defer_reason that names a goal which is
  (a) not the goal itself,
  (b) not covered by a stored precondition: `_uncovered_gate_refs`, the SAME
      function precondition-defer-recheck calls, on the same pre-filtered list
      (dict entries carrying a "type"),
  (c) not read by defer-recheck: `_extract_dep_ids`, the SAME function
      defer-recheck calls, and
  (d) live: found in a live store with a status outside
      `_dependency_graph.TERMINAL_STATUSES`,
on a goal with no future deferred_until (`_deferred_until`, the selector's own
test: while that date holds the goal the selector's time gate decides, and none
of the fixes below would release it sooner). The date judged is the one this
write LEAVES: `gates.defer_date.regate`, the call both update-goal writers make
on a defer_reason write (guard-7967), so a future date the new text pairs counts.
This gate runs before that write, and judging the stored record alone refused a
correctly dated defer (g-395-16's text pairs its own date; guard-4951).

The refusal names the three structured forms: store a goal_completed_after
precondition first, then resend (goal-precondition-set.sh, guard-8005); or drop
the defer and set blocked_by (guard-6734); or word the wait "depends on: <id>".
An id that is only mentioned is rephrased away or sent with --force-defer
(X-Mind-Force-Defer), which the daemon logs as an override row.

FAIL-OPEN BY CONTRACT. No goal record: not judged. A parser that cannot load, or
a status lookup that raises: allowed, with a skip reason carrying "failed
internally", which the daemon labels fail_open. An id no live store holds
(archived, or mistyped) is not judged here; defer_target_existence reports it.

PURE. No env reads and no paths of its own: the caller passes the goal record
and a status lookup. The two sweep scripts are loaded once by path (their file
names are hyphenated), the way gates/defer_target_existence.py loads
defer-recheck.py. The deny message is built by concatenation (guard-3803).
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from _dependency_graph import TERMINAL_STATUSES  # noqa: E402
from _deferred_until import has_future_deferred_until  # noqa: E402
from gates.defer_date import regate  # noqa: E402

__all__ = ["evaluate", "GATE_ID", "MESSAGE_PREFIX", "PREFIX_SKIP"]

GATE_ID = "defer-unread-goal-wait"
MESSAGE_PREFIX = "[defer-unread-goal-wait]"
# The daemon's _log_gate_verdict labels a skip starting "defer does not carry" a noop.
PREFIX_SKIP = "defer does not carry the precondition_unmet prefix"
NO_RECORD_SKIP = "no goal record to read stored preconditions from; not judged"
_PREFIX_RE = re.compile(r"^\s*precondition_unmet\s*:", re.IGNORECASE)

_UNCOVERED = None


def _uncovered_refs():
    """Memoized `_uncovered_gate_refs` from precondition-defer-recheck.py, or None."""
    global _UNCOVERED
    if _UNCOVERED is None:
        try:
            path = _SCRIPTS_DIR / "precondition-defer-recheck.py"
            spec = importlib.util.spec_from_file_location(
                "_pdr_uncovered_gate_refs", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _UNCOVERED = mod._uncovered_gate_refs
        except Exception:
            _UNCOVERED = False
    return _UNCOVERED or None


def _dep_reader():
    """defer-recheck's own `_extract_dep_ids` (memoized by the sibling gate), or None."""
    try:
        from gates.defer_target_existence import _extractor
        return _extractor()
    except Exception:
        return None


def _message(goal_id: str, waits) -> str:
    ids = ", ".join(waits)
    one = len(waits) == 1
    return (MESSAGE_PREFIX + " REFUSED: this precondition_unmet defer waits on " + ids
            + " in words nothing reads, so nothing releases " + goal_id + " when "
            + ("it closes" if one else "they close")
            + ": no stored precondition names " + ("it" if one else "them")
            + " and the defer-recheck sweep cannot read the wording, which leaves only"
            + " the defer clock. Use one of: (1) store the wait FIRST, then resend this"
            + " defer: goal-precondition-set.sh " + goal_id
            + " with a goal_completed_after entry on each id (guard-8005);"
            + " (2) drop the defer and set blocked_by to the id(s) (guard-6734);"
            + " (3) word the wait as 'depends on: <id>', which defer-recheck clears"
            + " when the id completes. A recurring goal never completes (it returns to"
            + " pending after each run), so on one only (1) clears: it reads the"
            + " goal's last run. If the wait is a date, set deferred_until, or put the"
            + " date after 'until', 'after' or 'not before' (never 'by', 'due' or"
            + " 'net'): the date then pairs as deferred_until and holds the goal."
            + " If an id is only mentioned, not waited on:"
            + " rephrase without it, or resend with --force-defer \"<why>\".")


def evaluate(goal_id: str, text: Any, *, goal_record: Any = None,
             status_of: Optional[Callable[[str], Optional[str]]] = None,
             now=None) -> Dict[str, Any]:
    """Judge one defer_reason write. Returns a verdict dict; never raises.

    `named` lists the ids the text names that no stored precondition covers (a
    non-empty list is a matched trigger), `exempt` maps each id let through to
    why, `waits` lists the ids the refusal is about.
    """
    out: Dict[str, Any] = {"refuse": False, "gate": GATE_ID, "named": [],
                           "waits": [], "exempt": {}, "skip_reason": None,
                           "message": None}
    try:
        if not isinstance(text, str) or not _PREFIX_RE.match(text):
            out["skip_reason"] = PREFIX_SKIP
            return out
        if not isinstance(goal_record, dict):
            out["skip_reason"] = NO_RECORD_SKIP
            return out
        uncovered = _uncovered_refs()
        reader = _dep_reader()
        if uncovered is None or reader is None:
            out["skip_reason"] = ("unread-goal-wait parsers failed internally to load;"
                                  " allowed")
            return out
        pcs = (goal_record.get("verification") or {}).get("preconditions") or []
        struct_pcs = [p for p in pcs if isinstance(p, dict) and "type" in p]
        named = list(uncovered(text, struct_pcs, goal_id))
        out["named"] = named
        if not named:
            return out  # names no other goal, or a stored precondition covers each
        read = {str(g).lower() for g in (reader(text) or [])}
        candidates = []
        for gid in named:
            if gid.lower() in read:
                out["exempt"][gid] = "read by defer-recheck"
            else:
                candidates.append(gid)
        if not candidates:
            return out
        if has_future_deferred_until(goal_record, now=now):
            for gid in candidates:
                out["exempt"][gid] = "a future deferred_until holds the goal"
            return out
        paired = regate(goal_record.get("deferred_until"), text, now=now)["deferred_until"]
        if has_future_deferred_until({"deferred_until": paired}, now=now):
            for gid in candidates:
                out["exempt"][gid] = "the defer's own date pairs a future deferred_until"
            return out
        if status_of is None:
            out["skip_reason"] = ("no goal status lookup supplied; unread-goal-wait"
                                  " failed internally; allowed")
            return out
        waits = []
        for gid in candidates:
            status = status_of(gid.lower())
            if not status:
                out["exempt"][gid] = "not in a live store"
            elif status in TERMINAL_STATUSES:
                out["exempt"][gid] = "terminal: " + str(status)
            else:
                waits.append(gid)
        out["waits"] = waits
        if waits:
            out["refuse"] = True
            out["message"] = _message(goal_id, waits)
        return out
    except Exception as exc:  # fail OPEN: a gate that cannot run must not block
        out.update({"refuse": False, "waits": [], "message": None,
                    "skip_reason": ("unread-goal-wait check failed internally ("
                                    + type(exc).__name__ + "); allowed")})
        return out
