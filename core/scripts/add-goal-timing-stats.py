"""Percentiles of the daemon's add-goal timing lines ().

The daemon prints one stderr line per add-goal into mind_api/state/spawn.log:

  [daemon add_goal] timing status=200 asp=... goal=... total=93.16s gate=82.83 lock=0.05 ... cpu=31.88 load1=na

Timing lines carry no timestamp. The daemon's own start record does
(`[runtime] {"ts": "2026-11-25T02:46:14", "event": "started", ...}`, printed by
server.py once it is bound), so a window is "every timing line after the first start
at or after --after". A line is COLD when it is the first timing line after a start
(the first filing a fresh daemon process serves). The launcher's `daemon-start:
spawning daemon` line is not a marker: a restart through rt_spawn never prints it
(the 02:46 restart of 2026-11-25), and a spawn that loses a race prints it with no
new process behind it.

Percentiles use linear interpolation between closest ranks (statistics.quantiles,
method="inclusive"). Usage:
  py -3 core/scripts/add-goal-timing-stats.py [--log PATH] [--after ISO] [--status 200|any] [--json]
Exit 0 with a report; exit 2 when the log is unreadable, holds no timing line at all,
or holds no daemon start at or after --after (a window that never opened is not n=0).
A window that opened with no filings yet exits 0, says n=0 and names its start.
"""
import argparse, json, re, statistics, sys
from pathlib import Path

TIMING_RE = re.compile(r"\[daemon add_goal\] timing status=(\d+)\s.*?total=([\d.]+)s(.*)$")
FIELD_RE = re.compile(r"\b(gate|lock|read|snapshot|write|verify|audit|cpu)=([\d.]+)")
MARKER_RE = re.compile(r'\[runtime\] \{"ts": "(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", "event": "started"')


def parse(lines):
    """Yield ('marker', ts) and ('timing', record) events in file order."""
    for line in lines:
        m = MARKER_RE.search(line)
        if m:
            yield "marker", m.group(1)
            continue
        t = TIMING_RE.search(line)
        if t:
            rec = {"status": int(t.group(1)), "total": float(t.group(2))}
            rec.update({k: float(v) for k, v in FIELD_RE.findall(t.group(3))})
            yield "timing", rec


def window(events, after=None):
    """Timing records after the first marker at/after `after` (all when None), each with cold."""
    started = after is None
    first_after_marker = False
    out = []
    for kind, val in events:
        if kind == "marker":
            if not started and val >= after:
                started = True
            first_after_marker = True
            continue
        if started:
            out.append(dict(val, cold=first_after_marker))
        first_after_marker = False
    return out


def pct(values):
    if not values:
        return None
    if len(values) == 1:
        v = values[0]
        return {"n": 1, "p50": v, "p75": v, "p90": v, "max": v}
    q = statistics.quantiles(values, n=20, method="inclusive")  # q[i] is the (i+1)*5th percentile
    return {"n": len(values), "p50": round(q[9], 2), "p75": round(q[14], 2),
            "p90": round(q[17], 2), "max": max(values)}


def summarize(recs, status="200"):
    sel = recs if status == "any" else [r for r in recs if r["status"] == int(status)]
    cold = [r for r in sel if r["cold"]]
    return {
        "status_filter": status,
        "n": len(sel),
        "total": pct([r["total"] for r in sel]),
        "gate": pct([r["gate"] for r in sel if "gate" in r]),
        "cold_n": len(cold),
        "cold_total": pct([r["total"] for r in cold]),
        "over_15s": sum(1 for r in sel if r["total"] > 15),
        "over_90s": sum(1 for r in sel if r["total"] > 90),
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=str(Path(__file__).resolve().parents[2] / "mind_api" / "state" / "spawn.log"))
    ap.add_argument("--after", default=None, help="ISO time; count lines after the first daemon start at/after it")
    ap.add_argument("--status", default="200", help="200 (default), another code, or any")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        text = Path(a.log).read_bytes().decode("utf-8", "replace").splitlines()
    except OSError as e:
        print(f"UNREADABLE: {e}", file=sys.stderr)
        return 2
    events = list(parse(text))
    all_timing = sum(1 for k, _ in events if k == "timing")
    if not all_timing:
        print(f"NO TIMING LINES in {a.log} ({len(text)} lines read)", file=sys.stderr)
        return 2
    starts = [v for k, v in events if k == "marker" and (a.after is None or v >= a.after)]
    if a.after is not None and not starts:
        print(f"NO DAEMON START at or after {a.after} in {a.log}: the window never opened, "
              f"so no count is reported", file=sys.stderr)
        return 2
    res = summarize(window(events, a.after), a.status)
    res.update({"log": a.log, "after": a.after, "window_start": starts[0] if a.after else None,
                "timing_lines_in_log": all_timing,
                "daemon_starts_in_log": sum(1 for k, _ in events if k == "marker")})
    if a.json:
        print(json.dumps(res))
    else:
        t, g = res["total"] or {}, res["gate"] or {}
        print(f"add-goal timing ({a.log}; after={a.after}, window opened at "
              f"{res['window_start']}; status={a.status}): n={res['n']} "
              f"of {all_timing} timing lines, {res['daemon_starts_in_log']} daemon starts")
        print(f"  total s: p50={t.get('p50')} p75={t.get('p75')} p90={t.get('p90')} max={t.get('max')}")
        print(f"  gate  s: p50={g.get('p50')} p75={g.get('p75')} p90={g.get('p90')} max={g.get('max')}")
        print(f"  cold: {res['cold_n']} of {res['n']} (cold total: {res['cold_total']}); "
              f"over 15 s: {res['over_15s']}; over 90 s: {res['over_90s']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
