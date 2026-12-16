#!/usr/bin/env python3
"""held_goal_news -- tell a session about a new board post on the goal it holds ().

WHY. A session reads the board between goals, so an answer posted while it works on one waits until it stops. Measured
2026-12-08 on two holders at once. One asked for a ruling at 04:58Z and polled with `board-read.sh --since 90s`: the
reader took no seconds, the session's own grep hid the error, and the ruling of 05:49Z went unseen. The other gave its
goal up at 06:10Z for want of a word that had been on the board since 05:49Z.

WHAT. retrieval-pulse-hook.sh runs this after a tool call, at most once in two minutes per session. It prints a short
note for each coordination post that (1) this session did not write, (2) carries the id of a goal this session holds in
its tags, as the id or as target:<id>, and (3) is newer than this session's claim. Each post is shown once. It changes
nothing and decides nothing. An agent has many sessions, and the merge job posts in alpha's name, so "did not write" is
read from the post's session id and not from its author: a job's post carries none.

COST. A session that has claimed nothing pays one file test. Any other pays one board read from the local daemon every
two minutes, and a goal read only when a post matches. Any error prints nothing and exits 0, and leaves the cursor
where it was, so the next run looks again.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CLAIMS_NAME = "body-claims"          # one goal id a line, appended by every claim this session makes
STATE_NAME = "held-goal-news.json"
RECENT_CLAIMS = 8                    # a session holds one or two goals; the store decides which it still holds
FIRST_LOOK = timedelta(hours=2)
OVERLAP = timedelta(minutes=10)      # a post can reach this box some minutes after its own stamp
MAX_SHOWN = 3
EXCERPT = 400
KEEP_SEEN = 200
READ_TIMEOUT_S = 8
SKIP_TYPES = ("claim", "complete")
# Tests give a shell command in place of each read.
BOARD_ENV, GOAL_ENV = "HELD_GOAL_NEWS_BOARD_CMD", "HELD_GOAL_NEWS_GOAL_CMD"


def _ts(value):
    try:
        return datetime.fromisoformat(str(value)[:19])
    except (TypeError, ValueError):
        return None


def _same_session(a, b):
    """The vessel's session ids carry no dashes; Claude Code's do."""
    a, b = (str(x or "").replace("-", "").lower() for x in (a, b))
    return bool(a) and a == b


def _run(agent, env_cmd, script, *args):
    override = os.environ.get(env_cmd)
    if override:
        # Route through the resolved bash (guard-580): on Windows shell=True is cmd.exe,
        # where ';' does not chain commands. [BASH, "-c", cmd] works on both platforms.
        from _runtime_bash import BASH
        out = subprocess.run([BASH, "-c", override], capture_output=True, text=True, timeout=READ_TIMEOUT_S)
    else:
        from _runtime_bash import bash_cmd  # never a bare "bash" argv (guard-580)
        out = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                             timeout=READ_TIMEOUT_S, env=dict(os.environ, MIND_AGENT=agent))
    if out.returncode != 0:
        raise RuntimeError(f"{script} rc {out.returncode}")
    return out.stdout


def read_posts(agent, since):
    """The coordination posts since a time, oldest first. Raises on any failure."""
    text = _run(agent, BOARD_ENV, "board-read.sh", "--channel", "coordination", "--since",
                since.strftime("%Y-%m-%dT%H:%M:%S"), "--json")
    posts = []
    for line in text.split("\n"):  # not splitlines(): a post may hold U+2028
        if line.strip().startswith("{"):
            post = json.loads(line)
            if post.get("id"):
                posts.append(post)
    return sorted(posts, key=lambda p: str(p.get("timestamp")))


def read_goal(agent, goal_id):
    """The goal's record, or None. Raises on any failure."""
    rows = json.loads(_run(agent, GOAL_ENV, "aspirations-query.sh", "--goal-field", "id", goal_id, "--full"))
    for g in rows if isinstance(rows, list) else [rows]:
        if isinstance(g, dict) and goal_id in (g.get("id"), g.get("goal_id")):
            return g
    return None


def recent_claims(session_dir):
    out = []
    for g in reversed((session_dir / CLAIMS_NAME).read_text(encoding="utf-8").split()):
        if g not in out:
            out.append(g)
        if len(out) == RECENT_CLAIMS:
            break
    return out


def about(post, sid, goal_ids):
    """Which of goal_ids a post is about that this session did not write, or None."""
    tags = post.get("tags") or []
    if _same_session(post.get("session_id"), sid) or post.get("type") in SKIP_TYPES or "acknowledged" in tags:
        return None
    return next((g for g in goal_ids if g in tags or f"target:{g}" in tags), None)


def note(post, goal_id, now):
    at = _ts(post.get("timestamp"))
    text = " ".join(str(post.get("text") or "").split())
    cut = text[:EXCERPT] + (" ..." if len(text) > EXCERPT else "")
    hours = int((now - at).total_seconds() // 3600) + 1
    return (f"[held-goal-news] You hold {goal_id}, and {post.get('author')} posted about it at {at:%H:%M}Z "
            f"({post['id']}): \"{cut}\" Read all of it before your next step: bash core/scripts/board-read.sh "
            f"--channel coordination --since {hours}h --json | grep {post['id']}")


def news(session_dir, sid, agent, now, posts=read_posts, goal=read_goal):
    """The notes to print, oldest first; moves this session's cursor."""
    if not (session_dir / CLAIMS_NAME).exists():
        return []
    ids = recent_claims(session_dir)
    state_path = session_dir / STATE_NAME
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        since, seen = _ts(state["since"]), list(state["seen"])
    except (OSError, ValueError, KeyError, TypeError):
        since, seen = None, []
    since = since - OVERLAP if since else now - FIRST_LOOK
    held, found = {}, []
    for post in posts(agent, since):
        goal_id = about(post, sid, ids)
        at = _ts(post.get("timestamp"))
        if goal_id is None or at is None or post["id"] in seen:
            continue
        if goal_id not in held:
            held[goal_id] = goal(agent, goal_id)
        record = held[goal_id]
        if not record or not _same_session(record.get("claimed_by_sid"), sid):
            continue
        claimed = _ts(record.get("claimed_at"))
        if claimed is not None and at <= claimed:
            continue
        found.append((post, goal_id))
    seen = (seen + [p["id"] for p, _ in found])[-KEEP_SEEN:]
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"since": now.strftime("%Y-%m-%dT%H:%M:%S"), "seen": seen}), encoding="utf-8")
    os.replace(tmp, state_path)
    lines = [note(p, g, now) for p, g in found[-MAX_SHOWN:]]
    if len(found) > MAX_SHOWN:
        lines.insert(0, f"[held-goal-news] {len(found)} new posts are about goals you hold; the newest {MAX_SHOWN} follow.")
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--agent", required=True)
    ap.add_argument("--sid", required=True)
    ap.add_argument("--session-dir", required=True)
    args = ap.parse_args(argv)
    try:
        sys.path.insert(0, str(SCRIPT_DIR))
        now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
        for line in news(Path(args.session_dir), args.sid, args.agent, now):
            print(line)
    except Exception:  # noqa: BLE001 -- a hook step must never cost a tool call
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
