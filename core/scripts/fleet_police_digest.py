#!/usr/bin/env python3
"""fleet_police_digest.py -- one digest over the lane outputs written by fleet-police-lanes.sh (, gap-312).

Reads <DIR>/lanes.tsv plus, per lane, <name>.out / <name>.err / <name>.rc / <name>.t, and prints for EVERY lane:
its rc, stdout bytes ON DISK, stderr bytes and the box-clock read time, with a verdict:
  OK       rc in the lane's ok set and stdout non-empty (or the lane may be empty by design)
  FINDING  rc in the lane's finding set (a result the lane exists to report; never an error)
  BLIND    anything else: a refusal, a timeout (124), a missing rc file or empty stdout where output was owed.
           A BLIND lane is a lane that measured nothing; it never reads as clean.
Then the blocked census (lane 'blocked'): shape and byte count beside every count, the number of rows carrying
precondition_unevaluable beside a raw control, and a delta against the previous run (--prev DIR).
Writes <DIR>/digest.json and <DIR>/blocked-ids.tsv so the next run diffs ids, not counts in a note.

Usage: py -3 fleet_police_digest.py --dir DIR [--prev PREV_DIR]
Exit: 0 digest printed, no BLIND lane; 3 at least one BLIND lane; 2 usage or unreadable lanes.tsv.
Read-only apart from the two files above. Posts nothing, clears nothing, decides nothing.
"""
import argparse
import collections
import json
import os
import re
import sys

NON_GENUINE = ("routed_to_agent", "candidate_tier")
UNEV_HEAD = "Preconditions NOT EVALUABLE"


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def load_lanes(d):
    path = os.path.join(d, "lanes.tsv")
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip() or line.startswith("#"):
                    continue
                p = line.rstrip("\n").split("\t")
                if len(p) < 7:
                    continue
                rows.append({"name": p[0], "letter": p[1], "writes": p[2] == "1",
                             "ok": [x for x in p[3].split(",") if x not in ("", "-")],
                             "finding": [x for x in p[4].split(",") if x not in ("", "-")],
                             "allow_empty": p[5] == "1"})
    except OSError as exc:
        print("lanes.tsv unreadable: %s" % exc, file=sys.stderr)
        return None
    return rows


def lane_verdict(lane, d):
    n = lane["name"]
    rc = _read(os.path.join(d, n + ".rc"))
    out_b = _size(os.path.join(d, n + ".out"))
    err_b = _size(os.path.join(d, n + ".err"))
    t = _read(os.path.join(d, n + ".t")) or "-"
    if rc is None or out_b is None:
        verdict, why = "BLIND", "no rc or no stdout file"
    elif rc in lane["finding"]:
        verdict, why = "FINDING", ""
    elif rc not in lane["ok"]:
        verdict, why = "BLIND", "rc %s outside ok set %s" % (rc, ",".join(lane["ok"]))
    elif out_b == 0 and not lane["allow_empty"]:
        verdict, why = "BLIND", "rc ok but zero stdout bytes"
    else:
        verdict, why = "OK", ""
    return {"name": n, "letter": lane["letter"], "writes": lane["writes"], "rc": rc, "stdout_bytes": out_b,
            "stderr_bytes": err_b, "read": t, "verdict": verdict, "why": why}


