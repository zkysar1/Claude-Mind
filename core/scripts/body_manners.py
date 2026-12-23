#!/usr/bin/env python3
"""body_manners -- the manners the one loop takes on for a Mind that has a body ().

The one loop is the fleet's loop (/aspirations, run by every Mind). A game Mind adds one thing: a body, the
vessel's verb at <workspace>/../bin/body.sh (the file character-loop.py and body-log-read.py call). Each manner
below is INERT for a Mind without that file: body_present() is the one predicate, and every entry point returns
"nothing" while it reads false, so the fleet's own Minds behave exactly as before.

The manners (core/config/conventions/body-manners.md holds the whole keep-or-retire list, with its evidence):

  seeds      the framework's maintenance seed aspirations (FRAMEWORK_SEED_FILES) stay out of the queue. init-agent.sh
             and init-world.sh do not copy them; hygiene() retires the ones already in the AGENT queue (retire
             refuses a live recurring goal, so each is expired first, in the order guard-1031 gives); and the goal
             selector's candidate_filter() skips them wherever they still sit (rb-103174).
  send hold  an aspire the Mind sent waits for the body log's proof for PENDING_PROOF_MINUTES. The Mind's goals are
             still offered (g-391-352): the engine keeps ONE aspire per Mind and a newer one replaces it, so the hold
             stops a second aspire, not the other goals.
  first      a run's first aspire comes before any listed goal's skill (g-115-16422), and is asked for until the body took
             one from the Mind. The record the body's tool keeps says so, never the queue: a refused aspire can be recorded
             `sent` there all the same (g-370-12522). The small loop asks by this rule too, read from here (guard-8093).
  keep       a line to keep is asked for on a clock: LEARN_FIRST_MINUTES into a run, then every LEARN_EVERY_MINUTES,
             when the execution diary shows the Mind did something since the last ask. The record verb's
             --reaction flag pairs a line with a member's reaction (g-391-311).
  park       a Mind whose body is dead stops itself (the owner's pick of 2026-12-15, with the engine's pause as the
             backstop): once the body log's health entries say the body has been down PARK_AFTER_DOWN_MINUTES, no goal
             and no line to keep is offered and the Mind waits, WAIT_MAX_S at a time, until the body is back. A log that
             cannot be read leaves the Mind running (fail-open).

The send hold, the keep clock and the park are the small loop's rules (character-loop.py), carried here by value: the
same constants, the same state files (session/character-learn.json for the keep clock,
session/character-park.json for the park) and a parity
test (test_body_manners.py) that fails when the two copies drift. When the small loop is deleted (g-391-339) this
module is the only copy.

The hold's semantics (g-391-352): the engine keeps ONE aspire per Mind and a newer one replaces it, so the hold is a
one-slot rule at SEND time, not a Mind lock. The selector never refuses a goal because an aspire waits; the HOLD text
tells the Mind to send no second aspire, and that is the whole enforcement. For a wait left over from an earlier run the
text also says it does not hold this run's first aspire (g-391-358). (Run 1 of g-391-337's re-run showed a
Mind-wide lock filling each wait with paid research while mind goals went unoffered; the owner ruled the lock out.)

CLI (through core/scripts/body-manners.sh):
  present        exit 0 when a body is here, 1 when not (what init-agent.sh and init-world.sh ask)
  status [--json]  what is due, read only
  act            do and print what is due: hygiene, the park, the first aspire, the hold, the keep ask. The entry battery's
                 body_manners row dispatches it. It prints only what is due and exits 0, or 1 when a retire failed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

# The vessel's body verb, as the Mind types it from the workspace root (character-loop.py BODY_VERB).
BODY_VERB = "../bin/body.sh"

# The aspirations the framework seeds into a queue (character-loop.py FRAMEWORK_SEED_FILES; the parity test pins both).
FRAMEWORK_SEED_FILES = (
    "world-aspirations-initial.jsonl",
    "agent-aspirations-initial.jsonl",
    "agent-aspirations-onboard.jsonl",
)

# The seeds a Mind WITH A BODY keeps: the learning-loop goals of  "Maintain Agent Health" (, the
# owner's read of the  run-1 verdict, 2026-12-20). Run 1 showed a body Mind whose ONLY goals were the
# send-hold-blocked maintenance seeds going all-blocked at +2.9 minutes and filling each wait with paid research
# while its own learning stopped. The framework's own way — "the mind is meant to close a bunch of mind goals in the
# background without the body ever knowing" — is that these run under the body, so init-agent.sh copies them in
# and the selector offers them. The seeds still LEFT OUT, each with its reason (outcome 2):
#   - world /002/003 (Explore and Learn, Operating Rhythm, Memory Hygiene): the shared world queue and its
#     sprints, self-update and hygiene lanes belong to the developer fleet, not a game Mind's own queue; init-world.sh
#     still leaves its world queue empty for a body Mind (unchanged).
#   - agent  (Orient and Specialize): onboarding reads world/program.md and the shared tree — fleet work, and
#     the vessel's own program is written by its provisioning, not by this loop.
# A seed the body Mind keeps is NOT retired by hygiene (which retires what it leaves out) and NOT skipped by the
# selector's filter. Keyed by id AND title, the way framework_seed_keys matches, so a vessel's own aspiration that
# takes a shipped id is never mistaken for the seed it replaced.
KEPT_SEED_KEYS = frozenset({
    ("asp-001", "Maintain Agent Health"),
})

OPEN_STATUSES = ("pending", "in-progress")
PENDING_PROOF_MINUTES = 30      # how long an aspire waits for the body log's proof
PROOF_SKEW_S = 60               # a send stamped further ahead of now than this holds nothing
SURVIVAL_TAG = "survival"
URGENT_PRIORITY = "HIGH"

LEARN_FIRST_MINUTES = 10
LEARN_EVERY_MINUTES = 20
LEARN_STATE = "character-learn.json"   # the small loop's file, so one Mind has one clock whichever loop runs
LEARN_MAX_CHARS = 200
MANNERS_STATE = "body-manners.json"
DIARY_TAIL_BYTES = 64 * 1024
# Diary lines that are not the Mind doing something: the small loop's own error, recall and kept-line lines.
DIARY_NOT_ACTIVITY = ("character-loop error: ", "character-loop: recall_push ", "character-loop recall: ",
                      "character-record: learn ", "character-record: promote ")
IGNORED_PERCEPTION_RE = re.compile(r"perception-reaction:.*\bdecision=ignore\b", re.DOTALL)

WAIT_MAX_S = 500
HYGIENE_TIMEOUT_S = 120
# The park: the small loop's constants (character-loop.py), pinned equal by the parity test.
PARK_AFTER_DOWN_MINUTES = 2
PARK_STATE = "character-park.json"   # the small loop's file, so one Mind has one record whichever loop runs
PARK_KINDS = ("health",)
PARK_MAX_PAGES = 5
PARK_PAGE_MAX = 200
BODY_LOG_TIMEOUT_S = 45
PARK_FRESH_S = 2 * WAIT_MAX_S      # how long the selector's filter trusts a saved verdict: two waits
LOG_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
BODY_LOG_HEADER_RE = re.compile(r"^BODY LOG for .+ \(body-log/v0\), (\d+) entries: ")
BODY_LOG_LAST_RE = re.compile(r"^cursor=(\S+) logId=(\S+) more=(\S+) gap=(\S+) reset=(\S+)$")
BODY_GONE = "gone"                 # body_down_read's answer when the route says no body exists
# The first aspire. Beside the workspace the body's tool keeps the last aspire the Mind asked for, and after a send the body
# took a mark: 16 hex of the kept file's sha256, a colon, and which body process took it.
# Rationale (WHY it is asked for until the body took one): core/config/rationale/first-aspire.md
ASPIRE_KEPT = "../aspire.last"
ASPIRE_SENT = "../aspire.sent"
ASPIRE_OWN_SEND_S = 10             # a mark later than this after the kept file is the body sending it again, not the Mind
FIRST_ASKS = 10                    # per body process, so a body that can never take one is not asked forever
FIRST_EVERY_S = 300                # between asks, after the second, which comes at once
UNITS_TIMEOUT_S = 10
UNITS_MAX = 10
UNIT_NAME_CHARS = 40
UNIT_KEY_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:+/ -]{0,127}")   # safe between double quotes on a command line
SEED_RETIRE_NOTE = ("Retired unrun: a framework maintenance seed, kept out of a Mind that has a body "
                    "(body_manners hygiene, rb-103174).")


# --- the one predicate -----------------------------------------------------------------------------------------

def project_root():
    """The workspace root this script belongs to (core/scripts -> core -> root): the root _paths.PROJECT_ROOT names."""
    return SCRIPTS.parent.parent


def body_present(root=None):
    """True when the vessel's body verb sits beside the workspace: <root>/../bin/body.sh is a file."""
    return (Path(root if root is not None else project_root()) / BODY_VERB).is_file()


