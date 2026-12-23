#!/usr/bin/env python3
"""Full-cycle reflection obligation verdict for /aspirations-learning-gate Phase 9.8.

Phase 9.8 had the model check the productive-goal counter against the cadence in
meta/reflection-strategy.yaml (mode_preferences.full_cycle_cadence_goals, default
15), and on a hit read an hour of the coordination board and judge whether
another agent had posted (if so, defer: an orchestrator is active). Both halves
are mechanical; this script prints the verdict and the model acts on it.

  skip   -- the counter is 0 or not a multiple of the cadence (no board read)
  defer  -- the counter hit the cadence and another agent posted on the
            coordination channel in the last hour (`authors` names them)
  fire   -- the counter hit the cadence and nobody else posted

"Another agent" is any author other than this agent (MIND_AGENT, else
MIND_AGENT) and the board automations (_board_paths.AUTOMATION_AUTHORS). An
unreadable board counts as nobody posting, as the step's `2>/dev/null` read
did, so a failed read never suppresses the reflection; `board_unreadable` says
so. An unreadable cadence falls back to 15 (`cadence_source: default`).

Usage: reflection-obligation.py --productive N [--board-file F]
Always exits 0 with one JSON object.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

DEFAULT_CADENCE = 15
TIMEOUT = 60


def _run(script, *args):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args),
                          capture_output=True, text=True, timeout=TIMEOUT)


def read_cadence():
    try:
        p = _run("meta-read.sh", "reflection-strategy.yaml",
                 "--field", "mode_preferences.full_cycle_cadence_goals", "--json")
        v = int(json.loads(p.stdout)) if p.returncode == 0 else 0
    except (ValueError, TypeError, OSError, subprocess.TimeoutExpired):
        v = 0
    return (v, "meta") if v > 0 else (DEFAULT_CADENCE, "default")


def read_board():
    """Coordination posts from the last hour, or None when the read failed."""
    try:
        p = _run("board-read.sh", "--channel", "coordination", "--since", "1h", "--json")
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def parse_posts(text):
    posts = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            posts.append(rec)
        elif isinstance(rec, list):
            posts.extend(r for r in rec if isinstance(r, dict))
    return posts


def other_authors(posts, self_name):
    try:
        from _board_paths import AUTOMATION_AUTHORS
    except Exception:
        AUTOMATION_AUTHORS = ("owncloud-sync",)
    skip = {str(self_name or "").strip(), *AUTOMATION_AUTHORS, ""}
    return sorted({str(p.get("author") or "").strip() for p in posts} - skip)


def verdict(productive, cadence, board_text, self_name):
    out = {"productive_goals": productive, "cadence": cadence}
    if productive <= 0 or productive % cadence:
        out["verdict"] = "skip"
        return out
    if board_text is None:
        out.update(verdict="fire", board_unreadable=True)
        return out
    authors = other_authors(parse_posts(board_text), self_name)
    out["verdict"] = "defer" if authors else "fire"
    if authors:
        out["authors"] = authors
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--productive", type=int, required=True)
    ap.add_argument("--board-file", help="read coordination posts from a file (tests)")
    a = ap.parse_args(argv)
    cadence, source = read_cadence()
    self_name = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    board = None
    if a.productive > 0 and a.productive % cadence == 0:
        if a.board_file:
            try:
                board = Path(a.board_file).read_text(encoding="utf-8")
            except OSError:
                board = None
        else:
            board = read_board()
    out = verdict(a.productive, cadence, board, self_name)
    out["cadence_source"] = source
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
