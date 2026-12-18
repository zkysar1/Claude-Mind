#!/usr/bin/env python3
"""board_carrier_scan.py — DETECTIVE half of the carrier-goal advisory ().

The post-time gate (peer_surface.carrier_goal_advisory, called from board.py and the
daemon's board_write.py) catches an ask-with-no-carrier at POST time. This scan is the
second half: it lists the ASKS that aged on the board with NO carrier goal and NO reply —
work nobody is accountable for. It is a read-only report; it posts nothing and files
nothing.

A post is an AGED UNADDRESSED ASK when ALL of:
  (a) it is a genuine ask-to-file under the narrow predicate
      (peer_surface._carrier_advisory_predicate — ask type, not mechanical, no goal
      carrier target);
  (b) NO goal in ANY status carries origin_signal naming this post
      (board_triage.goal_origin -> board_post:<id> / review_request:<id>);
  (c) it has aged past --min-age-minutes (default 60) since its timestamp; and
  (d) no other post replies to it (reply_to == this id) in the window.

Usage:
  bash core/scripts/board_carrier_scan.py [--window-hours 96] [--min-age-minutes 60]
                                          [--channel coordination] [--json]

Reads board via board-read.sh and goals via board_triage._real_find_goal (the same
carrier check board-triage's dispose uses), so the two cannot drift.
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402
import board_triage  # noqa: E402
from peer_surface import _carrier_advisory_predicate  # noqa: E402


def _read_posts(channel, window_hours):
    """One coordination (or other) channel's posts in the window, as JSONL rows."""
    since = (datetime.utcnow() - timedelta(hours=window_hours)).strftime(
        "%Y-%m-%dT%H:%M:%S")
    cmd = bash_cmd(str(_SCRIPT_DIR / "board-read.sh"),
                   "--channel", channel, "--since", since, "--json")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit(f"board-read.sh failed (rc={proc.returncode}): "
                         f"{proc.stderr.strip()[:300]}")
    posts = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            posts.append(json.loads(line))
        except ValueError:
            continue
    return posts


def _carrier_goal_for(post):
    """Id of an existing goal (any status) carrying this post as origin_signal, else None."""
    msg_id = str(post.get("id") or "")
    if not msg_id:
        return None
    origin = board_triage.goal_origin(msg_id, post.get("type"))
    try:
        return board_triage._real_find_goal(origin)
    except Exception:
        # A failed carrier query must not crash the scan; treat as "no carrier found"
        # and let the post through (it will be re-checked on the next run).
        return None


def _replied_ids(posts):
    """Set of msg-ids that are the reply_to of some other post in the window."""
    return {str(p.get("reply_to")) for p in posts
            if p.get("reply_to") and str(p.get("reply_to")).strip()}


def _age_minutes(post):
    ts = str(post.get("timestamp") or "")
    try:
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return (datetime.utcnow() - when).total_seconds() / 60.0


def scan(channel, window_hours, min_age_minutes):
    posts = _read_posts(channel, window_hours)
    replied = _replied_ids(posts)
    aged = []
    for p in posts:
        if not _carrier_advisory_predicate(p.get("type"), p.get("text"),
                                           p.get("tags") or []):
            continue
        msg_id = str(p.get("id") or "")
        if msg_id in replied:
            continue
        age = _age_minutes(p)
        if age is None or age < min_age_minutes:
            continue
        carrier = _carrier_goal_for(p)
        if carrier:
            continue
        aged.append({
            "id": msg_id,
            "author": p.get("author"),
            "type": p.get("type"),
            "timestamp": p.get("timestamp"),
            "age_minutes": round(age, 1),
            "tags": [t for t in (p.get("tags") or [])
                     if str(t).lower().startswith("requires_action_by:")],
            "text": (p.get("text") or "")[:160],
        })
    aged.sort(key=lambda r: r["timestamp"])
    return aged


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--channel", default="coordination")
    ap.add_argument("--window-hours", type=int, default=96)
    ap.add_argument("--min-age-minutes", type=int, default=60)
    ap.add_argument("--json", action="store_true",
                    help="emit a JSON array instead of display lines")
    args = ap.parse_args()

    aged = scan(args.channel, args.window_hours, args.min_age_minutes)
    if args.json:
        print(json.dumps(aged, ensure_ascii=False, indent=2))
        return
    print(f"board_carrier_scan: {len(aged)} aged unaddressed ask(s) on "
          f"'{args.channel}' (window {args.window_hours}h, min age "
          f"{args.min_age_minutes}m) with no carrier goal and no reply:")
    for r in aged:
        print(f"  {r['id']}  {r['author']}  [{r['type']}]  "
              f"age={r['age_minutes']}m  rab={','.join(r['tags']) or '-'}")
        print(f"      {r['text']}")


if __name__ == "__main__":
    main()