# --- small readers ----------------------------------------------------------------------------------------------

def _now():
    return datetime.now().replace(microsecond=0)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None


def _when(value):
    """A stored timestamp as a naive datetime on _now()'s clock, or None when absent or unreadable."""
    from _wake_timers import _parse_iso
    dt = _parse_iso(value)
    if dt is not None and dt.tzinfo is not None:
        try:
            dt = dt.astimezone().replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
    return dt


def _read_queue(path):
    """The records of an aspirations JSONL file ([] when it is missing); a line that is not an object is skipped."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    records = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _json_file(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path, data):
    """True when the state landed on disk."""
    try:
        Path(path).write_text(json.dumps(data), encoding="utf-8")
    except OSError as exc:
        print(f"body-manners: {Path(path).name} could not be written ({type(exc).__name__}: {exc})", file=sys.stderr)
        return False
    return True


def _session_file(agent_dir, name):
    return Path(agent_dir) / "session" / name


# --- seeds ------------------------------------------------------------------------------------------------------

def _seed_key(asp):
    """An aspiration's (id, title) as text, so a record whose id or title is not text still compares."""
    return str(asp.get("id")), str(asp.get("title"))


def framework_seed_keys(root=None):
    """{(id, title)} of every aspiration the framework seeds, read from core/config each call. The match is by id AND
    title: the vessel writes its own aspiration after init-agent.sh, and an empty queue hands it asp-001."""
    base = Path(root if root is not None else project_root()) / "core" / "config"
    keys = set()
    for name in FRAMEWORK_SEED_FILES:
        keys.update(_seed_key(asp) for asp in _read_queue(base / name))
    return keys


def is_framework_seed(asp, keys):
    return isinstance(asp, dict) and _seed_key(asp) in keys


def is_kept_seed(asp):
    """True for a seed the body Mind KEEPS (KEPT_SEED_KEYS): the learning-loop goals of  (). init-agent.sh
    copies them in, the selector offers them, and hygiene never retires them. The vessel's own aspiration that takes a
    shipped id is never mistaken for the seed: the match is id AND title, as framework_seed_keys matches."""
    return isinstance(asp, dict) and _seed_key(asp) in KEPT_SEED_KEYS


def _is_active(asp):
    return isinstance(asp, dict) and str(asp.get("status") or "active") == "active"


def _live_goals(aspirations, seeds):
    """Every goal of an active aspiration that is not a framework seed, from the queues given."""
    goals = []
    for asp in aspirations:
        if not _is_active(asp) or _seed_key(asp) in seeds:
            continue
        found = asp.get("goals")
        goals.extend(g for g in (found if isinstance(found, list) else []) if isinstance(g, dict))
    return goals


def _pristine(asp):
    """True when no goal of the aspiration was ever run, claimed or noted: only then is it retired unseen."""
    goals = asp.get("goals")
    for goal in goals if isinstance(goals, list) else []:
        if not isinstance(goal, dict) or str(goal.get("status") or "pending") != "pending":
            return False
        if goal.get("lastAchievedAt") or goal.get("achievedCount") or goal.get("claimed_by") or goal.get("outcome_note"):
            return False
    return True


# --- the send hold (character-loop.py: _unproven_send, sends_in_flight, _urgent_survival, _send_hold) ------------

def _unproven_send(goal):
    """(phrase, sent_at) of the aspire the Mind last sent for this goal while nothing has closed the goal since, else
    None. A send that carries lapsed_at is answered; a body_aspire of the wrong shape is no send (fail-open)."""
    send = goal.get("body_aspire")
    if not isinstance(send, dict) or send.get("lapsed_at") is not None:
        return None
    phrase, sent_at = send.get("phrase"), _when(send.get("sent_at"))
    if not isinstance(phrase, str) or not phrase.strip() or sent_at is None:
        return None
    if goal.get("recurring"):
        last = _when(goal.get("lastAchievedAt"))
        if last is not None and last >= sent_at:
            return None
    elif str(goal.get("status") or "").lower() not in OPEN_STATUSES:
        return None
    return " ".join(phrase.split()), sent_at


