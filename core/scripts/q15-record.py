#!/usr/bin/env python3
"""Tally and record aspirations-verify Q1.5's generated checklist, by script.

Q1.5 has the model generate 5-10 yes/no items, judge each against the
artifact (pass / fail / na) and judge whether the goal's own verification
already covers it. Those are judgements and stay with the model. Steps 4 to 7
were bookkeeping: split the failures into covered and uncovered, gate on a
covered failure (a verification_gap per item in the sensory buffer), log the
uncovered items to meta/missing-verification-criteria.jsonl, set the
q1_5_passed / q1_5_checklist checkpoint keys and write the diary line. This
script does those, through the same wrappers, with verify-preflight's Writer
(so a checkpoint that anchors another goal is left alone, as there).

Items, as a JSON list on --items-file (or stdin with "-"):
  [{"item": "...", "result": "pass|fail|na", "coverage": "covered|uncovered|carried"}]
coverage is read only for a failed item. n_total counts every item, na too.
carried = a covered failure whose covering outcome is already a NOT MET
Closure-Evidence-Table row deferred to a live carrier (g-375-05): reported
under carried_failures, and it alone never gates.

Usage: q15-record.py --goal G --source S [--category C] [--artifact A]
                     --items-file F|- [--no-write]
Prints {"gate", "n_pass", "n_total", "covered_failures", "uncovered_failures", "carried_failures",
        "wrote", "write_failures", "not_written"}.
rc: 0 = no covered failure, 3 = a covered failure (all_passed = false,
status -> pending), 2 = bad items. A failed write is reported, never an rc.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

_spec = importlib.util.spec_from_file_location("verify_preflight", SCRIPT_DIR / "verify-preflight.py")
vp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vp)

RESULTS = ("pass", "fail", "na")
COVERAGE = ("covered", "uncovered", "carried")


def parse_items(data):
    """The items as (item, result, coverage) triples; ValueError on a bad shape."""
    if not isinstance(data, list) or not data:
        raise ValueError("items must be a non-empty JSON list")
    out = []
    for i, row in enumerate(data):
        if not isinstance(row, dict):
            raise ValueError(f"item {i} is not an object")
        text = str(row.get("item") or "").strip()
        result = str(row.get("result") or "").strip().lower()
        coverage = str(row.get("coverage") or "").strip().lower()
        if not text:
            raise ValueError(f"item {i} has no text")
        if result not in RESULTS:
            raise ValueError(f"item {i} result must be one of {RESULTS}")
        if result == "fail" and coverage not in COVERAGE:
            raise ValueError(f"failed item {i} needs coverage, one of {COVERAGE}")
        out.append((text, result, coverage))
    return out


def tally(items):
    n_pass = sum(1 for _t, r, _c in items if r == "pass")
    covered = [t for t, r, c in items if r == "fail" and c == "covered"]
    uncovered = [t for t, r, c in items if r == "fail" and c == "uncovered"]
    return n_pass, len(items), covered, uncovered


def record(goal_id, source, category, artifact, items, write=True, run=vp.run_script):
    n_pass, n_total, covered, uncovered = tally(items)
    out = {"gate": bool(covered), "n_pass": n_pass, "n_total": n_total,
           "covered_failures": covered, "uncovered_failures": uncovered,
           "carried_failures": [t for t, r, c in items if r == "fail" and c == "carried"],
           "wrote": [], "write_failures": [], "not_written": ["every write (--no-write)"]}
    if not write:
        return out
    rc, cp_out, _err = run(vp.bash_cmd(SCRIPT_DIR / "loop-state-save.sh", "read"), None)
    cp = vp.parse_json(cp_out) if rc == 0 else None
    w = vp.Writer(goal_id, run, cp if isinstance(cp, dict) else {})
    for text in covered:
        row = {"type": "verification_gap", "source_goal": goal_id,
               "observation": f"verify Q1.5 checklist FAIL (covered criterion): {text}"[:600]}
        w._do("sensory_buffer q1.5 gap", vp.bash_cmd(SCRIPT_DIR / "wm-append.sh", "sensory_buffer"),
              json.dumps(row, ensure_ascii=False))
    if uncovered:
        rec = {"goal_id": goal_id, "source": source, "category": category or "",
               "artifact": artifact or "", "items": uncovered, "note": "Q1.5 generated-checklist gap"}
        w._do("missing-criteria log", vp.bash_cmd(SCRIPT_DIR / "missing-criteria-log.sh"),
              json.dumps(rec, ensure_ascii=False))
    w.checkpoint(q1_5_passed="true", q1_5_checklist=f"{n_pass}/{n_total}")
    w.diary("finding", f"Q1.5 checklist: {n_pass}/{n_total} pass, "
                       f"{len(uncovered)} uncovered gap(s) logged")
    out.update(wrote=w.done, write_failures=w.failed, not_written=w.held)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", required=True)
    ap.add_argument("--category")
    ap.add_argument("--artifact")
    ap.add_argument("--items-file", required=True, help='JSON list of items, or "-" for stdin')
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args(argv)
    try:
        raw = sys.stdin.read() if args.items_file == "-" else Path(args.items_file).read_text(encoding="utf-8")
        items = parse_items(json.loads(raw))
    except (OSError, ValueError) as e:
        print(json.dumps({"error": str(e)}))
        return vp.RC_USAGE
    out = record(args.goal, args.source, args.category, args.artifact, items, write=not args.no_write)
    print(json.dumps(out, ensure_ascii=False))
    return vp.RC_FAIL if out["gate"] else 0


if __name__ == "__main__":
    sys.exit(main())
