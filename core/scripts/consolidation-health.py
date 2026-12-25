#!/usr/bin/env python3
"""Consolidation health snapshot — writer for the consolidation_health WM slot.

The slot's readers are this script's own --gate mode (create-aspiration
from-self Phase A.0 and aspirations-evolve Step 3 call it) and iteration-open (skill_stamp_at);
a fresh-eyes-review series point takes its completion_health from what this script prints. precheck-eval.py `consolidation` applies
the gap-analysis gate's rule through gate_refuses() below, so the rule and its
thresholds live in one place: core/config/aspirations.yaml
`consolidation_health.gates`.

Before this script, the slot was read but never written — consolidation
gates silently no-op'd (verify-learning signal-lifecycle-gate finding
2026-04-22). This script is the single writer, reached from TWO dispatch sites
(g-115-9270): iteration-open's `consolidation-health` stage (`--stage`, every
entry, no model step) and aspirations-precheck Phase 0.5 (`--write`, only when
the skill loads). The slot carries two facts with two fields, and only one site
writes each: `computed_at` is the DATA's age (either site refreshes it) while
`skill_stamp_at` is when the precheck SKILL last reached Phase 0.5 (only
`--write` sets it; `--stage` carries the prior value forward). iteration-open's
skill-load verdict reads `skill_stamp_at`, so the stage refreshing the data can
never make the skill look as if it had just run.

Emitted schema:
  {
    "active_count":   int,   # aspirations with status=="active"
    "avg_completion": float, # mean completion_ratio across active (0.0 if none)
    "near_complete":  int,   # count where completion_ratio >= 0.75
    "stalled":        int,   # count where completion_ratio < 0.25
    "completion_health": float,        # avg_completion without single-goal asp-xw- imports
    "completion_health_excluded": int, # how many imports that left out
    "computed_at":    "ISO-local timestamp",
    "skill_stamp_at": "ISO-local timestamp"  # absent until the skill has run
  }

Completion ratio per aspiration:
  ratio = completed_goals / total_goals (0.0 when total_goals == 0).
  Recurring goals are excluded from both counts by aspirations.py
  recompute_progress — they are perpetual and never "complete".

Input sources: both world and agent aspiration queues via aspirations.py.
Output: JSON to stdout (inspectable) AND piped into wm-set.sh
        consolidation_health when --write is passed.

Modes:
  (none)   print the snapshot only.
  --gate from-self|gap-analysis [--override "<why>"]
           read the slot and apply that gate: refuse when active_count >=
           min_active AND avg_completion < max_avg. Prints {verdict, reason,
           active_count, avg_completion, thresholds, ...}. A null slot passes
           (fail_open_no_slot), as does a malformed one (fail_open_malformed_slot).
           A from-self refusal logs consolidation_gate_fired to the evolution log
           and names unblock_target (below); --override logs
           consolidation_gate_override and passes. Exit 0 pass/override, 1
           refuse, 2 the slot could not be read (never a pass).
  --per-aspiration
           every active aspiration's {id, title, source, completion_ratio,
           sessions_active, band}: band "deepen" when 0.50 < ratio < 1.0, "stuck"
           when ratio < 0.30 and sessions_active > 2, else null; `skip` is true
           when every active aspiration is new (sessions_active < 2) or nearly
           done (ratio > 0.90). create-aspiration from-self Phase D.5's bands.
  --write  the skill's call: write the slot AND set skill_stamp_at.
  --stage  iteration-open's stage call: print one JSON object for the stage
           runner. With --apply it writes the slot, carrying skill_stamp_at
           forward unchanged; without --apply it only reports. A worker Body
           refuses (the slot is the reducer's agent-wide working memory).

Exit codes:
  0 — snapshot computed (and written if --write). Empty queues are valid.
  1 — infrastructure error (wm-set failure when --write or --stage --apply).
  --gate has its own codes (above).

Fail-open boundary: MIND_AGENT being unset is NOT handled here — the only
caller is aspirations-precheck Phase 0.5, which runs under a bound agent.
The shell wrapper line in that phase has `|| echo WARN` as the single
fail-open boundary (rb-347: one boundary per path). Duplicating it here
would hide upstream agent-binding bugs.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)

# Default thresholds — overridden by core/config/aspirations.yaml
# `consolidation_health.near_complete_threshold` and `.stalled_threshold` via
# _load_thresholds() below. Kept as module constants so callers that import
# this module without invoking _load_thresholds() still see sensible defaults.
# : centralized in config to match intent_satisfaction / productivity_gate
# pattern and eliminate drift risk across three consumer sites.
NEAR_COMPLETE_THRESHOLD = 0.75
STALLED_THRESHOLD = 0.25


def _load_thresholds() -> tuple[float, float]:
    """Read near_complete + stalled thresholds from core/config/aspirations.yaml.
    Fail-open: returns the module constants on any parse/path error. Called
    once at snapshot compute time; no caching — the file is tiny and changes
    are rare, so a per-call read costs nothing meaningful."""
    near, stalled = NEAR_COMPLETE_THRESHOLD, STALLED_THRESHOLD
    try:
        from _yaml_load import safe_load as _safe_load  # optional dep — fail-open if missing
    except ImportError:
        return near, stalled
    cfg_path = SCRIPT_DIR.parent / "config" / "aspirations.yaml"
    try:
        data = _safe_load(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return near, stalled
    if not isinstance(data, dict):
        return near, stalled
    block = data.get("consolidation_health") or {}
    if not isinstance(block, dict):
        return near, stalled
    n = block.get("near_complete_threshold")
    s = block.get("stalled_threshold")
    # Validate: both in [0,1] and near > stalled. Invalid config falls open
    # to module defaults rather than surfacing as snapshot-time crashes.
    try:
        nf = float(n) if n is not None else near
        sf = float(s) if s is not None else stalled
        if 0.0 <= sf < nf <= 1.0:
            return nf, sf
    except (TypeError, ValueError):
        pass
    return near, stalled


# Consolidation gates (`--gate <name>`): refuse when active_count >= min_active AND
# avg_completion < max_avg. Overridden by core/config/aspirations.yaml
# `consolidation_health.gates.<from_self|gap_analysis>`; these are the values the
# three prose copies carried before the gate was coded.
GATES = {
    "from-self": {"min_active": 6, "max_avg": 0.35},     # create-aspiration from-self Phase A.0
    "gap-analysis": {"min_active": 3, "max_avg": 0.25},  # aspirations-evolve Step 3; precheck shallow_portfolio
}
_LOGGED_GATES = frozenset({"from-self"})  # gates whose refusal is an evolution-log event


def _load_gates() -> dict:
    """{gate name: {min_active, max_avg}} from aspirations.yaml, falling back per
    field to GATES (same fail-open contract as _load_thresholds)."""
    gates = {name: dict(cfg) for name, cfg in GATES.items()}
    try:
        from _yaml_load import safe_load as _safe_load
        data = _safe_load((SCRIPT_DIR.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
        block = ((data or {}).get("consolidation_health") or {}).get("gates") or {}
    except Exception:
        return gates
    if not isinstance(block, dict):
        return gates
    for name, cfg in gates.items():
        got = block.get(name.replace("-", "_"))
        if not isinstance(got, dict):
            continue
        try:
            min_active = int(got.get("min_active", cfg["min_active"]))
            max_avg = float(got.get("max_avg", cfg["max_avg"]))
        except (TypeError, ValueError):
            continue
        if min_active >= 0 and 0.0 <= max_avg <= 1.0:
            gates[name] = {"min_active": min_active, "max_avg": max_avg}
    return gates


def gate_refuses(active_count, avg_completion, gate: dict) -> bool:
    """The one consolidation-gate rule: a portfolio this wide and this shallow refuses new work."""
    return active_count >= gate["min_active"] and avg_completion < gate["max_avg"]


def _completion_ratio(asp: dict) -> float:
    progress = asp.get("progress") or {}
    total = progress.get("total_goals") or 0
    completed = progress.get("completed_goals") or 0
    if total <= 0:
        return 0.0
    return completed / total


def _is_single_goal_import(asp: dict) -> bool:
    """A cross-world import carrying at most one goal (guard-2829): no completable
    portfolio work, so completion_health leaves it out (avg_completion keeps it)."""
    total = (asp.get("progress") or {}).get("total_goals") or 0
    return str(asp.get("id", "")).startswith("asp-xw-") and total <= 1


def completion_health(aspirations: list) -> tuple[float, int]:
    """fresh-eyes completion_health: the mean progress ratio over active aspirations,
    excluding single-goal asp-xw- imports. Returns (value, excluded count); value is
    0.0 when nothing is left. Rationale: core/config/rationale/fresh-eyes-signals-json-fields.md."""
    kept = [a for a in aspirations if not _is_single_goal_import(a)]
    value = sum(_completion_ratio(a) for a in kept) / len(kept) if kept else 0.0
    return round(value, 4), len(aspirations) - len(kept)


def _tolerant_decode(source: str, raw: str) -> list:
    """-tolerant decode for the daemon's aspirations_read body.

    Thin wrapper around `_rt.tolerant_decode_list` (extracted to _rt.py via
    g-115-949). The shared primitive enforces the full contract: empty -> [],
    raw_decode recovery, guard-383 fatal on JSONDecodeError or non-list
    aggregate. This function exists only to prepend the script-name prefix
    to the stderr diagnostic so existing log consumers don't need updates.

    See _rt.tolerant_decode_list for the full guard-383 / g-115-766 contract.
    """
    return _rt.tolerant_decode_list(f"consolidation-health: {source}", raw)


def _load_active(source: str) -> list:
    """Read active aspirations for one source ('world' or 'agent').

    Uses the daemon via _rt (aspirations.py read CLI was deleted in the
    2026-05-14 cutover; _rt is the canonical Python -> daemon client).
    Decode path is g-115-766-tolerant via _tolerant_decode — see that
    helper for the corruption-mode contract.

    guard-383 (action_hint #2): an RtError IS a per-source failure. It is
    fatal (sys.exit(1)), symmetric with _tolerant_decode's corrupt/non-list
    branches — NOT a silent `return []`. The single fail-open boundary is
    the caller's shell wrapper `|| echo WARN` (rb-347).
    """
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        print(f"consolidation-health: {source} read failed: {e.body or e}", file=sys.stderr)
        sys.exit(1)  # guard-383: source error is fatal; fail-open is the wrapper
    return _tolerant_decode(source, raw)


def _load_all_active() -> list:
    """[(source, aspiration)] over the world and agent active queues."""
    # Agent-bound required: the snapshot merges world + agent queues.
    # Running unbound would silently return a world-only count that LIES
    # about being a portfolio snapshot. Fail hard here and let the shell
    # wrapper's `|| echo WARN` be the one fail-open boundary (rb-347).
    if not os.environ.get("MIND_AGENT"):
        print("consolidation-health: ERROR — MIND_AGENT not set; cannot merge agent queue into snapshot", file=sys.stderr)
        sys.exit(1)
    return [("world", a) for a in _load_active("world")] + [("agent", a) for a in _load_active("agent")]


def compute_snapshot() -> dict:
    all_active = [a for _src, a in _load_all_active()]
    ratios = [_completion_ratio(a) for a in all_active]
    active_count = len(all_active)
    avg = sum(ratios) / active_count if active_count else 0.0
    near_t, stalled_t = _load_thresholds()
    near = sum(1 for r in ratios if r >= near_t)
    stalled = sum(1 for r in ratios if r < stalled_t)
    health, imports_excluded = completion_health(all_active)
    return {
        "active_count": active_count,
        "avg_completion": round(avg, 4),
        "near_complete": near,
        "stalled": stalled,
        "completion_health": health,
        "completion_health_excluded": imports_excluded,
        "computed_at": _dt.datetime.now().isoformat(timespec="seconds"),
    }


def _write_slot(payload: dict) -> int:
    """Pipe the JSON into wm.py set consolidation_health. Returns exit code.

    Invokes wm.py directly via sys.executable rather than shelling through
    wm-set.sh. Background: MSYS Git Bash on Windows cannot resolve Windows-
    form paths (C:/..., /c/..., cygpath-converted) when invoked via Python
    subprocess.run — every form returns exit 127 "No such file or directory"
    (g-115-172 root cause, 2026-04-24, rb-495). The .sh wrapper only exists
    to source _paths.sh + _platform.sh and exec python3; wm.py self-boot-
    straps via _paths.py Python module, so direct invocation skips the
    landmine entirely. Same pattern as create-blocker.py (see comment there
    referencing cargo-cult-detector.py).
    Env: PYTHONIOENCODING=utf-8 preserves the cp1252→utf-8 shim that
    _platform.sh applied (needed for em-dashes / smart quotes in stdin).
    """
    wm_py = SCRIPT_DIR / "wm.py"
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, str(wm_py), "set", "consolidation_health"],
        input=json.dumps(payload),
        capture_output=True, text=True, check=False,
        env=env,
    )
    if proc.returncode != 0:
        print(f"consolidation-health: wm.py set failed exit={proc.returncode} stderr={proc.stderr.strip()[-200:]}", file=sys.stderr)
    return proc.returncode


STAMP_FIELD = "skill_stamp_at"


def _carried_stamp():
    """The slot's current skill_stamp_at, or None when it cannot be read as one.

    None is the safe answer for every doubt: iteration-open treats a missing stamp as
    "the skill is due", so a read that failed costs one skill load and never a skip."""
    try:
        slot = json.loads(_rt.wm_read("consolidation_health", as_json=True))
    except Exception:
        return None
    stamp = slot.get(STAMP_FIELD) if isinstance(slot, dict) else None
    return stamp if isinstance(stamp, str) and stamp else None


def _stage(apply: bool) -> int:
    """iteration-open's dispatch: one JSON object on stdout, whatever happens.

    Failure is reported as a `blind` entry (the stage runner folds it into
    completeness=partial, which makes the skill load) and never as silence."""
    if (os.environ.get("BODY_ROLE") or "").strip().lower() == "worker":
        print(json.dumps({"skipped": "worker Body: consolidation_health is the reducer's agent-wide slot"}))
        return 0
    try:
        snap = compute_snapshot()
    except SystemExit:
        print(json.dumps({"blind": [{"name": "consolidation-health",
                                     "reason": "snapshot not computed (stderr has the cause)"}]}))
        return 1
    if not apply:
        print(json.dumps({"written": False, "snapshot": snap}, ensure_ascii=False))
        return 0
    stamp = _carried_stamp()
    if stamp:
        snap[STAMP_FIELD] = stamp
    if _write_slot(snap) != 0:
        print(json.dumps({"blind": [{"name": "consolidation-health",
                                     "reason": "wm.py set consolidation_health failed (stderr has the cause)"}]}))
        return 1
    print(json.dumps({"written": True, "snapshot": snap, "stamp_carried": bool(stamp)},
                     ensure_ascii=False))
    return 0


# ── --gate ────────────────────────────────────────────────────────────────

def _read_slot_body() -> str:
    """The slot's raw JSON body (seam: tests patch it). Raises on a failed read."""
    return _rt.wm_read("consolidation_health", as_json=True)


def _log_event(event: dict) -> tuple[bool, str]:
    """Append one event through evolution-log-append.sh (seam: tests patch it).
    `date` is left out: the wrapper fills today (UTC)."""
    from _runtime_bash import BASH
    proc = subprocess.run([BASH, (SCRIPT_DIR / "evolution-log-append.sh").as_posix()],
                          input=json.dumps(event, ensure_ascii=False), capture_output=True,
                          text=True, timeout=120, check=False)
    return proc.returncode == 0, proc.stderr.strip()[-300:]


_STILL_OPEN = frozenset({"pending", "in-progress"})


def unblock_target(aspirations: list):
    """The aspiration a from-self refusal files its HIGH Unblock goal in: one with an
    unfinished blocked goal, preferring those whose every unfinished goal is blocked (a
    zombie candidate), then the highest completion ratio. Recurring goals never count.
    None when no aspiration has a blocked goal."""
    best = None
    for asp in aspirations:
        if not isinstance(asp, dict):
            continue
        goals = [g for g in asp.get("goals") or [] if isinstance(g, dict) and not g.get("recurring")]
        blocked = sum(1 for g in goals if g.get("status") == "blocked")
        if not blocked:
            continue
        open_ = sum(1 for g in goals if g.get("status") in _STILL_OPEN)
        key = (open_ == 0, _completion_ratio(asp))
        if best is None or key > best[0]:
            best = (key, {"id": asp.get("id"), "title": asp.get("title"),
                          "completion_ratio": round(key[1], 4), "blocked_goals": blocked,
                          "all_unfinished_blocked": open_ == 0})
    return best[1] if best else None


def _gate(name: str, override) -> int:
    gate = _load_gates()[name]
    thresholds = f"active_count>={gate['min_active']} AND avg_completion<{gate['max_avg']}"
    out = {"gate": name, "thresholds": thresholds}
    try:
        body = _read_slot_body()
    except Exception as e:  # noqa: BLE001 - an unreadable slot is exit 2, never a pass
        print(json.dumps({**out, "verdict": "error", "reason": "slot_unreadable",
                          "error": f"{type(e).__name__}: {e}"[:300]}))
        return 2
    try:
        slot = json.loads(body)
    except (TypeError, ValueError):
        slot = "malformed"
    active = avg = None
    if slot is None:
        reason = "fail_open_no_slot"
    elif not isinstance(slot, dict):
        reason = "fail_open_malformed_slot"
    else:
        active, avg = slot.get("active_count", 0), slot.get("avg_completion", 1.0)
        reason = None
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (active, avg)):
            active = avg = None
            reason = "fail_open_malformed_slot"
    refuses = reason is None and gate_refuses(active, avg, gate)
    out.update({"active_count": active, "avg_completion": avg})
    if override:
        ok, err = _log_event({"event": "consolidation_gate_override",
                              "details": f"{name} override: {override}", "thresholds": thresholds})
        out.update({"verdict": "override", "reason": reason or "override", "would_refuse": refuses,
                    "logged": ok, **({} if ok else {"log_error": err})})
        print(json.dumps(out, ensure_ascii=False))
        return 0
    if not refuses:
        out.update({"verdict": "pass", "reason": reason or "within_thresholds"})
        print(json.dumps(out, ensure_ascii=False))
        return 0
    out.update({"verdict": "refuse", "reason": "consolidation_gate"})
    if name in _LOGGED_GATES:
        ok, err = _log_event({"event": "consolidation_gate_fired",
                              "details": f"{name} refused: active_count={active}, avg_completion={avg}",
                              "thresholds": thresholds})
        out.update({"logged": ok, **({} if ok else {"log_error": err})})
        try:
            out["unblock_target"] = unblock_target(_load_active("world"))
        except SystemExit:
            out["unblock_target"] = None
            out["unblock_target_error"] = "world aspirations read failed (stderr has the cause)"
    print(json.dumps(out, ensure_ascii=False))
    return 1


