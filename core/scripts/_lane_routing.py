#!/usr/bin/env python3
"""Shared routing breadcrumb + cooldown for precheck's detective lanes.

WHY THIS EXISTS. Precheck 0.5b.12 (blocked-signal-resolution-check) used to hand
its lane routing to the model, and every agent runs precheck every iteration, so
an unchanged hit was routed once per agent per round: 7 posts from 3 agents over
~29h on goals that never changed, g-250-03-c alone collecting 35 board mentions
(g-115-3414). The fix was a SHARED, DURABLE cooldown: the coordination-board
breadcrumb is both the routing notice and the cooldown record, so agent B sees
that agent A already routed a hit. Lanes 0.5b.13, 0.5b.15-0.5b.18 and 0.5b.23
told the model to "route by lane exactly as 0.5b.12" by hand, with no cooldown,
so each re-surfaced the same hits every iteration and carried the same defect.
This module is 0.5b.12's mechanism moved here (LLM-reduction item 329), so every
lane gets it through one flag: `--post-routing [--cooldown-hours N]`.

WHAT A LANE GIVES IT. A list of hit dicts carrying `goal_id`, an `owner_of(hit)`
that names the agent whose lane the hit is in (the lane's own ownership rule:
0.5b.17 reads `claimed_by` before `intended_agent`, a queue row is its queue's
agent's), and a `describe(hit, owner)` for the post body. With `foreign_only`
(the default) only a hit owned by ANOTHER named agent is routed: a self-owned or
claimable (`either`, unset) hit is this agent's to act on, and a post to its own
lane is noise. 0.5b.12 passes `foreign_only=False`, its behaviour before the move.

THE COOLDOWN (unchanged from 0.5b.12). Read the coordination board's status posts
over the window; a post carrying one of the lane's markers and the hit's `g-` tag
inside `cooldown_hours` suppresses the post. FAIL-OPEN: an unreadable board means
no cooldown and every hit is eligible, reported as `routing_cooldown_degraded`,
because a cooldown that failed closed would turn a board fault into invisible
work. A post stamped more than ROUTING_CLOCK_SKEW_TOLERANCE_HOURS ahead of `now`
is dropped, never clamped: a negative age is always inside the window and would
suppress for the skew rather than the cooldown (g-115-5928).

NOTHING HERE MUTATES A GOAL. It posts a breadcrumb; that is why the flag is not
called --apply, which in this sweep family means "mutate goals".

Transport: by default the board wrappers (`board-read.sh`, `board-post.sh`, body
on stdin, guard-1531), as 0.5b.12 always did. `rt_transport(rt)` is the daemon
client for a lane that deliberately spawns nothing (abandoned-claim-check.py).
Tests pass `board_log_path` (a JSON list of posts) and `no_board`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from _dt import parse_naive_iso  # noqa: E402

# Tolerance for a breadcrumb stamped AHEAD of `now` (). Inside the band
# it is ordinary inter-box jitter and IS honoured; beyond it the post is dropped.
# Fleet peers are TZ-split by up to 4h (rb-3741).
ROUTING_CLOCK_SKEW_TOLERANCE_HOURS = 0.5

# The measured duplication spanned ~29h, so a window shorter than a day would not
# have suppressed it. A CLI arg with a default, not config (guard-348).
DEFAULT_ROUTING_COOLDOWN_HOURS = 24.0

# Owner values that name no one: the hit is claimable by any agent, so it is the
# running agent's to act on and is never routed.
CLAIMABLE_OWNERS = frozenset({"", "either", "any", "unknown", "none"})


def routing_tag(lane):
    """The tag a lane's breadcrumb carries, and the marker its cooldown reads."""
    return "%s-routed" % lane


def window_str(cooldown_hours):
    """board-read --since needs an int+unit duration: round up and add 1h so the
    read covers the whole cooldown window."""
    return "%dh" % (int(math.ceil(cooldown_hours)) + 1)


def age_hours(ts, now):
    """Hours between `ts` and `now`, or None when unparseable."""
    try:
        parsed = parse_naive_iso(ts) if ts else None
    except Exception:
        parsed = None
    if parsed is None:
        return None
    return (now - parsed).total_seconds() / 3600.0


