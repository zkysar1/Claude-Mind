#!/usr/bin/env python3
"""List the blocker patterns aspirations-all-blocked B6.7 Target 1 would synthesize.

Target 1 turns blocked goals into Unblock aspirations. Written as pseudocode,
it had the model parse the whole `goal-selector.sh blocked` answer (measured at
169 to 722 rows), group the rows by blocker class, read the full world and
agent aspiration stores to find the patterns an open aspiration already covers,
drop the configured exclusions and cap the result at three. All of that is
mechanical. This script does it and prints only the patterns to act on, each
with the aspiration data `/create-aspiration from-followup` takes. It never
writes: the caller still invokes /create-aspiration for each candidate.

Grouping key (core/config/rationale/blocker-pattern-grouping-key.md): the CLASS
PREFIX of `blocker_ref.external_id`, the text before its first colon; an id
with no colon is its own group. A row with no external_id is counted under
`unkeyed` and never grouped: the rationale rules out `blocker_ref.type` as a
key (nearly every row is `resource`), so it is no fallback either.

Covered patterns: an ACTIVE aspiration in either queue whose `origin_signal`
is `blocker_pattern:<pattern>` (g-115-3139: the aspiration store, never the
goal store). Archived aspirations do not cover a pattern, so a pattern that is
still blocking after a closed attempt is offered again. The read returns full
records; a projected query (aspirations-query.sh) omits origin_signal and would
make the covered set silently empty (guard-1424).

Exclusions: `idle_supply.blocker_pattern_exclusions` in aspirations.yaml, read
through the config overlay (g-115-4966).

Ordering: the old step named no order before its cap of three. This script
offers the largest groups first, ties by pattern name, so the cap keeps the
patterns that unblock the most goals.

Fails CLOSED. If the blocked list, either aspiration queue or the exclusion
config cannot be read, `candidates` is empty and `degraded` names what failed:
a blind covered-set would duplicate an open Unblock, and a lost exclusion list
would synthesize the self-resolving noise it exists to stop.

Usage:
    bash core/scripts/blocker-pattern-candidates.sh [--cap N]
Test hooks: --blocked-json FILE (the selector's answer), --aspirations-json FILE
({"world": [asp...], "agent": [asp...]}), --exclusions a,b (overrides config).
Always exits 0 with JSON on stdout.
"""

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

PREFIX = "blocker_pattern:"
DEFAULT_CAP = 3


def pattern_of(row):
    """The grouping key for one blocked row, or None when it has none."""
    ref = row.get("blocker_ref")
    if not isinstance(ref, dict):
        return None
    ext = ref.get("external_id")
    if isinstance(ext, str) and ext.strip():
        return ext.split(":", 1)[0].strip() or None
    return None


def group_blocked(rows):
    """Return ({pattern: [goal ids]}, unkeyed count)."""
    groups = defaultdict(list)
    unkeyed = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        pat = pattern_of(row)
        gid = row.get("goal_id") or row.get("id")
        if pat is None or not gid:
            unkeyed += 1
            continue
        if gid not in groups[pat]:
            groups[pat].append(gid)
    return dict(groups), unkeyed


def covered_patterns(aspirations):
    out = set()
    for asp in aspirations:
        if not isinstance(asp, dict):
            continue
        sig = asp.get("origin_signal")
        if isinstance(sig, str) and sig.startswith(PREFIX):
            out.add(sig[len(PREFIX):].strip())
    return out


def aspiration_data(pattern, goal_ids):
    n = len(goal_ids)
    ids = ", ".join(goal_ids)
    return {
        "title": "Unblock: %s (%d goals waiting)" % (pattern, n),
        "priority": "HIGH",
        "description": ("Blocker pattern: %s. Affected goals: %s. Synthesized by MW#5 "
                        "Target 1 from blocker_ref signal." % (pattern, ids)),
        "origin_signal": PREFIX + pattern,
        "supply_evidence": {
            "gap": "No outstanding Unblock covers the %s class; %d goals wait on it: %s"
                   % (pattern, n, ids),
            "needle": "Those %d goals become executable once the class is cleared" % n,
            "checked": list(goal_ids),
        },
    }


