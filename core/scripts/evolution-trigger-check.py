#!/usr/bin/env python3
"""evolution-trigger-check.py -- compute the performance-based evolution triggers that have data.

  evolution-trigger-check.sh [--exploration] [--json]

Reads the trigger definitions (core/config/evolution-triggers.yaml), the trigger state
(world-cat.sh evolution-triggers.yaml; missing = the definitions' initial_state) and the
resolved + archived pipeline records with a CONFIRMED or CORRECTED outcome
(pipeline-read.sh --stage resolved / --stage archived), grouped by category in
outcome_date order. Then, per category:

  accuracy_drop       last window_size records' accuracy minus the category's whole-history
                      accuracy, in points; fires at or below threshold (needs window_size records)
  consecutive_losses  the trailing run of CORRECTED records; fires at or above threshold

--exploration skips both (exploration goals are shielded from negative triggers). A trigger
whose state carries last_fired_session within cooldown_sessions of the current
session_count (aspirations-read.sh --meta) is listed as cooling, not fired. Three
performance triggers have no data source and are reported as not_computable, never as
clear. Read-only: it writes no state. Always exits 0 (2 on bad arguments); an unreadable
pipeline fires nothing and says so.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402

DEFS = SCRIPTS.parent / "config" / "evolution-triggers.yaml"
NOT_COMPUTABLE = {
    "pattern_divergence": "no claimed-accuracy field on pattern signatures",
    "stale_strategy": "no per-session accuracy history in any store",
    "context_retrieval_ineffectiveness": "no gap-frequency or usefulness data in any store",
}


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(bash_cmd(SCRIPTS / script, *args), capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess([script], 124, "", str(e))


def _json(r: subprocess.CompletedProcess):
    if r.returncode:
        return None
    try:
        return json.loads(r.stdout)
    except (ValueError, TypeError):
        return None


def load_records(run) -> list | None:
    out = []
    for stage in ("resolved", "archived"):
        items = _json(run("pipeline-read.sh", "--stage", stage))
        if not isinstance(items, list):
            return None
        out += [r for r in items if isinstance(r, dict) and r.get("category")
                and r.get("outcome") in ("CONFIRMED", "CORRECTED")]
    return out


def by_category(records: list) -> dict:
    groups: dict = {}
    for r in sorted(records, key=lambda r: str(r.get("outcome_date") or "")):
        groups.setdefault(r["category"], []).append(r["outcome"])
    return groups


def evaluate(groups: dict, defs: dict) -> list:
    fired = []
    ad, cl = defs.get("accuracy_drop", {}), defs.get("consecutive_losses", {})
    win, ad_thr, cl_thr = int(ad.get("window_size", 10)), float(ad.get("threshold", -10)), int(cl.get("threshold", 3))
    for cat, outs in sorted(groups.items()):
        if len(outs) >= win:
            whole = 100.0 * outs.count("CONFIRMED") / len(outs)
            recent = 100.0 * outs[-win:].count("CONFIRMED") / win
            drop = round(recent - whole, 1)
            if drop <= ad_thr:
                fired.append({"trigger": "accuracy_drop", "category": cat, "value": drop, "threshold": ad_thr})
        run_len = 0
        for o in reversed(outs):
            if o != "CORRECTED":
                break
            run_len += 1
        if run_len >= cl_thr:
            fired.append({"trigger": "consecutive_losses", "category": cat, "value": run_len, "threshold": cl_thr})
    return fired


def check(exploration: bool = False, run=_run, defs_path: Path = DEFS) -> dict:
    doc = yaml.safe_load(defs_path.read_text(encoding="utf-8")) or {}
    defs = doc.get("triggers") or {}
    out = {"fired": [], "cooling": [], "clear": [], "not_computable": dict(NOT_COMPUTABLE),
           "skipped_exploration": exploration, "session_count": None, "categories": 0, "error": None}
    if exploration:
        return out
    st = run("world-cat.sh", "evolution-triggers.yaml")
    state = None
    if st.returncode == 0:
        try:
            state = yaml.safe_load(st.stdout)
        except yaml.YAMLError:
            state = None
    state_triggers = ((state or doc.get("initial_state") or {}).get("triggers") or {})
    meta = _json(run("aspirations-read.sh", "--meta"))
    for obj in (meta, meta.get("meta") if isinstance(meta, dict) else None):
        if isinstance(obj, dict) and isinstance(obj.get("session_count"), int):
            out["session_count"] = obj["session_count"]
            break
    records = load_records(run)
    if records is None:
        out["error"] = "pipeline unreadable: nothing fired"
        return out
    groups = by_category(records)
    out["categories"] = len(groups)
    for f in evaluate(groups, defs):
        last = (state_triggers.get(f["trigger"]) or {}).get("last_fired_session")
        cool = int(defs.get(f["trigger"], {}).get("cooldown_sessions", 0))
        if isinstance(last, int) and out["session_count"] is not None and out["session_count"] - last < cool:
            out["cooling"].append(dict(f, last_fired_session=last))
        else:
            out["fired"].append(f)
    hit = {f["trigger"] for f in out["fired"] + out["cooling"]}
    out["clear"] = [t for t in ("accuracy_drop", "consecutive_losses") if t not in hit]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--exploration", action="store_true")
    ap.add_argument("--json", action="store_true", help="print only the JSON")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    out = check(args.exploration)
    if not args.json:
        if out["skipped_exploration"]:
            print("▸ Evolution triggers: SKIPPED (exploration mode — shielded from negative triggers)")
        elif out["error"]:
            print(f"▸ Evolution triggers: {out['error']}")
        else:
            fmt = lambda xs: "[" + ", ".join(f"{x['trigger']}:{x['category']}" for x in xs) + "]"  # noqa: E731
            print(f"▸ Evolution triggers: fired={fmt(out['fired'])} cooling={fmt(out['cooling'])} "
                  f"clear={out['clear']} not_computable={len(out['not_computable'])} "
                  f"({out['categories']} categories)")
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
