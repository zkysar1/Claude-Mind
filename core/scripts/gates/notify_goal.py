#!/usr/bin/env python3
"""notify_goal -- a gate's refusal leaves one line on the goal it is about ().

A refusal printed to a caller's stderr reaches only that caller. When the caller is a sweep,
or a Body that ends before fixing it, the goal that could act never learns of it (owner,
2026-12-14: "make the existing gates notify the goal that can fix the problem, instead of
adding more gates"). This is not a gate: it refuses nothing and changes no verdict.

notify_refusal() appends the line to the goal's progress_note through goal-field-append.py,
under a marker built from (gate, cause), so the same refusal repeated adds nothing. It never
raises. It writes nothing under pytest or a liveness probe; a test names a stub appender in
GATE_NOTIFY_APPEND_SCRIPT.

CLI, for a shell wrapper whose refusal arrives as text:
    notify_goal.py duplicate --refusal-file <stderr of a refused add-goal call>  < the goal body
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

_SCRIPTS = Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from _gate_log import LIVENESS_PROBE_ENV  # noqa: E402

APPEND_SCRIPT_ENV = "GATE_NOTIFY_APPEND_SCRIPT"
DUPLICATE_GATE = "goal-duplication-gate"
MAX_LINE = 600
TIMEOUT_S = 120
_GOAL_ID_RE = re.compile(r"^g-\d+-\d+(?:-[a-z0-9]+)?$")
_ROW_LABEL_RE = re.compile(r"\bOUTCOME\s+(\d+)\s*:", re.I)
_OPEN_STATUSES = ("candidate", "pending", "in-progress", "blocked")


def one_line(text: str, limit: int = MAX_LINE) -> str:
    """The refusal as one line that no reader can take for an outcome row."""
    flat = _ROW_LABEL_RE.sub(r"row \1:", " ".join(str(text or "").split()))
    return flat if len(flat) <= limit else flat[: limit - 3].rstrip() + "..."


def marker_for(gate_id: str, cause: str) -> str:
    digest = hashlib.sha1(str(cause).encode("utf-8", "replace")).hexdigest()[:10]
    return f"gate-refusal-{gate_id}-{digest}"


def notify_refusal(goal_id: str, gate_id: str, cause: str, text: str, *,
                   source: str = "world", run=subprocess.run) -> str:
    """Tell goal_id that gate_id refused, once per cause.

    Returns "told", "skipped: <why>" or "failed". A failure is printed to stderr and never
    reaches the gate's verdict: telling is for the next reader, not part of the decision."""
    try:
        if not _GOAL_ID_RE.match(str(goal_id or "")):
            return "skipped: no goal id"
        if os.environ.get(LIVENESS_PROBE_ENV):
            return "skipped: liveness probe"
        script = os.environ.get(APPEND_SCRIPT_ENV, "").strip()
        if not script:
            if os.environ.get("PYTEST_CURRENT_TEST"):
                return "skipped: under pytest"
            script = str(_SCRIPTS / "goal-field-append.py")
        stamp = _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        agent = os.environ.get("MIND_AGENT", "").strip() or "unknown agent"
        line = one_line(f"GATE REFUSAL ({gate_id}, {stamp}, {agent}): {text}")
        proc = run([sys.executable, script, "--source", source, goal_id, "progress_note",
                    marker_for(gate_id, cause), line],
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=TIMEOUT_S)
        if proc.returncode != 0:
            print(f"gate-notify: {goal_id} was not told ({gate_id}): goal-field-append "
                  f"rc={proc.returncode}: {(proc.stderr or '').strip()[-300:]}", file=sys.stderr)
            return "failed"
        return "told"
    except Exception as e:  # never cost the caller its verdict
        print(f"gate-notify: {goal_id} was not told ({gate_id}): {type(e).__name__}: {e}",
              file=sys.stderr)
        return "failed"


def duplicate_refusal(text: str) -> Optional[dict]:
    """The goal_duplication_blocked body inside a wrapper's stderr, else None."""
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", text or ""):
        try:
            obj, _ = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("error") == "goal_duplication_blocked":
            return obj
    return None


def duplicate_target(refusal: dict, agent: str) -> Optional[tuple]:
    """(goal_id, source, match) for the open goal the duplicate refusal names, else None.

    A detector family's repeat is already appended by its filer (detector_repeat.fold), so a
    refusal carrying that check is left to it. A closed match cannot act on a note. Another
    agent's queue is not ours to write."""
    checks = (refusal.get("gate_output") or {}).get("checks") or []
    failing = {c.get("name"): c for c in checks if not c.get("passed", True)}
    if "detector_repeat" in failing or "pending_queue" not in failing:
        return None
    for match in failing["pending_queue"].get("matches") or []:
        strategy = match.get("match_strategy") or ""
        if strategy == "origin_signal_completed":
            continue
        if strategy == "post_id_twin" and match.get("status") not in _OPEN_STATUSES:
            continue
        source = match.get("source") or ""
        if source == "world":
            return match.get("goal_id"), "world", match
        if agent and source == f"agent:{agent}":
            return match.get("goal_id"), "agent", match
    return None


def notify_duplicate(refusal_text: str, body_text: str) -> str:
    """Tell the open goal that a new filing was refused as a duplicate of it."""
    refusal = duplicate_refusal(refusal_text)
    if refusal is None:
        return "skipped: no duplicate refusal"
    target = duplicate_target(refusal, os.environ.get("MIND_AGENT", "").strip())
    if target is None:
        return "skipped: no open goal to tell"
    goal_id, source, match = target
    try:
        body = json.loads(body_text)
    except ValueError:
        body = {}
    title = str(body.get("title") or "untitled") if isinstance(body, dict) else "untitled"
    origin = str(body.get("origin_signal") or "") if isinstance(body, dict) else ""
    strategy = match.get("match_strategy") or "an unnamed strategy"
    hedge = " (a structural match can be wrong)" if strategy == "structural_overlap" else ""
    text = (f"a new goal titled \"{title[:160]}\" (origin_signal {origin[:100] or 'none'}) was "
            f"refused as a duplicate of this one by {strategy}{hedge}. If it carries something "
            "this goal lacks, record it here.")
    # A retried filing that only changed a count in its title is the same cause.
    cause = re.sub(r"\d+", "#", title) + "|" + origin
    return notify_refusal(goal_id, DUPLICATE_GATE, cause, text, source=source)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Tell the goal a refusal names (g-378-18534).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    dup = sub.add_parser("duplicate", help="a refused add-goal call: tell the open goal it names")
    dup.add_argument("--refusal-file", required=True)
    args = ap.parse_args(argv)
    body = sys.stdin.buffer.read().decode("utf-8", "replace")
    try:
        refusal = Path(args.refusal_file).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        print(f"gate-notify: refusal file unreadable, nobody told: {e}", file=sys.stderr)
        return 0
    notify_duplicate(refusal, body)
    return 0  # the wrapper's own exit stands


if __name__ == "__main__":
    raise SystemExit(main())
