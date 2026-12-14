#!/usr/bin/env python3
"""list-hidden-waits — read-side listing of date-held goals whose stored wait already passes.

WHY THIS EXISTS (g-378-17329). A goal can carry a FUTURE `deferred_until` while
its structured wait (a command_succeeds precondition) ALREADY passes. The
selector hides it (`_deferred_until.has_future_deferred_until` supersedes the
defer arm), and both defer sweeps skip it for the same reason
(defer-recheck.py, precondition-defer-recheck.py). Nobody prints the set, so a
lapsing DEV TURN or a waiting verdict stays invisible until a sweep wakes it by
hand — measured at 5, 1 and 5 late wakes across occurrences 517/518/520 of
sweep g-115-22. This listing is the read-side detector the sweeps never were.

WHAT IT PRINTS. Every active goal whose `deferred_until` is still in the future
AND that holds at least one structured precondition, classified:

  all_pass  — every non-box-local structured precondition reads passed=True.
              These are the hidden waits: the date holds, the wait does not.
  partial   — some pass, some fail. Reported with the passing ARMS named, not
              only the exit code (a wait can pass without a cue: g-115-15139's
              waits exit 0 with no output).
  no_struct — deferred_until future but no structured preconditions (free-form
              defer or a bare date only). Reported separately: shape (b) of the
              goal's census — a BARE deferred_until beside no wait at all.

SHAPES COVERED (the goal's own census, occurrence 520):
  (a) a precondition_unmet defer whose date was copied into deferred_until;
  (b) a BARE deferred_until with no defer_reason at all — a scan keyed on the
      defer text misses it, so this listing keys on the structured fields;
  (c) a wait that passes without a cue — the passing arm is reported per row.

It is READ-ONLY: it never clears, never writes a defer, never touches the
queue. The clear is the recheck sweep's job once the date has passed.

Exit codes: 0 always (a listing is a report, not a gate).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _deferred_until import has_future_deferred_until  # noqa: E402  (SSOT, )
import _rt  # canonical Python -> daemon client (post-cutover)
from predicate import evaluate_all  # noqa: E402


def _read_goals(source):
    """Read all active goals from one queue source via the daemon.

    Mirrors precondition-defer-recheck._read_goals: RtError is FATAL
    (guard-383 — a silent return would present a partial aggregate as the
    whole portfolio). Each goal carries `_source` and `_aspiration_id`.
    """
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        print(f"[list-hidden-waits] {source} read failed: {e.body or e}",
              file=sys.stderr)
        sys.exit(1)
    data = json.loads(out) if isinstance(out, str) else out
    goals = []
    for asp in (data.get("aspirations") if isinstance(data, dict) else data) or []:
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            g["_aspiration_id"] = asp.get("id")
            goals.append(g)
    return goals


def _split_box_local(struct_pcs):
    """(decidable, set_aside): box_local predicates are THIS box's verdict, and
    this listing runs on one box — set them aside and say so per row."""
    decidable = [p for p in struct_pcs if p.get("box_local") is not True]
    set_aside = [p for p in struct_pcs if p.get("box_local") is True]
    return decidable, set_aside


def main():
    ap = argparse.ArgumentParser(
        description=("List date-held goals whose stored wait already passes "
                     "(read-side; never clears). g-378-17329."),
    )
    ap.add_argument("--source", choices=["world", "agent", "both"], default="both",
                    help="Queue source to scan (default: both).")
    ap.add_argument("--output", choices=["json", "human"], default="human",
                    help="Report shape (default: human).")
    ap.add_argument("--include-partial", action="store_true",
                    help="Also list partial-pass rows (default: all_pass only "
                         "plus the no_struct count).")
    args = ap.parse_args()

    sources = ["world", "agent"] if args.source == "both" else [args.source]
    all_goals = []
    for s in sources:
        all_goals.extend(_read_goals(s))

    now = None  # has_future_deferred_until injects its own now
    date_held = [g for g in all_goals if has_future_deferred_until(g, now)]

    rows = {"all_pass": [], "partial": [], "no_struct": 0,
            "no_struct_goals": [], "scanned": len(all_goals),
            "date_held": len(date_held)}

    for g in date_held:
        gid = g.get("id")
        pcs_raw = (g.get("verification") or {}).get("preconditions") or []
        # dict-structured predicates only (mirrors precondition-defer-recheck
        # _recheck_candidate and goal-selector): string preconditions are
        # LLM-judgment-only and never reach evaluation.
        struct_pcs = [p for p in pcs_raw
                      if isinstance(p, dict) and "type" in p]
        struct_pcs, box_local = _split_box_local(struct_pcs)
        if not struct_pcs:
            rows["no_struct"] += 1
            rows["no_struct_goals"].append({
                "goal_id": gid, "source": g.get("_source"),
                "deferred_until": g.get("deferred_until"),
                "has_defer_reason": bool(g.get("defer_reason")),
                "raw_pc_count": len(pcs_raw),
            })
            continue
        results = evaluate_all(struct_pcs, mode="all", include_skippable=True)
        passed = [r for r in results if r.passed]
        failed = [r for r in results if not r.passed]
        row = {
            "goal_id": gid,
            "source": g.get("_source"),
            "deferred_until": g.get("deferred_until"),
            "defer_reason": (g.get("defer_reason") or "")[:120],
            "struct_pc_count": len(struct_pcs),
            "box_local_set_aside": [p.get("id") for p in box_local],
            "passing_arms": [
                {"type": r.type, "id": r.predicate_id,
                 "observed": r.observed_value} for r in passed
            ],
            "failing_arms": [
                {"type": r.type, "id": r.predicate_id,
                 "observed": r.observed_value, "reason": r.reason} for r in failed
            ],
        }
        if failed:
            if args.include_partial:
                rows["partial"].append(row)
        else:
            rows["all_pass"].append(row)

    if args.output == "json":
        print(json.dumps(rows, indent=2, default=str))
    else:
        print(f"list-hidden-waits: scanned={rows['scanned']} "
              f"date_held={rows['date_held']} "
              f"no_struct={rows['no_struct']}")
        for r in rows["all_pass"]:
            print(f"  ALL_PASS {r['goal_id']} [{r['source']}] "
                  f"deferred_until={r['deferred_until']} "
                  f"defer={(r['defer_reason'] or '(bare)')[:60]!r} "
                  f"passing_arms={len(r['passing_arms'])}")
            for a in r["passing_arms"]:
                print(f"      pass {a['type']} id={a['id']} observed={a['observed']}")
        if args.include_partial:
            for r in rows["partial"]:
                print(f"  PARTIAL {r['goal_id']} [{r['source']}] "
                      f"deferred_until={r['deferred_until']}")
        if rows["no_struct_goals"]:
            print(f"  no_struct date-held goals: "
                  f"{', '.join(g['goal_id'] for g in rows['no_struct_goals'])}")

    # Machine-readable summary line for callers.
    print(f"SUMMARY all_pass={len(rows['all_pass'])} "
          f"partial={len(rows['partial'])} no_struct={rows['no_struct']}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())