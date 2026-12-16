#!/usr/bin/env python3
"""domain-leak-marker-ratchet -- advisory ratchet over the `domain-leak-exempt`
marker (g-115-10050 outcome 1).

Tracks ONE number: how many tracked framework files claim the exemption
(`_domain_leak_marker_census.py`). The number may shrink and never grow: every
marker is a permanent hole the border-wall scanner no longer looks through, and
the promotion gate's own pressure turns leaks into markers instead of fixes, so
the count has to be watched or it only goes one way.

WHAT THE NUMBER IS MEASURED ON. Tracked files at one commit, so every box at that
commit reads the same value (guard-6519). A box that is behind origin, or has
unstaged edits, reads a different tree: the history row records `head` (the
commit) and `dirty` (how many in-scope files differ from it), so a floor traces
to the tree that set it.

VACUOUS-RUN GUARD (rb-245). A census that cannot read its population raises
`CensusVoid`; that run is `skipped` and the baseline is left UNTOUCHED. A ratchet
only shrinks, so one blind run that seeded a low value would pin the floor under
every later honest reading.

BASELINE MERGE HAZARD (guard-6633 / guard-7161): `merge_audit_baselines` merges
`baseline` by MIN. Do NOT hand-raise it when it regresses; the merge reverts it
and every peer then reads a false REGRESSED. Remove the opt-out, or record the
decision, but leave the number alone.

Exit 0 always (advisory) unless VERIFY_LEARNING_DRIFT_HARD_GATE=1.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from _paths import META_DIR  # type: ignore  # noqa: E402
from _fileops import locked_modify_yaml  # type: ignore  # noqa: E402
from _ratchet_delta import box_name, describe, reading_is_news, since_last_reading  # type: ignore  # noqa: E402
import _domain_leak_marker_census as marker_census  # noqa: E402

import yaml  # type: ignore  # noqa: E402

BASELINES_PATH = META_DIR / "audit-baselines.yaml"
KEY = "domain_leak_marker_files"
SCOPE = marker_census.SCOPE_LABEL + "; a marker must open a comment to count"


def _measure() -> tuple[dict, dict]:
    """The census and the tree it read. Raises CensusVoid when it cannot read either."""
    return marker_census.census(), marker_census.provenance()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="Emit JSON")
    args = ap.parse_args()

    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    try:
        census, prov = _measure()
    except marker_census.CensusVoid as e:
        try:
            existing = yaml.safe_load(BASELINES_PATH.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001
            existing = {}
        prior = (existing.get(KEY) or {}).get("baseline")
        message = (f"the census could not read its population ({e}), so any count "
                   f"would be vacuous. Baseline left UNTOUCHED at {prior}.")
        result = {"verdict": "skipped", "baseline": prior, "current": None,
                  "message": message}
        print(json.dumps(result, indent=2) if args.json
              else f"[domain-leak-marker-ratchet] SKIPPED: {message}")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: census failed: {e}", file=sys.stderr)
        return 2

    current = int(census["marked_files"])
    breakdown = {
        "files": current,
        "marker_lines": census["marker_lines"],
        "empty_rationale": census["empty_rationale"],
        "mention_only_files": census["mention_only_files"],
        "scope_files": census["scope_files"],
        "by_dir": census["by_dir"],
        "head": prov["head"],
        "dirty": prov["dirty"],
    }
    captured: dict = {}

    def _modify(baselines):
        # Read the prior INSIDE the lock so the verdict and the committed write
        # see the same value. Sibling ratchets share this file ().
        if not isinstance(baselines, dict):
            baselines = {}
        entry = baselines.get(KEY) or {}
        prior_baseline = entry.get("baseline")

        if prior_baseline is None:
            verdict = "seeded"
            new_baseline = current
            message = (f"Seeded baseline at {current} marked file(s) "
                       f"({census['marker_lines']} marker line(s), "
                       f"{census['empty_rationale']} with an empty rationale).")
        elif current > prior_baseline:
            verdict = "regressed"
            new_baseline = prior_baseline  # never raise the baseline
            message = (f"WARN: marked files grew from {prior_baseline} to {current} "
                       f"(+{current - prior_baseline}). A rise is a new opt-out from the "
                       f"border-wall scan. See where with `bash core/scripts/"
                       f"domain-leak-marker-census.sh --list`. Do NOT hand-raise this "
                       f"baseline (guard-7161: the MIN merge reverts it and every peer "
                       f"then reads a false REGRESSED) -- genericize the file so the "
                       f"marker can go, then re-run.")
        elif current < prior_baseline:
            verdict = "ratcheted"
            new_baseline = current
            message = (f"OK: marked files shrank from {prior_baseline} to {current} "
                       f"(-{prior_baseline - current}). Baseline ratcheted down.")
        else:
            verdict = "stable"
            new_baseline = prior_baseline
            message = f"OK: marked files stable at baseline {current}."

        history = entry.get("history") or []
        # Read this box's previous reading BEFORE the new row is appended.
        host = box_name()
        captured["since"] = since_last_reading(history, current, host, now_iso)
        if (not reading_is_news(history, host, current, verdict, now_iso,
                                breakdown=breakdown)
                and new_baseline == prior_baseline):
            # Non-news reading, unmoved baseline: write NOTHING (). The
            # STABLE/REGRESSED line and the since-last-reading line still print.
            captured.update(verdict=verdict, new_baseline=new_baseline, message=message)
            return baselines
        history.append({
            "recorded_at": now_iso,
            "drift_total": current,
            "verdict": verdict,
            "hostname": host,
            "breakdown": breakdown,
        })
        history = history[-50:]
        baselines[KEY] = {
            "baseline": new_baseline,
            # WHICH POPULATION this number counts, so a future reader who
            # repoints the census cannot silently make the history incomparable.
            "scope": SCOPE,
            "last_recorded": now_iso,
            "last_verdict": verdict,
            "history": history,
        }
        captured.update(verdict=verdict, new_baseline=new_baseline, message=message)
        return baselines

    try:
        # skip_if_unchanged: a non-news reading with an unmoved baseline returns the data
        # untouched and nothing is written — no rewrite, no snapshot, no changelog ().
        locked_modify_yaml(BASELINES_PATH, _modify, initial={}, skip_if_unchanged=True)
    except Exception as e:  # noqa: BLE001
        print(f"WARN: could not persist baseline to {BASELINES_PATH}: {e}",
              file=sys.stderr)
        # OVERWRITE, never setdefault: _modify populated `captured` before the
        # write, so reporting it now would claim a write that did not happen.
        computed = captured.get("verdict")
        captured["verdict"] = "error"
        captured["new_baseline"] = None
        captured["message"] = (
            f"baseline operation FAILED and nothing was persisted: {e}"
            + (f" (the computed verdict was '{computed}' -- it did NOT take "
               f"effect)" if computed else ""))

    result = {
        "verdict": captured["verdict"],
        "baseline": captured["new_baseline"],
        "current": breakdown,
        "message": captured["message"],
        "since_last_reading": captured.get("since"),
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"[domain-leak-marker-ratchet] {captured['verdict'].upper()}: "
              f"{captured['message']}")
        if captured.get("since"):
            print(f"[domain-leak-marker-ratchet] since last reading: "
                  f"{describe(captured['since'])}")

    if (captured["verdict"] in ("regressed", "error")
            and os.environ.get("VERIFY_LEARNING_DRIFT_HARD_GATE") == "1"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
