#!/usr/bin/env python3
"""Pending background agent tracker for <agent>/session/pending-agents.yaml.

Tracks dispatched background agents so the stop hook and aspirations loop
can handle idle-while-agents-work scenarios. Agents are registered before
dispatch and deregistered after result collection.

Subcommands:
  register       — Add an agent entry
  deregister     — Remove by agent_id (deletes file if list empty)
  deregister-team — Remove all agents with a given team_name
  list           — Print all registered agents (prunes stale first)
  has-pending    — Exit 0 if non-stale agents remain, exit 1 otherwise
  prune-stale    — Remove agents past their timeout_minutes
  clear          — Delete file entirely
"""

import argparse
import json
import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import yaml

import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)
from _paths import AGENT_DIR, assert_agent_dir
from storage_backend import LocalBackend

# : fail loud at import time if MIND_AGENT unset; replaces the
# opaque `None / "session"` TypeError class the next line would otherwise raise.
assert_agent_dir("pending-agents")

PENDING_PATH = AGENT_DIR / "session" / "pending-agents.yaml"

DEFAULT_TIMEOUT_MINUTES = 10

# One read-change-write of this file takes milliseconds. A lock older than
# _LOCK_STALE_SECONDS belongs to a dead holder and the next waiter breaks it;
# the wait outlasts that, so a crashed writer delays the next one and never
# fails it.
_LOCK_STALE_SECONDS = 10
_LOCK_TIMEOUT_SECONDS = 20


def log(msg):
    print(f"[pending-agents] {msg}", file=sys.stderr)


def read_data():
    """Read pending-agents.yaml, return dict with 'agents' list."""
    if not PENDING_PATH.exists():
        return {"agents": [], "last_updated": None}
    try:
        data = yaml.safe_load(PENDING_PATH.read_text(encoding="utf-8")) or {}
    except Exception as e:
        # NEVER swallow silently: a corrupt/unreadable store must not be
        # indistinguishable from an empty one at the call site. stop-hook Gate
        # 2.5 reads this store to decide whether background agents are still
        # pending, so a silent empty here reads as "none pending" and lets a
        # turn end while agents are in flight. (verify-before-assuming Rule 4 —
        # a swallowed failure is ZERO signals, not one.) .
        log(f"READ FAILED for {PENDING_PATH}: {type(e).__name__}: {e} — "
            f"returning EMPTY, which is NOT proof the store is empty")
        return {"agents": [], "last_updated": None}
    if "agents" not in data or not isinstance(data["agents"], list):
        data["agents"] = []
    return data


