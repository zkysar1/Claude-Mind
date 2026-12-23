#!/usr/bin/env python3
"""Decide the blocked-sleep light-precheck checkpoint's next step.

blocked-sleep-recovery-digest.md (Phase -0.5e, Branch B, case d-midway): when
a 600s checkpoint sleep ends with the blocked-sleep timer still in the future,
the loop runs a cheap pass (stop check, blocker-recheck.sh --apply) and then
decides by hand: are all known_blockers resolved (clear the sleep slots and
resume), was this a productivity-cooldown wake (stay quiet), or is a "still
blocked" notification due (b7_notify on and the last _all_blocked entry in
proactive_escalation_log older than proactive_escalation.blocker_age_hours)?
That took up to four slot reads, a timestamp comparison and up to four slot
writes. This script makes the decision and the writes. Sending the
notification (through the forged notification skill) stays with the model.

  decide [--dry-run]   run after blocker-recheck.sh. Verdicts:
      resume           every blocker has a resolution (or there are none):
                       blocked_sleep_until, last_checkpoint_sleep and
                       cooldown_active are set to null
      notify           still blocked and a notification is due; `unresolved`
                       lists id, reason, age_hours and unblocking_goal, and
                       `subject` is the line to send. After sending, run `sent`
      quiet_cooldown   still blocked, but this was a cooldown wake
      wait             still blocked, notification not due (or b7_notify off)
    For every verdict but resume, last_checkpoint_sleep is set to null.
  sent [--dry-run]     append {"blocker_id": "_all_blocked", "sent_at": now}
                       to proactive_escalation_log
  wake --until <v> [--dry-run]
                       Branch B's entry: classify the wake from the timer value
                       the caller already holds (never re-reads
                       blocked_sleep_until, whose read bumps accessed_at) and
                       last_checkpoint_sleep ("0" when unset). Cases:
      midway           flag "1" and more than 60s left: run the light precheck,
                       then `decide`; `sleep_seconds` = min(remaining, 600)
      residual         time left: sleep inline, then run `clear`
      expired          no time left: the three slots are cleared now
      corrupt          not a timestamp: the three slots are cleared now
  clear [--dry-run]    null blocked_sleep_until, last_checkpoint_sleep and
                       cooldown_active, once each

Blocker fields are read with the legacy spellings as fallbacks
(blocker_id/id, detected_at/created_at, reason/failure_reason). An unreadable
known_blockers is "error" with nothing written; an unreadable log counts as
no prior notification. Prints one JSON object; always exits 0.
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

TS = "%Y-%m-%dT%H:%M:%S"
ALL_BLOCKED = "_all_blocked"
DEFAULT_AGE_HOURS = 2.0


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def load_config(path=None):
    """(b7_notify, blocker_age_hours) from aspirations.yaml; the config's defaults on any error."""
    path = path or SCRIPT_DIR.parent / "config" / "aspirations.yaml"
    try:
        import yaml
        cfg = (yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}).get("proactive_escalation") or {}
    except Exception:
        cfg = {}
    age = cfg.get("blocker_age_hours")
    age = float(age) if isinstance(age, (int, float)) and not isinstance(age, bool) and age > 0 else DEFAULT_AGE_HOURS
    notify = cfg.get("b7_notify")
    return (notify if isinstance(notify, bool) else True), age


def read_slot(run, slot):
    """(value, error)."""
    rc, so, se = run(_bash("core/scripts/wm-read.sh", slot, "--json"))
    if rc != 0:
        return None, "%s: %s" % (slot, (se or so).strip()[-200:] or "rc %d" % rc)
    try:
        return json.loads(so.strip() or "null"), None
    except ValueError as exc:
        return None, "%s: not JSON (%s)" % (slot, exc)


def _parse(ts):
    try:
        return datetime.strptime(str(ts)[:19], TS)
    except (TypeError, ValueError):
        return None


def _hours_since(ts, now):
    t = _parse(ts)
    return round((now - t).total_seconds() / 3600, 1) if t else None


def blocker_row(b, now):
    return {"id": b.get("blocker_id") or b.get("id"),
            "reason": b.get("reason") or b.get("failure_reason"),
            "age_hours": _hours_since(b.get("detected_at") or b.get("created_at"), now),
            "unblocking_goal": b.get("unblocking_goal")}


def last_b7(log):
    stamps = [e.get("sent_at") for e in (log or []) if isinstance(e, dict)
              and e.get("blocker_id") == ALL_BLOCKED and _parse(e.get("sent_at"))]
    return max(stamps, key=_parse) if stamps else None


def set_null(run, slot, errors, dry_run):
    if dry_run:
        return
    rc, so, se = run(_bash("core/scripts/wm-set.sh", slot), stdin="null")
    if rc != 0:
        errors.append("%s clear: %s" % (slot, (se or so).strip()[-200:] or "rc %d" % rc))


