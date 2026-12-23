"""Change since the last reading, for the advisory ratchet lanes ().

A ratchet records a count against a baseline that only shrinks, so its REGRESSED line says
how far the count sits above that baseline and never whether it moved since the last time
this box looked: a regression that worsened overnight and one unchanged for two weeks print
the same shape. This module answers that from the history the lane already keeps, with no
new field beside `baseline` and no goal id in the output.

WHY PER BOX. The merged history interleaves every box's readings, and a metric whose
population differs per box (goal counts, stalled goals) reads differently on each, so the
newest row in the list is often another box's and comparing against it would report a
population difference as a change. A row counts as this box's only when it carries this
box's `hostname`, which makes the comparison one between two readings of the same population.

WHY ROWS AND NOT A FIELD BESIDE `baseline`. coordination_merge.merge_audit_baselines takes
`baseline` by MIN, `history` by content-union and every other key whole from one side
(core/config/conventions/audit-baselines.md, "Merge across boxes"). A key inside a history
row is part of that row's content and survives the union untouched. A key beside `baseline`
can disagree with the MIN baseline it sits next to.

The lookup never relies on position: the union sorts by canonical content, not by time, so
the newest row of this box is found by `recorded_at`.
"""
from __future__ import annotations

import os
import socket
from datetime import datetime

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%S"

# Breakdown keys that say WHERE a reading was taken, never WHAT it read. They move with every
# commit (`head`) or edit (`dirty`, `untracked`), so comparing them would make every run on a
# working checkout look like news. They stay in the row, which is how a floor traces to a tree.
PROVENANCE_KEYS = frozenset({"head", "dirty", "untracked"})


def box_name() -> str:
    """The host a history row is attributed to (the expression the census lane used inline)."""
    return os.environ.get("HOSTNAME") or socket.gethostname()


def _age(previous_at: str, now_at: str):
    """'1h22m' style age between two naive stamps, or None when either will not parse."""
    try:
        seconds = int((datetime.strptime(str(now_at)[:19], STAMP_FORMAT)
                       - datetime.strptime(str(previous_at)[:19], STAMP_FORMAT)).total_seconds())
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d{hours}h"
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m"
    return f"{seconds}s"


def _newest(mine: list) -> dict:
    """The newest row of `mine` (this box's rows, each with a recorded_at).

    Tie-break is the LAST list position among rows sharing the max recorded_at, not the
    first: `max` with a key returns the first maximal element, so two rows stamped in the
    same second would resolve by list order and the newest-reading lookup would be
    position-dependent. The merge that feeds these histories sorts by canonical content,
    so a position tie carries no time meaning — but a tie must still resolve the SAME way
    on every call, or a run whose stamp collides with its predecessor's reads the wrong
    row as its predecessor and suppresses a genuine change (or writes a redundant one).
    """
    best, best_key = mine[0], str(mine[0]["recorded_at"])
    for row in mine[1:]:
        key = str(row["recorded_at"])
        if key >= best_key:   # >= keeps the LAST tied row: deterministic on ties
            best, best_key = row, key
    return best


def since_last_reading(history, current: int, host: str, now_at: str) -> dict:
    """Compare `current` with this box's newest earlier reading in `history`.

    Call it INSIDE the lane's lock and BEFORE the new row is appended, so the row being
    written is never its own predecessor. Lower is better, as for every baseline in the file.

    Returns {"state": "none" | "unchanged" | "worsened" | "improved", "host", "current",
    "rows", "unattributed"} plus "previous", "previous_at", "delta" and "age" when a
    reading of this box exists. `unattributed` counts rows with no hostname: they predate
    the attribution and cannot be matched to any box.
    """
    rows = [r for r in (history or []) if isinstance(r, dict)]
    mine = [r for r in rows
            if r.get("hostname") == host and r.get("recorded_at")
            and isinstance(r.get("drift_total"), int)
            and not isinstance(r.get("drift_total"), bool)]
    out = {"state": "none", "host": host, "current": current, "rows": len(rows),
           "unattributed": sum(1 for r in rows if not r.get("hostname"))}
    if not mine:
        return out
    last = _newest(mine)
    previous = last["drift_total"]
    out.update(previous=previous, previous_at=str(last["recorded_at"]),
               age=_age(last["recorded_at"], now_at), delta=current - previous)
    out["state"] = ("unchanged" if current == previous
                    else "worsened" if current > previous else "improved")
    return out


