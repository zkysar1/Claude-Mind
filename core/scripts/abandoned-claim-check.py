#!/usr/bin/env python3
"""abandoned-claim-check.py — CLI for the abandoned-claim detector ().

Reads two FILES and writes a report. It deliberately spawns nothing: the
canonical reads (`team-state-read.sh --json`, `aspirations-query.sh`) are done
by the `.sh` wrapper and handed here as paths. Two reasons, both measured:

  * guard-580 refuses ad-hoc Python that builds a subprocess argv whose argv[0]
    is a bare "bash", and a Python->bash->daemon chain has hung on Windows
    (rb-225 / rb-247).
  * `_paths.sh` is the only thing that resolves WORLD_PATH from the per-agent
    local-paths.conf. A bare `py -3` of this file would have STORAGE_BACKEND set
    globally but no mappable world root, so it would silently read the LOCAL
    MIRROR instead of the authoritative store (g-115-6188 / guard-3864) — which
    for THIS detector means seeing zero in-flight rows and declaring the whole
    fleet abandoned.

Because that second failure is the dangerous one, the wrapper passes
`--authoritative` explicitly, and its ABSENCE zeroes every release. Report-only
is always safe; releasing on a mirror read is not.

The reads made here are holder carriers, for keep-safe condition 5 (g-115-12932)
and for the dead-holder report (g-115-10920): the body-heartbeat carrier of each
would-be-released claim's holder, and of each holder whose in-flight row still names
its claim, read in-process through stranded-claim-sweep's own reader
(`_carrier_reader`). It is a storage-backend read, not a subprocess, so the
paragraph above still holds.

Exit status is 0 on every path including findings — this is a report lane, and a
non-zero would make the precheck battery treat a healthy detection as a stage
failure. Read the OUTPUT, not the rc.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _abandoned_claim import (  # noqa: E402
    DEFAULT_THRESHOLD_MINUTES,
    find_abandoned,
    find_dead_holders,
)


def _load_json(path: str | None):
    """Load JSON from a file that may carry human preamble lines or be JSONL.

    Several canonical readers print a summary line BEFORE their JSON, and some
    emit JSONL. A parser that assumes one shape returns a confident empty, which
    here reads as "no in-flight rows" — the exact false positive this detector
    must never produce. So: try whole-document, then first-brace, then JSONL.
    """
    if not path:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    if not text.strip():
        return None

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    for opener in ("{", "["):
        idx = text.find(opener)
        if idx != -1:
            try:
                return json.loads(text[idx:])
            except json.JSONDecodeError:
                continue

    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows or None


def _iter_goals(payload):
    """Yield goal dicts from whatever shape the queue reader produced."""
    if payload is None:
        return
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                if "goals" in item and isinstance(item["goals"], list):
                    for goal in item["goals"]:
                        if isinstance(goal, dict):
                            yield goal
                else:
                    yield item
        return
    if isinstance(payload, dict):
        if isinstance(payload.get("goals"), list):
            for goal in payload["goals"]:
                if isinstance(goal, dict):
                    yield goal
            return
        for key in ("results", "aspirations", "matches"):
            if isinstance(payload.get(key), list):
                yield from _iter_goals(payload[key])
                return


def _carrier_reader():
    """The reader for keep-safe condition 5 (): stranded-claim-sweep's own
    `_body_carrier_verdict`, so the holder's carrier is read from the store of record
    and judged by gates.body_hold.evaluate_carrier exactly as the sweep, the goal
    selector and the claim endpoint judge it (test_carrier_doors_agree.py). The sweep
    file has a hyphenated name, so it is loaded by path, as that test loads it.

    A reader that cannot be built is an UNREADABLE carrier for every row, never a
    reason to release: find_abandoned reports those rows and releases nothing."""
    try:
        spec = importlib.util.spec_from_file_location(
            "stranded_claim_sweep_carrier",
            Path(__file__).resolve().parent / "stranded-claim-sweep.py",
        )
        sweep = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sweep)
        read, fresh = sweep._body_carrier_verdict, sweep.DEFAULT_CARRIER_FRESH_MINUTES
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        error = f"carrier reader unavailable ({type(exc).__name__}: {exc})"[:160]

        def unavailable(agent, sid):
            return "unreadable", {"error": error}

        return unavailable
    return lambda agent, sid: read(agent, sid, fresh)


def _carrier_text(carrier: dict) -> str:
    """One line of carrier evidence, printed beside a RELEASABLE row."""
    if carrier["verdict"] == "no-sid":
        return "not read (the claim records no claimed_by_sid)"
    parts = [carrier["verdict"]]
    if carrier.get("age_minutes") is not None:
        parts.append(f"{carrier['age_minutes']:.0f}m old")
    if carrier.get("host"):
        parts.append(f"on {carrier['host']}")
    return ", ".join(parts)


def _emit_releasable(report: dict) -> None:
    """Machine-readable tail for the wrapper's --apply loop, emitted in BOTH
    output modes. One emitter, so text and JSON cannot drift apart again."""
    releasable = [r["goal_id"] for r in report["abandoned"] if r["releasable"]]
    if releasable:
        print("RELEASABLE_IDS " + " ".join(releasable))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--team-state", help="path to team-state-read.sh --json output")
    ap.add_argument("--goals", help="path to the goal-queue JSON")
    ap.add_argument(
        "--threshold-minutes",
        type=float,
        default=DEFAULT_THRESHOLD_MINUTES,
        help=f"release age floor (default {DEFAULT_THRESHOLD_MINUTES})",
    )
    ap.add_argument(
        "--authoritative",
        action="store_true",
        help="the team-state read came from the authoritative store, not the "
        "local mirror. Without it NOTHING is releasable (guard-980).",
    )
    ap.add_argument("--json", action="store_true", help="emit the raw report")
    args = ap.parse_args()

    team_state = _load_json(args.team_state)
    goals_payload = _load_json(args.goals)
    goals = list(_iter_goals(goals_payload))

    # An unreadable team-state cannot be treated as "no rows" — that would make
    # every claim look abandoned. Downgrade to non-authoritative so the report
    # still prints but nothing can be released.
    authoritative = bool(args.authoritative and isinstance(team_state, dict))

    now, reader = datetime.now(), _carrier_reader()
    report = find_abandoned(
        goals,
        team_state,
        now,
        threshold_minutes=args.threshold_minutes,
        authoritative=authoritative,
        carrier_reader=reader,
    )
    # The class find_abandoned cannot see (): a row still names a claim
    # whose holder's carrier says it is gone. Report-only; nothing below acts on it.
    report.update(find_dead_holders(
        goals, team_state, now,
        threshold_minutes=args.threshold_minutes,
        carrier_reader=reader,
    ))
    report["team_state_readable"] = isinstance(team_state, dict)
    report["goals_readable"] = bool(goals)

    if args.json:
        print(json.dumps(report, indent=2))
        # The machine-readable tail must be emitted in BOTH modes. It used to be
        # text-only, so the wrapper's --apply loop found no ids under --json and
        # reported "nothing met all four keep-safe conditions" over a report that
        # said releasable_count=1 — the report and the action disagreeing, with
        # nothing saying so. The wrapper strips this line (`grep -v
        # '^RELEASABLE_IDS '`), so stdout stays valid JSON.
        _emit_releasable(report)
        return 0

    # Population beside the count, always — a bare finding count cannot be told
    # apart from a scan that read nothing (guard-2298, guard-3830).
    print(
        f"[abandoned-claim] scanned={report['scanned_goals']} "
        f"claimed_open={report['claimed_open']} "
        f"in_flight_rows={report['in_flight_rows']} "
        f"abandoned={report['abandoned_count']} "
        f"releasable={report['releasable_count']} "
        f"carrier_held={report['carrier_held']} "
        f"threshold={report['threshold_minutes']:.0f}m "
        f"authoritative={report['authoritative']} "
        f"dead_holder={report['dead_holder_count']} "
        f"dead_holder_examined={report['dead_holder_examined']} "
        f"dead_holder_unread={report['dead_holder_unread']}"
    )

    if not report["team_state_readable"]:
        print(
            "[abandoned-claim] WARN: team-state was UNREADABLE — every claim "
            "would look abandoned, so nothing is releasable. This is a plumbing "
            "fault, not a finding."
        )
    if report["scanned_goals"] == 0:
        print(
            "[abandoned-claim] WARN: scanned ZERO goals — the queue read was "
            "empty or misshapen. An empty scan is not a clean result."
        )

    for row in report["abandoned"]:
        age = "unknown" if row["age_minutes"] is None else f"{row['age_minutes']:.0f}m"
        mark = "RELEASABLE" if row["releasable"] else "hold"
        print(
            f"  {mark:10s} {row['goal_id']} claimed_by={row['claimed_by']} "
            f"age={age} | {row['title']}"
        )
        if row["releasable"] and row.get("carrier"):
            print(f"             holder carrier: {_carrier_text(row['carrier'])}")
        if row["hold_reasons"]:
            print(f"             held because: {'; '.join(row['hold_reasons'])}")

    # Never RELEASABLE and never in the marker: a release there must also clear the
    # row, and a stale carrier is also what a live Body with a broken heartbeat
    # writer reads (_abandoned_claim.py, THE SECOND CLASS).
    for row in report["dead_holders"]:
        age = "unknown" if row["age_minutes"] is None else f"{row['age_minutes']:.0f}m"
        print(
            f"  DEAD-HOLDER {row['goal_id']} claimed_by={row['claimed_by']} "
            f"age={age} | {row['title']}"
        )
        print(
            f"             holder carrier: {_carrier_text(row['carrier'])}; its "
            f"in_flight_bodies row {row['claimed_by_sid'][:8]} still names the goal"
        )
        print(
            "             a lead, not a finding: corroborate (diary rows after the "
            "claim, board posts and the ref tip of that sid; rb-12958 steps 1-3, "
            "rb-100338 legs) before `py -3 core/scripts/body-claims-release.py "
            f"--agent {row['claimed_by']} --sid {row['claimed_by_sid']} --dry-run`"
        )

    _emit_releasable(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
