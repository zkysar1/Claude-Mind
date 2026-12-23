#!/usr/bin/env python3
"""Lived cadence of overdue recurring goals, for sprint-planning's L4 lane.

sprint-planning Phase 3 L4 (RECURRING HEALTH) classifies each overdue
recurring goal as cadence fiction (declared interval smaller than the goal
ever lived: widen it) or an execution wedge (the goal stopped: file an
Unblock). The lane tells the model to compute, from the goal record itself
(guard-4732, guard-5039), three numbers per goal:
  average achieved gap = (lastAchievedAt - created_at) / achievedCount
  fiction              = that gap / interval_hours
  stale                = hours since lastAchievedAt / that gap
and to apply the guard-4035 sign test (declared interval against the average
gap) before any widen. That is arithmetic over fields the goal carries. This
script does it for every overdue recurring goal in both aspiration sources,
so the model spends its turn on the classification and the mimic checks.

The average gap is `_lifetime_average_hours` from recurring-starvation-check.py,
the formula the starvation sweep already uses for its basis, so the two can
never disagree. It is unmeasured (null) below that module's BASIS_MIN_SAMPLES
closes or when a stamp is missing or unparseable; fiction and stale are then
null too, never guessed.

Two parks make the declared interval describe nothing the selector did, and
L4 must rule them out before calling a goal stopped. Each is printed, never
used to drop the goal:
  cadence_signal         the selector fires the goal on its signal (or its
                         fallback floor) and never reads interval_hours.
  deferred_until_future  the selector drops the goal until that date.

Reads `aspirations-read.sh --source world --active`, then `--source agent
--active` (both daemon-only). A goal counts when `recurring` is true and its
status is not terminal (completed, skipped, expired, superseded, decomposed),
the predicate backlog-report's recurring health uses. Overdue means never
achieved, or hours since lastAchievedAt past interval_hours (`--all` prints
the on-time goals too).

Output (`--json`, else readable text):
  status     "ok", or "unreadable" (a read failed or did not return a JSON
             list; the reason is in `error`).
  scanned    recurring goals considered, and the count overdue.
  goals      one row per goal, most overdue first (never-achieved first, then
             by overdue hours): id, source, aspiration, title, interval_hours,
             achievedCount, lastAchievedAt, hours_since (null when never
             achieved), overdue_h, avg_gap_h, fiction, stale, lived ("slower"
             when the average gap exceeds the declared interval, "faster" when
             it is under it, "same" when equal, null when unmeasured) and the
             two park fields above.
Exits 0 on "ok", 2 on "unreadable".
"""

import argparse
import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

SOURCES = ("world", "agent")
TERMINAL = {"completed", "skipped", "expired", "superseded", "decomposed"}

_STARVATION = None


def _lifetime_average_hours(goal):
    global _STARVATION
    if _STARVATION is None:
        spec = importlib.util.spec_from_file_location(
            "recurring_starvation_check", SCRIPT_DIR / "recurring-starvation-check.py")
        _STARVATION = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_STARVATION)
    return _STARVATION._lifetime_average_hours(goal)


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _read_cmd(source):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/aspirations-read.sh", "--source", source, "--active")


def _round(v):
    return None if v is None else round(v, 2)


def row(goal, source, asp_id, now):
    from _dt import parse_naive_iso
    from _recurring_due import get_interval_hours
    from _deferred_until import has_future_deferred_until

    interval = float(get_interval_hours(goal))
    last = parse_naive_iso(goal.get("lastAchievedAt"))
    since = None if last is None else (now - last).total_seconds() / 3600.0
    overdue = None if since is None else max(0.0, since - interval)
    gap = _lifetime_average_hours(goal)
    fiction = gap / interval if gap is not None and interval > 0 else None
    stale = since / gap if gap and since is not None else None
    lived = None
    if gap is not None:
        lived = "slower" if gap > interval else "faster" if gap < interval else "same"
    return {
        "id": goal.get("id"), "source": source, "aspiration": asp_id,
        "title": goal.get("title"), "interval_hours": interval,
        "achievedCount": goal.get("achievedCount"),
        "lastAchievedAt": goal.get("lastAchievedAt"),
        "hours_since": _round(since), "overdue_h": _round(overdue),
        "avg_gap_h": _round(gap), "fiction": _round(fiction), "stale": _round(stale),
        "lived": lived,
        "cadence_signal": goal.get("cadence_signal") or None,
        "deferred_until_future": goal.get("deferred_until") if has_future_deferred_until(goal, now) else None,
    }


def scan(by_source, now, show_all=False):
    rows = []
    for source, asps in by_source.items():
        for a in asps:
            goals = a.get("goals") if isinstance(a.get("goals"), list) else []
            for g in goals:
                if not isinstance(g, dict) or g.get("recurring") is not True:
                    continue
                if g.get("status") in TERMINAL:
                    continue
                rows.append(row(g, source, a.get("id"), now))
    overdue = [r for r in rows if r["overdue_h"] is None or r["overdue_h"] > 0]
    shown = rows if show_all else overdue
    shown.sort(key=lambda r: (r["overdue_h"] is not None, -(r["overdue_h"] or 0), str(r["id"])))
    return {"status": "ok", "scanned": {"recurring": len(rows), "overdue": len(overdue)},
            "goals": shown}


def collect(now=None, show_all=False, run=default_run):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    by_source = {}
    for source in SOURCES:
        rc, out, err = run(_read_cmd(source))
        if rc != 0:
            why = (err or out or "").strip().splitlines()
            return {"status": "unreadable",
                    "error": "aspirations-read.sh --source %s rc=%s %s" % (
                        source, rc, why[-1] if why else "")}
        try:
            data = json.loads(out or "")
        except ValueError:
            return {"status": "unreadable",
                    "error": "aspirations-read.sh --source %s output is not JSON" % source}
        if not isinstance(data, list):
            return {"status": "unreadable",
                    "error": "aspirations-read.sh --source %s did not return a list" % source}
        by_source[source] = [a for a in data if isinstance(a, dict)]
    return scan(by_source, now, show_all)


def _num(v, unit=""):
    return "-" if v is None else "%g%s" % (v, unit)


def render(r):
    if r["status"] != "ok":
        return "recurring-cadence-gap: unreadable (%s)" % r.get("error", "")
    lines = ["recurring-cadence-gap: %d recurring goal(s), %d overdue" % (
        r["scanned"]["recurring"], r["scanned"]["overdue"])]
    for g in r["goals"]:
        park = ", ".join(p for p in (
            "cadence_signal %s" % g["cadence_signal"] if g["cadence_signal"] else "",
            "deferred until %s" % g["deferred_until_future"] if g["deferred_until_future"] else "") if p)
        lines.append("%s [%s] every %s, overdue %s, avg gap %s, fiction %s, stale %s, lived %s%s" % (
            g["id"], g["source"], _num(g["interval_hours"], "h"),
            "never achieved" if g["overdue_h"] is None else _num(g["overdue_h"], "h"),
            _num(g["avg_gap_h"], "h"), _num(g["fiction"]), _num(g["stale"]),
            g["lived"] or "unmeasured", "; parked: " + park if park else ""))
    return "\n".join(lines)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--all", action="store_true", help="include on-time goals")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = collect(show_all=a.all, run=run)
    print(json.dumps(r, ensure_ascii=False) if a.json else render(r))
    return 0 if r["status"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