# ── --per-aspiration ──────────────────────────────────────────────────────

def per_aspiration(rows: list) -> dict:
    """Phase D.5's bands over [(source, aspiration)]."""
    out, skip = [], True
    for source, asp in rows:
        ratio = _completion_ratio(asp)
        sessions = asp.get("sessions_active") or 0
        band = "deepen" if 0.50 < ratio < 1.0 else "stuck" if ratio < 0.30 and sessions > 2 else None
        if not (sessions < 2 or ratio > 0.90):
            skip = False
        out.append({"id": asp.get("id"), "title": asp.get("title"), "source": source,
                    "completion_ratio": round(ratio, 4), "sessions_active": sessions, "band": band})
    return {"aspirations": out, "skip": skip}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true",
                      help="Write payload to WM slot consolidation_health and set skill_stamp_at (default: print only)")
    mode.add_argument("--stage", action="store_true",
                      help="iteration-open stage call: JSON report; writes only with --apply, never sets skill_stamp_at")
    mode.add_argument("--gate", choices=sorted(GATES),
                      help="Apply a consolidation gate to the slot (exit 0 pass/override, 1 refuse, 2 unreadable)")
    mode.add_argument("--per-aspiration", action="store_true",
                      help="Per-aspiration completion bands (create-aspiration from-self Phase D.5)")
    ap.add_argument("--apply", action="store_true", help="With --stage: write the slot")
    ap.add_argument("--override", metavar="WHY", help="With --gate: pass anyway, logging WHY")
    args = ap.parse_args()
    if args.apply and not args.stage:
        ap.error("--apply only means something with --stage")
    if args.override is not None and not (args.gate and args.override.strip()):
        ap.error("--override needs --gate and a non-empty justification")

    if args.stage:
        return _stage(args.apply)
    if args.gate:
        return _gate(args.gate, args.override)
    if args.per_aspiration:
        print(json.dumps(per_aspiration(_load_all_active()), ensure_ascii=False))
        return 0

    snap = compute_snapshot()
    if args.write:
        snap[STAMP_FIELD] = snap["computed_at"]
    print(json.dumps(snap, ensure_ascii=False))

    if args.write:
        if _write_slot(snap) != 0:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
