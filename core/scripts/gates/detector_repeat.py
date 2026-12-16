#!/usr/bin/env python3
"""detector_repeat -- a detector's repeat finding folds into the open goal that already carries it.

WHY (g-353-13709, owner order 2026-12-12). The Triage Inbox held 550 of the 1,093 world candidates, a large
share of it filed by five detectors that file one goal per fire: the defer-drift audit, the housekeeping-tick
clock-time, skip-streak and scratch-leak Investigates, and the insight sweep's triage-aged-triggers digest.
Counted by title they read as about 80 repeats. Read by SUBJECT most are distinct and the real repeats are
narrow; measured 2026-12-12: two defer audits that name one member, filed 9 s and 11 s apart (the retry in
defer-drift-check overrides the duplication gate on every refusal); one diary row flagged by three boxes, each
filing under its own box-qualified key; older digests for a holder that already has a newer one.
goal_duplication cannot see these: the box-qualified origin_signal differs per box, and the insight sweep files
with --override-all.

WHAT. check() returns a failing "detector_repeat" check when the proposal belongs to a registered family and
EVERY subject key it carries is already carried by an OPEN goal of that family (candidate, pending,
in-progress, blocked; never a completed one, guard-3819) that still holds it: a blocked, in-progress or
far-deferred goal stops holding after STALE_AFTER_HOURS, and a survivor in another agent's queue never holds,
because fold() cannot append to it (g-353-13722). The check names the survivor and carries an
occurrence note. goal_duplication.evaluate runs it first and the daemon answers its usual
goal_duplication_blocked. The filer then calls fold(), which appends the note to the survivor, and counts the
finding as OWNED rather than failed (guard-4986).

A GENERIC OVERRIDE DOES NOT CLEAR IT. An override whose justification names no goal id clears every other check
(legacy mode of goal_duplication._override_scope), and the filers that matter carry exactly that: the sweep's
--override-all and defer-drift-check's retry. evaluate() keeps this check blocking unless the justification
names the survivor id.

SUBJECT KEYS, one per family (what "the same finding" means):
  defer-drift-audit     the goal ids the audit names (title and listing lines)
  future-clock          each flagged row, "<row timestamp>|<goal id>", whichever box or feed saw it
  skip-streak           each "<lane>.<field>=<reason>" the lane reports, whichever box saw it
  scratch-leak          the denied-path class of each leaked dir, not its session id
  triage-aged-triggers  the holder the digest is addressed to
A filing is a repeat only when it adds NO key; one new key files it, because that is a new finding.

Pure: no store I/O except fold(), which shells goal-field-append.py (idempotent per marker). Stdlib only.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable, NamedTuple, Optional

CHECK_NAME = "detector_repeat"
# An allow-list of statuses that still hold the finding. A completed goal never does (guard-3819).
OPEN_STATUSES = ("candidate", "pending", "in-progress", "blocked")
# A blocked, in-progress or far-deferred survivor stops holding the finding once the decision that put it in that
# state (the claim, the block, the defer) is older than this: nobody is working it, and folding into it hides the
# finding behind a goal no one reads (foxtrot's note 6 on ddef8c804a, ). A candidate or pending goal,
# the queue entry itself, always holds.
STALE_AFTER_HOURS = 72.0
# The trigger lines of a digest that occurrence() quotes in full; the rest are named by id (note 2).
MAX_QUOTED_TRIGGERS = 20

_SCRIPT_DIR = Path(__file__).resolve().parents[1]
_PROJECT_ROOT = Path(__file__).resolve().parents[3]

_TITLE_ID_RE = re.compile(r"\bg-\d+-\d+\b")
_MEMBER_LINE_RE = re.compile(r"^\s+- (g-\d+-\d+) \[", re.M)
_ROW_RE = re.compile(r"^- \w+ row (\d{4}-\d\d-\d\dT[\d:.]+) \(([^)]*)\)", re.M)
_SKIP_RE = re.compile(r'"lane":\s*"([^"]+)",\s*"field":\s*"([^"]+)",\s*"reason":\s*"([^"]*)"')
_DIR_RE = re.compile(r'"dir":\s*"([^"]+)"')
_HOLDER_RE = re.compile(r"addressed to (\S+) aged out")
_TRIGGER_LINE_RE = re.compile(r"^\s+(msg-\d{8}-\d{6}-\S+.*)$", re.M)


def _origin(goal: dict) -> str:
    return str(goal.get("origin_signal") or "")


def _text(goal: dict) -> str:
    return str(goal.get("title") or "") + "\n" + str(goal.get("description") or "")


def _defer_keys(goal: dict) -> frozenset:
    ids = set(_TITLE_ID_RE.findall(str(goal.get("title") or "").lower()))
    ids.update(_MEMBER_LINE_RE.findall(str(goal.get("description") or "")))
    ids.discard(str(goal.get("id") or ""))
    return frozenset(ids)


def _clock_keys(goal: dict) -> frozenset:
    return frozenset(f"{ts}|{gid}" for ts, gid in _ROW_RE.findall(str(goal.get("description") or "")))


def _skip_keys(goal: dict) -> frozenset:
    return frozenset(f"{lane}.{field}={reason}"
                     for lane, field, reason in _SKIP_RE.findall(str(goal.get("description") or "")))


def _scratch_class(path: str) -> str:
    """The denied-path class a leaked dir belongs to, so two session ids are one class."""
    p = path.replace("\\", "/").rstrip("/")
    if p.endswith("/scratchpad") or "/scratchpad/" in p:
        return "harness-scratchpad"
    if re.search(r"/sessions/[^/]+/scratch(?:/|$)", p):
        return "sessions-scratch"
    if re.search(r"/session/scratch(?:/|$)", p):
        return "session-scratch"
    return "other:" + re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32}",
                             "<id>", p)


def _scratch_keys(goal: dict) -> frozenset:
    return frozenset(_scratch_class(d) for d in _DIR_RE.findall(str(goal.get("description") or "")))


def _aged_keys(goal: dict) -> frozenset:
    m = _HOLDER_RE.search(_text(goal))
    return frozenset({m.group(1)}) if m else frozenset()


class Family(NamedTuple):
    name: str
    match: Callable[[dict], bool]
    keys: Callable[[dict], frozenset]


FAMILIES = (
    Family("defer-drift-audit", lambda g: _origin(g) == "investigate:defer-drift-audit", _defer_keys),
    Family("future-clock",
           lambda g: _origin(g).startswith("investigate:housekeeping-tick-future-clock"), _clock_keys),
    Family("skip-streak",
           lambda g: _origin(g).startswith("investigate:housekeeping-tick-skip-streak"), _skip_keys),
    Family("scratch-leak",
           lambda g: _origin(g).startswith("investigate:housekeeping-tick-scratch-leak"), _scratch_keys),
    Family("triage-aged-triggers",
           lambda g: str(g.get("title") or "").startswith("Apply: triage-aged-triggers"), _aged_keys),
)


def family_of(goal: dict) -> Optional[Family]:
    for fam in FAMILIES:
        if fam.match(goal):
            return fam
    return None


def _when(value) -> Optional[datetime.datetime]:
    try:
        return datetime.datetime.fromisoformat(str(value)[:19])
    except ValueError:
        return None


def _holds(goal: dict, now: datetime.datetime) -> bool:
    """Whether an open goal still holds the finding. A candidate or pending goal always does: it is the queue
    entry the detector would otherwise file again. A blocked or in-progress goal, or one deferred beyond the
    stale horizon, holds it only while the decision that put it there is recent. That decision is read from the
    claim, the block or the defer, never from last_modified, which every fold's own append bumps. A timestamp
    that cannot be read cannot show staleness, so the goal keeps holding."""
    status = goal.get("status")
    if status not in OPEN_STATUSES:
        return False
    horizon = datetime.timedelta(hours=STALE_AFTER_HOURS)
    until = _when(goal.get("deferred_until"))
    deferred = until is not None and until > now + horizon
    if status in ("candidate", "pending") and not deferred:
        return True
    key = "defer_reason_set_at" if deferred else ("claimed_at" if status == "in-progress" else "blocked_since")
    decided = _when(goal.get(key)) or _when(goal.get("last_modified"))
    return decided is None or now - decided <= horizon


def can_fold_into(label: str, agent: str) -> bool:
    """The queues fold() can write: the world's, and the folding agent's own. Another agent's private queue is
    not ours to append to, so a survivor there holds nothing for this filer (note 6): the finding is filed
    rather than refused into a goal where its note cannot land."""
    return label == "world" or (bool(agent) and label == "agent:" + agent)


def find_repeat(goal: dict, open_goals: Iterable, now: Optional[datetime.datetime] = None,
                filer_agent: Optional[str] = None) -> Optional[dict]:
    """The survivor when every subject key of `goal` is carried by an open goal of its family, else None.

    `open_goals` yields (queue label, goal dict); only goals that still hold the finding count (_holds). The
    survivor is the newest goal that carries any of the keys. `filer_agent`, when given, drops a survivor in a
    queue the filer cannot append to (can_fold_into); None keeps every queue, for a caller that does not know
    its agent."""
    fam = family_of(goal)
    if fam is None:
        return None
    keys = fam.keys(goal)
    if not keys:
        return None
    own_id = str(goal.get("id") or "")
    now = now or datetime.datetime.now()
    covered: set = set()
    holders = []
    for label, g in open_goals:
        if (own_id and g.get("id") == own_id) or not fam.match(g) or not _holds(g, now):
            continue
        if filer_agent is not None and not can_fold_into(label, filer_agent):
            continue
        hit = keys & fam.keys(g)
        if hit:
            covered |= hit
            holders.append((str(g.get("created_at") or ""), str(g.get("id") or ""), label, g))
    if covered != keys:
        return None
    holders.sort(key=lambda h: (h[0], h[1]))
    _, sid, label, g = holders[-1]
    return {"family": fam.name, "survivor": sid, "survivor_source": label,
            "survivor_title": str(g.get("title") or "")[:160], "subject_keys": sorted(keys),
            "_survivor_note": str(g.get("progress_note") or "")}


def occurrence(goal: dict, repeat: dict, now: Optional[datetime.datetime] = None) -> dict:
    """The marker and text appended to the survivor's progress_note. One note per (origin, subject), so a
    detector that re-fires every tick grows the survivor by one note, not one per tick."""
    origin = _origin(goal)
    keys = repeat["subject_keys"]
    stamp = (now or datetime.datetime.now()).strftime("%Y-%m-%dT%H:%M:%S")
    post = origin.split(":", 1)[1] if origin.startswith("insight_trigger:") else ""
    if repeat["family"] == "triage-aged-triggers" and post:
        # The marker doubles as the sweep's converted-id record for this digest post (load_converted_ids).
        marker = "digest-fold-" + post
        lines = [m.strip() for m in _TRIGGER_LINE_RE.findall(str(goal.get("description") or ""))]
        subject = ("digest post " + post + ": " + "; ".join(lines[:MAX_QUOTED_TRIGGERS])) if lines \
            else "digest post " + post
        rest = [ln.split()[0] for ln in lines[MAX_QUOTED_TRIGGERS:]]
        if rest:   # every trigger the digest carries is named: a trigger the note drops has no record anywhere
            subject += f"; +{len(rest)} more: " + ", ".join(rest)
    else:
        marker = "occ-" + hashlib.sha1((origin + "|" + "|".join(keys)).encode("utf-8")).hexdigest()[:10]
        subject = ", ".join(keys[:12]) + (" ..." if len(keys) > 12 else "")
    text = (f"OCCURRENCE ({stamp}): the {repeat['family']} detector filed this finding again under "
            f"{origin or 'its origin'}; the filing gate folded it here instead of creating a goal "
            f"(g-353-13709). Subject: {subject}.")
    return {"marker": marker, "text": text}


def check(goal: dict, open_goals: Iterable, now: Optional[datetime.datetime] = None,
          filer_agent: Optional[str] = None) -> dict:
    """The duplication-gate check dict. Fail-open: an error passes, the gate sits on every filing."""
    try:
        rep = find_repeat(goal, open_goals, now, filer_agent)
        if rep is None:
            return {"name": CHECK_NAME, "passed": True, "reason": "no detector repeat", "matches": []}
        occ = occurrence(goal, rep, now)
        # The note is the last line of goal-field-append's write, so its marker says it already landed.
        already = f"[appended:{occ['marker']}]" in rep.pop("_survivor_note", "")
    except Exception as exc:  # noqa: BLE001
        return {"name": CHECK_NAME, "passed": True,
                "reason": f"skipped (error: {type(exc).__name__}: {exc})", "matches": []}
    sid = rep["survivor"]
    return {
        "name": CHECK_NAME, "passed": False,
        "reason": (f"detector repeat ({rep['family']}): every subject this filing names is already carried by "
                   f"open goal {sid} ({', '.join(rep['subject_keys'][:6])}). Do not file it: append the "
                   f"occurrence note to {sid} (the filer does, marker {occ['marker']}). A generic override "
                   f"does not clear this check; only a justification that names {sid} does."),
        "matches": [{"goal_id": sid, "title": rep["survivor_title"], "match_strategy": CHECK_NAME,
                     "source": rep["survivor_source"]}],
        "family": rep["family"], "survivor": sid, "survivor_source": rep["survivor_source"],
        "subject_keys": rep["subject_keys"], "occurrence": occ, "already_folded": already,
    }


_MSG_ID = r"msg-\d{8}-\d{6}-[a-z0-9][a-z0-9-]*-\d+"
# A trigger a groom merge note or a digest-fold note carries: its id, then (a fold quotes "from <who> on <where>")
# its action. A source post id the note merely mentions is not followed by an action, so it never matches.
_CARRIED_LINE_RE = re.compile(r"(" + _MSG_ID + r")(?=\s+(?:from\s+\S+\s+on\s+\S+\s+)?action=)")
_MORE_LIST_RE = re.compile(r"\+\d+ more: ((?:" + _MSG_ID + r"(?:, )?)+)")
_NOTE_BLOCK_RE = re.compile(r"(.*?)\[appended:([^\]\s]+)\]", re.S)


def carried_trigger_ids(progress_note) -> list:
    """The trigger ids a digest survivor carries for OTHER digests, read back from the two notes that put them
    there: a groom merge (marker groom-merge-*, "MERGED IN by grooming") and this gate's fold (marker
    digest-fold-*, occurrence() above). Order kept, no duplicates. The self-close reads it so that answering the
    survivor's own post is not mistaken for disposing of everything it carries (foxtrot's note 1, g-353-13722:
    g-378-18214 closed on "1 of 1" while holding 25 more)."""
    out: list = []
    for body, marker in _NOTE_BLOCK_RE.findall(str(progress_note or "")):
        if marker.startswith("groom-merge-"):
            found = _CARRIED_LINE_RE.findall(body)
        elif marker.startswith("digest-fold-"):
            found = _CARRIED_LINE_RE.findall(body)
            for listed in _MORE_LIST_RE.findall(body):
                found += re.findall(_MSG_ID, listed)
        else:
            continue
        for tid in found:
            if tid not in out:
                out.append(tid)
    return out


def _find_check(obj) -> Optional[dict]:
    if isinstance(obj, dict):
        if obj.get("name") == CHECK_NAME and obj.get("survivor") and not obj.get("passed", False):
            return obj
        for v in obj.values():
            hit = _find_check(v)
            if hit:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = _find_check(v)
            if hit:
                return hit
    return None


def extract_repeat(text) -> Optional[dict]:
    """The failing detector_repeat check inside a refusal body (JSON, possibly behind a text prefix), else None."""
    s = text if isinstance(text, str) else json.dumps(text, default=str)
    if CHECK_NAME not in s:
        return None
    dec = json.JSONDecoder()
    i = s.find("{")
    while i != -1:
        try:
            obj, end = dec.raw_decode(s, i)
        except ValueError:
            i = s.find("{", i + 1)
            continue
        hit = _find_check(obj)
        if hit:
            return hit
        i = s.find("{", end)
    return None


def fold(repeat: dict, runner=None) -> tuple:
    """Append the occurrence note to the survivor. Returns (ok, detail); idempotent per marker.

    A survivor in another agent's own queue cannot be appended from here, so that is reported, not guessed."""
    if repeat.get("already_folded"):
        return True, "already folded"
    occ = repeat.get("occurrence") or {}
    label = str(repeat.get("survivor_source") or "world")
    if not can_fold_into(label, os.environ.get("MIND_AGENT", "")):
        return False, f"survivor {repeat.get('survivor')} lives in queue {label}; the note was not appended"
    source = "world" if label == "world" else "agent"
    cmd = [sys.executable, str(_SCRIPT_DIR / "goal-field-append.py"), "--source", source,
           str(repeat["survivor"]), "progress_note", str(occ["marker"]), str(occ["text"])]
    proc = (runner or subprocess.run)(cmd, capture_output=True, text=True, cwd=str(_PROJECT_ROOT), timeout=120)
    return proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()[-300:]
