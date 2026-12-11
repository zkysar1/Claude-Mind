"""detector-audit-resolution-sweep.py () — close detector-filed
Investigate goals once what they were filed about has resolved.

THE GAP THIS CLOSES (finding [2] of g-115-10258 / g-001-869)
------------------------------------------------------------
unblock-parent-status-sweep.py and routing-audit-target-status-sweep.py each
close ONE producer's derived goals when the thing they were derived FROM goes
terminal — and each reports applied=0 forever on everything outside its own
scope. Two other detectors file goals with the IDENTICAL lifecycle and nothing
closed them: reason-less-blocked-check.py (precheck 0.5b.11) and
cadence-stale-canary.py (g-115-2986). Measured 2026-09-17, both in one
session: g-001-832's target completed 36 minutes after filing and the audit sat
pending ~12h; g-001-810's cadence dispatch stamp advanced two days after filing,
before anyone executed it.

THE SHAPE — a REGISTRY, never a title regex
-------------------------------------------
The detector set and each row's resolution key live in
_detector_audit_registry.py (option (a) of the finding): one row per detector,
keyed on that detector's EXACT producer signal (origin_signal), so adding a
detector means adding a row and never widening a regex. Cadence rows are
DERIVED from _cadence_registry (the same SSOT the canary reads), so a new
cadence needs no edit here either.

WHAT THE SWEEP MATCHES — EXACT origin_signal ONLY
--------------------------------------------------
A goal is a candidate iff its origin_signal exactly equals a registry row's
key. NO title prose is ever matched: "Investigate:" prefixes a large share of
the queue, and a loose predicate that auto-CLOSES goals is far worse than a
narrow one that leaves some open — a wrongly-closed Investigate is SILENT.
The test pins both directions (a stale audit closes when its detector reports
resolved; an unrelated 'Investigate:' goal stays open).

RESOLUTION MEASUREMENT — per registry strategy
----------------------------------------------
  detector_count (reason-less audit): invoke reason-less-blocked-check.py
    WITHOUT --apply (read-only by its own contract) and read its published
    reason_less_count. The audit closes when the count is 0 — every reason-less
    flagged goal has since gained a structured blocker field, been unblocked,
    or left the active queue. This is the finding's "cheap partial" (the
    detector already publishes the count; no target parsing at all) in its
    general form.

  cadence_check (per-cadence audit): run the registry row's check_cmd read-only
    with the canary's exact semantics (_run_check: exit 0 == FIRE, any non-zero
    == noop, spawn error == not firing + surfaced). The audit closes when the
    cadence's check no longer FIREs — the dispatch that was stale has run.

FAIL-CLOSED
-----------
A resolution measurement that cannot run (detector missing, check spawn error,
unparsable count, registry unreadable) yields NO close for that detector class;
the sweep surfaces the measurement error instead. Leaving a stale audit open is
the safe direction.

CLOSE MECHANISM — the sibling sweeps' idiom
-------------------------------------------
Aspirations are read via _rt.aspirations_read (the daemon client; the
aspirations.py read CLI was deleted in the 2026-05-14 cutover). Closes go
through sys.executable + aspirations.py update-goal (outcome_note, then
status=skipped) — the INVARIANT of unblock-parent-status-sweep._mark_skipped /
routing-audit-target-status-sweep._mark_skipped: bash on Windows can resolve to
WSL bash.exe with surprising PATH semantics; aspirations-update-goal.sh just
shells aspirations.py with the same args. A stale-candidate re-assertion runs
against the store of record immediately before each write (g-115-6332 guard);
idempotency requires the outcome-note prefix AND a terminal status, never the
note alone (g-115-5097 guard).

USAGE
-----
    detector-audit-resolution-sweep.py [--apply] [--output json|human]

Default: report only (eligible + candidates, no writes). --apply: mark each
candidate status=skipped with the resolution outcome_note.

JSON OUTPUT
-----------
    {
      "scanned": N,          # open goals whose origin_signal matches a registry row
      "eligible": N,         # scanned, open, not already swept, measurement ran
      "resolved": N,         # eligible whose detector reports the condition cleared
      "candidates": [...],   # resolved goal ids (would close under --apply)
      "applied": N,          # closed under --apply
      "unmeasurable": [...], # detector classes whose measurement failed (fail-closed)
      "details": [...]
    }

Reference: g-115-13452 (registry SSOT: _detector_audit_registry.py).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _rt  # canonical Python -> daemon client (post-cutover)
import _detector_audit_registry as registry

OUTCOME_NOTE_PREFIX = "detector-filed condition resolved without action needed"
TERMINAL_STATES = {"completed", "archived", "skipped", "superseded",
                   "decomposed", "expired"}
OPEN_STATUSES = ("pending", "in-progress", "candidate")

_CHECK_TIMEOUT_S = 60
_REASON_LESS_CHECK_TIMEOUT_S = 120


def _py(args, input_text=None):
    result = subprocess.run([sys.executable] + args, input=input_text,
                            capture_output=True, text=True,
                            cwd=str(PROJECT_ROOT))
    return result.returncode, result.stdout, result.stderr


def _run(argv, input_text=None):
    result = subprocess.run(argv, input=input_text, capture_output=True,
                            text=True, cwd=str(PROJECT_ROOT))
    return result.returncode, result.stdout, result.stderr


def _resolve_metrics_log(cli_path):
    if cli_path is not None:
        return Path(cli_path) if cli_path else None
    try:
        from _paths import WORLD_DIR
        return Path(WORLD_DIR) / "detector-audit-resolution-sweep-metrics.jsonl"
    except Exception:
        return None


def _append_metric(path, record):
    if path is None:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
    except Exception as exc:
        print(f"[detector-audit-resolution-sweep] WARN: metrics append failed: {exc}",
              file=sys.stderr)


def _read_aspirations(source):
    """Return list of (aspiration_dict, source_str) tuples via the daemon client.
    A per-source read error is FATAL (guard-383): a silent [] would poison the
    merged aggregate with a complete-looking lie."""
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        print(f"detector-audit-resolution-sweep: {source} read failed: {e.body or e}",
              file=sys.stderr)
        sys.exit(1)
    data = _rt.tolerant_decode_aggregate(
        f"detector-audit-resolution-sweep: {source}", raw)
    if data is None:
        return []
    aspirations = data.get("aspirations") if isinstance(data, dict) else data
    return [(asp, source) for asp in (aspirations or [])]


def _is_open(g):
    return (g.get("status") or "") in OPEN_STATUSES


def _is_already_swept(g):
    """Idempotency: the outcome-note prefix AND a terminal status — never the
    note alone (g-115-5097: note-then-status is two non-atomic writes; a
    partial success must be able to re-qualify and self-heal)."""
    note = (g.get("outcome_note") or "")
    if not note.startswith(OUTCOME_NOTE_PREFIX):
        return False
    return (g.get("status") or "") in TERMINAL_STATES


def _row_for(g):
    """The registry row whose exact origin_signal key this goal carries, else
    None. Exact match only — never title prose, never a prefix beyond the
    registry's own per-cadence keys."""
    os_ = (g.get("origin_signal") or "").strip()
    if not os_:
        return None
    for row in registry.rows():
        if row["resolution"] == registry.RESOLVE_BY_CADENCE_CHECK:
            if registry.cadence_match(os_) is not None and \
                    os_ == row["origin_signal"]:
                return row
        else:
            if os_ == row["origin_signal"]:
                return row
    return None


