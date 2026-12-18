#!/usr/bin/env python3
"""knowledge-model-ratchet.py — baseline ratchet for the code sites the knowledge-model plan retires
(g-395-01). Run by the verify-learning check that names it, and by hand by the goal that expects a
count to move.

WHAT IT COUNTS, one audit-baselines key per count, both read by knowledge_model_census.py:
  knowledge_model_fuzzy_category_sites      lines of skill and script files that pass the fuzzy node
                                            finder a --text argument holding a category placeholder
  knowledge_model_confidence_as_zero_sites  reads in the retrieval engine that store an unknown
                                            confidence as 0 under a confidence key
Each falls as the plan lands, and neither grows when the stores grow.

WHAT IT PRINTS AND NEVER RECORDS: the census also counts things that grow with the tree and the stores
(nodes with a level and no confidence, labels that are no node key, children their parent's key does not
reach). A ratchet would read that growth as a regression (audit-baselines.md, "When to use"), so they are
no keys here. The goal that stops one of them growing adds its key to RATCHETS in the same change, with
the predicate that ships. A read that computes with an unknown confidence as 0 is printed under
reported_only: whether it changes is decided by measurement.

RECORDS ONLY WHAT LANDED: both counts are read from this checkout, so a reading belongs to a tree and
not to a box. While a file under the scanned directories differs from origin/main, or an untracked file
sits in one, the verdict is UNLANDED: the reading is printed and nothing is written. A box that records
from a tree its peers do not carry sinks the shared floor and pins them at REGRESSED (guard-6633). The
comparison is with origin/main as this box last fetched it. Writing nothing is no leave to rise: a count
above the stored floor reads REGRESSED on an unlanded tree too, and a floor that is there and cannot be
read is exit 2, never "no floor". A key with no floor yet has nothing to rise above; the first landed run
seeds it.

AN UNCHANGED READING WRITES NOTHING: a row is appended only when this box has no earlier row for the
key or its newest row holds another count. Each row names the origin/main commit it describes.

Per core/config/conventions/audit-baselines.md. Exit 0 always unless VERIFY_LEARNING_DRIFT_HARD_GATE=1
(then 1 on REGRESSED). Exit 2: a file could not be read, a scan found none of the lines it counts
among, no META path is configured, or the baseline file could not be written (never a vacuous zero).
"""
from __future__ import annotations

import argparse
import copy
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
from _paths import META_DIR, PROJECT_ROOT  # type: ignore  # noqa: E402
from _fileops import locked_modify_yaml  # type: ignore  # noqa: E402
from _ratchet_delta import box_name, describe, since_last_reading  # type: ignore  # noqa: E402
import knowledge_model_census as census  # type: ignore  # noqa: E402

BASELINES_PATH = Path(META_DIR) / "audit-baselines.yaml" if META_DIR else None
FUZZY = "knowledge_model_fuzzy_category_sites"
AS_ZERO = "knowledge_model_confidence_as_zero_sites"
# key -> what one unit of the count is. A new key is added by the goal that stops its count growing.
RATCHETS = {
    FUZZY: "line(s) that pass the fuzzy node finder a category placeholder",
    AS_ZERO: "read(s) that store an unknown confidence as 0 under a confidence key",
}
# WHICH TREE these numbers count, stored beside each baseline so a later reader who moves the scan
# cannot make the history incomparable without seeing it. A change to SCAN_ROOTS or to a census
# predicate that can RAISE a count needs a NEW key name: the cross-box merge keeps the lower baseline,
# so the old key would sit at REGRESSED for good (rb-10903).
SCOPE = "framework files at origin/main under " + ", ".join(census.SCAN_ROOTS)
_WORST_FIRST = ("regressed", "ratcheted", "seeded", "stable")
# guard-2544: the lock's retry can run the modifier more than once. Each run assigns every key, so a
# retried run replaces the earlier report whole; the seed and the failed-write path start from this.
_CAPTURED_DEFAULT = {"keys": {}}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _git(root, *args):
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, timeout=120)


def _head(root=None, ref="HEAD"):
    """The commit a ref points at, or None when git cannot say."""
    try:
        done = _git(Path(root or PROJECT_ROOT), "rev-parse", "--verify", "--quiet", ref + "^{commit}")
    except (OSError, subprocess.SubprocessError):
        return None
    return (done.stdout.strip() or None) if done.returncode == 0 else None


def _newest(history: list, cap: int = 50) -> list:
    """The newest rows by recorded_at. A cross-box merge stores the union of both histories in content
    order, not time order, so the tail of the stored list is not the newest rows."""
    return sorted(history, key=lambda row: str(row.get("recorded_at") or "") if isinstance(row, dict) else "")[-cap:]


