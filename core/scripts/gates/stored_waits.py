"""Stored waits: retire the ones a claim has crossed, cap the live ones ().

THE DEFECT. A Body that releases a goal while a named gate is shut stores that gate as a
predicate in verification.preconditions (goal-precondition-set.sh, the one writer). Nothing ever
took one out. g-370-09 carried 19 of them in a 39.7 KB verification block going back to
2026-11-16: every one is evaluated at every selection (a command_succeeds wait runs its command),
every one rides every claim response, and the claim-time size warning counted neither. rb-5345: a
gate that only accumulates becomes a ratchet, so the clear ships in the same change as the gate.

THE MARK. The writer stamps each wait it stores with stored_at, naive UTC, the format of every
timestamp in a goal record. A precondition a goal was FILED with, or one hand-written into
verification, carries no stamp and may be a standing condition (a host pin, a curriculum gate), so
only a stamped entry is ever retired. Measured 2026-12-12 over the 645 open goals: 616 dict entries,
none with this key.

THE RETIRE (retire_spent). A stamped wait is SPENT once its goal has been claimed after the wait
was stored: the selector withholds a goal whose stored wait is unmet, so the claim could be granted
only once the wait held. The daemon retires it in the write that ends that claim (release,
complete-by, a terminal status), under the goal's own lock, and never runs a command to do it: a
write path has no business evaluating one, and the selector already did. Never retired:
  * an entry with no stamp, or with no id to name it in a report;
  * a wait with selector_skip, which the selector never evaluates, so a claim proves nothing about it;
  * a box_local wait, whose verdict is one box's or agent's: a claim elsewhere proves nothing about
    it, so it is retired only by id (g-306-839);
  * a wait stored at or after the claim's start, i.e. DURING the claim being ended (a Body stores
    its gate before it releases): it has not been crossed. It stays one stored during the claim when
    the session that holds the goal renews it: carry_over marks it carried_at (g-353-13847);
  * a wait whose time limit (net_at, gates/net_backoff.py) had passed when the claim began: the claim
    may rest on the limit alone, so the wait has not been crossed either (g-353-13847). It goes when
    the claim stored a wait on an event itself (no pin, no plain clock, no guard with no_limit): the
    claimer was told what nobody had seen, and the new wait takes its place, also that of one the goal
    was filed with. Kept beside the new one it would hold the goal back when the new wait opens, and
    every hand-back would add one more. A clock says only when to look again and a guard only what else
    has to end, so the event waited for stays beside them.

THE CAP (evaluate_cap). The config key stored_waits.max_per_goal bounds the LIVE entries, which is
everything in preconditions that is not spent. It is INTRODUCED-ONLY, the shape gates.paid_probe
uses: a write is refused only when it leaves the goal with more live entries than the cap AND more
than it held, so a goal already over the cap can still be edited, shrunk and cleaned, and nothing is
evicted to make room (a cap that silently decides what to drop also decides the victim, guard-3936).
The refusal names the live ids and the way out.

Pure: no I/O, no clock, no config read. A caller hands in claimed_at and the cap. No try/except
anywhere (guard-3803): a handler that wraps a deny message turns a bug in composing it into an
approval. The daemon and the writer wrap the CALL, never the composition.

Public API:
    stamp(entry, now) -> dict
    is_crossed(entry, claimed_at) -> bool
    is_spent(entry, claimed_at) -> bool
    retire_spent(verification, claimed_at) -> (verification, [retired ids])
    live_entries(verification, claimed_at) -> list
    cap_from_config(cfg) -> int | None
    evaluate_cap(old_verification, new_verification, cap, claimed_at=None, goal_id=None) -> dict
    review_since(record, goal_id, waits_on) -> str | None
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from gates.net_backoff import NET_AT, guard_reason, parse_ts, waits_on_event  # a wait's limit ()

#: The key the writer sets on every wait it stores.
STAMP = "stored_at"

#: The key goal-precondition-set.py sets when the wait it stores was UNMET at store time
#: (). A wait that already passed when stored is not a gate: it withholds nothing
#: and the sweep's age floor is the only thing holding the goal, so a satisfied wait sits
#: up to --max-age-hours before the sweep may look. The writer stamps this key ONLY on the
#: unmet-at-store case, and precondition-defer-recheck.py reads it to give those goals a
#: short floor instead. It is a writer mark, never caller content, so every equality rule
#: that compares what a caller gave ignores it (stored_at and held_since do the same).
UNMET_AT_STORE = "unmet_at_store"

#: The daemon's mark on a wait stored during a claim that the same session has renewed since: the start of the
#: renewed claim. stored_at stays what it was: a review_verdict wait counts its answers from there.
CARRIED_AT = "carried_at"

#: Where the cap lives in core/config/aspirations.yaml.
CONFIG_SECTION = "stored_waits"
CONFIG_KEY = "max_per_goal"

#: How many live ids a refusal spells out before it says "and N more".
_LISTED_IDS = 8


def stamp(entry: Dict[str, Any], now: str) -> Dict[str, Any]:
    """A copy of the entry marked as stored at now (an ISO string the caller also writes)."""
    out = dict(entry)
    out[STAMP] = now
    return out


def _name(entry: Any) -> Optional[str]:
    """The entry's id when it has a usable one, else None."""
    if isinstance(entry, dict):
        pid = entry.get("id")
        if isinstance(pid, str) and pid.strip():
            return pid
    return None


