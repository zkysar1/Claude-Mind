#!/usr/bin/env python3
"""Execute Phase 4.28's skill set, taken from the skill gate's ledgers.

Phase 4.28 of `.claude/skills/aspirations-execute/SKILL.md` logs which skills a
goal used together. The model built that list from memory: the goal's `skill`
plus "any auxiliaries invoked during execution". The PreToolUse[Skill] hook
(`context-reads-skill-gate.sh`) already records every skill load with its
session and time, so this script reads those records instead.

THE WINDOW. From this goal's latest `phase_start` / `phase-4-execute` marker in
the execution diary (`<agent>/session/execution-diary.jsonl`, written by the
loop before the execute protocol loads) to now. The latest, because a recurring
goal keeps its id across iterations. No marker means no window: nothing is
logged and `reason` says so.

THE ROWS, for this session (`$MIND_SID`) only:
  <agent>/skill-invocations.jsonl            a skill's first load (the gate,
                                             and user-typed slash commands)
  <agent>/sessions/<sid>/skill-refusals.jsonl  a refused reload: the skill was
                                             already in context and asked for
                                             again, as when a later goal of the
                                             same session reuses it
skill-reloads.jsonl is not read: the gate writes it only for the loop skills,
which are dropped below.

THE SET. Names lose a leading "/" and any params. Dropped: the loop's own
skills (aspirations, aspirations-*, worker-loop, character-loop, v2-run: the gate's
orchestrator list, loaded every iteration) and respond (routes each user turn,
not goal work). Then the goal's own skill is added, as the phase did. With two
or more names, `skill-relations.sh co-invoke --goal <id> --skills <sorted,list>`
runs. The daemon keeps the 2+ rule too.

The known gap: a skill whose text is still in context and is followed with no
new Skill call leaves no row, so it is not counted.

Prints one JSON object (goal, since, sid, skills, logged, reason, and the
co-invoke rc or error when it ran). Exits 0, or 2 on a usage error: the phase is
fail-open, and an unreadable ledger is reported in `unreadable`, never raised.

Usage:
  skill-coinvoke-goal.sh --goal <id> --skill "<goal.skill>" [--dry-run]
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

DROPPED = {"aspirations", "worker-loop", "character-loop", "v2-run", "respond"}
EXECUTE_PHASE = "phase-4-execute"


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _bash(script, *args):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv[0]
    return bash_cmd("core/scripts/" + script, *args)


def canonical(name):
    """`/research-topic --depth deep` -> `research-topic`; '' for nothing."""
    parts = str(name or "").strip().lstrip("/").split()
    return parts[0] if parts else ""


def dropped(name):
    return name in DROPPED or name.startswith("aspirations-")


def _ts(value):
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _rows(path, needle, unreadable):
    """JSON rows of a JSONL file whose line holds `needle`; [] when absent."""
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        unreadable.append("%s: %s" % (path.name, e))
        return []
    out = []
    for line in text.splitlines():
        if needle not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def phase_start(agent_dir, goal, unreadable):
    """The goal's latest phase-4-execute start in the diary, or None."""
    latest = None
    for row in _rows(agent_dir / "session" / "execution-diary.jsonl", goal, unreadable):
        if (row.get("entry_type") == "phase_start" and row.get("phase") == EXECUTE_PHASE
                and row.get("goal_id") == goal):
            ts = _ts(row.get("timestamp"))
            if ts is not None and (latest is None or ts > latest):
                latest = ts
    return latest


def used_skills(agent_dir, sid, since, unreadable):
    rows = _rows(agent_dir / "skill-invocations.jsonl", sid, unreadable)
    rows += _rows(agent_dir / "sessions" / sid / "skill-refusals.jsonl", sid, unreadable)
    names = set()
    for row in rows:
        ts = _ts(row.get("ts"))
        if row.get("sid") != sid or ts is None or ts < since:
            continue
        name = canonical(row.get("skill"))
        if name and not dropped(name):
            names.add(name)
    return names


def build(goal, goal_skill, sid, agent_dir):
    out = {"goal": goal, "sid": sid, "since": None, "skills": [], "logged": False,
           "reason": "", "unreadable": []}
    own = canonical(goal_skill)
    if agent_dir is None:
        out["skills"] = [own] if own else []
        out["reason"] = "no agent dir (MIND_AGENT unset)"
        return out
    since = phase_start(agent_dir, goal, out["unreadable"])
    if since is None:
        out["skills"] = [own] if own else []
        out["reason"] = "no %s start for %s in the execution diary" % (EXECUTE_PHASE, goal)
        return out
    out["since"] = since.strftime("%Y-%m-%dT%H:%M:%S")
    names = used_skills(agent_dir, sid, since, out["unreadable"]) if sid else set()
    if own:
        names.add(own)
    out["skills"] = sorted(names)
    if not sid:
        out["reason"] = "no session id (MIND_SID unset): only the goal's own skill"
    elif len(out["skills"]) < 2:
        out["reason"] = "fewer than 2 skills"
    return out


def resolve_agent_dir():
    try:
        import _paths
        return _paths.AGENT_DIR
    except Exception:  # noqa: BLE001 -- fail-open: reported as no agent dir
        return None


def main(argv=None, run=default_run, agent_dir=None):
    ap = argparse.ArgumentParser(description="Execute Phase 4.28: co-invoke from the skill ledgers.")
    ap.add_argument("--goal", required=True)
    ap.add_argument("--skill", default="", help="the goal's skill field, as written")
    ap.add_argument("--sid", default=None, help="session id (default: $MIND_SID)")
    ap.add_argument("--dry-run", action="store_true", help="print the set, call nothing")
    args = ap.parse_args(argv)
    sid = (args.sid if args.sid is not None else os.environ.get("MIND_SID", "")).strip()
    if agent_dir is None:
        agent_dir = resolve_agent_dir()
    out = build(args.goal.strip(), args.skill, sid, Path(agent_dir) if agent_dir else None)
    if not out["reason"]:
        if args.dry_run:
            out["reason"] = "dry run"
        else:
            try:
                rc, so, se = run(_bash("skill-relations.sh", "co-invoke", "--goal", out["goal"],
                                       "--skills", ",".join(out["skills"])))
            except Exception as e:  # noqa: BLE001 -- fail-open, as the phase was
                rc, so, se = -1, "", str(e)
            out["co_invoke_rc"] = rc
            out["logged"] = rc == 0
            if rc != 0:
                tail = (se or so or "").strip().splitlines()
                out["reason"] = "co-invoke failed: %s" % (tail[-1] if tail else "rc=%s" % rc)
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
