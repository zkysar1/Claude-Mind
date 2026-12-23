#!/usr/bin/env python3
"""Precheck Phase 0.5a (pre-selection guardrail check) in one call, with the counts taken here.

The phase's diary note exists to tell a diligent 0.5a from a skipped one
(core/config/rationale/guardrail-hint-loop.md, "Why the count rides on the phase-end note").
But the skill captured the guardrail call as `matched=$(...)`, which shows the model
nothing, and run bare it prints every match (976 rules, about 2 MB on a served box), so the
note's `matched=` and `hints=` were numbers the model never saw. This takes them itself:

  1. execution-diary.sh phase-start phase-0.5a-guardrails
  2. guardrail-check.sh --context any --phase pre-selection --type both: the matched rules
     are COUNTED, never run (an action_hint is a regex-picked prose token, sometimes a script
     the rule itself forbids). Its counters move as before (times_active on both stores).
     No --limit, which would cut the printed list and undercount the hints.
  3. infra-health.sh streak-alert --no-sync-blockers: read-only; rc 1 = alerts. Escalation
     stays Phase 0.5b's.
  4. execution-diary.sh phase-end phase-0.5a-guardrails --note
     "0.5a matched=<N> hints=<H> hints_run=0 alerts=<A>"; a count it could not take is
     written `?` with the reason, never 0 (guard-1641).

Prints "▸ 0.5a: matched=N hints=H hints_run=0 alerts=A [components]" and one JSON line.
Exit 0 always (2 on bad arguments): the precheck must never abort here.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
PHASE = "phase-0.5a-guardrails"


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=300)


def _call(run, script, *args):
    try:
        p = run(script, *args)
        return p.returncode, p.stdout or "", (p.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001 - every step is fail-open
        return None, "", str(exc)[:200]


def guardrail_pass(run=None) -> dict:
    run = run or _run
    out: dict = {"hints_run": 0, "diary": {}}
    rc, _, _ = _call(run, "execution-diary.sh", "phase-start", PHASE)
    out["diary"]["start"] = rc == 0

    rc, so, se = _call(run, "guardrail-check.sh", "--context", "any", "--phase", "pre-selection",
                       "--type", "both")
    out["guardrail_rc"] = rc
    try:
        res = json.loads(so)
        out["matched_count"] = int(res["matched_count"])
        out["hinted"] = sum(1 for m in res.get("matched") or []
                            if isinstance(m, dict) and str(m.get("action_hint") or "").strip())
    except Exception:  # noqa: BLE001 - reported as unknown, never as zero
        out["matched_count"] = out["hinted"] = None
        out["guardrail_error"] = se[-200:] or f"rc={rc}, {len(so)} bytes unparseable"

    rc, so, se = _call(run, "infra-health.sh", "streak-alert", "--no-sync-blockers")
    out["streak_rc"] = rc
    try:
        res = json.loads(so)
        out["alerts"] = int(res.get("alert_count", 0))
        comps = res.get("components") or []
        out["alert_components"] = [c.get("component") if isinstance(c, dict) else str(c)
                                   for c in comps][:10]
    except Exception:  # noqa: BLE001
        out["alerts"], out["alert_components"] = None, []
        out["streak_error"] = se[-200:] or f"rc={rc}, unparseable"

    def show(v):
        return "?" if v is None else str(v)
    note = (f"0.5a matched={show(out['matched_count'])} hints={show(out['hinted'])} "
            f"hints_run=0 alerts={show(out['alerts'])}")
    if out["matched_count"] is None:
        note += f" (guardrail count unread: {out['guardrail_error'][:80]})"
    out["note"] = note
    rc, _, _ = _call(run, "execution-diary.sh", "phase-end", PHASE, "--note", note)
    out["diary"]["end"] = rc == 0
    return out


def main(argv=None) -> int:
    if argv:
        print("precheck-guardrail-pass: takes no arguments", file=sys.stderr)
        return 2
    out = guardrail_pass()
    comps = " ".join(c for c in out["alert_components"] if c)
    print(f"▸ {out['note']}" + (f" [{comps}]" if comps else ""))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
