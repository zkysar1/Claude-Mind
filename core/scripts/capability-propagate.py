#!/usr/bin/env python3
"""capability-propagate.py -- propagate a node's confidence up the tree and log each capability rise.

  capability-propagate.sh <node-key> [--dry-run] [--json]

Runs tree-propagate.sh <node-key>, classifies each capability change as a rise or a
fall by the competence order (_competence.COMPETENCE_MAPPING: EXPLORE < CALIBRATE <
EXPLOIT < MASTER), and appends one capability_unlock event per RISE to the evolution
log through evolution-log-append.sh, each with today's date. A fall is reported and
never logged as an unlock. It prints one "CAPABILITY UNLOCK: <key> -> <level>" line per
rise, then the JSON.

Why a script: every copy of this step captured the propagate output in a shell
variable (result=$(...)), which prints nothing, so the model could not see which
levels changed, and the copies disagreed on whether a fall counts and whether the
event carries a date. capability_unlock drives an evolution trigger
(core/config/evolution-triggers.yaml).

Fail-open, exit 0: a failed propagate is reported with its rc and nothing is logged.
--dry-run logs nothing. Exit 2 on bad arguments.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _competence import COMPETENCE_MAPPING  # noqa: E402  the level order has one source
from _runtime_bash import bash_cmd  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent


def _run(script: str, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(bash_cmd(SCRIPTS / script, *args), input=stdin,
                          capture_output=True, text=True, timeout=300)


def direction(old, new) -> str:
    o, n = COMPETENCE_MAPPING.get(str(old)), COMPETENCE_MAPPING.get(str(new))
    if o is None or n is None:
        return "unranked"
    return "rise" if n > o else "fall" if n < o else "same"


def propagate(key: str, dry_run: bool = False, run=_run, today: str | None = None) -> dict:
    res = run("tree-propagate.sh", key)
    out = {"source_node": key, "ancestors_updated": [], "capability_changes": [],
           "unlocks": [], "unlocks_logged": 0, "log_errors": [], "propagate_rc": res.returncode}
    if res.returncode:
        out["error"] = (res.stderr or res.stdout or "").strip()[-300:]
        return out
    try:
        data = json.loads(res.stdout)
    except (json.JSONDecodeError, TypeError):
        out["error"] = f"propagate output is not JSON ({len(res.stdout or '')} bytes)"
        return out
    out["ancestors_updated"] = data.get("ancestors_updated") or []
    for ch in data.get("capability_changes") or []:
        ch = dict(ch, direction=direction(ch.get("old_level"), ch.get("new_level")))
        out["capability_changes"].append(ch)
        if ch["direction"] != "rise":
            continue
        out["unlocks"].append({"key": ch.get("key"), "new_level": ch.get("new_level")})
        if dry_run:
            continue
        event = {"date": today or date.today().isoformat(), "event": "capability_unlock",
                 "details": f"{ch.get('key')} upgraded from {ch.get('old_level')} to {ch.get('new_level')}"}
        logged = run("evolution-log-append.sh", stdin=json.dumps(event))
        if logged.returncode:
            out["log_errors"].append({"key": ch.get("key"), "rc": logged.returncode,
                                      "tail": (logged.stderr or logged.stdout or "").strip()[-200:]})
        else:
            out["unlocks_logged"] += 1
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("key")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true", help="print only the JSON")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    out = propagate(args.key, args.dry_run)
    if not args.json:
        if out["propagate_rc"] or out.get("error"):
            print(f"▸ propagate failed (rc={out['propagate_rc']}): {out.get('error', '')}; nothing logged")
        for u in out["unlocks"]:
            print(f"CAPABILITY UNLOCK: {u['key']} → {u['new_level']}")
        falls = [c for c in out["capability_changes"] if c["direction"] != "rise"]
        for c in falls:
            print(f"▸ capability {c['direction']}: {c.get('key')} {c.get('old_level')} → {c.get('new_level')} (not an unlock)")
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
