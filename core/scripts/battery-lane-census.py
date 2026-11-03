#!/usr/bin/env python3
"""Battery lane census -- judge the deferrable battery's start rules from its own log ().

The deferrable battery (precheck-deferrable-battery.py) appends one `deferrable-battery-end` row to
<agent>/session/precheck-drops.jsonl per completed run. A row written by the rotation code
(g-115-13278) carries `lane_ms`; a row without it ran the older code. This script reads those rows
and answers, per reducer agent, the two questions the rotation was built for:

  Outcome 1  Are quick lanes (est_s <= 3) still dropped over budget, and do the reclaim lanes run?
             Passes when at most 1 of N rows drops a quick lane and each reclaim lane runs in at
             least N-1 rows.
  Outcome 2  Is a lane ever killed at the deadline (BLIND, 'timeout after') in a run that also
             dropped a lane over budget, and does every over-budget drop carry a well-formed
             `consecutive` count ('dropped N runs in a row' in its reason when N > 1)?

READ-ONLY. Each agent's log is read through the storage backend (backend-cat.sh, a pure to-memory
read of the authoritative copy): under own-cloud a box's local file is a read-through mirror that
can lag or be absent. --file reads a local copy instead.

THREE CLASSES OF ROW, because the log mixes runs the start rules never decided:
  partial       fewer than 90% of the registered lanes are accounted for (an --only run or an
                interrupted one). Not a battery run.
  meter-bound   the budget meter dropped at least half the lanes (zone tight). The run measures the
                meter, not the rotation: a reclaim lane cannot run in it whatever the rotation does.
  budget-bound  everything else: the run was limited by its own wall budget, which is where the
                rotation and `est_s` decide. The outcomes are judged on these rows; the literal
                first N rows (any class) are printed beside them.

`est_s` comes from the battery module's own LANES table, never a copy, so a changed estimate moves
this census with it. The log carries no hostname, so "one reducer box" is one agent's log.

Beside the two outcomes it recomputes every `consecutive` count from the log, the way the battery
counts it (over the 24 newest end rows in file order, any mode), so a count that is present but
wrong is found too. --lanes N prints the N most-killed lanes with the wall time each used when it
finished against the window it held when it was killed: the per-box figure `est_s` is read against.
"""

import argparse
import collections
import importlib.util
import json
import statistics
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

END_EVENT = "deferrable-battery-end"
RECLAIM_LANES = ("reclaim-defer-audit", "reclaim-user-participant-audit", "human-blocked-defer-join")
QUICK_MAX_EST_S = 3
FULL_FRACTION = 0.9
DEFAULT_ROWS = 6


