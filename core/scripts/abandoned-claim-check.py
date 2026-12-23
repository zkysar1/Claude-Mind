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
(`_carrier_reader`); and, for a claim that carrier would let go, the holder's own
diary carrier through the sweep's `_holder_carrier_diary_probe` (`_diary_reader`,
g-115-16255). Both are storage-backend reads, not subprocesses, so the paragraph
above still holds.

`--apply` (claim take-back change 2, 2026-11-17) releases both kinds of RELEASABLE
row in-process, through the daemon client (_rt: HTTP, not a subprocess): the
abandoned rows (five keep-safe conditions) and the dead-holder rows (its own row
names the claim, its own carrier is stale past the row-reap bound from the store
of record). Each release is a compare-and-set as far as the daemon allows: the
goal is re-read just before, and released only while claimed_by, claimed_by_sid,
claimed_at and an open status all still match the scan (guard-5423, guard-7486).
The release route itself has no compare for this caller, so a re-claim landing
between that read and the release's file lock is the remaining window. A dead
holder's row is cleared after its release lands, only while an authoritative
re-read shows it still names the goal. Only a release whose response says it found
the claim posts the announcement (world goals only, guard-1610). The battery runs
this lane with --apply (precheck 0.5b.23).

Exit status is 0 on every path including findings — this is a report lane, and a
non-zero would make the precheck battery treat a healthy detection as a stage
failure. Read the OUTPUT, not the rc.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _abandoned_claim import (  # noqa: E402
    DEFAULT_THRESHOLD_MINUTES,
    SCANNED_STATUSES,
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


def _load_sweep(name: str):
    """stranded-claim-sweep.py, loaded by path: its file name is hyphenated, so it is
    loaded as test_carrier_doors_agree.py loads it."""
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parent / "stranded-claim-sweep.py")
    sweep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sweep)
    return sweep


def _carrier_reader():
    """The reader for keep-safe condition 5 (): stranded-claim-sweep's own
    `_body_carrier_verdict`, so the holder's carrier is read from the store of record
    and judged by gates.body_hold.evaluate_carrier exactly as the sweep, the goal
    selector and the claim endpoint judge it (test_carrier_doors_agree.py).

    A reader that cannot be built is an UNREADABLE carrier for every row, never a
    reason to release: find_abandoned reports those rows and releases nothing."""
    try:
        sweep = _load_sweep("stranded_claim_sweep_carrier")
        read, fresh = sweep._body_carrier_verdict, sweep.DEFAULT_CARRIER_FRESH_MINUTES
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        error = f"carrier reader unavailable ({type(exc).__name__}: {exc})"[:160]

        def unavailable(agent, sid):
            return "unreadable", {"error": error}

        return unavailable
    return lambda agent, sid: read(agent, sid, fresh)


def _diary_reader():
    """The diary rung of condition 5 (): stranded-claim-sweep's own
    `_holder_carrier_diary_probe`, so a row in the holder's diary carrier keeps a
    claim in this lane exactly when it keeps it in the sweep.

    A reader that cannot be built finds nothing, so the carrier verdict decides alone,
    which is this lane's behaviour before the rung (never a reason to release more)."""
    try:
        return _load_sweep("stranded_claim_sweep_diary")._holder_carrier_diary_probe
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        error = f"diary reader unavailable ({type(exc).__name__}: {exc})"[:160]

        def unavailable(agent, sid, goal_id, since_iso):
            return {"hit": False, "provenance": "error", "error": error}

        return unavailable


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


def _releasable_rows(report: dict) -> list:
    """(kind, row) for every row --apply may release: ONE list, so the marker, the
    report and the action name the same set (guard-6040)."""
    return ([("abandoned", r) for r in report["abandoned"] if r["releasable"]]
            + [("dead-holder", r) for r in report.get("dead_holders", [])
               if r.get("releasable")])


def _emit_releasable(report: dict) -> None:
    """Machine-readable tail naming the RELEASABLE ids of both kinds, emitted in
    BOTH output modes. One emitter, so text and JSON cannot drift apart again."""
    releasable = [r["goal_id"] for _kind, r in _releasable_rows(report)]
    if releasable:
        print("RELEASABLE_IDS " + " ".join(releasable))


_LANE = "abandoned-claim lane (precheck 0.5b.23)"


