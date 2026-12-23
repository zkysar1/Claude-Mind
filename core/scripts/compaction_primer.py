#!/usr/bin/env python3
"""compaction_primer.py: land the next autocompact between goals, and measure where it lands ().

WHY. Autocompact fires on context GROWTH and the agent cannot trigger it (/compact is
user-only), so the only lever is WHERE the crossing falls. A compaction inside a deep goal
truncates that goal's working context; one at the iteration boundary costs nothing, because
productivity-check has deleted the iteration checkpoint and every write is already in a store.
g-353-144 measured about 14 compactions a day on the alpha reducer, most of them mid-goal.

WHAT. Three entry points, all fail-open, none a gate:
  arm                iteration close, through compaction-primer.sh (iteration-close.sh
                     do_productivity_check, above the ITERATION COMPLETE imperative). When the
                     budget file is fresh and reads zone tight, write the bias flag
                     session/compaction-primer.json (lifetime FLAG_TTL_S) and say so in one line
                     and one diary entry. A fresh non-tight reading, an expired flag and the next
                     compaction each remove it.
  record_compaction  PreCompact: precompact-checkpoint.py calls it after its own checkpoint is
                     written. Appends one row to session/compaction-placement.jsonl saying whether
                     the iteration checkpoint held a goal at that moment (mid_goal) and whether
                     the primer was armed, then removes the flag.
  report             the share of compactions that landed mid-goal over a window: the
                     before/after measurement of g-353-144 outcome 2.

THE CONSUMER is goal-selector.py's compaction_primer_bonus criterion (g-353-144 unit 2). It reads
the flag through live_flag() on the reducer only and adds a soft bonus to routine and short goals.
The criterion scores 0.0 for every goal unless the deployment's meta carries a weight for it (one
source, rb-215), so shipping the code changes no ranking: setting that weight is the activation and
weight 0 is the kill-switch. The selector is the only place the bias may live, because a deviation
from its ranking made by the LLM is an audited override (scorer sovereignty, g-115-2812), so
nothing printed here tells the LLM to pick a different goal.

WHAT IT MUST NOT DO.
  * Write compact-checkpoint.yaml at the boundary. Phase -0.5c (aspirations/SKILL.md), the entry
    battery (orchestrator-entry-battery.py) and stop-hook.sh all read that file's EXISTENCE as "a
    compaction just happened", so a boundary write would be consumed at the next entry like a
    real one: slot restoration, an encoding-queue pass of up to five items, then deletion. PreCompact
    already snapshots all slots at the moment of compaction.
  * Write any stop signal (guard-3479: context pressure is never a close condition). rb-10281 is
    the other half: the throttle and the relief valve are driven by the same variable, so the
    flag expires and nothing here may shrink an iteration to gates only.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

FLAG_NAME = "compaction-primer.json"
PLACEMENT_NAME = "compaction-placement.jsonl"
BUDGET_NAME = "context-budget.json"
ARM_ZONES = ("tight",)
# One iteration runs 15 to 25 minutes ( progress note), so the flag outlives the next
# selection and cannot outlive the one after it.
FLAG_TTL_S = 45 * 60
# A budget file older than this is not a reading of NOW (the status line rewrites it every turn).
BUDGET_MAX_AGE_S = 10 * 60
TS_FMT = "%Y-%m-%dT%H:%M:%S"


def _now() -> datetime:
    return datetime.now()


def _parse_ts(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value[:19], TS_FMT)
    except ValueError:
        return None


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _write_json_atomic(path, doc):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))


def _unlink(path) -> bool:
    try:
        Path(path).unlink()
        return True
    except OSError:
        return False


def _flag_expired(doc, now) -> bool:
    expires = _parse_ts(doc.get("expires_at"))
    return expires is None or now >= expires


def live_flag(session_dir, now=None):
    """The armed flag when it exists and has not expired, else None.

    The ONE reader of what "armed" means for a consumer: goal-selector.py's compaction_primer_bonus
    asks here and nowhere else decides it. An unreadable, malformed or expiry-less file reads as not
    armed (the same rule _flag_expired applies), so a bad flag can only make the bonus vanish.
    """
    doc = _read_json(Path(session_dir) / FLAG_NAME)
    if doc is None or _flag_expired(doc, now or _now()):
        return None
    return doc


def read_budget(session_dir, now, max_age_s=BUDGET_MAX_AGE_S, sid=None):
    """(fields, why): fields is None unless the budget file is a fresh, classified reading.

    g-378-19367: when `sid` is given and a per-session budget copy exists, read THAT
    (this session's own reading) instead of the agent-wide file's last-writer reading;
    a stamped reading for another session is refused (the helper returns None), which
    here reads as an unknown budget — the primer changes nothing, which is the safe
    failure. Falls back to `session_dir` (the caller's dir) when there is no per-session
    copy, so a body pointed at a per-session dir keeps working unchanged.
    """
    doc = None
    if sid:
        try:
            from _context_budget_read import read_budget as _cb_read
            doc = _cb_read(Path(session_dir).parent, sid)
        except Exception:
            doc = None
    if doc is None:
        # Fallback for callers whose session_dir is not the layout the helper
        # assumes. Same rule, applied to the caller's own file: a reading stamped
        # with ANOTHER session's id is refused (the last-writer bug this goal
        # fixes); an unstamped or same-session reading is used as before. With no
        # sid there is nothing to compare, so the old behavior stands.
        direct = _read_json(Path(session_dir) / BUDGET_NAME)
        if direct is not None and sid and direct.get("session_id") not in (None, "", sid):
            return None, "missing-or-unreadable"
        doc = direct
    if doc is None:
        return None, "missing-or-unreadable"
    zone = doc.get("zone")
    if not isinstance(zone, str) or not zone:
        return None, "no-zone"
    at = _parse_ts(doc.get("updated_at"))
    if at is None or abs((now - at).total_seconds()) > max_age_s:
        return None, "stale"
    return {
        "zone": zone,
        "pct_to_autocompact": doc.get("pct_to_autocompact"),
        "headroom_tokens": doc.get("headroom_tokens"),
        "updated_at": doc.get("updated_at"),
    }, "ok"


def arm(session_dir, now=None, sid=""):
    """Arm on a fresh tight reading, clear on a fresh non-tight one, change nothing on an unknown one."""
    now = now or _now()
    sd = Path(session_dir)
    flag = sd / FLAG_NAME
    current = _read_json(flag)
    if current is not None and _flag_expired(current, now):
        _unlink(flag)
    budget, why = read_budget(sd, now, sid=sid)
    if budget is None:
        return {"state": "unknown", "why": why}
    if budget["zone"] not in ARM_ZONES:
        return {"state": "cleared" if _unlink(flag) else "idle", "zone": budget["zone"]}
    doc = {
        "armed_at": now.strftime(TS_FMT),
        "expires_at": (now + timedelta(seconds=FLAG_TTL_S)).strftime(TS_FMT),
        "zone": budget["zone"],
        "pct_to_autocompact": budget["pct_to_autocompact"],
        "headroom_tokens": budget["headroom_tokens"],
        "budget_updated_at": budget["updated_at"],
        "sid": sid,
    }
    _write_json_atomic(flag, doc)
    return dict(doc, state="armed")


def record_compaction(session_dir, ckpt_path, sid="", box="unknown", trigger="auto", now=None):
    """One placement row for a compaction that is happening now; the reducer's flag is spent by it."""
    now = now or _now()
    sd = Path(session_dir)
    # absent = a boundary; unreadable = UNKNOWN, never a boundary (a silent zero would bias the share down).
    present = Path(ckpt_path).exists()
    ckpt = _read_json(ckpt_path) if present else {}
    goal_id = None
    if ckpt is None:
        ckpt_state, mid_goal, ckpt = "unreadable", None, {}
    else:
        goal_id = ckpt.get("goal_id") if isinstance(ckpt.get("goal_id"), str) and ckpt.get("goal_id") else None
        ckpt_state = "goal" if goal_id else ("no-goal" if present else "absent")
        mid_goal = goal_id is not None
    # A Body's checkpoint lives under sessions/<sid>/, the reducer's beside the flag.
    role = "reducer" if Path(os.path.abspath(ckpt_path)).parent == Path(os.path.abspath(sd)) else "worker"
    flag = _read_json(sd / FLAG_NAME) if role == "reducer" else None
    armed = flag is not None and not _flag_expired(flag, now)
    armed_at = _parse_ts(flag.get("armed_at")) if armed else None
    raw = _read_json(sd / BUDGET_NAME) or {}
    row = {
        "ts": now.strftime(TS_FMT),
        "sid": sid,
        "role": role,
        "box": box,
        "trigger": trigger,
        "goal_id": goal_id,
        "phase": ckpt.get("phase"),
        "phase_completed": ckpt.get("phase_completed"),
        "checkpoint": ckpt_state,
        "mid_goal": mid_goal,
        "primer_armed": armed,
        "primer_age_s": int((now - armed_at).total_seconds()) if armed_at else None,
        "budget_zone": raw.get("zone"),
        "budget_headroom_tokens": raw.get("headroom_tokens"),
        "budget_updated_at": raw.get("updated_at"),
    }
    sd.mkdir(parents=True, exist_ok=True)
    with open(sd / PLACEMENT_NAME, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")
    # Only the reducer's compaction spends the reducer's flag: a co-resident Body shares this dir.
    if role == "reducer":
        _unlink(sd / FLAG_NAME)
    return row


def report(session_dir, since=None, until=None, role="reducer"):
    """Share of compactions that landed with a goal in flight, over [since, until)."""
    path = Path(session_dir) / PLACEMENT_NAME
    try:
        raw = path.read_bytes()
    except OSError:
        raw = b""
    lines = [ln for ln in raw.decode("utf-8").splitlines() if ln.strip()]
    lo, hi = _parse_ts(since), _parse_ts(until)
    rows, bad = [], 0
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            r = None
        if not isinstance(r, dict):
            bad += 1
            continue
        at = _parse_ts(r.get("ts"))
        if role != "all" and r.get("role") != role:
            continue
        if (lo is not None and (at is None or at < lo)) or (hi is not None and (at is None or at >= hi)):
            continue
        rows.append(r)
    mid = [r for r in rows if r.get("mid_goal") is True]
    boundary = [r for r in rows if r.get("mid_goal") is False]
    armed = [r for r in rows if r.get("primer_armed")]
    known = len(mid) + len(boundary)
    return {
        "path": str(path), "bytes": len(raw), "lines": len(lines), "bad_lines": bad,  # the size on disk (CRLF on Windows)
        "role": role, "since": since, "until": until,
        "n": len(rows), "mid_goal": len(mid), "boundary": len(boundary), "unknown": len(rows) - known,
        "share_mid_goal": round(len(mid) / known, 4) if known else None,
        "primer_armed": len(armed), "primer_armed_mid_goal": sum(1 for r in armed if r.get("mid_goal") is True),
    }


def _armed_line(r) -> str:
    head = r.get("headroom_tokens")
    head_s = f"{int(head):,}" if isinstance(head, (int, float)) else "unknown"
    return (f"[compaction-primer] armed: zone={r['zone']}, headroom={head_s} tokens to autocompact. "
            "No goal is in flight and state is written, so a compaction landing here is clean. "
            "This is NOT a stop condition (guard-3479): keep iterating.")


def _diary(content: str) -> None:
    try:
        from _runtime_bash import bash_cmd  # type: ignore
        subprocess.run(
            bash_cmd(SCRIPT_DIR / "execution-diary.sh", "append"),
            input=json.dumps({"entry_type": "observation", "content": content}),
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (ImportError, ValueError, OSError, subprocess.SubprocessError):
        pass


def _session_dir(arg):
    if arg:
        return Path(arg)
    try:
        from _paths import AGENT_DIR  # type: ignore
    except Exception:
        return None
    return Path(AGENT_DIR) / "session" if AGENT_DIR else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="boundary compaction primer (g-353-144)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pa = sub.add_parser("arm", help="arm the flag when the budget reads tight (iteration close)")
    pa.add_argument("--session-dir")
    pa.add_argument("--no-diary", action="store_true", help="skip the diary line (tests)")
    pr = sub.add_parser("report", help="share of compactions that landed mid-goal")
    pr.add_argument("--session-dir")
    pr.add_argument("--since")
    pr.add_argument("--until")
    pr.add_argument("--role", choices=("reducer", "worker", "all"), default="reducer")
    a = ap.parse_args(argv)
    sd = _session_dir(a.session_dir)
    if sd is None:
        print("[compaction-primer] no bound agent: skipped")
        return 0
    if a.cmd == "arm":
        r = arm(sd, sid=os.environ.get("MIND_SID", ""))
        if r["state"] == "armed":
            print(_armed_line(r))
            if not a.no_diary:
                _diary("compaction-primer: armed zone=%s headroom_tokens=%s pct_to_autocompact=%s expires_at=%s (g-353-144)"
                       % (r["zone"], r["headroom_tokens"], r["pct_to_autocompact"], r["expires_at"]))
        return 0
    print(json.dumps(report(sd, a.since, a.until, a.role)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # a primer must never break a close
        print(f"[compaction-primer] skipped ({type(exc).__name__}: {exc})")
        sys.exit(0)
