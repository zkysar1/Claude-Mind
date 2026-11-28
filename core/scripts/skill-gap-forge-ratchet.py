#!/usr/bin/env python3
"""skill-gap-forge-ratchet.py — advisory drift check with baseline ratchet for forge claims
(g-115-3104). Wired into /verify-learning beside the forged-skill tagging audit.

WHAT IT COUNTS: the STORE-scope findings of audit-skill-gap-forge-claims.py, run on the live stores: a
forged skill whose gap_ref names no gap (DANGLING REF), a gap whose forged_into names no registry row, and a
forged gap no registry row names (both PHANTOM FORGE). skill-gaps.yaml and forged-skills.yaml alone decide
those, so every box reads the same number. The detector exits 1 on any finding and the stores can carry a
backlog of them (30 at the seeding), so wiring the detector as a pass/fail check would fail every
/verify-learning run until the backlog drains. This ratchet is the reporting form (guard-1426): the count may
shrink and never grow, and a growth prints REGRESSED. The backlog is the repair the goal records; do not
weaken the detector to quiet a non-zero count.

WHAT IT REPORTS AND NEVER COMPARES: a finding about a BODY depends on this box. A body its tree lacks that a
worker ref carries is PENDING DELIVERY (the forge is days old and the reducer has not merged it); a body no
worker ref carries is a missing body; a body here that git does not track is an UNTRACKED BODY (g-115-2373).
They print under "not ratcheted" and never move the floor, because a floor is the lowest reading any box ever
took, and the stores land in seconds while a SKILL.md lands through git on a throttle (audit-baselines.md,
DIFFERENT PER BOX). A registry row with no body is graded by the ghost check of /verify-learning, and the
detector still exits 1 on a missing or untracked body. A forge younger than one fetch interval, whose worker
ref this box has not fetched yet, reads as a missing body until the ref arrives.

RECORDS ONLY WHAT LANDED: while the detector or this file differs from origin/main the verdict is UNLANDED: the
reading is printed and nothing is written. A box that records from code its peers do not carry sinks the
shared floor and pins every un-upgraded peer at REGRESSED (audit-baselines.md, guard-6633). The floor this key
carried on 2026-11-24 was recorded 36 s before the code that measured it was committed.

Per core/config/conventions/audit-baselines.md. Exit 0 always unless
VERIFY_LEARNING_DRIFT_HARD_GATE=1 (then 1 on REGRESSED). Exit 2: an input could not be read, the
scan was empty, or the baseline file could not be written (never a vacuous zero).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
from _paths import META_DIR, WORLD_DIR, PROJECT_ROOT  # type: ignore  # noqa: E402
from _fileops import locked_modify_yaml  # type: ignore  # noqa: E402

BASELINES_PATH = Path(META_DIR) / "audit-baselines.yaml"
KEY = "skill_gap_forge_claims"
# The measuring code: a box records only while both files are the bytes at origin/main.
MEASURING_FILES = ("core/scripts/audit-skill-gap-forge-claims.py", "core/scripts/skill-gap-forge-ratchet.py")

_spec = importlib.util.spec_from_file_location("audit_skill_gap_forge_claims",
                                               _HERE / "audit-skill-gap-forge-claims.py")
_detector = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_detector)


def _measure() -> dict:
    """Run the detector's own audit on the live stores; the ratchet reuses it, never re-implements it ().
    total is the STORE-scope findings alone: every box reads those alike, so only they may meet a shared
    floor. The BOX-scope findings depend on this box's tree and refs and are reported beside it."""
    skills_dir = Path(PROJECT_ROOT) / ".claude" / "skills"
    exists = lambda n: (skills_dir / n / "SKILL.md").is_file()  # noqa: E731
    findings, counts = _detector.audit_live(_detector._load(Path(META_DIR) / "skill-gaps.yaml"),
                                            _detector._load(Path(WORLD_DIR) / "forged-skills.yaml"),
                                            exists, PROJECT_ROOT)
    store = [f for f in findings if f.scope == _detector.STORE]
    box = [f for f in findings if f.scope == _detector.BOX]
    kind = lambda group, label: sum(f.startswith(label) for f in group)  # noqa: E731
    return {"total": len(store),
            "breakdown": {"phantom_forge": kind(store, "PHANTOM FORGE"), "dangling_ref": kind(store, "DANGLING REF")},
            "reported_only": {"body_missing": kind(box, "PHANTOM FORGE"),
                              "pending_delivery": kind(box, _detector.PENDING),
                              "untracked_body": kind(box, "UNTRACKED BODY")},
            "counts": counts}


def _read_prior():
    """The stored baseline, or None when there is none or it cannot be read (reporting only; never a verdict)."""
    try:
        import yaml  # type: ignore
        if BASELINES_PATH.is_file():
            return ((yaml.safe_load(BASELINES_PATH.read_text(encoding="utf-8")) or {}).get(KEY) or {}).get("baseline")
    except Exception:
        pass
    return None


