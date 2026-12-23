#!/usr/bin/env python3
"""Partner beliefs about this agent, weighted, for /fresh-eyes-review Phase 2.6b.

Phase 2.6b had the model walk every partner's agent_status.<partner>.beliefs
in team-state, keep the beliefs `about` this agent, compute staleness_days and
weight (confidence x 1.0 when observed within 14 days, else x 0.5), and search
every board channel for a post of its own, addressed to the belief's holder and
dated after the belief's last_observed, that already answered it (guard-5863).
That is filtering, date arithmetic and a board join; this script does it.
Reading each belief in full and classifying it stays with the model, so every
belief is printed WHOLE, never sliced (guard-1421).

"Addressed to the holder": a post by this agent, after last_observed, whose tags
name the holder or that replies to a post the holder wrote. Every live board
channel is read (all channels, not two: g-115-4405), 60 days back. When the
board cannot be read, `answered_check` is "unread" and answered_by stays null:
an unread board is never reported as "not answered".

Output: {"self", "signals": [{holder, claim, confidence, last_observed,
staleness_days, weight, answered_by}], "answered_check", "channels_read"},
signals by weight, highest first. A belief with no parseable last_observed gets
staleness_days null and the stale weight.

Usage: partner-beliefs.py [--team-file F] [--board-file F] [--since 60d]
Exit 0 with JSON; exit 2 with {"error": ...} when team-state cannot be read.
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

FRESH_DAYS = 14
EXCLUDE = ("-reads.jsonl", "-archive.jsonl")
TIMEOUT = 60


def _run(script, *args):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args),
                          capture_output=True, text=True, timeout=TIMEOUT)


def _parse_ts(v):
    if not v:
        return None
    try:
        t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        try:
            t = dt.datetime.combine(dt.date.fromisoformat(str(v)[:10]), dt.time())
        except ValueError:
            return None
    return t.replace(tzinfo=None)


def _tags(post):
    t = post.get("tags")
    if isinstance(t, str):
        t = t.split(",")
    return {str(x).strip() for x in (t or []) if str(x).strip()}


def channels():
    try:
        from _paths import WORLD_DIR
        from _board_paths import segment_parent
    except Exception:
        return []
    if not WORLD_DIR:
        return []
    board = Path(WORLD_DIR) / "board"
    if not board.is_dir():
        return []
    names = set()
    for p in board.glob("*.jsonl"):
        if p.name.endswith(EXCLUDE):
            continue
        names.add(segment_parent(p.name) or p.name[:-len(".jsonl")])
    return sorted(names)


def read_board(since):
    """All posts on every live channel, or None when nothing could be read."""
    posts, read = [], 0
    for ch in channels():
        try:
            p = _run("board-read.sh", "--channel", ch, "--since", since, "--json")
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode != 0:
            continue
        read += 1
        for line in p.stdout.splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                posts.append(rec)
    return (posts, read) if read else (None, 0)


def answered(posts, self_name, holder, after):
    by_id = {str(p.get("id")): p for p in posts if p.get("id")}
    best = None
    for p in posts:
        if str(p.get("author") or "") != self_name:
            continue
        ts = _parse_ts(p.get("timestamp"))
        if ts is None or (after is not None and ts <= after):
            continue
        parent = by_id.get(str(p.get("reply_to"))) if p.get("reply_to") else None
        if holder in _tags(p) or (parent and str(parent.get("author") or "") == holder):
            if best is None or ts < best[0]:
                best = (ts, p.get("id"))
    return best[1] if best else None


def signals(agent_status, self_name, posts, today):
    out = []
    for holder, st in sorted((agent_status or {}).items()):
        if holder == self_name or not isinstance(st, dict):
            continue
        for b in st.get("beliefs") or []:
            if not isinstance(b, dict) or str(b.get("about") or "") != self_name:
                continue
            try:
                conf = float(b.get("confidence") or 0)
            except (TypeError, ValueError):
                conf = 0.0
            seen = _parse_ts(b.get("last_observed"))
            stale = (today - seen.date()).days if seen else None
            weight = round(conf * (1.0 if stale is not None and stale <= FRESH_DAYS else 0.5), 4)
            out.append({"holder": holder, "claim": b.get("belief", ""), "confidence": conf,
                        "last_observed": b.get("last_observed"), "staleness_days": stale,
                        "weight": weight,
                        "answered_by": answered(posts, self_name, holder, seen) if posts is not None else None})
    out.sort(key=lambda s: (-s["weight"], s["holder"]))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--team-file", help="team-state JSON (tests)")
    ap.add_argument("--board-file", help="JSONL board posts (tests)")
    ap.add_argument("--since", default="60d")
    ap.add_argument("--today", help="YYYY-MM-DD (tests)")
    a = ap.parse_args(argv)
    try:
        if a.team_file:
            team = json.loads(Path(a.team_file).read_text(encoding="utf-8"))
        else:
            p = _run("team-state-read.sh", "--json")
            if p.returncode != 0:
                raise RuntimeError(f"team-state-read exit {p.returncode}: {p.stderr.strip()[:200]}")
            team = json.loads(p.stdout)
        if not isinstance(team, dict):
            raise RuntimeError("team-state is not an object")
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    if a.board_file:
        posts = [json.loads(line) for line in Path(a.board_file).read_text(encoding="utf-8").splitlines()
                 if line.strip()]
        read = 1
    else:
        posts, read = read_board(a.since)
    self_name = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    today = dt.date.fromisoformat(a.today) if a.today else dt.datetime.now().date()
    out = {"self": self_name,
           "signals": signals(team.get("agent_status"), self_name, posts, today),
           "answered_check": "read" if posts is not None else "unread",
           "channels_read": read}
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