def _measure(root=None) -> dict:
    """Read both counts from the checkout with the census's own scans; the ratchet never re-implements
    them. Raises census.Unreadable when a file cannot be read or parsed, or a scan found none of the
    lines it counts among: a scan that saw nothing has not measured a zero. A line that only NAMES the
    node finder is no such line; the scan must have seen one that passes it --text."""
    root = Path(root or PROJECT_ROOT)
    calls = census.callsite_scan(root)
    emitted, computed, reads = census.emitter_sites(census.read_emitter_sources(root))
    if not calls["lines_passing_text_to_the_node_finder"]:
        raise census.Unreadable("no line passes --text to the node finder in %d files: the scan is blind, "
                                "not clean" % calls["files_scanned"])
    if not reads:
        raise census.Unreadable("no read of the confidence key in %s: the scan is blind, not clean"
                                % ", ".join(census.EMITTER_FILES))
    return {"counts": {FUZZY: calls["fuzzy_category_to_node_sites"], AS_ZERO: len(emitted)},
            "sites": {FUZZY: calls["sites"], AS_ZERO: emitted},
            "population": {"files_scanned": calls["files_scanned"],
                           "lines_naming_the_node_finder": calls["lines_naming_the_node_finder"],
                           "lines_passing_text_to_the_node_finder": calls["lines_passing_text_to_the_node_finder"],
                           "reads_of_the_confidence_key": reads},
            "reported_only": {"computed_as_zero_sites": computed}}


def _unlanded(root=None) -> list:
    """Why this box may not record: one entry per way the scanned tree is not the tree at origin/main
    (an empty list = landed). A comparison git cannot make counts as unlanded, never as landed."""
    root = Path(root or PROJECT_ROOT)
    try:
        changed = _git(root, "diff", "--name-only", "origin/main", "--", *census.SCAN_ROOTS)
        untracked = _git(root, "ls-files", "--others", "--exclude-standard", "--", *census.SCAN_ROOTS)
    except (OSError, subprocess.SubprocessError) as e:
        return [f"git could not compare this tree with origin/main: {e}"]
    for done in (changed, untracked):
        if done.returncode != 0:
            return ["git could not compare this tree with origin/main: "
                    + (done.stderr.strip().splitlines() or ["no message"])[-1][:200]]
    reasons = []
    names = [n for n in changed.stdout.splitlines() if n.strip()]
    if names:
        reasons.append(f"{len(names)} file(s) under the scanned directories differ from origin/main "
                       f"(first: {names[0]})")
    names = [n for n in untracked.stdout.splitlines() if n.strip()]
    if names:
        reasons.append(f"{len(names)} untracked file(s) sit in the scanned directories (first: {names[0]})")
    return reasons


