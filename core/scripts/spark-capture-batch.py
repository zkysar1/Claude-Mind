#!/usr/bin/env python3
"""spark-capture-batch — open and drain one bounded batch of the worker spark replay.

The reducer's Worker Spark Replay (aspirations-spark SKILL Phase 6.5, its ELSE
branch in core/config/spark-worker-replay-digest.md) had the model read the
whole `spark_capture` slot (measured up to 3,187 entries), choose k by context
zone, sort by `_item_ts` (the slot is concatenated ascending runs, so slot[:k]
is not the oldest), group by gid(entry) = entry.goal_id or entry.goal, write the
provenance record, post the goal ids to wm-drain-goals.sh and compare its
verdict with the batch by hand. All of that is fixed. Running the handlers over
each batched observation, and the sq-013 relay filing, stay the model's.

Usage:
  spark-capture-batch.sh open --closing-goal <id> [--zone fresh|normal|tight] [--out <file>]
  spark-capture-batch.sh drain --batch <file>

open   wm-read.sh spark_capture --json --exclude-replay.
       Empty slot: writes the empty-branch provenance record
       ("worker-spark-replay: checked, 0 observations") and prints `empty: ...`.
       Otherwise: k = 25 at zone fresh, 10 at normal, 3 at tight. The zone is
       --zone, else a fresh session/context-budget.json reading, else tight (an
       unknown zone never widens the batch). The batch is every entry of the k
       goals whose oldest `_item_ts` (missing reads "0000") is oldest. Entries
       with neither goal_id nor goal are residue: counted, never batched, since
       the drain cannot subtract them. Writes {closing_goal, batch_goal_ids,
       entries} to --out (refuses an existing path; default under the agent's
       temp/scratch/<SID>/), then the FIRED provenance record naming the batch
       goal ids, and prints `batch: ...`.
drain  posts the batch file's goal ids to wm-drain-goals.sh spark_capture and
       prints the verdict. `kept` > 0 is expected (the rest of the slot).

Each prints one line, then the JSON. Exit codes:
  0  ok
  2  bad arguments, an existing --out, an unreadable slot or batch file, or a
     failed drain call. A failed slot read writes NO provenance record: it must
     not read as "checked, 0".
  3  open: the provenance record was refused (the batch file is removed, so
     nothing is drained this pass). drain: `removed` > entries in the file.
     The file holds every entry of its goals as read, so the excess reached the
     slot after `open` and was drained unread; the line counts it.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

SLOT = "spark_capture"
K_BY_ZONE = {"fresh": 25, "normal": 10, "tight": 3}
TIMEOUT = 120
EMPTY_CONTENT = "worker-spark-replay: checked, 0 observations"
FIRED_CONTENT = "worker-spark-replay: FIRED, {n} observation(s) from {gids}"


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
    return p.returncode, p.stdout, p.stderr


def _session_dir():
    try:
        from _paths import AGENT_DIR  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    return Path(AGENT_DIR) / "session" if AGENT_DIR else None


def gid(entry):
    """The drain's own matcher (wm_write.drain_goals / _replay_exclusion.entry_goal_id)."""
    if not isinstance(entry, dict):
        return None
    g = entry.get("goal_id") or entry.get("goal")
    return g.strip() if isinstance(g, str) and g.strip() else None


def resolve_zone(zone_arg, session_dir, now=None):
    """(zone, source): --zone, else a fresh budget reading, else tight."""
    if zone_arg:
        return zone_arg, "arg"
    if session_dir is not None:
        try:
            from compaction_primer import read_budget  # type: ignore
            fields, _why = read_budget(session_dir, now or datetime.now())
        except Exception:  # noqa: BLE001
            fields = None
        if fields and fields.get("zone") in K_BY_ZONE:
            return fields["zone"], "context-budget"
    return "tight", "default"


def choose(slot, k):
    """(batch_goal_ids, batch_entries, residue, unattributed): the k goals with
    the oldest entry. `residue` counts entries with no routing key at all (the
    legacy key-less residue that predates the sentinel stamp — undrainable, so
    never batched). `unattributed` lists the goal ids of entries the producer
    stamped UNATTRIBUTED (g-306-714): they ARE drainable and join the batch like
    any other goal, but the payload names them so a survivor is never mistaken
    for a real goal."""
    oldest, first, residue = {}, {}, 0
    unattributed = []
    for i, e in enumerate(slot):
        g = gid(e)
        if g is None:
            residue += 1
            continue
        if e.get("unattributed") and g not in unattributed:
            unattributed.append(g)
        ts = e.get("_item_ts")
        ts = str(ts) if ts else "0000"
        if g not in oldest or ts < oldest[g]:
            oldest[g] = ts
        first.setdefault(g, i)
    ranked = sorted(oldest, key=lambda g: (oldest[g], first[g]))[:k]
    keep = set(ranked)
    return ranked, [e for e in slot if gid(e) in keep], residue, unattributed


def _diary(goal, content, run):
    rec = json.dumps({"entry_type": "observation", "goal_id": goal, "content": content},
                     ensure_ascii=False)
    rc, _o, err = run("execution-diary.sh", "append", stdin=rec)
    return rc, (err or "").strip()[:300]


def _default_out(goal):
    try:
        from _paths import AGENT_DIR  # type: ignore
    except Exception:  # noqa: BLE001
        AGENT_DIR = ""
    if not AGENT_DIR:
        return None
    sid = os.environ.get("MIND_SID") or "nosid"
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in goal)
    return Path(AGENT_DIR) / "temp" / "scratch" / sid / f"spark-capture-batch-{safe}-{stamp}.json"


