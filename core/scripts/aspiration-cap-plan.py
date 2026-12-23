#!/usr/bin/env python3
"""aspiration-cap-plan.py: plan (and with --apply, enforce) the max_active aspiration cap.

create-aspiration Step 5 ("Cap check") and aspirations-evolve Step 5 ("Aspiration cap
enforcement") each had the model count active aspirations against max_active and walk
the candidates by hand. The two copies had drifted: evolve had no recurring-goal guard
and no removal order. This script is the one rule both now call.

Rule, in order:
  over_by = active + incoming - max_active; nothing to do when over_by <= 0.
  Candidates, lowest priority first (LOW, MEDIUM, HIGH), then oldest (created_at, then
  the asp-NNN number). Never a candidate:
    - an aspiration holding a recurring goal (the data layer refuses to archive it);
    - asp-xw-* cross-world imports: an inbound queue, not portfolio entries
      (guard-2829). Each arrives as a single-goal aspiration with a null
      last_selected, exactly the never-started shape, so cap pressure would
      silently discard unprocessed work from a peer deployment.
  Action per candidate: "retire" when it has no completed goal AND last_selected is
  null (never started), else "complete". `last_selected`, never `last_worked`
  (g-115-3097: last_worked has no writers, so that test was always true).
  The first over_by candidates form the plan.

With --apply, each planned action runs (aspirations-retire.sh / aspirations-complete.sh
--source S <id>), then one aspirations-archive.sh --source S sweep. A refused action is
recorded and the next candidate is tried, until the count is within the cap or the
candidates run out.

Prints {"source", "max_active", "active", "incoming", "over_by", "plan", "excluded",
"applied", "failed", "still_over", "errors"}. Exit 0; exit 2 when max_active or the
active list cannot be read (the cap is never enforced on a guess).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

PRIORITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def read_max_active(path=None):
    import yaml
    p = path or (PROJECT_ROOT / "core" / "config" / "aspirations.yaml")
    with open(p, encoding="utf-8") as fh:
        v = (yaml.safe_load(fh) or {}).get("max_active")
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("max_active is not an integer in %s" % p)
    return v


def _num(asp_id):
    m = re.search(r"(\d+)$", asp_id or "")
    return int(m.group(1)) if m else 0


def plan(active, incoming, max_active):
    over_by = len(active) + incoming - max_active
    excluded, candidates = [], []
    for a in active:
        aid = a.get("id") or ""
        goals = a.get("goals") or []
        if any(isinstance(g, dict) and g.get("recurring") for g in goals):
            excluded.append({"asp_id": aid, "why": "holds a recurring goal"})
            continue
        if aid.startswith("asp-xw-"):
            excluded.append({"asp_id": aid, "why": "cross-world import (guard-2829)"})
            continue
        started = (any(isinstance(g, dict) and g.get("status") == "completed" for g in goals)
                   or a.get("last_selected") is not None)
        candidates.append({
            "asp_id": aid,
            "action": "complete" if started else "retire",
            "reason": ("had progress" if started else
                       "never started (no completed goal, last_selected null)"),
            "_key": (PRIORITY_RANK.get(str(a.get("priority") or "").upper(), 1),
                     str(a.get("created_at") or ""), _num(aid)),
        })
    candidates.sort(key=lambda c: c["_key"])
    for c in candidates:
        c.pop("_key")
    return max(over_by, 0), candidates, excluded


def enforce(source, incoming, max_active, active, run=_run, apply=False):
    over_by, candidates, excluded = plan(active, incoming, max_active)
    res = {"source": source, "max_active": max_active, "active": len(active),
           "incoming": incoming, "over_by": over_by, "plan": candidates[:over_by],
           "excluded": excluded, "applied": [], "failed": [], "still_over": over_by > 0,
           "errors": []}
    if not apply or over_by == 0:
        return res
    script = {"retire": "aspirations-retire.sh", "complete": "aspirations-complete.sh"}
    for c in candidates:
        if len(res["applied"]) >= over_by:
            break
        rc, out, err = run(script[c["action"]], "--source", source, c["asp_id"])
        if rc == 0:
            res["applied"].append(c)
        else:
            res["failed"].append(dict(c, detail=(err or out or "").strip()[:160]))
    res["plan"] = res["applied"] + res["failed"]
    if res["applied"]:
        rc, out, err = run("aspirations-archive.sh", "--source", source)
        if rc != 0:
            res["errors"].append("aspirations-archive.sh rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    res["still_over"] = len(res["applied"]) < over_by
    return res


def main(argv=None, run=_run, max_active_path=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--incoming", type=int, default=0,
                    help="aspirations about to be added (create-aspiration's accepted count)")
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    ap.add_argument("--apply", action="store_true", help="run the plan (default: plan only)")
    a = ap.parse_args(argv)
    try:
        max_active = read_max_active(max_active_path)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"errors": ["cannot read max_active: %s" % exc]}))
        return 2
    rc, out, err = run("aspirations-read.sh", "--source", a.source, "--active")
    try:
        active = json.loads(out or "")
    except ValueError:
        active = None
    if rc != 0 or not isinstance(active, list):
        print(json.dumps({"errors": ["aspirations-read.sh --active rc=%s: %s"
                                     % (rc, (err or out or "").strip()[:160])]}))
        return 2
    print(json.dumps(enforce(a.source, a.incoming, max_active,
                             [x for x in active if isinstance(x, dict)], run, a.apply)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