def _release_reason(kind: str, row: dict, threshold: float, reap: float) -> str:
    """What the released goal's release_negatives entry says (kind progress)."""
    if kind == "abandoned":
        return (f"{_LANE}: no in-flight row of either shape accounts for this claim, "
                f"it is past the {threshold:.0f}m threshold, the team-state read was "
                f"authoritative, and the holder session's body-heartbeat carrier does "
                f"not read live, and no row for this goal in the last "
                f"{threshold:.0f}m was read from its diary carrier. Returned to the "
                f"pool; notes preserved.")
    age = row["carrier"].get("age_minutes")
    return (f"{_LANE}, dead holder: the holder session's own in_flight_bodies row "
            f"still names this claim, the claim is past the {threshold:.0f}m "
            f"threshold, the team-state read was authoritative, and that session's "
            f"body-heartbeat carrier, read from the store of record, is {age:.0f}m "
            f"stale (>= {reap:.0f}m), and no row for this goal in the last "
            f"{threshold:.0f}m was read from its diary carrier. Returned to the pool "
            f"and the row removed; notes preserved.")


def _announcement(kind: str, row: dict, caller: str, row_note: str) -> str:
    carrier = row.get("carrier") or {}
    sid = str(row.get("claimed_by_sid") or "")
    if not sid or carrier.get("verdict") in (None, "no-sid"):
        held = "the claim records no session id, so no carrier was read"
    elif carrier.get("age_minutes") is not None:
        held = (f"its body-heartbeat carrier read {carrier['verdict']}, "
                f"{carrier['age_minutes']:.0f}m old, from the store of record")
    else:
        held = f"its body-heartbeat carrier read {carrier['verdict']} in the store of record"
    parts = [f"RELEASING {row['goal_id']} -- returned to the world queue as pending "
             f"by the {_LANE} running as {caller}.",
             f"Holder: {row['claimed_by']}"
             + (f" session {sid[:6]}" if sid else "")
             + f", claim {row['age_minutes']:.0f}m old; {held}."]
    if kind == "abandoned":
        parts.append("No in-flight row of either shape named the goal.")
    else:
        parts.append("Its in_flight_bodies row still named the goal. " + row_note)
    parts.append("If you were working this goal, your claim was released without "
                 "your knowledge -- re-claim before resuming.")
    return " ".join(parts)


def _reread_goal(rt, goal_id: str):
    """(record, None) from a fresh read of one goal, or (None, why)."""
    try:
        raw = rt.rt_call("GET", "/v1/aspirations/query", query={
            "goal_field_name": "id", "goal_field_value": goal_id, "full": "true"})
        recs = json.loads(raw or "[]")
    except Exception as exc:  # noqa: BLE001 — RtError, transport, bad JSON
        return None, f"re-read failed ({type(exc).__name__}: {exc})"[:200]
    hits = [r for r in recs if isinstance(r, dict)
            and goal_id in (r.get("id"), r.get("goal_id"))]
    if len(hits) != 1:
        return None, f"re-read found {len(hits)} records for the id"
    return hits[0], None


def _claim_moved(row: dict, cur: dict) -> str | None:
    """Why the claim no longer matches the scan (compare-and-set), or None."""
    now_at = cur.get("claimed_at") or cur.get("started")
    if cur.get("status") not in SCANNED_STATUSES:
        return f"status is now {cur.get('status')}"
    if (cur.get("claimed_by"), str(cur.get("claimed_by_sid") or ""), now_at) != (
            row["claimed_by"], str(row.get("claimed_by_sid") or ""), row["claimed_at"]):
        return (f"claim is now {cur.get('claimed_by')}/"
                f"{str(cur.get('claimed_by_sid') or '')[:6]} at {now_at}")
    return None


def _read_shard(agent: str):
    """(row, provenance) for `agent`'s team-state shard, from the store of record."""
    try:
        from _paths import WORLD_DIR
        from _team_state import read_shard_authoritative_with_provenance
        return read_shard_authoritative_with_provenance(str(WORLD_DIR), agent)
    except Exception as exc:  # noqa: BLE001
        return None, f"error: {type(exc).__name__}: {exc}"[:160]


def _clear_dead_row(rt, read_shard, row: dict) -> str:
    """Remove the dead holder's row if an authoritative re-read still shows it
    naming the goal. Returns a sentence for the output and the announcement."""
    holder, sid, gid = str(row["claimed_by"]), str(row["claimed_by_sid"]), row["goal_id"]
    shard, prov = read_shard(holder)
    if prov != "authoritative" or not isinstance(shard, dict):
        return (f"The row was NOT removed: the re-read of {holder}'s team-state came "
                f"from {prov}, so the goal may stay hidden until {holder}'s own "
                f"sweep reaps it.")
    bodies = shard.get("in_flight_bodies")
    now_row = bodies.get(sid) if isinstance(bodies, dict) else None
    if not (isinstance(now_row, dict) and now_row.get("goal_id") == gid):
        return "The row had already gone or moved to another goal; nothing removed."
    try:
        resp = json.loads(rt.rt_call("POST", "/v1/team-state/clear-body-row",
                                     query={"agent": holder, "sid": sid}) or "{}")
    except Exception as exc:  # noqa: BLE001
        return f"Removing the row FAILED ({type(exc).__name__}: {exc})"[:200] + "."
    if not resp.get("removed"):
        return "The row clear found nothing to remove."
    return (f"This lane removed it; that write stamps {holder}'s team-state "
            f"last_active, so {holder} may read alive for a while (guard-3604).")


