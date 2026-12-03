#!/usr/bin/env python3
"""residual-work-gate.py — the residual-work gate's read-only twin for do_verify's pre-pass ().

The residual-work gate (gates/residual_work.py) refuses a completed close whose outcome_note names undone
work with no live carrier. It runs inside the status write, so do_verify only learned of a refusal AFTER the
domain suite (up to 25 min), and the refusing write files a carrier goal as it refuses (Layer D), which is
why it could not simply be called early: a pre-check that filed one would mint a twin on every attempt.
Measured: 1261 s paid on one close before the refusal, 1500 s twice on another, 13 m 45 s on the retry of a
third. This script is the early look. It files nothing and writes nothing.

IT IS THE SAME GATE, FED THE SAME DATA. It calls gates.residual_work.evaluate with the arguments the daemon's
update_goal gives it (aspirations_write.py, the in-lock completed branch; the CLI twin is
aspirations.py cmd_update_goal):
  * items       the queue the close writes (--source), parsed in FILE ORDER;
  * other_items the OTHER queue (world <-> the bound agent's), same order;
  * the goal    found the way the write finds it: the first copy that is not superseded, else the
                pointer (aspirations.find_goal_in_aspirations, g-353-65);
  * override    never: a close that passes --override-residual skips this check, because the write
                applies and audits that override.
evaluate looks a cited carrier up first-match across the two queues, so a carrier id with two stored rows
(a re-homed goal leaves a superseded stub) is judged here exactly as the status write judges it: the same
function, the same rows, the same order. When that lookup changes (g-353-167), this check changes with it.

WHICH NOTE. The note the status write will carry, which is not always the record's:
  1. --outcome-note-file, if given: it rides the status write and REPLACES the record's note, and the
     gate evaluates it (the daemon applies the companion note before the completed-only gates, g-358-36);
  2. else the record's outcome_note.
The close's summary is never judged: it lands after the status write. A --narrative-file becomes the note
only at the staging call, so iteration-close.sh produces it first and passes the staged file as (1).

READ-ONLY, AND WHAT THAT COSTS. It opens each queue file and parses it; it never takes a lock, refreshes a
mirror or files a goal. It parses the lines itself: _fileops.read_jsonl_with_recovery, which the daemon-side
readers use, can restore a history snapshot over a corrupt file, and a check must not do that. The local
copy is what it reads. Under own-cloud that is a read-through cache the status write refreshes before its own
gate, so a carrier that changed in the store since the last sync is judged there, never here.

A RECURRING GOAL passes untouched: its close is aspirations-complete-by, which does not consult this gate.

rc: 0 = pass / noop / fault (fail-open, guard-142).  3 = the write would refuse. Never 1: Python exits 1 on
any uncaught exception, so a refusal on 1 would be indistinguishable from a crash and the caller would
refuse every close whenever this gate cannot run (guard-5430). do_verify refuses only on 3.

--pre-pass (g-115-13103's contract): only a refusal prints (text on stderr, one JSON line on stdout) and is
logged; a pass or a noop prints and logs nothing. A fault says so on stderr in both modes: a silently
failing pre-check reads exactly like a clean one. Without the flag the script prints its verdict as one
JSON line whatever it is, which makes it the dry run guard-3738 asks for before a retry.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

# No fallbacks on these imports (guard-391): one that fails crashes the gate with rc 1, which do_verify
# reports as a fault and proceeds past.
from gates.residual_work import candidate_carrier_remedy, evaluate  # noqa: E402
from _paths import WORLD_DIR, agent_dir  # noqa: E402
from _gate_log import log as _gate_log  # noqa: E402

GATE_ID = "residual-work-gate"
REFUSED = 3


def read_queue(path):
    """The aspirations in a queue file, in FILE ORDER, or None when the file is absent. A malformed line is
    skipped. Never the recovery reader: it can write (see the module docstring)."""
    if path is None or not Path(path).is_file():
        return None
    rows = []
    with Path(path).open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def queue_paths(source: str, world_queue, agent_queue, agent_name: str):
    """(target, other) queue files for a close on --source. The other queue is the one that is not the
    target, selected by source as both write-time callers do (g-115-6254)."""
    world = Path(world_queue) if world_queue else (
        Path(WORLD_DIR) / "aspirations.jsonl" if WORLD_DIR else None)
    agent = Path(agent_queue) if agent_queue else (
        Path(agent_dir(agent_name)) / "aspirations.jsonl" if agent_name else None)
    return (agent, world) if source == "agent" else (world, agent)


def judged_note(goal: dict, outcome_note_file, note_source):
    """(note, where it came from): the incoming file when one rides the close, else the record's own."""
    if outcome_note_file:
        text = Path(outcome_note_file).read_text(encoding="utf-8", errors="replace")
        return text, note_source or (f"--outcome-note-file {outcome_note_file} "
                                     "(it replaces the record's note at the status write)")
    return str(goal.get("outcome_note") or ""), note_source or (
        "the record's outcome_note (no --outcome-note-file rides this close)")


