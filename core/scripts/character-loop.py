#!/usr/bin/env python3
"""character-loop.py -- the plain code of the game-character loop profile.

A Mind whose profile.yaml carries `loop_profile: game-character` runs this loop instead of the
fleet's /boot + /prime + aspirations loop. Three commands, each reached through a thin wrapper:

  next    (character-next.sh)           one decision per call, printed as ONE JSON line:
            {"next": "goal", "goal": {...}}    the next due goal: run it, then record it
            {"next": "woke"}                   a wake signal broke the wait: answer what was delivered
            {"next": "wait", "until": <iso>, "held": {<goal id>: [<goal id>, ...]}}
                                               nothing came due within MAX_WAIT_S: run next again.
                                               held: each goal its blocked_by holds back, with the
                                               live goals it waits on (empty when none is held;
                                               at most GOALS_MAX_LINES goals, in queue order)
            {"next": "stop"}                   a stop signal is raised: run the graceful stop
            {"next": "error", "error": <text>} anything in the call failed (printed after ERROR_WAIT_S)
          With nothing due it WAITS inside the call (interruptible-sleep.sh, no debounce), so a
          waiting Mind spends nothing. The caller gives the call a 600 s timeout. --peek decides
          without waiting.
  first   (character-next.sh --first)   the small first context of iteration 1.
  record  (character-record.sh)         the light record of one goal run: done or failed.

The contract (selector, entry, commands, first context, the seams with the vessel and the
harness) is core/config/conventions/character-loop.md. Why the code looks this way is
core/config/rationale/character-loop.md. Change all three together.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from _paths import AGENT_DIR, AGENT_NAME, PROJECT_ROOT, WORLD_DIR  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  (never a bare "bash": guard-580)
from _wake_timers import (  # noqa: E402
    DEFAULT_DEFER_TIMEOUT_H,
    DEFAULT_RECURRING_INTERVAL_H,
    _add_hours,
    _parse_iso,
)

# One foreground call is capped at 600 s on both harnesses, and the skill asks for that timeout
# (zakcode's default is 120 s). interruptible-sleep.sh counts one-second steps, which run long on
# a loaded box, so wait() also bounds the wait by the wall clock. 500 s leaves the call 100 s for
# its reads, the process starts and an error pause.
MAX_WAIT_S = 500
# Every error is printed only after this pause (time.sleep, so a broken sleep script cannot skip
# it), so a persistent fault costs one call a minute instead of spinning the loop.
ERROR_WAIT_S = 60
# character-record.sh failed: the goal is not picked again for this long.
FAILED_RETRY_MINUTES = 30
OPEN_STATUSES = ("pending", "in-progress")
# Another agent's claim holds its goal this many hours after claimed_at (at most twice a recurring
# goal's interval), then lapses: goal-selector.py's claim timeout, read there from aspirations.yaml
# multi_agent.claim_timeout_hours (a test pins the copy). A defer_reason's timeout is
# DEFAULT_DEFER_TIMEOUT_H, the same file's defer_reason_timeout_hours (pinned by the same test).
CLAIM_TIMEOUT_H = 4
# A blocked_by entry holds its goal while the goal it names is live: any status but these
# (aspirations.py TERMINAL_GOAL_STATUSES; a test pins the copy).
TERMINAL_STATUSES = ("completed", "skipped", "expired", "decomposed", "superseded")
# A defer_reason opening with one of these never expires: a human gate, a member's pause
# (goal-selector.py _NEVER_EXPIRING_DEFER_PREFIXES; a test pins the copy).
NEVER_EXPIRING_DEFER_PREFIXES = ("human_blocked:", "member_paused:")
PRIORITY_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
# The framework's own maintenance aspirations, which init-world.sh and init-agent.sh copy into every
# Mind from these files (reflection, replay, sprint planning and the like). They are a fleet agent's
# chores, never a character's, so the picker skips an aspiration that matches one of them by id AND
# title. The title is part of the match because a vessel writer takes the next free id, which is
#  in an empty queue.
FRAMEWORK_SEED_FILES = ("world-aspirations-initial.jsonl", "agent-aspirations-initial.jsonl",
                        "agent-aspirations-onboard.jsonl")
# The first context stays small: nothing else loads before the first aspire.
SELF_MAX_CHARS = 1200
GOALS_MAX_LINES = 10
TITLE_MAX_CHARS = 100
# Shown when profile.yaml names no urgent kinds. Display only: which kinds interrupt the Mind
# is decided by the vessel and the harness, never here (rationale: "One home for urgency").
DEFAULT_URGENT_KINDS = (
    "someone speaks to you",
    "your body died or is stuck",
    "a reaction failed",
    "a goal failed three times",
    "farewell",
)


def _now():
    """The framework's wall clock: naive, and UTC by the framework's posture (TZ=UTC on every box,
    architecture-reference.md "Timestamp Posture"). goal-selector.py compares with it, and the goal
    writers stamp with it (datetime.now(): the daemon's mind_api/src/endpoints/aspirations_write.py,
    and aspirations.py), so every time the picker compares was made on this clock while each process
    carries TZ=UTC. A separate UTC clock here would mix two clocks on a box that broke the posture."""
    return datetime.now().replace(microsecond=0)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None


def _printable(text):
    """text with every character UTF-8 cannot carry written as its backslash escape. The only such
    character is a lone surrogate, which a stored JSON escape like "\\ud83d" decodes to, and printing
    one raises: that goal would turn every call into an error and starve the queue. Inside a JSON
    string the escape written here reads back as the same value; all other text stays as it is.
    The framework's processes print UTF-8 (PYTHONIOENCODING in .claude/settings.json; Python's UTF-8
    default on the vessel's Linux)."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def emit(obj, rc=0):
    print(_printable(json.dumps(obj, ensure_ascii=False)))
    return rc