def apply_releases(report: dict, *, rt, read_shard=_read_shard, caller: str,
                   caller_sid: str | None, say=print) -> dict:
    """Release every RELEASABLE row (both kinds), each as a compare-and-set.

    Returns counts: released, skipped (claim moved or re-read failed), lost (the
    release found no claim: another release landed first, so no announcement),
    failed (the release call errored)."""
    out = {"released": 0, "skipped": 0, "lost": 0, "failed": 0}
    threshold = report.get("threshold_minutes", DEFAULT_THRESHOLD_MINUTES)
    reap = report.get("reap_minutes", 180.0)
    targets = _releasable_rows(report)
    if not targets:
        say("[abandoned-claim] --apply: nothing met all five keep-safe conditions, "
            "and no dead holder met the release rule")
        return out
    for kind, row in targets:
        gid = row["goal_id"]
        cur, why = _reread_goal(rt, gid)
        moved = why or _claim_moved(row, cur)
        if moved:
            out["skipped"] += 1
            say(f"[abandoned-claim] NOT released {gid}: {moved} (compare-and-set)")
            continue
        source = cur.get("source") or "world"
        query = {"id": gid, "source": source, "reason_kind": "progress",
                 "reason": _release_reason(kind, row, threshold, reap)}
        if caller_sid:
            query["sid"] = caller_sid
        try:
            resp = json.loads(rt.rt_call("POST", "/v1/aspirations/release",
                                         query=query) or "{}")
        except Exception as exc:  # noqa: BLE001 — loud, with the tool's message
            out["failed"] += 1
            say(f"[abandoned-claim] release FAILED for {gid} — left claimed: "
                f"{str(exc)[:300] or 'no diagnostic'}")
            continue
        if not resp.get("had_claim") or resp.get("released") is False:
            out["lost"] += 1
            say(f"[abandoned-claim] {gid}: the release found no claim to clear "
                f"(another release landed first); no announcement")
            continue
        out["released"] += 1
        row_note = _clear_dead_row(rt, read_shard, row) if kind == "dead-holder" else ""
        say(f"[abandoned-claim] released {gid} (notes preserved)"
            + (f" — {row_note}" if row_note else ""))
        if source != "world":
            continue  # a private queue: no partner can select it (guard-1610 scope)
        try:
            rt.rt_call("POST", "/v1/board/post", query={
                "channel": "coordination", "type": "release", "author": caller,
                "tags": f"{gid},{row['claimed_by']}"},
                body=_announcement(kind, row, caller, row_note))
        except Exception as exc:  # noqa: BLE001 — the release stands; say so
            say(f"[abandoned-claim] ANNOUNCE-FAILED {gid}: {str(exc)[:200]} — the "
                f"goal IS released; post the release by hand (guard-1610)")
    return out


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
    ap.add_argument(
        "--apply",
        action="store_true",
        help="release every RELEASABLE row of both kinds, each re-read first "
        "(compare-and-set), and announce each landed world release. Without it "
        "the lane only reports.",
    )
    import _lane_routing as _lr  # noqa: PLC0415  shared breadcrumb + cooldown (item 329)

    _lr.add_arguments(ap)
    args = ap.parse_args()

    team_state = _load_json(args.team_state)
    goals_payload = _load_json(args.goals)
    goals = list(_iter_goals(goals_payload))

    # An unreadable team-state cannot be treated as "no rows" — that would make
    # every claim look abandoned. Downgrade to non-authoritative so the report
    # still prints but nothing can be released.
    authoritative = bool(args.authoritative and isinstance(team_state, dict))

    now, reader, diary = datetime.now(), _carrier_reader(), _diary_reader()
    report = find_abandoned(
        goals,
        team_state,
        now,
        threshold_minutes=args.threshold_minutes,
        authoritative=authoritative,
        carrier_reader=reader,
        diary_reader=diary,
    )
    # The class find_abandoned cannot see (): a row still names a claim
    # whose holder's carrier says it is gone. --apply releases the rows it marks
    # releasable (claim take-back change 2) and clears their rows.
    report.update(find_dead_holders(
        goals, team_state, now,
        threshold_minutes=args.threshold_minutes,
        carrier_reader=reader,
        authoritative=authoritative,
        diary_reader=diary,
    ))
    report["team_state_readable"] = isinstance(team_state, dict)
    report["goals_readable"] = bool(goals)
    if args.post_routing:
        report.update(_route(report, args, _lr))

    if args.json:
        print(json.dumps(report, indent=2))
        # The machine-readable tail must be emitted in BOTH modes. It used to be
        # text-only, so the wrapper's --apply loop found no ids under --json and
        # reported "nothing met all four keep-safe conditions" over a report that
        # said releasable_count=1 — the report and the action disagreeing, with
        # nothing saying so. The wrapper strips this line (`grep -v
        # '^RELEASABLE_IDS '`), so stdout stays valid JSON.
        _emit_releasable(report)
        if args.apply:  # release lines go to stderr: stdout stays the JSON
            _apply(report, lambda *a: print(*a, file=sys.stderr))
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
        f"diary_held={report['diary_held']} "
        f"threshold={report['threshold_minutes']:.0f}m "
        f"authoritative={report['authoritative']} "
        f"dead_holder_diary_live={report['dead_holder_diary_live']} "
        f"dead_holder_releasable={report['dead_holder_releasable']} "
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

    # A dead holder is releasable only under the row reaper's rule (stale, its own
    # carrier, store of record, past the reap bound), because the release also
    # deletes the row; a stale carrier is also what a live Body with a broken
    # heartbeat writer reads (_abandoned_claim.py, THE SECOND CLASS).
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
        if row.get("releasable"):
            print(
                "             RELEASABLE: the holder's own carrier, stale in the store "
                f"of record past the {report['reap_minutes']:.0f}m row-reap bound; "
                "--apply releases the claim (re-read first) and removes that row"
            )
            continue
        print(
            f"             held because: {'; '.join(row.get('hold_reasons') or [])}; "
            "a lead, not a finding: corroborate (diary rows after the "
            "claim, board posts and the ref tip of that sid; rb-12958 steps 1-3, "
            "rb-100338 legs) before `py -3 core/scripts/body-claims-release.py "
            f"--agent {row['claimed_by']} --sid {row['claimed_by_sid']} --dry-run`"
        )

    if args.post_routing:
        print(f"[abandoned-claim] {_lr.summary(report)}")
    _emit_releasable(report)
    if args.apply:
        _apply(report, print)
    return 0


