#!/usr/bin/env python3
"""List the goals the precheck's Phase 0 completion checks would act on.

Phase 0 of aspirations-precheck held two loops written as pseudocode, so the
model walked every open goal itself each iteration:

  File Existence Checks       — a non-recurring goal with a `file_check` in
                                `verification.checks` is completed when the
                                file exists.
  Hypothesis Expiration Checks — a goal with a `hypothesis_id`, still pending
                                or in-progress, is expired when now is past its
                                `resolves_by`.

Both are mechanical. This script does the walk and prints the ids; the model
then acts on the listed goals only. It is DETECTIVE ONLY and never writes: a
close has to carry a Closure Evidence Table (goal-schemas.md, g-375-05) and an
expiry has to check the hypothesis record first, so the writes stay with the
caller, one goal at a time.

Two behaviour differences from the old pseudocode, both stricter:

  * `file_only` — the old loop closed a goal when ITS FILE existed, even when
    the goal also had command or metric checks that were never run. A goal
    whose file checks all pass but which has other check types is listed with
    `file_only: false`, so the caller runs `verify-check-eval.sh --goal` on it
    before any close instead of closing on file presence alone.
  * Every file check must pass, not just one. A goal with two file checks
    where only one path exists is not a candidate.

File checks are evaluated by `predicate.evaluate` (the same dispatch
`verify-check-eval.py` and the selector use), so path resolution, glob,
`min_count`, `condition: not_exists` and the type and field aliases match.
A check the evaluator cannot read (missing path, unknown condition) is
reported under `unevaluable`, never as a failure or a pass.

Goal reads go through the daemon like hypothesis-terminal-goal-check.py: the
world queue and the bound agent's queue, active aspirations only. A failed or
undecodable read is reported in `goal_read_failed` and sets `degraded`, so an
empty list on a blind read is never mistaken for an empty queue.

Usage:
    bash core/scripts/completion-candidates.sh [--now ISO] [--goals-json FILE]

`--goals-json` reads aspirations from a file instead of the daemon (tests):
either `{"world": [asp...], "agent": [asp...]}` or a bare list, taken as world.
Always exits 0 with JSON on stdout, unless the arguments are bad (exit 2).
"""

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _dt import parse_naive_iso  # noqa: E402

OPEN_STATUSES = ("pending", "in-progress")


def _parse_iso(ts):
    """Tolerant ISO parse. Returns datetime or None, never raises."""
    if not ts:
        return None
    try:
        return parse_naive_iso(str(ts))
    except Exception:
        return None


def _flatten(asps, source):
    goals = []
    for asp in asps or []:
        if not isinstance(asp, dict):
            continue
        for g in asp.get("goals", []) or []:
            if isinstance(g, dict):
                goals.append((source, asp.get("id"), g))
    return goals


def _read_goals_daemon(source):
    """Return (goals, ok) for ONE queue. Fail-open and reported."""
    import _rt
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except Exception as e:  # noqa: BLE001 - a blind read is reported, not raised
        print("[completion-candidates] %s read failed: %s" % (source, e),
              file=sys.stderr)
        return ([], False)
    try:
        data = _rt.tolerant_decode_aggregate(
            "completion-candidates: %s" % source, out)
    except SystemExit:
        print("[completion-candidates] %s undecodable" % source, file=sys.stderr)
        return ([], False)
    if data is None:
        return ([], True)
    asps = data.get("aspirations") if isinstance(data, dict) else data
    return (_flatten(asps, source), True)


def _read_goals_file(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, list):
        data = {"world": data}
    goals = []
    for source in ("world", "agent"):
        goals.extend(_flatten(data.get(source), source))
    return goals


def _checks(goal):
    ver = goal.get("verification")
    if not isinstance(ver, dict):
        return []
    checks = ver.get("checks")
    return [c for c in checks if isinstance(c, dict)] if isinstance(checks, list) else []


def file_candidate(goal, evaluate, normalize):
    """Classify one goal for the File Existence Checks.

    Returns (kind, entry): kind is "candidate", "unevaluable" or None.
    """
    if goal.get("status") not in OPEN_STATUSES or goal.get("recurring"):
        return (None, None)
    normed = [normalize(c) for c in _checks(goal)]
    file_checks = [c for c in normed if c.get("type") == "file_check"]
    if not file_checks:
        return (None, None)
    other_types = sorted({c.get("type") or "missing" for c in normed
                          if c.get("type") != "file_check"})
    matched = []
    for c in file_checks:
        r = evaluate(c)
        if not getattr(r, "evaluable", True):
            return ("unevaluable", {"path": c.get("path"), "reason": r.reason})
        if not r.passed:
            return (None, None)
        matched.append({"path": c.get("path"),
                        "condition": c.get("condition", "exists"),
                        "matches": (r.observed_value or {}).get("matches")})
    return ("candidate", {"file_checks": matched,
                          "file_only": not other_types,
                          "other_check_types": other_types})


def expiry_candidate(goal, now):
    """Classify one goal for the Hypothesis Expiration Checks.

    Returns (kind, entry): kind is "candidate", "unparseable" or None.
    """
    if goal.get("status") not in OPEN_STATUSES or not goal.get("hypothesis_id"):
        return (None, None)
    raw = goal.get("resolves_by")
    if not raw:
        return (None, None)
    when = _parse_iso(raw)
    if when is None:
        return ("unparseable", {"resolves_by": raw})
    if now <= when:
        return (None, None)
    return ("candidate", {"resolves_by": raw,
                          "days_past": round((now - when).total_seconds() / 86400, 1)})


def scan(goals, now, evaluate, normalize):
    out = {"file_candidates": [], "file_unevaluable": [],
           "expiry_candidates": [], "expiry_unparseable": []}
    for source, asp_id, g in goals:
        base = {"goal_id": g.get("id"), "source": source, "aspiration_id": asp_id,
                "title": g.get("title", "")}
        kind, entry = file_candidate(g, evaluate, normalize)
        if kind == "candidate":
            out["file_candidates"].append(dict(base, **entry))
        elif kind == "unevaluable":
            out["file_unevaluable"].append(dict(base, **entry))
        kind, entry = expiry_candidate(g, now)
        if kind is not None:
            entry = dict(base, hypothesis_id=g.get("hypothesis_id"), **entry)
            key = "expiry_candidates" if kind == "candidate" else "expiry_unparseable"
            out[key].append(entry)
    out["expiry_candidates"].sort(key=lambda e: -e["days_past"])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--now", help="ISO time to judge resolves_by against (tests)")
    ap.add_argument("--goals-json", help="read aspirations from FILE, not the daemon")
    args = ap.parse_args(argv)

    if args.now:
        now = _parse_iso(args.now)
        if now is None:
            print("[completion-candidates] bad --now: %s" % args.now, file=sys.stderr)
            return 2
    else:
        now = dt.datetime.now().replace(microsecond=0)

    from predicate import evaluate, normalize_check

    goal_read_failed = []
    if args.goals_json:
        goals = _read_goals_file(args.goals_json)
    else:
        goals = []
        for source in ("world", "agent"):
            got, ok = _read_goals_daemon(source)
            if not ok:
                goal_read_failed.append(source)
            goals.extend(got)

    result = scan(goals, now, evaluate, normalize_check)
    result.update({
        "scanned": len(goals),
        "now": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "goal_read_failed": goal_read_failed,
        "degraded": bool(goal_read_failed),
    })
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
