#!/usr/bin/env python3
"""seat-claim-renew.py -- renew the goal claims an assistant session still holds.

A goal claim lapses 4 h after claimed_at (multi_agent.claim_timeout_hours). With no live
Body seen at work on it two sweeps free it sooner: stranded-claim-sweep.py after 120 min and
the abandoned-claim lane after 180. A worker Body is kept by its carrier (gates/body_hold.py).
No carrier keeps an assistant session's goals (_shared_tick._maybe_renew_seat_claims says
why), so they went to a worker while it was still on them: on 2026-12-22 g-306-819 changed
hands 4 h 1 min after its claim, and the taker merged pull requests the session was reading.

_shared_tick.maybe_tick starts this, detached, from the hook that runs after every tool call
of an assistant session, at most once per SEAT_CLAIM_CHECK_S. Only claims older than
RENEW_AFTER_MIN are written: one store write per goal every 60 to 90 minutes. A pass the store
gave no answer to sets the stamp that spaces the passes back, so the next one is due after
SEAT_CLAIM_RETRY_S. A refusal is an answer: it would only be refused again.

The renewal is the claim endpoint's own `renew=1` form: it moves claimed_at forward on a
goal this very session holds and answers 409 not_holder for any other, so it can never take a
goal from the session that has it now. A terminal, deferred or unreadable goal is refused as
at any claim, and that claim lapses.

Prints one line per claim it acted on, nothing when none was due. Exit 0, or 1 when a due
claim was not renewed or the store could not be read.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import RtError, rt_call  # noqa: E402
from _shared_tick import SEAT_CLAIM_CHECK_S, SEAT_CLAIM_RETRY_S  # noqa: E402

RENEW_AFTER_MIN = 60


def age_minutes(claimed_at, now: datetime):
    """Minutes since a naive-UTC stamp, or None when it cannot be read."""
    try:
        return (now - datetime.strptime(str(claimed_at)[:19], "%Y-%m-%dT%H:%M:%S")).total_seconds() / 60
    except ValueError:
        return None


def due_claims(rows, agent: str, sid: str, now: datetime) -> list:
    """(goal id, source, age) of each claim this session holds that is due. A claim with no
    readable claimed_at counts as expired at every door, so it is due."""
    out = []
    for r in rows:
        if r.get("claimed_by") != agent or r.get("claimed_by_sid") != sid:
            continue
        age = age_minutes(r.get("claimed_at"), now)
        if age is None or age >= RENEW_AFTER_MIN:
            out.append((r.get("goal_id") or r.get("id"), r.get("source") or "world", age))
    return out


def unanswered(e: RtError) -> bool:
    """True when the store said nothing about the claim: not reached, too busy, or at fault."""
    return (e.status is None or e.status == 429 or e.status >= 500
            or "write_conflict" in (e.body or ""))


def try_again_soon(stamp) -> None:
    """Make the next pass due SEAT_CLAIM_RETRY_S from now."""
    if stamp:
        at = time.time() - SEAT_CLAIM_CHECK_S + SEAT_CLAIM_RETRY_S
        os.utime(stamp, (at, at))
        print(f"seat-claims: no answer, next try in {SEAT_CLAIM_RETRY_S // 60} min")


def main(argv=None, call=rt_call, now=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--agent", required=True)
    ap.add_argument("--sid", required=True)
    ap.add_argument("--stamp", help="the file whose age spaces the passes (_shared_tick)")
    args = ap.parse_args(argv)
    try:
        rows = json.loads(call("GET", "/v1/aspirations/query", query={
            "goal_field_name": "claimed_by_sid", "goal_field_value": args.sid, "full": "true"}))
        if not isinstance(rows, list):
            raise ValueError(f"expected a list, got {type(rows).__name__}")
    except (RtError, ValueError) as e:
        print(f"seat-claims: the claims of this session could not be read: {e}")
        try_again_soon(args.stamp)
        return 1
    failed, again = 0, False
    for goal_id, source, age in due_claims(rows, args.agent, args.sid, now or datetime.now()):
        held = "claimed_at unreadable" if age is None else f"claim was {age:.0f} min old"
        try:
            call("POST", "/v1/aspirations/claim", query={
                "id": goal_id, "agent": args.agent, "sid": args.sid, "source": source, "renew": "1"})
            print(f"seat-claims: renewed {goal_id} ({held})")
        except RtError as e:
            failed, again = 1, again or unanswered(e)
            print(f"seat-claims: {goal_id} NOT renewed ({held}): {e} {(e.body or '')[:300]}")
    if again:
        try_again_soon(args.stamp)
    return failed


if __name__ == "__main__":
    sys.exit(main())
