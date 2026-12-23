#!/usr/bin/env python3
"""The completion report's board activity, read and checked once.

agent-completion-report Step 10 had the model read four board channels, work
out a whole-hours window from two epochs, parse each reply line by line,
re-read any channel that came back empty to check the zero was real, keep the
ten newest messages and count the rest. That is bookkeeping. This script does
it and prints one JSON object; the model only reads the messages.

Window: `--since` is passed to board-read.sh as an absolute timestamp
(the daemon accepts one; `_parse_since` in mind_api/src/endpoints/board.py), so
there is no hour rounding. A date-only or ISO value with a zone or fraction is
normalized to the board's naive-UTC `YYYY-MM-DDTHH:MM:SS` first. With no
`--since` the whole channel is read (lifetime).

Per channel the output says:
  status   "ok", "absent" (the daemon's "is empty or does not exist" line) or
           "unreadable" (board-read.sh failed; the reason is in `errors`).
  total    messages in the window, `shown` the newest `--cap` of them
           (oldest first), and `earlier` how many were left out.
  bad_lines  lines that looked like records but did not parse. They are
           counted, never dropped silently into a zero.
  control  only when an "ok" channel has zero messages in a window: a second
           read with --last 1, giving `newest` (the channel's latest timestamp)
           and `window_empty` (true when that is before the window, so the zero
           is real; false means the window read missed records). A control that
           cannot read says so in `errors`.
Always exits 0.
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

CHANNELS = ("general", "findings", "coordination", "decisions")
CAP = 10  # agent-completion-report Step 10: max 10 most recent per channel
ABSENT_MARK = "is empty or does not exist"
KEEP = ("id", "timestamp", "author", "type", "tags", "reply_to", "text")


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _bash(*args):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/board-read.sh", *args)


def normalize_since(s):
    """Board-shaped naive-UTC timestamp for `s`, or None for no window.

    Raises ValueError on a value that is not a date or ISO timestamp, so a
    typo never widens the read to the whole channel."""
    if s is None or not str(s).strip() or str(s).strip().lower() in ("null", "none"):
        return None
    s = str(s).strip()
    if len(s) == 10:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%Y-%m-%dT%H:%M:%S")
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def parse_lines(text):
    """(records, bad_lines) from a board-read.sh --json reply (one per line)."""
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


def _slim(m):
    return {k: m[k] for k in KEEP if k in m}


def read_channel(channel, since, cap, run):
    """One channel's entry, plus any error strings."""
    args = ["--channel", channel]
    if since:
        args += ["--since", since]
    rc, out, err = run(_bash(*(args + ["--json"])))
    if rc != 0:
        why = (err or out or "").strip().splitlines()
        return {"status": "unreadable"}, ["%s: board-read.sh rc=%s %s" % (
            channel, rc, why[-1] if why else "")]
    if ABSENT_MARK in (out or "") and not (out or "").lstrip().startswith("{"):
        return {"status": "absent"}, []
    recs, bad = parse_lines(out)
    recs.sort(key=lambda m: str(m.get("timestamp") or ""))
    shown = recs[-cap:] if cap > 0 else []
    entry = {"status": "ok", "total": len(recs), "shown": [_slim(m) for m in shown],
             "earlier": len(recs) - len(shown), "bad_lines": bad}
    errors = []
    if not recs and since:
        crc, cout, cerr = run(_bash("--channel", channel, "--last", "1", "--json"))
        crecs, _ = parse_lines(cout)
        if crc != 0:
            errors.append("%s: control read failed rc=%s" % (channel, crc))
        else:
            newest = str(crecs[-1].get("timestamp") or "") if crecs else None
            entry["control"] = {
                "newest": newest,
                "window_empty": (newest is None or newest < since),
            }
            if newest is not None and newest >= since:
                errors.append("%s: window read returned 0 but the channel's newest "
                              "post %s is inside the window" % (channel, newest))
    return entry, errors


def activity(since=None, channels=CHANNELS, cap=CAP, run=None):
    run = run or default_run
    out = {"since": None, "channels": {}, "errors": []}
    try:
        out["since"] = normalize_since(since)
    except ValueError:
        out["errors"].append("unparseable --since %r: nothing read" % since)
        return out
    for ch in channels:
        try:
            entry, errs = read_channel(ch, out["since"], cap, run)
        except Exception as e:  # noqa: BLE001 - one channel never sinks the rest
            entry, errs = {"status": "unreadable"}, ["%s: %s" % (ch, e)]
        out["channels"][ch] = entry
        out["errors"].extend(errs)
    out["messages"] = sum(c.get("total", 0) for c in out["channels"].values())
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--since", help="report window start; omit for lifetime")
    ap.add_argument("--channels", default=",".join(CHANNELS))
    ap.add_argument("--cap", type=int, default=CAP)
    a = ap.parse_args(argv)
    chans = tuple(c.strip() for c in a.channels.split(",") if c.strip())
    try:
        out = activity(a.since, chans, a.cap)
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        out = {"errors": ["board-window failed: %s" % e]}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