def _unlanded(root=None) -> list:
    """Why this box may not record: one entry per measuring file whose bytes are not the bytes at origin/main
    (an empty list = landed). Unreadable counts as unlanded, never as landed."""
    root = Path(root or PROJECT_ROOT)

    def git(*args):
        return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, timeout=60)
    reasons = []
    try:
        for rel in MEASURING_FILES:
            here = git("hash-object", "--", rel)
            there = git("rev-parse", "--verify", "-q", f"origin/main:{rel}")
            if here.returncode != 0:
                reasons.append(f"{rel} is unreadable here")
            elif there.returncode != 0:
                reasons.append(f"{rel} is not readable at origin/main")
            elif here.stdout.strip() != there.stdout.strip():
                reasons.append(f"{rel} differs from origin/main")
    except (OSError, subprocess.SubprocessError) as e:
        return [f"git could not compare with origin/main: {e}"]
    return reasons


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="Emit JSON")
    ap.add_argument("--dry-run", action="store_true",
                    help="Compute and report without touching the baseline file")
    args = ap.parse_args(argv)

    try:
        current = _measure()
    except RuntimeError as e:  # git could not list .claude/skills: an unmeasured axis is never a zero
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    if not current["counts"]["gaps"] or not current["counts"]["skills"]:
        print(f"ERROR: nothing scanned ({current['counts']}); an empty scan is not a zero",
              file=sys.stderr)
        return 2

    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    captured: dict = {}

    def _modify(baselines):
        # The prior baseline is read INSIDE the lock so the verdict and the committed value agree.
        if not isinstance(baselines, dict):
            baselines = {}
        entry = baselines.get(KEY) or {}
        prior, cur = entry.get("baseline"), current["total"]
        if prior is None:
            verdict, new_baseline = "seeded", cur
            message = f"Seeded baseline at {cur} forge-claim finding(s). Future runs compare against it."
        elif cur > prior:
            verdict, new_baseline = "regressed", prior  # never raise the baseline
            message = (f"WARN: forge-claim findings grew from baseline {prior} to {cur} (+{cur - prior}). "
                       "A gap marked forged that no forged skill names suppresses every re-forge, and a "
                       "forged skill naming no gap lets evolve Step 9 file a duplicate forge goal. Run "
                       "`py -3 core/scripts/audit-skill-gap-forge-claims.py` for the list (g-115-3104).")
        elif cur < prior:
            verdict, new_baseline = "ratcheted", cur
            message = f"OK: forge-claim findings shrank from baseline {prior} to {cur} (-{prior - cur}). Baseline lowered."
        else:
            verdict, new_baseline = "stable", prior
            message = f"OK: forge-claim findings stable at baseline {cur}."
        history = entry.get("history") or []
        history.append({"recorded_at": now_iso, "drift_total": cur, "verdict": verdict,
                        "breakdown": dict(current["breakdown"])})
        baselines[KEY] = {"baseline": new_baseline, "last_recorded": now_iso,
                          "last_verdict": verdict, "history": history[-50:]}
        captured.update(verdict=verdict, new_baseline=new_baseline, message=message)
        return baselines

    unlanded = [] if args.dry_run else _unlanded()
    if args.dry_run or unlanded:
        prior = _read_prior()
        if args.dry_run:
            captured.update(verdict="dry-run", new_baseline=prior,
                            message=f"current={current['total']} prior_baseline={prior} (no write)")
        else:
            captured.update(verdict="unlanded", new_baseline=prior,
                            message=(f"current={current['total']} prior_baseline={prior}; nothing recorded because "
                                     + "; ".join(unlanded) + ". A box that records from code its peers do not "
                                     "carry sinks the shared floor and pins them at REGRESSED; run again once "
                                     "this code is at origin/main."))
    else:
        try:
            locked_modify_yaml(BASELINES_PATH, _modify, initial={})
        except Exception as e:
            print(f"WARN: could not persist baseline to {BASELINES_PATH}: {e}", file=sys.stderr)
            # OVERWRITE, never setdefault: _modify already filled `captured` before the write failed,
            # and the computed verdict did not take effect.
            computed = captured.get("verdict")
            captured.update(verdict="error", new_baseline=None,
                            message=f"baseline operation FAILED and nothing was persisted: {e}"
                                    + (f" (the computed verdict was '{computed}' — it did NOT take effect)" if computed else ""))

    result = {"verdict": captured["verdict"], "baseline": captured["new_baseline"],
              "current": current, "message": captured["message"]}
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"[skill-gap-forge-ratchet] {captured['verdict'].upper()}: {captured['message']}")
        print(f"  breakdown: {current['breakdown']} over {current['counts']}")
        print(f"  not ratcheted (this box's tree and refs decide them): {current.get('reported_only', {})}")

    if captured["verdict"] == "error":
        return 2
    if os.environ.get("VERIFY_LEARNING_DRIFT_HARD_GATE") == "1":
        return 1 if captured["verdict"] == "regressed" else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