def select(groups, covered, excluded, cap):
    ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    picked = []
    for pattern, ids in ranked:
        if len(ids) < 2 or pattern in covered or pattern in excluded:
            continue
        picked.append({"pattern": pattern, "affected_count": len(ids), "goal_ids": ids,
                       "aspiration_data": aspiration_data(pattern, ids)})
        if len(picked) >= cap:
            break
    return picked


def _read_blocked():
    from _runtime_bash import bash_cmd
    proc = subprocess.run(bash_cmd("core/scripts/goal-selector.sh", "blocked"),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600)
    data = json.loads(proc.stdout)
    return _rows(data)


def _rows(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        rows = data.get("blocked_goals")
        if rows is None:
            rows = data.get("goals")
        if isinstance(rows, list):
            return rows
    raise ValueError("no blocked_goals list in the selector answer")


def _read_aspirations(source):
    import _rt
    out = _rt.aspirations_read(source=source, active=True)
    data = _rt.tolerant_decode_aggregate("blocker-pattern-candidates: %s" % source, out)
    if data is None:
        return []
    asps = data.get("aspirations") if isinstance(data, dict) else data
    return [a for a in (asps or []) if isinstance(a, dict)]


def _read_exclusions():
    from _config_overlay import merged_config
    block = (merged_config("aspirations.yaml") or {}).get("idle_supply") or {}
    vals = block.get("blocker_pattern_exclusions")
    if not isinstance(vals, list):
        raise ValueError("idle_supply.blocker_pattern_exclusions is not a list")
    return {str(v).strip() for v in vals}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cap", type=int, default=DEFAULT_CAP)
    ap.add_argument("--blocked-json")
    ap.add_argument("--aspirations-json")
    ap.add_argument("--exclusions", help="comma-separated; overrides the config list")
    args = ap.parse_args(argv)

    failed = []

    try:
        rows = (_rows(json.loads(Path(args.blocked_json).read_text(encoding="utf-8")))
                if args.blocked_json else _read_blocked())
    except Exception as e:  # noqa: BLE001 - reported, and fails closed
        print("[blocker-pattern-candidates] blocked list unreadable: %s" % e, file=sys.stderr)
        rows, failed = [], failed + ["blocked"]

    asps = []
    if args.aspirations_json:
        data = json.loads(Path(args.aspirations_json).read_text(encoding="utf-8"))
        for source in ("world", "agent"):
            asps.extend(a for a in (data.get(source) or []) if isinstance(a, dict))
    else:
        for source in ("world", "agent"):
            try:
                asps.extend(_read_aspirations(source))
            except (Exception, SystemExit) as e:  # noqa: BLE001
                print("[blocker-pattern-candidates] %s aspirations unreadable: %s"
                      % (source, e), file=sys.stderr)
                failed.append("aspirations:%s" % source)

    if args.exclusions is not None:
        excluded = {x.strip() for x in args.exclusions.split(",") if x.strip()}
    else:
        try:
            excluded = _read_exclusions()
        except Exception as e:  # noqa: BLE001
            print("[blocker-pattern-candidates] exclusions unreadable: %s" % e, file=sys.stderr)
            excluded, failed = set(), failed + ["exclusions"]

    groups, unkeyed = group_blocked(rows)
    covered = covered_patterns(asps)
    candidates = [] if failed else select(groups, covered, excluded, max(args.cap, 0))
    print(json.dumps({
        "candidates": candidates,
        "blocked_count": len(rows),
        "patterns": {p: len(ids) for p, ids in sorted(groups.items(),
                                                      key=lambda kv: (-len(kv[1]), kv[0]))},
        "unkeyed": unkeyed,
        "covered": sorted(covered),
        "excluded": sorted(excluded),
        "degraded": bool(failed),
        "read_failed": failed,
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