def _proof_window_end(send):
    return send[1] + timedelta(minutes=PENDING_PROOF_MINUTES)


def sends_in_flight(goals, now):
    """[(goal, (phrase, sent_at))] for each aspire that still waits for its proof, oldest first: no close since, its
    wait not over, no failed record since (a deferral that reaches the wait's end answers it), and a sent_at no more
    than PROOF_SKEW_S ahead of now."""
    flights = []
    for goal in goals:
        gid = goal.get("id")
        if not isinstance(gid, str) or not gid or str(goal.get("status") or "").lower() not in OPEN_STATUSES:
            continue
        send = _unproven_send(goal)
        if send is None or _proof_window_end(send) <= now or send[1] > now + timedelta(seconds=PROOF_SKEW_S):
            continue
        answered = _when(goal.get("deferred_until"))
        if answered is not None and answered >= _proof_window_end(send):
            continue
        flights.append((goal, send))
    return sorted(flights, key=lambda f: (f[1][1], str(f[0].get("id") or "")))


def _flight_at(agent_dir, goal, now=None):
    """The (phrase, sent_at) of the send still waiting for its proof for `goal` (its id), else None."""
    now = now or _now()
    try:
        from _paths import WORLD_DIR as _W
    except Exception:  # noqa: BLE001 - a module that cannot be imported reads no world queue
        _W = None
    keys = framework_seed_keys()
    goals = _live_goals(_read_queue(Path(agent_dir) / "aspirations.jsonl")
                         + (_read_queue(Path(_W) / "aspirations.jsonl") if _W else []), keys)
    flights = sends_in_flight(goals, now)
    found = [send for g, send in flights if str(g.get("id") or "") == str(goal or "")]
    return found[0] if found else None


def send_hold(goals, now):
    """When the latest wait of an aspire still waiting for its proof ends, or None."""
    return max((_proof_window_end(send) for _, send in sends_in_flight(goals, now)), default=None)


def urgent_survival(goal):
    """True for a goal tagged SURVIVAL_TAG whose priority is URGENT_PRIORITY: the one goal let through a hold."""
    tags = goal.get("tags")
    tags = [tags] if isinstance(tags, str) else tags if isinstance(tags, list) else []
    tagged = any(isinstance(t, str) and t.strip().lower() == SURVIVAL_TAG for t in tags)
    return tagged and str(goal.get("priority") or "").strip().upper() == URGENT_PRIORITY


# --- the park (character-loop.py: _body_down_read, _park_state, _body_down_since, _parked) -------------------------

def _run_body(root, args, timeout=None):
    """(rc, output) of one call of the body verb from the workspace root, its stdout and stderr together; rc None when it
    was killed for running past timeout (BODY_LOG_TIMEOUT_S). The output goes to a temp file, never a pipe: a descendant that
    outlives the verb keeps a pipe open, and a timeout that waits on it never ends on some boxes (rb-101179)."""
    from _runtime_bash import bash_cmd
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out:
        try:
            code = subprocess.run(bash_cmd(BODY_VERB, *args), stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, cwd=str(root), check=False,
                                  timeout=timeout or BODY_LOG_TIMEOUT_S).returncode
        except subprocess.TimeoutExpired:
            code = None
        out.seek(0)
        return code, out.read()


def body_down_read(root, run=None):
    """When the body went down, read from the body log: a datetime while it is down (its newest `health` entry with
    `event: down`, or its `end`, has no `event: back` after it), None while it is up or no body verb is here,
    BODY_GONE when the route says no body exists, and False when the log could not be read. Pages through at most
    PARK_MAX_PAGES. `run` takes (root, args) and answers (rc, output); it is _run_body."""
    root = Path(root)
    if not body_present(root):
        return None
    run = run or _run_body
    down, since, log_id = None, None, None
    for _ in range(PARK_MAX_PAGES):
        args = ["log", "--max", str(PARK_PAGE_MAX)]
        for kind in PARK_KINDS:
            args += ["--kind", kind]
        if since is not None:
            args += ["--since", since, "--log-id", log_id]
        try:
            code, out = run(root, args)
        except (OSError, ValueError):
            return False
        if code == 2 and re.search(r"^refused: no_body\b", out, re.M):
            return BODY_GONE
        if code != 0:
            return False
        lines = [ln.rstrip("\r") for ln in out.split("\n")]
        start = next((i for i, ln in enumerate(lines) if BODY_LOG_HEADER_RE.match(ln)), None)
        if start is None:
            return False
        count = int(BODY_LOG_HEADER_RE.match(lines[start]).group(1))
        trailer = next((BODY_LOG_LAST_RE.match(ln) for ln in lines[start + 1 + count:] if BODY_LOG_LAST_RE.match(ln)),
                       None)
        if trailer is None or (log_id is not None and trailer.group(2) != log_id):
            return False
        for line in lines[start + 1:start + 1 + count]:
            try:
                entry = json.loads(line)
            except ValueError:
                return False
            if not isinstance(entry, dict):
                continue
            if entry.get("kind") == "end" or (entry.get("kind") == "health" and entry.get("event") == "down"):
                down = _when(entry.get("t")) or _now()
            elif entry.get("kind") == "health" and entry.get("event") == "back":
                down = None
        if trailer.group(3) != "true":
            return down
        since, log_id = trailer.group(1), trailer.group(2)
        if not since.isdigit() or not LOG_ID_RE.match(log_id):
            return False
    return False  # more pages than the park reads: unknown, so the Mind runs as it would


def _park_key(agent_dir):
    run = _run_started(agent_dir)
    return _iso(run) if run is not None else None


def _park_state(agent_dir):
    """This run's park file; a file that is missing, unreadable, odd or another run's reads as {}, so a new run that
    starts before its new body attaches is not parked for the old body."""
    key = _park_key(agent_dir)
    state = _json_file(_session_file(agent_dir, PARK_STATE))
    return state if key is not None and state.get("run") == key else {}