def _route(report: dict, args, lr) -> dict:
    """The holder's-lane breadcrumb for each REPORT-ONLY row (route by lane,
    guard-1007), under the shared cooldown. A RELEASABLE row is --apply's. On a
    read that is not authoritative NOTHING routes: a mirror read shows zero
    in-flight rows and the whole fleet abandoned (guard-980), so routing it would
    post that false positive to every lane."""
    rows = ([r for r in report["abandoned"] if not r["releasable"]]
            + [r for r in report.get("dead_holders", []) if not r.get("releasable")])
    if not (report["authoritative"] and report["team_state_readable"]
            and report["scanned_goals"]):
        rows = []
    transport = None
    if not (args.board_routing_log or args.no_board):
        import _rt  # noqa: PLC0415 — the daemon client: this CLI spawns nothing

        transport = lr.rt_transport(_rt, "abandoned-claim-check")

    def describe(row, lane):
        age = row.get("age_minutes")
        return (f"Abandoned-claim lane (0.5b.23): [{row['goal_id']}] claimed by {lane}, "
                f"{'?' if age is None else f'{age:.0f}'}m old, no in-flight row "
                f"releases it here (held: {'; '.join(row.get('hold_reasons') or []) or '-'})"
                f" — routing to lane {lane}. Report-only: no claim was released. "
                f"{row.get('title') or ''}")

    return lr.route_hits(rows, lane="abandoned-claim", owner_of=lambda r: r.get("claimed_by"),
                         describe=describe, cooldown_hours=args.cooldown_hours, post=True,
                         board_log_path=args.board_routing_log, no_board=args.no_board,
                         transport=transport, who="abandoned-claim-check")


def _apply(report: dict, say) -> None:
    """--apply through the real daemon client, as the calling agent."""
    import _rt  # noqa: PLC0415 — only --apply talks to the daemon

    apply_releases(report, rt=_rt, caller=os.environ.get("MIND_AGENT") or "unknown",
                   caller_sid=(os.environ.get("MIND_SID") or "").strip() or None,
                   say=say)


if __name__ == "__main__":
    sys.exit(main())
