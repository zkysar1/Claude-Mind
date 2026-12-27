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

After a scored run that is not --dry-run, one row goes to
agents/<agent>/curator-gate-features.jsonl: the three scores with the insight,
goal and node they were given to, and what the gate made of them (item 516,
training data for a later model; nothing reads it yet). A failed log is one
stderr line and changes no output, demotion or exit code.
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
# agents/<agent>/: one row per scored run, with the insight the scores were given to (item 516).
FEATURES_NAME = "curator-gate-features.jsonl"
INSIGHT_CHARS, TITLE_CHARS = 2000, 300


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


def feature_row(a, insight, res):
    """The row for one scored run: the model's three scores with what they were given to, and the gate's
    arithmetic. The insight and the goal title are checked whole and then capped; a field holding a
    key-shaped token or a 41-character hex run is withheld by name."""
    import hashlib
    from datetime import datetime
    import _judgment_log as jl
    from _paths import AGENT_DIR
    text = str(insight or "")
    demoted = res.get("demoted")
    row = jl.withhold({
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "agent": AGENT_DIR.name if AGENT_DIR else None,
        "goal_id": a.goal, "goal_title": a.goal_title, "category": a.category, "node": a.node,
        "insight_chars": len(text),
        "insight_sha": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],  # under the 41-hex rule
        "insight": text, **{d: getattr(a, d) for d in DIMENSIONS},
        "weight_set": res.get("weight_set"), "score": res.get("score"), "threshold": res.get("threshold"),
        "verdict": res.get("verdict"), "demoted_ok": None if demoted is None else bool(demoted.get("ok")),
    }, ("goal_title", "insight"))
    row["insight"] = jl.clip(row["insight"], INSIGHT_CHARS)
    row["goal_title"] = jl.clip(row["goal_title"], TITLE_CHARS)
    return row


def log_features(a, insight, res):
    """Append the run's row. Never raises: why nothing was logged, or None."""
    try:
        if str(SCRIPT_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPT_DIR))
        import _judgment_log as jl
        import body_manners
        if body_manners.body_present():
            return None  # a member's home: the rows never leave it, and the 30-day erase misses them
        from _paths import AGENT_DIR
        path, why = jl.store(AGENT_DIR, FEATURES_NAME)
        if path is None:
            return why
        row = feature_row(a, insight, res)
        return jl.append(path, [row], lambda r: (r.get("goal_id"), r.get("node"), r.get("insight_sha")))
    except Exception as exc:  # noqa: BLE001 - fail-open: the log never changes what the gate reports
        return "%s: %s" % (type(exc).__name__, str(exc)[:200])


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
    if not a.dry_run:
        # Item 516: the scores' training row. Fail-open: a failed log is one stderr line and changes no
        # output, demotion or exit code.
        problem = log_features(a, insight, res)
        if problem:
            print(f"[curator-gate] features NOT LOGGED ({problem}); the verdict above stands",
                  file=sys.stderr)
    if res["verdict"] == "pass":
        return 0
    return 3 if res["demoted"] is not None and not res["demoted"].get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
