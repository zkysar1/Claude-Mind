#!/usr/bin/env python3
"""skill-gap-disposition-sweep -- the disposition sweep rule ().

forge-gate-check decides WHETHER a gap is forge-ready; it never asks whether
the decision was ever RECORDED. A gap that passes the gate, is estimated
high-value, and has no open forge goal stays `registered` forever -- it
re-qualifies every pass and nobody decides it (measured 2026-12-22: 16
high-value PASS, 6 with a forge goal, 10 undecided).

THE RULE (SSOT: core/config/skill-gaps.yaml -> `disposition_sweep`, declared
g-378-18129). A gap in the sweep scope is DECIDED when either:
  (a) an open forge goal tracks it -- the gap names a tracker
      (resolution_tracked_by / forge_goal) that resolves to a pending /
      in-progress / blocked aspiration goal, or a live forge-ready goal whose
      origin_signal names the gap ("idea:forge-ready-{gap.id}");
  (b) the gap carries a suppresses_forge status of the gap_statuses map
      (forged, dismissed, satisfied-by-extension, deferred-to-goal). A
      suppression is itself a recorded decision: the vocabulary declares them.
Otherwise the gap is UNDECIDED and must be surfaced: file a forge goal or
record a disposition. The sweep NEVER writes the gap store -- the write lane is
reducer-only encoding (probe-verified 2026-12-22); this script EMITS the
undecided set and exits with the count so a caller can fail on it.

    bash core/scripts/skill-gap-disposition-sweep.sh [--json]

Reads the gate's own verdicts (forge-gate-check --all --json) and the gap
store, so the scope is derived from ONE source, never re-derived here. Exit:
    0 = no undecided gaps in scope
    1 = undecided gaps remain (the sweep's verdict; a caller may gate on it)
    2 = could not evaluate (unreadable config, gate, store, or goal store)
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import yaml  # noqa: E402

from _paths import CONFIG_DIR  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402

# forge-gate-check.py is hyphenated, so it is not importable by name; load it
# the way skill-gap-deferral-recheck.py does -- one loader for the gate's
# config/store readers, never a re-copy (guard-399).
_spec = importlib.util.spec_from_file_location(
    "forge_gate_check_for_sweep", SCRIPT_DIR / "forge-gate-check.py")
_gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_gate)
_VALUE_RE = _gate._VALUE_RE
_load_yaml = _gate._load_yaml
load_config = _gate.load_config
load_gaps = _gate.load_gaps

SUBPROCESS_TIMEOUT = 180
# An open goal that must be tracked by (arm a). A candidate is a DISPOSITION
# too -- the decision was recorded, it is just not yet scheduled -- so the set
# is {pending, in-progress, blocked, candidate}; completed/retired/etc. do not
# count: a tracker that already ended is exactly the stale case the sweep must
# surface.
OPEN_TRACKER_STATUSES = {"pending", "in-progress", "blocked", "candidate"}
# The canonical forge-ready goal signal (forge-ready-file.py `signal`).
ORIGIN_SIGNAL_PREFIX = "idea:forge-ready-"


class SweepError(Exception):
    """The sweep could not evaluate at all (exit 2)."""


def _run(script: str, *args) -> subprocess.CompletedProcess:
    """Run a sibling .sh wrapper via bash_cmd (guard-580: never a bare "bash")."""
    try:
        return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                              text=True, timeout=SUBPROCESS_TIMEOUT)
    except ValueError as e:
        return subprocess.CompletedProcess([script, *args], 2, "", str(e))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            [script, *args], 124, "", f"timed out after {SUBPROCESS_TIMEOUT}s")


def load_disposition_config() -> dict:
    """The `disposition_sweep` block from the config SSOT. Absent block = the
    rule was never declared: exit 2, never a silent 'no rule' pass."""
    path = CONFIG_DIR / "skill-gaps.yaml"
    sg = _load_yaml(path, "skill-gap config")
    block = sg.get("disposition_sweep")
    if not isinstance(block, dict):
        raise SweepError(f"{path} has no disposition_sweep block")
    for key in ("scope_value", "scope_verdicts", "scope_statuses", "decided_when"):
        if key not in block:
            raise SweepError(f"disposition_sweep lacks {key!r}")
    return block


def forge_goal_tracker(gap_id: str) -> dict:
    """Arm (a): is an open forge goal tracking this gap? The canonical
    forge-ready origin_signal a filed goal carries is the live-store probe."""
    out = {"gap_id": gap_id, "origin_signal": None,
           "open_tracker": None, "decided": False}
    signal = f"{ORIGIN_SIGNAL_PREFIX}{gap_id}"
    proc = _run("aspirations-query.sh", "--goal-field", "origin_signal", signal)
    if proc.returncode != 0:
        out["origin_signal_error"] = (proc.stderr.strip() or proc.stdout.strip())[:300]
        return out
    try:
        rows = json.loads(proc.stdout)
    except json.JSONDecodeError:
        out["origin_signal_error"] = f"aspirations-query.sh printed non-JSON ({len(proc.stdout)} bytes)"
        return out
    if not isinstance(rows, list) or not rows:
        return out  # no forge-ready goal carries this signal
    first = rows[0]
    status = first.get("status")
    out["origin_signal"] = {"goal_id": first.get("goal_id"), "status": status}
    out["open_tracker"] = status
    out["decided"] = status in OPEN_TRACKER_STATUSES
    return out


def tracker_field(gap: dict) -> dict:
    """Arm (a) channel 1: the gap's own tracker field, resolved against the
    goal store. A tracker that resolves to an open goal counts; a tracker that
    cannot be read is NOT counted (fail closed -- a stale tracker must surface,
    not silently decide)."""
    out = {"resolution_tracked_by": gap.get("resolution_tracked_by"),
           "forge_goal": gap.get("forge_goal")}
    for field in ("resolution_tracked_by", "forge_goal"):
        gid = out[field]
        if not isinstance(gid, str) or not gid.strip():
            out[field] = None
            continue
        gid = gid.strip()
        proc = _run("aspirations-query.sh", "--goal-field", "id", gid)
        if proc.returncode != 0:
            out[field] = {"goal_id": gid, "error": (proc.stderr.strip() or proc.stdout.strip())[:200]}
            continue
        try:
            rows = json.loads(proc.stdout)
        except json.JSONDecodeError:
            out[field] = {"goal_id": gid, "error": "non-JSON goal store response"}
            continue
        if not isinstance(rows, list) or not rows:
            out[field] = {"goal_id": gid, "error": "no goal carries that id"}
            continue
        status = rows[0].get("status")
        out[field] = {"goal_id": gid, "status": status}
        if status in OPEN_TRACKER_STATUSES:
            out["tracker_open"] = True
            return out
    return out


def value_leads_with(value, word: str) -> bool:
    """The gate's own value axis (): the leading word, ranked."""
    m = _VALUE_RE.match(value) if isinstance(value, str) else None
    return bool(m) and m.group(1).lower() == word.lower()