def write_data(data):
    """Atomic write to pending-agents.yaml. Call with _tracker_lock() held."""
    PENDING_PATH.parent.mkdir(parents=True, exist_ok=True)
    data["last_updated"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    # One tmp per process. Writers that shared one tmp name replaced each
    # other's half-written file: the result had a torn tail and no longer
    # parsed (measured 2026-12-15, ). The lock already keeps writers
    # apart; this keeps a write whole if a stale-break ever lets two in.
    tmp = PENDING_PATH.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(
        yaml.dump(data, default_flow_style=False, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    os.replace(str(tmp), str(PENDING_PATH))


def delete_file():
    """Remove the tracking file entirely."""
    PENDING_PATH.unlink(missing_ok=True)


@contextmanager
def _tracker_lock():
    """Hold the tracker's lock across one read-change-write.

    Every writer below reads the whole list, changes its copy and writes it
    back. With nothing held, writers started together each wrote back a copy
    that lacked the others' changes and the last one won: six register calls
    in one second left 2 of 6 rows (measured 2026-12-15, g-391-214). Callers
    wrap the READ as well as the write, so a second writer reads only what
    the first one wrote.

    The lock is BOX-LOCAL on purpose. This file is machine-local (the sync
    layer never ships it) and stop-hook Gate 2.5 runs has-pending at every
    turn end: the fleet lock table would put a network round trip, and a
    remote failure mode, on that path to order processes that all live on
    this box. The path is derived at call time, so a test that redirects
    PENDING_PATH takes its lock beside the redirected file.

    Keep daemon calls OUT of the locked block (_clear_defers_for_removed
    runs after it): a waiter breaks a lock older than _LOCK_STALE_SECONDS.
    """
    lock_path = PENDING_PATH.with_suffix(".lock")
    backend = LocalBackend()
    backend.acquire_lock(lock_path, timeout=_LOCK_TIMEOUT_SECONDS,
                         stale_seconds=_LOCK_STALE_SECONDS)
    try:
        yield
    finally:
        backend.release_lock(lock_path)


def prune_stale(agents):
    """Remove agents past their timeout. Returns (kept, pruned_count)."""
    now = datetime.now()
    kept = []
    pruned = 0
    for agent in agents:
        dispatched_str = agent.get("dispatched_at", "")
        timeout = agent.get("timeout_minutes", DEFAULT_TIMEOUT_MINUTES)
        try:
            dispatched = datetime.fromisoformat(dispatched_str)
            if now - dispatched > timedelta(minutes=timeout):
                pruned += 1
                continue
        except (ValueError, TypeError):
            # Bad timestamp — treat as stale
            pruned += 1
            continue
        kept.append(agent)
    return kept, pruned


# ---------------------------------------------------------------------------
# Stale-defer clearance on deregister ()
# ---------------------------------------------------------------------------

# A goal handed to a background agent is usually deferred with narrative text
# naming the tracker — the measured shape is
#   "precondition_unmet: a background agent (pending-agents, goal X) is building ..."
# (ZDS  /  / , 2026-09-30; ZDS digest Finding 65).
# While that text is in defer_reason, the selector's candidate filter
# (goal-selector.py: defer_reason younger than defer_reason_timeout_hours=120,
# and a PAST deferred_until does not release) keeps the finished work out of
# the candidate list for up to 5 days after the agent returns — unless the
# deregistration clears it.
_PENDING_AGENT_DEFER_RE = re.compile(
    r"pending[- ]agents|background\s+agent", re.IGNORECASE)
# The three defer fields to clear, in write order. defer_reason first: the
# daemon's in-lock CLEAR cascade (aspirations_write.update_goal) then sets
# defer_reason_set_at=None and drops a stale blocker_ref, so the two explicit
# clears below are the belt for that suspenders.
_DEFER_FIELDS = ("defer_reason", "defer_reason_set_at", "deferred_until")


def _read_goal_records(source):
    """All live goals of one source, each tagged with _source.

    Daemon read via _rt (the deleted `aspirations.py read` CLI is not a
    fallback, no-python-cli-fallback.md). A read failure is FATAL to this
    helper's caller decision: it returns None, which the caller treats as
    "cannot tell" and skips the clear — a daemon-down box must neither
    crash the deregistration nor clear a defer it could not re-read
    afterwards.
    """
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        log(f"goal read FAILED for source={source}: {e.body or e} — "
            f"cannot verify defer state, skipping clear")
        return None
    try:
        data = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        log(f"goal read returned non-JSON for source={source} — "
            f"skipping clear")
        return None
    goals = []
    for asp in (data.get("aspirations") if isinstance(data, dict) else data) or []:
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            goals.append(g)
    return goals


def _clear_pending_agent_defer(goal_id):
    """Clear the stale defer a returned background agent left on its goal.

    Called AFTER the tracker row is already removed. Reads world then agent
    live queues; if the goal's defer_reason names this tracker or a
    background agent, clears defer_reason, defer_reason_set_at and
    deferred_until through the typed daemon client (update-goal, single
    field, None value — the canonical clear shape per g-115-11591: set None,
    never pop, so a peer merge cannot resurrect the key). EVERY OTHER DEFER
    IS LEFT ALONE (g-115-11680 DO clause): a defer not naming a background
    agent means another blocker still holds the goal, and clearing it would
    destroy that protection.

    THE CLAIM IS PRESERVED BY CONSTRUCTION: on this daemon the update_goal
    clear cascade touches only defer_reason_set_at and blocker_ref, never
    claimed_by (ZDS guard-1488's claim-drop was a ZDS-daemon behavior; the
    Ayoai in-lock cascade at aspirations_write.update_goal was read and
    verified before this fix). Only the three defer fields above are
    written — no status, no claim, no participant.

    FAIL-SAFE BY DESIGN: the tracker row removal above has already
    happened, so this helper can never leave a row behind — but a failure
    here must not crash deregister (the agent did return; the deferral is
    the bug, not the deregistration). Every failure path logs LOUDLY, and
    "goal not found" is logged too, because a row that named a goal the
    live queues do not carry means the read is blind to it (archived,
    terminal, or daemon-down).
    """
    if not goal_id:
        return
    seen = set()
    for source in ("world", "agent"):
        goals = _read_goal_records(source)
        if goals is None:
            return  # read failed: logged; do not clear blind
        for g in goals:
            if g.get("id") != goal_id or goal_id in seen:
                continue
            seen.add(goal_id)
            reason = g.get("defer_reason") or ""
            if not _PENDING_AGENT_DEFER_RE.search(reason):
                log(f"{goal_id}: defer does not name a background agent — "
                    f"left untouched (other blockers may hold)")
                return
            if g.get("status") not in ("pending", "in-progress"):
                log(f"{goal_id}: terminal status {g.get('status')} — "
                    f"left untouched")
                return
            log(f"{goal_id}: clearing stale background-agent defer "
                f"({reason[:120]!r})")
            for field in _DEFER_FIELDS:
                try:
                    _rt.aspirations_update_goal(goal_id, field, None,
                                                source=source)
                except _rt.RtError as e:
                    log(f"{goal_id}: clear FAILED on {field}: "
                        f"{e.body or e} — remaining defer fields stay set")
                    return
            log(f"{goal_id}: defer cleared (defer_reason, "
                f"defer_reason_set_at, deferred_until); claim untouched")
            return
    log(f"{goal_id}: row names a goal the live world/agent queues do not "
        f"carry — defer NOT cleared (read blind; check by hand)")


def _clear_defers_for_removed(removed_rows):
    """Clear the stale defer for each removed tracker row (dedup goal_ids)."""
    for goal_id in {r.get("goal_id") for r in removed_rows if r.get("goal_id")}:
        _clear_pending_agent_defer(goal_id)


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def cmd_register(args):
    """Add an agent entry to the tracking file."""
    with _tracker_lock():
        data = read_data()
        # Prevent duplicate registration
        for agent in data["agents"]:
            if agent.get("agent_id") == args.id:
                log(f"already registered: {args.id}")
                return
        entry = {
            "agent_id": args.id,
            "team_name": args.team,
            "goal_id": args.goal,
            "dispatched_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "purpose": args.purpose,
            "timeout_minutes": args.timeout,
            # Owning BODY () — see background-jobs.py cmd_register for the
            # full rationale. This store is agent-wide and carried no body key, so a
            # WORKER body's dispatched agent made the REDUCER's stop-hook Gate 2.5
            # ALLOW a turn-end it would otherwise BLOCK.
            "owner_sid": (getattr(args, "body_sid", "") or os.environ.get("MIND_SID", "") or ""),
        }
        data["agents"].append(entry)
        write_data(data)
        log(f"registered: {args.id} (team={args.team}, goal={args.goal}, timeout={args.timeout}m)")


def cmd_deregister(args):
    """Remove an agent by agent_id. Delete file if list becomes empty.

    g-115-11680: after the row is gone, clear the stale defer the returned
    agent left on the goal it served (only when that defer names a background
    agent — see _clear_pending_agent_defer).
    """
    with _tracker_lock():
        data = read_data()
        removed_rows = [a for a in data["agents"] if a.get("agent_id") == args.id]
        data["agents"] = [a for a in data["agents"] if a.get("agent_id") != args.id]
        if not removed_rows:
            log(f"not found: {args.id}")
            return
        if not data["agents"]:
            delete_file()
            log(f"deregistered: {args.id} (no agents remaining, file deleted)")
        else:
            write_data(data)
            log(f"deregistered: {args.id} ({len(data['agents'])} remaining)")
    # Row is already persisted: the clear cannot leave the row behind, and a
    # clear failure must not undo the deregistration (fail-safe, ).
    _clear_defers_for_removed(removed_rows)


def cmd_deregister_team(args):
    """Remove all agents with a given team_name.

    g-115-11680: after the rows are gone, clear the stale defer each removed
    agent left on the goal it served — same rule as cmd_deregister, per row.
    """
    with _tracker_lock():
        data = read_data()
        removed_rows = [a for a in data["agents"] if a.get("team_name") == args.team]
        data["agents"] = [a for a in data["agents"] if a.get("team_name") != args.team]
        after = len(data["agents"])
        removed = len(removed_rows)
        if removed == 0:
            log(f"no agents found for team: {args.team}")
            return
        if not data["agents"]:
            delete_file()
            log(f"deregistered {removed} agents from team {args.team} (file deleted)")
        else:
            write_data(data)
            log(f"deregistered {removed} agents from team {args.team} ({after} remaining)")
    # Rows are already persisted: the clears cannot leave a row behind, and a
    # clear failure must not undo the deregistration (fail-safe, ).
    _clear_defers_for_removed(removed_rows)


def cmd_list(args):
    """Print all registered agents (prunes stale before returning)."""
    with _tracker_lock():
        data = read_data()
        agents = data.get("agents", [])

        # Prune stale agents before returning — same as has-pending.
        # Without this, Phase -0.5a could try to collect from agents that timed out.
        if agents:
            kept, pruned = prune_stale(agents)
            if pruned > 0:
                if kept:
                    data["agents"] = kept
                    write_data(data)
                else:
                    delete_file()
                log(f"list: pruned {pruned} stale agent(s), {len(kept)} remaining")
                agents = kept

    if args.json:
        # Required: when all agents were stale, delete_file() runs but data["agents"]
        # still holds the original list. This line is the single source of truth for output.
        data["agents"] = agents
        print(json.dumps(data, indent=2, default=str))
    else:
        if not agents:
            print("No pending agents.")
            return
        for a in agents:
            print(f"  {a.get('agent_id', '?')} | team={a.get('team_name', '?')} | "
                  f"goal={a.get('goal_id', '?')} | dispatched={a.get('dispatched_at', '?')} | "
                  f"timeout={a.get('timeout_minutes', '?')}m")
            if a.get("purpose"):
                print(f"    purpose: {a['purpose']}")


def cmd_has_pending(args):
    """Check for non-stale pending agents. Exit 0 if any, exit 1 if none.

    BODY FILTER (--body-sid, g-306-135). OPT-IN: with no --body-sid the
    behaviour is byte-identical to before. When passed (stop-hook Gate 2.5),
    an agent counts only if its owner_sid matches EXACTLY; a missing/empty
    owner_sid (registered before this change) does NOT gate, because an
    unknown owner must never become an ALLOW — rb-605, and the Gate 2.6
    comment's "never the wrong direction for liveness".

    The filter is applied AFTER the staleness prune-and-write below, never
    before: pruning writes the surviving list back to the shared file, so
    filtering first would silently DELETE the sibling body's registrations
    as a side effect of merely asking whether this body has work pending.
    """
    with _tracker_lock():
        data = read_data()
        agents = data.get("agents", [])
        if not agents:
            sys.exit(1)
        kept, pruned = prune_stale(agents)
        if pruned > 0:
            if kept:
                data["agents"] = kept
                write_data(data)
            else:
                delete_file()
            log(f"pruned {pruned} stale agent(s), {len(kept)} remaining")
    # Three-way — see background-jobs.py cmd_has_pending for the full rationale.
    # None = agent-wide (no filter asked for); "" = caller could not resolve its
    # own identity, so nothing is "mine"; <sid> = exact match.
    body_sid = getattr(args, "body_sid", None)
    if body_sid is not None and not body_sid:
        sys.exit(1)
    mine = (kept if body_sid is None
            else [a for a in kept if (a.get("owner_sid") or "") == body_sid])
    if mine:
        sys.exit(0)
    else:
        sys.exit(1)


def cmd_prune_stale(args):
    """Remove agents past their timeout_minutes."""
    with _tracker_lock():
        data = read_data()
        agents = data.get("agents", [])
        if not agents:
            print("No agents to prune.")
            return
        kept, pruned = prune_stale(agents)
        if pruned == 0:
            print("No stale agents found.")
            return
        if kept:
            data["agents"] = kept
            write_data(data)
        else:
            delete_file()
        print(f"Pruned {pruned} stale agent(s), {len(kept)} remaining.")


def cmd_clear(args):
    """Delete the tracking file entirely."""
    with _tracker_lock():
        if PENDING_PATH.exists():
            delete_file()
            log("cleared all pending agents")
        else:
            log("no pending agents file to clear")


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description="Pending background agent tracker")
    sub = parser.add_subparsers(dest="command", required=True)

    # register
    reg = sub.add_parser("register", help="Register a background agent")
    reg.add_argument("--id", required=True, help="Agent identifier")
    reg.add_argument("--team", required=True, help="Team name")
    reg.add_argument("--goal", required=True, help="Goal ID this agent serves")
    reg.add_argument("--purpose", default="", help="Short description of agent's task")
    reg.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_MINUTES,
                     help=f"Staleness timeout in minutes (default: {DEFAULT_TIMEOUT_MINUTES})")
    reg.add_argument("--body-sid", default="",
                     help="Owning body's session id. Defaults to $MIND_SID.")

    # deregister
    dereg = sub.add_parser("deregister", help="Remove an agent by ID")
    dereg.add_argument("--id", required=True, help="Agent identifier to remove")

    # deregister-team
    dereg_team = sub.add_parser("deregister-team", help="Remove all agents from a team")
    dereg_team.add_argument("--team", required=True, help="Team name")

    # list
    lst = sub.add_parser("list", help="List all registered agents (prunes stale first)")
    lst.add_argument("--json", action="store_true", help="Output as JSON")

    # has-pending
    hp = sub.add_parser("has-pending", help="Exit 0 if non-stale agents exist, exit 1 otherwise")
    hp.add_argument("--body-sid", default=None,
                    help="Count only agents owned by this body's session id. "
                         "Omit entirely for agent-wide (legacy) behaviour; an "
                         "EMPTY value means the caller has no identity and "
                         "nothing counts as pending.")

    # prune-stale
    sub.add_parser("prune-stale", help="Remove agents past their timeout")

    # clear
    sub.add_parser("clear", help="Delete tracking file entirely")

    return parser


DISPATCH = {
    "register": cmd_register,
    "deregister": cmd_deregister,
    "deregister-team": cmd_deregister_team,
    "list": cmd_list,
    "has-pending": cmd_has_pending,
    "prune-stale": cmd_prune_stale,
    "clear": cmd_clear,
}


def main():
    parser = build_parser()
    args = parser.parse_args()
    fn = DISPATCH.get(args.command)
    if fn is None:
        parser.error(f"Unknown command: {args.command}")
    fn(args)


if __name__ == "__main__":
    main()
