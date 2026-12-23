#!/usr/bin/env python3
"""skill-gap-deferral-recheck -- re-check every `deferred-to-goal` skill gap's tracker.

A gap whose status is `deferred-to-goal` names, in `resolution_tracked_by`, the
goal that carries its decided resolution. The status suppresses forging, so it
carries a re-check obligation: a deferral whose tracker died must not silence
the gap forever (reclaim-routed-work.md rule 3). aspirations-spark Phase 6.5 and
aspirations-evolve Step 9 both used to walk that re-check by hand, one probe and
one branch per gap. This script runs it the same way for both callers.

Usage:
    skill-gap-deferral-recheck.py [--gap GAP_ID]
    skill-gap-deferral-recheck.py --apply GAP_ID [--title-confirmed]
    skill-gap-deferral-recheck.py --apply-all

Rules per gap (the ones both skills stated):
    resolution_tracked_by absent or empty -> malformed: set `registered`. The ONE
        case that fails OPEN, because a deferral naming nothing can never clear.
    tracker probe errors, returns no row, or the row cannot be attributed
        -> unreadable: leave the gap alone (fail CLOSED, guard-487).
    tracker skipped or expired -> void: set `registered`.
    tracker completed -> resolved: set `satisfied-by-extension`.
    tracker still open -> live: leave the gap alone.

The probe is `aspirations-query.sh --goal-field id <tracker> --full`, run as
MIND_AGENT=<gap.registered_by> when the gap names a registrar: a per-agent
goal id names a different goal in every agent's queue (guard-5887), so it is
only meaningful in its owner's queue. A row from an agent queue with no
registrar to read it as is unattributable, so unreadable. Rows are read the way
the endpoint documents them: a live copy over a `superseded` stub (g-115-13308),
an `archived` row as an ordinary row, and an `evicted` tombstone by its
`terminal_status`.

What stays the caller's call: whether a row from an agent queue is the work the
gap's `resolution_note` names (core/config/rationale/gap-tracker-queue-local-ids.md).
Such results carry needs_title_check, the row's title and the note, and
--apply refuses them without --title-confirmed.

Output: one JSON object, {checked, results: [...]}, or with --apply
{gap_id, applied, new_status, reason, ...}. Each result has gap_id, tracker,
verdict (malformed|unreadable|void|resolved|live), new_status (null when the
gap is left alone), row_source, row_status, row_title, resolution_note,
needs_title_check and reason.

--apply writes through meta-set.sh: `gaps[i].status`, then a dated note
appended to `gaps[i].description` (both skills said "note why in the
description"). A description write that fails is reported, not undone.

--apply-all (aspirations-evolve Step 9) re-checks every deferred gap and
writes each result whose new_status is set and needs no title check, the same
two writes as --apply. It prints a count line, then one line per result:
    APPLIED <gap> <verdict> -> <new_status> tracker=<id> reason=...
    LIVE | UNREADABLE <gap> tracker=<id> reason=...      (left alone)
    TITLE-CHECK <gap> <verdict> -> <new_status> tracker=<id> row_title="..."
        resolution_note="..."   (the caller judges; --apply <gap> --title-confirmed)
    FAILED <gap> ... reason=...  (a status write that did not land)
A gap id that appears more than once is UNREADABLE (its index is ambiguous).

Exit 0 = ran (whatever the verdicts), 1 = --apply refused or a write failed
(--apply-all: any FAILED line), 2 = the gap store could not be read.
"""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402

DEFERRED = "deferred-to-goal"
VOID_STATUSES = ("skipped", "expired")
SUBPROCESS_TIMEOUT = 120


def _forge_gate():
    """forge-gate-check.py owns the gap store's path and reader (load_gaps)."""
    spec = importlib.util.spec_from_file_location(
        "forge_gate_check_for_deferral", SCRIPT_DIR / "forge-gate-check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_gaps():
    return _forge_gate().load_gaps()


def _run(script, *args, env=None):
    try:
        return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                              text=True, timeout=SUBPROCESS_TIMEOUT, env=env)
    except ValueError as e:
        return subprocess.CompletedProcess([script, *args], 2, "", str(e))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            [script, *args], 124, "", f"timed out after {SUBPROCESS_TIMEOUT}s")


