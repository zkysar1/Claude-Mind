#!/usr/bin/env python3
"""Pick the recurring sensors that strategic-scan Phase S1 reads.

/aspirations-strategic-scan Phase S1 had the model walk the full aspirations
compact by hand: keep the recurring goals with achievedCount >= 2, count every
recurring goal for the zero guard, rank the kept ones by lastAchievedAt while
not counting a SHELVE stamp as an achievement, and take the ten newest. All of
that is selection over stored fields. This script does it; the model keeps the
part only it can do, reading each sensor's experience entries for a
regression, an anomaly or stagnation.

Ranking (g-115-7126): a recurring goal's lastAchievedAt is ALSO written when
the precondition sweep shelves it, and that write stamps last_shelved_at with
the same value. Such a stamp is not an achievement. The compact keeps no
earlier achievement time, so a shelve-stamped goal ranks after every goal with
a genuine stamp, as does a goal whose stamp is missing or unreadable. Ties keep
the order the goals have in the compact.

Zero guard (g-115-3246): the fleet HAS recurring sensors, so 0 kept goals
means the file read lacks `achievedCount` (the summary projection drops it),
not that the fleet is quiet. The script then prints the same WARN line the
skill printed, with the recurring total beside it.

The compact is the FULL one, `<agent>/session/aspirations-compact.json`,
refreshed first by load-aspirations-compact.sh; --compact reads another file
instead. A compact that is missing or unreadable is an error: the script says
so and exits 2, because "no sensors" read from a file it never opened would
look exactly like a quiet fleet. Otherwise it exits 0.

Fleet census (--fleet, g-115-3215): S1 used to read only the bound agent's
experience store, but world sensors are run by whichever agent picks them up.
Measured on `g-335-09`: one box held 7 of 30 records, its
newest 2026-08-02 against a fleet newest of 2026-08-16, so a local read would
have reported a "30th consecutive zero-live run" that the fleet had already
refused. 2026-08-19, top-10 sensors over 6 stores: 10 of 10 cross-agent, 9 of
10 local < fleet, `g-353-03` mine 0 of 12. A sensor with fewer than 2 local
records was dropped before any detector, so "healthy" and "invisible to this
box" printed the same (guard-1715). With --fleet the script runs
`experience-read.sh --goal <id>` once per agent store for each selected sensor
(MIND_AGENT=<agent> in the child's env; a raw parse of the store is
hook-refused). The roster is `_fleet_diary.fleet_agent_names()`, team-state
shards union `agents_root()` dirs, plus the bound agent: local confs alone name
only the agents configured on this box. Each selected sensor gains:
  mine, fleet       records in the bound agent's store (null when that store
                    was unreadable); distinct record ids across all stores
  holders           {agent: records} for every store that holds any
  newest_local, newest_fleet, lag_days   newest `created` on each side
  dropped           "fleet<2" (too few for a trend) or null
  entries           the --entries newest records fleet-wide (default 3)
and the result gains `agent`, `stores`, `dropped`, `mine_lt_2`, `read_errors`
and `degraded` (some store unreadable; its counts are missing, never zero).
When no store can be read for any sensor it prints nothing and exits 2.

S3b coverage (--coverage, needs --json; LLM-reduction item 490): S3b's
`work-alignment.sh coverage` read has constant arguments and runs on every
scan, so it rides this call. On the success path the object gains
`s3b_coverage`, that read's JSON whole, and `s3b_coverage_rc`. A read that
cannot start, times out, exits non-zero or prints anything but its object
gives {"error": "coverage: not read (<reason>)"}, never an empty coverage, so
S3b falls back to its own call. It never changes this script's exit code or
any other key; on the exit-2 paths nothing is printed, as before.

Usage: strategic-scan-sensors.sh [--compact PATH] [--cap N] [--json [--coverage]]
                                 [--fleet [--entries N] [--agent NAME]]
  default: one line per selected sensor plus a summary line; --json: one object.
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

DEFAULT_CAP = 10
DEFAULT_ENTRIES = 3
MIN_ACHIEVED = 2
MIN_FLEET = 2
ENTRY_KEYS = ("id", "created", "summary", "content_path", "verbatim_anchors")
WARN_TEMPLATE = (
    ">> WARN strategic-scan S1: 0 sensors from {total} recurring goals -- projection "
    "likely lacks `achievedCount` (g-115-3246). Check WHICH file "
    "load-aspirations-compact.sh returned before trusting 'no recurring-sensor "
    "signals': the full compact carries the field, the summary does not."
)


def parse_stamp(value):
    """A stamp as an aware UTC datetime, or None when absent or unreadable.

    Stored stamps are naive UTC by convention; a trailing Z or an offset is
    honoured, and a naive value is read as UTC.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def achieved_count(goal):
    value = goal.get("achievedCount", 0)
    if isinstance(value, bool):
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def is_shelve_stamp(goal):
    last = goal.get("lastAchievedAt")
    shelved = goal.get("last_shelved_at")
    return bool(last) and bool(shelved) and str(last) == str(shelved)


