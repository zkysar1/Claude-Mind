#!/usr/bin/env python3
"""goal-flow-report.py — how goals enter, move through and leave the world queue, per window.

For the whole world queue and for the strategic-focus lanes, over each window (default 1h,
24h and 7d) and against the window just before it:

  added      non-recurring goals whose created_at lies in the window (live plus archive, one
             record per id, the live non-superseded copy winning), split by the tier they were
             FILED into (candidate or committed), by priority HIGH, by origin head and by agent
  promoted   §5 ledger rows candidate -> pending, by promoter (a groomer, the starvation
             fail-safe, the kill-switch drain, the priority door) and by necessity class
  demoted    §5 ledger rows pending -> candidate (groom.py demote)
  closed     candidate rows merged or closed moot, and committed goals that ended skipped,
             expired or superseded (a rehome's pointer is a move, not an end, and is not counted)
  completed  non-recurring goals completed in the window; recurring runs are counted apart
  inflow     committed inflow = added committed + promoted, split by origin bucket:
               exempt     a lane the routing gate never parks (exempt_origins: owner,
                          detection, decomposition)
               tier       an origin the routing gate parks (candidate_origins, park_origins)
               other      any other head; the routing gate fails these open to pending, so
                          they reach the committed queue with no vetting at all
             and `unvetted`: committed inflow that is neither an exempt-lane filing nor a
             promote naming a necessity class — the scope-creep indicator this report exists for

plus a snapshot of the queue now (committed open, candidates, the shared intake-pressure
reading) and `reverted`: goals a promote row moved to pending that read candidate again with no
later row (the rb-101414 class; the cause is g-115-12186's).

Why the filed tier is read from the ledger: a goal's status is where it is NOW. The earliest §5
row for a goal says where it started: a row from candidate means it was filed (or parked) in the
tier, a demote row from pending means it was filed committed. With no row, the status is still
the filing status.

A WINDOW LONGER THAN THE EVICTION AGE IS CENSORED. A goal leaves the live list
aspirations_eviction.age_days after it closes and is kept nowhere queryable by id
(aspirations-evict-completed.py, "WHERE THE RECORDS GO"), so completions, drops and the filings
that have since closed are invisible past that age. Such a window says `censored: true`; its
ledger moves (promote, demote, merge, close) stay complete, because the §5 ledger is permanent.
That is why --record exists: one row per run in world/readings/goal-flow.jsonl keeps the short
windows as a series, and the series is the before/after baseline a long window cannot be.

Stateless apart from --record: every number is recomputed from the store of record and the
ledger, so a missed hour loses nothing. Exit 0 with a report, 2 when the store cannot be read
(never a zero report in its place, guard-2298).
"""

import argparse
import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _dt import parse_naive_iso  # noqa: E402
import _focus_scope  # noqa: E402  (the focus scope covers the goals the selector boosts)

TERMINAL_DROP = ("skipped", "expired", "superseded")
OPEN_COMMITTED = ("pending", "in-progress", "blocked")
NECESSITY_RE = re.compile(r"NECESSITY ([a-z]+) cites")
UNCAPPED = {"starvation-failsafe": "starvation", "kill-switch-drain": "drain",
            "priority-raise": "priority-raise"}
DEFAULT_WINDOWS = ("1h", "24h", "7d")
TOP = 8


def parse_window(text):
    m = re.fullmatch(r"(\d+)([hd])", text.strip())
    if not m:
        raise argparse.ArgumentTypeError(f"window {text!r} is not like 1h, 24h or 7d")
    n = int(m.group(1))
    return text, dt.timedelta(hours=n if m.group(2) == "h" else 24 * n)


def head(goal):
    return str(goal.get("origin_signal") or "").split(":")[0].strip() or "(none)"


def bucket(h, cfg):
    if h in cfg["exempt"]:
        return "exempt"
    if h in cfg["tier"]:
        return "tier"
    return "other"


def load_tier_config(project_root):
    """The routing gate's origin lists, read from the same config block it reads, and the
    eviction age that bounds an uncensored window."""
    import yaml
    with open(Path(project_root) / "core" / "config" / "aspirations.yaml", encoding="utf-8") as f:
        doc = yaml.safe_load(f) or {}
    block = doc.get("candidate_tier") or {}
    pressure = block.get("pressure") or {}
    age = (doc.get("aspirations_eviction") or {}).get("age_days")
    return {"enabled": block.get("enabled") is True,
            "exempt": set(block.get("exempt_origins") or ()),
            "tier": set(block.get("candidate_origins") or ()) | set(pressure.get("park_origins") or ()),
            "eviction_age": dt.timedelta(days=age) if isinstance(age, (int, float)) and age > 0
            else None}


