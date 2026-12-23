#!/usr/bin/env python3
"""goal-retrieval-manifest -- what the closing goal's own retrieval manifest says.

Two loop steps read the retrieval manifest by hand:

- aspirations-spark Phase 6.5 "Pattern-Outcome Recording" cat-ed
  agents/<agent>/session/retrieval-session.json, checked that it belongs to
  the goal being closed (guard-3968: the file is one per agent and is
  overwritten by whichever goal retrieved last) and pulled the
  `pattern_signature` ids out of `supplementary_detail`;
- aspirations-learning-gate Phase 9.5 tested that same path for existence and
  then read `utilization_pending` from it, with no goal check at all.

Both composed the AGENT-WIDE path. On a forked worker Body the retrieve
endpoint writes `sessions/<sid>/body-retrieval-session.json` (g-306-64), and
the agent-wide file holds the commons-retrieval hook's `{"commons_patterns":
...}`, with no goal_id. So on a worker the spark block always skipped, and the
learning gate took the file as proof that this goal's retrieval happened.
This script reads `_paths.retrieval_session_path(AGENT_DIR)`, the body-aware
path the other five consumers use (g-115-6653), and checks the goal.

Usage:
    goal-retrieval-manifest.py --goal-id GOAL_ID [--manifest PATH]

Output: one JSON line, {state, goal_id, manifest_goal_id, sig_ids,
utilization_pending, manifest}:
    absent      -- no manifest file: this goal recorded no retrieval
    unreadable  -- the file is not a JSON object
    other-goal  -- the manifest belongs to another goal or names none: treat it
                   as absent, never as this goal's (guard-3968)
    ok          -- the manifest is this goal's. sig_ids lists its pattern
                   signatures (manifest order, deduplicated; empty for the
                   no-retrieval stub, whose populations are empty) and
                   utilization_pending is the manifest's flag as a boolean.
sig_ids is [] and utilization_pending is null for every state but ok.
Always exit 0: every state is an answer.
"""

import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def default_manifest():
    from _paths import AGENT_DIR, retrieval_session_path
    return retrieval_session_path(AGENT_DIR)


def read_manifest(goal_id, manifest):
    out = {"state": None, "goal_id": goal_id, "manifest_goal_id": None,
           "sig_ids": [], "utilization_pending": None, "manifest": str(manifest)}
    p = Path(manifest)
    if not p.exists():
        out["state"] = "absent"
        return out
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        m = None
    if not isinstance(m, dict):
        out["state"] = "unreadable"
        return out
    out["manifest_goal_id"] = m.get("goal_id")
    if m.get("goal_id") != goal_id:
        out["state"] = "other-goal"
        return out
    ids = []
    for e in m.get("supplementary_detail") or []:
        if isinstance(e, dict) and e.get("type") == "pattern_signature" and e.get("id"):
            if e["id"] not in ids:
                ids.append(e["id"])
    out.update(state="ok", sig_ids=ids, utilization_pending=bool(m.get("utilization_pending")))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal-id", required=True, help="the goal being closed")
    ap.add_argument("--manifest", help="read this file instead of the resolved manifest")
    args = ap.parse_args(argv)
    manifest = Path(args.manifest) if args.manifest else default_manifest()
    print(json.dumps(read_manifest(args.goal_id, manifest)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