def load_battery_contract(battery_path=None):
    """(`{lane name: est_s}`, rotation window) read from the battery module itself, never a
    copy, so a changed estimate or window moves this census with it."""
    path = Path(battery_path) if battery_path else SCRIPT_DIR / "precheck-deferrable-battery.py"
    spec = importlib.util.spec_from_file_location("_battery_lane_table", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return {lane["name"]: lane["est_s"] for lane in mod.LANES}, mod._ROTATION_ROWS


def parse_log(text):
    """(records, unparsable). A half-written last line is skipped, never fatal."""
    recs, bad = [], 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(rec, dict):
            recs.append(rec)
        else:
            bad += 1
    return recs, bad


def apply_rows(recs):
    rows = [r for r in recs if r.get("event") == END_EVENT and r.get("mode") == "apply"]
    return sorted(rows, key=lambda r: r.get("ts") or 0)


def row_facts(row, est, reclaim=RECLAIM_LANES):
    dropped = [d for d in row.get("dropped") or [] if isinstance(d, dict)]
    blind = [b for b in row.get("blind") or [] if isinstance(b, dict)]
    executed = {n for n in row.get("executed") or [] if isinstance(n, str)}
    over = [d for d in dropped if "over budget" in str(d.get("reason", ""))]
    meter = [d for d in dropped if str(d.get("reason", "")).startswith("budget meter")]
    defects = []
    for d in over:
        n = d.get("consecutive")
        ok = isinstance(n, int) and not isinstance(n, bool) and n >= 1
        if ok and n > 1:
            ok = ("dropped %d runs in a row" % n) in str(d.get("reason", ""))
        if not ok:
            defects.append(str(d.get("name")))
    return {
        "checked_at": row.get("checked_at"),
        "has_lane_ms": "lane_ms" in row,
        "executed_count": len(executed),
        "accounted": len(executed) + len(dropped) + len(blind) + len(row.get("held") or []),
        "over_budget": len(over),
        "meter_dropped": len(meter),
        "quick": sorted(str(d.get("name")) for d in over
                        if est.get(d.get("name"), QUICK_MAX_EST_S + 1) <= QUICK_MAX_EST_S),
        "unknown_lanes": sorted(str(d.get("name")) for d in over if d.get("name") not in est),
        "killed": sorted(str(b.get("name")) for b in blind if "timeout after" in str(b.get("reason", ""))),
        "consecutive_defects": sorted(defects),
        "reclaim_ran": {lane: lane in executed for lane in reclaim},
    }


def classify(facts, registry_size):
    if facts["accounted"] < FULL_FRACTION * registry_size:
        return "partial"
    if facts["meter_dropped"] * 2 >= facts["accounted"]:
        return "meter-bound"
    return "budget-bound"


def judge_window(rows, n, reclaim=RECLAIM_LANES):
    quick_rows = sum(1 for f in rows if f["quick"])
    reclaim_ran = {lane: sum(1 for f in rows if f["reclaim_ran"].get(lane)) for lane in reclaim}
    kill_with_drop = sum(1 for f in rows if f["killed"] and f["over_budget"])
    defect_rows = sum(1 for f in rows if f["consecutive_defects"])
    return {
        "rows": len(rows), "wanted": n, "decided": len(rows) >= n,
        "quick_rows": quick_rows, "reclaim_ran": reclaim_ran,
        "kill_with_drop_rows": kill_with_drop, "consecutive_defect_rows": defect_rows,
        "outcome1": quick_rows <= 1 and all(c >= n - 1 for c in reclaim_ran.values()),
        "outcome2": kill_with_drop == 0 and defect_rows == 0,
    }


def population(rows):
    """Sums, so two populations merge by adding; _pop_line derives the means."""
    return {
        "runs": len(rows),
        "quick_drop_runs": sum(1 for f in rows if f["quick"]),
        "quick_dropped": sum(len(f["quick"]) for f in rows),
        "executed": sum(f["executed_count"] for f in rows),
        "kill_runs": sum(1 for f in rows if f["killed"]),
        "kill_with_drop_runs": sum(1 for f in rows if f["killed"] and f["over_budget"]),
    }


def merge_populations(pops):
    return {k: sum(p[k] for p in pops) for k in population([])}


def _ended_by(row):
    """Names that got a slot in the run: executed, or started and went BLIND."""
    names = {n for n in row.get("executed") or [] if isinstance(n, str)}
    names.update(b.get("name") for b in row.get("blind") or [] if isinstance(b, dict))
    return names


def expected_consecutive(earlier_newest_first, name):
    """The `consecutive` the battery writes for a lane it drops over budget now: the runs in
    a row it was dropped over budget just before, newest first, until a run gave it a slot
    (`_drop_streaks`), plus this run."""
    n = 0
    for row in earlier_newest_first:
        if any(isinstance(d, dict) and d.get("name") == name and "over budget" in str(d.get("reason", ""))
               for d in row.get("dropped") or []):
            n += 1
        if name in _ended_by(row):
            break
    return n + 1


def recompute_consecutive(ends, window):
    """(checked, mismatches) over the over-budget drops of rotation-code rows. `ends` are ALL
    end rows in file order, any mode: the battery reads its streaks from the newest `window`
    of them, whatever mode wrote them."""
    checked, bad = 0, []
    for i, row in enumerate(ends):
        if "lane_ms" not in row:
            continue
        earlier = list(reversed(ends[max(0, i - window):i]))
        for d in row.get("dropped") or []:
            if not (isinstance(d, dict) and "over budget" in str(d.get("reason", ""))):
                continue
            checked += 1
            want = expected_consecutive(earlier, d.get("name"))
            if d.get("consecutive") != want:
                bad.append({"checked_at": row.get("checked_at"), "lane": d.get("name"),
                            "recorded": d.get("consecutive"), "recomputed": want})
    return checked, bad


def _pct(vals, p):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(p * len(vals)))] if vals else None