# --- the queues -------------------------------------------------------------------------

def _read_queue(path):
    """Aspiration records of one queue file. A missing file is an empty queue. An unreadable
    file, or a line that is not JSON, RAISES: a broken read must never read as 'nothing due'.
    Records split at "\\n" only: splitlines() would also cut one at a raw U+2028 or U+0085 inside a
    string value."""
    if not Path(path).exists():
        return []
    records = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").split("\n"), 1):
        if line.strip():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{n} is not JSON ({exc.msg})") from None
    return records


def _seed_key(asp):
    """An aspiration's (id, title) as text, so a record whose id or title is not text still compares."""
    return str(asp.get("id")), str(asp.get("title"))


def _framework_seeds():
    """_seed_key of every aspiration the framework seeds (FRAMEWORK_SEED_FILES), read each call."""
    seeds = set()
    for name in FRAMEWORK_SEED_FILES:
        for asp in _read_queue(Path(PROJECT_ROOT) / "core" / "config" / name):
            if isinstance(asp, dict):
                seeds.add(_seed_key(asp))
    return seeds


def load_goals():
    """(source, goal) for every goal of an active aspiration, world queue first, then agent,
    leaving out the framework's own maintenance aspirations (FRAMEWORK_SEED_FILES). A record of
    the wrong shape (an aspiration that is not an object, goals that are not a list, a goal that is
    not an object) is skipped. A queue whose directory is not resolved, or does not exist, RAISES,
    as an unreadable file does: read as an empty queue it would idle the Mind without a word."""
    seeds = _framework_seeds()
    pairs = []
    for source, base in (("world", WORLD_DIR), ("agent", AGENT_DIR)):
        if not base:
            raise ValueError(f"the {source} queue's directory is not resolved")
        if not Path(base).is_dir():
            raise ValueError(f"the {source} queue's directory {base} does not exist")
        for asp in _read_queue(Path(base) / "aspirations.jsonl"):
            if not isinstance(asp, dict) or str(asp.get("status") or "active") != "active":
                continue
            if _seed_key(asp) in seeds:
                continue
            goals = asp.get("goals")
            for goal in goals if isinstance(goals, list) else []:
                if isinstance(goal, dict):
                    pairs.append((source, goal))
    return pairs


# --- the picker --------------------------------------------------------------------------

def _interval_hours(goal):
    """A recurring goal's interval: interval_hours, else remind_days x 24, else 24 h."""
    for value, scale in ((goal.get("interval_hours"), 1), (goal.get("remind_days"), 24)):
        try:
            hours = float(value) * scale
        except (TypeError, ValueError, OverflowError):  # OverflowError: an integer too large for a float
            continue
        if hours > 0:
            return hours
    return DEFAULT_RECURRING_INTERVAL_H


