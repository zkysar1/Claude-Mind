#!/usr/bin/env python3
"""Unit-level claim for deliberately multi-unit goals ().

WHAT THIS EXISTS FOR. ``aspirations-claim.sh`` claims a GOAL. A deliberately
multi-unit goal (g-326-422: "wire the 11 templates, one at a time, one PR each")
is NON-TERMINAL by its own instruction, so each Body claims it, does ONE unit,
and RELEASES. The claim is free again within minutes and nothing anywhere
records which UNIT is in flight. ``partner_in_flight`` and the duplication gate
both see an unclaimed goal, correctly. Measured 2026-08-19: two alpha Bodies
built ``reflection_focal_points.j2`` concurrently; PR #32 landed as f554a79 while
PR #33 was still building it, and #33 was closed as a duplicate. One full unit of
work — schema, 11 tests, manifest edits, a 6-case live A/B, an E2E and two full
suite runs — was wasted.

WHY THE BOARD AND NOT A FIELD ON THE GOAL RECORD. The suggested shapes were (a) a
``unit_in_flight`` lease field on the goal record or (b) a board pre-claim, with
a stated preference for whichever composes with the EXISTING claim record. The
goal record loses on a mechanism, not on taste:

  ``coordination_merge._merge_goal`` reconciles two copies of one goal by an
  LWW base pick (``out = dict(win)`` on newer ``last_modified``). The claim pair
  survives concurrent writes only because it is named EXPLICITLY in the
  conflict branch -- ``_diff_agent or _diff_body`` -> first-claim-wins on
  ``claimed_at``, with ``claimed_by_sid`` moved as part of the same unit
  (g-306-132-c). A NEW field gets none of that: it rides the LWW base pick, so
  the second Body's write silently wins whenever its snapshot is newer. That is
  the precise failure the field would have been added to prevent, and it would
  present as a working mechanism on one box.

The board is append-only and cross-box replicated (guard-997: it survives the
partition a blocked merge IS), which is the write semantics a claim actually
needs. ``claim`` and ``release`` are already VALID_MESSAGE_TYPES, so this adds no
parallel claim surface -- it uses the one the fleet already coordinates on.

WHY NOT A BETTER HANDOFF NOTE. The goal is explicit that a prose remedy is wrong
by construction: unit 1's ``progress_note`` named the next unit, and Phase 2.9
makes every claimer read it, so a note naming a specific next unit is a MAGNET --
it deterministically steers every reader to the SAME unit, and the better the
note, the more reliably two Bodies collide. Writing no note collides too, via the
"narrowest first" rule the goal itself states. This module therefore reads and
writes a STRUCTURED marker and never consults prose.

IDENTITY IS THE SESSION, NOT THE AGENT. A worker Body and its reducer are both
``alpha``; only the session id separates them (the same reason
``_merge_goal._diff_body`` exists, and the same reason the claim guard in
``aspirations.py cmd_update_goal`` calls the SID condition PRIMARY). Board
records already carry ``session_id`` from ``MIND_SID``, so no schema change is
needed here either.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent

CHANNEL = "coordination"
TAG = "unit-claim"

# The structured marker. Deliberately strict and machine-only: a claim that can
# be expressed in prose is a claim a reader has to interpret, which is the
# failure mode this module exists to remove.
_MARKER_RE = re.compile(
    r"^UNIT-(?P<verb>CLAIM|RELEASE)\s+goal=(?P<goal>[A-Za-z0-9._-]+)\s+"
    r"unit=(?P<unit>\S+)\s*$",
    re.MULTILINE,
)

# Units are usually file paths (``reflection_focal_points.j2``,
# ``experiment/correlation_discovery.py``), so the charset admits ``/`` and
# ``.``; whitespace is excluded because the marker is whitespace-delimited.
_UNIT_RE = re.compile(r"^[A-Za-z0-9._/-]+$")

DEFAULT_LEASE_HOURS = 4.0


# --------------------------------------------------------------------------
# Pure logic (no I/O -- this is the part the two-Body test drives directly)
# --------------------------------------------------------------------------

def parse_marker(text):
    """Extract ``(verb, goal_id, unit)`` from a board message, or None.

    Returns the FIRST marker only. A message carrying two markers is malformed
    by construction (one post = one claim), and silently honouring the second
    would let a crafted post release someone else's unit as a side effect.
    """
    if not isinstance(text, str):
        return None
    m = _MARKER_RE.search(text)
    if not m:
        return None
    return (m.group("verb"), m.group("goal"), m.group("unit"))


def _parse_ts(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


def _unit_key(unit):
    """Comparison form of a unit token: case-folded, one trailing ``.sh`` dropped.

    The lease is keyed on a free-form string, so two Bodies naming the same
    wrapper ``x`` and ``x.sh`` both acquired cleanly and built it twice
    (g-115-7170, measured 2026-08-22). Claims and releases are matched on this
    form; the marker and ``status`` keep the token as the Body typed it, and
    ``status`` flags two live rows that share the form. Units that merely look
    alike (``x.j2``, ``x-write``, ``x.sh.bak``) stay distinct, because a hard
    reject on a near-neighbour would block real work.
    """
    key = (unit or "").casefold()
    return key[:-3] if key.endswith(".sh") else key


def live_claims(records, *, now, lease_hours):
    """Map ``(goal_id, unit) -> claim record`` for every UNEXPIRED, UNRELEASED claim.

    Records may arrive in any order (the board is append-only but two boxes
    interleave on sync), so this makes no ordering assumption. Every claim is
    kept, each is cancelled only by a release from its OWN session at-or-after
    it, and the newest SURVIVOR holds the unit. A release by a DIFFERENT session
    cannot clear a claim -- otherwise a peer could free a live unit and re-create
    the collision. A release matches a claim on the unit's comparison form
    (``_unit_key``), so releasing ``x.sh`` clears the holder's own claim posted
    as ``x``: ``acquire`` answers ``already-mine`` for either spelling, and a
    Body that trusts that answer must be able to release by it.

    KEEPING EVERY CLAIM, NOT JUST THE NEWEST, IS LOAD-BEARING. With
    newest-claim-only bookkeeping the sequence [A claims, B claims anyway
    (--force or a sync race), B releases] resolves to "free" -- B's release
    cancels the record that shadowed A's, and A's still-live claim has already
    been discarded. The unit then reads free while A is mid-build, which is the
    duplicate this module exists to prevent. Fail direction matters more than
    likelihood here: the cost of remembering an extra claim is a dict entry.
    """
    claims = {}    # key -> [(ts, rec), ...]
    releases = {}  # ((goal, unit comparison form), sid) -> newest release ts
    for rec in records:
        if not isinstance(rec, dict):
            continue
        parsed = parse_marker(rec.get("text"))
        if not parsed:
            continue
        verb, goal, unit = parsed
        ts = _parse_ts(rec.get("timestamp"))
        key = (goal, unit)
        if verb == "CLAIM":
            # An unparseable timestamp is KEPT, not dropped -- see the fail
            # direction note below.
            claims.setdefault(key, []).append((ts, rec))
        elif ts is not None:
            # A release with an unparseable timestamp cannot be shown to
            # postdate any claim, so it supersedes nothing (parity with
            # goal-pickup-coordination-check.supersede_released_claims).
            rkey = ((goal, _unit_key(unit)), rec.get("session_id") or "")
            if rkey not in releases or ts > releases[rkey]:
                releases[rkey] = ts

    cutoff = now - timedelta(hours=lease_hours)
    out = {}
    for key, entries in claims.items():
        canon = (key[0], _unit_key(key[1]))
        survivors = []
        for ts, rec in entries:
            # FAIL DIRECTION, adopted from the fleet's existing posture in
            # goal-pickup-coordination-check.supersede_released_claims: "an
            # unparseable timestamp on either side KEEPS the claim (a false
            # yield is cheaper than a missed race)". An unaged claim cannot be
            # expired by the lease, so it holds until someone passes --force --
            # which is an escape hatch that probe does NOT have, making this
            # posture strictly safer here than there. Dropping the record
            # instead would report the unit FREE, i.e. fail in the
            # duplicate-producing direction, which is the one thing this module
            # must never do.
            if ts is not None and ts < cutoff:
                continue  # lease expired -- a dead Body must not wedge a unit
            rel_ts = releases.get((canon, rec.get("session_id") or ""))
            if rel_ts is not None and ts is not None and rel_ts >= ts:
                continue  # released by its own author
            survivors.append((ts, rec))
        if survivors:
            # None sorts oldest, so a well-formed claim wins the holder slot
            # over a malformed peer while the malformed one still blocks.
            out[key] = max(survivors, key=lambda pair: pair[0] or datetime.min)[1]
    return out


def decide(records, *, goal_id, unit, my_sid, now, lease_hours):
    """Should this Body start work on ``unit`` of ``goal_id``?

    Verdicts:
      ``free``          -- nothing live; acquire it.
      ``already-mine``  -- this Body already holds it (idempotent re-entry after
                           an autocompact resume; NOT an error).
      ``held``          -- another Body holds an unexpired claim. REFUSE.
      ``unprovable``    -- a live claim exists but this request carries no
                           session id, so it cannot be shown to be ours.

    ``unprovable`` REFUSES, matching ``aspirations.py cmd_update_goal``'s
    ``_sid_unprovable`` branch: if the check goes quiet whenever the caller omits
    the sid, unsetting MIND_SID defeats it entirely. The asymmetry is the reason
    -- a false refusal costs a stalled unit that ``--force`` clears in seconds,
    while a false allow costs the duplicated unit this module exists to prevent.
    """
    live = live_claims(records, now=now, lease_hours=lease_hours)
    holder = live.get((goal_id, unit))
    if holder is None:
        # The same unit spelled another way is still one unit ().
        want = _unit_key(unit)
        for (live_goal, live_unit), rec in sorted(live.items()):
            if live_goal == goal_id and _unit_key(live_unit) == want:
                holder = rec
                break
    if holder is None:
        return {"verdict": "free", "holder": None}
    holder_sid = holder.get("session_id") or ""
    if not my_sid:
        return {"verdict": "unprovable", "holder": holder}
    if holder_sid and holder_sid == my_sid:
        return {"verdict": "already-mine", "holder": holder}
    return {"verdict": "held", "holder": holder}


def goal_closed(rows):
    """Is the GOAL itself closed? A closed goal has no unit left to start.

    ``decide()`` reads only the board's unit markers, so on its own it grants a unit
    of a goal that is already completed. Measured 2026-11-09 on g-374-1592: a worker
    Body released it with progress at 01:11:05, another session completed it at
    01:51:03, and the first Body unit-claimed it again at 02:03:16 -- rc 0, since
    the board's unit markers held nothing to refuse it. The worker loop's Phase 3.4 asks this
    question after a pause; nothing asked it at the moment a unit starts.

    ``rows`` is ``{store: goal record}`` from the per-goal query, or None when it
    could not be read. Only CLEAN rows count: a row carrying ``read_from`` came from
    a peer mirror and can lag the store of record (the rule
    ``goal-store-resolve.py --completed-elsewhere`` applies).

    Returns ``(verdict, evidence)``:
      ``terminal`` -- every clean row's status is terminal: refuse.
      ``open``     -- at least one clean row is not terminal.
      ``unknown``  -- no clean row (the query failed or matched nothing, or only
                      mirror rows came back). An unread status is no evidence
                      either way, so it cannot refuse: the caller decides as it
                      did before this check existed, and says so.
    """
    from aspirations import TERMINAL_GOAL_STATUSES  # the store's own set, not a copy

    clean = {s: r for s, r in sorted((rows or {}).items())
             if isinstance(r, dict) and not r.get("read_from")}
    if not clean:
        return "unknown", {}
    statuses = {s: str(r.get("status") or "").strip().lower() for s, r in clean.items()}
    evidence = {"goal_status": statuses}
    for r in clean.values():
        if r.get("completed_at"):
            evidence["completed_at"] = r.get("completed_at")
            evidence["completed_by_sid"] = r.get("completed_by_sid")
            break
    if all(st in TERMINAL_GOAL_STATUSES for st in statuses.values()):
        return "terminal", evidence
    return "open", evidence


def goal_claim_holder(rows, my_sid):
    """Does THIS session hold the goal-level claim a unit lease rests on?

    A unit lease marks one unit of a goal in flight, and only the session that
    claimed the goal may start one. Measured 2026-11-07 on g-374-408: a session
    holding no claim on the goal was granted u5 (4 h lease), and the real holder's
    own acquire was then refused (g-115-14667).

    ``rows`` is the same ``{store: goal record}`` ``goal_closed`` reads, with the
    same clean-rows-only rule. Returns ``(verdict, evidence)``:
      ``mine``    -- a clean row names ``my_sid`` in ``claimed_by_sid``.
      ``other``   -- clean rows exist and none names ``my_sid``; ``holders`` maps
                     each store to its ``claimed_by_sid`` ('' when unclaimed).
      ``unknown`` -- no clean row, or no session id to compare: no evidence either
                     way, so it cannot refuse.
    """
    clean = {s: r for s, r in sorted((rows or {}).items())
             if isinstance(r, dict) and not r.get("read_from")}
    if not clean or not my_sid:
        return "unknown", {}
    holders = {s: str(r.get("claimed_by_sid") or "").strip() for s, r in clean.items()}
    if my_sid in holders.values():
        return "mine", {}
    return "other", {"holders": holders}


# --------------------------------------------------------------------------
# I/O
# --------------------------------------------------------------------------

def load_lease_hours(project_root=PROJECT_ROOT):
    """Read ``multi_agent.claim_timeout_hours`` -- the SAME lease the goal-level
    claim uses (``aspirations_write._load_claim_timeout_hours``). Reused rather
    than re-declared so a unit claim can never outlive the goal claim that
    contains it. Fail-open to the historical 4.0 on any read error.
    """
    try:
        from _yaml_load import safe_load as _safe_load
        cfg = _safe_load(
            (project_root / "core" / "config" / "aspirations.yaml").read_text(encoding="utf-8")
        ) or {}
        ma = cfg.get("multi_agent") or {}
        if "claim_timeout_hours" not in ma:
            return DEFAULT_LEASE_HOURS
        v = ma["claim_timeout_hours"]
        return DEFAULT_LEASE_HOURS if v is None else float(v)
    except Exception:
        return DEFAULT_LEASE_HOURS


def _refresh_board_cache(since):
    """Pull the coordination channel from the store of record before deciding.

    THE READ HALF IS CACHED WHILE THE WRITE HALF IS WRITE-THROUGH, AND THAT
    ASYMMETRY IS THE WHOLE DEFECT. This module's own docstring argues the board
    is "append-only and cross-box replicated ... which is the write semantics a
    claim actually needs" -- true, and it settles only the WRITE side. Nothing
    ever checked whether a READ sees a peer's just-written claim. It does not:
    ``coordination.jsonl`` is merge-registered and is served to readers from a
    LOCAL cache that converges on a sync cadence.

    So ``decide()`` was never the defect, and its tests were never wrong --
    ``test_second_body_same_unit_is_refused`` has passed since day one. It is
    handed records that do not contain the peer, and returns the only verdict
    those records support (guard-1943: pinning the writer says nothing about
    the wiring).

    Measured 2026-09-03 (own-cloud): two alpha Bodies claimed the SAME
    unit of g-368-77 nineteen seconds apart, both rc=0, and both built the same
    production IAM role. The same day, the local copy of ``coordination.jsonl``
    was missing 3 records that existed in the store of record -- seconds old,
    written by two OTHER Bodies. ``force_fresh`` returned them in 0.30s and
    refreshed the on-disk cache IN PLACE, so the canonical ``board-read.sh``
    below then sees current data: no second reader, and no re-implementation of
    its channel/type/tag/since filtering (guard-2676, no-transcription).

    FAIL DIRECTION -- REFUSE, never degrade. A refresh failure leaves a stale
    cache, and a stale cache reports "the unit is free": the duplicate-producing
    answer this module exists to prevent. So this exits 2 exactly as
    ``_read_board`` already does for a failed board-read, rather than warning
    and continuing (verify-before-assuming rule 4: a silenced read is zero
    signals, not one).

    NOT CALLED FOR ``release``. A release neither reads nor needs exclusivity
    (``main`` discards the records for that command), so making a release
    depend on remote reachability would let a network blip wedge a unit for a
    full lease -- failing in the direction this module is built to avoid.

    On ``LocalBackend`` ``force_fresh`` is a documented no-op (the local file IS
    the store), so ``STORAGE_BACKEND=local`` runs are byte-identically
    unaffected.

    DATE SEGMENTS TOO (g-358-183). ``board-read.sh`` reads the base file AND the
    channel's date segments, so a segmented writer's peer claim sits in
    ``<channel>-<date>.jsonl`` and a base-only refresh leaves it out. Every
    segment whose UTC date the ``since`` window touches is refreshed BY NAME: a
    force_fresh read also pulls a segment this box has never had, which is what
    lets the daemon's local enumeration list it. ``FileNotFoundError`` on a
    segment means no segment exists for that day (every day, until a segmented
    writer lands), so it is not a failure. Any other error still refuses.
    """
    try:
        from _paths import WORLD_DIR
        import storage_backend
        from _board_paths import live_name, segment_name

        board = Path(WORLD_DIR) / "board"
        backend = storage_backend.get_backend()
        backend.read_text(str(board / live_name(CHANNEL)), force_fresh=True)
        day, today = since.date(), datetime.now().date()
        while day <= today:
            try:
                backend.read_text(str(board / segment_name(CHANNEL, day)),
                                  force_fresh=True)
            except FileNotFoundError:
                pass
            day += timedelta(days=1)
    except Exception as exc:
        print(f"[unit-claim] board cache refresh failed "
              f"({type(exc).__name__}: {exc}) -- REFUSING rather than deciding "
              f"exclusivity from a cache that may not contain a peer's claim.",
              file=sys.stderr)
        raise SystemExit(2)


def _read_board(since_hours, *, fresh=True):
    """Fetch recent unit-claim traffic via the canonical wrapper.

    Both ``claim`` and ``release`` types are needed, and ``board-read.sh``
    filters to ONE type per call, so this makes two calls and concatenates.
    """
    window_hours = int(since_hours) + 1
    if fresh:
        _refresh_board_cache(datetime.now() - timedelta(hours=window_hours))

    from _runtime_bash import bash_cmd

    script = str(PROJECT_ROOT / "core" / "scripts" / "board-read.sh")
    records = []
    for msg_type in ("claim", "release"):
        proc = subprocess.run(
            bash_cmd(script, "--channel", CHANNEL, "--type", msg_type,
                     "--tag", TAG, "--since", f"{window_hours}h", "--json"),
            capture_output=True, text=True, cwd=str(PROJECT_ROOT),
        )
        if proc.returncode != 0:
            # Loud, never silent: a swallowed read error would present as an
            # empty board, i.e. "the unit is free" -- the exact wrong answer
            # (verify-before-assuming rule 4: a silenced command is zero
            # signals, not one).
            print(f"[unit-claim] board-read {msg_type} failed rc={proc.returncode}: "
                  f"{proc.stderr.strip()}", file=sys.stderr)
            raise SystemExit(2)
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records


def _post(verb, goal_id, unit, note):
    from _runtime_bash import bash_cmd

    script = str(PROJECT_ROOT / "core" / "scripts" / "board-post.sh")
    text = f"UNIT-{verb} goal={goal_id} unit={unit}"
    if note:
        text += f"\n{note}"
    proc = subprocess.run(
        bash_cmd(script, "--channel", CHANNEL,
                 "--type", "claim" if verb == "CLAIM" else "release",
                 "--tags", f"{TAG},{goal_id}"),
        input=text, capture_output=True, text=True, cwd=str(PROJECT_ROOT),
    )
    if proc.returncode != 0:
        print(f"[unit-claim] board-post failed rc={proc.returncode}: "
              f"{proc.stderr.strip()}", file=sys.stderr)
        raise SystemExit(2)
    return proc.stdout.strip()


def _goal_rows(goal_id):
    """``{store: goal record}`` for ``goal_id`` from goal-store-resolve.py's per-goal
    query -- that read's one implementation, loaded by path for its hyphenated name.
    ``{}`` when the query answered nothing and None when the reader could not be
    built; ``goal_closed`` reads both as ``unknown``."""
    try:
        spec = importlib.util.spec_from_file_location(
            "goal_store_resolve", HERE / "goal-store-resolve.py")
        resolver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(resolver)
        return resolver._query_holders(goal_id)
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        print(f"[unit-claim] goal record reader unavailable "
              f"({type(exc).__name__}: {exc})", file=sys.stderr)
        return None


def _describe(rec, now):
    ts = _parse_ts(rec.get("timestamp"))
    age = "unknown age" if ts is None else f"{(now - ts).total_seconds() / 60:.0f} min ago"
    return (f"session {rec.get('session_id') or '(none)'} "
            f"(author {rec.get('author') or '?'}, {age}, {rec.get('id')})")


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="unit-claim",
        description="Unit-level claim for deliberately multi-unit goals (g-306-322).",
    )
    ap.add_argument("command", choices=("acquire", "release", "status"))
    ap.add_argument("goal_id")
    ap.add_argument("unit", nargs="?")
    ap.add_argument("--force", metavar="JUSTIFICATION",
                    help="Proceed despite a live claim; the justification is posted.")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.command in ("acquire", "release"):
        if not args.unit:
            ap.error(f"{args.command} requires a unit token")
        if not _UNIT_RE.match(args.unit):
            ap.error(f"unit token {args.unit!r} must match {_UNIT_RE.pattern} "
                     "(no whitespace -- the marker is whitespace-delimited)")

    now = datetime.now()
    lease = load_lease_hours()
    my_sid = os.environ.get("MIND_SID", "").strip()

    if args.command == "acquire" and not args.force:
        goal_rows = _goal_rows(args.goal_id)
        closed, evidence = goal_closed(goal_rows)
        if closed == "terminal":
            states = ", ".join(f"{s} {st}" for s, st in evidence["goal_status"].items())
            when = (f", completed {evidence['completed_at']} by session "
                    f"{evidence.get('completed_by_sid') or '(unstamped)'}"
                    if evidence.get("completed_at") else "")
            print(
                f"REFUSED: {args.goal_id} is CLOSED ({states}{when}). A closed goal "
                f"has no unit left to start. DO NOT START THIS UNIT, and do not pick "
                f"another unit of this goal: release your goal claim if you hold one "
                f"and go back to selection. If the goal was re-opened after this "
                f"read, re-run with --force \"<justification>\".",
                file=sys.stderr)
            if args.json:
                print(json.dumps({"verdict": "terminal", "acquired": False,
                                  "goal_id": args.goal_id, "unit": args.unit,
                                  **evidence, "lease_hours": lease}, indent=2))
            return 1
        if closed == "unknown":
            print(f"[unit-claim] {args.goal_id}'s own record could not be read, so "
                  f"whether the goal is closed was NOT checked; deciding from the "
                  f"board's unit markers alone.", file=sys.stderr)
        holder_verdict, holder_evidence = goal_claim_holder(goal_rows, my_sid)
        if holder_verdict == "other":
            holders = holder_evidence["holders"]
            named = sorted({h for h in holders.values() if h})
            who = (f"held by session {', '.join(named)}" if named
                   else "held by no session")
            print(
                f"REFUSED: this session ({my_sid}) does not hold the goal claim on "
                f"{args.goal_id}, which is {who}. A unit lease rests on the goal "
                f"claim. DO NOT START THIS UNIT: claim the goal first "
                f"(aspirations-claim.sh), as its own call, or go back to selection. "
                f"If the claim was taken after this read, re-run with "
                f"--force \"<justification>\".",
                file=sys.stderr)
            if args.json:
                print(json.dumps({"verdict": "not-goal-holder", "acquired": False,
                                  "goal_id": args.goal_id, "unit": args.unit,
                                  "goal_claim_holders": holders,
                                  "lease_hours": lease}, indent=2))
            return 1

    records = _read_board(lease, fresh=(args.command != "release"))

    if args.command == "status":
        live = live_claims(records, now=now, lease_hours=lease)
        rows = [{"goal_id": g, "unit": u, "session_id": r.get("session_id"),
                 "author": r.get("author"), "timestamp": r.get("timestamp"),
                 "message_id": r.get("id")}
                for (g, u), r in sorted(live.items()) if g == args.goal_id]
        # Two live rows that are one unit (a forced duplicate, or claims posted
        # before the spellings were unified) must not read as two distinct units:
        # each row names the spelling(s) it collides with ().
        by_form = {}
        for r in rows:
            by_form.setdefault(_unit_key(r["unit"]), []).append(r["unit"])
        for r in rows:
            twins = [u for u in by_form[_unit_key(r["unit"])] if u != r["unit"]]
            if twins:
                r["same_unit_as"] = twins
        if args.json:
            print(json.dumps({"goal_id": args.goal_id, "lease_hours": lease,
                              "live_units": rows}, indent=2))
        elif not rows:
            print(f"no live unit claims on {args.goal_id} (lease {lease}h)")
        else:
            for r in rows:
                twin = f"\tSAME UNIT AS {', '.join(r['same_unit_as'])}" if "same_unit_as" in r else ""
                print(f"{r['unit']}\t{r['session_id']}\t{r['timestamp']}\t{r['message_id']}{twin}")
        return 0

    if args.command == "release":
        msg_id = _post("RELEASE", args.goal_id, args.unit, args.force)
        print(f"released {args.goal_id} unit={args.unit} ({msg_id})")
        return 0

    result = decide(records, goal_id=args.goal_id, unit=args.unit,
                    my_sid=my_sid, now=now, lease_hours=lease)
    verdict, holder = result["verdict"], result["holder"]

    if verdict in ("held", "unprovable") and not args.force:
        why = ("held by another Body" if verdict == "held"
               else "held by some Body, and this request carries NO session id "
                    "so it cannot be shown to be ours")
        print(
            f"REFUSED: unit '{args.unit}' of {args.goal_id} is {why} — "
            f"{_describe(holder, now)}. DO NOT START THIS UNIT. Pick a different "
            f"unit, or wait: the lease expires {lease}h after the claim. "
            f"If that Body is provably dead, or you are resuming your own work "
            f"after losing your session id, re-run with "
            f"--force \"<justification>\".",
            file=sys.stderr)
        if args.json:
            print(json.dumps({"verdict": verdict, "acquired": False,
                              "goal_id": args.goal_id, "unit": args.unit,
                              "holder_session_id": holder.get("session_id"),
                              "holder_message_id": holder.get("id"),
                              "lease_hours": lease}, indent=2))
        return 1

    if verdict == "already-mine" and not args.force:
        # Idempotent: an autocompact resume re-enters the loop mid-iteration and
        # re-runs this. Re-posting would double the marker for no benefit.
        print(f"already held by this Body: {args.goal_id} unit={args.unit} "
              f"({holder.get('id')})")
        if args.json:
            print(json.dumps({"verdict": verdict, "acquired": True,
                              "goal_id": args.goal_id, "unit": args.unit,
                              "holder_message_id": holder.get("id"),
                              "lease_hours": lease}, indent=2))
        return 0

    note = f"forced: {args.force}" if args.force else None
    msg_id = _post("CLAIM", args.goal_id, args.unit, note)
    print(f"acquired {args.goal_id} unit={args.unit} ({msg_id})")
    if args.json:
        print(json.dumps({"verdict": verdict, "acquired": True,
                          "goal_id": args.goal_id, "unit": args.unit,
                          "message_id": msg_id, "forced": bool(args.force),
                          "lease_hours": lease}, indent=2))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    raise SystemExit(main())