def lane_outcomes(rows):
    """Per lane over rotation-code rows: wall ms when it finished, the window it held when it was
    killed at the deadline, and its over-budget drops."""
    out = collections.defaultdict(lambda: {"done": [], "killed": [], "dropped": 0})
    for r in rows:
        if "lane_ms" not in r:
            continue
        ms = r.get("lane_ms") or {}
        for name in r.get("executed") or []:
            if isinstance(ms.get(name), (int, float)):
                out[name]["done"].append(ms[name])
        for b in r.get("blind") or []:
            if isinstance(b, dict) and "timeout after" in str(b.get("reason", "")) \
                    and isinstance(ms.get(b.get("name")), (int, float)):
                out[b.get("name")]["killed"].append(ms[b.get("name")])
        for d in r.get("dropped") or []:
            if isinstance(d, dict) and "over budget" in str(d.get("reason", "")):
                out[d.get("name")]["dropped"] += 1
    return out


def merge_outcomes(parts):
    out = collections.defaultdict(lambda: {"done": [], "killed": [], "dropped": 0})
    for part in parts:
        for name, v in part.items():
            out[name]["done"] += v["done"]
            out[name]["killed"] += v["killed"]
            out[name]["dropped"] += v["dropped"]
    return out


def census_agent(label, text, est, window, n=DEFAULT_ROWS, reclaim=RECLAIM_LANES):
    recs, bad = parse_log(text)
    ends = [r for r in recs if r.get("event") == END_EVENT]
    rows = apply_rows(recs)
    facts = []
    for r in rows:
        f = row_facts(r, est, reclaim)
        f["class"] = classify(f, len(est))
        facts.append(f)
    new = [f for f in facts if f["has_lane_ms"]]
    budget_new = [f for f in new if f["class"] == "budget-bound"]
    budget_old = [f for f in facts if not f["has_lane_ms"] and f["class"] == "budget-bound"]
    checked, mismatches = recompute_consecutive(ends, window)
    return {
        "agent": label, "bytes": len(text.encode("utf-8", "replace")), "records": len(recs),
        "unparsable": bad, "apply_rows": len(rows), "lane_ms_rows": len(new),
        "newest_row": rows[-1].get("checked_at") if rows else None,
        "first_lane_ms_row": new[0]["checked_at"] if new else None,
        "lane_ms_rows_by_class": dict(collections.Counter(f["class"] for f in new)),
        "unknown_lane_drops": sum(len(f["unknown_lanes"]) for f in new),
        "before": population(budget_old), "after": population(budget_new),
        "first": judge_window(budget_new[:n], n, reclaim),
        "last": judge_window(budget_new[-n:], n, reclaim),
        "literal_first": judge_window(new[:n], n, reclaim),
        "rows_first": budget_new[:n], "rows_last": budget_new[-n:],
        "consecutive_checked": checked, "consecutive_mismatches": mismatches,
        "_outcomes": lane_outcomes(rows),
    }


