#!/usr/bin/env python3
"""Pick the one item each idle drain target would work on (aspirations-all-blocked).

B6.7 Targets 2 to 4 (quiescence denied) and B6.8 Targets 1 to 3 (quiescence
approved with drainable debt) each had the model read a whole store and choose
one item: the freshest unreflected hypothesis, the newest unclaimed finding,
the worst tree decompose candidate. This script makes those choices and prints
one item per target, or null. It never writes; the SKILL still invokes /reflect,
/tree decompose or aspirations-add-goal.sh on what it prints.

It uses the quiescence gate's own readers, so the drain works on exactly what
the gate counted (B6.8's contract):
  - hypothesis: the REFLECTABLE unreflected records (outcome CONFIRMED or
    CORRECTED, _reflectable.py, g-115-6173), freshest resolved_at first. The
    old pseudocode sorted the whole --unreflected list, which is mostly
    UNRESOLVABLE / EXPIRED records /reflect cannot learn from, so its "freshest"
    could be one the gate never counted. A record _reflectable flags as a likely
    test fixture (g-115-4335) is skipped, never reflected on, and counted in
    hypothesis_skipped_fixture.
  - finding: actionable findings of the last 7 days not linked to a goal by tag
    or by a goal's origin_signal, and not by this agent (the gate's filter,
    g-115-3057, rb-3014). --findings either adds B6.7's wider vocabulary
    (insight_trigger + requires_action_by:<me>) and drops findings this agent
    already replied to. Newest created_at (or timestamp) first.
  - decompose: tree.py's decompose candidates, largest subtree_leaves first
    (the structural trigger, g-306-13). The old pseudocode sorted by
    debt_score or line_count and read .path, none of which the candidates
    carry any more; the node is named by `key`.

A target whose read fails is null with its name in read_failed, so the caller
falls through to the next target, as it would on an empty one.

Usage:
    bash core/scripts/idle-drain-targets.sh [--findings gate|either]
Always exits 0 with JSON on stdout.
"""

import argparse
import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _load_gate():
    spec = importlib.util.spec_from_file_location(
        "quiescence_gate", SCRIPT_DIR / "quiescence-gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pick_decompose(candidates):
    rows = [c for c in candidates if isinstance(c, dict) and c.get("key")]
    if not rows:
        return None
    best = sorted(rows, key=lambda c: (-int(c.get("subtree_leaves") or 0), str(c["key"])))[0]
    return {k: best.get(k) for k in ("key", "file", "subtree_leaves", "leaf_cap")}


def pick_hypothesis(records):
    """Freshest reflectable record that is not a fixture suspect, and the skip count."""
    import _reflectable
    rows = _reflectable.annotate_fixture_suspects([dict(r) for r in records if isinstance(r, dict)])
    clean = [r for r in rows if not r.get("fixture_suspect")]
    skipped = len(rows) - len(clean)
    clean = [r for r in clean if r.get("id")]
    if not clean:
        return None, skipped
    best = sorted(clean, key=lambda r: (str(r.get("resolved_at") or ""), str(r["id"])),
                  reverse=True)[0]
    return ({k: best.get(k) for k in ("id", "title", "outcome", "resolved_at", "resolved_by")},
            skipped)


def _when(post):
    return str(post.get("created_at") or post.get("timestamp") or "")


def pick_finding(posts):
    rows = [p for p in posts if isinstance(p, dict) and p.get("id")]
    if not rows:
        return None
    best = sorted(rows, key=lambda p: (_when(p), str(p["id"])), reverse=True)[0]
    return {"id": best.get("id"), "title": best.get("title") or "",
            "category": best.get("category"), "author": best.get("author"),
            "created_at": _when(best) or None, "tags": best.get("tags") or []}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--findings", choices=("gate", "either"), default="gate")
    args = ap.parse_args(argv)

    out = {"decompose": None, "hypothesis": None, "finding": None,
           "counts": {}, "hypothesis_skipped_fixture": 0, "read_failed": []}
    try:
        qg = _load_gate()
    except Exception as e:  # noqa: BLE001 - reported; every target is then null
        print("[idle-drain-targets] gate readers unavailable: %s" % e, file=sys.stderr)
        out["read_failed"] = ["decompose", "hypothesis", "finding"]
        print(json.dumps(out, indent=2))
        return 0

    try:
        raw = (qg._read_decompose_candidates_raw() or "").strip()
        cands = json.loads(raw) if raw else []
        cands = cands if isinstance(cands, list) else []
        out["counts"]["decompose"] = len(cands)
        out["decompose"] = pick_decompose(cands)
    except Exception as e:  # noqa: BLE001
        print("[idle-drain-targets] decompose candidates unreadable: %s" % e, file=sys.stderr)
        out["read_failed"].append("decompose")

    try:
        recs = qg._reflectable_unreflected()
        out["counts"]["hypothesis"] = len(recs)
        out["hypothesis"], out["hypothesis_skipped_fixture"] = pick_hypothesis(recs)
    except Exception as e:  # noqa: BLE001
        print("[idle-drain-targets] unreflected hypotheses unreadable: %s" % e, file=sys.stderr)
        out["read_failed"].append("hypothesis")

    try:
        posts = qg._actionable_findings_without_goal(either_vocabulary=args.findings == "either")
        out["counts"]["finding"] = len(posts)
        out["finding"] = pick_finding(posts)
    except Exception as e:  # noqa: BLE001
        print("[idle-drain-targets] findings unreadable: %s" % e, file=sys.stderr)
        out["read_failed"].append("finding")

    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
