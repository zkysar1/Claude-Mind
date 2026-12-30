#!/usr/bin/env python3
"""board-ack-directive -- the receipt for ONE directive, or a decline when it is not this agent's.

    bash core/scripts/board-ack-directive.sh <directive-id> [--check]

The receipt is the bare status reply the directive loops used to type by hand at three sites (the
select skill's Phase 2.07, its idle-agent path, the all-blocked handler's B0):

    echo "Acknowledged directive <id>" | board-post.sh --channel coordination --type status \
        --reply-to <id> --tags "acknowledged,<agent>"

Its text and shape are what the consumers' admission predicates read (guard-3038), so this posts
exactly that and nothing else. board-post.sh refuses that body typed by hand; this script marks its
own call with BOARD_ACK_RECEIPT_BY_SCRIPT=1.

WHEN IT DECLINES (g-370-12239, guard-7970). A directive whose explicit addressee -- a
requires_action_by: tag -- resolves to no one this agent is gets NO reply: a reply on a step
addressed to another agent can hold that step, and seven such replies landed in sixteen seconds. The directive
is marked HANDLED for this agent instead (board.py mark-read --kind handled), which is what keeps
the dedup read from returning it on every pass. An addressee resolves to this agent when
  * peer_surface.routing_tag_targets_agent says so -- the predicate goal-selector's honor banner
    calls, never a re-derived one; or
  * the tag is <goal-id>-holder and that goal's claimed_by is this agent.
Before that predicate is asked, case is dropped and a session alias (<agent>-reducer, <agent>-<8 hex>,
<agent>-desktop-seat ...) is read as its agent, so `Alpha` and `alpha-reducer` are alpha here (the desk's
Dec 13 probe: each was declined and marked HANDLED, so alpha posted no receipt for a directive that was its
own). A role-shaped addressee (review-seat, independent-reviewer) that is no goal's holder names no agent
this script can resolve, so when no other agent is named it fails OPEN to the ack below; a decline made every
agent mark it HANDLED with no receipt, so it read as handled while nobody saw it.
A directive with no requires_action_by: tag has no addressee to defer to and is acked as before.
What this cannot read (the directive, a holder's goal, an env-qualified holder) fails OPEN to the
ack, the old behaviour: a skipped receipt on a directive that WAS this agent's is the worse error.

stdout, one line: "ack-posted <msg-id>" | "ack-declined: <why>" | (--check) "would-ack: <why>" or
"would-decline: <why>", which writes nothing. Exit 0 posted, declined or checked; 1 usage or no
agent bound; 2 the board write failed (the directive stays unhandled, so the next pass tries again).
Rationale: core/config/rationale/directive-receipt-by-script.md
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import board_triage  # noqa: E402
import peer_surface  # noqa: E402
from _paths import ENVIRONMENT_ID  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402

CHANNEL = "coordination"
ADDRESSEE_PREFIX = "requires_action_by:"
HOLDER_SUFFIX = "-holder"
#: <agent>-<8 hex> is a session of that agent; the seat words name its desktop or reducer session
SESSION_ALIAS_RE = re.compile(r"^([a-z]+)-(?:[0-9a-f]{8}|desktop-seat|reducer|seat|loop|main)$")
#: a name for a function whichever session holds it fills (a goal's holder, a seat, a reviewer), never one agent
ROLE_SHAPE_RE = re.compile(r"-(?:holder|seat|reviewer)$")
READ_WINDOWS = ("24h", "96h")   # the ack read's own window, then the honor read's
RECEIPT_MARKER = "BOARD_ACK_RECEIPT_BY_SCRIPT"   # board-post.sh refuses a bare receipt without it
USAGE = "usage: board-ack-directive.sh <directive-id> [--check]"


class BoardWriteError(Exception):
    """The post or the HANDLED mark did not land."""


def _tag_list(tags):
    if isinstance(tags, str):
        tags = tags.split(",")
    return [str(t).strip() for t in (tags or []) if str(t).strip()]


def decide(tags, agent, self_env, holders_of, roster=None):
    """(ack, why). ack False: every explicit addressee is someone else, so no receipt is posted.

    holders_of(goal-id) -> set of claimed_by names on that goal's records, or None when it cannot be read.
    roster: the agent names that tell an agent's own seat (bravo-seat) from a role (review-seat); None reads
    the local roster, only when a tag needs it."""
    asks = [t for t in _tag_list(tags) if t.startswith(ADDRESSEE_PREFIX)]
    if not asks:
        return True, "no explicit addressee"
    unresolved = False
    roles, others = [], []
    for tag in asks:
        if peer_surface.routing_tag_targets_agent(tag, agent, self_env):
            return True, "addressed to " + agent
        name, env = peer_surface.parse_routing_tag(tag)
        name = name.strip().lower()
        alias = SESSION_ALIAS_RE.match(name)
        base = alias.group(1) if alias else name
        if base != name or tag != ADDRESSEE_PREFIX + name + ("@" + env if env else ""):
            # Alpha, alpha-reducer: asked again in the canonical form, so the env stays component-wise
            if peer_surface.routing_tag_targets_agent(
                    ADDRESSEE_PREFIX + base + ("@" + env if env else ""), agent, self_env):
                return True, "addressed to %s (as %s)" % (agent, tag[len(ADDRESSEE_PREFIX):])
        goal = name[:-len(HOLDER_SUFFIX)] if name.endswith(HOLDER_SUFFIX) else ""
        if not goal.startswith("g-"):
            if not name:  # an empty name names no one: fail open, as for any addressee not read
                unresolved = True
                continue
            if roster is None:
                roster = board_triage._get_local_roster()
            is_role = ROLE_SHAPE_RE.search(name) and base not in roster and name not in roster
            (roles if is_role else others).append(name)
            continue
        others.append(name)
        holders = None if env else holders_of(goal)
        if holders is None:
            unresolved = True
        elif agent in holders:
            return True, "holder of " + goal
    if unresolved:
        return True, "an addressee could not be resolved"
    if roles and not others:
        return True, "a role no one here resolves: " + ", ".join(roles)
    return False, "addressed to " + ", ".join(t[len(ADDRESSEE_PREFIX):] for t in asks)


def _run(argv, stdin=None, timeout=60, env=None):
    return subprocess.run(bash_cmd(*argv), input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, env=env)


def _json_rows(text):
    """Rows of a board or queue read: one JSON array, or one JSON object per line."""
    try:
        data = json.loads(text)
        return [r for r in (data if isinstance(data, list) else [data]) if isinstance(r, dict)]
    except ValueError:
        pass
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def read_directive(directive_id):
    """The directive's board row, or None when it cannot be read."""
    for window in READ_WINDOWS:
        try:
            proc = _run([str(SCRIPT_DIR / "board-read.sh"), "--channel", CHANNEL, "--type", "directive",
                         "--since", window, "--json"])
        except (subprocess.TimeoutExpired, OSError):
            return None
        if proc.returncode != 0:
            return None
        for row in _json_rows(proc.stdout):
            if row.get("id") == directive_id:
                return row
    return None