def probe_tracker(tracker, registered_by):
    """Return the tracker's rows from aspirations-query, or None when the probe
    errored or answered something other than a JSON list."""
    env = None
    if registered_by:
        env = {**os.environ, "MIND_AGENT": registered_by, "MIND_AGENT": registered_by}
    proc = _run("aspirations-query.sh", "--goal-field", "id", tracker, "--full", env=env)
    if proc.returncode != 0:
        return None
    try:
        rows = json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    return rows if isinstance(rows, list) else None


def _row_status(row):
    if row.get("disposition") == "evicted":
        return row.get("terminal_status")
    return row.get("status")


def pick_row(rows, tracker):
    """The one row the tracker id resolves to, or (None, reason)."""
    mine = [r for r in rows if isinstance(r, dict)
            and (r.get("id") or r.get("goal_id")) == tracker]
    if not mine:
        return None, "no row for the tracker id"
    live = [r for r in mine if r.get("status") != "superseded"]
    if live:
        mine = live
    if len(mine) > 1:
        return None, f"{len(mine)} rows answer the tracker id"
    return mine[0], ""


def check_gap(gap, probe=probe_tracker):
    tracker = str(gap.get("resolution_tracked_by") or "").strip()
    out = {"gap_id": gap.get("id"), "tracker": tracker or None, "verdict": None,
           "new_status": None, "row_source": None, "row_status": None, "row_title": None,
           "resolution_note": gap.get("resolution_note"), "needs_title_check": False,
           "reason": ""}
    if gap.get("status") != DEFERRED:
        out.update(verdict="not-deferred", reason=f"status is {gap.get('status')!r}")
        return out
    if not tracker:
        out.update(verdict="malformed", new_status="registered",
                   reason="deferral names no tracker, so it could never clear")
        return out
    registered_by = str(gap.get("registered_by") or "").strip()
    rows = probe(tracker, registered_by or None)
    if rows is None:
        out.update(verdict="unreadable", reason="tracker probe errored")
        return out
    row, why = pick_row(rows, tracker)
    if row is None:
        out.update(verdict="unreadable", reason=why)
        return out
    status = _row_status(row)
    out.update(row_source=row.get("source"), row_status=status, row_title=row.get("title"))
    if row.get("source") == "agent":
        if not registered_by:
            out.update(verdict="unreadable",
                       reason="agent-queue row and the gap names no registered_by")
            return out
        out["needs_title_check"] = True
    if status in VOID_STATUSES:
        out.update(verdict="void", new_status="registered",
                   reason=f"tracker {tracker} is {status}; the deferral is void")
    elif status == "completed":
        out.update(verdict="resolved", new_status="satisfied-by-extension",
                   reason=f"tracker {tracker} completed; the resolution shipped")
    elif status:
        out.update(verdict="live", reason=f"tracker {tracker} is {status}")
    else:
        out.update(verdict="unreadable", reason="tracker row carries no status")
    if out["new_status"] is None:
        out["needs_title_check"] = False
    return out


def _meta_set(dotpath, value, reason):
    return _run("meta-set.sh", "skill-gaps.yaml", dotpath, value, "--string",
                "--reason", reason)


def _gap_index(gaps, gap_id):
    idx = [i for i, g in enumerate(gaps) if isinstance(g, dict) and g.get("id") == gap_id]
    return idx[0] if len(idx) == 1 else None, len(idx)


def apply_gap(gap_id, title_confirmed, gaps=None, probe=probe_tracker, meta_set=_meta_set, reload=None):
    gaps = load_gaps() if gaps is None else gaps
    i, n = _gap_index(gaps, gap_id)
    if i is None:
        return {"gap_id": gap_id, "applied": False, "new_status": None,
                "reason": f"gap id appears {n} times in the gap store"}
    res = check_gap(gaps[i], probe=probe)
    res["applied"] = False
    if res["new_status"] is None:
        res["reason"] = f"nothing to apply ({res['verdict']}: {res['reason']})"
        return res
    if res["needs_title_check"] and not title_confirmed:
        res["reason"] = ("the tracker row is from an agent queue: confirm its title matches "
                         "the resolution_note, then pass --title-confirmed")
        return res
    return _write_fresh(gaps[i], res, reload or (lambda: gaps), meta_set)


def _write(gaps, i, res, meta_set):
    """The two writes --apply makes: the status, then a dated note on the description."""
    why = f"deferral re-check: {res['reason']}"
    res["applied"] = False
    proc = meta_set(f"gaps[{i}].status", res["new_status"], why)
    if proc.returncode != 0:
        res["reason"] = f"status write failed: {(proc.stderr or proc.stdout).strip()[:200]}"
        return res
    res["applied"] = True
    note = f"{gaps[i].get('description') or ''} [{date.today().isoformat()} {why}]".strip()
    dproc = meta_set(f"gaps[{i}].description", note, why)
    res["description_noted"] = dproc.returncode == 0
    return res


