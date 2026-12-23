#!/usr/bin/env python3
"""Render /prime's Boredom line and pending-encodings block, by script.

/prime had the model read loop_state (step 9) and the last 30 minutes of
coordination-channel encoding posts (step 5.5a), keep the posts by other
agents, and then in Phase 4 compose two fixed-format displays: the Boredom
line (routine_streak_global, the top 3 per-goal streaks, the session's
routine ratio, a warning at 4 or more) and one "author -> node (Nm ago)" line
per pending encoding. Both are fixed formats over a few fields; this script
prints them ready to render.

Reads are the step's own: `wm-read.sh loop_state --json` and
`board-read.sh --channel coordination --type encoding --since 30m --json
--mark-read` (each displayed post is marked read, g-304-03). Keys as step 9
names them: signals.routine_streak_global, routine_streaks,
signals.routine_count_total and counted_goals_this_session (the list;
goals_completed_this_session is an int counter). The auto-deep ceiling is
recurring.routine_streak_global_ceiling (default 5).

Usage: prime-signal-lines.py [--agent NAME] [--json]
Prints the Boredom line (omitted on a clean streak state) and the pending
encodings block (omitted when empty); --json prints the parts instead.
An unreadable source omits its part and says so on stderr. Exit 0 always:
priming must never block on a display.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 60
WARN_AT = 4


def _run(script, *args):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, timeout=TIMEOUT)


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def ceiling():
    try:
        import yaml
        cfg = yaml.safe_load((SCRIPT_DIR.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
        v = ((cfg or {}).get("recurring") or {}).get("routine_streak_global_ceiling")
        return v if isinstance(v, int) and v > 0 else 5
    except Exception:
        return 5


def boredom_line(loop_state, ceil=5):
    """The Boredom line, or None on a clean streak state."""
    ls = loop_state if isinstance(loop_state, dict) else {}
    signals = ls.get("signals") if isinstance(ls.get("signals"), dict) else {}
    glob = _int(signals.get("routine_streak_global"))
    per_goal = ls.get("routine_streaks") if isinstance(ls.get("routine_streaks"), dict) else {}
    total = _int(signals.get("routine_count_total"))
    done = ls.get("counted_goals_this_session")
    done = done if isinstance(done, list) else []
    top = sorted(((g, _int(n)) for g, n in per_goal.items() if _int(n) > 0), key=lambda x: (-x[1], x[0]))[:3]
    if glob == 0 and not top:
        return None
    top3 = ", ".join(f"{g}={n}" for g, n in top) or "none"
    ratio = f"{total}/{len(done)} routine" if done else f"{total} routine"
    line = (f"Boredom: {'⚠ ' if glob >= WARN_AT else ''}routine_streak_global={glob} "
            f"(auto-deep at {ceil}) | per-goal: {top3} | session: {ratio}")
    return line + (" — pattern-matching risk" if glob >= WARN_AT else "")


def _parse_ts(s):
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)  # project timestamps are naive UTC


def pending_encodings(posts, agent, now=None):
    now = now or datetime.now(timezone.utc)
    out = []
    for p in posts:
        if not isinstance(p, dict) or p.get("author") == agent:
            continue
        tags = p.get("tags") if isinstance(p.get("tags"), list) else []
        t = _parse_ts(p.get("timestamp"))
        out.append({"author": p.get("author") or "?", "node_key": tags[0] if tags else "?",
                    "minutes_ago": max(0, int((now - t).total_seconds() // 60)) if t else None,
                    "text": p.get("text") or ""})
    return out


def encodings_block(entries):
    if not entries:
        return []
    return ["Pending encodings (cross-agent, 30m):"] + [
        f"  {e['author']} → {e['node_key']} ({e['minutes_ago'] if e['minutes_ago'] is not None else '?'}m ago)"
        for e in entries]


def read_loop_state():
    try:
        p = _run("wm-read.sh", "loop_state", "--json")
        if p.returncode != 0:
            return None, f"wm-read.sh exit {p.returncode}"
        v = json.loads(p.stdout) if p.stdout.strip() else None
    except (ValueError, OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)[:120]
    return (v if isinstance(v, dict) else {}), None  # null = fresh start: all zeros


def read_encoding_posts():
    try:
        p = _run("board-read.sh", "--channel", "coordination", "--type", "encoding",
                 "--since", "30m", "--json", "--mark-read")
        if p.returncode != 0:
            return None, f"board-read.sh exit {p.returncode}"
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)[:120]
    posts = []
    for ln in p.stdout.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            posts.append(json.loads(ln))
        except ValueError:
            continue
    return posts, None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or "")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    ls, lerr = read_loop_state()
    posts, perr = read_encoding_posts()
    for what, err in (("loop_state", lerr), ("encoding posts", perr)):
        if err:
            print(f"prime-signal-lines: {what} unreadable ({err}); its part is omitted", file=sys.stderr)
    boredom = boredom_line(ls, ceiling()) if ls is not None else None
    pending = pending_encodings(posts or [], a.agent)
    if a.json:
        print(json.dumps({"boredom": boredom, "pending_encodings": pending,
                          "unreadable": [w for w, e in (("loop_state", lerr), ("encoding posts", perr)) if e]},
                         ensure_ascii=False))
        return 0
    for line in ([boredom] if boredom else []) + encodings_block(pending):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
