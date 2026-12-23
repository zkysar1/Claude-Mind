#!/usr/bin/env python3
"""Strategy application consumer — closes the strategy→execution feedback loop.

Until this script existed, heuristics in meta/*-strategy.yaml were write-only:
the agent generated them during reflection/evolution but no execution code path
ever read them, so `times_applied` stayed at 0 forever (g-001-113 / g-001-117).

Wired in by execute-protocol-digest.md Intelligent Retrieval Step 4b:
given a goal (its id, or its category and keywords), returns applicable
heuristics and (with --increment) bumps their times_applied counter.
Parity twin of the daemon's mind_api/src/meta/strategy_apply.py; both take
their tokenizer and stopwords from _strategy_tokens.py.

Usage:
  strategy-apply.py --goal <id> [--source world|agent] \
                    [--phase selection|generation|any] [--increment]
  strategy-apply.py --goal-category <cat> --goal-keywords "kw1,kw2,..." \
                    [--phase selection|generation|any] [--increment] [--json]

  --goal reads the record from the source's aspirations.jsonl and tokenizes
  its title, description (first 500 chars) and category, stopwords dropped.
  Exit 1 with a reason on stderr when the record cannot be read.
  --phase selection also returns goal-selection-strategy.yaml custom_criteria.

  strategy-apply.py --all [--phase selection|generation|any]
      Every heuristic of the phase with its whole text, matched against nothing:
      aspirations-select Phase 2.05 judges them itself. A read: no counter
      moves, no file and no gate record is written.

  strategy-apply.py --migrate     # one-shot: backfill times_applied:0 on
                                  # all heuristics missing the field.

Output (stdout, JSON):
  {"matched":[{"id","description","file","phase","times_applied"}],"count":N,
   "keyword_tokens":[...]}  (+ "custom_criteria":[...] with --phase selection)
"""

import argparse
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import META_DIR, WORLD_DIR, AGENT_DIR
from _gate_log import log as _gate_log
from _fileops import locked_write_yaml
import _strategy_tokens
from _strategy_tokens import keyword_match, tokenize  # noqa: F401 — module API kept for callers/tests


# (filename, heuristics_field, phase_name)
STRATEGY_FILES = [
    ("goal-selection-strategy.yaml", "selection_heuristics", "selection"),
    ("aspiration-generation-strategy.yaml", "generation_heuristics", "generation"),
]


def _normalize_heuristics(raw):
    """Coerce a heuristics field to a list of dicts.

    A malformed strategy file can serialize an empty list as the string "[]"
    (g-001-65): YAML then loads `generation_heuristics: '[]'` as the str "[]",
    and `for h in heuristics` iterates it character-by-character ('[' , ']') --
    bare strings that crash keyword_match's `.get()` with AttributeError. The
    increment is fail-open at the call site, so the strategy->execution feedback
    loop (times_applied) silently breaks whenever this fires. Coerce a non-list
    to [] and drop any non-dict entries so the loop degrades gracefully.
    """
    if not isinstance(raw, list):
        return []
    return [h for h in raw if isinstance(h, dict)]


def load(file_tuple):
    path = META_DIR / file_tuple[0]
    if not path.exists():
        return path, None, []
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    heuristics = _normalize_heuristics(data.get(file_tuple[1], []))
    return path, data, heuristics


def read_goal(goal_id, source):
    """The goal record from the source's live aspirations.jsonl, or (None, reason)."""
    base = AGENT_DIR if source == "agent" else WORLD_DIR
    if base is None:
        return None, f"{source} directory unresolved"
    path = Path(base) / "aspirations.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        return None, f"cannot read {path}: {e}"
    rows = []
    for line in lines:
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    goal = _strategy_tokens.find_goal(rows, goal_id)
    if goal is None:
        return None, f"goal {goal_id} not found in {source} aspirations"
    return goal, None


def run_all(phase_filter):
    """Every heuristic of the phase, whole; reads only."""
    return [_strategy_tokens.heuristic_row(h, name, phase)
            for name, field, phase in STRATEGY_FILES
            if phase_filter in ("any", phase)
            for h in load((name, field, phase))[2]]