def _save_park(agent_dir, since, now):
    """What the last read saw (down_since, None while the body is up) and when it looked: the small loop's two keys
    and checked_at, the one the selector's filter reads."""
    key = _park_key(agent_dir)
    if key is not None:
        _write_json(_session_file(agent_dir, PARK_STATE), {"run": key, "down_since": _iso(since), "checked_at": _iso(now)})


def park_read(agent_dir, root, now, peek=False, run=None):
    """(state, since): the body as the log reads it now, and when it went down. state is "up", "down", "gone" (the route
    says no body exists: since is what the last read saw, so a body whose log ended stays down and a Mind whose body
    never went down is not parked for it) or "unknown" (the log could not be read: the Mind runs as it ran before the
    park, because parking a live Mind is the worse error). A read that is not a peek saves what it saw."""
    if not body_present(root):
        return "up", None
    seen = body_down_read(root, run)
    if seen is False:
        return "unknown", None
    if seen == BODY_GONE:
        since = _when(_park_state(agent_dir).get("down_since"))
        if not peek and since is not None:
            _save_park(agent_dir, since, now)
        return "gone", since
    if not peek:
        _save_park(agent_dir, seen, now)
    return ("down" if seen is not None else "up"), seen


def park_decision(state, since, now):
    """When the body went down, if the Mind is parked for it: down (or gone) for PARK_AFTER_DOWN_MINUTES (). Else None."""
    if state in ("down", "gone") and since is not None and now - since >= timedelta(minutes=PARK_AFTER_DOWN_MINUTES):
        return since
    return None


def saved_park(agent_dir, now):
    """park_decision over the last read's saved verdict, with no body-log read: what the selector's filter asks. None
    unless the verdict is this run's and was made no more than PARK_FRESH_S ago (a loop that stopped reading must not
    hold goals back for ever)."""
    if not agent_dir:
        return None
    state = _park_state(agent_dir)
    since, checked = _when(state.get("down_since")), _when(state.get("checked_at"))
    if since is None or checked is None or not -PROOF_SKEW_S <= (now - checked).total_seconds() <= PARK_FRESH_S:
        return None
    return park_decision("down", since, now)


class CandidateFilter:
    """What the goal selector leaves out for a Mind that has a body: the framework's seed aspirations, and every goal
    while the body is down (the park). A WAITING ASPIRE IS NO LONGER A GOAL-LEVEL BLOCK (g-391-352): the hold was
    Mind-wide until the owner's read of run 1 showed the Mind filling each wait with paid research while its mind goals
    went unoffered. The one-slot rule is enforced where the second aspire is created (the engine keeps one aspire and a
    newer one replaces it), not in the selector; `self.hold` stays populated because act and status render the HOLD
    tail from it, and nothing here may re-wire it into the predicate."""

    def __init__(self, aspirations, root=None, now=None, agent_dir=None):
        self.seeds = framework_seed_keys(root)
        self.now = now or _now()
        # advisory only: act/status render the HOLD tail from this. NOT a goal-level veto ().
        self.hold = send_hold(_live_goals(aspirations, self.seeds), self.now)
        self.parked = saved_park(agent_dir, self.now)

    def skip_aspiration(self, asp):
        # A seed the body Mind KEEPS (KEPT_SEED_KEYS, ) is offered, not left out.
        return is_framework_seed(asp, self.seeds) and not is_kept_seed(asp)

    def skip_goal(self, goal):
        if self.parked is not None:
            return True
        return False

    def block_reason(self):
        return "body_down" if self.parked is not None else ""

    def block_detail(self):
        if self.parked is not None:
            return "The body has been down since %s; no goal is offered until it is back (body_manners.py)" % _iso(self.parked)
        return ""


def candidate_filter(aspirations, root=None, now=None, agent_dir=None):
    """The selector's filter, or None. None for a Mind without a body (inert) and on any fault (fail-open)."""
    try:
        if not body_present(root):
            return None
        return CandidateFilter(aspirations, root, now, agent_dir)
    except Exception:  # noqa: BLE001 - the selector must never stop on a manner
        return None


# --- the keep clock (character-loop.py: _run_started, _learn_state, _did_something, _ask_to_keep) -----------------

def _run_started(agent_dir):
    """When this run began: /start writes agent-state as it begins one, and nothing writes it again before the end."""
    try:
        return datetime.fromtimestamp(int(_session_file(agent_dir, "agent-state").stat().st_mtime))
    except (OSError, ValueError, OverflowError):
        return None


def _learn_state(agent_dir, run):
    """The keep step's state for the run that began at run. Another run's file keeps its offered_at and reaction_seen,
    so a mid-run rewrite of agent-state neither restarts the ten minutes nor repeats a reaction's offer."""
    fresh = {"run": _iso(run)}
    state = _json_file(_session_file(agent_dir, LEARN_STATE))
    if state.get("run") == fresh["run"]:
        return state
    if not isinstance(state.get("run"), str):
        return fresh
    carried = {"run": fresh["run"]}
    for key in ("offered_at", "reaction_seen"):
        if state.get(key) is not None:
            carried[key] = state[key]
    return carried


def _tail(path, size):
    """The records in the newest size bytes of a JSONL file, oldest first; none when it is missing."""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, fh.seek(0, 2) - size))
            lines = fh.read().split(b"\n")
    except OSError:
        return []
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _did_something(agent_dir, since):
    """True when the newest end of the execution diary holds a line from since on that shows the Mind recording or
    doing something: any line but the small loop's own error, recall and kept lines and a perception it ignored."""
    for entry in _tail(_session_file(agent_dir, "execution-diary.jsonl"), DIARY_TAIL_BYTES):
        at, text = _when(entry.get("timestamp")), str(entry.get("content") or "")
        if at is None or at < since or text.startswith(DIARY_NOT_ACTIVITY):
            continue
        if not IGNORED_PERCEPTION_RE.search(text):
            return True
    return False


def keep_due(agent_dir, now):
    """{"since": iso} when a line to keep is due, else None. Due LEARN_FIRST_MINUTES into the run, then LEARN_EVERY_MINUTES
    after the last ask, when the Mind did something since (the run's start counts as the last ask until one is made)."""
    run = _run_started(agent_dir)
    if run is None:
        return None
    last = _when(_learn_state(agent_dir, run).get("offered_at"))
    first = run + timedelta(minutes=LEARN_FIRST_MINUTES)
    due = first if last is None else max(last + timedelta(minutes=LEARN_EVERY_MINUTES), first)
    since = run if last is None else last
    if now < due or not _did_something(agent_dir, since):
        return None
    #  item 3: an ask stamped AFTER its moment was made but never PRINTED (the stamp precedes the printing;
    # the ask's own act call ended without printing it). It stays due until a later act makes it, so the entry
    # battery's row re-arms every iteration instead of the ask vanishing between the stamp and the print.
    if _ask_made_since(agent_dir, due):
        return None
    return {"since": _iso(since)}


