#!/usr/bin/env python3
"""Fill the memory_curation_candidates WM slot from the retrieval-utility report.

The learning gate's every-20-goals curation scan (run by learning-gate-cadence.py
from iteration-close.sh learning-gate; aspirations-learning-gate Phase 9.5b) had
the model run retrieval_utility_report.py on the reasoning bank and the
guardrails, read both reports whole, and write the counts plus the first 25 ids
of each list into the slot. The reports carry every id in `zero_hit_high_exposure` and
`never_retrieved`, which runs to thousands on a mature world, and the model
read them only to keep 25. This script runs the same report, through its own
CLI so the sidecar counters load exactly as before, and writes the slot.

ADVISORY ONLY. It surfaces candidates and never retires anything: a low
times_helpful is usually under-attestation, not zero value (guard-707).

The slot (overwritten):
  {"reasoning-bank": {"n_total", "n_tracked", "zero_hit_high_exposure_count",
                      "never_retrieved_count", "zero_hit_high_exposure": [first N],
                      "never_retrieved": [first N]},
   "guardrails": {...same...},
   "scanned_at": "<naive UTC iso>", "sample_cap": N}
A store whose report fails carries {"error": "..."} instead. When BOTH fail
the slot is left as it was, so a broken read cannot blank the last good scan.

Usage:
    bash core/scripts/memory-curation-scan.sh [--sample 25] [--dry-run]
Test hook: --world-dir DIR (where the two .jsonl stores live). Prints a short
JSON summary (counts only, never the id lists) and always exits 0.
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

STORES = ("reasoning-bank", "guardrails")
SLOT = "memory_curation_candidates"
DEFAULT_SAMPLE = 25
REPORT = SCRIPT_DIR / "retrieval_utility_report.py"


def run_report(store_path):
    proc = subprocess.run([sys.executable, str(REPORT), "--store", str(store_path)],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "report failed").strip()[-300:])
    return json.loads(proc.stdout)


def summarize(rep, cap):
    zh = list(rep.get("zero_hit_high_exposure") or [])
    nr = list(rep.get("never_retrieved") or [])
    return {
        "n_total": rep.get("n_total"),
        "n_tracked": rep.get("n_tracked"),
        "zero_hit_high_exposure_count": len(zh),
        "never_retrieved_count": len(nr),
        "zero_hit_high_exposure": zh[:cap],
        "never_retrieved": nr[:cap],
    }


def build_slot(world_dir, cap, report_fn=run_report, now=None):
    slot = {}
    for store in STORES:
        try:
            slot[store] = summarize(report_fn(Path(world_dir) / ("%s.jsonl" % store)), cap)
        except Exception as exc:
            slot[store] = {"error": str(exc)[:300]}
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    slot["scanned_at"] = now.strftime("%Y-%m-%dT%H:%M:%S")
    slot["sample_cap"] = cap
    return slot


def write_slot(slot):
    from _runtime_bash import bash_cmd
    proc = subprocess.run(bash_cmd("core/scripts/wm-set.sh", SLOT),
                          input=json.dumps(slot), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "wm-set failed").strip()[-300:])


def summary_of(slot):
    out = {}
    for store in STORES:
        s = slot.get(store) or {}
        out[store] = ({"error": s["error"]} if "error" in s else
                      {k: s.get(k) for k in ("n_total", "zero_hit_high_exposure_count",
                                             "never_retrieved_count")})
    return out


def main(argv=None, writer=write_slot):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample", type=int, default=DEFAULT_SAMPLE)
    ap.add_argument("--dry-run", action="store_true", help="build the slot, do not write it")
    ap.add_argument("--world-dir")
    args = ap.parse_args(argv)

    world_dir = args.world_dir
    if not world_dir:
        from _paths import WORLD_DIR
        world_dir = WORLD_DIR
    slot = build_slot(world_dir, max(0, args.sample))
    result = {"slot": SLOT, "stores": summary_of(slot), "scanned_at": slot["scanned_at"]}
    if all("error" in slot[s] for s in STORES):
        result.update(written=False, reason="both reports failed; slot left as it was")
    elif args.dry_run:
        result.update(written=False, reason="dry run")
    else:
        try:
            writer(slot)
            result["written"] = True
        except Exception as exc:
            result.update(written=False, reason="wm-set failed: %s" % str(exc)[:200])
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