def index_goals(live, archive):
    """{id: (aspiration id, goal)}: one record per id, the live non-superseded copy winning
    over an archive copy and over a rehome's superseded pointer."""
    out = {}
    for asps in (archive, live):
        for a in asps:
            for g in a.get("goals") or []:
                if not isinstance(g, dict) or not g.get("id"):
                    continue
                prior = out.get(g["id"])
                if (prior is not None and g.get("status") == "superseded"
                        and prior[1].get("status") != "superseded"):
                    continue
                out[g["id"]] = (a.get("id"), g)
    return out


def ledger_by_goal(rows):
    by = {}
    for r in rows:
        ts = parse_naive_iso(r.get("ts"))
        if ts is None or not r.get("goal_id"):
            continue
        by.setdefault(r["goal_id"], []).append((ts, r))
    for v in by.values():
        v.sort(key=lambda x: x[0])
    return by


def filed_tier(goal, rows):
    """Where the goal was filed: candidate or committed (see the module docstring)."""
    for _ts, r in rows or ():
        frm = (r.get("evidence") or {}).get("from")
        if frm:
            return "candidate" if frm == "candidate" else "committed"
    return "candidate" if goal.get("status") == "candidate" else "committed"


def promoter(row):
    ev = row.get("evidence") or {}
    return UNCAPPED.get(ev.get("promoted_by"), "groomer")


def necessity(row):
    m = NECESSITY_RE.search(str((row.get("evidence") or {}).get("progress_note") or ""))
    return m.group(1) if m else None


def window_flow(goals, ledger, lanes, cfg, start, end, terminal_dt, scope):
    """The flow numbers for one window [start, end) over the goals `scope` admits."""
    added = Counter()
    added_heads, added_agents = Counter(), Counter()
    inflow = Counter()
    committed_heads = Counter()
    for gid, (asp, g) in goals.items():
        if g.get("recurring") or not scope(asp, g):
            continue
        t = parse_naive_iso(g.get("created_at"))
        if t is None or not (start <= t < end):
            continue
        if g.get("status") == "superseded" and g.get("rehomed_to"):
            continue
        tier = filed_tier(g, ledger.get(gid))
        h = head(g)
        added["total"] += 1
        added[tier] += 1
        added["high"] += str(g.get("priority") or "").upper() == "HIGH"
        added_heads[h] += 1
        added_agents[str(g.get("filed_by_agent") or g.get("created_by") or "?")] += 1
        if tier == "committed":
            b = bucket(h, cfg)
            inflow[f"filed_{b}"] += 1
            committed_heads[h] += 1
            if b != "exempt":
                inflow["unvetted"] += 1

    moves = Counter()
    by_promoter, by_need = Counter(), Counter()
    for gid, rows in ledger.items():
        hit = goals.get(gid)
        if hit is not None and not scope(*hit):
            continue
        if hit is None and lanes is not None:
            continue
        for ts, r in rows:
            if not (start <= ts < end):
                continue
            v = r.get("verdict")
            if v == "promote":
                moves["promoted"] += 1
                p = promoter(r)
                by_promoter[p] += 1
                n = necessity(r)
                by_need[n or "unstated"] += 1
                inflow["promoted"] += 1
                if p == "groomer" and n is None:
                    inflow["unvetted"] += 1
            elif v == "demote":
                moves["demoted"] += 1
            elif v == "merge":
                moves["candidate_merged"] += 1
            elif v in ("close-moot", "rb-route"):
                moves["candidate_closed"] += 1
            elif v == "keep":
                moves["kept"] += 1

    done = Counter()
    for gid, (asp, g) in goals.items():
        if not scope(asp, g):
            continue
        st = g.get("status")
        if g.get("recurring"):
            t = parse_naive_iso(g.get("lastAchievedAt"))
            if t is not None and start <= t < end:
                done["recurring_runs"] += 1
            continue
        if st != "completed" and st not in TERMINAL_DROP:
            continue
        t = terminal_dt(g)
        if t is None or not (start <= t < end):
            continue
        if st == "completed":
            done["completed"] += 1
        elif not (st == "superseded" and g.get("rehomed_to")):
            was_candidate = any(r.get("verdict") in ("merge", "close-moot", "rb-route")
                                for _ts, r in ledger.get(gid, ()))
            if not was_candidate:
                done["committed_dropped"] += 1

    total_inflow = inflow["filed_exempt"] + inflow["filed_tier"] + inflow["filed_other"] + inflow["promoted"]
    out = {
        "added": {"total": added["total"], "as_candidate": added["candidate"],
                  "as_committed": added["committed"], "high": added["high"],
                  "top_origins": added_heads.most_common(TOP),
                  "by_agent": added_agents.most_common(TOP)},
        "promoted": moves["promoted"], "promoted_by": dict(by_promoter),
        "promoted_necessity": dict(by_need),
        "demoted": moves["demoted"], "candidate_merged": moves["candidate_merged"],
        "candidate_closed": moves["candidate_closed"], "kept": moves["kept"],
        "completed": done["completed"], "recurring_runs": done["recurring_runs"],
        "committed_dropped": done["committed_dropped"],
        "committed_inflow": {"total": total_inflow,
                             "filed_exempt": inflow["filed_exempt"],
                             "filed_tier": inflow["filed_tier"],
                             "filed_other": inflow["filed_other"],
                             "promoted": inflow["promoted"],
                             "unvetted": inflow["unvetted"],
                             "unvetted_pct": (round(100.0 * inflow["unvetted"] / total_inflow, 1)
                                              if total_inflow else None),
                             "top_unvetted_origins": [
                                 (h, n) for h, n in committed_heads.most_common()
                                 if bucket(h, cfg) != "exempt"][:TOP]},
        "net_committed": (total_inflow - moves["demoted"] - done["completed"]
                          - done["committed_dropped"]),
    }
    return out


