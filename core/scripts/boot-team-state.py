#!/usr/bin/env python3
"""boot-team-state.py: boot Step 1.7 (team state + pending handoffs) in one call.

Boot Step 1.7 had the model parse team-state, format three summary lines, append
itself to strategic_focus.acknowledged_by when missing, initialise team state on a
first boot, and run a 16-line inline Python renderer over
`status.sh --field handoffs_inbound` guarded by a PIPESTATUS check. None of it needs
judgement. This prints the same lines.

Handoffs: when status.sh fails, stdout is empty and a naive parse reads that as zero
(g-318-80). Here a failed or unparseable read prints the WARN line and reports
handoffs_known=false: the count is UNKNOWN this boot, never zero. The single scan stays
in status.py collect_handoffs_inbound(); this only renders it.

Usage: boot-team-state.sh [--json]
Default output is the text block the step printed; --json prints
{"team_state", "acknowledged", "initialised", "handoffs_known", "handoffs", "lines", "errors"}.
Exit 0 always (situational awareness; a failure is reported in the output).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def _completion_label(r):
    """Name a recent-completions row: title when it has one, its key_finding when
    it does not (g-374-18098). The daemon writer (iteration-close.sh
    _append_recent_completion) carries goal_id/completed_by/completed_at/
    key_finding and NO title — measured 50/50 rows title-less on 2026-12-25 —
    so a title-only label printed "None" for every row. Whitespace collapsed
    like partner-snapshot.py's reader, not truncated: the line is the boot's
    own situational awareness, and a clipped finding hides what the row says.
    """
    label = r.get("title") or r.get("key_finding") or ""
    label = " ".join(str(label).split())
    return label or (r.get("goal_id") or "(unknown)")


def team_state_lines(ts):
    focus = ts.get("strategic_focus") or {}
    recent = [r for r in (ts.get("recent_completions") or []) if isinstance(r, dict)][-3:]
    blockers = ts.get("active_blockers") or []
    rec = "; ".join("%s: %s (%s)" % (r.get("goal_id"), _completion_label(r), r.get("completed_by"))
                    for r in recent) or "none"
    return ["### Team State",
            "**Strategic Focus**: %s (%s)" % (focus.get("primary"), focus.get("set_by")),
            "**Recent**: %s" % rec,
            "**Blockers**: %d active" % len(blockers)]


def handoff_lines(h):
    count = h.get("count") or 0
    if not count:
        return []
    ids = ", ".join(h.get("ids") or [])
    more = " (+%d more)" % (count - 5) if count > 5 else ""
    oldest = h.get("oldest_age_hours") or 0
    out = ["▸ %d pending handoff(s) for you: %s%s (oldest: %.0fh)" % (count, ids, more, oldest)]
    out += ["    %s: %s" % (p.get("id"), p.get("title")) for p in (h.get("top") or []) if isinstance(p, dict)]
    return out


def boot_team_state(agent, run=_run):
    res = {"team_state": False, "acknowledged": False, "initialised": False,
           "handoffs_known": False, "handoffs": None, "lines": [], "errors": []}
    rc, out, err = run("team-state-read.sh", "--json")
    ts = None
    if rc == 0 and (out or "").strip():
        try:
            ts = json.loads(out)
        except ValueError:
            res["errors"].append("team-state-read.sh: not JSON")
    elif rc != 0:
        res["errors"].append("team-state-read.sh rc=%s: %s" % (rc, (err or "").strip()[:160]))
    if isinstance(ts, dict) and ts:
        res["team_state"] = True
        res["lines"] += team_state_lines(ts)
        acked = (ts.get("strategic_focus") or {}).get("acknowledged_by") or []
        if agent and agent not in acked:
            rc, o, e = run("team-state-update.sh", "--field", "strategic_focus.acknowledged_by",
                           "--operation", "append", "--value", json.dumps(agent))
            if rc == 0:
                res["acknowledged"] = True
            else:
                res["errors"].append("team-state-update.sh rc=%s: %s" % (rc, (e or o or "").strip()[:160]))
    elif rc == 0 and not res["errors"]:
        res["lines"].append("Team state: not initialized")
        rc, o, e = run("team-state-init.sh")
        if rc == 0:
            res["initialised"] = True
        else:
            res["errors"].append("team-state-init.sh rc=%s: %s" % (rc, (e or o or "").strip()[:160]))
    rc, out, err = run("status.sh", "--field", "handoffs_inbound")
    h = None
    if rc == 0 and (out or "").strip():
        try:
            h = json.loads(out)
        except ValueError:
            h = None
    if isinstance(h, dict):
        res.update(handoffs_known=True, handoffs=h)
        res["lines"] += handoff_lines(h)
    else:
        res["lines"].append("▸ WARN: status.sh --field handoffs_inbound failed (rc=%s) — inbound-handoff "
                            "count is UNKNOWN this boot, not zero." % rc)
    return res


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    agent = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    res = boot_team_state(agent, run)
    if a.json:
        print(json.dumps(res))
    else:
        print("\n".join(res["lines"] + ["▸ ERROR: %s" % e for e in res["errors"]]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
