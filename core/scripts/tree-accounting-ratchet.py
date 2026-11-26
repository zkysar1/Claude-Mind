#!/usr/bin/env python3
"""tree-accounting-ratchet.py — the knowledge-tree accounting census as an advisory ratchet.

Runs ``tree-body-presence-audit.py --orphans-only`` (the canonical instrument; guard-5991
says never build a second one) and records ``tree_unaccounted_files`` in
meta/audit-baselines.yaml. The count is tree files that no index entry names and that are
not under ``.archive/``, not a receipt and not a retirement stub, plus index entries whose
body IS a stub and whose retirement the index does not record (no ``valid_to``). Each is
knowledge that retrieval cannot reach through the index
(g-115-8956). The floor shrinks as deliberate in-tree archives move into ``.archive/``;
the designed end state is 0, at which point any reading above it is a lost node.

A FRESH line names unaccounted files written in the audit's fresh window. That is
knowledge landing where retrieval cannot see it right now, and it can hide inside a
stable count (one archive moved out and one node lost read as net zero).

Beside it, ``tree_unlinked_files`` counts the archive, receipt and unaccounted files that
no registered body links (the audit's REACHABILITY): knowledge the index cannot lead a
reader to, wherever it sits (g-115-13179). It is seeded by its first reading and ratchets
to 0. It records nothing when a registered body could not be read (a link nobody saw
reads as unlinked), and it never trips the hard gate until it has matured
(audit-baselines.md). Its line puts the count before the verdict, never "] VERDICT:": the
verify-learning check matches that shape anywhere in the output, so this key's verdict
would answer for the census's.

Definition history of ``tree_unlinked_files`` (audit-baselines.md, "Correcting a baseline"):
2026-11-24, g-115-15245. The reach now passes through an archive or receipt that a registered
body reaches (a ledger links the rollup that holds its older lines, the rollup links each cut),
and a retirement stub is never listed wherever it sits. Under the earlier definition the cuts
read unlinked: 72 on the day it changed against 10 under this one, 61 files reached through a
followed archive and 1 stub dropped, none added. The floor only moves down, so the first box to
record under this definition lowers it, and a box still on the old code reads above that floor
until it takes this change.

Verdicts follow core/config/conventions/audit-baselines.md (seeded, stable, ratcheted,
regressed), plus ``skipped`` when the reading cannot be trusted: the audit failed, its
orphan block errored, or its registry baseline degraded to the lagging local mirror,
which makes every remotely-registered body read as unaccounted (a phantom RISE). A
skipped run records nothing (guard-2113).

Beside the census it runs ``world-delete --check``: files deleted on purpose
(world/deletions.jsonl) that the store holds again. That is printed, never folded into
the floor: a deleted file back in the store is a fixable danger, so it is loud instead
of ratcheted (rb-8533). A check that could not see says UNCHECKED, never clean. A box
with no own-cloud store says n/a: it records no delete and syncs none back.

Exit codes: 0 any verdict (advisory); 1 regressed AND VERIFY_LEARNING_DRIFT_HARD_GATE=1;
2 script error.
"""
import argparse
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
from _paths import META_DIR  # type: ignore  # noqa: E402
from _fileops import locked_modify_yaml  # type: ignore  # noqa: E402
from _ratchet_delta import box_name, describe, since_last_reading  # type: ignore  # noqa: E402

import yaml  # noqa: E402

KEY = "tree_unaccounted_files"
UNLINKED_KEY = "tree_unlinked_files"
UNLINKED_SHOWN = 10
AUDIT = _HERE / "tree-body-presence-audit.py"
DELETE_CHECK = _HERE / "world_delete.py"
BASELINES_PATH = Path(META_DIR) / "audit-baselines.yaml"


def _measure():
    """Run the audit's orphan half. Returns (reading, None), or (None, why it is untrusted)."""
    proc = subprocess.run([sys.executable, str(AUDIT), "--orphans-only", "--quiet"],
                          capture_output=True, text=True, encoding="utf-8", timeout=600)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        return None, f"the audit exited {proc.returncode}: {tail}"
    orph = json.loads(proc.stdout).get("orphans") or {}
    acct = orph.get("accounting")
    if orph.get("error") or not isinstance(acct, dict):
        return None, f"the orphan scan failed: {orph.get('error') or 'no accounting block'}"
    source = str(orph.get("registry_source") or "")
    if source.startswith("local (remote registry unreadable"):
        return None, f"the registry baseline degraded: {source}"
    reading = {
        "unaccounted": list(acct.get("unaccounted") or []),
        "registered_tombstone": list(acct.get("registered_tombstone") or []),
        "fresh": list(acct.get("fresh_unaccounted") or []),
        "fresh_hours": acct.get("fresh_hours"),
        "breakdown": {k: int(acct.get(k) or 0)
                      for k in ("tombstone", "receipt", "archive", "retired_key")},
    }
    reading["total"] = len(reading["unaccounted"]) + len(reading["registered_tombstone"])
    unlinked, unread = acct.get("unlinked"), int(acct.get("link_scan_unreadable") or 0)
    reading["unlinked"] = list(unlinked) if isinstance(unlinked, list) else []
    reading["unlinked_why"] = (
        "the audit reported no unlinked list" if not isinstance(unlinked, list)
        else f"{unread} registered body(ies) could not be read, so a link may be unseen"
        if unread else None)
    return reading, None