def stamp_keep(agent_dir, now, offered_at=None):
    """Stamp the ask before it is handed out, as the small loop does: an ask that did not stamp is not made. offered_at
    is the clock's own due moment (keep_due's `since`; a datetime or its ISO string): an ask stamped AFTER its moment
    is one the clock may re-offer (g-306-816 item 3)."""
    run = _run_started(agent_dir)
    if run is None:
        return False
    if isinstance(offered_at, str):
        offered_at = _when(offered_at)
    return _write_json(_session_file(agent_dir, LEARN_STATE),
                       {**_learn_state(agent_dir, run), "offered_at": _iso(offered_at or now)})


# --- the first aspire -------------------------------------------------------------------------------------------

def _own_key(root):
    """The key of the character this body is, or "": one character's instance folder is named <account>+<its key>, and the
    folder of an instance that speaks for a whole environment has no + in its name."""
    return Path(root).resolve().parent.name.partition("+")[2]


def _keeps_aspires(root):
    """True when this body's tool keeps the record _aspire_mark reads, so that no record means no aspire was taken."""
    try:
        text = (Path(root) / BODY_VERB).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(_own_key(root)) and Path(ASPIRE_SENT).name in text


def _aspire_mark(root, run):
    """(taken, by): did the body take an aspire the Mind itself sent since `run` began, and which body process marked it. A
    mark counts when it is the kept aspire's own, that aspire was kept in this run, and the mark came with the Mind's call:
    the body sending a kept aspire again is not the Mind aspiring. taken is None when the record cannot say."""
    kept, sent = Path(root) / ASPIRE_KEPT, Path(root) / ASPIRE_SENT
    try:
        body, kept_at = kept.read_bytes(), kept.stat().st_mtime
        mark, sent_at = sent.read_text(encoding="utf-8").strip(), sent.stat().st_mtime
    except FileNotFoundError:
        return (False if _keeps_aspires(root) else None), None
    except (OSError, ValueError):
        return None, None
    digest, _, by = mark.partition(":")
    taken = (kept_at >= run.timestamp() and digest == hashlib.sha256(body).hexdigest()[:16]
             and abs(sent_at - kept_at) <= ASPIRE_OWN_SEND_S)
    return taken, by or None


def _first_state(agent_dir, run):
    """What is stored of this run's first aspire. A file from before the asks were counted () holds one ask."""
    state = _json_file(_session_file(agent_dir, MANNERS_STATE))
    if state.get("first_run") != _iso(run):
        return {"first_run": _iso(run), "first_asks": 0}
    asks = state.get("first_asks")
    return {**state, "first_asks": asks if isinstance(asks, int) else 1}


def first_aspire(agent_dir, root=None, now=None):
    """{"due", "taken", "asks", "by"}: is this run's first aspire still to be asked for. taken is what the body's record says
    (True, False, or None when it cannot say, and then one ask is all, as before that record was read). While it is False the
    next read asks again at once, then every FIRST_EVERY_S, FIRST_ASKS times in all. `by` is a body process to remember with
    stamp_taken: what it took stays taken when the Mind clears it, and a body that restarts since is owed a new aspire.
    A body that speaks for a whole environment is owed none: it keeps no body log, so the goal its aspire was recorded for
    waited 30 minutes for a proof that cannot come (g-386-08)."""
    run, root = _run_started(agent_dir), root if root is not None else project_root()
    if run is None or not _own_key(root):
        return {"due": False, "taken": None, "asks": 0, "by": None}
    now, state = now or _now(), _first_state(agent_dir, run)
    taken, by = _aspire_mark(root, run)
    known, asks, last = state.get("first_taken"), state["first_asks"], _when(state.get("first_at"))
    new = by if taken and by != known else None
    if known is not None and by in (None, known):
        taken = True
    spaced = asks == 1 or last is None or now >= last + timedelta(seconds=FIRST_EVERY_S)
    due = not taken and (asks == 0 or (taken is False and asks < FIRST_ASKS and spaced))
    return {"due": due, "taken": taken, "asks": asks, "by": new}


def stamp_first(agent_dir, now):
    """Count an ask before it is handed out: an ask that did not stamp is not made."""
    run = _run_started(agent_dir)
    if run is None:
        return False
    state = _first_state(agent_dir, run)
    return _write_json(_session_file(agent_dir, MANNERS_STATE),
                       {**state, "first_at": _iso(now), "first_asks": state["first_asks"] + 1})


def stamp_taken(agent_dir, by):
    """Remember that this body process took the run's first aspire; the asks start again for the next one."""
    run = _run_started(agent_dir)
    return run is not None and _write_json(_session_file(agent_dir, MANNERS_STATE),
                                           {**_first_state(agent_dir, run), "first_taken": by, "first_asks": 0})


def _shell_word(text):
    """text as one word of a command the Mind copies: in double quotes when it holds an apostrophe and nothing they expand."""
    return f'"{text}"' if "'" in text and not re.search(r'["$`\\!]', text) else shlex.quote(text)


def _kept_again(root, phrase):
    """The command that sends the aspire the body keeps again, when that aspire is the one for `phrase`, else None."""
    kept = _json_file(Path(root) / ASPIRE_KEPT)
    target, goal, end = kept.get("target"), kept.get("goal"), kept.get("end")
    if not (isinstance(target, str) and target and isinstance(goal, str) and " ".join(goal.split()) == phrase):
        return None
    words = [target, phrase]
    for field, value in (end if isinstance(end, dict) else {}).items():
        words += ["--end", f"{field}={str(value).lower() if isinstance(value, bool) else value}"]
    return "bash ../bin/body.sh aspire " + " ".join(_shell_word(w) for w in words)


