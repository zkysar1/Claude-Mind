#!/usr/bin/env python3
"""Encoding coordination check for /aspirations-state-update Step 8.

Before writing to a shared tree node, Step 8 had the model read the last 30
minutes of `encoding` posts on the coordination board, look for one tagged with
the target node's key by another agent, and either defer the write (another
agent is encoding to the same node) or post its own "Encoding: <key>" intent.
That is an exact tag match, an author check and a fixed-format post; this script
does all three and prints the verdict.

  defer  -- another agent posted an encoding intent tagged with the key in the
            window (`by` names them); nothing is posted
  write  -- nobody else did; this agent's intent is posted (`posted` says
            whether the post landed) unless --no-post

"Another agent" is any author other than this agent (MIND_AGENT, else
MIND_AGENT) and the board automations (_board_paths.AUTOMATION_AUTHORS). Tags
match whole (a list, or a comma-separated string). An unreadable board counts as
no one else encoding (`board_unreadable: true`): the write is never held back by
a failed read. A failed post never changes the verdict; `post_error` says why.

Usage: encoding-claim.py --node KEY [--since 30m] [--no-post] [--board-file F]
Always exits 0 with one JSON object, except 2 for a missing or blank key.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 60


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, timeout=TIMEOUT)


def read_board(since):
    try:
        p = _run("board-read.sh", "--channel", "coordination", "--type", "encoding",
                 "--since", since, "--json")
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def post_intent(key):
    try:
        p = _run("board-post.sh", "--channel", "coordination", "--type", "encoding",
                 "--tags", key, stdin=f"Encoding: {key}\n")
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    if p.returncode != 0:
        return False, (p.stderr or p.stdout).strip()[:200] or f"exit {p.returncode}"
    return True, None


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


def _tags(post):
    t = post.get("tags")
    if isinstance(t, str):
        t = t.split(",")
    return {str(x).strip() for x in (t or []) if str(x).strip()}


def others_on(posts, key, self_name):
    try:
        from _board_paths import AUTOMATION_AUTHORS
    except Exception:
        AUTOMATION_AUTHORS = ("owncloud-sync",)
    skip = {str(self_name or "").strip(), *AUTOMATION_AUTHORS, ""}
    return sorted({str(p.get("author") or "").strip() for p in posts
                   if key in _tags(p)} - skip)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--node", required=True, help="target tree node key")
    ap.add_argument("--since", default="30m")
    ap.add_argument("--no-post", action="store_true", help="check only")
    ap.add_argument("--board-file", help="read encoding posts from a file (tests)")
    a = ap.parse_args(argv)
    key = a.node.strip()
    if not key:
        print(json.dumps({"error": "empty node key"}))
        return 2
    self_name = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    if a.board_file:
        try:
            text = Path(a.board_file).read_text(encoding="utf-8")
        except OSError:
            text = None
    else:
        text = read_board(a.since)
    out = {"node": key}
    if text is None:
        out["board_unreadable"] = True
        by = []
    else:
        by = others_on(parse_posts(text), key, self_name)
    if by:
        out.update(verdict="defer", by=by)
    else:
        out["verdict"] = "write"
        if not a.no_post:
            ok, err = post_intent(key)
            out["posted"] = ok
            if err:
                out["post_error"] = err
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
