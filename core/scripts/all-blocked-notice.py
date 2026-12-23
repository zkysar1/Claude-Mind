#!/usr/bin/env python3
"""all-blocked-notice — the mechanical half of /aspirations-all-blocked Step B7.1.

When every generation attempt is exhausted, B7.1 tells the user what is stuck,
at most once per `proactive_escalation.blocker_age_hours`. The skill had the
model read the escalation log, find the last "_all_blocked" entry and work out
the hours since it, read known_blockers, and build the summary line by line,
tolerating the two writers' key sets (g-115-3348: infra-health.py writes
reason/blocker_id/detected_at, create-blocker.py wrote failure_reason/id/
created_at). This command does that. Two things stay with the model: sending
the notice (forged-skill resolution) and naming the single highest-value user
action.

  check   (default) Is a notice due? Prints JSON: due, why, the unresolved
          blockers, the summary text the skill's message carries, and
          `widest` (the unresolved blocker blocking the most goals, a starting
          point for the highest-value action). Writes nothing.
  record  After the notice went out: append {"blocker_id":"_all_blocked",
          "sent_at":<now>} to proactive_escalation_log.

Exit: 0 answered (check) or recorded; 1 a working-memory read or write failed
(check then says due:false, so an unreadable log never sends a duplicate);
2 usage.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

SYNTHETIC_ID = "_all_blocked"
EMPTY_SUMMARY = "All goals blocked on dependencies (no infrastructure blockers active)."
TS = "%Y-%m-%dT%H:%M:%S"


def config():
    """(b7_notify, blocker_age_hours) from core/config/aspirations.yaml; (True, 2) by default."""
    try:
        import yaml
        cfg = yaml.safe_load((SCRIPT_DIR.parent / "config" / "aspirations.yaml")
                             .read_text(encoding="utf-8")) or {}
        pe = cfg.get("proactive_escalation") or {}
        return bool(pe.get("b7_notify", True)), float(pe.get("blocker_age_hours", 2))
    except Exception:  # noqa: BLE001
        return True, 2.0


def _run(script, *args, stdin=None):
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def wm_read(slot, run):
    """The slot's value, None when unset; raises RuntimeError on a failed read."""
    rc, out, err = run("wm-read.sh", slot, "--json")
    if rc != 0:
        raise RuntimeError("wm-read.sh %s exit %s: %s" % (slot, rc, (err or out).strip()[:160]))
    out = (out or "").strip()
    if not out or out == "null":
        return None
    return json.loads(out)


def _parse(ts):
    try:
        return datetime.strptime(str(ts)[:19], TS)
    except (TypeError, ValueError):
        return None


def summarize(blockers, now):
    """(unresolved rows, summary text) in the skill's line format, both writers' keys tolerated."""
    rows, lines = [], []
    for b in blockers or []:
        if not isinstance(b, dict) or b.get("resolution") is not None:
            continue
        start = _parse(b.get("detected_at") or b.get("created_at"))
        age = round((now - start).total_seconds() / 3600) if start else None
        row = {"id": b.get("blocker_id") or b.get("id"),
               "reason": b.get("reason") or b.get("failure_reason"),
               "age_hours": age, "goals": len(b.get("affected_goals") or []),
               "unblocking_goal": b.get("unblocking_goal")}
        rows.append(row)
        lines.append("• %s (blocked %s, %d goals)" % (
            row["reason"], "%dh" % age if age is not None else "for an unknown time", row["goals"]))
        lines.append("  Unblock: %s" % row["unblocking_goal"])
    return rows, ("\n".join(lines) if lines else EMPTY_SUMMARY)


def check(run=None, now=None, cfg=None):
    """(rc, result)."""
    run = run or _run
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    notify, window = cfg or config()
    if not notify:
        return 0, {"due": False, "why": "proactive_escalation.b7_notify is off"}
    try:
        log = wm_read("proactive_escalation_log", run) or []
        blockers = wm_read("known_blockers", run) or []
    except (RuntimeError, ValueError) as e:
        return 1, {"due": False, "why": "working memory unreadable, so no notice (it could repeat one): %s" % e}
    sent = [_parse(e.get("sent_at")) for e in log
            if isinstance(e, dict) and e.get("blocker_id") == SYNTHETIC_ID]
    sent = [s for s in sent if s]
    last = max(sent) if sent else None
    if last and (now - last).total_seconds() / 3600 < window:
        return 0, {"due": False, "why": "last all-blocked notice at %s, inside the %sh window"
                   % (last.strftime(TS), window)}
    rows, text = summarize(blockers, now)
    widest = max(rows, key=lambda r: r["goals"]) if rows else None
    return 0, {"due": True,
               "why": "no all-blocked notice yet" if last is None
                      else "last all-blocked notice at %s, %sh window passed" % (last.strftime(TS), window),
               "unresolved": rows, "count": len(rows), "summary": text, "widest": widest}


def record(run=None, now=None):
    run = run or _run
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    entry = {"blocker_id": SYNTHETIC_ID, "sent_at": now.strftime(TS)}
    rc, out, err = run("wm-append.sh", "proactive_escalation_log", stdin=json.dumps(entry))
    if rc != 0:
        return 1, {"recorded": False, "why": (err or out).strip()[:200]}
    return 0, {"recorded": True, "entry": entry}


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="all-blocked-notice.sh",
        description="Decide whether the all-blocked notice is due and build its blocker summary "
                    "(check, the default; writes nothing), or record that it went out (record).")
    ap.add_argument("action", nargs="?", default="check", choices=["check", "record"])
    args = ap.parse_args(argv)
    rc, result = check() if args.action == "check" else record()
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
