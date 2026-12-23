#!/usr/bin/env python3
"""The /verify-learning universal starter checks, read through the store scripts.

verification-checklist-domain-specific.md Section ZA and verify-learning Step
1.1 carried these as inline Python one-liners that opened world/aspirations.jsonl
directly. The store-write guard refuses an inline program that parses a governed
store (gates.yaml, g-115-15057), so four of them could no longer run as written;
they also read the local file, which under own-cloud can be a stale mirror.
This reads the same facts through aspirations-read.sh and aspirations-query.sh
and prints the same verdict lines.

  active-aspirations  PASS when the world queue holds an active aspiration
  self-md             the bound agent's self.md is non-empty and updated <= 90 days
  recent-completions  a world goal completed in the last --days (14); WARN if none
  stuck-claims        no world goal in-progress since a claim older than --days (7)
  overlay-rot         WARN when a loaded overlay checklist has no Check: or numbered
                      lines while the world has >= --min-goals (10) completed goals
  all                 every check above

The checks stay world-only, as they were. A failed or unreadable read prints
UNREADABLE and exits 2, never a silent zero. Otherwise exit 1 on a FAIL, 0 on
PASS, WARN or N/A. --json prints {"checks": [{"id", "verdict", "detail"}]}.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

OVERLAY_LINE = re.compile(r"^\s*Check:|^\s*\d+\.\s")


class Unreadable(Exception):
    pass


def _run(script, *args):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=600)
    return proc.returncode, proc.stdout, proc.stderr


def _json_list(run, script, *args):
    rc, out, err = run(script, *args)
    try:
        rows = json.loads(out or "") if rc == 0 else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        raise Unreadable("%s %s failed, rc=%s: %s" % (script, " ".join(args), rc, (err or out or "").strip()[:160]))
    return [r for r in rows if isinstance(r, dict)]


def _world_goals(run, status, full=True):
    args = ["--goal-status", status] + (["--full"] if full else [])
    return [g for g in _json_list(run, "aspirations-query.sh", *args) if g.get("source", "world") == "world"]


def _ts(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "")[:19])
    except ValueError:
        return None


def active_aspirations(run, **_):
    n = len(_json_list(run, "aspirations-read.sh", "--source", "world", "--active-compact"))
    if n >= 1:
        return "PASS", f"{n} active aspirations"
    return "FAIL", "no active aspirations — the loop has nothing to do"


def self_md(run=None, agent=None, now=None, **_):
    agent = agent if agent is not None else os.environ.get("MIND_AGENT")
    if not agent:
        return "N/A", "MIND_AGENT not set — skipping per-agent self.md check"
    from _paths import agent_dir
    p = agent_dir(agent) / "self.md"
    if not p.exists() or p.stat().st_size == 0:
        return "FAIL", f"{agent}/self.md missing or empty"
    age_d = ((now or time.time()) - p.stat().st_mtime) / 86400
    if age_d <= 90:
        return "PASS", f"{agent}/self.md present ({age_d:.0f}d since update)"
    return "WARN", f"{agent}/self.md {age_d:.0f}d stale (>90d) — agent identity may have drifted"


def recent_completions(run, days=14, now=None, **_):
    cutoff = (now or datetime.now()) - timedelta(days=days)
    recent = 0
    for g in _world_goals(run, "completed"):
        t = _ts(g.get("completed_at") or g.get("completed_date") or "")
        if t and t > cutoff:
            recent += 1
    if recent:
        return "PASS", f"{recent} goals completed in last {days}d"
    return "WARN", f"zero goals completed in last {days} days — agent may be dormant or stuck"


def stuck_claims(run, days=7, now=None, **_):
    cutoff = (now or datetime.now()) - timedelta(days=days)
    stuck = []
    for g in _world_goals(run, "in-progress"):
        t = _ts(g.get("claimed_at") or "")
        if t and t < cutoff:
            stuck.append(g.get("id") or g.get("goal_id"))
    if not stuck:
        return "PASS", f"no goals stuck in-progress >{days}d"
    return "WARN", f"{len(stuck)} goals stuck in-progress >{days}d: {stuck[:3]} — investigate stale claims"


def overlay_rot(run, min_goals=10, files=None, **_):
    total = len(_world_goals(run, "completed", full=False))
    if files is None:
        from _paths import WORLD_DIR
        files = [("core/config/verification-checklist-domain-specific.md",
                  PROJECT_ROOT / "core" / "config" / "verification-checklist-domain-specific.md"),
                 ("world/verification-checklist.md", Path(WORLD_DIR) / "verification-checklist.md")]
    warns = []
    for label, p in files:
        p = Path(p)
        if not p.exists() or total < min_goals:
            continue
        if not any(OVERLAY_LINE.match(line) for line in p.read_text(encoding="utf-8").splitlines()):
            warns.append(f"{label} loaded but 0 content lines (Check: or numbered-discovery) "
                         f"(deployment has {total} completed goals - likely rotted)")
    if warns:
        return "WARN", "; ".join(warns)
    return "PASS", f"all loaded overlay checklists contribute content lines (deployment has {total} completed goals)"


CHECKS = {"active-aspirations": active_aspirations, "self-md": self_md,
          "recent-completions": recent_completions, "stuck-claims": stuck_claims,
          "overlay-rot": overlay_rot}


def run_checks(names, run=None, **opts):
    run = run or _run
    results = []
    for name in names:
        try:
            verdict, detail = CHECKS[name](run=run, **opts.get(name, {}))
        except (Unreadable, OSError) as e:
            verdict, detail = "UNREADABLE", str(e)
        results.append({"id": name, "verdict": verdict, "detail": detail})
    return results


def exit_code(results):
    verdicts = {r["verdict"] for r in results}
    return 2 if "UNREADABLE" in verdicts else 1 if "FAIL" in verdicts else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("check", choices=sorted(CHECKS) + ["all"])
    ap.add_argument("--days", type=int, help="recent-completions (14) or stuck-claims (7) window")
    ap.add_argument("--min-goals", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    names = list(CHECKS) if a.check == "all" else [a.check]
    opts = {"overlay-rot": {"min_goals": a.min_goals}}
    if a.days is not None:
        opts["recent-completions"] = {"days": a.days}
        opts["stuck-claims"] = {"days": a.days}
    results = run_checks(names, **opts)
    if a.json:
        print(json.dumps({"checks": results, "world_only": True}, indent=2, ensure_ascii=False))
    else:
        for r in results:
            print(f"{r['verdict']}: {r['detail']}" + ("" if len(names) == 1 else f"  [{r['id']}]"))
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