def _write_fresh(gap, res, reload, meta_set):
    """_write against the store as it is now: the probes take time, and a gap edited, moved or
    settled since the first read must not get this run's index, status or description."""
    res["applied"] = False
    try:
        gaps = reload()
    except Exception as e:  # GateError or an unreadable store
        res["reason"] = f"nothing written: gap store unreadable before the write: {e}"
        return res
    i, n = _gap_index(gaps, gap.get("id"))
    same = ("status", "resolution_tracked_by", "registered_by")
    if i is None or any(gaps[i].get(k) != gap.get(k) for k in same):
        res["reason"] = "nothing written: the gap changed while this ran; run this again"
        return res
    return _write(gaps, i, res, meta_set)


def apply_all(gaps, probe=probe_tracker, meta_set=_meta_set, reload=None):
    """Re-check every deferred gap; write each verdict that needs no judgment, each against
    a fresh read of the store (reload; default: the list given). Returns (lines, any_failed)."""
    reload = reload or (lambda: gaps)
    rows, counts = [], {"APPLIED": 0, "LIVE": 0, "UNREADABLE": 0, "TITLE-CHECK": 0, "FAILED": 0}
    deferred = [g for g in gaps if isinstance(g, dict) and g.get("status") == DEFERRED]
    for gap in deferred:
        i, n = _gap_index(gaps, gap.get("id"))
        if i is None:
            res = {"gap_id": gap.get("id"), "tracker": gap.get("resolution_tracked_by"),
                   "verdict": "unreadable", "new_status": None,
                   "reason": f"gap id appears {n} times in the gap store"}
        else:
            res = check_gap(gap, probe=probe)
        head = f"{res['gap_id']} {res['verdict']} -> {res['new_status']}"
        tail = f"tracker={res['tracker']} reason={res['reason']}"
        if res["new_status"] is None:
            kind = "LIVE" if res["verdict"] == "live" else "UNREADABLE"
            line = f"{kind} {res['gap_id']} {tail}"
        elif res.get("needs_title_check"):
            kind = "TITLE-CHECK"
            line = (f"{kind} {head} tracker={res['tracker']} "
                    f"row_title={json.dumps(res['row_title'], ensure_ascii=False)} "
                    f"resolution_note={json.dumps(res['resolution_note'], ensure_ascii=False)}")
        else:
            res = _write_fresh(gap, res, reload, meta_set)
            kind = "APPLIED" if res["applied"] else "FAILED"
            line = f"{kind} {head} tracker={res['tracker']} reason={res['reason']}"
            if res["applied"] and not res["description_noted"]:
                line += " (description note did not land)"
        counts[kind] += 1
        rows.append(line)
    summary = (f"skill-gap-deferral-recheck --apply-all: {len(deferred)} deferred gap(s) checked, "
               + ", ".join(f"{n} {k.lower()}" for k, n in counts.items()))
    return [summary] + rows, counts["FAILED"] > 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gap", help="check only this gap")
    ap.add_argument("--apply", metavar="GAP_ID", help="write this gap's verdict")
    ap.add_argument("--title-confirmed", action="store_true",
                    help="the agent-queue tracker row's title matches the resolution_note")
    ap.add_argument("--apply-all", action="store_true",
                    help="re-check every deferred gap and write each verdict that needs no title check")
    args = ap.parse_args(argv)
    if args.apply_all and (args.gap or args.apply or args.title_confirmed):
        ap.error("--apply-all takes no --gap, --apply or --title-confirmed")
    try:
        gaps = load_gaps()
    except Exception as e:  # GateError or an unreadable store
        print(json.dumps({"error": f"gap store unreadable: {e}"}))
        return 2
    if args.apply_all:
        lines, failed = apply_all(gaps, reload=load_gaps)
        print("\n".join(lines))
        return 1 if failed else 0
    if args.apply:
        res = apply_gap(args.apply, args.title_confirmed, gaps=gaps, reload=load_gaps)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("applied") else 1
    pool = [g for g in gaps if isinstance(g, dict)
            and (g.get("id") == args.gap if args.gap else g.get("status") == DEFERRED)]
    results = [check_gap(g) for g in pool]
    print(json.dumps({"checked": len(results), "results": results}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