def read_agent_log(agent):
    """Authoritative store copy of one agent's drop log, via the sanctioned reader."""
    from _paths import agent_state_dir
    from _runtime_bash import BASH
    path = Path(agent_state_dir(agent)) / "precheck-drops.jsonl"
    proc = subprocess.run([BASH, (SCRIPT_DIR / "backend-cat.sh").as_posix(), "cat", path.as_posix()],
                          capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise OSError("backend-cat.sh cat %s rc=%d: %s"
                      % (path, proc.returncode, proc.stderr.decode("utf-8", "replace")[:200]))
    return proc.stdout.decode("utf-8", "replace")


def _verdict(w):
    if not w["decided"]:
        return "UNDECIDED (%d of %d rows)" % (w["rows"], w["wanted"])
    o1 = ("PASS" if w["outcome1"] else "FAIL") + " (rows with a quick lane dropped %d, need <= 1; reclaim lanes ran %s of %d, need >= %d)" % (
        w["quick_rows"], "/".join(str(c) for c in w["reclaim_ran"].values()), w["rows"], w["wanted"] - 1)
    o2 = ("PASS" if w["outcome2"] else "FAIL") + " (rows with a deadline kill beside an over-budget drop %d; rows with a consecutive-count defect %d)" % (
        w["kill_with_drop_rows"], w["consecutive_defect_rows"])
    return "outcome 1 %s; outcome 2 %s" % (o1, o2)


def _pop_line(p):
    mean_quick = p["quick_dropped"] / p["quick_drop_runs"] if p["quick_drop_runs"] else 0.0
    mean_done = p["executed"] / p["runs"] if p["runs"] else 0.0
    return ("%d runs; a quick lane dropped in %d; mean quick lanes dropped per dropping run %.1f; mean lanes executed %.1f; "
            "deadline kill in %d runs, beside an over-budget drop in %d" % (
                p["runs"], p["quick_drop_runs"], mean_quick, mean_done, p["kill_runs"], p["kill_with_drop_runs"]))


def lane_stats(outcomes, est):
    """Most-killed first. Milliseconds, as the log carries them."""
    stats = []
    for name, v in outcomes.items():
        done, kill = v["done"], v["killed"]
        stats.append({"lane": name, "est_s": est.get(name),
                      "done_n": len(done), "done_med_ms": statistics.median(done) if done else None,
                      "done_p90_ms": _pct(done, 0.9), "done_max_ms": max(done) if done else None,
                      "killed_n": len(kill), "killed_med_ms": statistics.median(kill) if kill else None,
                      "dropped": v["dropped"]})
    return sorted(stats, key=lambda s: (-s["killed_n"], -s["dropped"], str(s["lane"])))


def _sec(ms):
    return "-" if ms is None else "%.1f" % (ms / 1000.0)


def render_lanes(stats, top):
    out = ["   %-34s %5s | finished: %4s %6s %6s %6s | killed: %4s %6s | dropped over budget" % (
        "lane (most killed first)", "est_s", "n", "med s", "p90 s", "max s", "n", "med s")]
    for s in stats[:top]:
        out.append("   %-34s %5s | finished: %4d %6s %6s %6s | killed: %4d %6s | %d" % (
            s["lane"], s["est_s"], s["done_n"], _sec(s["done_med_ms"]), _sec(s["done_p90_ms"]),
            _sec(s["done_max_ms"]), s["killed_n"], _sec(s["killed_med_ms"]), s["dropped"]))
    return out


def _consecutive_line(checked, mismatches):
    line = "consecutive counts recomputed from the log: %d checked, %d differ" % (checked, len(mismatches))
    if mismatches:
        line += "; first: %s" % (mismatches[0],)
    return line


def render(c, lanes=0):
    out = ["== %s  (log %d B; %d records; %d unparsable)" % (c["agent"], c["bytes"], c["records"], c["unparsable"]),
           "   apply rows %d; with lane_ms %d (first %s; newest row overall %s)" % (
               c["apply_rows"], c["lane_ms_rows"], c["first_lane_ms_row"], c["newest_row"]),
           "   lane_ms rows by class: %s; over-budget drops of a lane the registry no longer has: %d" % (
               c["lane_ms_rows_by_class"] or "none", c["unknown_lane_drops"]),
           "   " + _consecutive_line(c["consecutive_checked"], c["consecutive_mismatches"]),
           "   BEFORE (older code, budget-bound runs): " + _pop_line(c["before"]),
           "   AFTER  (rotation code, budget-bound runs): " + _pop_line(c["after"])]
    if lanes:
        out += render_lanes(c["lanes"], lanes)
    for key, title in (("first", "FIRST"), ("last", "LAST")):
        w = c[key]
        out.append("   %s %d budget-bound lane_ms rows -> %s" % (title, w["wanted"], _verdict(w)))
        for f in c["rows_" + key]:
            out.append("      %s executed %-3d over-budget %-3d quick dropped %-2d %s killed %d reclaim ran %d/3%s" % (
                f["checked_at"], f["executed_count"], f["over_budget"], len(f["quick"]), f["quick"][:3],
                len(f["killed"]), sum(f["reclaim_ran"].values()),
                ("  CONSECUTIVE-DEFECT %s" % f["consecutive_defects"]) if f["consecutive_defects"] else ""))
    out.append("   LITERAL first %d lane_ms rows, any class -> %s" % (c["literal_first"]["wanted"], _verdict(c["literal_first"])))
    return "\n".join(out)


def render_fleet(results, pooled, est, lanes):
    out = ["== ALL %d LOGS" % len(results),
           "   BEFORE (older code, budget-bound runs): " + _pop_line(merge_populations([c["before"] for c in results])),
           "   AFTER  (rotation code, budget-bound runs): " + _pop_line(merge_populations([c["after"] for c in results]))]
    for key, title in (("first", "FIRST window, budget-bound rows"), ("literal_first", "FIRST window, literal (any class)")):
        decided = [c for c in results if c[key]["decided"]]
        out.append("   %s: outcome 1 passes on %d of %d logs, outcome 2 on %d of %d" % (
            title, sum(1 for c in decided if c[key]["outcome1"]), len(decided),
            sum(1 for c in decided if c[key]["outcome2"]), len(decided)))
    out.append("   " + _consecutive_line(sum(c["consecutive_checked"] for c in results),
                                         [m for c in results for m in c["consecutive_mismatches"]]))
    if lanes:
        out += render_lanes(lane_stats(pooled, est), lanes)
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Judge the deferrable battery's start rules from its own log (g-115-13515).")
    ap.add_argument("--agent", action="append", default=[], help="agent whose log is read through the storage backend")
    ap.add_argument("--file", action="append", default=[], help="a local copy of a drop log")
    ap.add_argument("--rows", type=int, default=DEFAULT_ROWS, help="rows per window (default %d)" % DEFAULT_ROWS)
    ap.add_argument("--lanes", type=int, default=0, help="also print the N most-killed lanes, finished vs killed")
    ap.add_argument("--battery", default=None, help="battery module to read the lane table from")
    ap.add_argument("--json", action="store_true", help="print the census as JSON")
    a = ap.parse_args(argv)
    if not (a.agent or a.file) or a.rows < 2:
        ap.error("give at least one --agent or --file, and --rows >= 2")
    est, window = load_battery_contract(a.battery)
    results = []
    for label, loader in [(x, (lambda x=x: read_agent_log(x))) for x in a.agent] + \
            [(Path(x).stem, (lambda x=x: Path(x).read_text(encoding="utf-8", errors="replace"))) for x in a.file]:
        try:
            results.append(census_agent(label, loader(), est, window, a.rows))
        except (OSError, subprocess.SubprocessError) as exc:
            print("[battery-lane-census] %s: not read: %s" % (label, exc), file=sys.stderr)
    if not results:
        return 3
    pooled = merge_outcomes([c["_outcomes"] for c in results])
    for c in results:
        c["lanes"] = lane_stats(c.pop("_outcomes"), est)
    if a.json:
        print(json.dumps({"lane_table_size": len(est), "rotation_rows": window, "census": results,
                          "lanes_pooled": lane_stats(pooled, est)}, indent=1))
        return 0
    print("lane table: %d lanes, %d with est_s <= %d; the battery reads %d end rows back for its streaks" % (
        len(est), sum(1 for v in est.values() if v <= QUICK_MAX_EST_S), QUICK_MAX_EST_S, window))
    print("\n".join(render(c, a.lanes) for c in results))
    if len(results) > 1:
        print(render_fleet(results, pooled, est, a.lanes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