def _measure_reason_less():
    """Run reason-less-blocked-check.py READ-ONLY (no --apply: its own contract
    makes dry-run the default and --apply the only filing path) and return
    (count, None) or (None, error_string). Fail-closed: an unparsable run is an
    error, never a 0."""
    script = SCRIPT_DIR / "reason-less-blocked-check.py"
    if not script.exists():
        return None, "reason-less-blocked-check.py missing"
    try:
        rc, out, err = _py([str(script), "--output", "json"],
                           input_text=None)
    except Exception as exc:
        return None, f"reason-less-blocked-check spawn failed: {exc}"
    if rc != 0:
        return None, f"reason-less-blocked-check rc={rc}: {err.strip()[:200]}"
    try:
        data = json.loads(out)
        count = int(data["reason_less_count"])
        return count, None
    except Exception as exc:
        return None, f"reason-less-blocked-check output unparsable: {exc}"


def _measure_cadence(check_cmd):
    """Run the canary's check_cmd with the canary's exact semantics
    (cadence-stale-canary._run_check): exit 0 == FIRE, any non-zero == noop,
    spawn error == not firing + surfaced. Returns (resolved, error) where
    resolved=True means the check no longer FIREs (noop). The check is
    READ-ONLY by contract (it never stamps), so this mutates nothing."""
    try:
        from _runtime_bash import bash_cmd
        full = bash_cmd((SCRIPT_DIR / check_cmd[0]).as_posix(), *check_cmd[1:])
    except Exception as exc:
        return None, f"bash_cmd resolution failed: {exc}"
    try:
        r = subprocess.run(full, cwd=str(PROJECT_ROOT),
                           capture_output=True, text=True,
                           timeout=_CHECK_TIMEOUT_S)
    except Exception as exc:
        # Same contract as the canary: a check that cannot run is treated as
        # NOT firing — but here that means the sweep does NOT close (fail-closed
        # on unmeasurable, not fail-open into a close).
        return None, f"{check_cmd[0]}: {exc}"
    if r.returncode == 0:
        return False, None      # still FIREing -> condition NOT resolved
    return True, None           # noop -> the stale dispatch has run