def aspirations_of(data):
    """The compact is a list of aspirations, or a dict holding one."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        value = data.get("aspirations", [])
        return value if isinstance(value, list) else []
    return []


def select(data, cap=DEFAULT_CAP):
    recurring_total = 0
    kept = []
    order = 0
    for asp in aspirations_of(data):
        if not isinstance(asp, dict):
            continue
        for goal in asp.get("goals") or []:
            if not isinstance(goal, dict) or not goal.get("recurring", False):
                continue
            recurring_total += 1
            count = achieved_count(goal)
            if count < MIN_ACHIEVED:
                continue
            shelve = is_shelve_stamp(goal)
            stamp = None if shelve else parse_stamp(goal.get("lastAchievedAt"))
            kept.append({
                "id": goal.get("id"),
                "title": goal.get("title") or "",
                "aspiration": asp.get("id"),
                "achievedCount": count,
                "lastAchievedAt": goal.get("lastAchievedAt"),
                "shelve_stamp": shelve,
                "_stamp": stamp,
                "_order": order,
            })
            order += 1
    dated = sorted((g for g in kept if g["_stamp"] is not None),
                   key=lambda g: (-g["_stamp"].timestamp(), g["_order"]))
    undated = [g for g in kept if g["_stamp"] is None]
    ranked = dated + undated
    selected = ranked[:cap] if cap > 0 else ranked
    for g in kept:
        g.pop("_stamp", None)
        g.pop("_order", None)
    return {
        "recurring_total": recurring_total,
        "eligible": len(kept),
        "cap": cap,
        "selected": selected,
        "not_selected": len(kept) - len(selected),
        "ranked_last": sum(1 for g in selected if g in undated),
        "warn": WARN_TEMPLATE.format(total=recurring_total) if not kept else None,
    }


def record_stamp(rec):
    """A record's `created` (pre-fix rows carry `created_at`) as raw text."""
    return rec.get("created") or rec.get("created_at")


def default_run(cmd, env):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT),
                       env=env, timeout=120, check=False)
    return p.returncode, p.stdout, p.stderr


def read_store(goal_id, agent, run):
    """(records, error): one agent's experience records for one goal."""
    from _runtime_bash import bash_cmd
    env = dict(os.environ)
    env["MIND_AGENT"] = agent
    try:
        rc, out, err = run(bash_cmd("core/scripts/experience-read.sh", "--goal", goal_id), env)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, f"experience-read.sh failed: {type(exc).__name__}"
    if rc != 0:
        why = (err or out or "").strip().splitlines()
        return None, f"experience-read.sh rc={rc} {why[-1] if why else ''}".rstrip()
    try:
        data = json.loads(out or "")
    except ValueError:
        return None, "experience-read.sh output is not JSON"
    if not isinstance(data, list):
        return None, f"experience-read.sh returned {type(data).__name__}, not a list"
    return [r for r in data if isinstance(r, dict)], None


def fleet_roster(agent):
    from _fleet_diary import fleet_agent_names
    return sorted(set(fleet_agent_names()) | {agent})