def goal_holders(goal_id):
    """claimed_by names on the goal's records ('' dropped: an unclaimed goal has no holder), None when unreadable."""
    try:
        proc = _run([str(SCRIPT_DIR / "aspirations-query.sh"), "--goal-field", "id", goal_id, "--full"])
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None     # a miss exits 1 as "not a verified absence": unknown, never "no holder"
    rows = [r for r in _json_rows(proc.stdout) if (r.get("id") or r.get("goal_id")) == goal_id]
    if not rows:
        return None
    return {str(r.get("claimed_by")) for r in rows if r.get("claimed_by")}


def post_ack(directive_id, agent):
    """Post the receipt; returns the new message id."""
    try:
        proc = _run([str(SCRIPT_DIR / "board-post.sh"), "--channel", CHANNEL, "--type", "status",
                     "--reply-to", directive_id, "--tags", "acknowledged," + agent],
                    stdin="Acknowledged directive " + directive_id, timeout=30,
                    env=dict(os.environ, **{RECEIPT_MARKER: "1"}))
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise BoardWriteError("board-post.sh " + type(exc).__name__)
    lines = (proc.stdout or "").strip().splitlines()
    if proc.returncode != 0 or not lines:
        raise BoardWriteError("board-post.sh rc=%s: %s" % (proc.returncode, (proc.stderr or "").strip()[:200]))
    return lines[-1].strip()


def mark_handled(directive_id):
    try:
        board_triage._real_mark_handled(CHANNEL, directive_id)
    except (subprocess.CalledProcessError, OSError) as exc:
        raise BoardWriteError("mark-read: " + str(getattr(exc, "stderr", None) or exc).strip()[:200])


def run(directive_id, agent, self_env, check=False):
    """(exit code, the one stdout line)."""
    directive = read_directive(directive_id)
    if directive is None:
        ack, why = True, "directive unreadable, acked as before"
    else:
        ack, why = decide(directive.get("tags"), agent, self_env, goal_holders)
    if check:
        return 0, ("would-ack: " if ack else "would-decline: ") + why
    try:
        if ack:
            return 0, "ack-posted " + post_ack(directive_id, agent)
        mark_handled(directive_id)
        return 0, "ack-declined: " + why
    except BoardWriteError as exc:
        return 2, "board write failed: %s" % exc


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help") for a in args):
        print(USAGE)
        return 0
    check = "--check" in args
    ids = [a for a in args if a != "--check"]
    agent = os.environ.get("MIND_AGENT", "").strip()
    if len(ids) != 1 or ids[0].startswith("-") or not agent:
        print(USAGE + ("" if agent else "  (MIND_AGENT is unset: no agent to post as)"), file=sys.stderr)
        return 1
    code, line = run(ids[0], agent, ENVIRONMENT_ID, check)
    print(line, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
