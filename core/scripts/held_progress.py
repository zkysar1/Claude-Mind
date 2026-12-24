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

THE FREEZE (2026-11-24). The count's base was the record's last change, and the warning
asked for a write, so a Body that could not move its goal still wrote one line and the
count started over. Measured on the six hand-backs to 2026-11-24T12:36 (transcript
metadata and goal records): a write followed the warning in three, and those three were
handed back 7 compactions (8.9 h to 13.8 h) after their first warning instead of 2; over
48 h on 11 worker Bodies, 10 of 34 warnings were followed by a write within 6 calls.
check() therefore freezes the base at this claim's first warning: before any warning a
write still restarts the count, after it a note no longer does. The marker lives in the
session dir beside the compaction log, keyed by goal id and the claim's claimed_at, so
another claim of the goal never inherits it. FREEZE TRIAL: only where
FREEZE_TRIAL_FILENAME exists in the agent's state dir; elsewhere check() answers exactly
as before.

THE TIME ARM (trialled 2026-11-25, retired 2026-11-26). Hours since the base warned (4 h)
and handed back (6 h) on their own, however few the compactions. Its first hand-back cut a
holder that was finishing, and over 48 h on 11 worker Bodies a 6 h hand-back at the cycle
top would have cut 3 closes to free 1 release: closes often follow re-orientation-heavy
stretches, so hours without a write do not tell a stuck hold from a near-close. The count
alone decides.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

COMPACTIONS_FILENAME = "held-progress-compactions.jsonl"
TRIAL_FILENAME = "held-progress-trial"
HANDBACKS_FILENAME = "held-progress-handbacks.json"
FREEZE_FILENAME = "held-progress-freeze.json"
FREEZE_TRIAL_FILENAME = "held-progress-freeze-trial"
BASES_FILENAME = "held-progress-bases.json"

#: The goal fields a write can move while the record says what it said (2026-11-28). The store
#: stamps last_modified on every write, one that leaves the value as it was included, and
#: amended_fields carries per-field stamps of such a moment. A worker that re-enters its loop
#: re-sends "status in-progress" on the goal it already holds: measured 2026-11-27 on one worker
#: Body, 23 such writes in 18 h each moved last_modified, so the count started over every time
#: and never passed 3 of the 8 compactions the session logged, and a goal whose wait had ended a
#: day earlier was never handed back.
VOLATILE_FIELDS = frozenset({"last_modified", "amended_fields"})
WARN_AFTER = 4
HANDBACK_AFTER = 6
HANDBACK_MIN_HOURS = 3.0
#: A run of the goal that its holder opened and nobody has ended keeps the goal held this much
#: past HANDBACK_MIN_HOURS (): the holder is the one session that knows the run.
OPEN_RUN_KEEP_HOURS = 6.0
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