def snapshot(goals, ledger, scope, active_ids):
    open_c = cand = 0
    reverted = []
    for gid, (asp, g) in goals.items():
        if g.get("recurring") or not scope(asp, g) or asp not in active_ids:
            continue
        st = g.get("status")
        if st in OPEN_COMMITTED:
            open_c += 1
        elif st == "candidate":
            cand += 1
            rows = ledger.get(gid) or []
            if rows and rows[-1][1].get("verdict") == "promote":
                reverted.append(gid)
    return {"committed_open": open_c, "candidates": cand,
            "reverted_without_a_row": len(reverted), "reverted_sample": sorted(reverted)[:10]}


def read_ledger_rows(world_dir):
    from gates import candidate_transition as ct
    rows = []
    try:
        with open(ct.ledger_path(Path(world_dir)), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict):
                        rows.append(r)
    except FileNotFoundError:
        pass
    return rows


def focus_directive():
    """(lanes, scope) the selector acts on, or (None, {}) when unreadable."""
    try:
        import groom
        lanes, scope = groom.focus_directive()
        return sorted(lanes), scope
    except Exception as e:  # noqa: BLE001 - the world view stands without the lane view
        print(f"[goal-flow-report] focus lanes unreadable ({type(e).__name__}: {e}); "
              f"the lane scope is left out", file=sys.stderr)
        return None, {}


def build(now, windows, live, archive, ledger_rows, cfg, lanes, terminal_dt, active, reading,
          lane_scope=None):
    goals = index_goals(live, archive)
    ledger = ledger_by_goal(ledger_rows)
    active_ids = {a.get("id") for a in active(live)}
    scopes = {"world": lambda asp, g: True}
    if lanes:
        lane_set = set(lanes)
        scopes["focus_lanes"] = lambda asp, g: _focus_scope.covers(
            asp, g.get("tags"), lane_set, lane_scope)
    report = {"computed_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
              "focus_lanes": lanes,
              "focus_scope": {k: sorted(v) for k, v in (lane_scope or {}).items()},
              "windows": {}, "now": {},
              "intake_pressure": {k: (reading or {}).get(k)
                                  for k in ("state", "depth_days", "executable",
                                            "completions_per_day", "computed_at")}}
    for name, scope in scopes.items():
        report["now"][name] = snapshot(goals, ledger, scope, active_ids)
    for label, span in windows:
        cur = {n: window_flow(goals, ledger, lanes if n != "world" else None, cfg,
                              now - span, now, terminal_dt, s) for n, s in scopes.items()}
        prev = {n: window_flow(goals, ledger, lanes if n != "world" else None, cfg,
                               now - 2 * span, now - span, terminal_dt, s)
                for n, s in scopes.items()}
        age = cfg.get("eviction_age")
        report["windows"][label] = {
            "current": cur, "previous": prev,
            # an unknown eviction age is treated as censoring everything past a day
            "censored": span > (age or dt.timedelta(days=1)),
            "previous_censored": 2 * span > (age or dt.timedelta(days=1))}
    return report