def census(sensor_id, agent, roster, run, entries=DEFAULT_ENTRIES):
    """One sensor's mine/fleet census over every readable store."""
    by_agent, errors = {}, []
    for name in roster:
        records, error = read_store(sensor_id, name, run)
        if error:
            errors.append({"agent": name, "goal": sensor_id, "error": error})
        else:
            by_agent[name] = records
    pooled, seen = [], set()
    for name, records in by_agent.items():
        for i, rec in enumerate(records):
            key = rec.get("id") or (name, i)
            if key not in seen:
                seen.add(key)
                pooled.append((parse_stamp(record_stamp(rec)), name, rec))

    def newest(stamps):
        stamps = [st for st in stamps if st]
        return max(stamps) if stamps else None

    local = newest(parse_stamp(record_stamp(r)) for r in by_agent.get(agent, []))
    fleet = newest(st for st, _, _ in pooled)
    dated = sorted((x for x in pooled if x[0]), key=lambda x: -x[0].timestamp())
    ordered = dated + [x for x in pooled if not x[0]]
    shown = [dict({k: rec.get(k) for k in ENTRY_KEYS}, agent=name, created=record_stamp(rec))
             for _, name, rec in ordered[:max(entries, 0)]]
    return {
        "mine": len(by_agent[agent]) if agent in by_agent else None,
        "fleet": len(pooled),
        "holders": {name: len(recs) for name, recs in by_agent.items() if recs},
        "newest_local": local.strftime("%Y-%m-%dT%H:%M:%S") if local else None,
        "newest_fleet": fleet.strftime("%Y-%m-%dT%H:%M:%S") if fleet else None,
        "lag_days": round((fleet - local).total_seconds() / 86400, 1) if local and fleet else None,
        "dropped": "fleet<2" if len(pooled) < MIN_FLEET else None,
        "entries": shown,
    }, errors


def add_fleet(result, agent, roster, run, entries=DEFAULT_ENTRIES):
    """Census every selected sensor in place. False when no store was readable."""
    errors, reads = [], 0
    for sensor in result["selected"]:
        row, row_errors = census(sensor["id"], agent, roster, run, entries)
        sensor.update(row)
        errors.extend(row_errors)
        reads += len(roster) - len(row_errors)
    result.update({
        "agent": agent,
        "stores": list(roster),
        "entries_cap": entries,
        "dropped": [s["id"] for s in result["selected"] if s["dropped"]],
        "mine_lt_2": [s["id"] for s in result["selected"]
                      if s["mine"] is not None and s["mine"] < 2],
        "read_errors": errors,
        "degraded": bool(errors),
    })
    return reads > 0 or not result["selected"]


def read_coverage(run, agent=None):
    """{"s3b_coverage": object, "s3b_coverage_rc": rc}; an unread coverage is an error, never empty."""
    from _runtime_bash import bash_cmd
    env = dict(os.environ)
    if agent:
        env["MIND_AGENT"] = agent
    rc = None
    try:
        rc, out, err = run(bash_cmd("core/scripts/work-alignment.sh", "coverage"), env)
        try:
            data = json.loads(out or "")
        except ValueError:
            data = None
        if rc != 0:
            msg = data.get("error") if isinstance(data, dict) else None
            tail = (err or out or "").strip().splitlines()
            why = f"rc={rc}: {msg or (tail[-1] if tail else 'no output')}"
        elif not (isinstance(data, dict) and isinstance(data.get("self_priorities"), list)
                  and isinstance(data.get("uncovered_priorities"), list)):
            why = "output is not the coverage object"
        else:
            return {"s3b_coverage": data, "s3b_coverage_rc": rc}
    except Exception as exc:  # noqa: BLE001 - reported, never swallowed
        why = f"could not run: {type(exc).__name__}: {exc}"
    return {"s3b_coverage": {"error": f"coverage: not read ({why[:300]})"}, "s3b_coverage_rc": rc}


def default_compact_path():
    from _paths import AGENT_DIR
    if AGENT_DIR is None:
        return None
    return Path(AGENT_DIR) / "session" / "aspirations-compact.json"


