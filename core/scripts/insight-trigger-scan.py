#!/usr/bin/env python3
"""Insight-trigger scan for /aspirations-select (cross-agent findings on our goals).

Every iteration, select read 24 hours of the findings board and, for each
finding tagged insight_trigger, had the model parse severity / affects /
requires_action_by / action_type from the tags, drop triggers not addressed to
this agent (no requires_action_by matches no one; the @env-qualified form
counts, as in insight-trigger-gate.py) or already replied to by this agent, and look up each affected
goal's status so a trigger whose goals have all gone terminal is acked as stale
instead of acted on (g-115-2969). All of that is parsing, filtering and
lookups; this script does it. Responding to an actionable trigger (an
Investigate goal, a constraint note, ...) stays with the model.

One board read (no --type, so this agent's replies are visible too; guard-6755)
covers both the triggers (type == finding) and the reply check (a post by this
agent whose reply_to is the finding's id). Goal status comes from
`aspirations-query.sh --goal-field id <gid>`: live or archived rows, or an
eviction-census tombstone (terminal_status). A superseded copy never counts.
Terminal = completed, skipped, expired. A goal no store can place is
`unknown` and is kept with the live ones, so it is never silently dropped.

A trigger without a valid severity tag counts as `informs`, as in
insight-trigger-gate.py.

Output: actionable (id, severity, action_type, affected_live,
affected_terminal, affected_unknown, text), stale (id, affected), and counts of
skipped_other_agent / skipped_replied. With --ack-stale the fixed stale ack is
posted as a reply to each stale trigger (`acked` lists them).

Usage: insight-trigger-scan.py [--since 24h] [--ack-stale] [--board-file F] [--status-file F]
Exit 0 with JSON; exit 2 with {"error": ...} when the board cannot be read.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TERMINAL = {"completed", "skipped", "expired"}
SEVERITIES = ("invalidates", "constrains", "enables", "informs")
TIMEOUT = 60


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, timeout=TIMEOUT)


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
    return [str(x).strip() for x in (t or []) if str(x).strip()]


def parse_trigger(post):
    tags = _tags(post)
    if "insight_trigger" not in tags:
        return None
    out = {"id": post.get("id"), "severity": "informs", "affects": [], "requires_action_by": None,
           "action_type": None, "text": post.get("text", "")}
    for t in tags:
        key, sep, val = t.partition(":")
        if not sep:
            continue
        if key == "severity" and val in SEVERITIES:
            out["severity"] = val
        elif key == "affects" and val and val not in out["affects"]:
            out["affects"].append(val)
        elif key == "requires_action_by":
            out["requires_action_by"] = val
        elif key == "action_type":
            out["action_type"] = val
    return out


def goal_status(gid):
    try:
        p = _run("aspirations-query.sh", "--goal-field", "id", gid)
        rows = json.loads(p.stdout) if p.returncode == 0 else None
    except (ValueError, OSError, subprocess.TimeoutExpired):
        rows = None
    if not isinstance(rows, list):
        return "unknown"
    live = [r for r in rows if isinstance(r, dict) and r.get("status") != "superseded"]
    for r in live:
        s = r.get("status") or r.get("terminal_status")
        if s:
            return s
    return "unknown"


def _targets(tag, self_name):
    """requires_action_by names this agent, bare or @env-qualified ()."""
    try:
        from _paths import ENVIRONMENT_ID
        from peer_surface import routing_tag_targets_agent
        return bool(routing_tag_targets_agent(tag, self_name, ENVIRONMENT_ID))
    except Exception:
        return tag == self_name


def scan(posts, self_name, status_of, targets=_targets):
    replied = {str(p.get("reply_to")) for p in posts
               if str(p.get("author") or "") == self_name and p.get("reply_to")}
    out = {"actionable": [], "stale": [], "skipped_other_agent": 0, "skipped_replied": 0}
    for p in posts:
        if p.get("type") not in (None, "finding"):
            continue
        trig = parse_trigger(p)
        if trig is None:
            continue
        rab = trig["requires_action_by"]
        if not rab or not targets(rab, self_name):
            out["skipped_other_agent"] += 1
            continue
        if str(trig["id"]) in replied:
            out["skipped_replied"] += 1
            continue
        live, term, unk = [], [], []
        for gid in trig["affects"]:
            s = status_of(gid)
            (term if s in TERMINAL else unk if s == "unknown" else live).append(gid)
        if trig["affects"] and not live and not unk:
            out["stale"].append({"id": trig["id"], "affected": trig["affects"]})
            continue
        out["actionable"].append({"id": trig["id"], "severity": trig["severity"],
                                  "action_type": trig["action_type"], "affected_live": live,
                                  "affected_terminal": term, "affected_unknown": unk,
                                  "text": trig["text"]})
    return out


def ack_stale(stale):
    acked = []
    for s in stale:
        msg = (f"Stale insight trigger — affected goal(s) {', '.join(s['affected'])} already "
               f"terminal at scan time; no action taken (g-115-2969)\n")
        try:
            p = _run("board-post.sh", "--reply-to", str(s["id"]), stdin=msg)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode == 0:
            acked.append(s["id"])
    return acked


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--since", default="24h")
    ap.add_argument("--ack-stale", action="store_true")
    ap.add_argument("--board-file", help="read findings posts from a file (tests)")
    ap.add_argument("--status-file", help="JSON {goal_id: status} instead of queries (tests)")
    a = ap.parse_args(argv)
    try:
        if a.board_file:
            text = Path(a.board_file).read_text(encoding="utf-8")
        else:
            p = _run("board-read.sh", "--channel", "findings", "--since", a.since, "--json")
            if p.returncode != 0:
                raise RuntimeError(f"board-read exit {p.returncode}: {p.stderr.strip()[:200]}")
            text = p.stdout
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    if a.status_file:
        table = json.loads(Path(a.status_file).read_text(encoding="utf-8"))
        status_of = lambda g: table.get(g, "unknown")  # noqa: E731
    else:
        cache = {}
        status_of = lambda g: cache.setdefault(g, goal_status(g))  # noqa: E731
    self_name = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    out = scan(parse_posts(text), self_name, status_of)
    if a.ack_stale and out["stale"]:
        out["acked"] = ack_stale(out["stale"])
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