def _stored():
    """The baseline file as it stands: {} when there is none, None when it is there and cannot be read.
    A dry run reports either way; an unlanded run compares with it, so it cannot take None for no floor."""
    try:
        import yaml  # type: ignore
        if BASELINES_PATH.is_file():
            data = yaml.safe_load(BASELINES_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return None
    return {}


def _verdict(prior, cur: int) -> tuple:
    """(verdict, baseline after this reading). The baseline never rises."""
    if prior is None:
        return "seeded", cur
    if cur > prior:
        return "regressed", prior
    if cur < prior:
        return "ratcheted", cur
    return "stable", prior


def _message(key: str, verdict: str, prior, cur: int) -> str:
    unit = RATCHETS[key]
    if verdict == "seeded":
        return f"Seeded baseline at {cur} {unit}. Later runs compare against it."
    if verdict == "regressed":
        return (f"WARN: grew from baseline {prior} to {cur} (+{cur - prior}) {unit}. List them with "
                "knowledge-model-census.sh --sections callsites,emitter --pretty. Do not raise the baseline "
                "by hand: the cross-box merge takes the lower value back.")
    if verdict == "ratcheted":
        return f"OK: shrank from baseline {prior} to {cur} (-{prior - cur}) {unit}. Baseline lowered."
    return f"OK: stable at baseline {cur} {unit}."


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="Emit JSON")
    ap.add_argument("--dry-run", action="store_true",
                    help="Compute and report without touching the baseline file")
    args = ap.parse_args(argv)

    if BASELINES_PATH is None and not args.dry_run:
        print("ERROR: no META path is configured for this agent, so there is no baseline file to record "
              "in (--dry-run still prints the counts)", file=sys.stderr)
        return 2

    try:
        current = _measure()
    except (census.Unreadable, OSError) as e:  # an unread tree is never a zero
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    now_iso, host, head = _now(), box_name(), _head()
    landed = None if args.dry_run else _head(ref="origin/main")
    captured = copy.deepcopy(_CAPTURED_DEFAULT)

    def _modify(baselines):
        # Each prior is read INSIDE the lock so the verdict and the committed value agree.
        if not isinstance(baselines, dict):
            baselines = {}
        for key in RATCHETS:
            cur = current["counts"][key]
            entry = baselines.get(key) or {}
            prior = entry.get("baseline")
            verdict, new_baseline = _verdict(prior, cur)
            history = list(entry.get("history") or [])
            # Read this box's previous reading BEFORE the new row is appended.
            since = since_last_reading(history, cur, host, now_iso)
            news = prior is None or since["state"] != "unchanged"
            if news:
                # head: the origin/main commit these counts describe. dirty is 0 by construction: a tree
                # that differs from origin/main in the scanned directories records nothing.
                history.append({"recorded_at": now_iso, "drift_total": cur, "verdict": verdict,
                                "hostname": host, "breakdown": {"head": landed, "dirty": 0}})
                baselines[key] = {"baseline": new_baseline, "scope": SCOPE, "last_recorded": now_iso,
                                  "last_verdict": verdict, "history": _newest(history)}
            captured["keys"][key] = {"verdict": verdict, "baseline": new_baseline, "current": cur,
                                     "recorded": news, "message": _message(key, verdict, prior, cur),
                                     "since_last_reading": since}
        return baselines

    unlanded = [] if args.dry_run else _unlanded()
    if args.dry_run or unlanded:
        stored = _stored()
        if stored is None and not args.dry_run:
            print(f"ERROR: the baseline file {BASELINES_PATH} is there and could not be read, so this tree "
                  "cannot be compared with its floor (an unread floor is not a missing one)", file=sys.stderr)
            return 2
        stored = stored or {}
        overall = "dry-run" if args.dry_run else "unlanded"
        above = []
        for key in RATCHETS:
            entry = stored.get(key) or {}
            cur, prior = current["counts"][key], entry.get("baseline")
            # Writing nothing is no leave to rise: an unlanded tree above the stored floor reads regressed.
            # A dry run only reports, and a key with no floor yet has nothing to rise above.
            risen = not args.dry_run and prior is not None and cur > prior
            if risen:
                above.append(key)
            captured["keys"][key] = {
                "verdict": "regressed" if risen else overall, "baseline": prior, "current": cur,
                "recorded": False,
                "message": (_message(key, "regressed", prior, cur) + " Nothing was written." if risen
                            else f"current={cur} prior_baseline={prior} (no write)"),
                "since_last_reading": since_last_reading(entry.get("history") or [], cur, host, now_iso)}
        message = ("nothing was written (dry run)" if args.dry_run else
                   "nothing recorded because " + "; ".join(unlanded) + ". A box that records from a tree its "
                   "peers do not carry sinks the shared floor and pins them at REGRESSED; run again once this "
                   "tree is the one at origin/main.")
        if above:
            overall = "regressed"
            message = (f"{len(above)} of {len(RATCHETS)} count(s) sit above the stored floor on this tree "
                       f"({', '.join(above)}); " + message)
    else:
        try:
            locked_modify_yaml(BASELINES_PATH, _modify, initial={}, skip_if_unchanged=True)
            verdicts = {got["verdict"] for got in captured["keys"].values()}
            overall = next((v for v in _WORST_FIRST if v in verdicts), "stable")
            wrote = sum(1 for got in captured["keys"].values() if got["recorded"])
            message = (f"{wrote} of {len(RATCHETS)} reading(s) recorded" if wrote
                       else "every reading is unchanged for this box; nothing was written")
        except Exception as e:  # noqa: BLE001
            print(f"WARN: could not persist baseline to {BASELINES_PATH}: {e}", file=sys.stderr)
            # OVERWRITE, never setdefault: _modify filled the report before the write failed, and no
            # computed verdict took effect.
            computed = {key: got["verdict"] for key, got in captured["keys"].items()}
            captured.clear()
            captured.update(copy.deepcopy(_CAPTURED_DEFAULT))
            for key in RATCHETS:
                was = (f" (the computed verdict was '{computed[key]}'; it did NOT take effect)"
                       if key in computed else "")
                captured["keys"][key] = {"verdict": "error", "baseline": None, "current": current["counts"][key],
                                         "recorded": False, "message": "nothing was persisted" + was,
                                         "since_last_reading": None}
            overall, message = "error", f"baseline operation FAILED and nothing was persisted: {e}"

    result = {"verdict": overall, "message": message, "keys": captured["keys"], "current": current,
              "head": head, "origin_main": landed, "host": host, "unlanded": unlanded}
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"[knowledge-model-ratchet] {overall.upper()}: {message}")
        for key, got in captured["keys"].items():
            print(f"  {key}: {got['verdict'].upper()} current={got['current']} baseline={got['baseline']} "
                  f"recorded={'yes' if got['recorded'] else 'no'}: {got['message']}")
            if got["since_last_reading"]:
                print(f"      {describe(got['since_last_reading'])}")
        print(f"  not ratcheted: {len(current['reported_only']['computed_as_zero_sites'])} read(s) compute "
              "with an unknown confidence as 0")
        pop = current["population"]
        print(f"  read from {head}: {pop['files_scanned']} files scanned, "
              f"{pop['lines_passing_text_to_the_node_finder']} lines passing --text to the node finder "
              f"({pop['lines_naming_the_node_finder']} naming it), "
              f"{pop['reads_of_the_confidence_key']} reads of the confidence key")

    if overall == "error":
        return 2
    if os.environ.get("VERIFY_LEARNING_DRIFT_HARD_GATE") == "1" and overall == "regressed":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