def _eligible(participants):
    """The fleet's participant rule, kept identical to goal-selector.py: _is_agent_eligible after
    _ensure_list(participants, ["agent"]) (a test pins the two together). No participants, or
    "agent", picks; ["user"] alone never does; this agent's own name picks; a list of other
    agents' names does not."""
    if participants is None or not isinstance(participants, (list, str)):
        participants = ["agent"]
    elif isinstance(participants, str):
        participants = [participants]
    if not participants:
        return True
    if participants == ["user"]:
        return False
    if "agent" in participants:
        return True
    if AGENT_NAME and AGENT_NAME in participants:
        return True
    return not [p for p in participants if p != "user"]


def _when(value):
    """A stored timestamp as a naive datetime on _now()'s clock (the framework's form), or None when
    it is absent or unreadable, as _parse_iso reads it. One with an offset is converted to the
    process's zone, the zone _now() reads, so it never meets a naive one in a comparison; one the
    conversion cannot place (out of range) reads as None like any unreadable time, so one bad record
    never stops the queue."""
    dt = _parse_iso(value)
    if dt is not None and dt.tzinfo is not None:
        try:
            dt = dt.astimezone().replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):  # OSError: Windows' localtime refuses the year
            return None
    return dt


def _live_ids(pairs):
    """Ids of the goals read that are not finished (TERMINAL_STATUSES): the blocked_by test."""
    return {g.get("id") for _, g in pairs
            if isinstance(g.get("id"), str) and str(g.get("status") or "").lower() not in TERMINAL_STATUSES}


def _blocked_by(goal):
    """The goal ids a goal's blocked_by names: a list of ids, or one id as a bare string."""
    deps = goal.get("blocked_by")
    deps = [deps] if isinstance(deps, str) else deps if isinstance(deps, list) else []
    return [dep for dep in deps if isinstance(dep, str)]


def due_at(goal, now, live_ids, source):
    """When this profile may run the goal, or None if it never picks it.

    Picked: a goal whose id is non-empty text; status pending or in-progress (this loop claims
    nothing); eligible by the fleet's participant rule (_eligible); no blocked_by entry naming a
    goal that is still live (live_ids, from _live_ids over the goals read; always pass it); and no
    claim by another agent that goal-selector.py honours for good. The selector never offers an
    in-progress goal, and gives the agent queue no claim timeout, so another agent's claim on an
    in-progress goal, or on any goal of the agent queue (`source`, the queue the goal came from;
    always pass it), keeps the goal from this profile too.
    Due: a recurring goal at lastAchievedAt + its interval, or since it was created when it has
    never run; a one-shot goal since it was created. Never before a deferred_until still ahead.
    Once none is ahead, a defer_reason holds as goal-selector.py holds it: a never-expiring one
    (NEVER_EXPIRING_DEFER_PREFIXES) is never picked, any other holds until defer_reason_set_at +
    DEFAULT_DEFER_TIMEOUT_H. A past deferred_until never clears a defer_reason (g-115-3150).
    Another agent's claim on a pending goal of the world queue holds it until the claim lapses,
    CLAIM_TIMEOUT_H after claimed_at (at most twice a recurring goal's interval); then the goal is
    due since the lapse, as a past deferred_until makes it due since that time. A defer_reason_set_at
    or claimed_at that is absent, unreadable (_when) or still ahead of now holds nothing, as the
    selector's hours_since reads it (the fleet's fail-open).
    """
    gid = goal.get("id")
    if not isinstance(gid, str) or not gid:
        return None
    status = str(goal.get("status") or "").lower()
    if status not in OPEN_STATUSES:
        return None
    if not _eligible(goal.get("participants")):
        return None
    if any(dep in live_ids for dep in _blocked_by(goal)):
        return None
    claimer = goal.get("claimed_by")
    foreign_claim = bool(claimer) and claimer != AGENT_NAME
    if foreign_claim and (status == "in-progress" or source != "world"):
        return None
    due = _when(goal.get("created_at")) or now
    if goal.get("recurring"):
        last = _when(goal.get("lastAchievedAt"))
        if last is not None:
            due = _add_hours(last, _interval_hours(goal)) or now
    hold = _when(goal.get("deferred_until"))
    reason = str(goal.get("defer_reason") or "")
    if reason and (hold is None or hold <= now):
        if reason.lower().startswith(NEVER_EXPIRING_DEFER_PREFIXES):
            return None
        set_at = _when(goal.get("defer_reason_set_at"))
        hold = _add_hours(set_at, DEFAULT_DEFER_TIMEOUT_H) if set_at is not None and set_at <= now else None
    if hold is not None and hold > due:
        due = hold
    claimed = _when(goal.get("claimed_at"))
    if foreign_claim and claimed is not None and claimed <= now:
        hours = min(CLAIM_TIMEOUT_H, 2 * _interval_hours(goal)) if goal.get("recurring") else CLAIM_TIMEOUT_H
        lapse = _add_hours(claimed, hours)
        if lapse is not None and lapse > due:
            due = lapse
    return due


