#!/usr/bin/env python3
"""The all-blocked path's signal scan (aspirations-all-blocked Step B2.5), done once.

When every goal is blocked and aspiration generation found nothing, Step B2.5
looks for a concrete signal to act on before it lets the agent idle. The model
read two board channels and the unreflected pipeline, filtered each by hand,
built a signal per match, dropped the blocked categories and took the first.
That is filtering. This script does it and prints the ordered signals and the
one to act on; the model still writes the goal.

Sources, in the skill's priority order:
  S2 board_post   coordination, last 72h: a post addressed to this agent (a tag
                  naming it, or a `requires_action_by:` tag naming it) and not
                  written by it. The skill also named an `audience` field; board
                  records have none, and `requires_action_by:` is the board's
                  routing tag, so that is what is read.
  S3 finding      findings, last 7d: tagged `actionable`, or `insight_trigger`
                  with a `requires_action_by:` tag naming this agent; with no
                  goal-id tag (g-N-N) and no reply from this agent in the window.
  S4 unreflected_hypothesis   `pipeline-read.sh --unreflected`, resolved_at in
                  the last 14 days. A record with no resolved_at is counted as
                  undated and left out, never guessed.

Names compare without the `@deployment` qualifier and without case.

Output (`--json`, else readable text): per-source status ("ok", "absent",
"unreadable"), the signals in order, `viable` after `--blocked-category`
filtering, `chosen` (the first viable, or null), and `complete`: false when a
source could not be read, so an empty result is not proof that nothing fired.
Exits 0, or 2 when no agent name is given; a read failure is reported, not raised.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

ABSENT_MARK = "is empty or does not exist"
REQ_RE = re.compile(r"^requires_action_by:(.+)$")
GOAL_ID_RE = re.compile(r"^g-\d+-\d+$")
WINDOWS = {"coordination": "72h", "findings": "7d"}
HYPOTHESIS_DAYS = 14


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/" + script, *args)


def _name(s):
    return str(s or "").split("@", 1)[0].strip().lower()


def _tags(post):
    t = post.get("tags") or []
    return [str(x) for x in t] if isinstance(t, list) else []


def asks(post):
    out = set()
    for t in _tags(post):
        m = REQ_RE.match(t)
        if m:
            out.add(_name(m.group(1)))
    return out


def addressed_to(post, me):
    return me in asks(post) or any(_name(t) == me for t in _tags(post) if not REQ_RE.match(t))


def _lines(text):
    recs, bad = [], 0
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(obj, dict):
            recs.append(obj)
        else:
            bad += 1
    return recs, bad


def read_board(channel, run):
    rc, out, err = run(_bash("board-read.sh", "--channel", channel,
                             "--since", WINDOWS[channel], "--json"))
    if rc != 0:
        why = (err or out or "").strip().splitlines()
        return {"status": "unreadable",
                "error": "board-read.sh %s rc=%s %s" % (channel, rc, why[-1] if why else "")}, []
    if ABSENT_MARK in (out or "") and not (out or "").lstrip().startswith("{"):
        return {"status": "absent"}, []
    recs, bad = _lines(out)
    return {"status": "ok", "read": len(recs), "bad_lines": bad}, recs


def read_pipeline(run):
    rc, out, err = run(_bash("pipeline-read.sh", "--unreflected"))
    if rc != 0:
        why = (err or out or "").strip().splitlines()
        return {"status": "unreadable",
                "error": "pipeline-read.sh rc=%s %s" % (rc, why[-1] if why else "")}, []
    try:
        data = json.loads(out or "")
    except ValueError:
        return {"status": "unreadable", "error": "pipeline-read.sh output is not JSON"}, []
    if not isinstance(data, list):
        return {"status": "unreadable", "error": "pipeline-read.sh did not return a list"}, []
    recs = [r for r in data if isinstance(r, dict)]
    return {"status": "ok", "read": len(recs)}, recs


def _first_line(text, n=60):
    s = str(text or "").strip().splitlines()
    return (s[0] if s else "")[:n]


def _category(post, default):
    for t in _tags(post):
        if t.startswith("category:") and t[9:].strip():
            return t[9:].strip()
    return default


def board_signals(posts, me):
    out = []
    for p in posts:
        if _name(p.get("author")) == me or not addressed_to(p, me):
            continue
        out.append({
            "kind": "board_post", "id": p.get("id"),
            "title": "Respond to %s from %s" % (p.get("id"), p.get("author")),
            "origin_signal": ("review_request:" if p.get("type") == "review-request"
                              else "board_post:") + str(p.get("id")),
            "category": "coordination",
        })
    return out


def finding_signals(posts, me):
    replied = {p.get("reply_to") for p in posts
               if p.get("reply_to") and _name(p.get("author")) == me}
    out = []
    for p in posts:
        tags = _tags(p)
        if p.get("reply_to"):
            continue
        wanted = "actionable" in tags or ("insight_trigger" in tags and me in asks(p))
        if not wanted or any(GOAL_ID_RE.match(t) for t in tags) or p.get("id") in replied:
            continue
        out.append({
            "kind": "finding", "id": p.get("id"),
            "title": "Act on finding %s: %s" % (p.get("id"), _first_line(p.get("text"))),
            "origin_signal": "board_post:" + str(p.get("id")),
            "category": _category(p, "investigation"),
        })
    return out


def _parse_ts(s):
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=None) if dt.tzinfo else dt


def hypothesis_signals(records, now, days=HYPOTHESIS_DAYS):
    cut = now - timedelta(days=days)
    out, undated = [], 0
    for r in records:
        ts = _parse_ts(r.get("resolved_at")) if r.get("resolved_at") else None
        if ts is None:
            undated += 1
            continue
        if ts >= cut:
            out.append({
                "kind": "unreflected_hypothesis", "id": r.get("id"),
                "title": "Reflect + encode outcome of %s" % r.get("id"),
                "origin_signal": "resolved_hypothesis:%s" % r.get("id"),
                "category": "knowledge",
            })
    return out, undated


def scan(me, blocked=(), now=None, run=default_run):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    sources, signals = {}, []
    st, posts = read_board("coordination", run)
    sources["coordination"] = st
    signals += board_signals(posts, me)
    st, posts = read_board("findings", run)
    sources["findings"] = st
    signals += finding_signals(posts, me)
    st, recs = read_pipeline(run)
    hyp, undated = hypothesis_signals(recs, now)
    if st["status"] == "ok":
        st["undated"] = undated
    sources["pipeline"] = st
    signals += hyp
    blocked = set(blocked)
    viable = [s for s in signals if s["category"] not in blocked]
    return {
        "agent": me, "sources": sources, "signals": signals, "viable": viable,
        "chosen": viable[0] if viable else None,
        "complete": all(s["status"] != "unreadable" for s in sources.values()),
    }


def render(r):
    lines = ["idle-signals for %s: %d signal(s), %d viable" % (
        r["agent"], len(r["signals"]), len(r["viable"]))]
    for name, st in r["sources"].items():
        extra = " (%s)" % st["error"] if st.get("error") else ""
        lines.append("  %s: %s%s" % (name, st["status"], extra))
    for s in r["viable"]:
        lines.append("  %s %s -> %s [%s]" % (s["kind"], s["id"], s["origin_signal"], s["category"]))
    if r["chosen"]:
        c = r["chosen"]
        lines.append("chosen: %s | title: %s | origin_signal: %s | category: %s" % (
            c["kind"], c["title"], c["origin_signal"], c["category"]))
    else:
        lines.append("chosen: none")
    if not r["complete"]:
        lines.append("INCOMPLETE: a source could not be read; no signal is not proof of none")
    return "\n".join(lines)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", default=None,
                    help="this agent's name (default $MIND_AGENT, then $MIND_AGENT)")
    ap.add_argument("--blocked-category", action="append", default=[],
                    help="a category to drop (repeatable): constraint_context.blocked_resources")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    me = _name(a.agent or os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT"))
    if not me:
        print("idle-signals: no agent name (pass --agent or set MIND_AGENT)", file=sys.stderr)
        return 2
    r = scan(me, a.blocked_category, run=run)
    print(json.dumps(r, ensure_ascii=False) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