def record_row(report):
    """The compact row --record appends: the owner's four numbers and the indicator, per
    uncensored window, for the world and the focus lanes."""
    row = {"ts": report["computed_at"], "depth_days": report["intake_pressure"].get("depth_days"),
           "pressure": report["intake_pressure"].get("state"), "now": report["now"], "windows": {}}
    for label, w in report["windows"].items():
        if w["censored"]:
            continue
        row["windows"][label] = {
            scope: {"completed": c["completed"], "added": c["added"]["total"],
                    "added_parked": c["added"]["as_candidate"],
                    "added_committed": c["added"]["as_committed"], "added_high": c["added"]["high"],
                    "promoted": c["promoted"], "promoted_necessity": c["promoted_necessity"],
                    "demoted": c["demoted"], "inflow": c["committed_inflow"]["total"],
                    "unvetted": c["committed_inflow"]["unvetted"],
                    "net_committed": c["net_committed"]}
            for scope, c in w["current"].items()}
    return row


def append_record(world_dir, row):
    from _fileops import locked_append_jsonl
    path = Path(world_dir) / "readings" / "goal-flow.jsonl"
    locked_append_jsonl(str(path), row)
    return path


def line(report, label="24h"):
    """One plain line for a ledger or a chat summary: the owner's four numbers first."""
    w = report["windows"].get(label) or next(iter(report["windows"].values()))
    c, p = w["current"]["world"], w["previous"]["world"]
    ci = c["committed_inflow"]
    return (f"{label}: completed {c['completed']} (prior {p['completed']}), added "
            f"{c['added']['total']} (prior {p['added']['total']}): {c['added']['as_candidate']} "
            f"parked, {c['added']['as_committed']} committed, {c['added']['high']} HIGH; promoted "
            f"{c['promoted']} (prior {p['promoted']}), demoted {c['demoted']}; committed inflow "
            f"{ci['total']}, unvetted {ci['unvetted']} ({ci['unvetted_pct']}%), net committed "
            f"{c['net_committed']:+d}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--window", action="append", type=parse_window,
                    help="a window like 1h, 24h or 7d; repeat for several (default 1h, 24h, 7d)")
    ap.add_argument("--line", action="store_true",
                    help="print one plain summary line (the 24h window, else the first)")
    ap.add_argument("--record", action="store_true",
                    help="also append one compact row to world/readings/goal-flow.jsonl")
    args = ap.parse_args(argv)
    windows = args.window or [parse_window(w) for w in DEFAULT_WINDOWS]

    import _paths
    import intake_pressure
    if _paths.WORLD_DIR is None:
        print(json.dumps({"error": "no world directory resolved"}))
        return 2
    try:
        cfg = load_tier_config(_paths.PROJECT_ROOT)
        _live_compact, archive = intake_pressure.fetch_world()
        live = intake_pressure.fetch_world_full()
        _ready, active, terminal_dt = intake_pressure.predicates()
    except (Exception, SystemExit) as e:  # noqa: BLE001 - a failed read is never a zero report
        print(json.dumps({"error": f"store read failed: {type(e).__name__}: {str(e)[:200]}"}))
        return 2
    if not live:
        print(json.dumps({"error": "the live world read returned no aspirations"}))
        return 2
    reading, _problem = intake_pressure.read_reading(_paths.WORLD_DIR)
    lanes, lane_scope = focus_directive()
    report = build(dt.datetime.now(), windows, live, archive,
                   read_ledger_rows(_paths.WORLD_DIR), cfg, lanes, terminal_dt,
                   active, reading, lane_scope)
    if args.record:
        try:
            report["recorded_to"] = str(append_record(_paths.WORLD_DIR, record_row(report)))
        except Exception as e:  # noqa: BLE001 - the report stands; the series misses a point
            print(f"[goal-flow-report] --record failed: {type(e).__name__}: {e}", file=sys.stderr)
            print(line(report) if args.line else json.dumps(report, indent=2))
            return 2
    print(line(report) if args.line else json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