def run_match(phase_filter, keyword_tokens, increment):
    matched = []
    for file_tuple in STRATEGY_FILES:
        if phase_filter != "any" and phase_filter != file_tuple[2]:
            continue
        path, data, heuristics = load(file_tuple)
        if not heuristics:
            continue

        dirty = False
        for h in heuristics:
            if not keyword_match(h, keyword_tokens):
                continue
            if "times_applied" not in h:
                h["times_applied"] = 0
                dirty = True
            if increment:
                h["times_applied"] = int(h.get("times_applied", 0)) + 1
                dirty = True
            matched.append({
                "id": h.get("id"),
                "description": (h.get("description") or "")[:180],
                "file": file_tuple[0],
                "phase": file_tuple[2],
                "times_applied": h.get("times_applied", 0),
            })

        if dirty:
            data[file_tuple[1]] = heuristics
            locked_write_yaml(path, data)

    return matched


def run_migrate():
    migrated = 0
    for file_tuple in STRATEGY_FILES:
        path, data, heuristics = load(file_tuple)
        if not heuristics:
            continue
        dirty = False
        for h in heuristics:
            if "times_applied" not in h:
                h["times_applied"] = 0
                dirty = True
                migrated += 1
        if dirty:
            data[file_tuple[1]] = heuristics
            locked_write_yaml(path, data)
    return migrated


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--goal-category", default="")
    p.add_argument("--goal-keywords", default="",
                   help="Comma-separated tokens to match against heuristic descriptions.")
    p.add_argument("--goal", default="",
                   help="Goal id: tokenize this goal record instead of passing keywords.")
    p.add_argument("--source", default="world", choices=["world", "agent"],
                   help="Queue holding --goal (default: world).")
    p.add_argument("--phase", default="any", choices=["selection", "generation", "any"])
    p.add_argument("--increment", action="store_true",
                   help="Bump times_applied on each matched heuristic.")
    p.add_argument("--all", action="store_true",
                   help="Return every heuristic of the phase with its whole text; no matching, no write.")
    p.add_argument("--migrate", action="store_true",
                   help="Backfill times_applied:0 on all heuristics missing the field.")
    args = p.parse_args()

    if args.migrate:
        n = run_migrate()
        print(json.dumps({"migrated": n}))
        return

    if args.all:
        if args.goal or args.goal_keywords or args.goal_category or args.increment:
            p.error("--all takes only --phase: it matches nothing and counts nothing")
        rows = run_all(args.phase)
        out = {"matched": rows, "count": len(rows), "keyword_tokens": []}
        if args.phase == "selection":
            out["custom_criteria"] = _strategy_tokens.custom_criteria(load(STRATEGY_FILES[0])[1])
        print(json.dumps(out, indent=2))
        return

    goal = None
    if args.goal:
        goal, reason = read_goal(args.goal, args.source)
        if goal is None:
            print(json.dumps({"error": "goal_not_found", "message": reason}),
                  file=sys.stderr)
            sys.exit(1)
    keyword_tokens = _strategy_tokens.match_tokens(
        args.goal_keywords, args.goal_category, goal)

    matched = run_match(args.phase, keyword_tokens, args.increment)
    # gate_id MUST match core/config/gates.yaml id.
    # No block branch — strategy-apply suggests heuristics, never refuses.
    _gate_log("strategy-apply",
              "pass" if matched else "noop",
              caller="strategy-apply.py:main",
              trigger_matched=(matched[0].get("id") if matched else None),
              payload=",".join(keyword_tokens)[:200],
              extra={"match_count": len(matched), "phase": args.phase,
                     "category": (args.goal_category
                                  or (goal or {}).get("category") or None)})
    out = {"matched": matched, "count": len(matched), "keyword_tokens": keyword_tokens}
    if args.phase == "selection":
        # aspirations-select Phase 2.05 applies these too: one call, no whole-file read.
        out["custom_criteria"] = _strategy_tokens.custom_criteria(load(STRATEGY_FILES[0])[1])
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