def _keys_listed(root, run=None):
    """"key (name), key (name)": what the Mind can aspire at now, from its body's own units list, its own character last. None
    when the list names nothing with a key or was not read. A name is the world's text, so it is cleaned and cut."""
    if not body_present(root):
        return None
    try:
        code, text = run(root, ["units"]) if run else _run_body(root, ["units"], UNITS_TIMEOUT_S)
    except (OSError, ValueError):
        return None
    names = {}
    for line in text.splitlines() if code == 0 else []:
        cells = [c.strip() for c in line.split(" | ")]        # unit key | type | name (which may hold a " | ") | key
        if len(cells) >= 4 and UNIT_KEY_RE.fullmatch(cells[-1]):
            names.setdefault(cells[-1], re.sub(r"[^A-Za-z0-9_.:+/ -]", "?", " ".join(cells[2:-1]))[:UNIT_NAME_CHARS])
    own = _own_key(root)
    keys = sorted(names, key=lambda k: k == own)
    said = ", ".join(f"{k} ({names[k]})" if names[k] else k for k in keys[:UNITS_MAX])
    return (said + (f", and {len(keys) - UNITS_MAX} more" if len(keys) > UNITS_MAX else "")) or None


def aspire_ask(root, phrase=None, run=None):
    """(command, keys): how the Mind sends its aspire, for a goal phrase it already recorded or for one it still has to choose.
    keys is "" when the command is whole (the body still keeps that aspire), else what _keys_listed says goes in its place.
    `run` answers the body verb's calls."""
    again = _kept_again(root, phrase) if phrase else None
    if again:
        return again, ""
    return ('bash ../bin/body.sh aspire "<key>" ' + (_shell_word(phrase) if phrase else '"<the goal phrase>"'),
            _keys_listed(root, run))


def _profile(agent_dir):
    path = Path(agent_dir) / "profile.yaml"
    try:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - a profile that does not read is a profile that names nothing
        return {}
    return data if isinstance(data, dict) else {}


def first_text(agent_dir, ask=None, again=None, repeat=False):
    """The FIRST lines. `ask` is what aspire_ask answered, `again` the goal whose recorded aspire the body never took, and
    `repeat` says this run was asked before."""
    profile = _profile(agent_dir)
    skill = profile.get("body_skill")
    command, keys = ask or (None, None)
    lines = [
        "FIRST (this run): send ONE aspire before any listed goal's skill, as your body skill says"
        + (f" ({skill}, your profile's body_skill)." if skill else " (your profile names no body skill: read the body skills)."),
    ]
    if again:
        lines.append(f"  Your body counts no aspire from you yet, so send the one for {again} once more: it is not a second one.")
    elif repeat:
        lines.append("  Your body counts no aspire from you yet: the last one was refused, never sent, or lost when your body restarted.")
    if keys != "":
        lines.append("  The aspire's target is a key from your body's own units list, never a queue name (world or agent).")
    if keys:
        lines.append(f"  Keys it lists now: {keys}.")
    if keys is not None:
        lines.append(f"  Send it like this: {command}")
    if again:
        lines.append(f"  Record nothing: {again} already waits for its proof.")
    else:
        lines += [
            "  Then record the goal it served, with the goal phrase your aspire sent:",
            "    bash core/scripts/character-record.sh --source <its source> <goal-id> sent \"<the goal phrase>\"",
        ]
    kinds = profile.get("urgent_kinds")
    if isinstance(kinds, list) and kinds:
        lines.append("  URGENT (answer before any goal): " + ", ".join(str(k) for k in kinds) + " (from your profile).")
    return "\n".join(lines)


def hold_text(hold, agent, now, run=None):
    # : the hold is a one-slot rule at send time, not a Mind lock. The selector still offers the Mind's
    # other goals (that is the fix), so the HOLD text tells the Mind to run them and to send no SECOND aspire.
    # : a wait sent before this run began (`run`) does not hold the run's first aspire, and says so. "Send no
    # second" printed under FIRST told the Mind both to send an aspire and not to.
    # The proof command puts --body-entry BEFORE the goal id, as character-record.sh's usage line does: the parser
    # takes goal_id, --body-entry, outcome, note, so a flag after done strands the note (run 2 of , rb-103323).
    until = _when(hold["until"])
    sent = _when(hold.get("sent"))
    waits = f"HOLD: an aspire for {hold['goal']} waits for the body log's proof until {hold['until']}."
    if run is not None and sent is not None and sent < run:
        head = [
            f"{waits} It is from before this run",
            "  and does not hold this run's first aspire: send that one if you have not. Send no other after it while an aspire waits:",
            "  the engine keeps ONE and a newer one replaces it, which would leave a goal with no proof to check.",
        ]
    else:
        head = [
            f"{waits} Do not send a second",
            "  aspire: the engine keeps ONE and a newer one replaces it, which would leave that goal with no proof to check.",
        ]
    return "\n".join(head + [
        #  item a: the urgent-survival exception the small loop's _held_for_send already enforces
        # (character-loop.py): an URGENT goal tagged survival goes ahead of the wait. Its aspire may replace
        # the held one, which costs the held goal its proof check — stated, so the text matches the code.
        "  One exception: an URGENT goal tagged survival goes ahead of this wait (its aspire may replace the",
        "  held one, costing that goal its proof check). Every other goal runs below; send no second aspire for it.",
        "  Your other goals are offered — run them; the mind closes goals in the background while the body works. If the",
        "  body log already proves this aspire, read it (bash core/scripts/body-log-read.sh) and record:",
        "    bash core/scripts/character-record.sh --source <its source> --body-entry <logId>:<seq> " + str(hold["goal"]) + " done \"<note>\"",
        "  If the window ends with no proof the send lapses on its own; there is no need to sleep for it.",
    ])


# --- the keep ask ---------------------------------------------------------------------------------------------

def _ask_made_since(agent_dir, since):
    """True when a keep ask was stamped at or after `since` and the run it belongs to is this run. The small loop's
    file carries the LAST ask (possibly a previous run's); an ask stamped after the clock's due moment is one the
    clock may re-offer (g-306-816 item 3)."""
    run = _run_started(agent_dir)
    if run is None:
        return False
    state = _json_file(_session_file(agent_dir, LEARN_STATE))
    at = _when(state.get("offered_at"))
    return at is not None and at >= since and state.get("run") == _iso(run)