def owner_of_goal(row, queue_agent=None):
    """The agent whose lane a goal row is in, or None when it is claimable.

    A live claim outranks a routing preference (0.5b.17: 27 of 31 hits read
    `intended_agent: either` while claimed by a LIVE partner), and a goal in an
    agent's private queue is that agent's whatever `intended_agent` says."""
    for value in (row.get("claimed_by"), queue_agent, row.get("intended_agent")):
        name = str(value or "").strip()
        if name:
            return None if name.lower() in CLAIMABLE_OWNERS else name
    return None


def subprocess_transport(who):
    """(read, post) over the board wrappers, as 0.5b.12 always posted."""
    from _runtime_bash import bash_cmd  # noqa: PLC0415   Windows-safe bash

    def read(window):
        posts = []
        try:
            proc = subprocess.run(
                bash_cmd(SCRIPT_DIR / "board-read.sh", "--channel", "coordination",
                         "--type", "status", "--since", window, "--json"),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=30)
        except Exception as exc:
            sys.stderr.write("%s: board-read.sh exception (%s) — fail-open (no "
                             "cooldown this sweep)\n" % (who, exc))
            return [], False
        if proc.returncode != 0:
            sys.stderr.write("%s: board-read.sh exit=%d stderr=%s — fail-open (no "
                             "cooldown this sweep)\n"
                             % (who, proc.returncode, (proc.stderr or "").strip()[:200]))
            return [], False
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if line:
                try:
                    posts.append(json.loads(line))
                except Exception:
                    continue
        return posts, True

    def post(tags, body):
        try:
            proc = subprocess.run(
                bash_cmd(SCRIPT_DIR / "board-post.sh", "--channel", "coordination",
                         "--type", "status", "--tags", tags),
                input=body, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=30)
        except Exception as exc:
            sys.stderr.write("%s: board-post.sh exception (%s) — skipping post\n"
                             % (who, exc))
            return False, "board_post_exception:%s" % exc.__class__.__name__
        if proc.returncode == 0:
            return True, "posted"
        sys.stderr.write("%s: board-post.sh exit=%d stderr=%s\n"
                         % (who, proc.returncode, (proc.stderr or "").strip()[:300]))
        return False, "board_post_nonzero:%d" % proc.returncode

    return read, post


def rt_transport(rt, who):
    """(read, post) through the daemon client, for a lane that spawns nothing."""

    def read(window):
        try:
            raw = rt.rt_call("GET", "/v1/board/read", query={
                "channel": "coordination", "type": "status", "since": window,
                "json": "1"})
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("%s: board read failed (%s) — fail-open (no cooldown "
                             "this sweep)\n" % (who, str(exc)[:200]))
            return [], False
        posts = []
        for line in (raw or "").splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    posts.append(json.loads(line))
                except Exception:
                    continue
        return posts, True

    def post(tags, body):
        try:
            rt.rt_call("POST", "/v1/board/post", query={
                "channel": "coordination", "type": "status", "tags": tags,
                "author": os.environ.get("MIND_AGENT") or "unknown"}, body=body)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("%s: board post failed (%s)\n" % (who, str(exc)[:300]))
            return False, "board_post_exception:%s" % exc.__class__.__name__
        return True, "posted"

    return read, post