def _reassert_still_candidate(source, goal_id):
    """ guard: re-assert the candidate predicate against the store of
    record immediately before writing; return None when still a candidate, else
    the refusal reason."""
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        return f"store re-read failed: {e.body or e}"
    data = _rt.tolerant_decode_aggregate("detector-audit-resolution-sweep: reassert", raw)
    aspirations = (data.get("aspirations") if isinstance(data, dict) else data) or []
    for asp in aspirations:
        for g in (asp.get("goals") or []):
            if g.get("id") == goal_id:
                if not _is_open(g):
                    return f"goal no longer open (status={g.get('status')})"
                if _is_already_swept(g):
                    return "goal already swept"
                return None
    return "goal not in active queue"


def _mark_skipped(source, goal_id, detail, metrics_path=None):
    """Mark the detector-filed goal as skipped with the resolution
    outcome_note. Two non-atomic daemon writes (note, then status) via
    sys.executable — the sibling sweeps' INVARIANT (see module docstring)."""
    stale = _reassert_still_candidate(source, goal_id)
    if stale is not None:
        print(f"[detector-audit-resolution-sweep] REFUSED {goal_id}: {stale}",
              file=sys.stderr)
        _append_metric(metrics_path, {
            "type": "detector_audit_refused_stale_candidate",
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "goal_id": goal_id, "source": source, "reason": stale,
            "agent": os.environ.get("MIND_AGENT", "") or None,
        })
        return False
    note = f"{OUTCOME_NOTE_PREFIX} {detail}"
    rc1, _, err1 = _py([str(SCRIPT_DIR / "aspirations.py"),
                        "--source", source, "update-goal",
                        goal_id, "outcome_note", note])
    if rc1 != 0:
        print(f"[detector-audit-resolution-sweep] update outcome_note rc={rc1}: {err1.strip()}",
              file=sys.stderr)
        return False
    rc2, _, err2 = _py([str(SCRIPT_DIR / "aspirations.py"),
                        "--source", source, "update-goal",
                        goal_id, "status", "skipped"])
    if rc2 != 0:
        print(f"[detector-audit-resolution-sweep] update status rc={rc2}: {err2.strip()}",
              file=sys.stderr)
        return False
    return True


