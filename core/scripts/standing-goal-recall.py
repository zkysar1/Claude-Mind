#!/usr/bin/env python3
"""standing-goal-recall.py: a home's standing subject goal comes back at once when nothing else on the subject is open ().

The standing goal runs on a clock. Between two of its turns a home with no other subject goal had only upkeep to
offer, and a member paid for that gap (about 12 of 52 minutes in one measured Start, world/audit-reports/g-374-17716).
This runs at the end of every close and, when the gap is about to open, stamps the goal's `pull_signal` through
pull-signal-set.sh: the selector and the claim gate already honour that signal, so neither changes.

It is silent and writes nothing for a fleet agent: standing_subject.in_home() is False without a body.

WHAT LIMITS IT, so it cannot circle on nothing:
  one per return   a close of the goal it called back clears the signal. A close can also write nothing (a round worked
                   without a claim reads "already closed"), so the first close that ends RETRY_MINUTES or more after the
                   stamp takes the offer back here, whichever goal it closed (g-374-17761).
  a note each time the LAST subject goal to close must have left a new or changed knowledge note. Every close moves the
                   mark, so a note that upkeep writes never pays for a return.
  a round that was asked for its finding (body_manners.finding_ask) earns no return: the question must not buy a round
                   (g-374-17938).
  MAX_PER_HOUR     returns in any rolling hour; the next one is refused and the goal waits for its clock.
A standing goal the loop cannot take is not called back: held, meant for another agent, on a stored wait that is not
met, or blocked by an id this queue does not hold (goal-selector.py refuses each).
Any doubt (no state yet, an unreadable queue, a failed write) means no early return: the clock still brings the goal.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import body_manners  # noqa: E402
import standing_subject  # noqa: E402
from _recurring_due import not_due_yet  # noqa: E402
from pull_signal_producer import signal_age_hours  # noqa: E402

MAX_PER_HOUR = 4
# A close sooner than this after the stamp is a second try at the close that stamped (19 and 24 s in two measured
# Starts); no round fits in it. The offer stays for that one.
RETRY_MINUTES = 2
REASON = "standing subject goal: "
STATE_NAME = "standing-goal-recall.json"
# Goals a detector or an alarm filed, and upkeep of the Mind itself: open, but not work on the subject.
MACHINE_SIGNALS = ("detector:", "unblock:", "investigate:", "residual:")
UPKEEP_CLASSES = frozenset(("hygiene", "framework"))
DONE = frozenset(("completed", "decomposed"))          # what the selector counts as done for a blocked_by


def newest_note(world):
    """mtime of the newest knowledge note (.md) in the tree, 0.0 when there is none."""
    return max((p.stat().st_mtime for p in (Path(world) / "knowledge" / "tree").rglob("*.md")), default=0.0)


def is_subject(goal):
    """A one-off goal about the subject: not recurring, not filed by a detector, not upkeep."""
    return not (goal.get("recurring") or goal.get("work_class") in UPKEEP_CLASSES
                or str(goal.get("origin_signal") or "").startswith(MACHINE_SIGNALS))


def is_open(goal, status_of, me, now, unknown="completed"):
    """True when the loop could be offered `goal` now. `unknown` is the status taken for a blocker this queue does not
    hold: "completed" for another subject goal, so doubt keeps the clock; None for the standing goal, so doubt holds
    it."""
    if goal.get("status", "pending") == "in-progress":
        return True
    if goal.get("status", "pending") != "pending" or goal.get("defer_reason"):
        return False
    if str(goal.get("deferred_until") or "")[:19] > now.isoformat():
        return False
    who = goal.get("participants") or ["agent"]
    blockers = goal.get("blocked_by") or []
    if isinstance(blockers, str):
        blockers = [blockers]
    return ("agent" in who or me in who) and all(status_of.get(b, unknown) in DONE for b in blockers)


def selector_refuses(goal, me):
    """True for the two holds is_open() does not read, as goal-selector.py reads them: a goal meant for another agent,
    and a stored wait (verification.preconditions with a type, or fire_when) that is not met."""
    from aspirations import routes_away_from
    from predicate import evaluate_all
    if routes_away_from(goal.get("intended_agent"), me):
        return True
    waits = [p for p in (goal.get("verification") or {}).get("preconditions") or []
             if isinstance(p, dict) and "type" in p]
    fire_when = goal.get("fire_when")
    if isinstance(fire_when, dict) and "type" in fire_when:
        waits.append(fire_when)
    return not all(r.passed for r in evaluate_all(waits, mode="fail_fast", include_skippable=False))


def standing_goal(aspirations, seeds=frozenset()):
    """(the active aspirations that are not the framework's own, the home's standing subject goal or None)."""
    active = [a for a in aspirations
              if (a.get("status") or "active") == "active" and not body_manners.is_framework_seed(a, seeds)]
    return active, next((g for a in active for g in a.get("goals") or []
                         if isinstance(g, dict) and standing_subject.in_home(a, g)), None)


def is_spent(standing, now):
    """True when an early return stamped here is still on offer after the round it paid for."""
    signal = (standing or {}).get("pull_signal")
    if not isinstance(signal, dict) or not str(signal.get("reason") or "").startswith(REASON):
        return False
    age = signal_age_hours(signal, now)
    return standing.get("status", "pending") == "pending" and age is not None and age * 60 >= RETRY_MINUTES


def decide(aspirations, state, note, now, me, seeds=frozenset(), finished=(), asked=None):
    """(goal id or None, reason, new state). Pure: the caller reads the queue and the tree, and writes.

    `finished` is the archive: the loop completes an aspiration before the close's last step, so the goal that just
    closed is often there already. It counts for WHEN the last subject goal closed and for nothing else.
    `asked` is when a close of the standing goal was last asked for its finding; the close after it earns nothing, once.
    """
    active, standing = standing_goal(aspirations, seeds)
    goals = [g for a in active for g in a.get("goals") or [] if isinstance(g, dict)]
    if standing is None:
        return None, "", state
    subject = [g for g in goals if is_subject(g)]
    done = [g for a in [*aspirations, *finished] if not body_manners.is_framework_seed(a, seeds)
            for g in a.get("goals") or [] if isinstance(g, dict) and is_subject(g) and g.get("status") == "completed"]
    closed = max([str(standing.get("lastAchievedAt") or "")[:19]] + [str(g.get("completed_at") or "")[:19] for g in done])
    hour_ago = (now - timedelta(hours=1)).isoformat()
    new = {"note": note, "closed": closed, "earned": bool(state.get("earned")),
           "returns": [t for t in state.get("returns") or [] if t > hour_ago]}
    if state.get("asked"):
        new["asked"] = state["asked"]
    if "note" not in state:
        return None, "first look: the mark is set", new
    if closed != state.get("closed"):
        new["earned"] = note > state["note"]
        if asked and asked != state.get("asked") and asked <= str(standing.get("lastAchievedAt") or "")[:19]:
            new["earned"], new["asked"] = False, asked
    status_of = {g.get("id"): g.get("status", "pending")
                 for a in aspirations if (a.get("status") or "active") == "active"
                 for g in a.get("goals") or [] if isinstance(g, dict)}
    if not is_open(standing, status_of, me, now, unknown=None) or selector_refuses(standing, me):
        return None, f"{standing.get('id')} is held, so the loop could not take it", new
    if standing.get("status", "pending") != "pending" or not_due_yet(standing, now=now) is None:
        return None, "it is on offer already", new
    other = next((g for g in subject if is_open(g, status_of, me, now)), None)
    if other is not None:
        return None, f"{other.get('id')} is open on the subject", new
    if not new["earned"]:
        return None, "the last subject goal left no new knowledge note", new
    if len(new["returns"]) >= MAX_PER_HOUR:
        return None, f"{MAX_PER_HOUR} early returns in the last hour", new
    return standing["id"], "no other subject goal is open", new


def signal(goal_id, *args):
    """The verdict line of pull-signal-set.sh; it starts with SET or CLEARED when the signal was written."""
    from _runtime_bash import bash_cmd
    run = subprocess.run(bash_cmd(SCRIPT_DIR / "pull-signal-set.sh", "--goal", goal_id, *args),
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    return " ".join((run.stdout or run.stderr or "no output").split())[:300]


def main():
    if not body_manners.body_present():
        return 0
    from _paths import WORLD_DIR, agent_dir
    me = os.environ.get("MIND_AGENT") or ""
    if not me or not WORLD_DIR:
        return 0
    path = Path(agent_dir(me)) / "session" / STATE_NAME
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    now = datetime.now().replace(microsecond=0)
    queue, seeds = body_manners._read_queue(Path(WORLD_DIR) / "aspirations.jsonl"), body_manners.framework_seed_keys()
    standing = standing_goal(queue, seeds)[1]
    if is_spent(standing, now):
        verdict = signal(standing["id"], "--clear")
        if verdict.startswith("CLEARED"):
            standing["pull_signal"] = None
            print(f"[standing-goal-recall] {standing['id']} is no longer offered early: that return had its round")
        else:
            print(f"[standing-goal-recall] {standing['id']} is still offered early: {verdict}")
    goal_id, reason, new = decide(queue, state if isinstance(state, dict) else {}, newest_note(WORLD_DIR), now, me, seeds,
                                  body_manners._read_queue(Path(WORLD_DIR) / "aspirations-archive.jsonl"),
                                  body_manners._json_file(path.with_name(body_manners.FINDING_ASK_STATE)).get("asked_at"))
    if goal_id:
        # The return is counted BEFORE the write: a crash in between costs one return, never an uncounted one.
        new["returns"].append(now.isoformat())
        new["earned"] = False
    if new:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(new), encoding="utf-8")
        os.replace(tmp, path)
    if goal_id:
        verdict = signal(goal_id, "--reason", REASON + reason)
        print(f"[standing-goal-recall] {goal_id} offered again now: {reason}" if verdict.startswith("SET")
              else f"[standing-goal-recall] {goal_id} NOT offered early: {verdict}")
    elif reason:
        print(f"[standing-goal-recall] no early return: {reason}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - a close never fails on this; the clock still brings the goal
        print(f"[standing-goal-recall] skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(0)
