#!/usr/bin/env python3
"""Post-send working-memory records for /notify-user (dispatcher rc 0).

After a successful send, /notify-user had the model append the per-agent
notification_log row, read known_blockers, check each blocker_id for a verbatim
match in the subject or body, and append one proactive_escalation_log row per
match (g-115-2400 part b: a sent notification that names a standing blocker IS
inbox visibility, and aspirations-precheck Phase 0.5b.1's re-send cooldown
counts it). All of that is fixed-format rows and a substring test; this script
writes them.

Rows (shapes unchanged from the step):
  notification_log         {"subject", "category", "sent_at"}
  proactive_escalation_log {"blocker_id", "sent_at", "channel": "notify-user:<category>",
                            "coverage": "named-in-outbound-notification"}

The blocker part is fail-open, as the step said: an unreadable known_blockers
slot or a failed append is reported in the output, never an error exit.

Usage: notify-sent-record.py --category C --subject S (--message M | --message-file F)
       [--sent-at ISO] [--blockers-file F] [--dry-run]
Exit 0 with JSON {"notification_log", "blockers_named", "escalation_rows", ...};
exit 2 when the notification_log append fails (the one write the step required).
"""
import argparse
import datetime as dt
import json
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


def read_blockers():
    """known_blockers as a list, or None when the slot cannot be read."""
    try:
        p = _run("wm-read.sh", "known_blockers", "--json")
        if p.returncode != 0:
            return None
        data = json.loads(p.stdout)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    if data is None:
        return []  # an empty slot
    return data if isinstance(data, list) else None


def named_blockers(blockers, subject, body):
    text = f"{subject}\n{body}"
    out = []
    for b in blockers or []:
        bid = str((b or {}).get("blocker_id") or "").strip() if isinstance(b, dict) else ""
        if bid and bid in text and bid not in out:
            out.append(bid)
    return out


def append(slot, row):
    try:
        p = _run("wm-append.sh", slot, stdin=json.dumps(row))
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    return None if p.returncode == 0 else ((p.stderr or p.stdout).strip()[:200] or f"exit {p.returncode}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--category", required=True)
    ap.add_argument("--subject", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--message")
    g.add_argument("--message-file")
    ap.add_argument("--sent-at")
    ap.add_argument("--blockers-file", help="known_blockers JSON instead of the WM read (tests)")
    ap.add_argument("--dry-run", action="store_true", help="compute the rows, write nothing")
    a = ap.parse_args(argv)
    try:
        body = a.message if a.message is not None else Path(a.message_file).read_text(encoding="utf-8")
    except OSError as e:
        print(json.dumps({"error": f"message file: {e}"}))
        return 2
    sent_at = a.sent_at or dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    log_row = {"subject": a.subject, "category": a.category, "sent_at": sent_at}
    out = {"notification_log": log_row}
    if not a.dry_run:
        err = append("notification_log", log_row)
        if err:
            out["error"] = f"notification_log append failed: {err}"
            print(json.dumps(out))
            return 2
    if a.blockers_file:
        try:
            blockers = json.loads(Path(a.blockers_file).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            blockers = None
    else:
        blockers = read_blockers()
    if blockers is None:
        out.update(blockers_named=[], escalation_rows=[], blockers_unreadable=True)
        print(json.dumps(out))
        return 0
    rows, failed = [], []
    for bid in named_blockers(blockers, a.subject, body):
        row = {"blocker_id": bid, "sent_at": sent_at, "channel": f"notify-user:{a.category}",
               "coverage": "named-in-outbound-notification"}
        if not a.dry_run and append("proactive_escalation_log", row):
            failed.append(bid)
            continue
        rows.append(row)
    out.update(blockers_named=[r["blocker_id"] for r in rows] + failed, escalation_rows=rows)
    if failed:
        out["escalation_failed"] = failed
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
