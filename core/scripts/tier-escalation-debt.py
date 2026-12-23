#!/usr/bin/env python3
"""tier-escalation-debt.py: respond Step 4.5's tier-escalation knowledge debt, in one call.

When a chat answer needed the codebase (Tier 2) or the web (Tier 3), or no tier answered
(exhausted), the tree is missing that content, and Step 4.5 files a knowledge_debt
entry so the next encoding pass (autonomous Phase 4.5, assistant /encode-session Lane
1.6) resolves it. The model classified the tier and named the topic; it then also
checked the mode, mapped tier to priority, hand-built the entry with the optional E12
coverage-gap suffix, ran wm-append.sh and wrote a diary line. This does the latter.

Usage:
  tier-escalation-debt.sh --tier tier-1|tier-2|tier-3|exhausted --topic "<one line>"
      --question "<the user's question>" [--node-key KEY] [--e12 '<json>']

  --node-key  only when the model judged a tree-find-node.sh match to cover the
              subject; otherwise node_key stays null and the consumer decides.
  --e12       Tier-1 retrieve.sh's meta.empty_with_populated_siblings object
              ({query_category, populated_token, populated_node_count,
              sample_node_keys}). When set, priority is HIGH whatever the tier, and
              the token and up to three sample keys go into the reason text, which
              stays the single source of truth (no structured duplicate).

Priority: tier-2 MEDIUM (re-greppable); tier-3 HIGH (web content is volatile);
exhausted HIGH (a real gap); E12 HIGH. tier-1 and reader mode file nothing.
An open (unresolved) entry with the same reason is not filed twice: a node_key=null
entry is never upserted by wm-append.

Prints {"filed", "skipped", "entry", "errors"}. Fail-open: exit 0 always; a write error
is reported and the diary line still says what happened.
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

PRIORITY = {"tier-2": "MEDIUM", "tier-3": "HIGH", "exhausted": "HIGH"}


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def e12_suffix(e12):
    if not isinstance(e12, dict) or not e12.get("populated_token"):
        return ""
    keys = [str(k) for k in (e12.get("sample_node_keys") or [])][:3]
    n = e12.get("populated_node_count")
    return (" [coverage-gap: token '%s' appears in %s nodes including %s — no dedicated node]"
            % (e12["populated_token"], n if n is not None else "several", ", ".join(keys)))


def build_entry(tier, topic, question, node_key=None, e12=None, today=None):
    suffix = e12_suffix(e12)
    return {
        "node_key": node_key or None,
        "reason": "%s-escalation: %s%s" % (tier, topic.strip(), suffix),
        "source_goal": "respond-step-4.5",
        "priority": "HIGH" if suffix else PRIORITY[tier],
        "created": (today or date.today()).isoformat(),
        "tier_used": tier,
        "question_excerpt": question.strip()[:80],
    }


def file_debt(tier, topic, question, node_key=None, e12=None, run=_run, today=None):
    res = {"filed": False, "skipped": None, "entry": None, "errors": []}
    if tier == "tier-1":
        res["skipped"] = "tier-1 sufficed"
        return res
    rc, out, _ = run("session-mode-get.sh")
    if rc == 0 and (out or "").strip() == "reader":
        res["skipped"] = "reader mode (no writes)"
        return res
    entry = build_entry(tier, topic, question, node_key, e12, today)
    res["entry"] = entry
    rc, out, err = run("wm-read.sh", "knowledge_debt", "--json")
    try:
        debt = json.loads(out or "[]") if rc == 0 else []
    except ValueError:
        debt = []
    if any(isinstance(d, dict) and not d.get("resolved") and d.get("reason") == entry["reason"]
           for d in (debt if isinstance(debt, list) else [])):
        res["skipped"] = "already open"
    else:
        rc, out, err = run("wm-append.sh", "knowledge_debt", stdin=json.dumps(entry))
        if rc == 0:
            res["filed"] = True
        else:
            res["errors"].append("wm-append failed, rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    note = {"entry_type": "observation",
            "content": "Step 4.5 tier-escalation debt: tier=%s topic=[%s] node_key=%s %s"
                       % (tier, topic.strip(), node_key or "null",
                          "filed" if res["filed"] else (res["skipped"] or "write failed"))}
    rc, out, err = run("execution-diary.sh", "append", stdin=json.dumps(note))
    if rc != 0:
        res["errors"].append("execution-diary.sh rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    return res


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tier", required=True, choices=("tier-1", "tier-2", "tier-3", "exhausted"))
    ap.add_argument("--topic", required=True)
    ap.add_argument("--question", default="")
    ap.add_argument("--node-key", default=None)
    ap.add_argument("--e12", default=None, help="meta.empty_with_populated_siblings as JSON")
    a = ap.parse_args(argv)
    e12 = None
    if a.e12:
        try:
            e12 = json.loads(a.e12)
        except ValueError:
            e12 = None  # fail-open: the debt still files, without the suffix
    print(json.dumps(file_debt(a.tier, a.topic, a.question, a.node_key, e12, run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
