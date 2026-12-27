#!/usr/bin/env python3
"""Pick the buffered observation the learning gate forces into the tree, and its node.

aspirations-learning-gate has two anti-drift catches that end in one forced
tree write: the hardened escape hatch (Phase 9.5, a deep goal that updated no
tree node) and the encoding-drift detector (Phase 9.7 Q5, three or more goals
without a tree update). Both had the model read the whole sensory_buffer (and,
for drift, the whole encoding_queue), filter by encoding_score >= 0.40, take
the top item, then resolve its node: target_article as a node key or a node
file, else the category's registered node via category-resolve.sh. This script
does that selection. Compressing the observation into the node's Key Insights
and the Edit stay with the model.

  gate  --goal ID --category CAT     Phase 9.5 escape hatch
        verdict "deferred"   the newest encoding_queue item is this goal's
                             coordination-deferred encoding: PASS, no write
                "force"      related items exist (same source_goal or category):
                             write `top` into `node`
                "none"       no related item; the model applies the hatch's
                             structural PASS / knowledge-debt branch as before
  drift [--dry-run]                  Phase 9.7 Q5 (call it only when drift fired)
        verdict "force"      write `top` into `node`
                "debt_logged" nothing scored >= 0.40: a HIGH knowledge_debt
                             entry (reason encoding_drift_checkpoint) is appended,
                             as the skill did by hand; "debt_error" if that failed

With verdict "force", `node` is {"key", "file"} or null; null comes with
`node_reason` and means skip the Edit (category-registry.md "The node a step
works on"). The node is never guessed from similar text. `count` is how many
items cleared the bar. Prints one JSON object; always exits 0. An unreadable
slot is reported as "error" with nothing written.

  gap --goal ID                      reflect-on-outcome execution signal 4
        Reads only sensory_buffer and prints one line, never JSON:
        "gap: found (...)"    a verification_gap row (type or key) names
                              ID in source_goal / goal_id / goal
        "gap: judge (...)"    none names ID, but rows that name no goal (or
                              mention verification_gap only in their text)
                              do; they are quoted for the model to judge
        "gap: none (...)"     no such row in a buffer that was read
        "gap: unknown (why)"  the buffer could not be read or parsed; never
                              "none". Writes nothing; exits 0.
"""

import argparse
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

ENCODE_FLOOR = 0.40
TOP_FIELDS = ("observation", "encoding_score", "category", "source_goal", "target_article")
GAP_GOAL_KEYS = ("source_goal", "goal_id", "goal")
GAP_TEXT_KEYS = ("observation", "verification_gap", "summary", "content", "detail")


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


class Unreadable(Exception):
    pass


def read_list(run, slot, keep_all=False):
    """keep_all (gap): keep rows that are not objects, and an empty print is Unreadable, not []."""
    rc, so, se = run(_bash("core/scripts/wm-read.sh", slot, "--json"))
    if rc != 0:
        raise Unreadable("%s: %s" % (slot, (se or so).strip()[-200:] or "rc %d" % rc))
    if keep_all and not so.strip():
        raise Unreadable("%s: wm-read.sh printed nothing" % slot)
    try:
        val = json.loads(so.strip() or "null")
    except ValueError as exc:
        raise Unreadable("%s: not JSON (%s)" % (slot, exc))
    if val is None:
        return []
    if not isinstance(val, list):
        raise Unreadable("%s holds a %s, not a list" % (slot, type(val).__name__))
    return list(val) if keep_all else [x for x in val if isinstance(x, dict)]


def score(item):
    try:
        return float(item.get("encoding_score") or 0)
    except (TypeError, ValueError):
        return 0.0


def top_of(items):
    """Highest encoding_score; the earliest wins a tie, as max() did."""
    best = None
    for it in items:
        if best is None or score(it) > score(best):
            best = it
    return best


def resolve_node(run, target, category):
    """({"key", "file"} or None, reason or None)."""
    target = str(target or "").strip()
    if target:
        if target.endswith(".md") or "/" in target:
            return {"key": Path(target).stem, "file": target}, None
        rc, so, _ = run(_bash("core/scripts/tree-read.sh", "--node", target))
        if rc == 0:
            try:
                node = json.loads(so)
            except ValueError:
                node = {}
            if isinstance(node, dict) and node.get("file"):
                return {"key": target, "file": node["file"]}, None
    if not category:
        return None, "the item names no node and carries no category"
    rc, so, se = run(_bash("core/scripts/category-resolve.sh", "--label", str(category)))
    try:
        found = json.loads((so or "").strip().splitlines()[0]) if rc == 0 else {}
    except (ValueError, IndexError):
        found = {}
    if found.get("answer") == "node" and found.get("file"):
        return {"key": found.get("tree_node"), "file": found["file"]}, None
    reason = found.get("reason") or (se or so or "category-resolve rc %d" % rc).strip()[-200:]
    return None, "no node for category %s: %s" % (category, reason or found.get("answer"))