def _stored(entry: Dict[str, Any]) -> Any:
    """When the wait was stored, as a claim sees it: its stamp, or the renewal that carried it along."""
    stored, carried = parse_ts(entry.get(STAMP)), parse_ts(entry.get(CARRIED_AT))
    return max(stored, carried) if stored and carried else stored


def is_crossed(entry: Any, claimed_at: Any) -> bool:
    """True for a stamped, named wait stored strictly before the claim that is ending, unless its time
    limit had passed by then: that claim does not show that the wait held (g-353-13847)."""
    if _name(entry) is None or entry.get("selector_skip"):
        return False
    stored, claimed = _stored(entry), parse_ts(claimed_at)
    if stored is None or claimed is None or stored >= claimed:
        return False
    limit = parse_ts(entry.get(NET_AT))
    return limit is None or limit > claimed


def is_spent(entry: Any, claimed_at: Any) -> bool:
    """True for a crossed wait the claim's end may retire: its verdict holds for every box.

    A box_local wait (the JSON boolean true; any other value is ignored) is crossed but never
    spent: its verdict is one box's or agent's, so it is retired only by id (g-306-839).
    """
    return is_crossed(entry, claimed_at) and entry.get("box_local") is not True


def carry_over(verification: Any, claimed_at: Any, now: str) -> None:
    """The session that holds the goal claims it again, so its claim now begins at now: mark (in place) each wait
    stored during the claim so far, else the release would retire it as one stored before the claim."""
    began = parse_ts(claimed_at)
    for entry in _entries(verification):
        stored = _stored(entry) if _name(entry) else None
        if began is not None and stored is not None and stored >= began:
            entry[CARRIED_AT] = now


def review_since(record: Dict[str, Any], goal_id: str, waits_on: str) -> Optional[str]:
    """From when a verdict answers the review wait that goal_id stores on the goal waits_on: the moment its own
    review was asked for (close-review-gate.py stamps review_requested), else the start of its claim. A claim
    that was renewed starts later than the request, and a verdict given in between was not counted (g-353-13854)."""
    asked = record.get("review_requested") if waits_on == goal_id else None
    return asked or record.get("claimed_at")


def _entries(verification: Any) -> List[Any]:
    pcs = verification.get("preconditions") if isinstance(verification, dict) else None
    return list(pcs) if isinstance(pcs, list) else []