def sweep(block: dict, cfg: dict, gaps: list, verdicts: list) -> dict:
    by_id = {g.get("id"): g for g in gaps if isinstance(g, dict)}
    v_by_id = {v.get("gap_id"): v for v in verdicts if isinstance(v, dict)}
    suppresses = cfg["suppressing"]
    scope_value = block["scope_value"]
    scope_verdicts = set(block["scope_verdicts"])
    scope_statuses = set(block["scope_statuses"])
    decided_when = block["decided_when"]

    in_scope, decided, undecided, errors = [], [], [], []
    for gid, v in v_by_id.items():
        gap = by_id.get(gid)
        if not isinstance(gap, dict):
            continue
        verdict = v.get("verdict")
        value = v.get("estimated_value")
        status = gap.get("status")
        if verdict not in scope_verdicts:
            continue
        if not value_leads_with(value, scope_value):
            continue
        if status not in scope_statuses:
            continue
        # In scope: decide it.
        rec = {"gap_id": gid, "verdict": verdict, "estimated_value": value,
               "times_encountered": v.get("times_encountered"), "status": status,
               "procedure_name": gap.get("procedure_name")}
        in_scope.append(rec)
        decided_arm = None
        # Arm (b): a suppresses_forge status is itself a recorded decision.
        # (Scope is registered-only, so this arm is for future scope widening;
        # kept honest rather than dead.)
        if decided_when.get("suppresses_forge") and status in suppresses:
            decided_arm = "suppresses_forge_status"
        # Arm (a): an open forge goal tracks it.
        if decided_arm is None and decided_when.get("forge_goal_open"):
            sig = forge_goal_tracker(gid)
            tf = tracker_field(gap)
            rec["forge_goal_tracker"] = sig
            rec["tracker_field"] = tf
            if sig.get("decided"):
                decided_arm = "open_forge_goal(origin_signal)"
            elif tf.get("tracker_open"):
                decided_arm = "open_forge_goal(tracker_field)"
        if decided_arm:
            rec["decided_by"] = decided_arm
            decided.append(rec)
        else:
            undecided.append(rec)
    return {"scope_count": len(in_scope), "decided": decided,
            "undecided": undecided, "errors": errors}


def _sweep(args) -> int:
    block = load_disposition_config()
    cfg = load_config()
    gaps = load_gaps()
    # The gate's verdicts are the ONE source of the scope; re-deriving the
    # criteria here would be a second copy of the gate (guard-399).
    proc = _run("forge-gate-check.sh", "--all", "--json")
    if proc.returncode not in (0, 1):  # 0 = some ready, 1 = none ready, 2 = error
        raise SweepError(f"forge-gate-check --all --json rc={proc.returncode}: "
                         f"{(proc.stderr.strip() or proc.stdout.strip())[:300]}")
    try:
        body = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise SweepError(f"forge-gate-check --all --json printed non-JSON ({len(proc.stdout)} bytes)")
    verdicts = body.get("verdicts") if isinstance(body, dict) else None
    if not isinstance(verdicts, list):
        raise SweepError("forge-gate-check --all --json has no verdicts list")
    result = sweep(block, cfg, gaps, verdicts)
    result["sweep_rule"] = "core/config/skill-gaps.yaml disposition_sweep (g-378-18129)"
    result["write_lane"] = block.get("write_lane")
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(f"skill-gap-disposition-sweep: scope={result['scope_count']}, "
              f"decided={len(result['decided'])}, UNDECIDED={len(result['undecided'])}")
        for r in result["undecided"]:
            print(f"  UNDECIDED {r['gap_id']} value={r['estimated_value']} "
                  f"times={r['times_encountered']} status={r['status']} "
                  f"procedure={r['procedure_name']!r}")
    if result["undecided"]:
        return 1
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="skill-gap-disposition-sweep.sh",
        description="The disposition sweep rule: surface high-value forge-ready "
                    "gaps that no forge goal tracks and no disposition decides.")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = ap.parse_args(argv)
    try:
        return _sweep(args)
    except SweepError as e:
        print(f"skill-gap-disposition-sweep: cannot evaluate: {e}", file=sys.stderr)
        return 2
    except Exception:
        import traceback
        traceback.print_exc()
        print("skill-gap-disposition-sweep: cannot evaluate: internal error (traceback above)",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())