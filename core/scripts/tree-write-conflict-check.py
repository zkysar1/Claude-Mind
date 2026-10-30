#!/usr/bin/env python3
"""tree-write-conflict-check.py — report NEW tree-write fence conflicts, once each.

WHY THIS LANE EXISTS (g-115-3730). tree_write_fence.py appends one row to
agents/<agent>/session/tree-write-conflicts.jsonl for every DIVERGED verdict: a
tree node changed on disk between this session's last observation and its next
edit. The ledger exists because the stderr banner alone is not durable (guard-772:
a warning written only to stderr is invisible when the command runs inside a
backgrounded subprocess). Until this lane nothing read the ledger. Measured
2026-10-29: `grep -rln tree-write-conflicts core/scripts .claude mind_api` named
the writer and its two test files and nothing else, so the durable channel built
to cover the unreliable one had no consumer.

WHAT IT DOES. Reads the bound agent's ledger, reports every row it has not
reported before, and with --apply remembers them. "Remembers" is a set of row
digests in tree-write-conflicts.watermark beside the ledger, not an offset or a
timestamp: a digest set survives truncation, rotation, replacement and a clock
step, where an offset silently skips rows and a timestamp silently drops a row
written in the same second. Digests of rows no longer in the file are pruned on
every apply, so the set cannot outgrow the ledger. Without --apply nothing is
remembered, so a manual or test run never swallows a finding.

WHICH ROWS COUNT. Only rows that name a hash `scheme`. Before g-306-488 the fence
hashed the raw file and logged a false DIVERGED when Layer A (tree-sync-check)
rewrote its own front-matter lines between an Edit's two hooks. Those rows carry
no scheme and no other field tells them from a real conflict, so they are COUNTED
(`legacy_unverified`, every run, as the state of the file) and never reported. Any
scheme is trusted, not only the current one, so a box on newer fence code is not
blinded by an older reader.

DECISIONS THE GOAL ASKED FOR, STATED SO THEY ARE NOT ASSUMED:
  * No board post per conflict. The row names the detecting agent and the node but
    not the other writer, so a post could not reach the one writer it was meant to
    inform. DIVERGED is raised on the session that is about to write from a stale
    view, and the PreToolUse payload has already told that session in-session
    (measured in g-306-488), so the other writer's text is on disk until that
    session acts. A post per row is fleet noise on a signal handled at the source.
  * No automatic Investigate goal. A DIVERGED row proves a write landed in between,
    not that anything was lost. The loop re-reads each named node and files a goal
    (and posts the finding) only when text is missing: see `remedy`.
  * Scope is the box this runs on. The ledger is per agent and per box, and the
    precheck battery runs where the agent's loop runs, so a ledger written on a
    worker box is not read here.

LIVENESS EVIDENCE. A reader that reports zero cannot tell a quiet fence from an
inert one (g-115-3720: the fence shipped green and recorded nothing for 18 hours),
so the report carries `fence.baselines` and `fence.newest_baseline_at`. A count of
0 on a box that edits tree nodes is the finding; it is informational here and not
`failed`, because a fresh box legitimately has none.

Exit code is ALWAYS 0 (the loop must never block on a detector). Findings travel in
`new_diverged`; anything this lane could not do lands in `failed`, which the
always-run battery treats as both a finding and an error, so a half-working lane
is never reported as clean (guard-4093).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

SELF = Path(__file__).resolve().parent
sys.path.insert(0, str(SELF))

WATERMARK_NAME = "tree-write-conflicts.watermark"
BASELINES_NAME = "tree-write-baselines"   # == the directory tree_write_fence._default_paths returns
MAX_LISTED = 20
CONFLICT_FIELDS = ("path", "ts", "agent", "observed_at", "baseline_sha256",
                   "live_sha256", "scheme")

REMEDY = (
    "For each node in `nodes`: Read it whole and confirm BOTH writers' text is "
    "present, the text the logging session meant to add and what was on disk when "
    "it started (the window between the row's observed_at and ts). The row proves a "
    "write landed in between, not that anything was lost. If text is missing, "
    "restore it (the .history store does NOT version tree node bodies, see "
    "core/config/conventions/history.md; use the sync backend's own versions) and "
    "file an Investigate goal naming the node. If nothing is missing the row is "
    "dispositioned: no goal, no board post. fence.baselines == 0 on a box that edits "
    "tree nodes means the fence is inert: that is a defect, file it."
)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _resolve(ledger_arg):
    """Return (ledger, baselines_dir, error). An unresolved path is an ERROR, never
    an empty ledger: an unbound agent and a quiet fence both produce 'no rows'."""
    if ledger_arg:
        led = Path(ledger_arg)
        return led, led.parent / BASELINES_NAME, None
    try:
        import tree_write_fence as fence
        store, led = fence._default_paths()
    except Exception as exc:
        return None, None, (f"cannot import the fence to resolve the ledger: "
                            f"{exc.__class__.__name__}: {exc}")
    if led is None or store is None:
        return None, None, ("no agent bound: the fence's _default_paths returned no "
                            "ledger path")
    led = Path(led)
    if not led.is_absolute():
        return None, None, f"resolved ledger path {led} is not absolute: agent dir unresolved"
    return led, Path(store), None


def _digest(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()[:16]


def _load_seen(path: Path):
    """Return (set of digests, problem or None). Unreadable == nothing remembered, so
    every row is re-reported: the safe direction for a detector."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set(), None
    except Exception as exc:
        return set(), (f"{path.name} unreadable ({exc.__class__.__name__}): every row "
                       f"is re-reported until the next --apply rewrites it")
    seen = data.get("seen") if isinstance(data, dict) else None
    if not isinstance(seen, list):
        return set(), (f"{path.name} has no 'seen' list: every row is re-reported "
                       f"until the next --apply rewrites it")
    return {s for s in seen if isinstance(s, str)}, None


