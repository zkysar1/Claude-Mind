#!/usr/bin/env python3
"""The held-goal progress check: a worker Body that compacts again and again while the
record of the goal it holds stays unchanged hands that goal back (2026-11-21).

Measured over 48 h on ten worker Bodies (138 claim segments, from transcript metadata):
of the 39 goals that closed, 38 never went more than 4 compactions without a write to
their record, and one went 10. The goals held longest went 12 and 14. One Body held its
goal 12.6 h through 14 compactions, never wrote to it, and stopped coming back to its
cycle top after the first 1.5 h, so a check at the cycle top alone never sees that case.
Every compaction passes the post-compaction banner, which logs it here and warns from
WARN_AFTER on. The next select-walk hands the goal back from HANDBACK_AFTER on, once
HANDBACK_MIN_HOURS have also passed since the record last changed.

TRIAL: the warnings and the hand-back act only where TRIAL_FILENAME exists in the
agent's state dir. Without it the compactions are still logged and nothing else changes.

The compaction log is one JSON line per compaction, {"at": <naive UTC ISO>}, in the
session dir: a claim belongs to its session, so a new session starts at no count. The
hand-back ledger (agent state dir) maps a goal id to {"at", "box"}, so the walk on the
box that handed a goal back does not offer it again for COOLDOWN_HOURS.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

COMPACTIONS_FILENAME = "held-progress-compactions.jsonl"
TRIAL_FILENAME = "held-progress-trial"
HANDBACKS_FILENAME = "held-progress-handbacks.json"
WARN_AFTER = 4
HANDBACK_AFTER = 6
HANDBACK_MIN_HOURS = 3.0
COOLDOWN_HOURS = 24.0


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _parse(ts):
    """A naive-UTC datetime, or None for anything that does not parse."""
    try:
        dt = datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def hours_since(ts, now):
    """Hours from `ts` to `now`, or None when either does not parse."""
    a, b = _parse(ts), _parse(now)
    return None if a is None or b is None else (b - a).total_seconds() / 3600


def record_compaction(session_dir, now) -> None:
    """Append one compaction to the session's log."""
    with open(Path(session_dir) / COMPACTIONS_FILENAME, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": now}) + "\n")


def compactions_since(session_dir, since):
    """How many logged compactions came after `since` (a record's last_modified):
    0 when the session logged none, None when `since` does not parse."""
    t0 = _parse(since)
    if t0 is None:
        return None
    try:
        lines = (Path(session_dir) / COMPACTIONS_FILENAME).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return 0
    n = 0
    for line in lines:
        try:
            at = _parse(json.loads(line).get("at"))
        except (ValueError, AttributeError):
            continue
        if at is not None and at > t0:
            n += 1
    return n


def verdict(n, hours) -> str:
    """'handback', 'warn' or 'ok' for `n` compactions over `hours` with the record unchanged."""
    if n is None or hours is None:
        return "ok"
    if n >= HANDBACK_AFTER and hours >= HANDBACK_MIN_HOURS:
        return "handback"
    return "warn" if n >= WARN_AFTER else "ok"


def warning(goal_id, source, n, hours, since) -> str:
    """The one wording the banner and the walk both print."""
    return (f"PROGRESS CHECK: {goal_id}, which this session holds, has a record unchanged through "
            f"{n} compactions ({hours:.1f} h, since {since}). Write one line of what you did and "
            f"what is next into it now: bash core/scripts/goal-field-append.sh --source {source} "
            f"{goal_id} progress_note progress \"<what you did; what is next>\". If you cannot move "
            f"it, hand it back yourself with aspirations-release.sh, a --reason-kind, and a reason "
            f"that names what stops it as a command and its expected output (guard-6678). At "
            f"{HANDBACK_AFTER} compactions with the record unchanged and {HANDBACK_MIN_HOURS:g} h "
            f"since its last change, worker_execute.py claim-top hands it back itself.")


def record_handback(state_dir, goal_id, box, now) -> None:
    """Add `goal_id` to the box's hand-back ledger, dropping entries past the cooldown."""
    path = Path(state_dir) / HANDBACKS_FILENAME
    ledger = _read_ledger(path)
    ledger[goal_id] = {"at": now, "box": box}
    cutoff = _parse(now) - timedelta(hours=COOLDOWN_HOURS)
    ledger = {g: e for g, e in ledger.items() if (_parse(e.get("at")) or cutoff) > cutoff}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(ledger, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def handed_back_here(state_dir, box, now) -> set:
    """The goal ids this box handed back inside the cooldown. An unreadable ledger is empty."""
    t = _parse(now)
    out = set()
    for goal_id, entry in _read_ledger(Path(state_dir) / HANDBACKS_FILENAME).items():
        at = _parse(entry.get("at"))
        if box and entry.get("box") == box and at is not None and t is not None \
                and timedelta(0) <= t - at < timedelta(hours=COOLDOWN_HOURS):
            out.add(goal_id)
    return out


def _read_ledger(path):
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {g: e for g, e in doc.items() if isinstance(e, dict)} if isinstance(doc, dict) else {}