def open_batch(goal, zone_arg=None, out=None, run=None, session_dir=None, now=None):
    """(exit_code, line, payload)."""
    run = run or _run
    out = Path(out) if out else _default_out(goal)
    if out is None:
        return 2, "open: no --out and no agent directory resolved", {"error": "no_out"}
    if out.exists():
        return 2, f"open: refused, {out} already exists", {"error": "out_exists", "file": str(out)}
    rc, so, err = run("wm-read.sh", SLOT, "--json", "--exclude-replay")
    try:
        slot = json.loads(so) if rc == 0 and so.strip() else "unread"
    except ValueError:
        slot = "unread"
    if slot in (None, [], {}):
        drc, derr = _diary(goal, EMPTY_CONTENT, run)
        if drc != 0:
            return 3, "open: empty slot, provenance record refused", {
                "state": "empty", "provenance": "refused", "diary_error": derr}
        return 0, "empty: worker-spark-replay checked, 0 observations (recorded)", {
            "state": "empty", "provenance": "recorded"}
    if not isinstance(slot, list):
        return 2, "open: spark_capture unreadable, no provenance written", {
            "error": "slot_unreadable", "rc": rc, "stderr": (err or "").strip()[:300]}
    zone, source = resolve_zone(zone_arg, session_dir if session_dir is not None else _session_dir(), now)
    ids, entries, residue, unattributed = choose(slot, K_BY_ZONE[zone])
    payload = {"state": "batch", "zone": zone, "zone_source": source, "k": K_BY_ZONE[zone],
               "n_slot": len(slot), "n_batch_entries": len(entries), "batch_goal_ids": ids,
               "left": len(slot) - len(entries), "residue": residue,
               "unattributed": unattributed, "file": str(out)}
    if not entries:
        drc, derr = _diary(goal, EMPTY_CONTENT, run)
        payload.update(state="residue-only", provenance="recorded" if drc == 0 else "refused")
        if drc != 0:
            payload["diary_error"] = derr
            return 3, f"open: {residue} residue entr(ies) only, provenance record refused", payload
        return 0, f"empty: worker-spark-replay checked, 0 observations ({residue} residue, recorded)", payload
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "x", encoding="utf-8") as fh:
        json.dump({"closing_goal": goal, "batch_goal_ids": ids, "entries": entries}, fh,
                  ensure_ascii=False, default=str)
    drc, derr = _diary(goal, FIRED_CONTENT.format(n=len(entries), gids=", ".join(ids)), run)
    if drc != 0:
        out.unlink()
        payload.update(provenance="refused", diary_error=derr, file=None)
        return 3, "open: FIRED provenance record refused; batch file removed, nothing to drain", payload
    payload["provenance"] = "recorded"
    return 0, (f"batch: {len(entries)} entr(ies) / {len(ids)} goal(s) of {len(slot)} "
               f"(zone {zone}), {payload['left']} left, {residue} residue -> {out}"), payload


def drain_batch(batch_file, run=None):
    """(exit_code, line, payload)."""
    run = run or _run
    try:
        with open(batch_file, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        ids, entries = doc["batch_goal_ids"], doc["entries"]
        if not ids or not isinstance(ids, list) or not isinstance(entries, list):
            raise ValueError("empty batch")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return 2, f"drain: batch file unreadable ({type(exc).__name__})", {"error": "batch_unreadable"}
    rc, so, err = run("wm-drain-goals.sh", SLOT, stdin=json.dumps(ids, ensure_ascii=False))
    try:
        verdict = json.loads(so) if rc == 0 else None
    except ValueError:
        verdict = None
    if not isinstance(verdict, dict) or not isinstance(verdict.get("removed"), int):
        return 2, f"drain: wm-drain-goals.sh failed (rc={rc})", {
            "error": "drain_failed", "rc": rc, "stderr": (err or "").strip()[:300]}
    payload = {"removed": verdict["removed"], "kept": verdict.get("kept"),
               "n_batch_entries": len(entries), "batch_goal_ids": ids, "file": str(batch_file)}
    if "excluded_kept" in verdict:
        payload["excluded_kept"] = verdict["excluded_kept"]
    if verdict["removed"] > len(entries):
        payload["drained_unread"] = verdict["removed"] - len(entries)
        return 3, (f"drain: removed {verdict['removed']} > {len(entries)} batched: "
                   f"{payload['drained_unread']} row(s) that reached the slot after open drained unread"), payload
    return 0, f"drain: removed {verdict['removed']}, kept {verdict.get('kept')}", payload


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="spark-capture-batch.sh",
        description="Open (choose + provenance) and drain one bounded batch of the worker spark "
                    "replay over spark_capture. Prints one line, then JSON.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open", help="read the slot, write the batch file and the provenance record")
    o.add_argument("--closing-goal", required=True)
    o.add_argument("--zone", choices=sorted(K_BY_ZONE))
    o.add_argument("--out", help="batch file to create (refused if it exists)")
    d = sub.add_parser("drain", help="subtract the batch's goals from spark_capture")
    d.add_argument("--batch", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "open":
        code, line, payload = open_batch(a.closing_goal, a.zone, a.out)
    else:
        code, line, payload = drain_batch(a.batch)
    print(line)
    print(json.dumps(payload, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