def _rank(goal, due):
    return (PRIORITY_RANK.get(str(goal.get("priority") or "").upper(), 1), due, str(goal.get("id") or ""))


def pick(pairs, now):
    """(ready, next_due, held): the goal to run now as (source, goal), or None; the earliest due
    time among the goals not yet due, or None when no other goal will come due by itself; and
    {goal id: [the live goals it waits on, sorted, once each]} for each goal only its blocked_by
    holds back, the first GOALS_MAX_LINES of them in queue order, so a long chain keeps the line short.
    A goal waiting on one that never finishes (a cycle, a prerequisite only someone else can run)
    waits for ever, as on the fleet, whose selector holds it too and whose precheck only reports
    it (dependency-cycle-check.py); this profile runs no precheck, so the wait line reports it.
    Order among due goals: HIGH before MEDIUM before LOW, then the oldest due, then the id."""
    live = _live_ids(pairs)
    ready, future, held = [], [], {}
    for source, goal in pairs:
        due = due_at(goal, now, live, source)
        if due is None:
            if len(held) < GOALS_MAX_LINES and due_at(goal, now, frozenset(), source) is not None:
                held[goal["id"]] = sorted({dep for dep in _blocked_by(goal) if dep in live})
            continue
        if due <= now:
            ready.append((_rank(goal, due), source, goal))
        else:
            future.append(due)
    ready.sort(key=lambda r: r[0])
    first = (ready[0][1], ready[0][2]) if ready else None
    return first, (min(future) if future else None), held


def goal_view(source, goal):
    return {
        "id": goal.get("id"),
        "title": goal.get("title"),
        "skill": goal.get("skill") or None,
        "priority": goal.get("priority"),
        "recurring": bool(goal.get("recurring")),
        "source": source,
    }


def wait_seconds(next_due, now):
    if next_due is None:
        return MAX_WAIT_S
    return max(1, min(MAX_WAIT_S, math.ceil((next_due - now).total_seconds())))


# --- signals and the wait ------------------------------------------------------------------

def stop_raised():
    session = Path(AGENT_DIR) / "session" if AGENT_DIR else None
    return bool(session) and ((session / "stop-requested").exists() or (session / "stop-loop").exists())


def wait(seconds):
    """The loop's idle wait, in the foreground: interruptible-sleep.sh with the wake debounce
    off, so every delivered wake breaks it at once (rationale: "Why no debounce"). The wall clock
    bounds it too, because the script counts one-second steps (see MAX_WAIT_S). It returns 0 at
    the end of the wait or on a stop signal, 2 on a wake signal. No output pipe is held, so a
    timed-out sleep is reaped at once."""
    env = dict(os.environ, WAKE_DEBOUNCE_SECONDS="0")
    try:
        return subprocess.run(
            bash_cmd(SCRIPTS / "interruptible-sleep.sh", int(seconds)),
            env=env, stdout=subprocess.DEVNULL, check=False, timeout=seconds,
        ).returncode
    except subprocess.TimeoutExpired:
        return 0


def error(text, peek=False):
    """Print an error decision after ERROR_WAIT_S (not when peeking), so a fault never spins the loop."""
    if not peek:
        time.sleep(ERROR_WAIT_S)
    return emit({"next": "error", "error": text}, rc=1)


def decide(peek):
    """One decision, printed as one JSON line (the module docstring lists them).

    Any failure in the call, an unreadable queue, a process that would not start or a bug alike,
    is an error decision named by its exception type: a traceback has no `next` and skips the error
    pause, so the skill would run the command again at once and spin the loop."""
    try:
        return _decide(peek)
    except Exception as exc:
        return error(f"{type(exc).__name__}: {exc}", peek)