def read_recent_routings(now, cooldown_hours, markers, board_log_path=None,
                         read=None, who="lane-routing"):
    """({goal_id: most_recent_age_hours}, read_ok) for breadcrumbs carrying any of
    `markers`, from ANY agent. `read_ok` is separate because an empty dict has two
    causes, a quiet board and a failed read (rb-245)."""
    if board_log_path is not None:
        try:
            with open(board_log_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            posts, read_ok = (data if isinstance(data, list) else []), True
        except Exception:
            posts, read_ok = [], False
    else:
        read = read or subprocess_transport(who)[0]
        posts, read_ok = read(window_str(cooldown_hours))

    recent = {}
    for p in posts:
        if not isinstance(p, dict):
            continue
        tags = p.get("tags") or []
        if not any(m in tags for m in markers):
            continue
        age = age_hours(p.get("timestamp") or p.get("ts"), now)
        if age is None or age < -ROUTING_CLOCK_SKEW_TOLERANCE_HOURS:
            continue  # future-stamped beyond skew: DROP, never clamp ()
        for t in tags:
            # The breadcrumb tags the goal_id (`g-*`); lane/agent tags never do. A
            # legacy post with no `g-` tag registers nothing: fail-open.
            if isinstance(t, str) and t.startswith("g-"):
                if t not in recent or age < recent[t]:
                    recent[t] = age
    return recent, read_ok


def route_hits(hits, *, lane, owner_of, describe, self_agent=None, now=None,
               cooldown_hours=DEFAULT_ROUTING_COOLDOWN_HOURS, post=False,
               board_log_path=None, no_board=False, transport=None, markers=None,
               foreign_only=True, annotate=False, who=None):
    """Route each hit to its owner's lane under the shared cooldown.

    Returns the routing_* report fields. `post=False` measures without posting.
    `annotate` writes `already_routed_age_hours` / `routing_suppressed` onto each
    routed-to hit (0.5b.12's entry fields). A goal_id seen twice routes once."""
    now = now or dt.datetime.now()
    who = who or lane
    if self_agent is None:
        self_agent = os.environ.get("MIND_AGENT") or ""
    read, poster = transport or (None, None)
    if read is None and board_log_path is None:
        read, poster = subprocess_transport(who)
    # `markers` adds legacy tags to the lane's own (0.5b.12 honours two).
    recent, read_ok = read_recent_routings(
        now, cooldown_hours, (routing_tag(lane),) + tuple(markers or ()),
        board_log_path=board_log_path, read=read, who=who)

    out = {"routing_cooldown_hours": cooldown_hours,
           "routing_cooldown_read_ok": read_ok,
           "routing_cooldown_degraded": not read_ok,
           "routing_breadcrumbs_seen": len(recent),
           "routing_suppressed_count": 0, "routing_eligible_count": 0,
           "routing_posted": [], "routing_post_failed": []}
    if foreign_only:
        out["routing_self_owned_count"] = 0
        # With no bound agent, "another agent's hit" cannot be decided, so nothing
        # is posted; the lane still surfaces every hit on stdout.
        out["routing_unbound"] = not self_agent
    seen = set()
    for h in hits:
        gid = h.get("goal_id")
        if not gid or gid in seen:
            continue
        seen.add(gid)
        owner = owner_of(h)
        if foreign_only:
            if not owner or owner == self_agent:
                out["routing_self_owned_count"] += 1
                continue
            if not self_agent:
                continue
        age = recent.get(gid)
        suppressed = age is not None and age < cooldown_hours
        if annotate:
            h["already_routed_age_hours"] = round(age, 2) if age is not None else None
            h["routing_suppressed"] = suppressed
        if suppressed:
            out["routing_suppressed_count"] += 1
            continue
        out["routing_eligible_count"] += 1
        if not post:
            continue
        if no_board:
            ok, detail = True, "no_board"
        else:
            if poster is None:
                poster = subprocess_transport(who)[1]
            tags = "%s,%s,lane:%s" % (routing_tag(lane), gid, owner or "unknown")
            ok, detail = poster(tags, describe(h, owner or "unknown"))
        (out["routing_posted"] if ok else out["routing_post_failed"]).append(
            {"goal_id": gid, "lane": owner or "unknown", "detail": detail})
    return out


def summary(r):
    """One line for a lane's human output, from route_hits' fields."""
    line = ("routing: posted=%d failed=%d suppressed=%d (cooldown %sh)"
            % (len(r["routing_posted"]), len(r["routing_post_failed"]),
               r["routing_suppressed_count"], r["routing_cooldown_hours"]))
    if r.get("routing_unbound"):
        line += " — no bound agent, nothing posted"
    if r["routing_cooldown_degraded"]:
        line += " — COOLDOWN DEGRADED (board read failed, fail-open)"
    return line


def add_arguments(ap):
    """The shared CLI flags: `--post-routing`, `--cooldown-hours`, and the two
    test seams (hidden)."""
    ap.add_argument("--post-routing", action="store_true",
                    help=("Post the shared coordination-board routing breadcrumb for "
                          "each hit owned by another agent, skipping one already "
                          "routed inside --cooldown-hours. Never mutates a goal."))
    ap.add_argument("--cooldown-hours", type=float,
                    default=DEFAULT_ROUTING_COOLDOWN_HOURS,
                    help="Routing-breadcrumb cooldown window (default: %(default)s).")
    ap.add_argument("--board-routing-log", default=None,
                    help=argparse.SUPPRESS)  # tests only: read posts from a JSON file
    ap.add_argument("--no-board", action="store_true",
                    help=argparse.SUPPRESS)  # tests only: skip the post