def keep_text(keep, character=True):
    #  outcome 3: the ask accepts the framework writers (the vessel's bootstrap gives every Mind
    # bin/note-lesson.sh and bin/note-guardrail.sh, which file through core/scripts/reasoning-bank-add.sh and
    # guardrails-add.sh) and asks for the body-log entry the line came from — the one small-loop idea worth
    # folding in. character-record.sh --learn stays: it keeps the line in the Mind's own bank with the citation
    # checked, so a Mind that prefers it is not made to switch.
    # : a body that speaks for a whole environment keeps no body log, so nothing there can be cited. Given the
    # long form, two such Minds went to the log or to the small loop's writer first, both failed, and neither kept a line.
    # That body gets the one writer that works there, as a call of its own. Its two texts stand in quoted here-documents:
    # inside plain double quotes the shell runs a backtick or $( ) of the lesson and turns $250 into 50.
    if not character:
        return "\n".join([
            f"KEEP: since {keep['since']} you did something. If it taught you one thing worth keeping, save ONE lesson now, in",
            "  your own words, with this command as a call of its own, every line of it at the left edge:",
            "bash bin/note-lesson.sh <topic-slug> \"$(cat <<'NOTE_END'",
            "<the lesson, in one sentence>",
            "NOTE_END",
            ")\" \"$(cat <<'NOTE_END'",
            "<when it applies>",
            "NOTE_END",
            ")\"",
            "  If nothing was worth keeping, keep nothing and go on.",
        ])
    return "\n".join([
        f"KEEP: since {keep['since']} you did something. If it taught you one thing worth keeping, keep ONE line in your",
        f"  own words (at most {LEARN_MAX_CHARS} characters). Say what the body-log entry it came from was (the",
        "  logId:seq you read or wrote for the act): the citation is what makes the line checkable.",
        "  Keep it whichever writer you use:",
        "    bash core/scripts/character-record.sh --learn --body-entry <logId>:<seq> \"<line>\"   (checked citation)",
        "    bash core/scripts/character-record.sh --learn --not-an-act \"<line>\"                  (nothing to cite)",
        "    bin/note-lesson.sh / bin/note-guardrail.sh  (the vessel's own writers: they file through",
        "      core/scripts/reasoning-bank-add.sh and guardrails-add.sh; name the body-log entry in the line)",
        "  A member's reaction to the act goes beside the entry as --reaction <envelope-id> (the id on its perception",
        "  frame: cite the id, never the words). If nothing was worth keeping, keep nothing and go on.",
    ])


def park_text(park, agent):
    from _sleep_directive import sleep_directive
    return "\n".join([
        f"PARK: your body has been down since {park['since']}. While it is down nothing is offered, no goal and no line to keep.",
        "  A perception ends the wait early (a respawn's `life`, a line from a member); this check runs again after each wait.",
        sleep_directive(WAIT_MAX_S, agent, "QUIESCENCE_SLEEP=1").rstrip("\n"),
    ])


# --- hygiene ---------------------------------------------------------------------------------------------------

def _run_cmd(root, step):
    """(rc, output) of one canonical wrapper call: step is (script name, args...), run from the workspace root."""
    from _runtime_bash import bash_cmd
    try:
        proc = subprocess.run(bash_cmd(Path(root) / "core" / "scripts" / step[0], *step[1:]), capture_output=True,
                              text=True, timeout=HYGIENE_TIMEOUT_S, cwd=str(root))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def hygiene(agent_dir, root=None, run=None):
    """Retire the framework seed aspirations that sit, unrun, in the AGENT queue. Retire refuses an aspiration with a
    live recurring goal, so each recurring goal is first noted, made one-shot and expired (the order guard-1031 gives:
    the note first), then the aspiration is retired through the canonical wrapper, which archives it. The world queue
    may be shared, so it is never touched here: the selector's filter keeps its seeds out. Stops at the first step that
    fails and says which. Returns {"retired": [ids], "kept": [ids that have a history], "failed": None | {...}}."""
    root = Path(root) if root is not None else project_root()
    run = run or _run_cmd
    keys = framework_seed_keys(root)
    result = {"retired": [], "kept": [], "failed": None}
    for asp in _read_queue(Path(agent_dir) / "aspirations.jsonl"):
        # A seed the body Mind KEEPS (KEPT_SEED_KEYS, ) is never retired: its learning goals are the
        # queue's purpose. Only a framework seed the loop leaves OUT is retired here.
        if not (_is_active(asp) and is_framework_seed(asp, keys) and not is_kept_seed(asp)):
            continue
        asp_id = str(asp.get("id"))
        if not _pristine(asp):
            result["kept"].append(asp_id)
            continue
        steps = []
        for goal in asp.get("goals") or []:
            if goal.get("recurring"):
                gid = str(goal.get("id"))
                update = ("aspirations-update-goal.sh", "--source", "agent", gid)
                steps += [update + ("outcome_note", SEED_RETIRE_NOTE), update + ("recurring", "false"),
                          update + ("status", "expired")]
        steps.append(("aspirations-retire.sh", asp_id, "--source", "agent"))
        for step in steps:
            code, out = run(root, step)
            if code != 0:
                result["failed"] = {"step": " ".join(step[:5]), "rc": code, "detail": " ".join(out.split())[-300:]}
                return result
        result["retired"].append(asp_id)
    return result


# --- status, act, the entry battery's row ----------------------------------------------------------------------

def status(agent_dir, root=None, world_dir=None, now=None, peek=True, run=None):
    """What is due for this Mind. {"body": False, ...} (nothing due) for a Mind without a body. A peek writes nothing;
    act reads with peek=False, so it saves the park's verdict for the selector. `run` answers the body verb's calls."""
    root = Path(root) if root is not None else project_root()
    now = now or _now()
    st = {"body": False, "seeds": [], "seeds_with_history": [], "world_seeds": [], "park": None, "park_over": False,
          "first_due": False, "hold": None, "keep": None, "due": []}
    if not body_present(root):
        return st
    st["body"] = True
    keys = framework_seed_keys(root)
    agent_asps = _read_queue(Path(agent_dir) / "aspirations.jsonl")
    world_asps = _read_queue(Path(world_dir) / "aspirations.jsonl") if world_dir else []
    for asp in agent_asps:
        # A seed the body Mind KEEPS (KEPT_SEED_KEYS, ) is the queue's purpose: reported as none of
        # anything — not a retirement candidate, not a seed left out.
        if _is_active(asp) and is_framework_seed(asp, keys) and not is_kept_seed(asp):
            st["seeds" if _pristine(asp) else "seeds_with_history"].append(str(asp.get("id")))
    st["world_seeds"] = [str(a.get("id")) for a in world_asps
                         if _is_active(a) and is_framework_seed(a, keys) and not is_kept_seed(a)]
    was_parked = saved_park(agent_dir, now)
    state, since = park_read(agent_dir, root, now, peek, run)
    down = park_decision(state, since, now)
    if down is not None:
        st["park"] = {"since": _iso(down)}
    st["park_over"] = state == "up" and was_parked is not None
    flights = sends_in_flight(_live_goals(agent_asps + world_asps, keys), now)
    if flights:
        goal, send = max(flights, key=lambda f: _proof_window_end(f[1]))
        st["hold"] = {"goal": goal.get("id"), "until": _iso(_proof_window_end(send)), "sent": _iso(send[1])}
    first = first_aspire(agent_dir, root, now)
    st["first_due"] = first["due"] and not st["park"] and (not st["hold"] or first["taken"] is False)
    st["keep"] = None if st["park"] else keep_due(agent_dir, now)
    st["due"] = [name for name, on in (("seeds", st["seeds"]), ("park", st["park"]), ("park_over", st["park_over"]),
                                       ("first", st["first_due"]), ("hold", st["hold"] and not st["park"]),
                                       ("keep", st["keep"])) if on]
    return st