def _decide(peek):
    """Stop first, then a due goal, else wait (in the call unless peek) and decide again."""
    if not AGENT_DIR:
        return error("no agent is bound (MIND_AGENT is not set), so no queue or stop signal can be read", peek)
    if stop_raised():
        return emit({"next": "stop"})
    first, next_due, held = pick(load_goals(), _now())
    if first:
        return emit({"next": "goal", "goal": goal_view(*first)})
    seconds = wait_seconds(next_due, _now())
    if peek:
        return emit({"next": "wait", "seconds": seconds, "until": _iso(next_due), "held": held})
    rc = wait(seconds)
    if stop_raised():
        return emit({"next": "stop"})
    if rc == 2:
        return emit({"next": "woke"})
    if rc != 0:
        return error(f"interruptible-sleep.sh exited {rc}")
    first, next_due, held = pick(load_goals(), _now())
    if first:
        return emit({"next": "goal", "goal": goal_view(*first)})
    return emit({"next": "wait", "until": _iso(next_due), "held": held})


# --- the first context ---------------------------------------------------------------------

def _front_matter(text):
    """(front matter, body) of a markdown file; ({}, text) when it has no leading --- block.

    Read the way the served harness reads a rule's front matter (Zak-Code
    rules._split_frontmatter): one `key: value` per line, split at the first colon, quotes
    stripped, the last line of a key wins. Never as YAML: a body skill's description reads
    like "Use Bash, never Read: bash ...", which a YAML parser refuses."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            break
    else:
        return {}, text
    meta = {}
    for raw in lines[1:end]:
        line = raw.strip()
        if line and not line.startswith("#") and ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip().lower()] = value.strip().strip("\"'")
    return meta, "\n".join(lines[end + 1:])


def _self_excerpt():
    path = Path(AGENT_DIR) / "self.md" if AGENT_DIR else None
    if not path or not path.exists():
        return "(no self.md)"
    _, body = _front_matter(path.read_text(encoding="utf-8"))
    body = "\n".join(ln for ln in body.strip().splitlines() if ln.strip())
    return body if len(body) <= SELF_MAX_CHARS else body[:SELF_MAX_CHARS].rstrip() + " ..."


def _profile():
    """(profile dict, problem or None). The profile is read for body_skill and urgent_kinds."""
    path = Path(AGENT_DIR) / "profile.yaml" if AGENT_DIR else None
    if not path or not path.exists():
        return {}, "no profile.yaml"
    import yaml
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        return {}, f"profile.yaml does not parse ({type(exc).__name__})"
    return (data if isinstance(data, dict) else {}), None


def _body_line(profile):
    rel = profile.get("body_skill")
    if not rel:
        return "(your profile names no body skill: body_skill is not set)"
    path = Path(PROJECT_ROOT) / str(rel)
    if not path.exists():
        return f"(the body skill {rel} is missing)"
    meta, _ = _front_matter(path.read_text(encoding="utf-8"))
    desc = " ".join(str(meta.get("description") or "").split())
    return f"{desc} (from {rel})" if desc else f"(the body skill {rel} has no description line: read it)"


def _urgent_line(profile):
    kinds = profile.get("urgent_kinds")
    if isinstance(kinds, list) and kinds:
        return ", ".join(str(k) for k in kinds) + " (from your profile)"
    return ", ".join(DEFAULT_URGENT_KINDS) + " (the defaults; your profile names none)"


def _goal_lines(pairs, now):
    live = _live_ids(pairs)
    rows = []
    for source, goal in pairs:
        due = due_at(goal, now, live, source)
        if due is not None:
            rows.append((due > now, _rank(goal, due), source, goal))
    rows.sort(key=lambda r: (r[0], r[1]))
    lines = []
    for _, _, source, goal in rows[:GOALS_MAX_LINES]:
        title = " ".join(str(goal.get("title") or "").split())[:TITLE_MAX_CHARS]
        cadence = f"every {_interval_hours(goal):g} h" if goal.get("recurring") else "once"
        skill = f", skill {goal['skill']}" if goal.get("skill") else ""
        lines.append(f"- {goal.get('id')} [{goal.get('priority') or 'MEDIUM'}] {title} "
                     f"({cadence}{skill}, source {source})")
    if len(rows) > GOALS_MAX_LINES:
        lines.append(f"  (+{len(rows) - GOALS_MAX_LINES} more)")
    return lines or ["(none)"]


def first_context():
    now = _now()
    try:
        goals = _goal_lines(load_goals(), now)
    except Exception as exc:
        goals = [f"(your goals could not be read: {type(exc).__name__}: {exc})"]
    profile, problem = _profile()
    lines = [
        "FIRST CONTEXT (game-character loop, iteration 1). Read it, send ONE aspire, record it, then run the loop.",
        "",
        "WHO YOU ARE:",
        _self_excerpt(),
        "",
        "YOUR GOALS (due first at the top):",
        *goals,
        "",
        "YOUR BODY: " + _body_line(profile),
        "URGENT (answer before any goal): " + _urgent_line(profile),
        "THE MENU: when a perception listing your reusable plans has arrived, its top lines rank what to do first.",
    ]
    if problem:
        lines.append(f"(profile: {problem})")
    lines += [
        "",
        "NOW: choose what your character does first. With the Bash tool, send exactly one aspire, as YOUR BODY says.",
        "Then record the goal it served:  bash core/scripts/character-record.sh --source <its source> <goal-id> done \"first aspire\"",
        "Then run the loop, with a 600000 ms Bash timeout:  bash core/scripts/character-next.sh",
    ]
    print(_printable("\n".join(lines)))
    return 0


# --- the record ----------------------------------------------------------------------------

def record(goal_id, outcome, note, source=None):
    """done: aspirations-complete-by.sh (a recurring goal advances lastAchievedAt and its counts,
    a one-shot goal closes). failed: deferred_until FAILED_RETRY_MINUTES out. Then one
    execution-diary line. Exits 1, naming the write, when the goal write fails.
    `source` (world or agent, the queue character-next.sh named) picks the queue. Without it the id
    must name a goal in one queue only: the record never guesses between two goals."""
    try:
        matches = [(s, g) for s, g in load_goals() if g.get("id") == goal_id and source in (None, s)]
    except Exception as exc:
        print(f"character-record: the queues could not be read: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if not matches:
        where = f"the {source} queue" if source else "the world or agent queue"
        print(f"character-record: {goal_id} is not a goal of an active aspiration in {where}", file=sys.stderr)
        return 1
    if len({s for s, _ in matches}) > 1:
        print(f"character-record: {goal_id} is a goal in both the world and the agent queue: run it again with "
              f"--source world or --source agent (character-next.sh named the source)", file=sys.stderr)
        return 1
    source = matches[0][0]
    try:
        if outcome == "done":
            cmd = bash_cmd(SCRIPTS / "aspirations-complete-by.sh", goal_id, AGENT_NAME, "--source", source,
                           *(("--key-finding", note) if note else ()))
            wrote = "complete-by"
        else:
            until = _iso(_now() + timedelta(minutes=FAILED_RETRY_MINUTES))
            cmd = bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source,
                           goal_id, "deferred_until", until)
            wrote = f"deferred_until {until}"
    except ValueError as exc:  # win32 only: bash_cmd refuses an argument Windows would corrupt
        print(f"character-record: the {outcome} write for {goal_id} was not sent: {exc}", file=sys.stderr)
        return 1
    done = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        print(f"character-record: the {outcome} write for {goal_id} failed (rc={done.returncode}): "
              f"{(done.stderr or done.stdout).strip()[-600:]}", file=sys.stderr)
        return 1
    line = {"entry_type": "decision", "goal_id": goal_id,
            "content": f"character-record: {outcome} ({wrote}): {note}".rstrip(": ")}
    diary = subprocess.run(bash_cmd(SCRIPTS / "execution-diary.sh", "append"),
                           input=json.dumps(line), capture_output=True, text=True, check=False)
    if diary.returncode != 0:
        print(f"character-record: the goal write landed, the diary line did not (rc={diary.returncode}): "
              f"{(diary.stderr or diary.stdout).strip()[-300:]}", file=sys.stderr)
    return emit({"recorded": outcome, "goal_id": goal_id, "source": source, "wrote": wrote,
                 "diary": diary.returncode == 0}, rc=0 if diary.returncode == 0 else 1)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="character-loop.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    nxt = sub.add_parser("next")
    nxt.add_argument("--peek", action="store_true")
    sub.add_parser("first")
    rec = sub.add_parser("record")
    rec.add_argument("--source", choices=("world", "agent"), default=None)
    rec.add_argument("goal_id")
    rec.add_argument("outcome", choices=("done", "failed"))
    rec.add_argument("note", nargs="?", default="")
    args = parser.parse_args(argv)
    if args.cmd == "next":
        return decide(args.peek)
    if not AGENT_DIR:
        print("character-loop: no agent is bound (MIND_AGENT is not set)", file=sys.stderr)
        return 1
    if args.cmd == "first":
        return first_context()
    return record(args.goal_id, args.outcome, " ".join(args.note.split()), args.source)


if __name__ == "__main__":
    sys.exit(main())