def _parse(at):
    """Naive stamp -> datetime, or None when it will not parse."""
    try:
        return datetime.strptime(str(at)[:19], STAMP_FORMAT)
    except (TypeError, ValueError):
        return None


def _content_breakdown(breakdown):
    """A breakdown without the provenance keys — what a reading READ, not where ().

    head, dirty and untracked say which checkout was read, not what it held, and move with
    every commit, so two readings of the same population on different checkouts differ only
    in these keys. None stays None (it means the lane's rows carry no breakdown at all); a
    non-dict passes through so a malformed value still compares unequal and reads as news.
    """
    if not isinstance(breakdown, dict):
        return breakdown
    return {k: v for k, v in breakdown.items() if k not in PROVENANCE_KEYS}


def reading_is_news(history, host: str, drift_total, verdict, now_at: str,
                    heartbeat_hours: float = 24.0, breakdown=None) -> bool:
    """Whether this reading is NEW information worth a history row ().

    Every ratchet lane re-PUT the whole ~203 KB meta/audit-baselines.yaml on every run and
    appended one row per run even when the reading repeated the box's previous one, so
    ~96% of the store's version bytes were rows saying what the last row already said. The
    lanes call this inside their lock, BEFORE appending the row they are about to write, and
    when it returns False AND the computed baseline equals the stored one they leave the
    data untouched and pass skip_if_unchanged=True to locked_modify_yaml: no row, no
    last_recorded/last_verdict bump, no write, no history snapshot, no changelog line.

    A row IS news when any of these holds:
      * this box has no earlier attributable row (first reading, or every earlier row is
        another box's or carries no hostname);
      * this box's newest earlier row (found by recorded_at, NEVER by list position: the
        merge sorts by canonical content) differs in drift_total or verdict;
      * that row carries a breakdown and it differs from this reading's breakdown outside
        the PROVENANCE_KEYS {head, dirty, untracked}, so an equal count with a different
        real composition still records; a difference only in the provenance keys is not
        news, because those keys say which checkout was read and not what it held;
      * that row is at least heartbeat_hours old — the per-box liveness signal: a box whose
        newest row is older than the heartbeat has stopped, and the row is the evidence;
      * that row's stamp is unparseable or in the future (it cannot be aged, so it cannot
        suppress anything).

    Per box exactly as since_last_reading is: another box's newer row never suppresses this
    box's row, because the populations differ per box.

    `breakdown` is the breakdown dict this reading would write, or None when the lane's rows
    carry none. A row WITH a breakdown is compared even when this reading has none (the
    mismatch is news); a row without one is not compared. Both sides are compared with the
    provenance keys removed (g-374-17220).
    """
    rows = [r for r in (history or []) if isinstance(r, dict)]
    mine = [r for r in rows
            if r.get("hostname") == host and r.get("recorded_at")
            and isinstance(r.get("drift_total"), int)
            and not isinstance(r.get("drift_total"), bool)]
    if not mine:
        return True
    last = _newest(mine)
    if last.get("drift_total") != drift_total or last.get("verdict") != verdict:
        return True
    if "breakdown" in last and _content_breakdown(last["breakdown"]) != _content_breakdown(breakdown):
        return True
    last_at = _parse(last["recorded_at"])
    now = _parse(now_at)
    if last_at is None or now is None:
        return True
    if last_at > now:
        return True  # a future stamp cannot be aged; treat it as news, never as a floor
    return (now - last_at).total_seconds() >= heartbeat_hours * 3600.0


def describe(since: dict) -> str:
    """One line for a lane's output.

    It names no goal: a tracking-goal id printed in tool output tells every later reader
    the defect is covered, and keeps telling them after that goal closes (guard-3263).
    """
    state = since["state"]
    if state == "none":
        note = (f"; {since['unattributed']} earlier row(s) carry no hostname"
                if since["unattributed"] else "")
        return (f"no earlier reading from this box ({since['host']}) among the "
                f"{since['rows']} recorded{note}")
    age = f" ({since['age']} ago)" if since.get("age") else ""
    if state == "unchanged":
        return (f"unchanged since {since['previous_at']}{age} on {since['host']}: "
                f"{since['current']}")
    sign = "+" if since["delta"] > 0 else ""
    return (f"{state} since {since['previous_at']}{age} on {since['host']}: "
            f"{since['previous']} -> {since['current']} ({sign}{since['delta']})")
