#!/usr/bin/env python3
"""Phase 4-post's outcome classification in one read-only call (execute SKILL, Phase 4-post).

Routine or deep gates the post-execution cognitive phases. The rule was written three
ways: the SKILL, the execute digest (the copy that runs after a compaction, which had
no knowledge-debt override at all) and goal-schemas.md. This is the one place:

  deep      the default. A one-off goal, a failed goal, a recurring goal whose result
            had findings, and a goal whose record cannot be read are always deep: bias
            toward full treatment on any uncertainty.
  routine   a recurring goal (goal-store-resolve.py's routine_label: an absent
            `recurring` key is a one-off) that succeeded with no actionable items and
            no new information (no --findings).
  override  a routine goal whose closes_knowledge_debt is non-empty becomes deep when
            any listed debt is cleared (gone from WM knowledge_debt, or marked
            resolved: true) or its tree node's last_updated is today (rb-245). Without
            it a debt-closing goal skips encoding. A debt or node that cannot be read
            counts as cleared, so the override never fails toward routine.

--findings is the model's judgement and stays the model's: the result produced
actionable items or new information. The Phase 4.1 guardrail override to deep runs
later, in Phase 4.1, and stays there. iteration-close.sh --phase verify still refuses
a routine close of a one-off goal (g-115-16497).

Prints one JSON object; exit 0. Exit 2 on bad arguments.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def _run(script: str, *args: str):
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)


_GSR = None


def _gsr():
    """goal-store-resolve.py: the clean single-goal read and routine_label, the verify
    gate's own, so this and the gate cannot disagree on recurring."""
    global _GSR
    if _GSR is None:
        spec = importlib.util.spec_from_file_location("goal_store_resolve",
                                                      SCRIPT_DIR / "goal-store-resolve.py")
        _GSR = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_GSR)
    return _GSR


def open_debts(run=None):
    """node_keys of unresolved knowledge_debt items, or None when the slot cannot be read."""
    run = run or _run
    try:
        proc = run("wm-read.sh", "knowledge_debt", "--json")
        if proc.returncode != 0:
            return None
        items = json.loads(proc.stdout) if proc.stdout.strip() else None
    except Exception:  # noqa: BLE001 - unreadable is reported, and counts as cleared
        return None
    if items is None:
        return set()
    if not isinstance(items, list):
        return None
    return {str(i.get("node_key")) for i in items
            if isinstance(i, dict) and i.get("node_key") and not i.get("resolved")}


def node_last_updated(key: str, run=None, world_dir=None):
    """The node file's front-matter last_updated (ISO date string), or None when unreadable."""
    run = run or _run
    try:
        proc = run("tree-read.sh", "--node", key)
        meta = json.loads(proc.stdout) if proc.returncode == 0 and proc.stdout.strip() else None
        rel = str(meta["file"])
        if world_dir is None:
            from _paths import WORLD_DIR
            world_dir = WORLD_DIR
        path = Path(rel) if Path(rel).is_absolute() else \
            Path(world_dir) / (rel[len("world/"):] if rel.startswith("world/") else rel)
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return None
    if not text.startswith("---"):
        return None
    for line in text.split("\n---", 1)[0].splitlines()[1:]:
        if line.startswith("last_updated:"):
            return line.split(":", 1)[1].strip().strip("'\"")[:10]
    return None


def classify(record, outcome: str, findings: bool, debts=None, node_date=None,
             today: str | None = None) -> dict:
    today = today or date.today().isoformat()
    label = _gsr().routine_label(record)
    goal_id = record.get("id") if isinstance(record, dict) else None
    res = {"goal_id": goal_id, "label": label}
    if label != "recurring":
        return {**res, "outcome_class": "deep",
                "reason": "label_unknown" if label == "unknown" else "one-off"}
    if outcome != "succeeded":
        return {**res, "outcome_class": "deep", "reason": "failed"}
    if findings:
        return {**res, "outcome_class": "deep", "reason": "findings"}
    closes = [str(k) for k in (record.get("closes_knowledge_debt") or []) if k]
    if not closes:
        return {**res, "outcome_class": "routine", "reason": "recurring_no_findings"}
    open_now = debts() if callable(debts) else debts
    cleared, touched, unread = [], [], []
    for key in closes:
        if open_now is None:
            unread.append(key)
        elif key not in open_now:
            cleared.append(key)
        when = node_date(key) if callable(node_date) else None
        if when is None:
            unread.append(key)
        elif when == today:
            touched.append(key)
    debt = {"closes": closes, "cleared": cleared, "touched_today": touched,
            "unreadable": sorted(set(unread))}
    if cleared or touched or unread:
        return {**res, "outcome_class": "deep", "reason": "debt_override", "debt": debt}
    return {**res, "outcome_class": "routine", "reason": "recurring_no_findings", "debt": debt}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", required=True, choices=["world", "agent"])
    ap.add_argument("--outcome", required=True, choices=["succeeded", "failed"])
    ap.add_argument("--findings", action="store_true",
                    help="the result produced actionable items or new information")
    ap.add_argument("--goal-json", help="read the goal record from this file (test seam)")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if args.goal_json:
        try:
            record = json.loads(Path(args.goal_json).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            record = None
    else:
        try:
            record = _gsr()._clean_record(args.goal, args.source)
        except Exception:  # noqa: BLE001 - an unread record classifies deep
            record = None
    res = classify(record, args.outcome, args.findings, debts=open_debts,
                   node_date=node_last_updated)
    res["goal_id"] = res["goal_id"] or args.goal
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