def _write_seen(path: Path, digests) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"seen": sorted(set(digests)), "updated": _now()}),
                   encoding="utf-8")
    os.replace(tmp, path)


def _fence_state(store: Path) -> dict:
    out = {"baselines_dir": str(store), "present": False, "baselines": 0,
           "newest_baseline_at": None}
    newest = 0.0
    try:
        with os.scandir(store) as it:
            for entry in it:
                if entry.is_file():
                    out["baselines"] += 1
                    newest = max(newest, entry.stat().st_mtime)
        out["present"] = True
    except FileNotFoundError:
        return out
    except Exception as exc:
        out["error"] = f"{exc.__class__.__name__}: {exc}"
        return out
    if newest:
        out["newest_baseline_at"] = datetime.fromtimestamp(
            newest, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return out


def _run(args, report) -> None:
    ledger, store, err = _resolve(args.ledger)
    if err:
        report["failed"].append(err)
        return
    report["ledger"] = str(ledger)
    report["fence"] = _fence_state(store)
    report["ledger_present"] = ledger.is_file()
    if not report["ledger_present"]:
        return                                   # the fence creates the ledger lazily
    watermark = ledger.with_name(WATERMARK_NAME)
    seen, problem = _load_seen(watermark)
    if problem:
        report["failed"].append(problem)

    raw = ledger.read_bytes()
    report["ledger_bytes"] = len(raw)
    parts = raw.split(b"\n")
    parts.pop()          # b"" when the file ends in a newline, else an append in flight
    lines = [p.strip() for p in parts if p.strip()]

    digests, conflicts, rows_new, bad_new, legacy = [], [], 0, 0, 0
    for line in lines:
        d = _digest(line)
        digests.append(d)
        try:
            row = json.loads(line.decode("utf-8"))
            if not isinstance(row, dict):
                raise ValueError("not an object")
        except Exception:
            if d not in seen:
                bad_new += 1
            continue
        diverged = row.get("verdict") == "DIVERGED"
        if diverged and not row.get("scheme"):
            legacy += 1
            continue
        if d in seen:
            continue
        rows_new += 1
        if diverged:
            conflicts.append(row)

    if bad_new:
        report["failed"].append(f"{bad_new} unparseable ledger row(s) not seen before")
    report["rows_new"] = rows_new
    report["new_diverged"] = len(conflicts)
    report["nodes"] = sorted({str(c.get("path")) for c in conflicts})
    report["conflicts"] = [{k: c.get(k) for k in CONFLICT_FIELDS}
                           for c in conflicts[:MAX_LISTED]]
    report["legacy_unverified"] = legacy
    report["marked_seen"] = False
    if args.apply:
        try:
            _write_seen(watermark, digests)
            report["marked_seen"] = True
        except Exception as exc:
            report["failed"].append(
                f"could not write {watermark.name} ({exc.__class__.__name__}): the "
                f"rows above will be reported again next run")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true",
                    help="accepted for battery uniformity; the output is always JSON")
    ap.add_argument("--apply", action="store_true",
                    help="remember the rows reported so they are not reported again")
    ap.add_argument("--ledger", metavar="PATH", default=None,
                    help="read this ledger instead of the bound agent's "
                         "(regression fixture)")
    args = ap.parse_args(argv)

    report = {"check": "tree-write-conflict",
              "mode": "apply" if args.apply else "dry_run",
              "checked_at": _now(), "new_diverged": 0, "nodes": [],
              "conflicts": [], "failed": []}
    try:
        _run(args, report)
    except Exception as exc:
        report["failed"].append(f"internal error: {exc.__class__.__name__}: {exc}")
    report["remedy"] = REMEDY
    print(json.dumps(report, ensure_ascii=False))
    return 0                                     # always 0: never block the loop


if __name__ == "__main__":
    raise SystemExit(main())
