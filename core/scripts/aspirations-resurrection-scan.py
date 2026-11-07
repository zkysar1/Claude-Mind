#!/usr/bin/env python3
"""Read-only detector for RESURRECTED aspirations in the live store — the
/verify-learning half of the fix whose remedy is the daemon archive_sweep
reconcile (goal-completion audit, 2026-08-16). Same predicate, one source:
core/scripts/_aspirations_resurrection.py.

Reads the live store and the archive THROUGH THE DAEMON (aspirations-read.sh
--active / --archive), never the local mirror directly, so the verdict is
about the authoritative state. Prints a one-line PASS/FAIL/SKIP and, with
--json, the machine-readable finding list.

  PASS  no live aspiration carries a goal the archive already dispositioned
  FAIL  N resurrected aspirations — a stale-fence union re-added a retired
        record; read each (an ACTIVE one with claimed or open work has a
        suspect archive row, not a stale copy), then for a pristine copy run
        `aspirations-archive.sh` (the reconcile) and check which box holds a
        stale live file. Also FAIL: a wholesale pairing with no work since the
        archive row, or a goal id open in two live aspirations (g-306-627)
  SKIP  a store could not be read (daemon down / no bound agent) — an
        unreadable population is NOT a clean one

Exit codes: 0 PASS, 1 FAIL, 2 SKIP (so a wrapper can act on it) — pass
--exit-zero to always exit 0 when only the text verdict is wanted.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, List, Optional

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import _aspirations_resurrection as _resurrection  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  # guard-580/581: resolved BASH + posix path


def _read(flag: str, source: str, timeout: float) -> Optional[List[Any]]:
    """The store's aspirations, or None when the READ FAILED (timeout, wrapper error, empty or
    unparsable output). [] means the store was read and holds none: a failure is not an empty
    store, and conflating them printed PASS over a failed archive read (g-306-633 F-B)."""
    cmd = bash_cmd(_HERE / "aspirations-read.sh", flag, "--source", source)
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    try:
        data = json.loads(out.stdout)
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict):
        data = data.get("aspirations") or []
    return data if isinstance(data, list) else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--exit-zero", action="store_true")
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args(argv)

    live = _read("--active", args.source, args.timeout)
    archive = _read("--archive", args.source, args.timeout)
    failed = [name for name, got in (("live", live), ("archive", archive)) if got is None]
    live, archive = live or [], archive or []
    rc = 0
    if failed or (not live and not archive):
        which = (" and ".join(failed) if failed else "live and archive")
        verdict = (f"SKIP: aspirations-read.sh returned nothing for {which} "
                   "(daemon down or no bound agent) — an unreadable population is "
                   "NOT a clean one; re-run when the daemon is up")
        found: List[dict] = []
        guarded: List[dict] = []
        dups: List[dict] = []
        in_both: List[dict] = []
        rc = 2
    else:
        found = _resurrection.find_resurrected(live, archive)
        guarded = _resurrection.find_guarded(live, archive)
        dups = _resurrection.find_duplicate_homes(live)
        arch_by_id = _resurrection.archive_by_id(archive)
        in_both = [{"asp_id": a.get("id"), "live_status": a.get("status"),
                    "arch_status": arch_by_id[a.get("id")].get("status")}
                   for a in live if isinstance(a, dict) and a.get("id") in arch_by_id]
        problems: List[str] = []
        if found:
            ids = ", ".join(
                f"{f['asp_id']}[{','.join(f['goal_ids'])}]"
                + ("" if f["would_rearchive"] else "(kept live: post-archive work)")
                for f in found)
            problems.append(
                f"{len(found)} RESURRECTED aspiration(s) live — the archive already holds them "
                f"terminal but a stale-fence union re-added a pristine copy: {ids}. Read each "
                f"before acting: a stale copy is PRISTINE, so a listed aspiration that is ACTIVE "
                f"with claimed or open work has a suspect archive row (a force-complete), and the "
                f"sweep would re-disposition live work — revert that row's cause, do not sweep. "
                f"Only for a pristine copy, run `bash core/scripts/aspirations-archive.sh` "
                f"(archive_sweep reconciles from the archive record) and find the box holding the "
                f"stale live file (rb-8064, g-306-627)")
        for g in (x for x in guarded if x["guard"] == "wholesale-pristine"):
            problems.append(
                f"WHOLESALE {g['asp_id']}: {g['pair_count']} open goals pair with an archive row "
                f"({g['arch_status']} {g['stamp'] or 'undated'}) — more than a stale copy carries "
                f"({_resurrection.WHOLESALE_PAIR_LIMIT}) and no work since the row; the sweep "
                f"refuses it, so a person decides: re-run complete/retire to re-archive, or reopen")
        if dups:
            shown = ", ".join(f"{d['goal_id']}[{'+'.join(d['aspirations'])}]" for d in dups[:8])
            problems.append(
                f"DUPLICATE HOMES: {len(dups)} goal id(s) are open in two live aspirations "
                f"({shown}{' ...' if len(dups) > 8 else ''}) — a union merge kept both a re-home's "
                f"copy and a stale source, and every census and the selector count them twice. "
                f"Settle each with the rehome-goal endpoint (the stale address becomes a "
                f"superseded pointer), never by deleting a copy (g-306-627)")
        if problems:
            verdict = "FAIL: " + " | ".join(problems)
            rc = 1
        else:
            both = ", ".join(f"{b['asp_id']} (live {b['live_status']}, archive {b['arch_status']})"
                             for b in in_both) or "none"
            note = "; ".join(
                f"{g['asp_id']} GUARDED {g['guard']}: {g['pair_count']} pair(s) with the "
                f"{g['arch_status']} {g['stamp'] or 'undated'} row, "
                f"{'; '.join(g['life']) or 'no work since the row'}, "
                f"{len(g['kept_recurring'])} monitor(s) kept — the sweep leaves it alone"
                for g in guarded)
            verdict = (f"PASS: no resurrected aspiration in the live store "
                       f"({len(live)} live vs {len(archive)} archived ids; in both: {both})"
                       + (f". {note}" if note else "")
                       + ". PASS means no non-terminal resurrected goal pair and no duplicate "
                         "open home, not that no closed lane is live (rb-100340)")
    if args.json:
        print(json.dumps({"verdict": verdict.split(":", 1)[0], "live": len(live),
                          "archive": len(archive), "resurrected": found, "guarded": guarded,
                          "duplicate_homes": dups, "in_both": in_both}))
    else:
        print(verdict)
    return 0 if args.exit_zero else rc


if __name__ == "__main__":
    sys.exit(main())