def census(d):
    path = os.path.join(d, "blocked.out")
    try:
        raw = open(path, "rb").read()
    except OSError:
        return None
    try:
        rows = json.loads(raw.decode("utf-8"))["blocked_goals"]
    except (ValueError, KeyError, TypeError) as exc:
        return {"error": "blocked.out is not the selector's JSON (%s)" % exc, "bytes": len(raw)}
    gen = {r["goal_id"]: r for r in rows if r.get("block_reason") not in NON_GENUINE}
    unev = sorted(r["goal_id"] for r in rows
                  if str(r.get("block_detail") or "").startswith(UNEV_HEAD) or r.get("precondition_unevaluable"))
    raw_ctl = sum(1 for r in rows if "NOT EVALUABLE" in str(r.get("block_detail") or ""))
    return {"bytes": len(raw), "rows": len(rows), "genuine": len(gen),
            "by_reason": dict(collections.Counter(r.get("block_reason") for r in rows)),
            "genuine_by_priority": dict(collections.Counter(r.get("priority") for r in gen.values())),
            "unevaluable_ids": unev, "unevaluable_raw_control": raw_ctl,
            "ids": {i: [r.get("block_reason"), r.get("priority")] for i, r in gen.items()}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--prev")
    a = ap.parse_args()
    lanes = load_lanes(a.dir)
    if lanes is None:
        return 2
    results = [lane_verdict(l, a.dir) for l in lanes]
    for r in results:
        print("LANE %s %-14s rc=%s stdout=%sB stderr=%sB read=%s %s%s%s" % (
            r["letter"], r["name"], r["rc"], r["stdout_bytes"], r["stderr_bytes"], r["read"],
            "[WRITES] " if r["writes"] else "", r["verdict"], (" (%s)" % r["why"]) if r["why"] else ""))
    blind = [r["name"] for r in results if r["verdict"] == "BLIND"]
    c = census(a.dir)
    if c is None:
        print("CENSUS blocked.out absent: lane c is BLIND, no census")
    elif "error" in c:
        print("CENSUS BLIND: %s (bytes %d)" % (c["error"], c["bytes"]))
        blind.append("blocked-census")
    else:
        print("CENSUS blocked.out %dB | rows %d | genuine %d | by_reason %s" % (c["bytes"], c["rows"], c["genuine"], c["by_reason"]))
        print("CENSUS genuine by priority %s" % c["genuine_by_priority"])
        flag = "" if len(c["unevaluable_ids"]) == c["unevaluable_raw_control"] else " MISMATCH-WITH-RAW-CONTROL"
        print("CENSUS precondition_unevaluable %d %s | raw control (detail contains 'NOT EVALUABLE') %d%s" % (
            len(c["unevaluable_ids"]), c["unevaluable_ids"], c["unevaluable_raw_control"], flag))
        if a.prev:
            pj = _read(os.path.join(a.prev, "digest.json"))
            pt = os.path.join(a.prev, "blocked-ids.tsv")
            old = {}
            try:
                with open(pt, encoding="utf-8") as fh:
                    for line in fh:
                        p = line.rstrip("\n").split("\t")
                        if len(p) >= 3 and p[0] != "goal_id":
                            old[p[0]] = p[1]
            except OSError:
                pass
            if pj is None or not old:
                print("DELTA no previous digest.json/blocked-ids.tsv in %s: first run, no delta" % a.prev)
            else:
                prev = json.loads(pj).get("census") or {}
                new_ids = sorted(set(c["ids"]) - set(old))
                gone_ids = sorted(set(old) - set(c["ids"]))
                moves = [i for i in set(old) & set(c["ids"]) if old[i] != c["ids"][i][0]]
                print("DELTA vs %s: genuine %+d | unevaluable %+d | NEW %d | GONE %d | bucket moves %d" % (
                    a.prev, c["genuine"] - prev.get("genuine", 0),
                    len(c["unevaluable_ids"]) - len(prev.get("unevaluable_ids", [])), len(new_ids), len(gone_ids), len(moves)))
                print("DELTA NEW ids %s" % new_ids[:60])
                print("DELTA GONE ids %s (resolve each against the live store before reading it as done)" % gone_ids[:60])
        with open(os.path.join(a.dir, "blocked-ids.tsv"), "w", encoding="utf-8") as fh:
            fh.write("goal_id\tblock_reason\tpriority\n")
            for i in sorted(c["ids"]):
                fh.write("%s\t%s\t%s\n" % (i, c["ids"][i][0], c["ids"][i][1]))
    summary = {"lanes": results, "blind": blind, "census": {k: v for k, v in (c or {}).items() if k != "ids"}}
    with open(os.path.join(a.dir, "digest.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    print("BLIND lanes: %s" % (blind if blind else "none"))
    return 3 if blind else 0


if __name__ == "__main__":
    sys.exit(main())