def run(apply=False):
    all_aspirations = (_read_aspirations("world") + _read_aspirations("agent"))

    scanned = 0
    eligible = 0
    candidates = []
    details = []
    unmeasurable = {}
    applied = 0

    # Per-detector-class measurement cache: measured once per run.
    measured: dict[str, tuple[bool, str | None]] = {
        "reason-less": (None, None),
        "cadence": {},
    }

    def reason_less_resolved():
        count, err = measured["reason-less"]
        if err is None and count is not None:
            return count == 0, None
        if count is None and err is None:
            count, err = _measure_reason_less()
            measured["reason-less"] = (count, err)
            if err is None:
                return count == 0, None
        return None, err or "unmeasured"

    def cadence_resolved(cadence, check_cmd):
        cached = measured["cadence"].get(cadence)
        if cached is not None and cached[1] is None:
            return cached[0], None
        resolved, err = _measure_cadence(check_cmd)
        measured["cadence"][cadence] = (resolved, err)
        return resolved, err

    for asp, source in all_aspirations:
        if asp.get("status") and asp["status"] != "active":
            continue
        for g in (asp.get("goals") or []):
            row = _row_for(g)
            if row is None:
                continue
            scanned += 1
            goal_id = g.get("id")
            if not _is_open(g):
                continue
            if _is_already_swept(g):
                continue

            if row["resolution"] == registry.RESOLVE_BY_DETECTOR_COUNT:
                resolved, err = reason_less_resolved()
                detail = (f"(detector={registry.REASON_LESS_PRODUCER}, "
                          f"reason_less_count=0)")
            else:
                cadence = row.get("cadence") or registry.cadence_match(
                    (g.get("origin_signal") or "").strip()) or "?"
                resolved, err = cadence_resolved(cadence, row["check_cmd"])
                detail = (f"(detector={registry.CADENCE_PRODUCER}, "
                          f"cadence={cadence}, check=no-longer-firing)")

            if err is not None:
                # FAIL-CLOSED: surface, never close.
                if row["origin_signal"] not in unmeasurable:
                    unmeasurable[row["origin_signal"]] = err
                details.append({
                    "goal_id": goal_id, "aspiration_id": asp.get("id"),
                    "action": "unmeasurable", "reason": err,
                })
                continue

            eligible += 1
            if resolved:
                candidates.append({
                    "goal_id": goal_id, "source": source,
                    "aspiration_id": asp.get("id"), "detail": detail,
                })
                details.append({
                    "goal_id": goal_id, "aspiration_id": asp.get("id"),
                    "action": "skipped" if apply else "candidate",
                    "reason": detail,
                })
            else:
                details.append({
                    "goal_id": goal_id, "aspiration_id": asp.get("id"),
                    "action": "kept-open",
                    "reason": "detector still reports the condition",
                })

    if apply:
        for cand in candidates:
            ok = _mark_skipped(cand["source"], cand["goal_id"],
                               cand["detail"])
            if ok:
                applied += 1
                _append_metric(_resolve_metrics_log(None), {
                    "type": "detector_audit_resolved_close",
                    "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
                    "goal_id": cand["goal_id"], "source": cand["source"],
                    "detail": cand["detail"],
                    "agent": os.environ.get("MIND_AGENT", "") or None,
                })

    return {
        "scanned": scanned,
        "eligible": eligible,
        "resolved": len(candidates),
        "candidates": [c["goal_id"] for c in candidates],
        "applied": applied,
        "unmeasurable": unmeasurable,
        "details": details,
    }


def main():
    ap = argparse.ArgumentParser(
        description=("Close detector-filed Investigate goals (reason-less "
                     "audit, cadence-stale audits) once their detector "
                     "reports the condition resolved. Registry-keyed on "
                     "exact origin_signal; never title prose. (g-115-13452)"))
    ap.add_argument("--apply", action="store_true",
                    help=("Mark candidates status=skipped with the resolution "
                          "outcome_note (default: report only)."))
    ap.add_argument("--output", choices=["json", "human"], default="json")
    args = ap.parse_args()

    report = run(apply=args.apply)

    if args.output == "human":
        print(f"detector-audit-resolution-sweep: scanned={report['scanned']} "
              f"eligible={report['eligible']} resolved={report['resolved']} "
              f"applied={report['applied']}")
        for gid in report["candidates"]:
            print(f"  resolved: {gid}")
        for sig, err in report["unmeasurable"].items():
            print(f"  UNMEASURABLE (fail-closed, no close): {sig}: {err}")
    else:
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