def force_result(run, items, fallback_category):
    top = top_of(items)
    node, why = resolve_node(run, top.get("target_article"), top.get("category") or fallback_category)
    out = {"verdict": "force", "count": len(items),
           "top": {k: top.get(k) for k in TOP_FIELDS if top.get(k) is not None}, "node": node}
    if why:
        out["node_reason"] = why
    return out


def gate(goal, category, run=default_run):
    try:
        queue = read_list(run, "encoding_queue")
        last = queue[-1] if queue else None
        if last and last.get("source_goal") == goal and last.get("source_type") == "coordination_deferred":
            return {"verdict": "deferred"}
        buf = read_list(run, "sensory_buffer")
    except Unreadable as exc:
        return {"verdict": "error", "error": str(exc)}
    related = [it for it in buf if score(it) >= ENCODE_FLOOR
               and (it.get("source_goal") == goal or (category and it.get("category") == category))]
    if not related:
        return {"verdict": "none", "count": 0}
    out = force_result(run, related, category)
    if not out["node"]:                 # gate mode resolves on the goal's category
        node, why = resolve_node(run, None, category)
        if node:
            out["node"] = node
            out.pop("node_reason", None)
    return out


def drift(dry_run=False, run=default_run, today=None):
    try:
        items = read_list(run, "sensory_buffer") + read_list(run, "encoding_queue")
    except Unreadable as exc:
        return {"verdict": "error", "error": str(exc)}
    high = [it for it in items if score(it) >= ENCODE_FLOOR]
    if high:
        return force_result(run, high, None)
    entry = {"node_key": "general", "reason": "encoding_drift_checkpoint", "source_goal": "periodic-5-goal",
             "priority": "HIGH", "created": (today or date.today()).isoformat()}
    if dry_run:
        return {"verdict": "debt_logged", "count": 0, "would_append": entry}
    rc, so, se = run(_bash("core/scripts/wm-append.sh", "knowledge_debt"), json.dumps(entry))
    if rc != 0:
        return {"verdict": "debt_error", "count": 0, "error": (se or so).strip()[-200:] or "rc %d" % rc}
    return {"verdict": "debt_logged", "count": 0}


def _gap_text(row):
    if isinstance(row, dict):
        for k in GAP_TEXT_KEYS:
            if isinstance(row.get(k), str) and row[k].strip():
                return row[k].strip()
        return json.dumps(row, ensure_ascii=False, sort_keys=True)
    return str(row)


def gap(goal, run=default_run):
    """Signal 4's buffer test: does sensory_buffer hold a verification_gap entry for this goal? One line."""
    try:
        buf = read_list(run, "sensory_buffer", keep_all=True)
    except Unreadable as exc:
        return "gap: unknown (%s)" % exc
    mine, loose = [], []
    for row in buf:
        if not isinstance(row, dict):
            if "verification_gap" in str(row):
                loose.append(row)
            continue
        tagged = row.get("type") == "verification_gap" or "verification_gap" in row
        if not tagged and "verification_gap" not in json.dumps(row, ensure_ascii=False):
            continue
        named = [str(row[k]).strip() for k in GAP_GOAL_KEYS if row.get(k) not in (None, "")]
        if goal in named and tagged:
            mine.append(row)
        elif goal in named or not named:    # untagged (text mention) for this goal, or names no goal
            loose.append(row)
    if mine:
        return "gap: found (%d verification_gap row(s) for %s; first: %s)" % (
            len(mine), goal, _gap_text(mine[0])[:200])
    if loose:
        quoted = " | ".join(_gap_text(r)[:200] for r in loose[:5])
        more = "; %d more" % (len(loose) - 5) if len(loose) > 5 else ""
        return ("gap: judge (no tagged row names %s; %d row(s) name no goal or mention verification_gap"
                " only in text -- decide whether one is this goal's: %s%s)" % (goal, len(loose), quoted, more))
    return "gap: none (no verification_gap row for %s in %d buffer row(s))" % (goal, len(buf))


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gate")
    g.add_argument("--goal", required=True)
    g.add_argument("--category", default="")
    d = sub.add_parser("drift")
    d.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("gap")
    p.add_argument("--goal", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "gap":
        print(gap(args.goal, run))
        return 0
    out = gate(args.goal, args.category, run) if args.cmd == "gate" else drift(args.dry_run, run)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
