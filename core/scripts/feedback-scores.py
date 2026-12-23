#!/usr/bin/env python3
"""Execution feedback for goal creation, read and averaged once.

create-aspiration Step 1.5 had the model read the board's `feedback` channel
(type execution-feedback, last 7 days), parse each message's JSON text, average
three 1-5 scores, count high-friction posts, compare each average with 3.0 and
collect the notes. That is arithmetic. This script does it; the model only
decides how the printed lines change the goals it is about to write.

The payload each message carries is the one `state-update-audit.sh
execution-feedback` posts (core/config/conventions/board.md, "Execution
Feedback Schema"): goal_id, created_by, executed_by, clarity, scope_accuracy,
verification_quality, friction, notes.

Output (`--json`, else readable text):
  status     "ok", "absent" (the daemon's "is empty or does not exist" line)
             or "unreadable" (board-read.sh failed; the reason is in `error`).
  messages   messages read in the window.
  scores     per field: n (messages with a number in 1-5) and mean
             (rounded to 2 places, null when n is 0).
  below      fields whose mean is under the threshold, each with the line
             the skill prints.
  high_friction  messages whose friction is "high".
  notes      non-empty notes, with goal_id and executed_by.
  bad        messages whose text was not a JSON object, plus scores outside
             1-5 or not numbers. Counted, never folded into an average.
Exits 0 on "ok" and "absent", 2 on "unreadable".
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

ABSENT_MARK = "is empty or does not exist"
THRESHOLD = 3.0
# field -> (short name, the line create-aspiration Step 1.5 prints)
FIELDS = (
    ("clarity", "clarity",
     "Goal clarity averaging {m}/5 — improving descriptions"),
    ("scope_accuracy", "scope",
     "Scope accuracy averaging {m}/5 — calibrating estimates"),
    ("verification_quality", "verify",
     "Verification quality averaging {m}/5 — improving checks"),
)


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _read_cmd(since):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/board-read.sh", "--channel", "feedback",
                    "--type", "execution-feedback", "--since", since, "--json")


def _payload(msg):
    """The message's feedback object, or None when its text is not one."""
    text = msg.get("text")
    if isinstance(text, dict):
        return text
    try:
        obj = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _score(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and 1 <= v <= 5:
        return float(v)
    return None


def summarize(records, threshold=THRESHOLD):
    totals = {f: [] for f, _s, _l in FIELDS}
    bad, high, notes = 0, 0, []
    for msg in records:
        p = _payload(msg)
        if p is None:
            bad += 1
            continue
        for f, _s, _l in FIELDS:
            if f not in p:
                continue
            s = _score(p[f])
            if s is None:
                bad += 1
            else:
                totals[f].append(s)
        if str(p.get("friction") or "").strip().lower() == "high":
            high += 1
        note = str(p.get("notes") or "").strip()
        if note:
            notes.append({"goal_id": p.get("goal_id"),
                          "executed_by": p.get("executed_by"), "notes": note})
    scores, below = {}, []
    for f, short, line in FIELDS:
        vals = totals[f]
        mean = round(sum(vals) / len(vals), 2) if vals else None
        scores[f] = {"n": len(vals), "mean": mean}
        if mean is not None and mean < threshold:
            below.append({"field": f, "short": short,
                          "line": "▸ FEEDBACK: " + line.format(m=mean)})
    return {"messages": len(records), "scores": scores, "below": below,
            "high_friction": high, "notes": notes, "bad": bad}


def parse_lines(text):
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


def collect(since="7d", threshold=THRESHOLD, run=default_run):
    rc, out, err = run(_read_cmd(since))
    if rc != 0:
        why = (err or out or "").strip().splitlines()
        return {"status": "unreadable", "window": since,
                "error": "board-read.sh rc=%s %s" % (rc, why[-1] if why else "")}
    if ABSENT_MARK in (out or "") and not (out or "").lstrip().startswith("{"):
        return {"status": "absent", "window": since}
    recs, bad_lines = parse_lines(out)
    result = {"status": "ok", "window": since}
    result.update(summarize(recs, threshold))
    result["bad"] += bad_lines
    return result


def render(r):
    if r["status"] == "unreadable":
        return "feedback-scores: unreadable (%s)" % r.get("error", "")
    if r["status"] == "absent" or not r.get("messages"):
        return "feedback-scores: no execution feedback in the last %s" % r["window"]
    lines = ["feedback-scores: %d message(s) in the last %s" % (r["messages"], r["window"])]
    for f, short, _l in FIELDS:
        s = r["scores"][f]
        lines.append("  %-7s mean %s (n=%d)" % (
            short, "-" if s["mean"] is None else s["mean"], s["n"]))
    lines.append("  high friction: %d" % r["high_friction"])
    if r["bad"]:
        lines.append("  unusable values: %d (not averaged)" % r["bad"])
    for b in r["below"]:
        lines.append(b["line"])
    for n in r["notes"]:
        lines.append("  note (%s, by %s): %s" % (n["goal_id"], n["executed_by"], n["notes"]))
    return "\n".join(lines)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--since", default="7d", help="board-read window (default 7d)")
    ap.add_argument("--threshold", type=float, default=THRESHOLD)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = collect(a.since, a.threshold, run)
    print(json.dumps(r, ensure_ascii=False) if a.json else render(r))
    return 2 if r["status"] == "unreadable" else 0


if __name__ == "__main__":
    sys.exit(main())