def _floor(baselines, key, total, host, now_iso, row=None):
    """One key's verdict against its one-way floor, recorded with a history row. Runs
    inside the baselines lock; returns the verdict, new baseline, message and since."""
    entry = baselines.get(key) or {}
    prior = entry.get("baseline")
    if prior is None:
        verdict, new_baseline = "seeded", total
        message = f"seeded the baseline at {total}"
    elif total > prior:
        verdict, new_baseline = "regressed", prior   # the floor never rises
        message = f"rose from the baseline {prior} to {total} (+{total - prior})"
    elif total < prior:
        verdict, new_baseline = "ratcheted", total
        message = f"fell from the baseline {prior} to {total} (-{prior - total})"
    else:
        verdict, new_baseline = "stable", prior
        message = f"stable at the baseline {total}"
    history = list(entry.get("history") or [])
    since = since_last_reading(history, total, host, now_iso)
    history.append({"recorded_at": now_iso, "drift_total": total, "verdict": verdict,
                    "hostname": host, **(row or {})})
    baselines[key] = {"baseline": new_baseline, "last_recorded": now_iso,
                      "last_verdict": verdict, "history": history[-50:]}
    return {"verdict": verdict, "new_baseline": new_baseline, "message": message,
            "since": since}


def _deletion_check():
    """world-delete --check --json, or a blind report saying why it gave none."""
    try:
        proc = subprocess.run([sys.executable, str(DELETE_CHECK), "--check", "--json"],
                              capture_output=True, text=True, encoding="utf-8", timeout=900)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"verdict": "blind", "why": f"the check did not run: {e}"}
    try:
        doc = json.loads(proc.stdout)
    except ValueError:
        doc = None
    if not isinstance(doc, dict) or "verdict" not in doc:
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        return {"verdict": "blind", "why": f"the check exited {proc.returncode} with no report: {tail}"}
    return doc


def _deletion_lines(doc):
    """The census's text lines for the deletion check."""
    if doc.get("verdict") == "n/a":
        return [f"deletion record: n/a ({doc.get('why')})"]
    if doc.get("verdict") == "clean":
        grace = (f"; {doc['in_grace']} inside the {doc.get('grace_minutes')}-min grace"
                 if doc.get("in_grace") else "")
        # After the first delete, a record missing from the store must not read as empty.
        absent = ("; the store holds no deletions.jsonl yet"
                  if doc.get("record_in_store") is False else "")
        return [f"deletion record: {doc.get('checked', 0)} recorded delete(s) checked in the "
                f"store, none back{grace}{absent}"]
    if doc.get("verdict") == "present":
        present = doc.get("present") or []
        same = sum(1 for p in present if p.get("archived_bytes"))
        lines = [f"DELETED BUT PRESENT: {len(present)} file(s) recorded deleted in "
                 f"world/deletions.jsonl are in the store again, {same} of them the archived "
                 f"bytes. Those are a stale copy pushed back: run world-delete on them again. "
                 f"Read any other: content someone meant to keep takes a restore row "
                 f"(world_delete.py RESTORE). File one Investigate naming them."]
        lines += [f"  {p.get('path')} (deleted as {p.get('id')} at {p.get('deleted_at')}Z; store "
                  f"copy last modified {p.get('last_modified')}; "
                  f"{'' if p.get('archived_bytes') else 'not provably '}the archived bytes)"
                  for p in present[:20]]
        if len(present) > 20:
            lines.append(f"  ... and {len(present) - 20} more (--json lists every one)")
        if doc.get("errors"):
            lines.append(f"  {len(doc['errors'])} more recorded path(s) went unanswered")
        return lines
    why = doc.get("why") or f"{len(doc.get('errors') or [])} HEAD(s) went unanswered"
    return [f"deletion record: UNCHECKED ({why}) -- blind, not clean"]