def frozen_since(session_dir, goal_id, claimed_at):
    """The base frozen at this claim's first warning about `goal_id`, or None: no marker, an
    unreadable one, or one written for another claim of the goal (claimed_at differs)."""
    try:
        doc = json.loads((Path(session_dir) / FREEZE_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entry = doc.get(goal_id) if isinstance(doc, dict) else None
    if not isinstance(entry, dict) or entry.get("claimed_at") != claimed_at:
        return None
    return entry.get("since") if _parse(entry.get("since")) is not None else None


def freeze(session_dir, goal_id, claimed_at, since, now) -> None:
    """Record `since` as the base for this claim of `goal_id`. Never raises: a marker that
    cannot be written leaves the count on the record's last change, as before the freeze."""
    path = Path(session_dir) / FREEZE_FILENAME
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    doc[goal_id] = {"since": since, "claimed_at": claimed_at, "at": now}
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def freeze_on(state_dir) -> bool:
    """Whether the freeze trial is on: FREEZE_TRIAL_FILENAME in the agent's state dir."""
    return bool(state_dir) and (Path(state_dir) / FREEZE_TRIAL_FILENAME).exists()


def fingerprint(record):
    """A short hash of what `record` says: every field but VOLATILE_FIELDS. None for a record
    that is not a dict."""
    if not isinstance(record, dict):
        return None
    body = {k: v for k, v in record.items() if k not in VOLATILE_FIELDS}
    text = json.dumps(body, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def content_base(session_dir, site, goal_id, claimed_at, fp, last_modified, now):
    """The record's last change IN CONTENT as call site `site` has seen it for this claim: the
    last_modified of the read where its fingerprint last differed, so a write that left the
    content as it was moves last_modified and not this. Each site keeps its own entry, because
    the two read different copies of the record (the banner the local queue, the walk the store)
    and one shared entry would flip between them. With no fingerprint, or an unparseable
    last_modified, the answer is last_modified, as before this existed. Never raises."""
    if not fp or _parse(last_modified) is None:
        return last_modified
    path = Path(session_dir) / BASES_FILENAME
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    key = f"{site}:{goal_id}"
    entry = doc.get(key)
    if (isinstance(entry, dict) and entry.get("claimed_at") == claimed_at
            and entry.get("fp") == fp and _parse(entry.get("since")) is not None):
        return entry["since"]
    doc[key] = {"claimed_at": claimed_at, "fp": fp, "since": last_modified, "at": now}
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
    return last_modified


def check(session_dir, goal_id, claimed_at, last_modified, now, freezing=False):
    """(word, n, hours, since) for a goal this session holds. `since` is the base the count
    runs from: with `freezing`, the one frozen at this claim's first warning when a marker
    exists, else the record's last change. With `freezing`, the first 'warn' or 'handback'
    on a base nothing has frozen yet freezes it; without it the answer is the one before the
    freeze, byte for byte. compactions_since may raise OSError."""
    frozen = frozen_since(session_dir, goal_id, claimed_at) if freezing else None
    since = frozen or last_modified
    n = compactions_since(session_dir, since)
    hours = hours_since(since, now)
    word = verdict(n, hours)
    if freezing and frozen is None and word != "ok":
        freeze(session_dir, goal_id, claimed_at, since, now)
    return word, n, hours, since


def warning(goal_id, source, n, hours, since, frozen=False) -> str:
    """The one wording the banner and the walk both print. `frozen`: the freeze trial is on,
    so a note no longer restarts the count, and the wording must not say it does: it sends the
    Body to worker_execute.py end-unit instead, which takes the note itself.

    The unfrozen wording's note marker is this warning's own (its base and its count), the same
    on a retry of it: goal-field-append keeps one note per marker, so the old fixed marker
    `progress` turns every later note on the goal into a silent no-op (11 open goals already
    held [appended:progress] on 2026-11-24; in the 24 h to 2026-11-25T13:45, 6 of 18 appends
    by worker Bodies reused `progress` on a field, all on Bodies without the freeze, and one
    of them is measured lost)."""
    marker = "held-" + "".join(ch for ch in str(since) if ch.isalnum()) + f"-c{n}"
    if not frozen:
        return (f"PROGRESS CHECK: {goal_id}, which this session holds, has a record unchanged "
                f"through {n} compactions ({hours:.1f} h, since {since}). Write one line of what "
                f"you did and what is next into it now: bash core/scripts/goal-field-append.sh "
                f"--source {source} {goal_id} progress_note {marker} \"<what you did; what is "
                f"next>\". If you cannot move it, hand it back yourself with aspirations-release.sh, "
                f"a --reason-kind, and a reason that names what stops it as a command and its "
                f"expected output (guard-6678). At {HANDBACK_AFTER} compactions with the record "
                f"unchanged and {HANDBACK_MIN_HOURS:g} h since its last change, "
                f"worker_execute.py claim-top hands it back itself.")
    # END THIS UNIT (2026-12-01). The old wording offered "finish and close, or release with a
    # reason naming a command and its output, and either way write a note". Over 11-28..12-01
    # the 131k Bodies wrote the note and kept working: 36 hand-backs, most leaving the next
    # holder nothing (6 handback notes held the marker alone). Bodies with the large window end
    # 17% of their claims as a release with progress written down; the 131k ones 6%. One call
    # (worker_execute.py end-unit) now ends the unit with the work written down.
    return (f"PROGRESS CHECK: {goal_id}, which this session holds, has gone through {n} "
            f"compactions ({hours:.1f} h) since {since} without a close or a release, and a note "
            f"written to the record from now on does not restart that count. At "
            f"{HANDBACK_AFTER} compactions and {HANDBACK_MIN_HOURS:g} h from {since}, "
            f"worker_execute.py claim-top hands it back with none of your work on it. So END THIS "
            f"UNIT NOW, unless every verification outcome is met and you will close it in your "
            f"next few calls (worker-loop Phase 4a). One call ends it with your work written down: "
            f"py -3 core/scripts/worker_execute.py end-unit {goal_id} --source {source} --note "
            f"\"<what you did, naming the paths, shas, PRs and posts that show it; then what is "
            f"next, each step as a command and its expected output (guard-6678)>\" (plain text, "
            f"no backticks). It writes your note to the goal, releases the goal to the next "
            f"holder and keeps this box off it for {COOLDOWN_HOURS:g} h.")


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


def handed_back_times(state_dir, box, now) -> dict:
    """{goal id: the hand-back's `at`} for the goals this box handed back inside the
    cooldown. An unreadable ledger is empty."""
    t = _parse(now)
    out = {}
    for goal_id, entry in _read_ledger(Path(state_dir) / HANDBACKS_FILENAME).items():
        at = _parse(entry.get("at"))
        if box and entry.get("box") == box and at is not None and t is not None \
                and timedelta(0) <= t - at < timedelta(hours=COOLDOWN_HOURS):
            out[goal_id] = entry.get("at")
    return out


def handed_back_here(state_dir, box, now) -> set:
    """The goal ids this box handed back inside the cooldown. An unreadable ledger is empty."""
    return set(handed_back_times(state_dir, box, now))


def not_yours(handed) -> str:
    """The one wording the walk (at a hand-back) and the post-compaction banner (after each
    compaction inside the cooldown) give the goals this box handed back. `handed` maps a goal
    id to its hand-back's `at`.

    The release ends the claim, but the old goal's steps can outlive it. Measured 2026-11-24
    on one worker Body (transcript metadata): the walk handed g-318-155 back at 18:32 and it
    claimed g-374-1007 two minutes later, yet of its next 129 tool calls 60 worked the old
    goal's scripts and 3 its own. Its plan still listed the old goal's 61 steps, after each
    compaction they read as this session's work, and meanwhile another Body had claimed the
    goal and landed a unit of it."""
    ids = sorted(handed)
    its, it = ("its", "it") if len(ids) == 1 else ("their", "them")
    names = ", ".join(f"{g} (at {str(handed[g])[11:16]}Z)" for g in ids)
    return (f"NOT YOURS ANY MORE: this box handed back {names}. Remove {its} steps from your "
            f"plan, do not work {it}, and leave {its} files to the next holder. Your work is "
            f"the goal you hold, or the unit the worker loop selects next.")


def _read_ledger(path):
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {g: e for g, e in doc.items() if isinstance(e, dict)} if isinstance(doc, dict) else {}