def entry_payload(agent_dir, root=None, world_dir=None, now=None, run=None):
    """The entry battery's payload: status when something is due, else None (also None without a body)."""
    if world_dir is None:
        from _paths import WORLD_DIR
        world_dir = WORLD_DIR
    st = status(agent_dir, root, world_dir, now, run=run)
    return st if st["due"] else None


def act(agent_dir, root=None, world_dir=None, now=None, run=None, out=print, body_run=None):
    """Do and print what is due. Returns 0, or 1 when a retire failed (the selector's filter keeps the seeds out anyway).
    `run` answers hygiene's wrapper calls, `body_run` the body verb's."""
    root = Path(root) if root is not None else project_root()
    now = now or _now()
    if not body_present(root):
        out("body-manners: no body here (the vessel's verb is absent): nothing is due and nothing was changed.")
        return 0
    st = status(agent_dir, root, world_dir, now, peek=False, run=body_run)
    said, rc = False, 0
    if st["seeds"]:
        result = hygiene(agent_dir, root, run)
        said = True
        if result["retired"]:
            out("body-manners SEEDS: retired " + ", ".join(result["retired"]) + " from the agent queue (framework "
                "maintenance seeds, kept out of a Mind that has a body).")
        if result["failed"]:
            rc = 1
            out(f"body-manners SEEDS: stopped at {result['failed']['step']} (rc {result['failed']['rc']}: "
                f"{result['failed']['detail']}). The selector leaves these seeds out until a re-run retires them.")
    if st["park"]:
        out(park_text(st["park"], Path(agent_dir).name))
        return rc
    if st["park_over"]:
        out("body-manners PARK over: your body is back (its log shows it up). Goals are offered again.")
        said = True
    first = first_aspire(agent_dir, root, now)
    if first["by"]:
        stamp_taken(agent_dir, first["by"])
    if first["due"]:
        #  item 1: a hold left by an EARLIER run's send is not this run's first aspire. Only the run's own
        # send counts as its first: stamp FIRST on a hold only while that send was sent inside this run; a hold that
        # predates the run PRINTS the first line instead, so the run sends one even mid-hold. Cost (weighed): the
        # newer aspire replaces the kept one and the older goal loses its proof check — the engine keeps ONE slot.
        # : that is the rule for a body whose record cannot say (taken None). Where the record says no aspire
        # was taken, a recorded send proves nothing: the Mind sends that same goal's aspire, which costs no proof check.
        hold, started = st["hold"], _run_started(agent_dir)
        send = _flight_at(agent_dir, hold["goal"], now) if hold else None
        again = hold["goal"] if send and first["taken"] is False else None
        if first["taken"] is None and send and started is not None and send[1] >= started:
            stamp_first(agent_dir, now)  # this run's own send is its first: sent
        else:
            ask = aspire_ask(root, send[0] if again else None, body_run)
            if first["asks"] and ask[1] is None:
                out("body-manners FIRST: your body counts no aspire from you yet, and its units list names nothing you can "
                    "aspire at now (bash ../bin/body.sh units). You are asked again when it does.")
                said = True
            elif stamp_first(agent_dir, now):
                out(first_text(agent_dir, ask, again, bool(first["asks"])))
                said = True
    if st["hold"]:
        agent = Path(agent_dir).name
        out(hold_text(st["hold"], agent, now, _run_started(agent_dir)))
        said = True
    if st["keep"] and stamp_keep(agent_dir, now, offered_at=st["keep"]["since"]):
        out(keep_text(st["keep"], character=bool(_own_key(root))))
        # : the ask has been PRINTED, so advance the clock to the print moment: the next
        # ask comes LEARN_EVERY_MINUTES after it. The pre-print stamp above lands at the clock's own
        # moment (`since`), which is what keeps an ask stamped but never printed due ( item
        # 3: its stamp is before the next due moment, so nothing suppresses the re-offer); this second
        # stamp is what keeps a printed ask from being offered again on every read — with the clock
        # stuck at `since`, every act from run+20 minutes on re-offered the same ask.
        stamp_keep(agent_dir, now)
        said = True
    if not said:
        out("body-manners: nothing is due.")
    return rc


def main(argv=None):
    parser = argparse.ArgumentParser(prog="body_manners.py", description="The one loop's manners for a Mind with a body.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("present", help="exit 0 when a body is here, 1 when not")
    st = sub.add_parser("status", help="what is due, read only")
    st.add_argument("--json", action="store_true")
    sub.add_parser("act", help="do and print what is due")
    args = parser.parse_args(argv)
    if args.cmd == "present":
        return 0 if body_present() else 1
    from _paths import AGENT_DIR, WORLD_DIR
    if not AGENT_DIR:
        print("body-manners: no agent is bound (MIND_AGENT is not set)", file=sys.stderr)
        return 1
    if args.cmd == "act":
        return act(AGENT_DIR, project_root(), WORLD_DIR)
    report = status(AGENT_DIR, project_root(), WORLD_DIR)
    if args.json:
        print(json.dumps(report))
    elif not report["body"]:
        print("body-manners: no body here (the vessel's verb is absent): nothing is due.")
    else:
        print("body-manners: due: " + (", ".join(report["due"]) or "nothing") + " " + json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