def refusal_text(goal_id: str, result: dict, note_where: str, source: str) -> str:
    markers = ", ".join(result.get("matched_markers") or [])
    lines = [
        f"{GATE_ID}: REFUSED. {goal_id}: the status write would refuse this close, because the note it "
        f"will carry names undone work (markers: {markers}) with no live carrier cited. Nothing was "
        f"written, no carrier goal was filed, and the domain suite did not run.",
        f"  Note judged: {note_where}",
    ]
    clause = " ".join(str(result.get("residual_clause") or "").split())
    if clause:
        lines.append(f'  Clause: "{clause[:300]}"')
    cited = result.get("carrier_refs_found") or []
    if cited:
        lines.append("  Carriers cited: " + "; ".join(
            f"{c.get('goal_id')} ({c.get('status') or 'not found'}, {'live' if c.get('live') else 'not live'})"
            for c in cited))
    lines.append(
        '  To pass, change that note: cite a live carrier ("residual carried by g-NNN-NN"; file the goal '
        "first if none exists), or record an explicit owner decline. Then re-run this same close. Or "
        're-run it with --override-residual "<justification>" (audited to residual-work-overrides.jsonl).')
    remedy = candidate_carrier_remedy(result, source)
    if remedy:
        lines.append(f"  {remedy}")
    return "\n".join(lines)


def check(args) -> dict:
    """The verdict as a dict: decision (block / pass / noop), the evaluate result, the note's origin."""
    from aspirations import find_goal_in_aspirations
    agent_name = os.environ.get("MIND_AGENT", "")
    target_path, other_path = queue_paths(args.source, args.world_queue, args.agent_queue, agent_name)
    items = read_queue(target_path)
    if items is None:
        return {"decision": "noop", "reason": "the queue file is absent", "note_source": None}
    found = find_goal_in_aspirations(items, args.goal)
    if found is None:
        return {"decision": "noop", "reason": "goal not found in the queue", "note_source": None}
    _ai, gi, asp = found
    goal = asp["goals"][gi]
    if goal.get("recurring"):
        return {"decision": "noop", "reason": "recurring goal: its close does not consult this gate",
                "note_source": None}
    note, note_where = judged_note(goal, args.outcome_note_file, args.note_source)
    result = evaluate(goal_id=args.goal, outcome_note=note, override=None, items=items,
                      other_items=read_queue(other_path), world_dir=None, agent_name=agent_name,
                      goal_priority=goal.get("priority"), goal_category=goal.get("category"))
    return {"decision": "block" if result.get("would_block") else "pass", "result": result,
            "note_source": note_where}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    ap.add_argument("--outcome-note-file", default=None,
                    help="the note that rides the close and replaces the record's (judged instead of it)")
    ap.add_argument("--note-source", default=None,
                    help="what the refusal calls the judged note, when the caller knows where it came from")
    ap.add_argument("--pre-pass", action="store_true",
                    help="do_verify's check before the domain suite: only a refusal prints or logs")
    ap.add_argument("--world-queue", default=None, help="world queue file (tests)")
    ap.add_argument("--agent-queue", default=None, help="agent queue file (tests)")
    args = ap.parse_args(argv)
    try:
        verdict = check(args)
    except Exception as e:  # our own fault: never a refusal (guard-142), and never a silent one
        print(f"{GATE_ID}: {args.goal} NOT checked, fail-open: {e}", file=sys.stderr)
        return 0
    decision = verdict["decision"]
    result = verdict.get("result") or {}
    if args.pre_pass and decision != "block":
        return 0
    fields = {"gate": GATE_ID, "decision": decision, "goal_id": args.goal,
              "note_source": verdict.get("note_source"), "reason": verdict.get("reason"),
              "matched_markers": result.get("matched_markers"),
              "residual_clause": result.get("residual_clause"),
              "carrier_refs_found": result.get("carrier_refs_found"),
              "candidate_carriers": result.get("candidate_carriers"),
              "skipped_reason": result.get("skipped_reason")}
    if decision == "block":
        try:
            text = refusal_text(args.goal, result, verdict["note_source"], args.source)
        except Exception as e:  # guard-3803: a bug in the message must not cancel the refusal
            text = f"{GATE_ID}: REFUSED. {args.goal}: {result.get('matched_markers')} (message failed: {e})"
        print(text, file=sys.stderr)
        if args.pre_pass:  # a dry run is not a close attempt, so it is not a firing
            try:
                _gate_log(GATE_ID, "block", caller="iteration-close.sh do_verify --pre-pass",
                          trigger_matched=",".join(result.get("matched_markers") or []),
                          payload={"goal_id": args.goal})
            except Exception:
                pass
    # ASCII-escaped: a cp1252 stdout cannot encode every character a clause carries.
    print(json.dumps(fields, ensure_ascii=True))
    return REFUSED if decision == "block" else 0


if __name__ == "__main__":
    raise SystemExit(main())