def _split(verification: Any, claimed_at: Any) -> Tuple[List[Any], List[Any]]:
    """(the entries the claim's end retires, the entries that stay). Retired: the spent waits, and the waits on
    an event whose time limit had passed when the claim began, once the claim stored a wait on an event itself."""
    entries, claimed = _entries(verification), parse_ts(claimed_at)
    stored = [_stored(e) for e in entries if _name(e) and waits_on_event(e) and not guard_reason(e)]
    replaced = claimed is not None and any(t is not None and t >= claimed for t in stored)

    def goes(entry: Any) -> bool:
        limit = parse_ts(entry.get(NET_AT)) if replaced and _name(entry) and waits_on_event(entry) else None
        return is_spent(entry, claimed_at) or (limit is not None and limit <= claimed)

    return [e for e in entries if goes(e)], [e for e in entries if not goes(e)]


def retire_spent(verification: Any, claimed_at: Any) -> Tuple[Any, List[str]]:
    """The verification without its spent waits, and their ids in stored order.

    Nothing spent returns the input object itself and no ids, so a caller can tell "nothing to
    write" from "wrote the same thing". The input is never mutated; every key beside
    preconditions, and every entry that stays, is carried over as it was.
    """
    spent, live = _split(verification, claimed_at)
    if not spent:
        return verification, []
    return {**verification, "preconditions": live}, [e["id"] for e in spent]


def live_entries(verification: Any, claimed_at: Any = None) -> List[Any]:
    """Every precondition entry that is not spent (a string entry counts: it takes room too)."""
    return _split(verification, claimed_at)[1]


def cap_from_config(cfg: Any) -> Optional[int]:
    """stored_waits.max_per_goal from a parsed aspirations.yaml: a positive int, else None.

    None means "no cap is enforced" (an unreadable or absent setting). It is never a default:
    the one value lives in the config, and a test pins that the shipped config yields one.
    """
    section = cfg.get(CONFIG_SECTION) if isinstance(cfg, dict) else None
    cap = section.get(CONFIG_KEY) if isinstance(section, dict) else None
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
        return None
    return cap


def _listing(live: List[Any]) -> str:
    shown = []
    for entry in live[:_LISTED_IDS]:
        name = _name(entry)
        if name is None:
            shown.append("(unnamed entry)")
            continue
        at = entry.get(STAMP)
        shown.append(name[:80] + (" stored " + at.strip()[:19] if isinstance(at, str) and at.strip() else ""))
    more = len(live) - len(shown)
    return "; ".join(shown) + (" and " + str(more) + " more" if more > 0 else "")


def evaluate_cap(old_verification: Any, new_verification: Any, cap: Optional[int],
                 claimed_at: Any = None, goal_id: Optional[str] = None) -> Dict[str, Any]:
    """Decide whether the write that turns old into new grows the goal past the cap.

    Refuses only when live(new) > cap AND live(new) > live(old) (introduced-only). Every branch
    sets decision_path (guard-502). The message is built by CONCATENATION (guard-3803).
    """
    live_old = live_entries(old_verification, claimed_at)
    live_new = live_entries(new_verification, claimed_at)
    result: Dict[str, Any] = {"refuse": False, "message": None, "cap": cap,
                              "live_old": len(live_old), "live_new": len(live_new),
                              "ids": [n for n in (_name(e) for e in live_new) if n is not None],
                              "decision_path": "no-cap"}
    if cap is None:
        return result
    if len(live_new) <= cap:
        result["decision_path"] = "within-cap"
        return result
    if len(live_new) <= len(live_old):
        result["decision_path"] = "not-grown"
        return result
    where = str(goal_id) if goal_id else "<goal-id>"
    result["refuse"] = True
    result["decision_path"] = "cap-exceeded"
    result["message"] = (
        "stored_wait_cap: " + where + " would carry " + str(len(live_new)) + " live stored waits against a cap of "
        + str(cap) + " (core/config/aspirations.yaml stored_waits.max_per_goal); it carries " + str(len(live_old))
        + " now. NOTHING WAS WRITTEN. Live: " + _listing(live_new) + ". A wait a claim has crossed is retired by "
        + "the next release or close of that claim (a box_local one only by id). One that has already passed can go now: "
        + "bash core/scripts/goal-precondition-set.sh " + where + " --retire-id <id> (once per id). To re-arm a "
        + "gate, store it under the id it already has: the same id replaces in place and adds nothing."
    )
    return result
