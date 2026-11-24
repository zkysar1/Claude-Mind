#!/usr/bin/env python3
"""skill-gap-forge-ratchet.py — advisory drift check with baseline ratchet for forge claims
(g-115-3104). Wired into /verify-learning beside the forged-skill tagging audit.

WHAT IT COUNTS: the findings of audit-skill-gap-forge-claims.py, run on the live stores. A
PHANTOM FORGE is a gap marked forged whose artifact is missing; a DANGLING REF is a forged skill
whose gap_ref names no gap. The detector exits 1 on any finding and the stores already carry a
backlog of them (30 at the seeding, 26 phantom forges and 4 dangling refs), so wiring the
detector as a pass/fail check would fail every /verify-learning run until the backlog drains.
This ratchet is the reporting form (guard-1426): the count may shrink and never grow, and a
growth prints REGRESSED. The backlog is the repair the goal records; do not weaken the detector
to quiet a non-zero count.

KNOWN LIMIT: skill-gaps.yaml lives in the own-cloud meta store and lands in seconds, while a
SKILL.md lands through git on a push throttle. A forge made on another box can therefore read as
a phantom here for a short while. That reads as a one-off REGRESSED and clears when the push
lands; the baseline never rose, so nothing needs undoing.

Per core/config/conventions/audit-baselines.md. Exit 0 always unless
VERIFY_LEARNING_DRIFT_HARD_GATE=1 (then 1 on REGRESSED). Exit 2: an input could not be read, the
scan was empty, or the baseline file could not be written (never a vacuous zero).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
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

_spec = importlib.util.spec_from_file_location("audit_skill_gap_forge_claims",
                                               _HERE / "audit-skill-gap-forge-claims.py")
_detector = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_detector)


def _measure() -> dict:
    """Run the detector's own audit on the live stores; the ratchet reuses it, never re-implements it."""
    skills_dir = Path(PROJECT_ROOT) / ".claude" / "skills"
    findings, counts = _detector.audit(
        _detector._load(Path(META_DIR) / "skill-gaps.yaml"),
        _detector._load(Path(WORLD_DIR) / "forged-skills.yaml"),
        lambda n: (skills_dir / n / "SKILL.md").is_file())
    breakdown = {"phantom_forge": sum(f.startswith("PHANTOM FORGE") for f in findings),
                 "dangling_ref": sum(f.startswith("DANGLING REF") for f in findings)}
    return {"total": len(findings), "breakdown": breakdown, "counts": counts}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="Emit JSON")
    ap.add_argument("--dry-run", action="store_true",
                    help="Compute and report without touching the baseline file")
    args = ap.parse_args(argv)

    current = _measure()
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
                       "A gap marked forged without its artifact suppresses every re-forge. Run "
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

    if args.dry_run:
        prior = None
        try:
            import yaml  # type: ignore
            if BASELINES_PATH.is_file():
                prior = ((yaml.safe_load(BASELINES_PATH.read_text(encoding="utf-8")) or {}).get(KEY) or {}).get("baseline")
        except Exception:
            prior = None
        captured.update(verdict="dry-run", new_baseline=prior,
                        message=f"current={current['total']} prior_baseline={prior} (no write)")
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

    if captured["verdict"] == "error":
        return 2
    if os.environ.get("VERIFY_LEARNING_DRIFT_HARD_GATE") == "1":
        return 1 if captured["verdict"] == "regressed" else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
