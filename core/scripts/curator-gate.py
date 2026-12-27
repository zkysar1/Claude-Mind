#!/usr/bin/env python3
"""Score an insight through the curator quality gate and demote it on a fail (state-update Step c.5).

The model scores an insight 0-1 on coverage, specificity and actionability;
that is judgement and stays with it. The arithmetic after it was written out in
three places that disagreed on which goals count as investigations:
aspirations-state-update Step c.5, iteration-close-digest step 3 and
encoding-protocol-digest Section B. This is the one copy.

  weights    the investigation set when the goal title starts with Investigate,
             Research, Audit, Analyze, Diagnose, Trace or Review, or its
             category is analysis, diagnosis or research (the widest of the
             three copies, and the predicate state-update's investigation
             encoding obligation already uses); the standard set otherwise.
             Both sets and pass_threshold are read from
             core/config/memory-pipeline.yaml curator_gate, with the values the
             prose gave as defaults.
  verdict    pass when score >= pass_threshold.
  on reject  appends the insight to the overflow queue through
             overflow-queue-append.py (the store consolidation's Overflow Queue
             Management reads), unless --dry-run.

Prints {"verdict", "score", "threshold", "weight_set", "weights", "demoted",
"line"}; "line" is the "▸ CURATOR GATE: ..." line to log. Exit 0 pass, 1 reject
and demoted (or --dry-run), 3 reject but the demotion failed (do not write the
node; say so), 2 bad arguments.

Flags --coverage, --specificity and --actionability (0-1 floats) are registered in
a loop over DIMENSIONS, so no add_argument line names them literally; they are
spelled out here so a grep, and the staleness scanner's literal-flag lane, find them.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PIPELINE = SCRIPT_DIR.parent / "config" / "memory-pipeline.yaml"

INVESTIGATION_WORDS = ("Investigate", "Research", "Audit", "Analyze", "Diagnose", "Trace", "Review")
INVESTIGATION_CATEGORIES = frozenset({"analysis", "diagnosis", "research"})
DEFAULTS = {"pass_threshold": 0.45,
            "standard_weights": {"coverage": 0.40, "specificity": 0.35, "actionability": 0.25},
            "investigation_weights": {"coverage": 0.50, "specificity": 0.30, "actionability": 0.20}}
DIMENSIONS = ("coverage", "specificity", "actionability")


def load_config(path=PIPELINE):
    cfg = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    try:
        import yaml
        gate = (yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}).get("curator_gate") or {}
    except Exception:
        gate = {}
    if isinstance(gate.get("pass_threshold"), (int, float)):
        cfg["pass_threshold"] = float(gate["pass_threshold"])
    for key in ("standard_weights", "investigation_weights"):
        w = gate.get(key)
        if isinstance(w, dict) and all(isinstance(w.get(d), (int, float)) for d in DIMENSIONS):
            cfg[key] = {d: float(w[d]) for d in DIMENSIONS}
    return cfg


def is_investigation(title, category=None):
    head = str(title or "").lstrip()
    return head.startswith(INVESTIGATION_WORDS) or str(category or "").lower() in INVESTIGATION_CATEGORIES


def score(scores, title, category=None, cfg=None):
    cfg = cfg or load_config()
    for d in DIMENSIONS:
        v = scores.get(d)
        if not isinstance(v, (int, float)) or not 0 <= v <= 1:
            raise ValueError(f"--{d} must be a number from 0 to 1")
    weight_set = "investigation" if is_investigation(title, category) else "standard"
    weights = cfg[f"{weight_set}_weights"]
    total = round(sum(scores[d] * weights[d] for d in DIMENSIONS), 4)
    return {"verdict": "pass" if total >= cfg["pass_threshold"] else "reject", "score": total,
            "threshold": cfg["pass_threshold"], "weight_set": weight_set, "weights": weights}


def _append(payload):
    proc = subprocess.run([sys.executable, str(SCRIPT_DIR / "overflow-queue-append.py")],
                          input=json.dumps(payload), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    try:
        out = json.loads(proc.stdout or "")
    except ValueError:
        out = {"ok": False, "error": (proc.stderr or proc.stdout or "no output").strip()[:200]}
    return out if isinstance(out, dict) else {"ok": False, "error": "unexpected output"}


def gate(scores, title, node, insight, *, category=None, goal=None, dry_run=False, cfg=None, append=None):
    res = score(scores, title, category, cfg)
    res["demoted"] = None
    if res["verdict"] == "pass":
        res["line"] = f"▸ CURATOR GATE: PASSED (score {res['score']:.2f})"
        return res
    res["line"] = (f"▸ CURATOR GATE: REJECTED (score {res['score']:.2f} < {res['threshold']}) "
                   "— demoted to overflow queue")
    if dry_run:
        return res
    if not str(insight or "").strip() or not node:
        raise ValueError("a reject needs the insight text and the target node to demote")
    payload = {"observation": insight, "target_node": node, "curator_score": res["score"],
               "reason": "below_threshold"}
    if goal:
        payload["source_goal"] = goal
    if category:
        payload["category"] = category
    res["demoted"] = (append or _append)(payload)
    if not res["demoted"].get("ok"):
        res["line"] = (f"▸ CURATOR GATE: REJECTED (score {res['score']:.2f} < {res['threshold']}) "
                       f"— demotion FAILED: {res['demoted'].get('error')}")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for d in DIMENSIONS:
        ap.add_argument(f"--{d}", type=float, required=True)
    ap.add_argument("--goal-title", required=True)
    ap.add_argument("--category")
    ap.add_argument("--node", required=True, help="the target node key")
    ins = ap.add_mutually_exclusive_group(required=True)
    ins.add_argument("--insight")
    ins.add_argument("--insight-file")
    ap.add_argument("--goal")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        insight = a.insight if a.insight is not None else Path(a.insight_file).read_text(encoding="utf-8")
        res = gate({d: getattr(a, d) for d in DIMENSIONS}, a.goal_title, a.node, insight,
                   category=a.category, goal=a.goal, dry_run=a.dry_run)
    except (OSError, ValueError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if res["verdict"] == "pass":
        return 0
    return 3 if res["demoted"] is not None and not res["demoted"].get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