def _unlinked_lines(reading, link):
    """The census's text lines for tree_unlinked_files: count before verdict (see the
    module docstring), then the first UNLINKED_SHOWN files."""
    if link["verdict"] == "skipped":
        return [f"[tree-accounting-ratchet] {UNLINKED_KEY}: SKIPPED, {link['message']}"]
    unlinked = reading["unlinked"]
    lines = [f"[tree-accounting-ratchet] {UNLINKED_KEY}={len(unlinked)}: "
             f"{link['verdict'].upper()}, {link['message']} (unregistered tree files that "
             f"no registered node links)"]
    if link.get("since"):
        lines.append(f"since last reading ({UNLINKED_KEY}): " + describe(link["since"]))
    lines += [f"UNLINKED: {rel}" for rel in unlinked[:UNLINKED_SHOWN]]
    if len(unlinked) > UNLINKED_SHOWN:
        lines.append(f"  ... and {len(unlinked) - UNLINKED_SHOWN} more (--json lists every one)")
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="measure and compare against the baseline; record nothing")
    ap.add_argument("--json", action="store_true", help="emit JSON")
    args = ap.parse_args(argv)
    hard_gate = os.environ.get("VERIFY_LEARNING_DRIFT_HARD_GATE") == "1"

    try:
        reading, why = _measure()
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: measurement failed: {e}", file=sys.stderr)
        return 2
    deletions = _deletion_check()
    if reading is None:
        message = f"{why}; nothing recorded (an untrusted reading must never move the floor)"
        if args.json:
            print(json.dumps({"verdict": "skipped", "baseline": None, "current": None,
                              "message": message, "deletion_record": deletions}, indent=2))
        else:
            print(f"[tree-accounting-ratchet] SKIPPED: {message}")
            for line in _deletion_lines(deletions):
                print(line)
        return 0

    total = reading["total"]
    linked = None if reading["unlinked_why"] else len(reading["unlinked"])
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    host = box_name()
    captured: dict = {}
    link: dict = ({"verdict": "skipped", "new_baseline": None,
                   "message": f"{reading['unlinked_why']}; nothing recorded"}
                  if reading["unlinked_why"] else {})

    if args.dry_run:
        try:
            stored = yaml.safe_load(BASELINES_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - no readable baseline file means no comparison
            stored = None
        stored = stored if isinstance(stored, dict) else {}
        for got, key, count in ((captured, KEY, total), (link, UNLINKED_KEY, linked)):
            if got.get("verdict") == "skipped":
                continue
            entry = stored.get(key) or {}
            got.update(verdict="dry-run", new_baseline=entry.get("baseline"),
                       message="dry run; nothing recorded",
                       since=since_last_reading(entry.get("history"), count, host, now_iso))
    else:
        def _modify(baselines):
            # Read the prior baselines INSIDE the lock: sibling ratchets share this file.
            if not isinstance(baselines, dict):
                baselines = {}
            captured.update(_floor(baselines, KEY, total, host, now_iso, {"breakdown": {
                "unaccounted": len(reading["unaccounted"]),
                "registered_tombstone": len(reading["registered_tombstone"]),
                "fresh": len(reading["fresh"]), **reading["breakdown"]}}))
            if linked is not None:
                link.update(_floor(baselines, UNLINKED_KEY, linked, host, now_iso))
            return baselines

        try:
            locked_modify_yaml(BASELINES_PATH, _modify, initial={})
        except Exception as e:  # noqa: BLE001
            # OVERWRITE, never setdefault: _modify fills both results before the write, so
            # a write that then fails must not report a computed verdict ().
            for got in (captured, link):
                if got.get("verdict") == "skipped":
                    continue
                computed = got.get("verdict")
                got.update(
                    verdict="error", new_baseline=None,
                    message=(f"baseline operation FAILED and nothing was persisted: {e}"
                             + (f" (the computed verdict was '{computed}'; it did NOT take "
                                f"effect)" if computed else "")))

    verdict = captured["verdict"]
    if args.json:
        print(json.dumps({"verdict": verdict, "baseline": captured["new_baseline"],
                          "current": total, "unaccounted": reading["unaccounted"],
                          "registered_tombstone": reading["registered_tombstone"],
                          "fresh": reading["fresh"], "breakdown": reading["breakdown"],
                          "since": captured.get("since"), "message": captured["message"],
                          "unlinked": reading["unlinked"],
                          "unlinked_ratchet": {"key": UNLINKED_KEY, "verdict": link["verdict"],
                                               "baseline": link["new_baseline"],
                                               "current": linked, "since": link.get("since"),
                                               "message": link["message"]},
                          "deletion_record": deletions},
                         indent=2))
    else:
        b = reading["breakdown"]
        print(f"[tree-accounting-ratchet] {verdict.upper()}: {KEY}={total} "
              f"(unaccounted={len(reading['unaccounted'])}, "
              f"registered_tombstone={len(reading['registered_tombstone'])}) "
              f"[accounted: tombstone={b['tombstone']}, receipt={b['receipt']}, "
              f"archive={b['archive']}, retired_key={b['retired_key']}]: "
              f"{captured['message']}")
        if captured.get("since"):
            print("since last reading: " + describe(captured["since"]))
        if reading["fresh"]:
            shown = ", ".join(reading["fresh"][:5])
            more = f" (+{len(reading['fresh']) - 5} more)" if len(reading["fresh"]) > 5 else ""
            print(f"FRESH: {len(reading['fresh'])} unaccounted file(s) written in the last "
                  f"{reading['fresh_hours']}h: {shown}{more}")
        for rel in reading["registered_tombstone"]:
            print(f"REGISTERED STUB: {rel} (an index entry whose body is a retirement stub)")
        for line in _unlinked_lines(reading, link) + _deletion_lines(deletions):
            print(line)
    return 1 if (hard_gate and verdict == "regressed") else 0   # the census key alone


if __name__ == "__main__":
    sys.exit(main())