def refresh_compact():
    """Regenerate the compact when stale. A failure here is not fatal: the
    read below reports whatever file is (or is not) there."""
    from _runtime_bash import bash_cmd
    try:
        subprocess.run(bash_cmd("core/scripts/load-aspirations-compact.sh"),
                       capture_output=True, text=True, timeout=60,
                       cwd=str(SCRIPT_DIR.parents[1]), check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def load(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh), None
    except FileNotFoundError:
        return None, f"compact not found: {path}"
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"compact unreadable: {path}: {exc}"


def render_text(result):
    lines = []
    for g in result["selected"]:
        note = " (shelve stamp, ranked last)" if g["shelve_stamp"] else ""
        if not g["shelve_stamp"] and parse_stamp(g["lastAchievedAt"]) is None:
            note = " (no readable lastAchievedAt, ranked last)"
        lines.append(f"{g['id']}\t{g['aspiration']}\tachieved={g['achievedCount']}\t"
                     f"last={g['lastAchievedAt']}{note}\t{g['title']}")
        if "fleet" in g:
            drop = f"\tDROPPED {g['dropped']}" if g["dropped"] else ""
            lines.append(f"  mine/fleet {g['mine']}/{g['fleet']}\tnewest_local={g['newest_local']}\t"
                         f"newest_fleet={g['newest_fleet']}\tlag_days={g['lag_days']}{drop}")
            for e in g["entries"]:
                lines.append(f"    {e['created']}\t{e['agent']}\t{e['id']}\t{e['summary']}")
    lines.append(f"S1 sensors: {len(result['selected'])} selected of {result['eligible']} "
                 f"with achievedCount >= {MIN_ACHIEVED} (cap {result['cap']}; "
                 f"{result['recurring_total']} recurring goals in all)")
    if result["warn"]:
        lines.append(result["warn"])
    if "read_errors" in result:
        lines.append(f"fleet census over {len(result['stores'])} stores as {result['agent']}: "
                     f"mine<2 {result['mine_lt_2']}; dropped (fleet<2) {result['dropped']}")
        for e in result["read_errors"]:
            lines.append(f"DEGRADED: {e['agent']} store unreadable for {e['goal']}: {e['error']}")
    return "\n".join(lines)


def main(argv=None, run=default_run, roster=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--compact", help="read this compact instead of the agent's full one")
    parser.add_argument("--cap", type=int, default=DEFAULT_CAP)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--fleet", action="store_true",
                        help="count each selected sensor's records in every agent store")
    parser.add_argument("--entries", type=int, default=None,
                        help=f"with --fleet: newest records returned per sensor (default {DEFAULT_ENTRIES})")
    parser.add_argument("--agent", default=os.environ.get("MIND_AGENT"),
                        help="with --fleet: the agent whose store counts as mine (default $MIND_AGENT)")
    parser.add_argument("--coverage", action="store_true",
                        help="with --json: add S3b's work-alignment.sh coverage read as s3b_coverage")
    args = parser.parse_args(argv)
    if args.entries is not None and not args.fleet:
        parser.error("--entries needs --fleet")
    if args.coverage and not args.json:
        parser.error("--coverage needs --json")
    if args.fleet and not args.agent:
        print("strategic-scan-sensors: --fleet needs --agent or $MIND_AGENT", file=sys.stderr)
        return 2

    if args.compact:
        path = Path(args.compact)
    else:
        path = default_compact_path()
        if path is None:
            print("strategic-scan-sensors: no agent bound, so no compact to read", file=sys.stderr)
            return 2
        refresh_compact()
    data, error = load(path)
    if error:
        print(f"strategic-scan-sensors: {error}", file=sys.stderr)
        return 2
    result = select(data, cap=args.cap)
    result["compact"] = str(path)
    if args.fleet:
        names = roster if roster is not None else fleet_roster(args.agent)
        entries = DEFAULT_ENTRIES if args.entries is None else args.entries
        if not add_fleet(result, args.agent, names, run, entries):
            print("strategic-scan-sensors: --fleet read no experience store: "
                  + "; ".join(sorted({e["error"] for e in result["read_errors"]})), file=sys.stderr)
            return 2
    if args.coverage:
        result.update(read_coverage(run, args.agent))
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(render_text(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
