#!/usr/bin/env python3
"""tool-result-surprise — the mechanical half of /respond Sub-step 7.5e.

When a tool result this turn contradicted what the knowledge tree says, 7.5e
records it in two places: a knowledge_debt entry (for /encode-session Lane 1.6
or autonomous Phase 4.5) and a sensory_buffer encoding observation (for the
consolidation replay queue), then writes one diary line. The skill had the
model score each finding from a fixed table, drop the ones below the noise
floor, and build both JSON payloads field by field. This command does that.
Noticing the contradiction, naming its kind, and the dedup against Steps
7.5a-d and 6.5 stay with the model.

INPUT: the findings as a JSON list on stdin, each
  {kind, topic, observed, tree_said, node_key (or null), observation}
where kind is one of: port_url, schema, missing_field, silent_empty, other.

Surprise table (the same ruler as Phase 4.5 E7): port_url 8, schema 7,
missing_field 6, silent_empty 5, other 5. Below 6 is skipped. Priority is
HIGH at 7 and above, MEDIUM otherwise. An unknown kind is reported, never
guessed.

Fail-open, as the skill says: an append that fails is noted in the output and
the diary line, and never blocks the response. Exit 0 always (2 on usage).
--dry-run writes nothing.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

SOURCE = "respond-step-7.5e"
SURPRISE = {"port_url": 8, "schema": 7, "missing_field": 6, "silent_empty": 5, "other": 5}
FLOOR = 6


def _run(script, *args, stdin=None):
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def payloads(f, surprise, today):
    debt = {"node_key": f.get("node_key") or None,
            "reason": "tool-result-surprise: %s — observed %s, tree said %s"
                      % (f.get("topic"), f.get("observed"), f.get("tree_said")),
            "source_goal": SOURCE,
            "priority": "HIGH" if surprise >= 7 else "MEDIUM",
            "created": today}
    obs = {"source_goal": SOURCE,
           "observation": f.get("observation") or debt["reason"],
           "encoding_score": 0.0,
           "scores": {"novelty": 0.6, "outcome_impact": 0.5, "surprise": surprise / 10.0,
                      "goal_relevance": 0.5, "repetition_strength": 0.1},
           "target_article": f.get("node_key") or None,
           "replay_priority": "high_surprise"}
    return debt, obs


def record(findings, run=None, today=None, dry=False):
    run = run or _run
    today = (today or date.today()).isoformat()
    kept, skipped, unknown, errors = [], [], [], []
    for f in findings:
        kind = f.get("kind") if isinstance(f, dict) else None
        if kind not in SURPRISE:
            unknown.append(f)
            continue
        s = SURPRISE[kind]
        if s < FLOOR:
            skipped.append({"topic": f.get("topic"), "kind": kind, "surprise": s})
            continue
        debt, obs = payloads(f, s, today)
        kept.append({"topic": f.get("topic"), "surprise": s, "knowledge_debt": debt, "sensory_buffer": obs})
        if dry:
            continue
        for slot, body in (("knowledge_debt", debt), ("sensory_buffer", obs)):
            rc, out, err = run("wm-append.sh", slot, stdin=json.dumps(body))
            if rc != 0:
                errors.append("%s for %s: exit %s" % (slot, f.get("topic"), rc))
    result = {"written": len(kept), "kept": kept, "skipped_below_floor": skipped,
              "unrecognized_kind": unknown, "errors": errors}
    if kept and not dry:
        content = "Step 7.5e tool-result-surprise: %d findings dual-written" % len(kept)
        if errors:
            content += " (%d append errors: %s)" % (len(errors), "; ".join(errors))
        rc, _, _ = run("execution-diary.sh", "append",
                       stdin=json.dumps({"entry_type": "observation", "content": content}))
        if rc != 0:
            errors.append("execution-diary.sh: exit %s" % rc)
    return result


def main(argv=None, run=None):
    ap = argparse.ArgumentParser(
        prog="tool-result-surprise.sh",
        description="Score tool-result contradictions (JSON list on stdin), drop those below surprise 6, "
                    "append knowledge_debt and sensory_buffer entries, and write the diary line. Fail-open.")
    ap.add_argument("--dry-run", action="store_true", help="write nothing")
    args = ap.parse_args(argv)
    try:
        findings = json.loads(sys.stdin.read() or "[]")
    except ValueError as e:
        print("tool-result-surprise: stdin is not JSON: %s" % e, file=sys.stderr)
        return 2
    if not isinstance(findings, list):
        print("tool-result-surprise: stdin must be a JSON list of findings", file=sys.stderr)
        return 2
    try:
        result = record(findings, run=run, dry=args.dry_run)
    except Exception as e:  # noqa: BLE001  # fail-open: never blocks the response
        result = {"written": 0, "errors": ["tool-result-surprise: %s" % e]}
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
