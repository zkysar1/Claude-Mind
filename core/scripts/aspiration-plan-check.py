#!/usr/bin/env python3
"""Pre-flight for the plan check (gates/aspiration_plan.py).

    echo '<candidate aspiration JSON>' | aspiration-plan-check.py [--output json|human]
        Is this project filed with a plan, and does the plan agree with the program risk
        list as it stands today? A sprint is not checked.
    echo '{"parent": {...}, "children": [...]}' | aspiration-plan-check.py --children
        Do the children of a decomposed goal carry every outcome the parent promised?
        Optional keys: "carried_by": {"<n>": "<child title start>"}, "withdrawn": {"<n>": "<why>"}.
    aspiration-plan-check.py --leans
        What the open projects of this world say they lean on, line by line, and the
        dependencies they name that the risk list does not hold yet.

Exit codes: 0 pass (or not checked) | 3 would block, the only verdict | 2 the check did not run
(usage, unreadable input, an unexpected error). 1 is never returned on purpose: python itself exits 1
on a crash or a failed import, so a caller that read 1 as a verdict would take a broken check for one.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from _paths import WORLD_DIR  # noqa: E402
from gates.aspiration_plan import (  # noqa: E402
    DEFAULT_CONFIG, LINE_PREFIX, entries, evaluate, evaluate_children,
)
from gates.aspiration_supply import read_jsonl  # noqa: E402

TAG = "[aspiration-plan-check]"
WOULD_BLOCK = 3  # the one verdict code (see the exit codes above)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _config() -> dict:
    try:
        from _config_overlay import merged_config
        block = (merged_config("aspirations.yaml") or {}).get("plan_check") or {}
        return {**DEFAULT_CONFIG, **{k: v for k, v in block.items() if v is not None}}
    except Exception as exc:  # fail-open to defaults, but say so
        print("%s WARN: config read failed (%s); using defaults" % (TAG, exc), file=sys.stderr)
        return dict(DEFAULT_CONFIG)


def risk_list(world_dir, now: datetime):
    """(ids of the active lines, {line id: where it stands} for the lines in trouble).
    The ids are None when this world has no list or it could not be read."""
    try:
        import _risk_lines as rl
        led, rows, _program = rl.read_world(world_dir, now)
        lines = rl.active(led["lines"])
        if not lines:
            return None, {}
        states = [rl.state_of(ln, rows, now) for ln in lines]
        bad = set(rl.lanes(led, states)["trouble"])
        return ([ln["id"] for ln in lines],
                {s["id"]: "%s: %s" % (s["state"], rl.stands(s)) for s in states if s["id"] in bad})
    except Exception as exc:  # a world whose list cannot be read is checked without it
        print("%s WARN: the risk list could not be read (%s: %s)" % (TAG, type(exc).__name__, exc), file=sys.stderr)
        return None, {}


def leans(world_dir, now: datetime) -> dict:
    """What the open projects say they lean on and add to."""
    _active, bad = risk_list(world_dir, now)
    out = {"projects_with_a_plan": 0, "lines": {}, "adds": {}, "unlisted": [], "in_trouble": bad}
    for asp in read_jsonl(Path(world_dir) / "aspirations.jsonl"):
        plan = asp.get("plan") if isinstance(asp, dict) else None
        if not isinstance(plan, dict) or asp.get("status") not in (None, "active"):
            continue
        out["projects_with_a_plan"] += 1
        for entry in entries(plan.get("leans_on")):
            if entry.startswith(LINE_PREFIX):
                out["lines"].setdefault(entry, []).append(asp.get("id"))
            elif not entry.casefold().startswith(("nothing:", "none:")):
                out["unlisted"].append({"aspiration": asp.get("id"), "says": entry})
        for entry in entries(plan.get("adds_to")):
            out["adds"].setdefault(entry, []).append(asp.get("id"))
    return out


def _show(result: dict, human: bool) -> None:
    if not human:
        print(json.dumps(result, indent=1))
        return
    if not result.get("gated"):
        print("PLAN CHECK: not checked (%s)" % result.get("reason", ""))
        return
    print("PLAN CHECK: %s" % ("WOULD BLOCK" if result["would_block"] else "PASS"))
    for f in result["failures"]:
        print("  - %s: %s\n      remedy: %s" % (f["check"], f["message"], f["remedy"]))
    for note in result["notes"]:
        print("  note: %s" % note)
    if result.get("line"):
        print(result["line"])


def _run(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--children", action="store_true", help="check a decomposition: stdin is {parent, children}")
    ap.add_argument("--leans", action="store_true", help="list what the open projects lean on")
    ap.add_argument("--output", choices=("json", "human"), default="json")
    ap.add_argument("--world-dir", default=None, help="this world's directory (the wrapper passes it)")
    args = ap.parse_args(argv)
    world = Path(args.world_dir) if args.world_dir else WORLD_DIR

    if args.leans:
        out = leans(world, _now())
        if args.output == "json":
            print(json.dumps(out, indent=1))
        else:
            print("Open projects with a plan: %d" % out["projects_with_a_plan"])
            for line, who in sorted(out["lines"].items()):
                print("  %s is leaned on by %s%s" % (line, ", ".join(map(str, who)),
                                                     " (in trouble: %s)" % out["in_trouble"][line] if line in out["in_trouble"] else ""))
            for line, who in sorted(out["adds"].items()):
                print("  %s is added to by %s" % (line, ", ".join(map(str, who))))
            for row in out["unlisted"]:
                print("  not on the list: %s (%s)" % (row["says"], row["aspiration"]))
        return 0

    raw = sys.stdin.read()
    try:
        doc = json.loads(raw) if raw.strip() else None
    except json.JSONDecodeError as exc:
        print("%s stdin is not JSON: %s" % (TAG, exc), file=sys.stderr)
        return 2
    if not isinstance(doc, dict):
        print("%s expected one JSON object on stdin" % TAG, file=sys.stderr)
        return 2
    if args.children:
        if not isinstance(doc.get("parent"), dict) or not isinstance(doc.get("children"), list):
            print('%s --children expects {"parent": {...}, "children": [...]} on stdin' % TAG, file=sys.stderr)
            return 2
        result = evaluate_children(doc["parent"], doc["children"], carried_by=doc.get("carried_by"),
                                   withdrawn=doc.get("withdrawn"), config=_config())
    else:
        if not doc.get("title"):
            print("%s expected a JSON aspiration object with a title on stdin" % TAG, file=sys.stderr)
            return 2
        active, bad = risk_list(world, _now())
        result = evaluate(doc, active_lines=active, in_trouble=bad, config=_config())
    _show(result, args.output == "human")
    return WOULD_BLOCK if result["would_block"] else 0


def main(argv=None) -> int:
    try:
        rc = _run(argv)
    except Exception as exc:  # a crash must never look like a verdict
        print("%s unexpected %s: %s" % (TAG, type(exc).__name__, exc), file=sys.stderr)
        rc = 2
    if rc == 2:
        print("%s the check did NOT run. That is not a pass and not a block: fix the call and run it again." % TAG,
              file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