SLEEP_SLOTS = ("blocked_sleep_until", "last_checkpoint_sleep", "cooldown_active")
CHECKPOINT_CAP = 600
RESIDUAL_MAX = 60


def clear(run=default_run, dry_run=False):
    errors = []
    for slot in SLEEP_SLOTS:
        set_null(run, slot, errors, dry_run)
    out = {"cleared": list(SLEEP_SLOTS)}
    if dry_run:
        out["dry_run"] = True
    if errors:
        out["errors"] = errors
    return out


def _wake_epoch(value):
    """Epoch seconds of the timer, parsed as idle-tick.sh does; None when it is not a timestamp."""
    s = str(value if value is not None else "").strip().strip('"').strip()
    if not s or s == "null":
        return None
    try:
        return datetime.fromisoformat(s[:-1] if s.endswith("Z") else s).timestamp()
    except ValueError:
        return None


def wake(until, run=default_run, now_epoch=None, dry_run=False):
    now_epoch = time.time() if now_epoch is None else now_epoch
    errors = []
    flag, err = read_slot(run, "last_checkpoint_sleep")
    if err:
        errors.append(err)
    flag = "0" if flag is None else str(flag)
    target = _wake_epoch(until)
    out = {"checkpoint_flag": flag}
    if target is None:
        out.update({"case": "corrupt", "value": until})
    else:
        remaining = max(0, int(target - now_epoch))
        out["remaining_seconds"] = remaining
        if flag == "1" and remaining > RESIDUAL_MAX:
            out.update({"case": "midway", "sleep_seconds": min(remaining, CHECKPOINT_CAP)})
        elif remaining > 0:
            out["case"] = "residual"
        else:
            out["case"] = "expired"
    if out["case"] in ("expired", "corrupt"):
        for slot in SLEEP_SLOTS:
            set_null(run, slot, errors, dry_run)
        out["cleared"] = list(SLEEP_SLOTS)
    if dry_run:
        out["dry_run"] = True
    if errors:
        out["errors"] = errors
    return out


def decide(run=default_run, now=None, config=None, dry_run=False):
    now = now or datetime.now()
    b7_notify, age_hours = config or load_config()
    blockers, err = read_slot(run, "known_blockers")
    if err or (blockers is not None and not isinstance(blockers, list)):
        return {"verdict": "error", "error": err or "known_blockers holds a %s" % type(blockers).__name__}
    unresolved = [b for b in (blockers or []) if isinstance(b, dict) and b.get("resolution") is None]
    errors = []
    out = {"unresolved_count": len(unresolved)}

    if not unresolved:
        out["verdict"] = "resume"
        for slot in SLEEP_SLOTS:
            set_null(run, slot, errors, dry_run)
    else:
        cooldown, cerr = read_slot(run, "cooldown_active")
        if cerr:
            errors.append(cerr)
        if cooldown is True or cooldown == "true":
            out["verdict"] = "quiet_cooldown"
        elif not b7_notify:
            out["verdict"] = "wait"
        else:
            log, lerr = read_slot(run, "proactive_escalation_log")
            if lerr:
                errors.append(lerr)
            last = last_b7(log if isinstance(log, list) else [])
            since = _hours_since(last, now) if last else None
            out["last_notified_at"] = last
            if last is None or since >= age_hours:
                out["verdict"] = "notify"
                out["unresolved"] = [blocker_row(b, now) for b in unresolved]
                out["subject"] = "Still blocked — %d active blocker(s), agent waiting" % len(unresolved)
            else:
                out["verdict"] = "wait"
        set_null(run, "last_checkpoint_sleep", errors, dry_run)
    if dry_run:
        out["dry_run"] = True
    if errors:
        out["errors"] = errors
    return out


def sent(run=default_run, now=None, dry_run=False):
    now = now or datetime.now()
    row = {"blocker_id": ALL_BLOCKED, "sent_at": now.strftime(TS)}
    if dry_run:
        return {"recorded": False, "dry_run": True, "row": row}
    rc, so, se = run(_bash("core/scripts/wm-append.sh", "proactive_escalation_log"), stdin=json.dumps(row))
    out = {"recorded": rc == 0, "row": row}
    if rc != 0:
        out["error"] = (se or so).strip()[-200:] or "wm-append rc %d" % rc
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("decide", "sent", "wake", "clear"))
    ap.add_argument("--until", help="wake: the blocked_sleep_until value the caller already read")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "wake" and a.until is None:
        ap.error("wake needs --until")
    if a.cmd == "decide":
        out = decide(dry_run=a.dry_run)
    elif a.cmd == "sent":
        out = sent(dry_run=a.dry_run)
    elif a.cmd == "wake":
        out = wake(a.until, dry_run=a.dry_run)
    else:
        out = clear(dry_run=a.dry_run)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
