#!/usr/bin/env python3
"""outcome-ledger.py -- read-only view of the outcome ledger (world/knowledge/outcomes.yaml).

  status [--json]   per outcome: level against required_level, live (pending /
                    in-progress) goal counts in its proven_by and gates lanes,
                    ORPHANED (open, zero live proving goals), NO SUCCESSOR (open,
                    newest evidence below required_level, no live proving goal
                    filed since carries serves_outcome) and PREMATURE (gates lane
                    goals completed in the last 7 days while it is open)
  why <goal-id>     serves oc-X via asp-NNN (proving|gated) -> serves: <vision>
  validate          schema, unknown aspiration ids, depends_on cycles; exit 1 on
                    any error (warnings alone exit 0)

Queues read: the world queue and every agent queue (live files) for status and
why; validate also reads the archives, so a completed proving lane is a known
id. An absent ledger prints "inert" and exits 0. The ledger is parsed only by
_outcome_ledger (shared with goal-selector and the close gate).
Convention: core/config/conventions/outcome-ledger.md. Run via outcome-ledger.sh.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _outcome_ledger as _ol  # noqa: E402


def _refresh(path: Path) -> None:
    try:
        from storage_backend import get_backend
        get_backend().refresh(path)
    except Exception as exc:  # absent or unreachable: the local copy is read
        try:
            from storage_backend import note_swallowed_backend_error
            note_swallowed_backend_error("refresh", path, exc)
        except Exception:
            pass


def _read_records(path: Path) -> List[Dict[str, Any]]:
    _refresh(path)
    out: List[Dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        pass
    return out


def default_agent_dirs() -> List[Path]:
    from _paths import enumerate_agent_confs
    return [conf.parent for conf in enumerate_agent_confs()]


def load_queues(world_dir: Path, agent_dirs: List[Path],
                archives: bool = False) -> List[Tuple[str, List[Dict[str, Any]]]]:
    """[(label, aspirations)] for the world queue and each agent queue."""
    names = ["aspirations.jsonl"] + (["aspirations-archive.jsonl"] if archives else [])
    queues = []
    for label, base in [("world", Path(world_dir))] + [(d.name, Path(d)) for d in agent_dirs]:
        recs: List[Dict[str, Any]] = []
        for name in names:
            recs.extend(_read_records(base / name))
        queues.append((label, recs))
    return queues


def status_report(world_dir: Path, agent_dirs: List[Path],
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    path = _ol.ledger_path(world_dir)
    _refresh(path)
    led = _ol.load(path)
    report: Dict[str, Any] = {"ledger": str(path), "present": led["present"],
                              "error": led["error"], "outcomes": [],
                              "loaded": {"present": led["present"], "error": led["error"],
                                         "outcomes": led["outcomes"], "path": str(path)}}
    if not led["present"] or led["error"]:
        return report
    asps = [a for _label, recs in load_queues(world_dir, agent_dirs) for a in recs]
    report["outcomes"] = _ol.census(led["outcomes"], asps, now=now)
    return report


def why_lines(goal_id: str, world_dir: Path, agent_dirs: List[Path]) -> Tuple[int, List[str]]:
    path = _ol.ledger_path(world_dir)
    _refresh(path)
    led = _ol.load(path)
    if not led["present"]:
        return 0, [f"outcome ledger absent ({path}) -- inert: {goal_id} serves no recorded outcome"]
    if led["error"]:
        return 1, [f"outcome ledger unreadable: {led['error']}"]
    hits = []
    for label, recs in load_queues(world_dir, agent_dirs):
        for a in recs:
            for g in a.get("goals") or []:
                if isinstance(g, dict) and g.get("id") == goal_id:
                    hits.append((label, str(a.get("id"))))
    if not hits:
        return 1, [f"{goal_id}: not found in the world queue or any agent queue"]
    lines = []
    for label, asp_id in hits:
        prefix = f"[{label}] " if len(hits) > 1 else ""
        matched = False
        for o in led["outcomes"]:
            for lane, key in (("proving", "proven_by"), ("gated", "gates")):
                if asp_id in o[key]:
                    matched = True
                    lines.append(f"{prefix}serves {o['id']} via {asp_id} ({lane}) -> serves: "
                                 f"{o['serves'] or '(no serves stated)'}")
        if not matched:
            lines.append(f"{prefix}{goal_id} serves no outcome: {asp_id} is in no proven_by "
                         f"or gates lane")
    return 0, lines


def validate_report(world_dir: Path, agent_dirs: List[Path]) -> Dict[str, Any]:
    path = _ol.ledger_path(world_dir)
    _refresh(path)
    led = _ol.load(path)
    # Carry the loaded ledger so main()'s empty-ledger advisory sees the REAL outcomes
    # (: the validate branch used to pass a literal outcomes: [], so the
    # advisory fired for every present ledger). Same shape status_report's "loaded" uses.
    report: Dict[str, Any] = {"ledger": str(path), "present": led["present"],
                              "error": led["error"], "issues": [],
                              "loaded": {"present": led["present"], "error": led["error"],
                                         "outcomes": led["outcomes"], "path": str(path)}}
    if not led["present"]:
        return report
    known = {str(a.get("id")) for _label, recs in load_queues(world_dir, agent_dirs, archives=True)
             for a in recs if a.get("id")}
    report["issues"] = _ol.validate(led, known_asp_ids=known)
    return report


def _print_status(rep: Dict[str, Any]) -> int:
    if not rep["present"]:
        print(f"outcome ledger absent ({rep['ledger']}) -- inert: the selector criterion and "
              f"the close gate do nothing")
        return 0
    if rep["error"]:
        print(f"outcome ledger unreadable ({rep['ledger']}): {rep['error']}", file=sys.stderr)
        return 1
    # : a present ledger with zero outcomes is advisory, not silence.
    adv = _ol.empty_ledger_advisory(rep.get("loaded") or {"present": True})
    if adv:
        print(f"ADVISORY: {adv}")
    rows = rep["outcomes"]
    print(f"outcome ledger: {rep['ledger']} ({len(rows)} outcome(s), "
          f"{sum(1 for r in rows if r['open'])} open)")
    for r in rows:
        state = "OPEN" if r["open"] else "proven"
        print(f"{r['id']} {state}  level {r['level']} / required {r['required_level']}")
        for key, label in (("proven_by_live", "proven_by"), ("gates_live", "gates")):
            lanes = ", ".join(f"{a} live={n}" for a, n in r[key].items()) or "(none)"
            print(f"  {label}: {lanes}")
        if r["orphaned"]:
            print("  ORPHANED: no live goal in any proving lane")
        if r["no_successor"]:
            n = r["no_successor"]
            print(f"  NO SUCCESSOR: newest evidence {n['ref']} ({n['date']}) reads {n['level']}, "
                  f"below {r['required_level']}, and no live proving-lane goal filed since "
                  f"carries {_ol.LINK_FIELD}: {r['id']}")
        if r["premature"]:
            print(f"  PREMATURE: {len(r['premature'])} gates-lane goal(s) completed in the last "
                  f"7 days while open: {', '.join(r['premature'])}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="outcome-ledger.sh",
                                 description="Read-only view of world/knowledge/outcomes.yaml.")
    ap.add_argument("--world-dir", default=None, help="world dir (default: resolved WORLD_DIR)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status", help="levels, live lane goals, ORPHANED, NO SUCCESSOR, PREMATURE")
    st.add_argument("--json", action="store_true")
    wy = sub.add_parser("why", help="which outcome a goal serves")
    wy.add_argument("goal_id")
    sub.add_parser("validate", help="schema, unknown aspiration ids, depends_on cycles")
    args = ap.parse_args(argv)

    if args.world_dir:
        world_dir = Path(args.world_dir)
    else:
        from _paths import WORLD_DIR
        if WORLD_DIR is None:
            print("outcome-ledger: WORLD_DIR is not resolved", file=sys.stderr)
            return 2
        world_dir = Path(WORLD_DIR)
    agent_dirs = default_agent_dirs()

    if args.cmd == "status":
        rep = status_report(world_dir, agent_dirs)
        if args.json:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
            return 1 if rep["error"] else 0
        return _print_status(rep)
    if args.cmd == "why":
        rc, lines = why_lines(args.goal_id, world_dir, agent_dirs)
        for line in lines:
            print(line)
        return rc
    rep = validate_report(world_dir, agent_dirs)
    if not rep["present"]:
        print(f"outcome ledger absent ({rep['ledger']}) -- inert, nothing to validate")
        return 0
    # : a present ledger with zero outcomes is advisory, not silence.
    # : pass the LOADED ledger (real outcomes + load error), not a literal
    # outcomes: [] — the literal made the advisory fire for every present ledger.
    adv = _ol.empty_ledger_advisory(rep.get("loaded") or {"present": rep["present"]})
    if adv:
        print(f"ADVISORY: {adv}")
    errors = [i for i in rep["issues"] if i["severity"] == "error"]
    for i in rep["issues"]:
        print(f"{i['severity'].upper()} {i['outcome'] or '-'}: {i['message']}")
    print(f"validate: {len(errors)} error(s), {len(rep['issues']) - len(errors)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
