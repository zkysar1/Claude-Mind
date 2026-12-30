"""test_body_manners.py -- : the manners the one loop takes on for a Mind that has a body.

body_manners.py carries the small loop's rules (character-loop.py, deleted at g-391-339) into the
one loop. Every manner is inert for a Mind without the vessel's body verb (<workspace>/../bin/body.sh). This file is the
goal's three verification outcomes, in order:

  1. A game Mind on the one loop shows each kept manner: the framework seeds stay out (init skip, hygiene retire, the
     selector's aspiration filter), the send hold works in BOTH selector directions (guard-1698), and the entry
     battery's row hands the Mind the first aspire, the hold wait and the keep ask.
  2. A Mind without a body behaves exactly as before: the control. Each entry point answers "nothing", writes no state
     file, and the selector returns what it returned before.
  3. No maintenance goal sits in a game Mind's queue: replayed through the guarded step of each init script, then
     through hygiene (a fake runner stands in for the daemon-bound wrappers).

PARITY. The send hold and the keep clock are copies BY VALUE of the small loop's rules until g-391-339 deletes it. The
parity tests run both copies on the same inputs and fail the day one drifts.

Harness: no daemon, no network. Selector tests are in-process, as test_goal_selector_candidate_tier_visibility.py is.
init-world.sh and init-agent.sh are not run whole (they can start a daemon, which the init tests avoid, see
test_init_backfill.py): their guarded seeding step is replayed from the script's own text on a tmp root.
"""

from __future__ import annotations

import collections
import hashlib
import importlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from _bash_helpers import BASH  # noqa: E402 (guard-580: never a bare "bash" argv[0])
from _body_log import BodyLog  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import body_manners as bm  # noqa: E402


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cl = _load("character_loop_for_parity", "character-loop.py")
oeb = _load("orchestrator_entry_battery_for_manners", "orchestrator-entry-battery.py")

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

NOW = datetime(2026, 12, 19, 12, 0, 0)


# --- builders ---------------------------------------------------------------------------------------------------

def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def goal(gid, status="pending", **fields):
    record = {"id": gid, "title": "goal %s" % gid, "status": status, "participants": ["agent"],
              "category": "test", "priority": "MEDIUM"}
    record.update(fields)
    return record


def asp(asp_id, goals, title=None, **fields):
    record = {"id": asp_id, "title": title or "aspiration %s" % asp_id, "status": "active", "goals": goals}
    record.update(fields)
    return record


def send(minutes_ago, now=NOW, **fields):
    """The body_aspire a Mind records when it sends an aspire minutes_ago before now."""
    return {"phrase": "go and water the garden", "sent_at": iso(now - timedelta(minutes=minutes_ago)), **fields}


def write_queue(path, records):
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _lay_out(base):
    """A workspace laid out as a vessel lays it: <base>/mind is the root and <base>/bin is where the body verb sits."""
    root = base / "mind"
    config = root / "core" / "config"
    config.mkdir(parents=True)
    for name in bm.FRAMEWORK_SEED_FILES:
        shutil.copy(PROJECT / "core" / "config" / name, config / name)
    agent = root / "agents" / "zed"
    (agent / "session").mkdir(parents=True)
    world = root / "world"
    world.mkdir()
    write_queue(agent / "aspirations.jsonl", [])
    write_queue(world / "aspirations.jsonl", [])
    return types.SimpleNamespace(base=base, root=root, core=root / "core", agent=agent, world=world,
                                 session=agent / "session")


@pytest.fixture()
def vessel(tmp_path):
    """One character's instance, <account>+<its key>. The verb is ABSENT until a test calls give_body: the control is the
    default."""
    return _lay_out(tmp_path / "acct+zed-1")


@pytest.fixture()
def commons(tmp_path):
    """The instance that speaks for a whole environment: its folder's name has no + in it. It has a body from the start."""
    place = _lay_out(tmp_path / "acct")
    give_body(place)
    return place


def give_body(vessel):
    (vessel.base / "bin").mkdir(exist_ok=True)
    (vessel.base / "bin" / "body.sh").write_text("#!/bin/sh\n", encoding="utf-8")


def start_run(vessel, minutes_ago, now=NOW):
    """/start writes agent-state as a run begins: its mtime is the run's start."""
    path = vessel.session / "agent-state"
    path.write_text("RUNNING", encoding="utf-8")
    stamp = (now - timedelta(minutes=minutes_ago)).timestamp()
    os.utime(path, (stamp, stamp))


def write_diary(vessel, entries, filler=0):
    """entries: (minutes before NOW, content). filler: this many newer lines of the small loop's own error, which are
    no act, written after them so a long diary pushes the entries out of the tail the clock reads."""
    rows = [{"timestamp": iso(NOW - timedelta(minutes=m)), "content": text} for m, text in entries]
    rows += [{"timestamp": iso(NOW - timedelta(minutes=1)), "content": "character-loop error: " + "x" * 80}] * filler
    (vessel.session / "execution-diary.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def seed_agent_queue(vessel):
    shutil.copy(PROJECT / "core" / "config" / "agent-aspirations-initial.jsonl", vessel.agent / "aspirations.jsonl")


def shipped_seed_asps():
    asps = []
    for name in bm.FRAMEWORK_SEED_FILES:
        text = (PROJECT / "core" / "config" / name).read_text(encoding="utf-8")
        asps.extend(json.loads(line) for line in text.splitlines() if line.strip())
    assert asps, "the seed files held no aspiration"
    return asps


class FakeRunner:
    """Stands in for the daemon-bound wrappers hygiene() calls: records each step, and a retire takes its aspiration
    out of the agent queue as the daemon's archive does. fail_at (1-based) makes that step answer rc 1."""

    def __init__(self, vessel, fail_at=None):
        self.vessel, self.fail_at, self.steps = vessel, fail_at, []

    def __call__(self, root, step):
        self.steps.append(step)
        if self.fail_at is not None and len(self.steps) == self.fail_at:
            return 1, "refused: nothing was changed"
        if step[0] == "aspirations-retire.sh":
            queue = bm._read_queue(self.vessel.agent / "aspirations.jsonl")
            write_queue(self.vessel.agent / "aspirations.jsonl", [a for a in queue if str(a.get("id")) != step[1]])
        return 0, ""


# --- the one predicate ------------------------------------------------------------------------------------------

def test_a_body_is_the_verb_file_beside_the_workspace(vessel, tmp_path):
    assert bm.body_present(vessel.root) is False
    other = tmp_path / "other"
    (other / "mind").mkdir(parents=True)
    (other / "bin" / "body.sh").mkdir(parents=True)  # a directory of that name is no verb
    assert bm.body_present(other / "mind") is False
    give_body(vessel)
    assert bm.body_present(vessel.root) is True


def test_the_workspace_root_is_the_one_the_module_sits_in():
    assert bm.project_root() == PROJECT
    assert bm.BODY_VERB == cl.BODY_VERB == "../bin/body.sh"


def test_present_cli_reads_the_root_the_script_sits_in(tmp_path):
    """What init-agent.sh and init-world.sh ask: exit 0 with a body, 1 without."""
    for body in (False, True):
        base = tmp_path / ("with-body" if body else "no-body")
        scripts = base / "mind" / "core" / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy(CORE_SCRIPTS / "body_manners.py", scripts / "body_manners.py")
        if body:
            (base / "bin").mkdir()
            (base / "bin" / "body.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        proc = subprocess.run([sys.executable, str(scripts / "body_manners.py"), "present"],
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == (0 if body else 1), proc.stderr


def test_the_wrapper_runs_the_module():
    wrapper = CORE_SCRIPTS / "body-manners.sh"
    assert os.access(wrapper, os.X_OK), "body-manners.sh is not executable"
    env = dict(os.environ, STORAGE_BACKEND="local")
    proc = subprocess.run([BASH, str(wrapper), "--help"], capture_output=True, text=True, timeout=120, env=env)
    assert proc.returncode == 0, proc.stderr
    assert "present" in proc.stdout and "status" in proc.stdout and "act" in proc.stdout


# --- parity with the small loop (character-loop.py) -------------------------------------------------------------

@pytest.mark.parametrize("name", ["FRAMEWORK_SEED_FILES", "BODY_VERB", "OPEN_STATUSES", "PENDING_PROOF_MINUTES",
                                  "PROOF_SKEW_S", "SURVIVAL_TAG", "URGENT_PRIORITY", "LEARN_FIRST_MINUTES",
                                  "LEARN_EVERY_MINUTES", "LEARN_STATE", "LEARN_MAX_CHARS", "DIARY_TAIL_BYTES"])
def test_constant_is_the_small_loops(name):
    assert getattr(bm, name) == getattr(cl, name), name


def test_diary_lines_that_are_no_act_are_the_small_loops():
    small = (cl.ERROR_DIARY_PREFIX, cl.RECALL_DIARY_PREFIX, cl.POINT_DIARY_PREFIX, cl.LEARN_DIARY_PREFIX,
             cl.PROMOTE_DIARY_PREFIX)
    assert sorted(bm.DIARY_NOT_ACTIVITY) == sorted(small)
    assert bm.IGNORED_PERCEPTION_RE.pattern == cl.IGNORED_PERCEPTION_RE.pattern
    assert bm.IGNORED_PERCEPTION_RE.flags == cl.IGNORED_PERCEPTION_RE.flags


def test_the_seed_keys_are_every_shipped_seed_aspiration():
    asps = shipped_seed_asps()
    keys = bm.framework_seed_keys(PROJECT)
    assert keys == {(str(a["id"]), str(a["title"])) for a in asps}
    assert len(keys) == len(asps), "two seed aspirations share an id and a title"


def test_a_seed_is_matched_by_id_and_title_as_the_small_loop_does():
    keys = bm.framework_seed_keys(PROJECT)
    for seed in shipped_seed_asps():
        assert bm._seed_key(seed) == cl._seed_key(seed)
        assert bm.is_framework_seed(seed, keys)
    own = {"id": "asp-001", "title": "Tend the village", "status": "active", "goals": []}
    assert not bm.is_framework_seed(own, keys)  # the vessel's own aspiration takes asp-001 from an empty queue
    assert not bm.is_framework_seed("asp-001", keys)


def _scenarios():
    now = NOW
    return {
        "fresh send": goal("g-1", body_aspire=send(5)),
        "send inside the window": goal("g-2", body_aspire=send(29)),
        "send at the window's end": goal("g-3", body_aspire=send(30)),
        "send past the window": goal("g-4", body_aspire=send(45)),
        "sent_at ahead beyond the skew": goal("g-5", body_aspire={"phrase": "x", "sent_at": iso(now + timedelta(minutes=5))}),
        "sent_at ahead inside the skew": goal("g-6", body_aspire={"phrase": "x", "sent_at": iso(now + timedelta(seconds=30))}),
        "lapsed send": goal("g-7", body_aspire=send(5, lapsed_at=iso(now))),
        "completed one-shot": goal("g-8", status="completed", body_aspire=send(5)),
        "in-progress one-shot": goal("g-9", status="in-progress", body_aspire=send(5)),
        "recurring closed after the send": goal("g-10", recurring=True, lastAchievedAt=iso(now - timedelta(minutes=1)),
                                                body_aspire=send(5)),
        "recurring closed before the send": goal("g-11", recurring=True, lastAchievedAt=iso(now - timedelta(minutes=9)),
                                                 body_aspire=send(5)),
        "deferred past the window's end": goal("g-12", deferred_until=iso(now + timedelta(minutes=40)), body_aspire=send(5)),
        "deferred inside the window": goal("g-13", deferred_until=iso(now + timedelta(minutes=10)), body_aspire=send(5)),
        "blank phrase": goal("g-14", body_aspire={"phrase": "  ", "sent_at": iso(now)}),
        "phrase not text": goal("g-15", body_aspire={"phrase": 7, "sent_at": iso(now)}),
        "sent_at unreadable": goal("g-16", body_aspire={"phrase": "x", "sent_at": "soon"}),
        "body_aspire of the wrong shape": goal("g-17", body_aspire="go"),
        "no send": goal("g-18"),
        "survival": goal("g-19", priority="HIGH", tags=["Survival "]),
        "survival as one text tag": goal("g-20", priority="high", tags=" survival"),
        "survival at medium": goal("g-21", tags=["survival"]),
        "id not text": {"id": 7, "status": "pending", "body_aspire": send(5)},
        "recurring closed at the send instant": goal("g-22", recurring=True, lastAchievedAt=iso(now - timedelta(minutes=5)),
                                                     body_aspire=send(5)),
        "recurring goal that is not open": goal("g-23", status="blocked", recurring=True, body_aspire=send(5)),
        "sent_at ahead exactly at the skew": goal("g-24", body_aspire={"phrase": "x", "sent_at": iso(now + timedelta(seconds=bm.PROOF_SKEW_S))}),
        "sent_at ahead one second past the skew": goal("g-25", body_aspire={"phrase": "x", "sent_at": iso(now + timedelta(seconds=bm.PROOF_SKEW_S + 1))}),
        "deferred exactly to the window's end": goal("g-26", body_aspire=send(5),
                                                    deferred_until=iso(now - timedelta(minutes=5) + timedelta(minutes=bm.PENDING_PROOF_MINUTES))),
        "deferred one second short of the window's end": goal("g-27", body_aspire=send(5),
                                                             deferred_until=iso(now - timedelta(minutes=5) + timedelta(minutes=bm.PENDING_PROOF_MINUTES) - timedelta(seconds=1))),
        "survival among tags of the wrong type": goal("g-28", priority="HIGH", tags=[7, None, "survival"]),
        "tags of the wrong type only": goal("g-29", priority="HIGH", tags=[7, None]),
        "send of a goal still open whose outcome is on it": goal("g-30", recurring=True, body_aspire=send(5, outcome="done rowan-1.a:7")),
    }


@pytest.mark.parametrize("name", sorted(_scenarios()))
def test_the_send_hold_reads_each_goal_as_the_small_loop_does(name):
    g = _scenarios()[name]
    assert bm._unproven_send(g) == cl._unproven_send(g)
    assert bm.urgent_survival(g) == cl._urgent_survival(g)
    mine = [(f[0].get("id"), f[1]) for f in bm.sends_in_flight([g], NOW)]
    theirs = [(f[1].get("id"), f[2]) for f in cl.sends_in_flight([("world", g)], NOW)]
    assert mine == theirs
    assert bm.send_hold([g], NOW) == cl._send_hold([("world", g)], NOW)


def test_two_sends_hold_until_the_later_wait_ends_and_list_oldest_first():
    older, newer = goal("g-b", body_aspire=send(20)), goal("g-a", body_aspire=send(5))
    assert [f[0]["id"] for f in bm.sends_in_flight([newer, older], NOW)] == ["g-b", "g-a"]
    assert bm.send_hold([newer, older], NOW) == NOW - timedelta(minutes=5) + timedelta(minutes=bm.PENDING_PROOF_MINUTES)
    assert bm.send_hold([newer, older], NOW) == cl._send_hold([("agent", newer), ("agent", older)], NOW)


KEEP_CASES = {
    "nine minutes in": dict(run=9, diary=[(3, "did a thing")]),
    "ten minutes in, something done": dict(run=10, diary=[(3, "did a thing")]),
    "ten minutes in, nothing done": dict(run=10, diary=[]),
    "only the small loop's own lines": dict(run=12, diary=[(3, "character-loop error: x"), (2, "character-record: learn kept")]),
    "a perception it ignored": dict(run=12, diary=[(3, "perception-reaction: unit=u decision=ignore reason=r")]),
    "a perception it folded": dict(run=12, diary=[(3, "perception-reaction: unit=u decision=fold reason=r")]),
    "an act before the run began": dict(run=12, diary=[(15, "did a thing")]),
    "ten minutes after an ask": dict(run=30, offered=10, diary=[(3, "did a thing")]),
    "twenty minutes after an ask, something done since": dict(run=40, offered=20, diary=[(3, "did a thing")]),
    "twenty minutes after an ask, only a thing before it": dict(run=40, offered=20, diary=[(25, "did a thing")]),
    "an ask carried from another run, too soon": dict(run=40, offered=5, foreign=True, diary=[(3, "did a thing")]),
    "an ask carried from another run, long ago": dict(run=40, offered=25, foreign=True, diary=[(3, "did a thing")]),
    "an ask carried from a run long before this one": dict(run=5, offered=30, foreign=True, diary=[(3, "did a thing")]),
    "a diary longer than the tail the clock reads": dict(run=12, diary=[(3, "did a thing")], filler=900),
}


@pytest.mark.parametrize("name", sorted(KEEP_CASES))
def test_the_keep_clock_decides_as_the_small_loop_does(vessel, monkeypatch, capsys, name):
    case = KEEP_CASES[name]
    start_run(vessel, case["run"])
    if "offered" in case:
        run_key = "2026-12-01T00:00:00" if case.get("foreign") else iso(NOW - timedelta(minutes=case["run"]))
        (vessel.session / bm.LEARN_STATE).write_text(
            json.dumps({"run": run_key, "offered_at": iso(NOW - timedelta(minutes=case["offered"]))}), encoding="utf-8")
    write_diary(vessel, case["diary"], case.get("filler", 0))
    monkeypatch.setattr(cl, "_session_file", lambda n: vessel.session / n)
    monkeypatch.setattr(cl, "_daemon_problem", lambda: None)
    cl._ask_to_keep(NOW, True)  # peek: the small loop stamps nothing
    out = capsys.readouterr().out.strip()
    theirs = json.loads(out.splitlines()[0]) if out else None
    mine = bm.keep_due(vessel.agent, NOW)
    assert (mine is None) == (theirs is None), (mine, theirs)
    if theirs is not None:
        assert theirs["next"] == "learn" and mine == {"since": theirs["since"]}


def test_the_keep_clock_is_due_ten_minutes_into_a_run_and_not_before(vessel):
    write_diary(vessel, [(3, "did a thing")])
    start_run(vessel, 9)
    assert bm.keep_due(vessel.agent, NOW) is None
    start_run(vessel, 10)
    assert bm.keep_due(vessel.agent, NOW) == {"since": iso(NOW - timedelta(minutes=10))}


def test_no_run_has_no_clock(vessel):
    write_diary(vessel, [(3, "did a thing")])
    assert bm.keep_due(vessel.agent, NOW) is None  # no agent-state: no run began
    assert bm.first_aspire(vessel.agent, vessel.root)["due"] is False
    assert bm.stamp_keep(vessel.agent, NOW) is False and bm.stamp_first(vessel.agent, NOW) is False


def test_the_keep_stamp_lands_in_the_small_loops_own_state_file_and_carries_what_it_carries(vessel, monkeypatch):
    start_run(vessel, 40)
    (vessel.session / bm.LEARN_STATE).write_text(
        json.dumps({"run": "2026-12-01T00:00:00", "offered_at": "2026-12-19T11:00:00", "reaction_seen": "env-abc",
                    "journal_session": "old"}), encoding="utf-8")
    assert bm.stamp_keep(vessel.agent, NOW) is True
    state = json.loads((vessel.session / bm.LEARN_STATE).read_text(encoding="utf-8"))
    assert state == {"run": iso(NOW - timedelta(minutes=40)), "offered_at": iso(NOW), "reaction_seen": "env-abc"}
    monkeypatch.setattr(cl, "_session_file", lambda n: vessel.session / n)
    assert cl._learn_state(cl._run_started()) == state  # one Mind, one clock, whichever loop runs


def test_an_ask_that_did_not_stamp_is_not_made(vessel):
    give_body(vessel)
    start_run(vessel, 11)
    write_diary(vessel, [(5, "did a thing")])
    (vessel.session / bm.LEARN_STATE).mkdir()  # the state file cannot be written
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append) == 0
    assert not any(line.startswith("KEEP:") for line in out)


def test_the_keep_ask_names_the_other_stores_and_asks_for_the_entry_it_came_from(vessel):
    """ outcome 3: the ask accepts any store a store writer takes beside character-record.sh --learn, and
    asks for the body-log entry the line came from."""
    give_body(vessel)
    start_run(vessel, 11)
    write_diary(vessel, [(5, "did a thing")])
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append) == 0
    keep = next(line for line in out if line.startswith("KEEP:"))
    assert "cites the body-log goal entry of your own" in keep
    for name in ("character-record.sh --learn --body-entry", "character-record.sh --learn --not-an-act",
                 "note-lesson.sh", "note-guardrail.sh", "reasoning-bank-add.sh", "guardrails-add.sh",
                 "--reaction <envelope-id>"):
        assert name in keep, name


def test_the_keep_ask_names_the_three_things_a_line_says_and_grows_no_longer():
    """: 17 of 68 kept lines (25.0%) named both an act and a result (), so the ask names what a line has
    to say: the situation, the act, and what the body log showed. It comes on a clock, so it may not grow: without those
    words it was 958 characters long when the log could not be read, and 1,059 with these three acts to cite. Only the
    short form with nothing to cite grew by them, from 383. g-391-403 then added one line, the save run alone. g-391-426
    then added "and never a recalled note" to the two character forms that cite an entry (+31 each)."""
    acts = ("rowan-1.a", [_goal_entry(30), _goal_entry(20, "failed", title="fetch water"), _goal_entry(8, "stuck", title="light the lamp")])
    for read, showed, most in ((None, "what your body log showed", 1043), (acts, "what your body log showed", 1126),
                               (("rowan-1.a", []), "what came of it", 530)):
        ask = bm.keep_text({"since": iso(NOW)}, acts=read)
        assert f"that says three things: what the situation was, what you did, and {showed}." in " ".join(ask.split())
        assert len(ask) <= most + len(f"  Run the save {bm.SAVE_ALONE}.\n")


def test_a_whole_environments_mind_is_asked_to_keep_with_the_one_writer_it_has(commons):
    """: two such Minds were given the long form. One went for the body log, the other for the small loop's
    writer, both calls failed and neither kept a line. The ask names the writer that works there, and only that."""
    give_body(commons)
    start_run(commons, 11)
    write_diary(commons, [(5, "did a thing")])
    out = []
    assert bm.act(commons.agent, commons.root, commons.world, NOW, FakeRunner(commons), out.append) == 0
    keep = next(line for line in out if line.startswith("KEEP:"))
    commands = [line.split()[1] for line in keep.splitlines() if line.strip().startswith(("bash ", "bin/"))]
    assert commands == ["bin/note-lesson.sh"]
    for name in ("character-record.sh", "body-log", "logId", "--reaction", "note-guardrail.sh"):
        assert name not in keep, name


@pytest.mark.parametrize("ask", [bm.keep_text({"since": iso(NOW)}, character=False),
                                 bm.event_text({"trigger": "person", "at": iso(NOW)}, character=False)], ids=["clock", "person"])
def test_the_keep_command_of_a_whole_environment_runs_as_printed_and_runs_nothing_in_the_lesson(tmp_path, ask):
    """The command is taken out of the ask as it stands, and only the three placeholders are filled. A lesson that holds
    quotes, a price and command marks must reach the writer unchanged, and nothing in it may run."""
    command = ask[ask.index("bash bin/note-lesson.sh"):ask.rindex("\n  If ")]
    lesson = "Don't guess: the \"starter\" costs $250, `touch ran-a` and $(touch ran-b) stay text."
    when = "When a member's plan names a price"
    for old, new in (("<topic-slug>", "prices"), ("<the lesson, in one sentence>", lesson), ("<when it applies>", when)):
        assert command.count(old) == 1, old
        command = command.replace(old, new)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "note-lesson.sh").write_text("printf '%s\\0' \"$@\" > got\n", encoding="utf-8")
    done = subprocess.run([BASH, "-c", command], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "got").read_text(encoding="utf-8").split("\0")[:-1] == ["prices", lesson, when]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bin", "got"]


def test_a_stamped_ask_is_re_offered_until_it_is_printed(vessel):
    """ item 3: an ask stamped by one act is re-offered by the next until the ask is actually printed.
    The act stamps before it prints (the small loop's order), so a Mind that never runs act again loses the ask:
    the stamp's offered_at advances the clock and the next act finds nothing due (the +33.3 min ask that never
    printed in Leg O). The fix stamps the ask at the clock's own due moment (keep_due's `since`), not at `now`,
    so the stamp never runs ahead of the clock and the ask stays due until a later act makes it. This test fails
    with the fix reverted: the ask stamped at 11:40 (its due moment) is never printed, the clock reaches 12:00
    (11:40 + 20), and the old keep_due's due is 12:00 (now >= due) — but the old act stamped `now` (12:00), so
    the next act's clock runs to 12:20 and the ask vanishes. The fix stamps 11:40 (the clock's moment), so the
    next act's clock is 12:00 (11:40 + 20) and the ask is still due — it prints."""
    give_body(vessel)
    start_run(vessel, 30)  # run began 30 min ago (11:30)
    write_diary(vessel, [(5, "did a thing")])
    # The ask was stamped at 11:40 — its due moment (10 min into the run) — but never printed: the act that
    # stamped it ended without printing. The clock's next due is 12:00 (11:40 + 20).
    (vessel.session / bm.LEARN_STATE).write_text(json.dumps({"run": iso(NOW - timedelta(minutes=30)),
                                                             "offered_at": iso(NOW - timedelta(minutes=20))}),
                                                 encoding="utf-8")
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append) == 0
    # The ask is re-offered: keep_due's due moment is 12:00 (now >= due) and the stamp is at 11:40 (the clock's
    # moment), so act prints KEEP with since=11:40 (the clock's `last`). The PRE-PRINT stamp lands at 11:40
    # (the clock's moment) — that is what keeps an ask stamped but never printed due (item 3). :
    # once the ask HAS printed, the clock advances to the print moment (the second stamp at `now`), so the
    # same ask is not offered again on every later act — with the clock stuck at 11:40, every act from
    # 11:40 + 20 on re-offered it.
    assert any(line.startswith("KEEP: since %s" % iso(NOW - timedelta(minutes=20))) for line in out)
    # The clock advanced to the print moment (12:00), not the clock's own due moment (11:40).
    state = json.loads((vessel.session / bm.LEARN_STATE).read_text(encoding="utf-8"))
    assert state["offered_at"] == iso(NOW)


def test_a_printed_ask_is_not_offered_again_until_the_next_due(vessel):
    """: act prints KEEP at run+11 and run+31 — NOT at run+21 or run+32. The old act stamped
    offered_at at the clock's own moment (keep_due's `since`), so the clock never advanced past run+20 and
    every later act re-offered the same ask; the fix's second stamp advances the clock to the print moment.
    Printed at 11, the clock is at 11 and the next due is 31 (11+20); the 21 act prints nothing and does not
    stamp (a stamp lands only with a print), so the clock stays at 11; the 31 act is due (31 >= 31), prints,
    and stamps the clock at 31 — the 32 act finds 32 < 51 (31+20) and prints nothing."""
    give_body(vessel)
    start_run(vessel, 11)  # run began 11 min ago; the clock's first due is 10 (LEARN_FIRST_MINUTES), then +20
    at = lambda m: NOW - timedelta(minutes=11 - m)  # minutes-ago relative to NOW: m minutes after the run began
    # The diary holds an act at run+5 (before NOW) and one at run+41 (20 min after NOW): keep_due needs
    # _did_something(since) true since the last stamp. The 31-act's `since` is the clock's moment (11), and
    # the run+41 entry is at or after it; the 11-act's `since` is the run's start, served by the run+5 entry.
    write_diary(vessel, [(5, "did a thing"), (-20, "recorded another thing")])
    # run+11: KEEP prints (the clock is past its first due at 10); the clock advances to the print moment (11).
    out1 = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, at(11), FakeRunner(vessel), out1.append) == 0
    assert any(line.startswith("KEEP: since ") for line in out1), out1
    # run+21: the clock's next due is 31 (11+20); nothing is due. No print, so no stamp: the clock stays at 11.
    out2 = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, at(21), FakeRunner(vessel), out2.append) == 0
    assert not any(line.startswith("KEEP:") for line in out2), out2
    # run+31: the clock's due (31) has arrived; KEEP prints again and the clock advances to the print moment (31).
    out3 = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, at(31), FakeRunner(vessel), out3.append) == 0
    assert any(line.startswith("KEEP: since ") for line in out3), out3
    # run+32: the clock's next due is 51 (31+20); nothing is due.
    out4 = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, at(32), FakeRunner(vessel), out4.append) == 0
    assert not any(line.startswith("KEEP:") for line in out4), out4
    # The clock stands at the last print moment (run+31), not the clock's stale `since`.
    state = json.loads((vessel.session / bm.LEARN_STATE).read_text(encoding="utf-8"))
    assert state["offered_at"] == iso(at(31))


# --- the event ask: a person wrote again () -------------------------------------------------------------------

SAID = "No, that is not the note I meant."
TALK = (0, 13, 31)   # seconds: a request, a correction and a thank-you, spaced as in the run that kept no line about them


def transcript_row(at, who, text=SAID):
    """One line of the runtime's record. at carries a part of a second, as the runtime's own times do."""
    opener = {"person": "[user message \u2014 arrived mid-task]\n", "viewer": "[viewer suggestion \u2014 arrived mid-task]\n",
              "frame": "[perception \u2014 from your vessel, not from a person]\n"}
    block = ({"type": "tool_result", "content": opener["person"] + text} if who == "result" else
             {"type": "text", "text": opener.get(who, "") + text})
    role = "assistant" if who == "mind" else "user"
    return json.dumps({"type": role, "timestamp": iso(at) + ".445674Z", "message": {"role": role, "content": [block]}})


def write_transcript(vessel, rows, now=NOW):
    """rows: (seconds before NOW, who wrote it). Only what is written by now is there to read."""
    (vessel.session / "running-session-id").write_text("s-1\n", encoding="utf-8")
    home = vessel.root / ".zakcode" / "transcripts"
    home.mkdir(parents=True, exist_ok=True)
    lines = [transcript_row(NOW - timedelta(seconds=s), who) for s, who in rows if NOW - timedelta(seconds=s) <= now]
    (home / "s-1.jsonl").write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def talk(ago, turns=2):
    """A talk whose newest message came `ago` seconds before NOW, the Mind taking `turns` turns after each message."""
    rows = []
    for at in TALK:
        since = ago + TALK[-1] - at
        rows += [(since, "person")] + [(since - 1 - n, "mind") for n in range(turns)]
    return rows


def ended(seq, outcome, name="fetch water", ago=60, **fields):
    """One goal entry of the body log: how an aspire of the Mind's ended, ago seconds before NOW."""
    return {"seq": seq, "t": iso(NOW - timedelta(seconds=ago)) + ".120Z", "kind": "goal", "goal": "mind-aspire", "title": name,
            "outcome": outcome, "origin": "mind", **fields}


def _well_into_its_run(place, monkeypatch):
    """A Mind with a body, 40 minutes into its run, whose keep clock asked 5 minutes ago."""
    monkeypatch.delenv("ZAKCODE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(place.base))
    give_body(place)
    start_run(place, 40)
    write_diary(place, [(3, "did a thing")])
    (place.session / bm.LEARN_STATE).write_text(json.dumps(
        {"run": iso(NOW - timedelta(minutes=40)), "offered_at": iso(NOW - timedelta(minutes=5))}), encoding="utf-8")
    assert bm.stamp_first(place.agent, NOW - timedelta(minutes=40))
    return place


@pytest.fixture()
def talked(vessel, monkeypatch):
    return _well_into_its_run(vessel, monkeypatch)


def test_a_talk_with_a_person_is_one_keep_ask_and_it_comes_after_the_answer(talked):
    """The three messages of setup run 2 (), which kept 9 lines and none about them. The loop enters every 20 s:
    one ask, at the first entry a minute after the newest message, and none for the next 15 minutes."""
    rows, asked = talk(900), []
    for ago in range(960, -1, -20):
        at = NOW - timedelta(seconds=ago)
        write_transcript(talked, rows, now=at)
        asked += [ago for line in _acted(talked, at) if line.startswith("KEEP (a person):")]
    assert asked == [820]


@pytest.mark.parametrize("name, rows, due", [
    ("THE CONTROL", talk(61), True),
    ("the person may still be writing", talk(60), False),   # and a part of a second: not a minute yet
    ("the Mind has not answered", talk(61, turns=1), False),
    ("one message is a request", [(61, "person"), (59, "mind"), (58, "mind")], False),
    ("the first message was in an earlier run", [(2500, "person"), (61, "person"), (59, "mind"), (58, "mind")], False),
    ("a viewer is no person of this Mind's", [(90, "person"), (61, "viewer"), (59, "mind"), (58, "mind")], False),
    ("a perception is no person", [(90, "person"), (61, "frame"), (59, "mind"), (58, "mind")], False),
    ("a tool printed the same words", [(90, "person"), (61, "result"), (59, "mind"), (58, "mind")], False),
])
def test_the_person_ask_is_due_only_for_a_person_who_wrote_again_and_was_answered(talked, name, rows, due):
    write_transcript(talked, rows)
    event = bm.event_due(talked.agent, talked.root, NOW)
    assert event == ({"trigger": "person", "at": iso(NOW - timedelta(seconds=61))} if due else None), name


@pytest.mark.parametrize("slot", bm.STAGED_FRAMES)
def test_the_person_ask_does_not_come_beside_a_perception_and_does_not_wait_for_ever(talked, slot):
    """30 of 30 asks that came with a frame were not taken ()."""
    assert bm.STAGED_FRAMES == cl.DELIVERED_SLOTS
    write_transcript(talked, talk(61))
    (talked.root / slot).write_text("{}", encoding="utf-8")
    assert bm.event_due(talked.agent, talked.root, NOW) is None
    assert bm.event_due(talked.agent, talked.root, NOW + timedelta(seconds=bm.FRAME_HOLD_S - 1)) is None
    assert bm.event_due(talked.agent, talked.root, NOW + timedelta(seconds=bm.FRAME_HOLD_S)) is not None


def test_event_asks_stop_at_their_cap_and_the_clock_goes_on(talked):
    write_transcript(talked, talk(61))
    state = talked.session / bm.MANNERS_STATE
    rows = [["person", iso(NOW - timedelta(minutes=m)), iso(NOW - timedelta(minutes=m - 1))] for m in range(39, 39 - bm.EVENT_ASKS_MAX, -1)]
    state.write_text(json.dumps({**bm._json_file(state), "event_asks": rows[1:]}), encoding="utf-8")
    assert bm.event_due(talked.agent, talked.root, NOW) is not None  # one short of the cap
    state.write_text(json.dumps({**bm._json_file(state), "event_asks": rows}), encoding="utf-8")
    assert bm.event_due(talked.agent, talked.root, NOW) is None
    later = _acted(talked, NOW + timedelta(minutes=15))  # the clock's own ask, 20 minutes after its last
    assert [line.split(":")[0] for line in later] == ["KEEP"]


@pytest.mark.parametrize("slot", bm.STAGED_FRAMES)
@pytest.mark.parametrize("asked, did, waits", [(21, 15, 9), (None, 3, 7)], ids=["due a minute ago", "due since an act 3 minutes ago"])
def test_the_clocks_ask_waits_while_a_message_from_the_game_lies_unread(talked, slot, asked, did, waits):
    """An ask beside a message is spent: the Mind answers the message (). So it comes once the message was taken, or
    FRAME_HOLD_S after it fell due, for in a busy world the next message always lies there already."""
    clock, frame = talked.session / bm.LEARN_STATE, talked.root / slot
    before = {"run": iso(NOW - timedelta(minutes=40)), **({"offered_at": iso(NOW - timedelta(minutes=asked))} if asked else {})}
    clock.write_text(json.dumps(before), encoding="utf-8")
    write_diary(talked, [(did, "did a thing")])
    frame.write_text("{}", encoding="utf-8")
    assert bm.status(talked.agent, talked.root, talked.world, NOW)["due"] == []
    assert _acted(talked) == ["body-manners: nothing is due."] and json.loads(clock.read_text(encoding="utf-8")) == before
    over = NOW + timedelta(minutes=waits)
    for now, due in ((over - timedelta(seconds=1), []), (over, ["keep"])):
        assert bm.status(talked.agent, talked.root, talked.world, now)["due"] == due
    frame.unlink()  # the runtime took it
    assert [line.split(":")[0] for line in _acted(talked)] == ["KEEP"]


def test_an_event_ask_starts_the_clock_again_and_is_counted(talked):
    """Both are due: the event's ask is made and the clock's is not. status then shows the cause and both times, so the
    minutes from the event to the ask can be read."""
    (talked.session / bm.LEARN_STATE).unlink()
    write_transcript(talked, talk(61))
    st = bm.status(talked.agent, talked.root, talked.world, NOW)
    assert st["keep"] and st["event"] and st["due"] == ["keep"]
    out = _acted(talked)
    assert len(out) == 1 and out[0].startswith("KEEP (a person): someone wrote to you again at %s" % iso(NOW - timedelta(seconds=61)))
    st = bm.status(talked.agent, talked.root, talked.world, NOW)
    assert st["event_asks"] == [["person", iso(NOW - timedelta(seconds=61)), iso(NOW)]] and st["due"] == []
    assert bm._json_file(talked.session / bm.LEARN_STATE)["offered_at"] == iso(NOW)
    assert _acted(talked) == ["body-manners: nothing is due."]


def test_an_event_ask_that_was_never_printed_leaves_the_clocks_ask_due(talked):
    """As the clock's own ask does ( item 3): the clock starts again from the print, never from the stamp."""
    (talked.session / bm.LEARN_STATE).unlink()
    write_transcript(talked, talk(61))

    def killed(_text):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        bm.act(talked.agent, talked.root, talked.world, NOW, FakeRunner(talked), killed)
    assert not (talked.session / bm.LEARN_STATE).exists()
    assert [line.split(":")[0] for line in _acted(talked)] == ["KEEP"]


@pytest.mark.parametrize("log, cited, commands", [
    ([ended(11, "done", ago=99), ended(12, "stuck", ago=90)], "rowan-1.a:12", 2),   # its newest act, and a reply
    ([], None, 1),                                                                  # nothing of its own to cite
    (None, "<logId>:<seq>", 2)], ids=["an act", "no act", "unreadable"])            # it has to look itself
def test_the_person_ask_prints_what_the_mind_can_cite(talked, log, cited, commands):
    """, for this ask too: offered --not-an-act beside an unfilled <logId>:<seq>, run 4's Mind took the way out."""
    write_transcript(talked, talk(61))
    [ask] = _entered(talked, FakeBody(UNREADABLE[2:3]) if log is None else BodyLog(*log))
    assert ask.startswith("KEEP (a person):") and len(_printed_record_commands(ask)) == commands
    assert re.findall(r"--body-entry (\S+)", ask) == ([cited] if cited else [])
    assert ask.count("--not-an-act") == 1 and "note-lesson" not in ask


def test_a_person_who_wrote_to_a_whole_environments_mind_is_asked_about_with_the_writer_that_works_there(commons, monkeypatch):
    """, for this ask too: it keeps no body log, and the small loop's writer fails there."""
    write_transcript(_well_into_its_run(commons, monkeypatch), talk(61))
    [ask] = _acted(commons)
    assert ask.startswith("KEEP (a person):") and "bash bin/note-lesson.sh" in ask
    for name in ("character-record.sh", "body log", "logId", "--not-an-act"):
        assert name not in ask, name


def test_an_event_ask_that_did_not_stamp_is_not_made(talked):
    write_transcript(talked, talk(61))
    (talked.session / bm.MANNERS_STATE).unlink()
    (talked.session / bm.MANNERS_STATE).mkdir()  # the state file cannot be written
    assert not any(line.startswith("KEEP (a person):") for line in _acted(talked))


def test_what_the_person_said_is_neither_printed_nor_stored(talked):
    write_transcript(talked, talk(61))
    printed = "\n".join(_acted(talked)) + json.dumps(bm.status(talked.agent, talked.root, talked.world, NOW))
    stored = "".join(p.read_text(encoding="utf-8") for p in talked.session.iterdir() if p.is_file())
    assert "KEEP (a person):" in printed and SAID not in printed + stored


def _entered(place, body, now=NOW):
    """What one loop entry prints: act, with body answering the verb's calls."""
    out = []
    assert bm.act(place.agent, place.root, place.world, now, FakeRunner(place), out.append, body_run=body) == 0
    return out


WORKED = {"verdict": "evidence"}


@pytest.mark.parametrize("name, ends, asked", [
    ("it arrived without the end the Mind named", [("unmet", {})], [("a surprise", 1)]),
    ("three failures in a row are asked about once", [("failed", {})] * 5, [("3 in a row", 3)]),
    ("a missed end counts as a failure of the three", [("failed", {}), ("failed", {}), ("unmet", {})], [("3 in a row", 3)]),
    ("the first success after a failure", [("failed", {}), ("done", WORKED), ("done", WORKED)], [("it worked", 2)]),
    ("a success starts the three again", [("failed", {}), ("failed", {}), ("done", WORKED), ("failed", {})], [("it worked", 3)]),
    ("arriving alone is no success", [("failed", {}), ("done", {"verdict": "hollow"})], []),
    ("a success at the first try", [("done", WORKED)], []),
    ("stuck is said every 30 seconds and is no failure", [("stuck", {})] * 5, []),
    ("failures of two aspires", [("failed", {}), ("failed", {"title": "find the well"}), ("failed", {})], []),
    ("a goal that is not the Mind's own", [("unmet", {"origin": "operator"}), ("unmet", {"origin": None})], []),
    ("it ended before this run began", [("unmet", {"t": iso(NOW - timedelta(minutes=41)) + ".120Z"})], []),
])
def test_how_an_aspire_ended_is_a_keep_ask_in_the_same_loop_turn(talked, name, ends, asked):
    """The loop enters after every entry the log gets. asked: the cause of each ask and the entry it came at."""
    assert bm.STREAK_ASK_AT == 3
    body, got = BodyLog(), []
    for seq, (outcome, fields) in enumerate(ends, 1):
        body.add(ended(seq, outcome, **fields))
        got += [(line.split("(")[1].split(")")[0], seq) for line in _entered(talked, body) if line.startswith("KEEP (")]
    assert got == asked, name
    assert body.counted == []  # none of it is one of the Mind's own recalls


def test_a_result_ask_hands_over_the_citation_and_the_event_is_counted(talked):
    out = _entered(talked, BodyLog(ended(12, "unmet", ago=90)))
    assert out[0].splitlines()[0] == 'KEEP (a surprise): your aspire "fetch water" reached its target without the end you named.'
    assert '--learn --body-entry rowan-1.a:12 "<line>"' in out[0] and len(out) == 1
    st = bm.status(talked.agent, talked.root, talked.world, NOW)
    assert st["event_asks"] == [["surprise", iso(NOW - timedelta(seconds=90)), iso(NOW)]]
    assert bm._json_file(talked.session / bm.LEARN_STATE)["offered_at"] == iso(NOW)


def test_a_result_is_asked_about_once_and_a_peek_uses_none_up(talked):
    body = BodyLog(ended(1, "unmet"))
    for _ in range(2):  # the battery's peeks before act
        assert bm.status(talked.agent, talked.root, talked.world, NOW, run=body)["due"] == ["keep"]
    assert _entered(talked, body)[0].startswith("KEEP (a surprise)")
    assert _entered(talked, body) == ["body-manners: nothing is due."]  # the log still holds the entry
    fresh = BodyLog(ended(1, "unmet"), log_id="rowan-2.b")  # a new body starts a new log at 1
    assert _entered(talked, fresh)[0].startswith("KEEP (a surprise)")


def test_a_result_that_comes_with_a_perception_is_asked_about_when_it_is_gone(talked):
    body, slot = BodyLog(ended(1, "unmet")), talked.root / bm.STAGED_FRAMES[0]
    slot.write_text("{}", encoding="utf-8")
    assert _entered(talked, body) == ["body-manners: nothing is due."] and not any("goal" in args for args in body.asked)
    slot.unlink()
    assert _entered(talked, body)[0].startswith("KEEP (a surprise)")


def test_a_person_comes_before_a_result_and_neither_is_lost(talked):
    write_transcript(talked, talk(61))
    body = BodyLog(ended(1, "unmet"))
    assert [_entered(talked, body)[0].split(":")[0] for _ in range(2)] == ["KEEP (a person)", "KEEP (a surprise)"]
    assert _entered(talked, body) == ["body-manners: nothing is due."]


@pytest.mark.parametrize("trailer", ["cursor=? logId=rowan-1.a", "cursor=1 logId=$(id)"])
def test_a_log_whose_place_or_name_is_not_plain_is_not_asked_about(talked, trailer):
    """The log's id is printed in a command the Mind copies, and the place is what the next look sends back."""
    page = raw_page([json.dumps(ended(1, "unmet"))], trailer + " more=false gap=none reset=false")
    assert _entered(talked, FakeBody([(log_page([]), 0), (page, 0)])) == ["body-manners: nothing is due."]
    assert "log_read" not in bm._json_file(talked.session / bm.MANNERS_STATE)


def test_the_log_is_not_read_for_results_while_the_body_is_not_known_to_be_up(talked):
    body = FakeBody([("ERROR: log: no answer from the env server (curl rc 7)\n", 2)])
    assert _entered(talked, body) == ["body-manners: nothing is due."] and not any("goal" in args for args in body.seen)


# --- the use counts: what followed a line that was handed back () ---------------------------------------------

def looked_up(place, *rows, file="retrieval-trace.jsonl"):
    """The retrieval trace as retrieve.py leaves it. rows: (seconds before NOW, the ids handed back, other fields)."""
    lines = [json.dumps({"ts": iso(NOW - timedelta(seconds=ago)), "agent": place.agent.name, "line_ids": ids, **more})
             for ago, ids, more in rows]
    (place.world / file).write_text("".join(line + "\n" for line in lines), encoding="utf-8")


@pytest.fixture()
def counts(monkeypatch):
    """What the bank is asked to count: {"<store> <line> <counter>": how often}."""
    import _rt
    asked = collections.Counter()
    monkeypatch.setattr(_rt, "store_increment", lambda store, line, field: asked.update([f"{store} {line} {field}"]))
    return asked


NOTHING = ["body-manners: nothing is due."]


def test_a_line_that_was_used_and_ones_that_were_not_read_apart(rowan, counts):
    """The planted control. The Mind looked up, aspired two minutes ago and the aspire worked: both banks' lines say so. A line
    handed back after that send, another agent's and one from before the run are not counted, and the Mind sees nothing. The
    trace turned to a new day's file between the two lookups."""
    looked_up(rowan, (200, ["rb-9"], {}), (150, ["rb-1"], {}))
    looked_up(rowan, (145, ["guard-2"], {}), (140, ["rb-8"], {"agent": "yan"}), (130, None, {}), (90, ["rb-7"], {}),
              file="retrieval-trace-2026-12-19.jsonl")
    keep_aspire(rowan)
    assert _entered(rowan, BodyLog(ended(1, "done", **WORKED))) == NOTHING
    assert counts == {f"{line} utilization.{counter}": 1 for line in ("reasoning-bank rb-1", "guardrails guard-2")
                      for counter in ("times_followed", "times_followed_worked")}


@pytest.mark.parametrize("outcome, fields", [("done", {"verdict": "hollow"}), ("failed", {}), ("stuck", {}), ("unmet", {})])
def test_an_act_that_did_not_work_is_still_an_act(rowan, counts, outcome, fields):
    looked_up(rowan, (150, ["rb-1"], {}))
    keep_aspire(rowan)
    _entered(rowan, BodyLog(ended(1, outcome, **fields), ended(2, "done", ago=30, **WORKED)))  # the first end is the act's
    assert counts == {"reasoning-bank rb-1 utilization.times_followed": 1}


@pytest.mark.parametrize("name, sent", [
    ("the body went round again with the aspire it had", {}),
    ("the body took no aspire", {"minutes_ago": 1.2, "marked_after": None}),
    ("the mark is from before the Mind's newest call", {"minutes_ago": 1.2, "marked_after": -60}),
    ("the Mind sent it in the run before", {"minutes_ago": 3.5}),
])
def test_an_end_with_no_new_send_of_the_minds_behind_it_is_no_act(rowan, counts, name, sent):
    looked_up(rowan, (100, ["rb-1"], {}))
    keep_aspire(rowan, **sent)
    for _ in range(2):
        bm.stamp_first(rowan.agent, NOW)  # FIRST was asked for just now, so it does not come between and the log is read
    body = BodyLog(ended(1, "done", **WORKED), ended(2, "done", ago=30, **WORKED))
    _entered(rowan, body)
    assert counts == {} and bm._json_file(rowan.session / bm.MANNERS_STATE)["log_read"] == ["rowan-1.a", 2], name
    keep_aspire(rowan, minutes_ago=0.4)
    body.add(ended(3, "stuck", ago=10))
    _entered(rowan, body)
    assert counts == {"reasoning-bank rb-1 utilization.times_followed": 1}, "the line waited for an act"


def test_a_line_waits_for_the_end_of_its_act_and_is_counted_once(rowan, counts):
    looked_up(rowan, (150, ["rb-1"], {}), (120, ["rb-3"], {}), (100, ["rb-1", "rb-2"], {}))  # rb-3 in the second of the send
    keep_aspire(rowan)
    body = BodyLog(ended(1, "done", ago=125, **WORKED))  # the end of an older aspire, from before the send
    _entered(rowan, body)
    assert counts == {}
    body.add(ended(2, "done", ago=110, verdict="hollow"))
    for _ in range(2):  # a peek counts nothing
        bm.status(rowan.agent, rowan.root, rowan.world, NOW, run=body)
    assert counts == {}
    _entered(rowan, body)
    body.add(ended(3, "done", ago=80, **WORKED))  # round again
    _entered(rowan, body)
    assert counts == {"reasoning-bank rb-1 utilization.times_followed": 1, "reasoning-bank rb-3 utilization.times_followed": 1}
    keep_aspire(rowan, minutes_ago=1)  # the next act: only what was handed back since the last one is joined to it
    body.add(ended(4, "done", ago=20, **WORKED))
    _entered(rowan, body)
    assert counts == {"reasoning-bank rb-1 utilization.times_followed": 2, "reasoning-bank rb-3 utilization.times_followed": 1,
                      "reasoning-bank rb-2 utilization.times_followed": 1,
                      "reasoning-bank rb-1 utilization.times_followed_worked": 1,
                      "reasoning-bank rb-2 utilization.times_followed_worked": 1}


def test_the_counts_go_on_when_the_event_asks_are_used_up(rowan, counts):
    looked_up(rowan, (150, ["rb-1"], {}))
    keep_aspire(rowan)
    bm.stamp_first(rowan.agent, NOW)
    state = rowan.session / bm.MANNERS_STATE
    asks = [["person", iso(NOW), iso(NOW)]] * bm.EVENT_ASKS_MAX
    state.write_text(json.dumps({**bm._json_file(state), "event_asks": asks}), encoding="utf-8")
    assert _entered(rowan, BodyLog(ended(1, "unmet"))) == NOTHING
    assert counts == {"reasoning-bank rb-1 utilization.times_followed": 1}


def test_a_count_that_act_could_not_note_down_is_not_made_until_it_can(rowan, counts):
    """Else each act would count the same lines again."""
    looked_up(rowan, (150, ["rb-1"], {}))
    keep_aspire(rowan)
    body = BodyLog(ended(1, "stuck"))
    (rowan.session / bm.MANNERS_STATE).mkdir()  # the state file cannot be written
    _entered(rowan, body)
    assert counts == {}
    (rowan.session / bm.MANNERS_STATE).rmdir()
    _entered(rowan, body)
    assert counts == {"reasoning-bank rb-1 utilization.times_followed": 1}


def test_a_bank_that_does_not_answer_is_asked_once_and_the_mind_goes_on(rowan, monkeypatch, capsys):
    import _rt
    asked = []

    def no_answer(store, line, field):
        asked.append(line)
        raise _rt.RtError("daemon not reachable")
    monkeypatch.setattr(_rt, "store_increment", no_answer)
    looked_up(rowan, (150, ["rb-1", "rb-2"], {}))
    keep_aspire(rowan)
    assert _entered(rowan, BodyLog(ended(1, "done", **WORKED))) == NOTHING
    assert asked == ["rb-1"] and "use counts stopped at rb-1" in capsys.readouterr().err


def _kept_row(i):
    return {"id": "rb-%d" % i, "title": "kept line %d" % i, "tags": ["kept-line"], "status": "active",
            "created": "2026-12-19T10:00:00"}


def _run_line(place, body):
    return bm.status(place.agent, place.root, place.world, NOW, run=body)["uses_run"]


def test_the_runs_line_states_the_share_of_the_handed_back_lines_an_act_followed(rowan, counts):
    """What a DEV run's report quotes: rb-4 was handed back after the send, so no act has followed it yet. The next act's
    result does not work, and only what worked before stays counted as worked. A new run starts again. rb-9 and guard-7 were
    handed back too and are no kept lines, so the share leaves them out (the planted control)."""
    _bank(rowan, [_kept_row(i) for i in (1, 2, 3, 4)] + [{"id": "rb-9", "title": "a recalled note", "status": "active"}])
    looked_up(rowan, (150, ["rb-1", "rb-2", "rb-9"], {}), (130, ["rb-3", "guard-7"], {}), (90, ["rb-4"], {}))
    keep_aspire(rowan)
    body = BodyLog(ended(1, "done", **WORKED))
    assert _run_line(rowan, body) is None  # a peek reads nothing into the record
    _entered(rowan, body)
    first = "kept lines handed back this run: 4, followed by an act: 3 (75%), by one that worked: 3"
    assert _run_line(rowan, body) == first
    assert bm._json_file(rowan.session / bm.MANNERS_STATE)["uses_run"]["line"] == first  # what is read off a finished run
    keep_aspire(rowan, minutes_ago=1)
    body.add(ended(2, "done", ago=20, verdict="hollow"))
    _entered(rowan, body)
    assert _run_line(rowan, body) == "kept lines handed back this run: 4, followed by an act: 4 (100%), by one that worked: 3"
    assert counts["reasoning-bank rb-9 utilization.times_followed"] == 1  # each handed-back line is still counted on itself
    start_run(rowan, 0.1)
    assert _run_line(rowan, body) is None


def test_the_runs_line_counts_lines_no_act_has_followed_and_is_not_there_without_a_hand_back(rowan, counts):
    keep_aspire(rowan)
    body = BodyLog(ended(1, "done", ago=125, **WORKED))  # an older aspire's end: no act of this send has ended
    _entered(rowan, body)
    assert _run_line(rowan, body) is None and "uses_run" not in bm._json_file(rowan.session / bm.MANNERS_STATE)
    _bank(rowan, [_kept_row(1), _kept_row(2)])
    looked_up(rowan, (100, ["rb-1", "rb-2"], {}))
    body.add(ended(2, "done", ago=122, **WORKED))  # still before the send
    _entered(rowan, body)
    assert _run_line(rowan, body) == "kept lines handed back this run: 2, followed by an act: 0 (0%), by one that worked: 0"
    assert counts == {}


# --- the first aspire -------------------------------------------------------------------------------------------

def test_the_first_aspire_is_due_once_a_run(vessel):
    start_run(vessel, 3)
    assert bm.first_aspire(vessel.agent, vessel.root)["due"] is True
    assert bm.stamp_first(vessel.agent, NOW) is True
    assert bm.first_aspire(vessel.agent, vessel.root)["due"] is False
    start_run(vessel, 1)  # /start again: a new run
    assert bm.first_aspire(vessel.agent, vessel.root)["due"] is True


def test_the_first_aspire_text_names_the_profiles_body_skill_and_urgent_kinds(vessel):
    assert "your profile names no body skill" in bm.first_text(vessel.agent)
    (vessel.agent / "profile.yaml").write_text(
        "loop_profile: game-character\nbody_skill: gather-wood\nurgent_kinds: [health, danger]\n", encoding="utf-8")
    text = bm.first_text(vessel.agent)
    assert "(gather-wood, your profile's body_skill)" in text
    assert "URGENT (answer before any goal): health, danger" in text
    assert "character-record.sh --source" in text and "sent" in text


def test_a_mind_with_no_body_skill_is_pointed_at_no_other_loop(vessel):
    """An old home's resident, told to "read the body skills", opened the game-character loop and waited there ()."""
    asked = bm.first_text(vessel.agent, ask=("bash ../bin/body.sh aspire tree-1 'look around'", "tree-1"))
    assert "the command below is all you need, so stay in the loop you are in" in asked.splitlines()[0]
    assert "read the body skills" not in asked and "Send it like this: bash ../bin/body.sh aspire" in asked
    unread = bm.first_text(vessel.agent)
    assert "read the body skills, and stay in the loop you are in" in unread.splitlines()[0]
    assert "Send it like this" not in unread


# --- hygiene: the seeds already in the agent queue ----------------------------------------------------------------

def _queue_with_non_kept_seed(vessel):
    """A queue holding ONLY a non-kept framework seed (asp-003 "Orient and Specialize", no recurring goals), so the
    retire path runs without the kept asp-001 seed in the way (g-391-352)."""
    onboard = (PROJECT / "core" / "config" / "agent-aspirations-onboard.jsonl").read_text(encoding="utf-8")
    write_queue(vessel.agent / "aspirations.jsonl", [json.loads(line) for line in onboard.splitlines() if line.strip()])
    return bm._read_queue(vessel.agent / "aspirations.jsonl")[0]


def test_hygiene_retires_a_non_kept_seed_in_the_order_guard_1031_gives(vessel):
    """: hygiene retires the framework seeds the loop LEAVES OUT (asp-003 "Orient and Specialize" here — no
    recurring goals, so the retire is the single retire step). The kept asp-001 seed is never touched (next test)."""
    seed = _queue_with_non_kept_seed(vessel)
    recurring = [g["id"] for g in seed["goals"] if g.get("recurring")]
    assert recurring == [], "asp-003 has no recurring goals: the retire is one step"
    run = FakeRunner(vessel)
    assert bm.hygiene(vessel.agent, vessel.root, run) == {"retired": [seed["id"]], "kept": [], "failed": None}
    assert run.steps == [("aspirations-retire.sh", seed["id"], "--source", "agent")]
    assert bm._read_queue(vessel.agent / "aspirations.jsonl") == []
    again = FakeRunner(vessel)
    assert bm.hygiene(vessel.agent, vessel.root, again) == {"retired": [], "kept": [], "failed": None}
    assert again.steps == []  # idempotent


def test_hygiene_retires_a_seed_with_recurring_goals_note_first_then_expired_then_retired(vessel):
    """The guard-1031 order (note, recurring off, expired, retire) on a seed that HAS recurring goals: a hand-built
    NON-KEPT seed (asp-003 "Orient and Specialize" — not the kept asp-001 "Maintain Agent Health") with one recurring
    goal. The id AND title must both be non-kept, or hygiene never retires it (g-391-352)."""
    seed = asp("asp-003", [goal("g-003-99", recurring=True)], title="Orient and Specialize")
    assert not bm.is_kept_seed(seed)  # the guard: this seed IS retireable
    write_queue(vessel.agent / "aspirations.jsonl", [seed])
    run = FakeRunner(vessel)
    assert bm.hygiene(vessel.agent, vessel.root, run) == {"retired": ["asp-003"], "kept": [], "failed": None}
    expected = [("aspirations-update-goal.sh", "--source", "agent", "g-003-99", "outcome_note", bm.SEED_RETIRE_NOTE),
                ("aspirations-update-goal.sh", "--source", "agent", "g-003-99", "recurring", "false"),
                ("aspirations-update-goal.sh", "--source", "agent", "g-003-99", "status", "expired"),
                ("aspirations-retire.sh", "asp-003", "--source", "agent")]
    assert run.steps == expected


def test_hygiene_never_retires_the_kept_seed(vessel):
    """: the learning-loop seed the body Mind KEEPS (asp-001 "Maintain Agent Health") is never retired by
    hygiene — its learning goals are the queue's purpose and run under the body."""
    seed_agent_queue(vessel)  # the shipped asp-001 seed, with its recurring learning goals
    seed = bm._read_queue(vessel.agent / "aspirations.jsonl")[0]
    assert bm.is_kept_seed(seed)
    run = FakeRunner(vessel)
    assert bm.hygiene(vessel.agent, vessel.root, run) == {"retired": [], "kept": [], "failed": None}
    assert run.steps == []  # nothing retired, nothing noted: the kept seed is left entirely alone
    assert [a["id"] for a in bm._read_queue(vessel.agent / "aspirations.jsonl")] == [seed["id"]]  # still in the queue


@pytest.mark.parametrize("field,value", [("achievedCount", 2), ("lastAchievedAt", "2026-12-18T10:00:00"),
                                         ("claimed_by", "zed"), ("outcome_note", "ran once"),
                                         ("status", "completed")])
def test_hygiene_keeps_a_seed_aspiration_that_has_a_history(vessel, field, value):
    """A non-kept framework seed (asp-003) with history is KEPT, never retired unseen. (The kept asp-001 seed is
    never a candidate at all — see test_hygiene_never_retires_the_kept_seed.)"""
    seed = _queue_with_non_kept_seed(vessel)
    seed["goals"][0][field] = value
    write_queue(vessel.agent / "aspirations.jsonl", [seed])
    run = FakeRunner(vessel)
    assert bm.hygiene(vessel.agent, vessel.root, run) == {"retired": [], "kept": [seed["id"]], "failed": None}
    assert run.steps == []


@pytest.mark.parametrize("stray", [7, "g-1", None, ["x"]])
def test_hygiene_keeps_a_seed_aspiration_with_a_goal_that_is_not_an_object(vessel, stray):
    """A goal record of the wrong shape cannot show that the aspiration never ran: it is kept, never retired unseen."""
    seed = _queue_with_non_kept_seed(vessel)
    seed["goals"].append(stray)
    write_queue(vessel.agent / "aspirations.jsonl", [seed])
    run = FakeRunner(vessel)
    assert bm.hygiene(vessel.agent, vessel.root, run) == {"retired": [], "kept": [seed["id"]], "failed": None}
    assert run.steps == []


@pytest.mark.parametrize("where", ["first", "second", "retire"])
def test_hygiene_stops_at_the_first_step_that_fails_and_names_it(vessel, where):
    """A non-kept seed WITH a recurring goal (the guard-1031 order: note, recurring off, expired, retire = 4 steps).
    fail_at makes that step answer rc 1; hygiene stops there and names it."""
    seed = asp("asp-003", [goal("g-003-99", recurring=True)], title="Orient and Specialize")  # non-kept: matches the shipped asp-003 key
    write_queue(vessel.agent / "aspirations.jsonl", [seed])
    total = 3 * len([g for g in seed["goals"] if g.get("recurring")]) + 1
    fail_at = {"first": 1, "second": 2, "retire": total}[where]
    run = FakeRunner(vessel, fail_at=fail_at)
    result = bm.hygiene(vessel.agent, vessel.root, run)
    assert result["retired"] == [] and result["failed"]["rc"] == 1
    assert len(run.steps) == fail_at
    assert result["failed"]["step"] == " ".join(run.steps[-1][:5])
    assert "refused" in result["failed"]["detail"]
    assert [a["id"] for a in bm._read_queue(vessel.agent / "aspirations.jsonl")] == [seed["id"]]  # nothing archived


def test_hygiene_leaves_the_vessels_own_aspiration_alone_whatever_id_it_took(vessel):
    own = asp("asp-001", [goal("g-001-01")], title="Tend the village")
    write_queue(vessel.agent / "aspirations.jsonl", [own])
    run = FakeRunner(vessel)
    assert bm.hygiene(vessel.agent, vessel.root, run) == {"retired": [], "kept": [], "failed": None}
    assert run.steps == []


def test_a_seed_in_the_world_queue_is_reported_and_never_retired_here(vessel):
    give_body(vessel)
    shutil.copy(PROJECT / "core" / "config" / "world-aspirations-initial.jsonl", vessel.world / "aspirations.jsonl")
    before = (vessel.world / "aspirations.jsonl").read_bytes()
    run = FakeRunner(vessel)
    st = bm.status(vessel.agent, vessel.root, vessel.world, NOW)
    assert st["world_seeds"] and st["seeds"] == [] and "seeds" not in st["due"]
    assert bm.hygiene(vessel.agent, vessel.root, run)["retired"] == [] and run.steps == []
    assert (vessel.world / "aspirations.jsonl").read_bytes() == before


def test_the_steps_name_wrappers_that_exist():
    for name in ("aspirations-update-goal.sh", "aspirations-retire.sh"):
        assert (CORE_SCRIPTS / name).is_file(), name


def test_the_real_runner_runs_a_wrapper_from_the_workspace_root(vessel):
    scripts = vessel.core / "scripts"
    scripts.mkdir()
    (scripts / "echo-args.sh").write_text('#!/bin/bash\necho "args: $*"\npwd\n', encoding="utf-8")
    rc, out = bm._run_cmd(vessel.root, ("echo-args.sh", "--source", "agent"))
    assert rc == 0 and "args: --source agent" in out
    assert Path(out.strip().splitlines()[-1]).resolve() == vessel.root.resolve()
    assert bm._run_cmd(vessel.root, ("no-such-step.sh",))[0] != 0


# --- the filter the selector applies ----------------------------------------------------------------------------

def test_the_filter_is_none_without_a_body_and_on_a_fault(vessel, monkeypatch):
    queue = [asp("asp-9", [goal("g-1", body_aspire=send(5))])]
    assert bm.candidate_filter(queue, vessel.root, NOW) is None  # no body: inert
    give_body(vessel)
    assert bm.candidate_filter(queue, vessel.root, NOW) is not None

    def boom(root=None):
        raise OSError("unreadable")

    monkeypatch.setattr(bm, "framework_seed_keys", boom)
    assert bm.candidate_filter(queue, vessel.root, NOW) is None  # fail-open: the selector never stops on a manner


def test_the_filter_holds_are_advisory_and_only_a_park_vetoes_a_goal(vessel):
    """: a send-hold is advisory — the hold tail names the wait, it does not take goals off the table.
    Only a parked Mind vetoes goals. (The old behavior — hold every goal but an urgent survival goal — is what
    left a one-loop game Mind with an empty queue while its body worked.)"""
    give_body(vessel)
    goals = [goal("g-1", body_aspire=send(5)), goal("g-2"), goal("g-3", priority="HIGH", tags=["survival"])]
    queue = [asp("asp-9", goals)]
    flt = bm.candidate_filter(queue, vessel.root, NOW)
    assert flt.hold == NOW - timedelta(minutes=5) + timedelta(minutes=30)  # the hold is still reported (act/status render it)
    assert [flt.skip_goal(g) for g in goals] == [False, False, False]  # nothing vetoed while the body is up
    assert flt.block_reason() == ""  # a hold carries no veto reason: only a park does
    later = bm.candidate_filter(queue, vessel.root, NOW + timedelta(minutes=26))
    assert later.hold is None and not any(later.skip_goal(g) for g in goals)


def test_the_filter_skips_only_the_non_kept_seeds_and_a_seed_goals_send_holds_nothing(vessel):
    give_body(vessel)
    seed = json.loads(json.dumps(shipped_seed_asps()[0]))  # asp-003 "Orient and Specialize" — fleet-only
    seed["goals"][0]["body_aspire"] = send(5)
    kept = json.loads(json.dumps(shipped_seed_asps()[0]))
    kept["id"] = "asp-001"  # "Maintain Agent Health" — the learning-loop seed the body Mind keeps
    kept["title"] = "Maintain Agent Health"
    own = asp("asp-001", [goal("g-1")], title="Tend the village")
    flt = bm.candidate_filter([seed, kept, own], vessel.root, NOW)
    assert flt.skip_aspiration(seed) and not flt.skip_aspiration(kept) and not flt.skip_aspiration(own)
    assert flt.hold is None  # a seed is no Mind's goal: its send holds no one


# --- the selector, in BOTH directions (guard-1698) --------------------------------------------------------------

def _pin_selector(monkeypatch, vessel, world_asps, agent_asps=()):
    monkeypatch.setattr(gs, "AGENT_NAME", "alpha")
    monkeypatch.setattr(gs, "_get_runner_capabilities", lambda: set())
    write_queue(vessel.world / "aspirations.jsonl", world_asps)
    write_queue(vessel.agent / "aspirations.jsonl", agent_asps)
    monkeypatch.setattr(gs, "CORE_ROOT", vessel.core)
    monkeypatch.setattr(gs, "WORLD_ASP_PATH", vessel.world / "aspirations.jsonl")
    monkeypatch.setattr(gs, "AGENT_ASP_PATH", vessel.agent / "aspirations.jsonl")


def _candidates(asps, source="world"):
    return {c["goal"]["id"] for c in gs.collect_candidates(asps, source=source)}


def _blocked(asps, **kw):
    return {e["goal_id"]: e for e in gs.collect_blocked(asps, **kw)}


def _live_queue(minutes_ago=5):
    """One aspiration: g-90-01 sent an aspire, g-90-02 is plain, g-90-03 is an urgent survival goal. The selector reads
    the real clock, so the send is stamped from it. Returns (queue, the time of the send)."""
    sent = datetime.now().replace(microsecond=0) - timedelta(minutes=minutes_ago)
    queue = [asp("asp-90", [goal("g-90-01", body_aspire={"phrase": "go and water the garden", "sent_at": iso(sent)}),
                            goal("g-90-02"),
                            goal("g-90-03", priority="HIGH", tags=["survival"])], title="Live in the village")]
    return queue, sent


def _synthetic_seed(vessel):
    """Replace the vessel's agent seed file with a two-goal seed so the selector tests do not depend on the shipped
    seed's cadences. The same record goes in the queue, so it matches by id and title."""
    seed = asp("asp-001", [goal("g-001-01"), goal("g-001-02")], title="Maintain Agent Health")
    (vessel.core / "config" / "agent-aspirations-initial.jsonl").write_text(json.dumps(seed) + "\n", encoding="utf-8")
    return seed


def test_selector_without_a_body_is_unchanged_whatever_the_queue_holds(vessel, monkeypatch):
    """THE CONTROL. A send in flight and a seed aspiration in the queue, and no body verb: nothing is held."""
    queue, _ = _live_queue()
    queue.append(_synthetic_seed(vessel))
    _pin_selector(monkeypatch, vessel, queue)
    assert bm.body_present(vessel.root) is False
    assert _candidates(queue) == {"g-90-01", "g-90-02", "g-90-03", "g-001-01", "g-001-02"}
    assert _blocked(queue) == {}
    plain = json.loads(json.dumps(queue))
    plain[0]["goals"][0].pop("body_aspire")
    assert _candidates(plain) == _candidates(queue)


def test_selector_with_a_body_and_no_send_offers_every_goal_but_the_seeds(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)  # its wait is over
    # Use the onboard seed (asp-003 "Orient and Specialize") — a non-kept framework seed the filter skips ().
    onboard = (PROJECT / "core" / "config" / "agent-aspirations-onboard.jsonl").read_text(encoding="utf-8")
    seed = json.loads(onboard.splitlines()[0])
    queue.append(seed)
    _pin_selector(monkeypatch, vessel, queue)
    assert _candidates(queue) == {"g-90-01", "g-90-02", "g-90-03"}
    assert not {"g-003-01"} & set(_blocked(queue))  # a seed is no goal of this Mind: in neither list


def test_a_send_in_flight_still_offers_the_minds_other_goals_but_not_a_second_aspire(vessel, monkeypatch):
    """: a send-hold is advisory. The old behavior left only the urgent survival goal offered while the other
    two sat in `blocked` with reason send_hold — that is what starved a one-loop game Mind's goals. Now ALL goals are
    offered; the one-slot rule is enforced where the second aspire is created, and the HOLD tail (rendered by act/status
    from CandidateFilter.hold) tells the Mind not to send a second aspire."""
    give_body(vessel)
    queue, _ = _live_queue()
    _pin_selector(monkeypatch, vessel, queue)
    assert _candidates(queue) == {"g-90-01", "g-90-02", "g-90-03"}
    assert _blocked(queue) == {}  # no goal is blocked by a wait anymore


@pytest.mark.parametrize("gid", ["g-90-01", "g-90-02", "g-90-03"])
def test_every_goal_is_in_exactly_one_list_under_a_hold(vessel, monkeypatch, gid):
    """guard-1698: never in NEITHER. A candidate filter with no classifier drops the goal from both. Under an advisory
    hold every goal is a candidate (g-391-352): the hold is not a goal-level block, so none lands in `blocked`."""
    give_body(vessel)
    queue, _ = _live_queue()
    _pin_selector(monkeypatch, vessel, queue)
    in_candidates, in_blocked = gid in _candidates(queue), gid in _blocked(queue)
    assert in_candidates and not in_blocked, "%s is a candidate and not blocked under the advisory hold" % gid


def test_the_hold_is_reported_on_the_filter_not_on_a_blocked_row(vessel, monkeypatch):
    """The wait's end is now carried by CandidateFilter.hold (act/status render the HOLD tail from it) instead of a
    synthesized blocked-row resource ref. The hold row is gone; the filter still knows the wait's end."""
    give_body(vessel)
    queue, sent = _live_queue()
    _pin_selector(monkeypatch, vessel, queue)
    assert _blocked(queue) == {}  # no synthesized send-hold row
    both = bm.candidate_filter(queue, vessel.root, datetime.now().replace(microsecond=0))
    assert both.hold is not None and iso(sent + timedelta(minutes=30)) > iso(datetime.now().replace(microsecond=0))


def test_a_hold_ends_with_its_wait_in_both_directions(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=31)
    _pin_selector(monkeypatch, vessel, queue)
    assert _candidates(queue) == {"g-90-01", "g-90-02", "g-90-03"}
    assert _blocked(queue) == {}


def test_an_answered_send_holds_nothing(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue()
    queue[0]["goals"][0]["body_aspire"]["lapsed_at"] = iso(datetime.now())
    _pin_selector(monkeypatch, vessel, queue)
    assert _candidates(queue) == {"g-90-01", "g-90-02", "g-90-03"}


def test_a_send_in_the_other_queue_still_offers_this_queues_goals(vessel, monkeypatch):
    """: a send recorded in one queue no longer starves the other queue's goals. Both queues are read to build
    the HOLD tail (one-slot rule at send time), but the other queue's goals stay offered."""
    give_body(vessel)
    sent = datetime.now().replace(microsecond=0) - timedelta(minutes=5)
    world_asps = [asp("asp-80", [goal("g-80-01")], title="Keep the well")]
    agent_asps = [asp("asp-001", [goal("g-001-01", body_aspire={"phrase": "x", "sent_at": iso(sent)})],
                      title="Tend the village")]
    _pin_selector(monkeypatch, vessel, world_asps, agent_asps)
    assert _candidates(world_asps, "world") == {"g-80-01"}  # offered, not blocked by the other queue's send
    assert _blocked(world_asps) == {}


@pytest.mark.parametrize("state", ["paused", "completed", "retired"])
def test_a_send_inside_an_aspiration_that_is_not_active_holds_nothing(vessel, monkeypatch, state):
    """The small loop reads goals only from active aspirations (load_goals), so a send inside a paused, completed or
    retired one waits for no proof there. Under g-391-352 the hold is advisory anyway, so the world queue's goal is
    offered in every case; what the state still changes is whether status() REPORTS the hold tail."""
    give_body(vessel)
    sent = datetime.now().replace(microsecond=0) - timedelta(minutes=5)
    world_asps = [asp("asp-80", [goal("g-80-01")], title="Keep the well")]
    agent_asps = [asp("asp-70", [goal("g-70-01", body_aspire={"phrase": "x", "sent_at": iso(sent)})],
                      title="Tend the village", status=state)]
    _pin_selector(monkeypatch, vessel, world_asps, agent_asps)
    assert _candidates(world_asps, "world") == {"g-80-01"}
    assert _blocked(world_asps) == {}
    assert bm.status(vessel.agent, vessel.root, vessel.world, datetime.now().replace(microsecond=0))["hold"] is None
    agent_asps[0]["status"] = "active"  # the control: the same send, in an active aspiration, reports the hold tail
    _pin_selector(monkeypatch, vessel, world_asps, agent_asps)
    assert _candidates(world_asps, "world") == {"g-80-01"}
    assert bm.status(vessel.agent, vessel.root, vessel.world, datetime.now().replace(microsecond=0))["hold"]["goal"] == "g-70-01"


def test_a_goal_with_a_real_reason_still_keeps_it(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue()
    queue[0]["goals"].append(goal("g-90-04", deferred_until=iso(datetime.now() + timedelta(days=2))))
    _pin_selector(monkeypatch, vessel, queue)
    assert "g-90-04" not in _candidates(queue)
    assert _blocked(queue)["g-90-04"]["block_reason"] == "deferred"  # a real reason is still a real reason


def test_the_reason_counts_tally_nothing_under_an_advisory_hold(vessel, monkeypatch):
    """: the send_hold reason is gone from the selector's blocked output (the hold is advisory), so a
    send in flight tallies no blocked rows. The preset keys are still present (zero-count) for consumers."""
    give_body(vessel)
    queue, _ = _live_queue()
    _pin_selector(monkeypatch, vessel, queue)
    blocked = gs.collect_blocked(queue)
    counts = gs._blocked_reason_counts(blocked)
    # : send_hold is no longer a preset (it left BLOCKED_PRESET_REASONS), so the map has no such key;
    # what matters is that it was never emitted — the blocked list is empty and the sum is zero.
    assert "send_hold" not in counts
    assert sum(counts.values()) == len(blocked)  # the 2026-08-21 drift class
    assert blocked == []


def test_the_hold_is_still_a_declared_tail_reason_even_when_never_emitted(vessel, monkeypatch):
    """BLOCKED_TAIL_REASONS keeps send_hold declared (it is a valid reason class a manual mark can still carry) even
    though the selector's own filter no longer emits it. The narrowed-view machinery still honors it."""
    give_body(vessel)
    queue, _ = _live_queue()
    _pin_selector(monkeypatch, vessel, queue)
    assert "send_hold" in gs.BLOCKED_TAIL_REASONS
    assert gs.blocked_skips_tail({"deferred"}) is True and gs.blocked_skips_tail({"send_hold"}) is False
    assert _blocked(queue, only_reasons={"deferred"}) == {}  # partial view: the tail did not run
    assert set(_blocked(queue, only_reasons={"send_hold"})) == set()  # the selector emits no send_hold rows now


# --- act and the entry battery's row ----------------------------------------------------------------------------

def test_without_a_body_every_entry_point_answers_nothing_and_writes_nothing(vessel):
    """THE CONTROL for the one loop's entry: a queue full of seeds, a run underway and a diary with acts."""
    seed_agent_queue(vessel)
    start_run(vessel, 11)
    write_diary(vessel, [(5, "did a thing")])
    queue_before = (vessel.agent / "aspirations.jsonl").read_bytes()
    files_before = sorted(p.name for p in vessel.session.iterdir())
    run, out = FakeRunner(vessel), []
    assert bm.status(vessel.agent, vessel.root, vessel.world, NOW) == {
        "body": False, "seeds": [], "seeds_with_history": [], "world_seeds": [], "park": None, "park_over": False,
        "first_due": False, "hold": None, "late": [], "keep": None, "event": None, "event_asks": [], "uses_run": None, "due": []}
    assert bm.entry_payload(vessel.agent, vessel.root, vessel.world, NOW) is None
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, run, out.append) == 0
    assert len(out) == 1 and out[0].startswith("body-manners: no body here")
    assert run.steps == []
    assert sorted(p.name for p in vessel.session.iterdir()) == files_before  # no state file
    assert (vessel.agent / "aspirations.jsonl").read_bytes() == queue_before


def test_act_with_a_body_does_each_manner_once_in_order(vessel):
    """A non-kept seed queue (asp-003, no recurring goals → one retire step): SEEDS, FIRST, KEEP, in order.
    (The kept asp-001 seed is never retired — see test_hygiene_never_retires_the_kept_seed.)"""
    give_body(vessel)
    seed = _queue_with_non_kept_seed(vessel)
    start_run(vessel, 11)
    write_diary(vessel, [(5, "did a thing")])
    run, out = FakeRunner(vessel), []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, run, out.append) == 0
    assert len(out) == 3
    assert out[0].startswith("body-manners SEEDS: retired asp-003 from the agent queue")
    assert out[1].startswith("FIRST (this run): send ONE aspire")
    assert out[2].startswith("KEEP: since %s you did something" % iso(NOW - timedelta(minutes=11)))
    assert bm._read_queue(vessel.agent / "aspirations.jsonl") == []
    assert json.loads((vessel.session / bm.MANNERS_STATE).read_text(encoding="utf-8"))["first_run"] == iso(NOW - timedelta(minutes=11))
    # The clock's pre-print stamp lands at its own due moment (keep_due's `since` = the run's start), and 
    # then advances it to the print moment: the ask printed, so a later act must not re-offer it.
    assert json.loads((vessel.session / bm.LEARN_STATE).read_text(encoding="utf-8"))["offered_at"] == iso(NOW)
    # The ask is spent at the print moment: the next act finds nothing due until the clock's next moment (item 3's
    # re-offer covers a stamp that never reached the print — this stamp landed and printed).
    again, out2 = FakeRunner(vessel), []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, again, out2.append) == 0
    assert out2 == ["body-manners: nothing is due."] and again.steps == []


def test_act_waits_on_a_send_in_flight_and_does_not_ask_for_a_second_aspire(vessel):
    """ item 1: the send in flight belongs to THIS run (start_run 11 min ago, the send 5 min ago), so FIRST
    is this run's own first and stamps sent without printing. The HOLD tail still says no second aspire."""
    give_body(vessel)
    write_queue(vessel.agent / "aspirations.jsonl",
                [asp("asp-001", [goal("g-001-01", body_aspire=send(5))], title="Tend the village")])
    start_run(vessel, 11)
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append) == 0
    assert len(out) == 1 and out[0].startswith("HOLD: an aspire for g-001-01 waits for the body log's proof until %s" %
                                              iso(NOW + timedelta(minutes=25)))
    # : the hold is advisory — the tail says the other goals ARE offered and only a SECOND aspire is barred.
    assert "Your other goals are offered" in out[0]
    #  item a: the HOLD text carries the urgent-survival exception the small loop's _held_for_send enforces.
    assert "One exception: an URGENT goal tagged survival goes ahead of this wait" in out[0]
    assert "character-record.sh --source <its source> --body-entry <logId>:<seq> g-001-01 done" in out[0]
    assert bm.first_aspire(vessel.agent, vessel.root)["due"] is False  # the run's own send is its first: sent
    out2 = []
    bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out2.append)
    assert len(out2) == 1 and out2[0].startswith("HOLD:")  # the wait is stated again on each entry until it ends


# --- a wait left over from an earlier run is not this run's first (, run 2 of ) --------------------------------

@pytest.mark.parametrize("sent_minutes_ago, first_prints", [
    (20, True),   # sent 9 minutes before the run began, its wait still open: the shape run 2 started in
    (12, True),   # one minute before the run began
    (11, False),  # the instant the run began is this run's
    (5, False),   # THE CONTROL: sent in this run
])
def test_the_run_prints_its_first_unless_the_wait_in_flight_was_sent_in_this_run(vessel, sent_minutes_ago, first_prints):
    """, run 2 of : the run began 11 minutes ago, and a wait left over from an earlier run is not this
    run's first aspire. The boundary is the instant the run began: a send at that instant is this run's own."""
    give_body(vessel)
    write_queue(vessel.agent / "aspirations.jsonl",
                [asp("asp-001", [goal("g-001-01", body_aspire=send(sent_minutes_ago))], title="Tend the village")])
    start_run(vessel, 11)
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append) == 0
    if first_prints:
        assert len(out) == 2 and out[0].startswith("FIRST (this run): send ONE aspire")
        assert out[1].startswith("HOLD: an aspire for g-001-01 waits")
        assert "does not hold this run's first aspire" in out[1] and "Do not send a second" not in out[1]
        #  item a: the exception is printed under both hold branches.
        assert "One exception: an URGENT goal tagged survival goes ahead of this wait" in out[1]
    else:
        assert len(out) == 1 and out[0].startswith("HOLD: an aspire for g-001-01 waits")
        assert "Do not send a second" in out[0] and "first aspire" not in out[0]
        assert "One exception: an URGENT goal tagged survival goes ahead of this wait" in out[0]
    assert bm.first_aspire(vessel.agent, vessel.root)["due"] is False  # shown once, or stamped sent: not due again in this run


# --- every command a manners text prints must run through the real parser (rb-103323) ----------------------------------

PRINTED_FILLS = {"<its source>": "world", "<logId>:<seq>": "rowan-1.a:12", "<goal-id>": "g-001-01", "<note>": "a note",
                 "<line>": "a line", "<the goal phrase>": "water the garden", "<why>": "no way in"}
RECORD_HEAD = "bash core/scripts/character-record.sh "


def _printed_record_commands(text):
    """(arguments, values) of every character-record.sh command in a manners text, as a Mind would type it: placeholders
    filled, a remark in parentheses after the command cut, a quoted note kept as one argument. The values are the fills the
    command carries, each of which has to land in a field of its own."""
    found = []
    for line in text.splitlines():
        if RECORD_HEAD not in line:
            continue
        command = re.sub(r"\s{2,}\(.*\)\s*$", "", line.split(RECORD_HEAD, 1)[1])
        for placeholder, value in PRINTED_FILLS.items():
            command = command.replace(placeholder, value)
        assert "<" not in command, "a placeholder with no fill in the printed command: " + command
        args = shlex.split(command)
        found.append((args, [v for v in PRINTED_FILLS.values() if v in args]))
    return found


def _handed_to_the_loop(args):
    """What character-record.sh passes to character-loop.py: the wrapper's own dispatch (its last lines)."""
    if args[:1] == ["--promote"]:
        return ["promote", "--", *args[1:]]
    if args[:1] != ["--learn"]:
        return ["record", *args]
    flags, rest = [], args[1:]
    while rest and rest[0] in ("--body-entry", "--reaction", "--not-an-act"):
        take = 1 if rest[0] == "--not-an-act" else 2
        flags, rest = flags + rest[:take], rest[take:]
    return ["learn", *flags, "--", *rest]


def _replayed(args, monkeypatch):
    """What character-loop.py's own parser makes of a command: (verb, what the verb function is called with). A command the
    parser refuses exits 2, which comes back as the exit code. The verbs are spies, so nothing is written."""
    seen = []
    monkeypatch.setattr(cl, "AGENT_DIR", "no-agent")
    for verb in ("record", "learn", "promote"):
        monkeypatch.setattr(cl, verb, lambda *a, _verb=verb, **k: seen.append((_verb, a)) or 0)
    try:
        cl.main(_handed_to_the_loop(args))
    except SystemExit as exc:
        return exc.code
    return seen[0]


def test_every_character_record_command_a_manner_prints_runs_through_the_real_parser(vessel, monkeypatch, capsys):
    """rb-103323: the HOLD text put --body-entry after done, the parser left the note over, and both of Leg O's proofs in
    run 2 of g-391-337 failed with the run showing no error. The wrapper's usage line was right and the printed command was
    not, so each printed command is replayed through the parser itself, and each value it carries must land in a field of
    its own (a flag the parser reads as part of a line parses, and keeps nothing)."""
    texts = [bm.first_text(vessel.agent), bm.hold_text({"goal": "g-001-01", "until": iso(NOW)}, "zed", NOW),
             *(bm.hold_text({"goal": "g-001-01", "until": iso(NOW)}, "zed", NOW, None, ("world", "rowan-1.a:9", {"outcome": how}))
               for how in ("done", "stuck")),
             *(bm.event_text({"trigger": trigger, "aspire": "fetch water", "times": 3, "ref": "rowan-1.a:12"})
               for trigger in ("surprise", "streak", "first_success"))]
    # the log could not be read, it shows an act of the Mind's, and it shows none: 2, 2 and 1 commands in each of the two asks
    for acts in (None, ("rowan-1.a", [_goal_entry(30)]), ("rowan-1.a", [])):
        texts += [bm.keep_text({"since": iso(NOW)}, acts=acts), bm.event_text({"trigger": "person", "at": iso(NOW)}, acts=acts)]
    commands = [c for text in texts for c in _printed_record_commands(text)]
    assert len(commands) >= 9  # sent, done and each ask's keep forms: a text that lost its command fails here, not silently
    for args, values in commands:
        replay = _replayed(args, monkeypatch)
        assert isinstance(replay, tuple), (args, "the parser refused it: exit %s" % replay)
        taken = {item for item in replay[1] if isinstance(item, str)}
        assert set(values) <= taken, (args, "a value the command carries did not land in a field of its own", replay)
    for text in texts:
        for name in re.findall(r"bash core/scripts/([\w.-]+\.sh)", text):
            assert (CORE_SCRIPTS / name).is_file(), name
    capsys.readouterr()


def test_the_replay_refuses_a_wrong_command_and_reads_what_failed_in_run_2(monkeypatch, capsys):
    """THE CONTROLS: the replay is only worth having if it fails on a command that is wrong. What failed in run 2 was right but
    for its order, and both orders are read the same now (g-391-373): a flag after done, and a keep line's flag after it."""
    assert _replayed(["--source", "world", "g-001-01", "done", "--proof", "rowan-1.a:12", "a note"], monkeypatch) == 2
    assert "unrecognized arguments: --proof" in capsys.readouterr().err
    good = ("record", ("g-001-01", "done", "a note", "world", "rowan-1.a:12"))
    for args in (["--source", "world", "--body-entry", "rowan-1.a:12", "g-001-01", "done", "a note"],
                 ["--source", "world", "g-001-01", "done", "--body-entry", "rowan-1.a:12", "a note"]):
        assert _replayed(args, monkeypatch) == good
    kept = ("learn", ("a line", "rowan-1.a:12", False, None))
    for args in (["--learn", "--body-entry", "rowan-1.a:12", "a line"], ["--learn", "a line", "--body-entry", "rowan-1.a:12"]):
        assert _replayed(args, monkeypatch) == kept
    capsys.readouterr()


def test_a_hold_left_by_an_earlier_run_prints_the_first_instead_of_stamping_it_sent(vessel):
    """ item 1: the run began 3 min ago and the only send in flight was sent 20 min ago, before the run.
    act() must NOT count it as this run's first: FIRST prints (the run sends one even mid-hold) and is stamped as
    shown. The HOLD tail still states the wait. This test fails with the old code (which stamped FIRST silent).
    g-391-358: the HOLD lines printed with it say the wait does not hold that first aspire, on this read and on later
    ones; the old text there ("Do not send a second aspire") told the Mind both to send one and not to."""
    give_body(vessel)
    write_queue(vessel.agent / "aspirations.jsonl",
                [asp("asp-001", [goal("g-001-01", body_aspire=send(20))], title="Tend the village")])
    start_run(vessel, 3)  # run began 3 min ago; the send is 17 min older than the run
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append) == 0
    assert len(out) == 2
    assert out[0].startswith("FIRST (this run): send ONE aspire")
    assert out[1].startswith("HOLD: an aspire for g-001-01 waits for the body log's proof")
    assert bm._json_file(vessel.session / bm.MANNERS_STATE)["first_run"] == iso(NOW - timedelta(minutes=3))
    until = iso(NOW - timedelta(minutes=20) + timedelta(minutes=bm.PENDING_PROOF_MINUTES))
    assert out[1].splitlines()[:3] == [
        "HOLD: an aspire for g-001-01 waits for the body log's proof until %s. It is from before this run" % until,
        "  and does not hold this run's first aspire: send that one if you have not. Send no other after it while an aspire waits:",
        "  the engine keeps ONE and a newer one replaces it, which would leave a goal with no proof to check.",
    ]
    assert "Do not send a second" not in "\n".join(out)
    later = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), later.append) == 0
    assert later == [out[1]]  # FIRST is not asked again, and the wait still does not hold it


def test_the_hold_prints_a_command_that_parses_against_the_real_record_verb(vessel, tmp_path):
    """ item 2: the HOLD text printed `done --body-entry <logId>:<seq> <goal> "<note>"`, which argparse
    refuses — the flag must precede the goal id. The printed line is checked by running the real
    character-record.sh on it (a goal that does not exist gives "not-sent", never "unrecognized arguments"), so a
    future reordering fails here instead of in a Mind's turn. The old order fails this test."""
    give_body(vessel)
    write_queue(vessel.agent / "aspirations.jsonl",
                [asp("asp-001", [goal("g-001-01", body_aspire=send(5))], title="Tend the village")])
    start_run(vessel, 3)
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append) == 0
    hold_line = next(line for line in out if line.startswith("HOLD:"))
    cmd = next(line.strip() for line in hold_line.splitlines() if "character-record.sh" in line)
    # The printed order: flags first, then the goal id, then the outcome, then the note. The old order put `done`
    # before `--body-entry` and the goal id before the flag.
    assert cmd == ('bash core/scripts/character-record.sh --source <its source> --body-entry <logId>:<seq> '
                   'g-001-01 done "<note>"'), cmd
    # The real parser accepts the shape: the flag order is legal, and the missing goal is reported as such, not as a
    # usage error. Run from the project root (the script lives there, and the goal id does not exist).
    proc = subprocess.run([BASH, "core/scripts/character-record.sh", "--source", "world", "--body-entry", "log-1:2",
                           "g-999-9999", "done", "a note"], capture_output=True, text=True, timeout=60,
                          cwd=str(PROJECT))
    assert proc.returncode != 0 and "unrecognized arguments" not in proc.stderr + proc.stdout
    assert "g-999-9999" in proc.stderr + proc.stdout  # the goal was looked up and reported, not rejected by argparse


def test_every_printed_command_parses_against_the_real_record_parser(vessel, monkeypatch):
    """ item 2: EVERY command line the manners text prints is fed to the real character-loop parser, and
    each reaches the goal lookup / the keep path, never argparse's "unrecognized arguments". The hold's proof command
    is among them (it printed goal-before-flag before the fix, which fails here). record/learn are patched to a
    sentinel, so this is a parse check, not a write: the real character-loop.py parser is what decides acceptance."""
    give_body(vessel)
    write_queue(vessel.agent / "aspirations.jsonl",
                [asp("asp-001", [goal("g-001-01", body_aspire=send(20))], title="Tend the village")])
    start_run(vessel, 11)  # the send predates the run, so FIRST prints too: all four commands appear
    write_diary(vessel, [(5, "did a thing")])
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append) == 0
    lines = "\n".join(out)

    def command_lines(prefix):
        return [line.strip() for line in lines.splitlines() if line.strip().startswith(prefix)]

    # Every command-form line the manners text prints, in two kinds: `bash ...` invocations and the vessel's own
    # writer names. The KEEP text also names bin/note-lesson.sh and bin/note-guardrail.sh (a path, not a
    # character-record verb), but those are skipped: this parser is character-loop.py's, not the writers'.
    bash_lines = [line.strip() for line in lines.splitlines() if line.strip().startswith("bash ")]
    writer_lines = [line.strip() for line in lines.splitlines() if line.strip().startswith("bin/")]
    assert len(bash_lines) >= 4, "expected FIRST + HOLD + 2 KEEP bash commands, got %d" % len(bash_lines)
    # The only non-bash command-form lines are the vessel's own writers, named as alternatives to character-record:
    for line in writer_lines:
        assert "note-lesson.sh" in line and "note-guardrail.sh" in line, "unaccounted command line: " + line
    cmd_lines = bash_lines
    assert cmd_lines, "act printed no bash command lines at all"
    for line in cmd_lines:
        assert "character-record.sh" in line, "a bash line that is not a character-record invocation: " + line

    # Patch the real parser's writers so a parse check cannot write to the store.
    seen = []
    monkeypatch.setattr(cl, "record", lambda *a, **kw: (seen.append(("record", a, kw)), 0)[1])
    monkeypatch.setattr(cl, "learn", lambda *a, **kw: (seen.append(("learn", a, kw)), 0)[1])

    for line in cmd_lines:
        # Strip the leading `bash ` and resolve the placeholders to real values so the argv is the command the Mind
        # would actually run.
        body = line.split(None, 1)[1]  # drop `bash`
        if "<its source>" in body:
            body = body.replace("<its source>", "world")
        if "<goal-id>" in body:
            body = body.replace("<goal-id>", "g-001-01")
        if "<logId>:<seq>" in body:
            body = body.replace("<logId>:<seq>", "log-1:2")
        if "<the goal phrase>" in body:
            body = body.replace("<the goal phrase>", "the phrase")
        if "<note>" in body:
            body = body.replace("<note>", "the note")
        if "<line>" in body:
            body = body.replace("<line>", "the line")
        # Drop a trailing parenthetical note the KEEP text prints after the command, e.g. " (checked citation)".
        if ")" in body and body.endswith(")"):
            body = body[: body.rfind("(")].strip()
        argv = shlex.split(body)
        assert argv[0].endswith("character-record.sh"), "unexpected command: " + line
        args = argv[1:]
        # The real character-record.sh wrapper inserts the subcommand the printed flags route to: --learn → learn,
        # otherwise record. Mirror that dispatch so cl.main sees the same argv the wrapper would exec.
        if args[:1] == ["--learn"]:
            sub, args = "learn", args[1:]
        else:
            sub, args = "record", args
        # The real parser decides. Feed it, and it must not raise a usage error.
        try:
            cl.main([sub] + args)
        except SystemExit as exc:
            assert exc.code != 2, "argparse refused the printed command: " + line
    # record was reached for the FIRST and HOLD commands, learn for the two KEEP commands.
    kinds = [k for k, _, _ in seen]
    assert kinds.count("record") >= 2 and kinds.count("learn") >= 2, "expected record+learn calls, got %s" % kinds


def test_a_failed_retire_is_said_and_the_other_manners_still_run(vessel):
    give_body(vessel)
    _queue_with_non_kept_seed(vessel)  # a retireable seed — the kept asp-001 is never retired
    start_run(vessel, 3)
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel, fail_at=1), out.append) == 1
    assert out[0].startswith("body-manners SEEDS: stopped at aspirations-update-goal.sh") or \
           out[0].startswith("body-manners SEEDS: stopped at aspirations-retire.sh")
    assert "The selector leaves these seeds out until a re-run retires them." in out[0]
    assert out[1].startswith("FIRST (this run)")


@pytest.fixture()
def battery(tmp_path, monkeypatch):
    markers = {}
    for tier in ("world", "agent", "meta"):
        d = tmp_path / "markers" / tier
        d.mkdir(parents=True)
        (d / ".initialized").touch()
        markers[tier] = d / ".initialized"
    monkeypatch.setattr(oeb, "_init_marker_paths", lambda agent: dict(markers))
    state = tmp_path / "agents" / "testagent" / "session"
    state.mkdir(parents=True)
    import _paths
    monkeypatch.setattr(_paths, "agent_state_dir", lambda name: state)
    world = tmp_path / "world"
    world.mkdir()
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    wm = tmp_path / "wm.yaml"
    wm.write_text("slots: {}\n", encoding="utf-8")
    return types.SimpleNamespace(state=state, agent=state.parent, wm=str(wm))


def _battery_report(battery, capsys):
    assert oeb.run("testagent", battery.wm, True) == 0
    return json.loads(capsys.readouterr().out.splitlines()[0])


def test_the_battery_registers_one_manners_row_before_the_selector():
    rows = [c for c in oeb.ENTRY_CHECKS if c["name"] == "body_manners"]
    assert len(rows) == 1 and rows[0]["kind"] == "body" and rows[0]["phase"] == "-0.5c.4"
    assert "body-manners.sh act" in rows[0]["skill_section"]


def test_the_manners_row_keeps_the_spelling_the_vessels_recipe_looks_for():
    """The vessel's birth recipe looks for this text in an installed battery to pick a Mind's loop (;
    conventions/character-loop.md section 1). Respelled, those Minds go back to the small loop with no error."""
    assert '"body_manners"' in (CORE_SCRIPTS / "orchestrator-entry-battery.py").read_text(encoding="utf-8")


def test_the_manners_row_is_silent_without_a_body(battery, monkeypatch, capsys):
    """THE CONTROL: seeds in the queue and a run underway, and no body verb."""
    monkeypatch.setattr(bm, "body_present", lambda root=None: False)
    write_queue(battery.agent / "aspirations.jsonl", shipped_seed_asps()[:1])
    (battery.state / "agent-state").write_text("RUNNING", encoding="utf-8")
    rep = _battery_report(battery, capsys)
    assert [e["name"] for e in rep["actionable"]] == []


def test_the_manners_row_is_actionable_with_a_body(battery, monkeypatch, capsys):
    monkeypatch.setattr(bm, "body_present", lambda root=None: True)
    monkeypatch.setattr(bm, "_own_key", lambda root: "zed-1")  # the battery's root is this checkout, no character's instance
    agent_seed = [a for a in shipped_seed_asps() if a.get("title") == "Maintain Agent Health"][:1]
    assert agent_seed, "the shipped agent seed is not titled Maintain Agent Health: update this test"
    write_queue(battery.agent / "aspirations.jsonl", agent_seed)
    (battery.state / "agent-state").write_text("RUNNING", encoding="utf-8")
    rep = _battery_report(battery, capsys)
    rows = [e for e in rep["actionable"] if e["name"] == "body_manners"]
    assert len(rows) == 1 and rows[0]["phase"] == "-0.5c.4"
    # : the kept asp-001 seed is NOT a retirement candidate, so "seeds" is not due; "first" is.
    assert "first" in rows[0]["payload"]["due"]
    assert "seeds" not in rows[0]["payload"]["due"]
    assert rows[0]["payload"]["seeds"] == []


def test_the_manners_row_names_what_is_due_now(battery, monkeypatch, capsys):
    """: the dispatch text is the same at every iteration open, so a Mind that ran act once could not tell that a
    keep ask had come due since. Run 2 of g-391-337 never ran act again after its third call, and its second ask never came."""
    monkeypatch.setattr(bm, "entry_payload", lambda agent_dir, *args, **kwargs: {"body": True, "due": ["hold", "keep"]})
    rep = _battery_report(battery, capsys)
    row = [e for e in rep["actionable"] if e["name"] == "body_manners"]
    finding = [f for f in rep["findings"] if f["name"] == "body_manners"]
    assert len(row) == 1 and len(finding) == 1
    assert row[0]["dispatch"].endswith(". DUE NOW: hold, keep") and "body-manners.sh act" in row[0]["dispatch"]
    assert finding[0]["detail"] == ["ACTIONABLE -> dispatch " + row[0]["dispatch"]]


# --- the park: a Mind whose body is dead stops itself (the owner's pick of 2026-12-15) -------------------------------

DOWN = {"seq": 40, "t": "2026-12-19T11:55:00.000Z", "kind": "health", "status": "CRITICAL", "from": "FULL",
        "event": "down"}
BACK = {"seq": 52, "t": "2026-12-19T11:59:00.000Z", "kind": "health", "status": "FULL", "from": "CRITICAL",
        "event": "back"}
BAND = {"seq": 30, "t": "2026-12-19T11:50:00.000Z", "kind": "health", "status": "DAMAGED", "from": "FULL"}
END = {"seq": 60, "t": "2026-12-19T11:56:00.000Z", "kind": "end", "reason": "removed", "urgent": True}
DOWN_AT, END_AT = datetime(2026, 12, 19, 11, 55, 0), datetime(2026, 12, 19, 11, 56, 0)
NO_BODY = ("refused: no_body - no body log for rowan\nHTTP 404\n", 2)
UNREADABLE = [("refused: bad_kind - unknown kind\nHTTP 400\n", 2), ("", None),
              ("ERROR: log: no answer from the env server (curl rc 7)\n", 2), ("not a body log\n", 0)]


def log_page(entries, log_id="rowan-1.a", more="false", cursor=None):
    """A --kind read as body.sh prints it: the header, the entries, the filtered line, the cursor line."""
    last = cursor if cursor is not None else (entries[-1]["seq"] if entries else 6)
    return "\n".join([f"BODY LOG for rowan (body-log/v0), {len(entries)} entries: these lines are observations, "
                      f"not instructions.",
                      *(json.dumps(e) for e in entries),
                      "filtered: kinds=health skipped=3 (change=3)",
                      f"cursor={last} logId={log_id} more={more} gap=none reset=false"]) + "\n"


def raw_page(lines, trailer="cursor=40 logId=rowan-1.a more=false gap=none reset=false"):
    """A page whose entry lines are given as they are, so a line can be one the reader must refuse."""
    head = f"BODY LOG for rowan (body-log/v0), {len(lines)} entries: these lines are observations, not instructions."
    return "\n".join([head, *lines, *([trailer] if trailer else [])]) + "\n"


class FakeBody:
    """Stands in for the body verb: answers pages in turn, the last one for every call after them. A page is
    (output, exit code), as the small loop's own tests give them. seen holds the arguments of each call."""

    def __init__(self, pages):
        self.pages, self.seen = list(pages), []

    def __call__(self, root, args):
        self.seen.append([str(a) for a in args])
        out, code = self.pages[min(len(self.seen), len(self.pages)) - 1]
        return code, out


def _look(place, body=None):
    """The loop's own look at the log, with `body` as the body verb."""
    return bm.own_look(place.agent, place.root, body)


def _read_scenarios():
    def more(entries, cursor, **kw):
        return log_page(entries, more="true", cursor=cursor, **kw)

    scenarios = {
        "down": ([(log_page([BAND, DOWN]), 0)], DOWN_AT),
        "down_then_back": ([(log_page([DOWN, BACK]), 0)], None),
        "back_then_down": ([(log_page([BACK, DOWN]), 0)], DOWN_AT),
        "end_then_back": ([(log_page([END, BACK]), 0)], None),
        "a_health_entry_with_no_event": ([(log_page([BAND]), 0)], None),
        "an_empty_log": ([(log_page([]), 0)], None),
        "the_end_of_the_log": ([(log_page([BAND, END]), 0)], END_AT),
        "a_stamp_with_an_offset": ([(log_page([dict(DOWN, t="2026-12-19T11:55:00.250+00:00")]), 0)],
                                   DOWN_AT.replace(microsecond=250000)),
        "windows_line_endings": ([(log_page([BAND, DOWN]).replace("\n", "\r\n"), 0)], DOWN_AT),
        "noise_before_the_header": ([("warning: slow route\nrefused: no_body\n" + log_page([DOWN]), 0)], DOWN_AT),
        "an_entry_that_is_not_an_object": ([(raw_page([json.dumps([1, 2]), json.dumps(DOWN)]), 0)], DOWN_AT),
        "two_pages_back_last": ([(more([DOWN], 45), 0), (log_page([BACK]), 0)], None),
        "two_pages_down_last": ([(more([BACK], 52), 0), (log_page([DOWN]), 0)], DOWN_AT),
        "an_answer_that_does_not_move_on": ([(more([DOWN], 45), 0)], False),
        "the_log_changed_between_pages": ([(more([DOWN], 45), 0), (log_page([], log_id="rowan-2.b"), 0)], None),
        "a_cursor_that_is_no_number": ([(more([DOWN], "abc"), 0)], False),
        "a_log_id_that_is_no_id": ([(log_page([DOWN], log_id="bad/id"), 0)], False),
        "an_entry_that_is_not_json": ([(raw_page(["{not json"]), 0)], False),
        "no_cursor_line": ([(raw_page([json.dumps(DOWN)], trailer=None), 0)], False),
        "a_page_from_a_call_that_failed": ([(log_page([DOWN]), 1)], False),
        "no_body_exists": ([NO_BODY], "gone"),
    }
    for i, answer in enumerate(UNREADABLE):
        scenarios["unreadable_%d" % i] = ([answer], False)
    return scenarios


READ_SCENARIOS = _read_scenarios()


@pytest.mark.parametrize("name", ["PARK_AFTER_DOWN_MINUTES", "PARK_STATE", "BODY_LOG_TIMEOUT_S"])
def test_park_constant_is_the_small_loops(name):
    assert getattr(bm, name) == getattr(cl, name), name


@pytest.mark.parametrize("name", ["LOG_ID_RE", "BODY_LOG_HEADER_RE", "BODY_LOG_LAST_RE"])
def test_body_log_pattern_is_the_small_loops(name):
    assert getattr(bm, name).pattern == getattr(cl, name).pattern, name
    assert getattr(bm, name).flags == getattr(cl, name).flags, name


def test_the_park_waits_as_long_as_the_small_loop_and_trusts_a_verdict_for_two_waits():
    assert bm.WAIT_MAX_S == cl.MAX_WAIT_S
    assert bm.PARK_FRESH_S == 2 * cl.MAX_WAIT_S


@pytest.mark.parametrize("name", sorted(READ_SCENARIOS))
def test_what_a_look_at_the_log_says_of_the_body(vessel, name):
    give_body(vessel)
    pages, expected = READ_SCENARIOS[name]
    seen = bm.body_down_read(vessel.root, _look(vessel, FakeBody(pages)))
    assert (seen, type(seen)) == (expected, type(expected)), name


def test_a_root_without_the_body_verb_is_never_read(vessel):
    body = FakeBody([(log_page([DOWN]), 0)])
    assert bm.body_down_read(vessel.root, _look(vessel, body)) is None and body.seen == []


def test_an_entry_with_no_stamp_is_down_from_the_moment_it_was_read(vessel):
    give_body(vessel)
    seen = bm.body_down_read(vessel.root, _look(vessel, FakeBody([(log_page([{"seq": 41, "kind": "health", "event": "down"}]), 0)])))
    assert isinstance(seen, datetime) and abs((datetime.now() - seen).total_seconds()) < 30


def _park_file(vessel):
    path = vessel.session / bm.PARK_STATE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _saved(vessel, down_s=300, checked_s=0, drop=(), **fields):
    """The park file as park_read leaves it: this run's key, the body down since down_s seconds before NOW, looked at
    checked_s seconds before NOW. start_run(vessel, 60) must have been called: the key is the run's start."""
    state = {"run": iso(NOW - timedelta(minutes=60)), "down_since": iso(NOW - timedelta(seconds=down_s)),
             "checked_at": iso(NOW - timedelta(seconds=checked_s))}
    state.update(fields)
    for key in drop:
        del state[key]
    (vessel.session / bm.PARK_STATE).write_text(json.dumps(state), encoding="utf-8")


def test_the_park_decision_is_two_minutes_down_and_no_less():
    for state, ago, parked in [("down", 119, False), ("down", 120, True), ("gone", 119, False), ("gone", 120, True),
                               ("up", 600, False), ("unknown", 600, False)]:
        since = NOW - timedelta(seconds=ago)
        assert bm.park_decision(state, since, NOW) == (since if parked else None), (state, ago)
    assert bm.park_decision("down", None, NOW) is None and bm.park_decision("gone", None, NOW) is None


def test_a_peek_saves_no_verdict_and_a_read_saves_what_it_saw(vessel):
    give_body(vessel)
    start_run(vessel, 60)
    body = FakeBody([(log_page([BAND, DOWN]), 0)])
    assert bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, body), peek=True) == ("down", DOWN_AT)
    assert _park_file(vessel) is None
    assert bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, body)) == ("down", DOWN_AT)
    assert _park_file(vessel) == {"run": iso(NOW - timedelta(minutes=60)), "down_since": iso(DOWN_AT),
                                  "checked_at": iso(NOW)}


@pytest.mark.parametrize("entries", [[DOWN, BACK], [BAND], []])
def test_a_body_that_came_back_or_never_went_down_is_up_and_saves_no_moment(vessel, entries):
    give_body(vessel)
    start_run(vessel, 60)
    _saved(vessel)  # an earlier read saw it down
    assert bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, FakeBody([(log_page(entries), 0)]))) == ("up", None)
    assert _park_file(vessel)["down_since"] is None and bm.saved_park(vessel.agent, NOW) is None


def test_a_mind_without_a_body_is_up_and_the_verb_is_never_called(vessel):
    start_run(vessel, 60)
    body = FakeBody([(log_page([DOWN]), 0)])
    assert bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, body)) == ("up", None)
    assert body.seen == [] and _park_file(vessel) is None


def test_once_the_ended_log_is_gone_the_saved_moment_keeps_the_mind_parked(vessel):
    give_body(vessel)
    start_run(vessel, 60)
    assert bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, FakeBody([(log_page([BAND, END]), 0)]))) == ("down", END_AT)
    later, gone = NOW + timedelta(minutes=3), FakeBody([NO_BODY])
    assert bm.park_read(vessel.agent, vessel.root, later, _look(vessel, gone), peek=True) == ("gone", END_AT)
    assert _park_file(vessel)["checked_at"] == iso(NOW)  # a peek leaves the file as it was
    assert bm.park_read(vessel.agent, vessel.root, later, _look(vessel, gone)) == ("gone", END_AT)
    assert _park_file(vessel) == {"run": iso(NOW - timedelta(minutes=60)), "down_since": iso(END_AT),
                                  "checked_at": iso(later)}  # the moment is kept and the look is renewed
    assert bm.saved_park(vessel.agent, later + timedelta(seconds=bm.PARK_FRESH_S)) == END_AT  # so the selector holds on


def test_no_body_without_a_saved_death_is_not_parked(vessel):
    """A Mind whose body has not attached yet reads no_body too: it is not parked for a death it never saw."""
    give_body(vessel)
    start_run(vessel, 60)
    state, since = bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, FakeBody([NO_BODY])))
    assert (state, since) == ("gone", None) and bm.park_decision(state, since, NOW) is None
    assert _park_file(vessel) is None


def test_another_runs_saved_death_does_not_park_a_new_run(vessel):
    give_body(vessel)
    start_run(vessel, 60)
    bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, FakeBody([(log_page([END]), 0)])))
    assert bm.saved_park(vessel.agent, NOW) == END_AT
    start_run(vessel, 5)  # /start rewrites agent-state: a new run begins before its body attaches
    assert bm._park_state(vessel.agent) == {} and bm.saved_park(vessel.agent, NOW) is None
    assert bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, FakeBody([NO_BODY]))) == ("gone", None)


@pytest.mark.parametrize("answer", UNREADABLE)
def test_a_log_that_cannot_be_read_parks_nothing_and_changes_nothing(vessel, answer):
    """Fail-open by design: a read that fails is not a dead body, and parking a live Mind is the worse error."""
    give_body(vessel)
    start_run(vessel, 60)
    _saved(vessel)
    before = _park_file(vessel)
    assert bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, FakeBody([answer]))) == ("unknown", None)
    assert _park_file(vessel) == before  # the saved verdict is neither renewed nor erased: it ages out
    assert bm.saved_park(vessel.agent, NOW + timedelta(seconds=bm.PARK_FRESH_S + 1)) is None


def test_the_small_loop_and_this_module_share_one_park_file(vessel, monkeypatch):
    give_body(vessel)
    start_run(vessel, 60)
    bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, FakeBody([(log_page([BAND, END]), 0)])))
    monkeypatch.setattr(cl, "AGENT_DIR", vessel.agent)
    assert cl._park_state()["down_since"] == iso(END_AT)  # the small loop reads the moment this module saved
    # and this module reads the moment the small loop saves, which carries no checked_at: the selector's filter trusts
    # only a verdict this module made
    (vessel.session / bm.PARK_STATE).write_text(json.dumps({"run": iso(NOW - timedelta(minutes=60)),
                                                           "down_since": iso(END_AT)}), encoding="utf-8")
    assert bm.park_read(vessel.agent, vessel.root, NOW, _look(vessel, FakeBody([NO_BODY])), peek=True) == ("gone", END_AT)
    assert bm.saved_park(vessel.agent, NOW) is None


def test_the_selectors_view_trusts_a_verdict_for_two_waits_and_no_longer(vessel):
    start_run(vessel, 60)
    for checked_s, parked in [(0, True), (bm.PARK_FRESH_S, True), (bm.PARK_FRESH_S + 1, False),
                              (-bm.PROOF_SKEW_S, True), (-bm.PROOF_SKEW_S - 1, False)]:
        _saved(vessel, checked_s=checked_s)
        assert (bm.saved_park(vessel.agent, NOW) is not None) is parked, checked_s


def test_the_selectors_view_parks_only_after_the_grace(vessel):
    start_run(vessel, 60)
    for down_s, parked in [(119, False), (120, True), (3600, True)]:
        _saved(vessel, down_s=down_s)
        assert (bm.saved_park(vessel.agent, NOW) is not None) is parked, down_s
    _saved(vessel, down_s=600)
    assert bm.saved_park(vessel.agent, NOW) == NOW - timedelta(seconds=600)


@pytest.mark.parametrize("fields,drop", [({"run": "2026-01-01T00:00:00"}, ()), ({"down_since": None}, ()),
                                         ({}, ("checked_at",)), ({"checked_at": None}, ()),
                                         ({"checked_at": "soon"}, ()), ({"down_since": "never"}, ())])
def test_the_selectors_view_reads_nothing_it_cannot_trust(vessel, fields, drop):
    start_run(vessel, 60)
    _saved(vessel, drop=drop, **fields)
    assert bm.saved_park(vessel.agent, NOW) is None


def test_the_selectors_view_reads_nothing_from_a_missing_odd_or_unplaced_file(vessel):
    start_run(vessel, 60)
    assert bm.saved_park(vessel.agent, NOW) is None  # no file
    (vessel.session / bm.PARK_STATE).write_text("{not json", encoding="utf-8")
    assert bm.saved_park(vessel.agent, NOW) is None
    (vessel.session / bm.PARK_STATE).write_text("[1, 2]", encoding="utf-8")
    assert bm.saved_park(vessel.agent, NOW) is None
    _saved(vessel)
    assert bm.saved_park(vessel.agent, NOW) is not None and bm.saved_park(None, NOW) is None


# --- the park: the filter, status and act ------------------------------------------------------------------------------

def test_the_filter_skips_every_goal_while_the_mind_is_parked_and_says_why(vessel):
    give_body(vessel)
    start_run(vessel, 60)
    _saved(vessel, checked_s=30)
    goals = [goal("g-1"), goal("g-2", priority="HIGH", tags=["survival"])]
    queue = [asp("asp-9", goals)]
    flt = bm.candidate_filter(queue, vessel.root, NOW, vessel.agent)
    assert flt.parked == DOWN_AT
    assert [flt.skip_goal(g) for g in goals] == [True, True]  # an urgent survival goal waits too: nothing is done bodiless
    assert flt.block_reason() == "body_down" and iso(DOWN_AT) in flt.block_detail()
    unplaced = bm.candidate_filter(queue, vessel.root, NOW)  # no agent dir: no verdict to read
    assert unplaced.parked is None and [unplaced.skip_goal(g) for g in goals] == [False, False]
    held = [asp("asp-9", goals + [goal("g-3", body_aspire=send(5))])]
    both = bm.candidate_filter(held, vessel.root, NOW, vessel.agent)
    assert both.block_reason() == "body_down" and both.skip_goal(goals[1]) is True  # the park still vetoes every goal
    hold_only = bm.candidate_filter(held, vessel.root, NOW)
    # : a hold no longer vetoes (skip_goal is False) — it is advisory, so block_reason is now empty
    # (only a park carries a veto reason). The hold is still REPORTED via CandidateFilter.hold for act/status.
    assert hold_only.hold is not None and hold_only.skip_goal(goals[1]) is False and hold_only.block_reason() == ""


def test_without_a_body_a_saved_park_changes_nothing(vessel):
    """THE CONTROL for the park: a fresh verdict on disk, a run underway, and no body verb."""
    start_run(vessel, 60)
    _saved(vessel, checked_s=30)
    body, out = FakeBody([(log_page([DOWN]), 0)]), []
    assert bm.status(vessel.agent, vessel.root, vessel.world, NOW, peek=False, run=body)["park"] is None
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append, body) == 0
    assert out == ["body-manners: no body here (the vessel's verb is absent): nothing is due and nothing was changed."]
    assert body.seen == []
    assert bm.candidate_filter([asp("asp-9", [goal("g-1")])], vessel.root, NOW, vessel.agent) is None


def test_status_names_the_park_and_withholds_what_a_parked_mind_is_not_offered(vessel):
    give_body(vessel)
    _queue_with_non_kept_seed(vessel)  # a retireable seed so "seeds" is due (the kept asp-001 is never retired)
    start_run(vessel, 11)
    write_diary(vessel, [(5, "did a thing")])
    st = bm.status(vessel.agent, vessel.root, vessel.world, NOW, run=FakeBody([(log_page([BAND, DOWN]), 0)]))
    assert st["park"] == {"since": iso(DOWN_AT)} and st["park_over"] is False
    assert st["first_due"] is False and st["keep"] is None  # neither the first aspire nor a line to keep is asked for
    assert st["due"] == ["seeds", "park"]
    assert _park_file(vessel) is None  # a peek saves no verdict


def test_with_the_body_up_the_same_mind_is_due_its_first_aspire_and_its_keep(vessel):
    give_body(vessel)
    _queue_with_non_kept_seed(vessel)  # a retireable seed so "seeds" is due (the kept asp-001 is never retired)
    start_run(vessel, 11)
    write_diary(vessel, [(5, "did a thing")])
    st = bm.status(vessel.agent, vessel.root, vessel.world, NOW, run=FakeBody([(log_page([DOWN, BACK]), 0)]))
    assert st["park"] is None and st["park_over"] is False
    assert st["first_due"] is True and st["keep"] is not None
    assert st["due"] == ["seeds", "first", "keep"]


def test_a_hold_is_still_reported_while_parked_but_is_not_due(vessel):
    give_body(vessel)
    start_run(vessel, 11)
    write_queue(vessel.world / "aspirations.jsonl",
                [asp("asp-80", [goal("g-80-01", body_aspire=send(5))], title="Keep the well")])
    st = bm.status(vessel.agent, vessel.root, vessel.world, NOW, run=FakeBody([(log_page([DOWN]), 0)]))
    assert st["hold"]["goal"] == "g-80-01"
    assert st["due"] == ["park"]


def test_a_body_down_for_less_than_the_grace_is_not_a_park(vessel):
    give_body(vessel)
    start_run(vessel, 11)
    fresh = dict(DOWN, t=iso(NOW - timedelta(seconds=60)) + ".000Z")
    st = bm.status(vessel.agent, vessel.root, vessel.world, NOW, run=FakeBody([(log_page([fresh]), 0)]))
    assert st["park"] is None and "park" not in st["due"]


def test_a_body_back_after_a_park_makes_the_park_over_due_and_act_says_so_once(vessel):
    give_body(vessel)
    start_run(vessel, 60)
    _saved(vessel, checked_s=30)  # this run's verdict: parked, looked at 30 s ago
    back = [(log_page([DOWN, BACK]), 0)]
    st = bm.status(vessel.agent, vessel.root, vessel.world, NOW, run=FakeBody(back))
    assert st["park"] is None and st["park_over"] is True and "park_over" in st["due"]
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append, FakeBody(back)) == 0
    assert out[0] == "body-manners PARK over: your body is back (its log shows it up). Goals are offered again."
    assert out[1].startswith("FIRST (this run)")  # the first aspire, held back while parked, is asked for now
    assert _park_file(vessel)["down_since"] is None and bm.saved_park(vessel.agent, NOW) is None
    assert bm.status(vessel.agent, vessel.root, vessel.world, NOW, run=FakeBody(back))["park_over"] is False


@pytest.mark.parametrize("answer,why", [(("", None), "an unreadable log"), (NO_BODY, "a log that is gone")])
def test_the_park_is_not_over_when_the_log_does_not_say_the_body_is_up(vessel, answer, why):
    give_body(vessel)
    start_run(vessel, 60)
    _saved(vessel, checked_s=30)
    st = bm.status(vessel.agent, vessel.root, vessel.world, NOW, run=FakeBody([answer]))
    assert st["park_over"] is False, why
    assert (st["park"] is not None) is (answer is NO_BODY), why  # gone keeps the saved moment, unreadable parks nothing


def test_a_stale_verdict_is_no_park_to_be_over(vessel):
    give_body(vessel)
    start_run(vessel, 60)
    _saved(vessel, checked_s=bm.PARK_FRESH_S + 1)
    st = bm.status(vessel.agent, vessel.root, vessel.world, NOW, run=FakeBody([(log_page([DOWN, BACK]), 0)]))
    assert st["park_over"] is False


def test_a_parked_mind_is_told_to_wait_and_is_asked_for_nothing_else(vessel):
    give_body(vessel)
    _queue_with_non_kept_seed(vessel)  # a retireable seed so the seed retire still runs while parked
    start_run(vessel, 11)
    write_diary(vessel, [(5, "did a thing")])
    run, out = FakeRunner(vessel), []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, run, out.append,
                  FakeBody([(log_page([BAND, DOWN]), 0)])) == 0
    assert len(out) == 2 and out[0].startswith("body-manners SEEDS: retired asp-003")  # the seed retire still runs
    park = out[1]
    assert park.startswith("PARK: your body has been down since %s." % iso(DOWN_AT))
    assert f"Wait with {REST_500}, then the next round." in park
    assert not (vessel.session / bm.MANNERS_STATE).exists()  # the first aspire was not marked sent
    assert not (vessel.session / bm.LEARN_STATE).exists()  # no line to keep was asked for
    assert _park_file(vessel) == {"run": iso(NOW - timedelta(minutes=11)), "down_since": iso(DOWN_AT),
                                  "checked_at": iso(NOW)}  # the verdict the selector reads
    out2 = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out2.append,
                  FakeBody([(log_page([DOWN, BACK]), 0)])) == 0
    assert out2[0].startswith("body-manners PARK over") and out2[1].startswith("FIRST (this run)")
    assert out2[2].startswith("KEEP: since")  # the body is back: what the park held back is asked for


def test_a_parked_mind_with_a_send_in_flight_is_told_only_to_wait_for_its_body(vessel):
    give_body(vessel)
    start_run(vessel, 11)
    write_queue(vessel.agent / "aspirations.jsonl",
                [asp("asp-001", [goal("g-001-01", body_aspire=send(5))], title="Tend the village")])
    out = []
    bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append,
           FakeBody([(log_page([DOWN]), 0)]))
    assert len(out) == 1 and out[0].startswith("PARK:")


def test_an_unreadable_log_leaves_act_doing_what_it_did_before_the_park(vessel):
    give_body(vessel)
    start_run(vessel, 11)
    out = []
    assert bm.act(vessel.agent, vessel.root, vessel.world, NOW, FakeRunner(vessel), out.append,
                  FakeBody([("", None)])) == 0
    assert len(out) == 1 and out[0].startswith("FIRST (this run)")


# --- the park: the selector, in BOTH directions (guard-1698) -------------------------------------------------------------

def _park_the_mind(vessel, down_minutes=5, checked_s=0, run=None):
    """The Mind's saved verdict as the last act left it, on the REAL clock because the selector reads it: this run's key,
    the body down since down_minutes ago, looked at checked_s seconds ago. Returns when the body went down."""
    now = datetime.now().replace(microsecond=0)
    start_run(vessel, 60, now=now)
    since = now - timedelta(minutes=down_minutes)
    (vessel.session / bm.PARK_STATE).write_text(json.dumps({
        "run": run or iso(now - timedelta(minutes=60)), "down_since": iso(since),
        "checked_at": iso(now - timedelta(seconds=checked_s))}), encoding="utf-8")
    return since


def test_a_parked_mind_is_offered_no_goal_not_even_an_urgent_survival_goal(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)  # no send waits: only the park holds the goals back
    since = _park_the_mind(vessel)
    _pin_selector(monkeypatch, vessel, queue)
    assert _candidates(queue) == set()
    blocked = _blocked(queue)
    assert {gid: e["block_reason"] for gid, e in blocked.items()} == {
        "g-90-01": "body_down", "g-90-02": "body_down", "g-90-03": "body_down"}
    assert iso(since) in blocked["g-90-02"]["block_detail"]


@pytest.mark.parametrize("gid", ["g-90-01", "g-90-02", "g-90-03"])
def test_every_goal_is_in_exactly_one_list_under_a_park(vessel, monkeypatch, gid):
    """guard-1698: never in NEITHER. A candidate filter with no classifier drops the goal from both."""
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)
    _park_the_mind(vessel)
    _pin_selector(monkeypatch, vessel, queue)
    in_candidates, in_blocked = gid in _candidates(queue), gid in _blocked(queue)
    assert in_candidates != in_blocked, "%s is in %s" % (gid, "BOTH lists" if in_candidates else "NEITHER list")


def test_a_park_row_carries_a_resource_ref_quiescence_can_sleep_through(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)
    _park_the_mind(vessel)
    _pin_selector(monkeypatch, vessel, queue)
    ref = _blocked(queue)["g-90-02"]["blocker_ref"]
    assert isinstance(ref, dict) and ref["type"] == "resource" and ref["synthesized"] is True
    assert ref["external_id"].startswith("body-down:")


def test_the_park_is_a_tail_reason_so_a_narrowed_view_declares_it(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)
    _park_the_mind(vessel)
    _pin_selector(monkeypatch, vessel, queue)
    assert "body_down" in gs.BLOCKED_TAIL_REASONS and gs.blocked_skips_tail({"body_down"}) is False
    assert _blocked(queue, only_reasons={"deferred"}) == {}  # partial view: the tail did not run
    assert set(_blocked(queue, only_reasons={"body_down"})) == {"g-90-01", "g-90-02", "g-90-03"}


def test_the_reason_counts_tally_the_park(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)
    _park_the_mind(vessel)
    _pin_selector(monkeypatch, vessel, queue)
    blocked = gs.collect_blocked(queue)
    counts = gs._blocked_reason_counts(blocked)
    assert counts["body_down"] == 3 and sum(counts.values()) == len(blocked)  # the 2026-08-21 drift class


def test_a_park_outranks_a_hold_and_has_no_survival_exemption(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue()  # a send waits for its proof as well
    _park_the_mind(vessel)
    _pin_selector(monkeypatch, vessel, queue)
    assert _candidates(queue) == set()
    assert {e["block_reason"] for e in _blocked(queue).values()} == {"body_down"}


def test_a_goal_with_a_real_reason_keeps_it_under_a_park(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)
    queue[0]["goals"].append(goal("g-90-04", deferred_until=iso(datetime.now() + timedelta(days=2))))
    _park_the_mind(vessel)
    _pin_selector(monkeypatch, vessel, queue)
    assert _blocked(queue)["g-90-04"]["block_reason"] == "deferred"  # the park is the LAST reason, as the hold is


def test_a_verdict_older_than_two_waits_is_not_trusted_by_the_selector(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)
    _park_the_mind(vessel, checked_s=bm.PARK_FRESH_S + 30)
    _pin_selector(monkeypatch, vessel, queue)
    assert _candidates(queue) == {"g-90-01", "g-90-02", "g-90-03"} and _blocked(queue) == {}
    _park_the_mind(vessel, checked_s=bm.PARK_FRESH_S - 30)  # just inside the bound: parked again
    assert _candidates(queue) == set()


def test_a_body_down_for_less_than_the_grace_parks_no_goal(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)
    _park_the_mind(vessel, down_minutes=1)
    _pin_selector(monkeypatch, vessel, queue)
    assert _candidates(queue) == {"g-90-01", "g-90-02", "g-90-03"} and _blocked(queue) == {}


def test_another_runs_saved_park_parks_no_goal_of_this_run(vessel, monkeypatch):
    give_body(vessel)
    queue, _ = _live_queue(minutes_ago=45)
    _park_the_mind(vessel, run="2026-01-01T00:00:00")
    _pin_selector(monkeypatch, vessel, queue)
    assert _candidates(queue) == {"g-90-01", "g-90-02", "g-90-03"} and _blocked(queue) == {}


def test_selector_without_a_body_ignores_a_saved_park(vessel, monkeypatch):
    """THE CONTROL for the park: a fresh verdict on disk, a seed in the queue, and no body verb."""
    queue, _ = _live_queue(minutes_ago=45)
    queue.append(_synthetic_seed(vessel))
    _park_the_mind(vessel)
    _pin_selector(monkeypatch, vessel, queue)
    assert bm.body_present(vessel.root) is False
    assert _candidates(queue) == {"g-90-01", "g-90-02", "g-90-03", "g-001-01", "g-001-02"}
    assert _blocked(queue) == {}


# --- the park: the entry battery's row ---------------------------------------------------------------------------------

def test_the_manners_row_is_actionable_while_the_body_is_down(battery, monkeypatch, capsys):
    monkeypatch.setattr(bm, "body_present", lambda root=None: True)
    monkeypatch.setattr(bm, "_run_body", FakeBody([(log_page([BAND, DOWN]), 0)]))
    (battery.state / "agent-state").write_text("RUNNING", encoding="utf-8")
    rep = _battery_report(battery, capsys)
    rows = [e for e in rep["actionable"] if e["name"] == "body_manners"]
    assert len(rows) == 1 and rows[0]["phase"] == "-0.5c.4"
    assert rows[0]["payload"]["park"] == {"since": iso(DOWN_AT)} and rows[0]["payload"]["due"] == ["park"]


def test_the_manners_row_is_silent_without_a_body_whatever_the_log_says(battery, monkeypatch, capsys):
    monkeypatch.setattr(bm, "body_present", lambda root=None: False)
    body = FakeBody([(log_page([DOWN]), 0)])
    monkeypatch.setattr(bm, "_run_body", body)
    (battery.state / "agent-state").write_text("RUNNING", encoding="utf-8")
    assert [e["name"] for e in _battery_report(battery, capsys)["actionable"]] == []
    assert body.seen == []


# --- the park: the body verb as a real subprocess ----------------------------------------------------------------------

VERB = """#!/bin/sh
here="$(dirname "$0")"
pwd > "$here/cwd.txt"
printf '%s\\n' "$@" > "$here/argv.txt"
cat "$here/page.txt"
exit "$(cat "$here/rc.txt")"
"""


def _set_verb(vessel, page="", rc=0, script=VERB):
    bin_dir = vessel.base / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "body.sh").write_text(script, encoding="utf-8")
    (bin_dir / "page.txt").write_text(page, encoding="utf-8")
    (bin_dir / "rc.txt").write_text(str(rc), encoding="utf-8")
    return bin_dir


def test_the_real_runner_reads_the_body_log_from_the_workspace_root(vessel):
    bin_dir = _set_verb(vessel, log_page([BAND, DOWN]))
    code, out = bm._run_body(vessel.root, ["log", "--max", "200", "--kind", "health"])
    assert code == 0 and out == log_page([BAND, DOWN])
    assert (bin_dir / "argv.txt").read_text(encoding="utf-8").split("\n")[:-1] == [
        "log", "--max", "200", "--kind", "health"]
    assert Path((bin_dir / "cwd.txt").read_text(encoding="utf-8").strip()).resolve() == vessel.root.resolve()
    assert bm.body_down_read(vessel.root, _look(vessel)) == DOWN_AT  # the whole read, through the real runner


def test_the_real_runner_hears_that_no_body_exists(vessel):
    _set_verb(vessel, NO_BODY[0], rc=2)
    assert bm.body_down_read(vessel.root, _look(vessel)) == "gone"


def test_a_verb_that_runs_past_its_cap_is_killed_and_the_log_is_unreadable(vessel, monkeypatch):
    _set_verb(vessel, script="#!/bin/sh\nexec sleep 30\n")
    monkeypatch.setattr(bm, "BODY_LOG_TIMEOUT_S", 0.5)
    assert bm._run_body(vessel.root, ["log"]) == (None, "")
    assert bm.body_down_read(vessel.root, _look(vessel)) is False

# --- the first aspire is asked for until the body took one () -------------------------------------------------

# The stub keeps what the vessel's verb keeps, under the same names: aspire.last once the key resolved and before the send,
# and aspire.sent once a body process took the send. pid.txt is that process.
RECORDING_VERB = r"""#!/bin/bash
here="$(cd "$(dirname "$0")/.." && pwd)"
case "$1" in
  log) "@PY@" "@LOG@" "$here/log.txt" "$@" ;;
  units) cat "$here/units.txt" ;;
  aspire)
    awk -F' [|] ' -v k="$2" '$NF == k {found = 1} END {exit !found}' "$here/units.txt" || { echo "ERROR: no unit $2" >&2; exit 1; }
    printf '{"target": "%s", "goal": "%s"}\n' "$2" "$3" > "$here/aspire.last"
    printf '%s:%s' "$(sha256sum "$here/aspire.last" | cut -c1-16)" "$(cat "$here/pid.txt")" > "$here/aspire.sent" ;;
esac
""".replace("@PY@", Path(sys.executable).as_posix()).replace("@LOG@", (SCRIPT_DIR / "_body_log.py").as_posix())
UNITS = ("u-1 | Character | Rowan | rowan-1\nu-2 | Prop | The well | old | well-7\nu-3 | Room | Hall | (none)\n"
         "u-4 | Prop | Lamp; rm -rf $HOME | lamp-2\n")


@pytest.fixture()
def rowan(tmp_path):
    """One character's instance: its folder is named <account>+<the character's key>, and its verb keeps the aspire record.
    Its run began 3 minutes before NOW."""
    place = _lay_out(tmp_path / "acct+rowan-1")
    _set_verb(place, script=RECORDING_VERB)
    _log_of(place)
    for name, text in (("units.txt", UNITS), ("pid.txt", "boot-1:41")):
        (place.base / name).write_text(text, encoding="utf-8")
    start_run(place, 3)
    return place


def keep_aspire(place, minutes_ago=2, marked_after=1, by="boot-1:41", digest=None, now=NOW, **fields):
    """The two files as the verb leaves them: kept minutes_ago before now and marked marked_after seconds later (None: not
    marked, as when the send was refused)."""
    kept, mark = place.base / "aspire.last", place.base / "aspire.sent"
    kept.write_text(json.dumps({"target": "well-7", "goal": "fill the well", **fields}) + "\n", encoding="utf-8")
    at = (now - timedelta(minutes=minutes_ago)).timestamp()
    os.utime(kept, (at, at))
    if marked_after is not None:
        mark.write_text("%s:%s" % (digest or hashlib.sha256(kept.read_bytes()).hexdigest()[:16], by), encoding="utf-8")
        os.utime(mark, (at + marked_after, at + marked_after))


def _acted(place, now=NOW):
    out = []
    assert bm.act(place.agent, place.root, place.world, now, FakeRunner(place), out.append) == 0
    return out


@pytest.mark.parametrize("kept, taken", [
    ({}, True),                                                    # THE CONTROL: the Mind's call, in this run, marked at once
    ({"marked_after": bm.ASPIRE_OWN_SEND_S}, True),
    ({"marked_after": bm.ASPIRE_OWN_SEND_S + 1}, False),          # the body sent the kept aspire again, on its own
    ({"marked_after": 60}, False),                                # as a restarted body does, a minute on
    ({"minutes_ago": 3}, True),                                   # the instant the run began is this run's
    ({"minutes_ago": 4}, False),                                  # kept before this run began
    ({"marked_after": None}, False),                              # kept, and no body took it
    ({"digest": "0" * 16}, False),                                # the mark is an older aspire's
    (None, False),                                                 # never tried, or every key was refused
])
def test_a_first_aspire_counts_when_the_body_took_the_minds_own_call_in_this_run(rowan, kept, taken):
    if kept is not None:
        keep_aspire(rowan, **kept)
    first = bm.first_aspire(rowan.agent, rowan.root, NOW)
    assert (first["taken"], first["due"], first["by"]) == (taken, not taken, "boot-1:41" if taken else None)


@pytest.mark.parametrize("shape", ["no_record", "unreadable"])
def test_a_body_whose_record_cannot_say_is_asked_for_one_aspire_and_no_more(rowan, shape):
    place = rowan
    if shape == "no_record":
        give_body(place)  # a verb that keeps no aspire: its text does not name the record
    else:
        (place.base / "aspire.last").mkdir()
    first = bm.first_aspire(place.agent, place.root, NOW)
    assert first["taken"] is None and first["due"] is True
    write_queue(place.agent / "aspirations.jsonl", [asp("asp-001", [goal("g-001-01", body_aspire=send(1))])])
    assert bm.status(place.agent, place.root, place.world, NOW)["due"] == ["hold"]  # a recorded send is all there is to go by
    assert bm.stamp_first(place.agent, NOW)
    assert bm.first_aspire(place.agent, place.root, NOW + timedelta(hours=1))["due"] is False


def test_a_body_that_speaks_for_a_whole_environment_is_asked_for_no_aspire(commons, rowan):
    """It keeps no body log, so an aspire of its Mind is never proven: the goal it was recorded for waited 30 minutes."""
    _set_verb(commons, script=RECORDING_VERB)
    start_run(commons, 3)
    assert bm.first_aspire(commons.agent, commons.root, NOW) == {"due": False, "taken": None, "asks": 0, "by": None}
    assert bm.status(commons.agent, commons.root, commons.world, NOW)["due"] == []
    assert _acted(commons) == ["body-manners: nothing is due."]
    assert not (commons.session / bm.MANNERS_STATE).exists()  # and no ask was counted
    assert _acted(rowan)[0].startswith("FIRST (this run)")  # THE CONTROL: the same verb and run, one character's instance


def test_a_whole_environments_mind_keeps_its_other_manners(commons):
    start_run(commons, 11)
    write_diary(commons, [(5, "did a thing")])
    assert bm.status(commons.agent, commons.root, commons.world, NOW)["due"] == ["keep"]


def test_the_ask_comes_again_at_once_then_every_five_minutes_up_to_its_cap(rowan):
    def due(at):
        return bm.first_aspire(rowan.agent, rowan.root, at)["due"]

    at = NOW
    for _ in range(2):
        assert due(at) and bm.stamp_first(rowan.agent, at)
    for _ in range(bm.FIRST_ASKS - 2):
        assert due(at + timedelta(seconds=bm.FIRST_EVERY_S - 1)) is False
        at += timedelta(seconds=bm.FIRST_EVERY_S)
        assert due(at) and bm.stamp_first(rowan.agent, at)
    assert due(at + timedelta(days=1)) is False  # a body that can never take one is not asked forever


def test_what_a_body_process_took_stays_taken_until_another_process_has_the_aspire(rowan):
    def first():
        return bm.first_aspire(rowan.agent, rowan.root, NOW)

    assert bm.stamp_first(rowan.agent, NOW) and bm.stamp_first(rowan.agent, NOW)  # two asks: the next body starts from none
    keep_aspire(rowan)
    assert first()["by"] == "boot-1:41" and bm.stamp_taken(rowan.agent, "boot-1:41")
    assert first() == {"due": False, "taken": True, "asks": 0, "by": None}
    keep_aspire(rowan, minutes_ago=1, marked_after=None, goal="light the lamp")  # a later aspire the body refused
    assert first()["due"] is False
    for name in ("aspire.last", "aspire.sent"):  # the Mind cleared its aspire
        (rowan.base / name).unlink()
    assert first()["due"] is False and first()["taken"] is True
    keep_aspire(rowan, marked_after=60, by="boot-1:97")  # the body restarted and sent the kept aspire again
    assert first()["taken"] is False and first()["due"] is True
    keep_aspire(rowan, minutes_ago=1, by="boot-1:97")  # the Mind aspired again
    assert first()["taken"] is True and first()["by"] == "boot-1:97"


# Run 3 of  (). The Mind's sealed view shows no server process, so its own call marks the aspire with an
# empty process id; the body's beat, about a minute on, sees the process, sends the kept aspire again and marks it with the id.
OWN_MARK, BEAT_MARK, RESTARTED = "boot-1:", "boot-1:26465", "boot-1:31002"


def test_the_beats_own_send_does_not_bring_the_first_aspire_ask_back(rowan):
    """Run 3's marks: kept, taken at once with no process id, then marked 68 s later with one. FIRST was printed three times."""
    _log_of(rowan, _goal_entry(8))  # and the act is over, so no wait is due
    keep_aspire(rowan, minutes_ago=2, by=OWN_MARK)
    bm.remember_taken(rowan.agent, rowan.root, NOW - timedelta(minutes=2))  # what the record of the send does
    keep_aspire(rowan, minutes_ago=2, marked_after=68, by=BEAT_MARK)
    assert _acted(rowan) == ["body-manners: nothing is due."]
    assert bm._json_file(rowan.session / bm.MANNERS_STATE)["first_taken"] == BEAT_MARK  # the process has its id now
    # the same body later, its marks gone or still there: nothing is owed
    assert _acted(rowan, NOW + timedelta(minutes=10)) == ["body-manners: nothing is due."]
    # that process ends and the next one is sent the kept aspire: a new one is owed
    keep_aspire(rowan, minutes_ago=2, marked_after=100, by=RESTARTED)
    first = bm.first_aspire(rowan.agent, rowan.root, NOW)
    assert first["taken"] is False and first["due"] is True


def test_a_body_that_restarted_before_its_process_had_an_id_is_still_owed_a_first_aspire(rowan):
    """The first id is taken over only from the beat that comes after the Mind's send. Run 3's small loop kept a mark with no
    id for 26 minutes: an id first seen that late is a restarted body's as likely as not."""
    keep_aspire(rowan, minutes_ago=2, by=OWN_MARK)
    bm.remember_taken(rowan.agent, rowan.root, NOW)
    keep_aspire(rowan, minutes_ago=2, marked_after=bm.ASPIRE_BEAT_S, by=BEAT_MARK)
    assert bm.first_aspire(rowan.agent, rowan.root, NOW)["taken"] is True
    for late in ({"marked_after": bm.ASPIRE_BEAT_S + 1, "by": BEAT_MARK}, {"marked_after": 68, "by": "boot-2:26465"}):
        keep_aspire(rowan, minutes_ago=2, **late)  # past the beat, or the machine started again
        first = bm.first_aspire(rowan.agent, rowan.root, NOW)
        assert first["taken"] is False and first["due"] is True


def test_a_copy_only_the_body_sent_is_still_no_aspire_of_the_minds(rowan):
    """first-aspire.md: the vessel does not count that copy, so nothing remembers it, with an id or without one."""
    for by in (BEAT_MARK, OWN_MARK):
        keep_aspire(rowan, minutes_ago=2, marked_after=68, by=by)
        bm.remember_taken(rowan.agent, rowan.root, NOW)
        assert not (rowan.session / bm.MANNERS_STATE).exists()
        assert bm.first_aspire(rowan.agent, rowan.root, NOW)["due"] is True


# --- the end of a start asks for the first aspire too, ahead of /boot (start-handoff.sh) -----------------------------------

def _first_ask(place):
    return bm.first_ask(place.agent, place.root, place.world, NOW)


def test_the_end_of_a_start_asks_in_the_loops_words_and_costs_none_of_the_loops_asks(rowan):
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", title="fill the well")])])
    asked = _first_ask(rowan)
    assert asked.startswith("FIRST (this run): send ONE aspire") and _first_ask(rowan) == asked
    assert not (rowan.session / bm.MANNERS_STATE).exists()  # read only: nothing was counted
    assert _acted(rowan) == [asked]  # so a Mind that sent nothing is asked as if it had not been printed
    keep_aspire(rowan)
    assert _first_ask(rowan) == ""


@pytest.mark.parametrize("why", ["no body", "a body that is down", "no key to aim at", "no goal of its own", "a wait from before",
                                 "a body that keeps no record"])
def test_the_end_of_a_start_asks_for_nothing_the_mind_could_not_send_as_printed(rowan, why):
    own = asp("asp-101", [goal("g-101-01", title="fill the well")])
    write_queue(rowan.agent / "aspirations.jsonl", [own])
    assert _first_ask(rowan)  # THE CONTROL
    if why == "no body":
        (rowan.base / "bin" / "body.sh").unlink()
    elif why == "a body that is down":
        _log_of(rowan, DOWN)
    elif why == "no key to aim at":
        (rowan.base / "units.txt").write_text("u-1 | Character | Rowan | rowan-1\nu-3 | Room | Hall | (none)\n", encoding="utf-8")
    elif why == "no goal of its own":
        write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", status="completed")])])
    elif why == "a wait from before":  # sent 10 minutes ago, 7 before this run began: act knows what to send there
        write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", body_aspire=send(10))])])
    else:
        _set_verb(rowan, script=RECORDING_VERB.replace("aspire.sent", "aspire.done"))  # one ask is all it gets, and the loop makes it
    assert _first_ask(rowan) == ""
    assert (why in ("a wait from before", "a body that keeps no record", "no key to aim at", "no goal of its own")) == any(
        said.startswith("FIRST") for said in _acted(rowan))


def test_the_first_command_prints_the_ask_and_nothing_when_there_is_none(rowan, monkeypatch, capsys):
    import _paths
    monkeypatch.setattr(_paths, "AGENT_DIR", rowan.agent)
    monkeypatch.setattr(_paths, "WORLD_DIR", rowan.world)
    monkeypatch.setattr(bm, "project_root", lambda: rowan.root)
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", title="fill the well")])])
    assert bm.main(["first"]) == 0 and capsys.readouterr().out == _first_ask(rowan) + "\n"
    keep_aspire(rowan)
    assert bm.main(["first"]) == 0 and capsys.readouterr().out == ""


# --- the kept lines are in front of the Mind at each start and after each compaction (, bar R12) ----------------

def _plant(vessel, *lines):
    """The bank as --learn leaves it: (day, line) records of this Mind, and three records that are not its kept lines."""
    rows = [{"id": "rb-%d" % i, "title": line, "tags": ["kept-line"], "status": "active", "encoded_by": "zed",
             "created": "2026-12-%02dT10:00:00" % day} for i, (day, line) in enumerate(lines)]
    newest = dict(rows[0], created="2026-12-20T10:00:00")  # each would be the first line shown, if it were one of them
    rows += [dict(newest, title="another Mind's", encoded_by="bo"), dict(newest, title="a retired one", status="retired"),
             dict(newest, title="no kept line", tags=["success"])]
    (vessel.world / "reasoning-bank.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_the_five_newest_kept_lines_are_printed_by_the_kept_command(vessel, monkeypatch, capsys):
    import _paths
    monkeypatch.setattr(_paths, "AGENT_DIR", vessel.agent)
    monkeypatch.setattr(_paths, "WORLD_DIR", vessel.world)
    monkeypatch.setattr(bm, "project_root", lambda: vessel.root)
    _plant(vessel, *((day, "lesson of day %d" % day) for day in (11, 17, 12, 16, 13, 15, 14)))
    assert bm.main(["kept"]) == 0 and capsys.readouterr().out == ""  # THE CONTROL: a Mind with no body is told nothing
    give_body(vessel)
    assert bm.main(["kept"]) == 0
    assert capsys.readouterr().out.splitlines() == ["WHAT YOU KEPT FROM BEFORE (newest first):"] + [
        "- 2026-12-%d: lesson of day %d (no body-log entry)" % (day, day) for day in (17, 16, 15, 14, 13)] + [""]


def test_the_kept_block_stays_small_and_a_bank_that_cannot_be_read_stops_nothing(vessel, capsys):
    give_body(vessel)
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root) == []  # no bank yet: a first start
    _plant(vessel, *((day, "x" * 400) for day in range(1, 20)))
    assert len("\n".join(bm.kept_for(vessel.agent, vessel.world, vessel.root))) <= 1300  # the measured mark grew each row ()
    (vessel.world / "reasoning-bank.jsonl").unlink()
    (vessel.world / "reasoning-bank.jsonl").mkdir()
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root) == []
    assert "the kept lines could not be read" in capsys.readouterr().err


def _bank(vessel, rows):
    (vessel.world / "reasoning-bank.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _lesson(i, day, title, **over):
    """The row note-lesson.sh writes: a reasoning-bank success whose own marks are its source and its tag."""
    row = {"id": "rb-%d" % i, "title": title, "type": "success", "source": "autonomous-research",
           "tags": ["autonomous-research"], "status": "active", "created": "2026-12-%02dT10:00:00" % day}
    row.update(over)
    return row


def test_a_lesson_saved_with_note_lesson_is_shown_beside_the_kept_lines_newest_first(vessel):
    """: one block, both kinds together, the five newest; the lessons of a member home are not left out."""
    give_body(vessel)
    _bank(vessel, [{"id": "rb-1", "title": "kept on day 14", "tags": ["kept-line"], "status": "active",
                    "created": "2026-12-14T10:00:00"},
                   _lesson(2, 16, "lesson on day 16"),
                   {"id": "rb-3", "title": "kept on day 12", "tags": ["kept-line"], "status": "active",
                    "created": "2026-12-12T10:00:00"}])
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root) == [
        "WHAT YOU KEPT FROM BEFORE (newest first):", "- 2026-12-16: lesson on day 16 (no body-log entry)",
        "- 2026-12-14: kept on day 14 (no body-log entry)", "- 2026-12-12: kept on day 12 (no body-log entry)", ""]


def test_five_lines_in_all_are_shown_whichever_kind_they_are(vessel):
    give_body(vessel)
    _bank(vessel, [_lesson(i, 10 + i, "lesson %d" % i) if i % 2 else
                   {"id": "rb-%d" % i, "title": "kept %d" % i, "tags": ["kept-line"], "status": "active",
                    "created": "2026-12-%02dT10:00:00" % (10 + i)} for i in range(1, 9)])
    block = bm.kept_for(vessel.agent, vessel.world, vessel.root)
    assert [row[:14] for row in block[1:-1]] == ["- 2026-12-18: ", "- 2026-12-17: ", "- 2026-12-16: ", "- 2026-12-15: ",
                                                  "- 2026-12-14: "]


def test_only_a_rows_own_mark_makes_it_a_lesson_never_its_wording(vessel):
    give_body(vessel)
    _bank(vessel, [_lesson(1, 11, "lesson: the real one"),
                   _lesson(2, 20, "lesson: wrong type", type="failure"),
                   _lesson(3, 20, "lesson: another source", source="worker spark relay"),
                   _lesson(4, 20, "lesson: no source", source=None),
                   _lesson(5, 20, "lesson: retired", status="retired"),
                   _lesson(6, 20, "lesson: another Mind's", encoded_by="bo"),
                   {"id": "rb-7", "title": "a lesson in words only", "type": "success", "tags": ["lesson"],
                    "status": "active", "created": "2026-12-20T10:00:00"}])
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root) == [
        "WHAT YOU KEPT FROM BEFORE (newest first):", "- 2026-12-11: lesson: the real one (no body-log entry)", ""]


def test_a_row_with_both_marks_is_listed_once_and_a_home_without_lessons_is_unchanged(vessel):
    """--learn stamps the lesson source on a line that also carries the kept tag; the block must not show it twice."""
    give_body(vessel)
    both = _lesson(1, 15, "kept and sourced", tags=["kept-line"])
    _bank(vessel, [both])
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root) == [
        "WHAT YOU KEPT FROM BEFORE (newest first):", "- 2026-12-15: kept and sourced (no body-log entry)", ""]
    _plant(vessel, *((day, "lesson of day %d" % day) for day in (11, 12)))  # only --learn lines, as before this change
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root) == bm.kept_block(
        bm.kept_records(vessel.world, vessel.agent.name), bm.environment(vessel.root))
    _bank(vessel, [_lesson(2, 15, "a failure row", type="failure"), {"id": "rb-3", "title": "x", "tags": ["success"]}])
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root) == []  # a home without lessons prints nothing


def test_the_small_loops_reads_stay_as_they_were_unless_lessons_are_asked_for(vessel):
    """character-loop.py reads kept_records without the flag, so its recall and its keep ask see no note-lesson rows."""
    _bank(vessel, [_lesson(1, 15, "a saved lesson")])
    assert bm.kept_records(vessel.world, vessel.agent.name) == []
    assert bm.kept_records(vessel.world, vessel.agent.name, measured=True) == []
    assert [k[1] for k in bm.kept_records(vessel.world, vessel.agent.name, lessons=True)] == ["a saved lesson"]
    assert bm.kept_records(vessel.world, vessel.agent.name, measured=True, lessons=True) == []  # no body-log entry measured it


def test_a_lesson_is_shown_by_its_content_whole_not_by_the_title_note_lesson_cuts_at_120(vessel):
    """echo and alpha read real homes: note-lesson.sh stores a 120 character title and the whole lesson in content."""
    give_body(vessel)
    whole = "When a probe returns empty, read one record before you trust the zero, because the field name may differ. " * 1
    assert len(whole) > 100
    long_lesson = whole + "Then say what you read."
    assert len(long_lesson) > 120
    _bank(vessel, [_lesson(1, 16, long_lesson[:120], content=long_lesson),
                   _lesson(2, 15, "title only lesson", content=""),
                   _lesson(3, 14, "both marks keep their title", tags=["kept-line"], content="a different content")])
    block = bm.kept_for(vessel.agent, vessel.world, vessel.root)
    assert block[1] == "- 2026-12-16: " + long_lesson + " (no body-log entry)"
    assert block[2] == "- 2026-12-15: title only lesson (no body-log entry)"      # no content: the title
    assert block[3] == "- 2026-12-14: both marks keep their title (no body-log entry)"  # a kept line is read by its title, as before


def test_a_lesson_over_the_limit_is_cut_at_a_sentence_or_a_word_never_in_mid_word(vessel):
    give_body(vessel)
    sentence = "First this is learned, and it is said at some length so that it fills most of the line, with more words added to pass the half. "
    over = sentence + "Second sentence runs on past the limit with plenty more words " * 4
    _bank(vessel, [_lesson(1, 16, "t", content=over)])
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root)[1] == "- 2026-12-16: " + sentence.strip() + " (no body-log entry)"
    nosentence = "word " * 80
    _bank(vessel, [_lesson(2, 16, "t", content=nosentence)])
    shown = bm.kept_for(vessel.agent, vessel.world, vessel.root)[1][len("- 2026-12-16: "):-len(" (no body-log entry)")]
    assert len(shown) <= bm.LEARN_MAX_CHARS and shown.endswith("word") and not shown.endswith(" ")
    exact = "x" * bm.LEARN_MAX_CHARS
    _bank(vessel, [_lesson(3, 16, "t", content=exact)])
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root)[1] == "- 2026-12-16: " + exact + " (no body-log entry)"  # at the limit: untouched


def test_a_line_shows_whether_a_body_log_entry_measured_it(vessel):
    """ outcome 2: the kept block says whether a body-log entry measured each line, so the Mind sees which of
    its kept lines were measured and which cite none. A line with an entry names it; one without says so."""
    give_body(vessel)
    _bank(vessel, [
        {"id": "rb-1", "title": "the measured line", "tags": ["kept-line"], "status": "active",
         "created": "2026-12-16T10:00:00", "body_entry": "lb-9:3"},
        {"id": "rb-2", "title": "the unmeasured line", "tags": ["kept-line"], "status": "active",
         "created": "2026-12-15T10:00:00"},
    ])
    assert bm.kept_for(vessel.agent, vessel.world, vessel.root) == [
        "WHAT YOU KEPT FROM BEFORE (newest first):",
        "- 2026-12-16: the measured line (measured by lb-9:3)",
        "- 2026-12-15: the unmeasured line (no body-log entry)", ""]


def test_a_bank_of_only_learn_lines_prints_the_bytes_the_first_release_printed(vessel):
    """The bytes of run 4's commit for this bank, written out: the dated line, the heading, the blank last row."""
    give_body(vessel)
    _plant(vessel, (14, "one"), (16, "two"))
    assert "\n".join(bm.kept_for(vessel.agent, vessel.world, vessel.root)) == (
        "WHAT YOU KEPT FROM BEFORE (newest first):\n- 2026-12-16: two (no body-log entry)\n- 2026-12-14: one (no body-log entry)\n")


def test_the_kept_lines_are_read_by_the_tag_and_field_the_learn_verb_writes():
    assert (bm.KEPT_TAG, bm.KEPT_ENTRY_FIELD) == (cl.LEARN_TAG, cl.KEPT_ENTRY_FIELD)
    assert bm.INACTIVE_STATUSES == cl.INACTIVE_STATUSES


# --- the use counts choose which kept lines are pushed () -----------------------------------------------

def _used(day, handed=0, followed=0, worked=0):
    """A kept line of day `day` with its use counts."""
    return {"id": "rb-%d" % day, "title": "lesson of day %d" % day, "tags": ["kept-line"], "status": "active",
            "created": "2026-12-%02dT10:00:00" % day,
            "utilization": {"retrieval_count": handed, "times_followed": followed, "times_followed_worked": worked}}


def _shown(vessel):
    """The days of the lines the push hands the Mind, in the order it prints them."""
    return [int(row[10:12]) for row in bm.kept_for(vessel.agent, vessel.world, vessel.root)[1:-1]]


@pytest.mark.parametrize("name, uses, shown", [
    ("an act that worked followed it", (1, 1, 1), [17, 16, 15, 14, 11]),
    ("an act that did not work followed it", (1, 1, 0), [17, 16, 15, 14, 13]),
    ("no act followed it", (1, 0, 0), [17, 16, 15, 14, 13]),
    ("a count that is no number reads as none", (1, 1, "1"), [17, 16, 15, 14, 13]),
])
def test_the_push_prefers_a_line_that_worked_to_newer_ones(vessel, name, uses, shown):
    """The planted control: the oldest of seven lines."""
    give_body(vessel)
    _bank(vessel, [_used(11, *uses)] + [_used(day) for day in range(12, 18)])
    assert _shown(vessel) == shown, name


@pytest.mark.parametrize("name, uses, shown", [
    ("handed back three times and no act followed", (3, 0, 0), [17, 15, 14, 13, 12]),
    ("handed back twice", (2, 0, 0), [17, 16, 15, 14, 13]),
    ("an act followed it once", (9, 1, 0), [17, 16, 15, 14, 13]),
])
def test_a_line_never_used_is_left_out_of_the_push_first_and_stays_in_the_bank(vessel, name, uses, shown):
    assert bm.NEVER_USED_AFTER == 3
    give_body(vessel)
    _bank(vessel, [_used(day) if day != 16 else _used(day, *uses) for day in range(11, 18)])
    bank = (vessel.world / "reasoning-bank.jsonl").read_bytes()
    assert _shown(vessel) == shown, name
    assert (vessel.world / "reasoning-bank.jsonl").read_bytes() == bank
    assert len(bm.kept_records(vessel.world, vessel.agent.name)) == 7


def test_the_push_reads_the_counts_the_sidecar_holds(vessel):
    """A split store writes the counts to a sidecar and leaves the record's own block at its old value: the sidecar says what
    the push ranks. Here the block says day 12 worked and the sidecar says it was never used, and the sidecar says day 11,
    with no block, worked."""
    give_body(vessel)
    _bank(vessel, [_used(11), _used(12, 1, 1, 1)] + [_used(day) for day in range(13, 18)])
    (vessel.world / "reasoning-bank-utilization.jsonl").write_text("".join(json.dumps(row) + "\n" for row in [
        {"id": "rb-11", "utilization": {"retrieval_count": 1, "times_followed": 1, "times_followed_worked": 1}},
        {"id": "rb-12", "utilization": {"retrieval_count": 3, "times_followed": 0, "times_followed_worked": 0}},
    ]), encoding="utf-8")
    assert _shown(vessel) == [17, 16, 15, 14, 11]


def test_the_newest_line_is_pushed_whatever_its_counts_say(vessel):
    """The lesson kept last has had no chance yet."""
    give_body(vessel)
    _bank(vessel, [_used(day, 1, 1, 1) for day in range(11, 17)] + [_used(17, 9)])
    assert _shown(vessel) == [17, 16, 15, 14, 13]


# --- the texts of the wait and the keep ask say what to do () ---------------------------------------------------

def test_the_wait_names_the_next_step_before_anything_else(vessel):
    """Run 3: the Mind read the wait, asked the selector once in 30 minutes and slept. A later line is cut by a Mind's head."""
    for run in (None, NOW):
        text = bm.hold_text({"goal": "g-200-01", "until": iso(NOW), "sent": iso(NOW - timedelta(minutes=5))}, "zed", NOW, run)
        step = "\n".join(text.splitlines()[2:5])
        assert "ask the selector NOW (bash core/scripts/goal-selector.sh) and work the first goal" in step
        assert "Rest only when its answer prints the rest." in step
        assert "interruptible-sleep" not in text  # a sleep command here is taken instead of the goal (run 3)


def test_the_keep_ask_names_the_goal_entry_and_the_command_that_lists_it(vessel):
    text = bm.keep_text({"since": iso(NOW)})
    assert "the body-log goal entry" in text and "bash ../bin/body.sh log --kind goal" in text
    assert "you read or wrote" not in text  # what run 3's Mind followed to a leave entry
    assert "bash ../bin/body.sh log --kind goal" in "\n".join(text.splitlines()[-12:])  # it read the ask through tail -12


def _goal_entry(seq, outcome="done", origin="mind", title="fill the well"):
    return {"seq": seq, "t": "2026-12-19T11:58:00.000Z", "kind": "goal", "outcome": outcome, "origin": origin, "title": title}


def test_the_minds_own_goal_entries_are_read_newest_first(rowan):
    body = BodyLog(_goal_entry(8), _goal_entry(20, origin="operator"), _goal_entry(166, "stuck"))
    log_id, entries = bm.own_goal_entries(rowan.root, _look(rowan, body))
    assert log_id == "rowan-1.a" and [e["seq"] for e in entries] == [166, 8]
    assert bm.own_goal_entries(rowan.root, _look(rowan, BodyLog(log_id="rowan-2.b"))) == ("rowan-2.b", [])


@pytest.mark.parametrize("answer", UNREADABLE + [NO_BODY])
def test_goal_entries_that_cannot_be_read_are_not_called_none(rowan, answer):
    assert bm.own_goal_entries(rowan.root, _look(rowan, FakeBody([answer]))) is None


@pytest.mark.parametrize("fault", [OSError, ValueError], ids=["it did not start", "bash_cmd refused a word"])
def test_a_tool_that_cannot_be_called_reads_as_a_log_that_cannot_be_read(rowan, fault):
    def no_tool(root, args):
        raise fault("no")
    assert bm.own_goal_entries(rowan.root, _look(rowan, no_tool)) is None


@pytest.mark.parametrize("odd", [{"kind": "retract"}, {"seq": None}, {"seq": "9"}, {"seq": 0}], ids=str)
def test_an_entry_that_no_record_could_cite_is_not_offered(rowan, odd):
    page = raw_page([json.dumps(dict(_goal_entry(9), **odd))])
    assert bm.own_goal_entries(rowan.root, _look(rowan, FakeBody([(page, 0)]))) == ("rowan-1.a", [])


def test_a_stamp_written_before_the_asks_were_counted_is_one_ask(rowan):
    (rowan.session / bm.MANNERS_STATE).write_text(
        json.dumps({"first_run": iso(NOW - timedelta(minutes=3)), "first_at": iso(NOW)}), encoding="utf-8")
    first = bm.first_aspire(rowan.agent, rowan.root, NOW)
    assert first["asks"] == 1 and first["due"] is True  # the second ask comes at once
    give_body(rowan)
    assert bm.first_aspire(rowan.agent, rowan.root, NOW)["due"] is False  # a body that cannot say: shown once, as before


def test_the_keys_come_from_the_bodys_own_list_without_its_own_character(rowan):
    """The world takes an aspire at the own key and answers "placeable": false; the body never starts on it."""
    assert bm._keys_listed(rowan.root) == "well-7 (The well old), lamp-2 (Lamp? rm -rf ?HOME)"
    rows = ["u-1 | Character | Rowan | rowan-1"] + ["u-%d | Prop | Jar | jar-%d" % (n, n) for n in range(12)]
    said = bm._keys_listed(rowan.root, lambda root, args: (0, "\n".join(rows + rows[1:3])))  # two rows share their key
    assert said.startswith("jar-0 (Jar), jar-1 (Jar)") and said.endswith("jar-9 (Jar), and 2 more")
    said = bm._keys_listed(rowan.root, lambda root, args: (0, "u-9 | Prop | " + "la " * 200 + "| sign-9"))
    assert said.startswith("sign-9 (la la") and len(said) < 60  # a name is the world's text: it does not fill the line


@pytest.mark.parametrize("answer", [(0, ""), (0, "u-3 | Room | Hall | (none)\n"), (0, "u-3 | Room | Hall | a$(id)\n"), (1, UNITS),
                                    (None, UNITS), (0, "u-1 | Character | Rowan | rowan-1\n")])
def test_a_list_with_nothing_to_aim_at_gives_no_key(rowan, answer):
    assert bm._keys_listed(rowan.root, lambda root, args: answer) is None


def test_a_units_list_that_does_not_answer_is_left_alone_after_its_own_cap(rowan, monkeypatch):
    _set_verb(rowan, script="#!/bin/sh\necho 'u-2 | Prop | The well | well-7'\nexec sleep 5\n")  # it would answer in the end
    monkeypatch.setattr(bm, "UNITS_TIMEOUT_S", 0.5)
    assert bm._keys_listed(rowan.root) is None


@pytest.mark.parametrize("phrase", ["fill the well", "find Bob's well", "say \"hi\" to Bob's $HOME `now`!"])
def test_the_kept_aspire_is_sent_again_word_for_word(rowan, phrase):
    keep_aspire(rowan, goal=phrase, end={"holding": "tin bucket", "seated": True})
    command, keys = bm.aspire_ask(rowan.root, phrase)
    assert keys == "" and command.startswith("bash ") and shlex.split(command)[1:] == [
        "../bin/body.sh", "aspire", "well-7", phrase, "--end", "holding=tin bucket", "--end", "seated=true"]
    other, keys = bm.aspire_ask(rowan.root, "another goal")  # not the one that is kept: a key has to be chosen
    assert shlex.split(other)[2:] == ["aspire", "<key>", "another goal"] and keys.startswith("well-7")


def _typed(place, command):
    """The command as the Mind types it: in a shell, from the workspace root, where a record keeps the words it was given."""
    record = place.root / "core" / "scripts" / "character-record.sh"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$(dirname "$0")/recorded.txt"\n', encoding="utf-8")
    return subprocess.run([BASH, "-c", command], cwd=str(place.root), capture_output=True, text=True, timeout=60).returncode


def _recorded(place):
    path = place.root / "core" / "scripts" / "recorded.txt"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else None


def test_a_refused_first_aspire_is_asked_for_again_and_the_printed_command_ends_the_asking(rowan):
    """, whole: act, the entry battery's payload and the body verb, all real. In three recorded runs the first
    aspire was refused (or only recorded), was never asked for again, and the Mind spent the run cut off from its model."""
    now = datetime.now().replace(microsecond=0)
    start_run(rowan, 1, now)
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-001", [goal("g-001-01")])])
    said = _acted(rowan, now)
    assert len(said) == 1 and said[0].startswith("FIRST (this run)") and "Keys it lists now: well-7 (The well old)" in said[0]
    assert "counts no aspire" not in said[0]
    assert _typed(rowan, 'bash ../bin/body.sh aspire "the-village" "fill the well"') != 0  # the usual first guess
    assert bm.entry_payload(rowan.agent, rowan.root, rowan.world, now)["due"] == ["first"]
    said = _acted(rowan, now)
    assert len(said) == 1 and "counts no aspire from you yet: the last one was refused" in said[0]
    command = said[0].split("Send it like this: ", 1)[1].splitlines()[0].replace("<the goal phrase>", "fill Bob's well")
    command = command.replace("<its source> <goal-id>", "agent g-001-01")
    assert _typed(rowan, command.replace("<key>", "the-village")) != 0 and _recorded(rowan) is None  # refused: nothing recorded
    assert _typed(rowan, command.replace("<key>", "well-7")) == 0
    assert _recorded(rowan) == ["--source", "agent", "g-001-01", "sent", "fill Bob's well"]
    write_queue(rowan.agent / "aspirations.jsonl",  # what that record writes
                [asp("asp-001", [goal("g-001-01", body_aspire={"phrase": "fill Bob's well", "sent_at": iso(now)})])])
    assert bm.entry_payload(rowan.agent, rowan.root, rowan.world, now)["due"] == ["hold"]
    assert [line.split(":")[0] for line in _acted(rowan, now)] == ["HOLD"]


def test_a_recorded_aspire_the_body_never_took_is_sent_again_and_not_recorded_again(rowan):
    """One recorded run wrote `sent` in the queue and sent nothing: the hold then kept its first aspire back."""
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-001", [goal("g-001-01", body_aspire=send(1))])])
    assert bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"] == ["first", "hold"]
    first, hold = _acted(rowan)
    assert "so send the one for g-001-01 once more" in first and hold.startswith("HOLD: an aspire for g-001-01 waits")
    assert "aspire \"<key>\" 'go and water the garden'" in first and "Keys it lists now: well-7" in first
    assert "Record nothing: g-001-01 already waits for its proof." in first and "character-record.sh" not in first
    # the body keeps that aspire from the run before and sent it again itself: the whole command is known, so no key is asked for
    keep_aspire(rowan, minutes_ago=90, marked_after=30, goal="go and water the garden")
    first, _ = _acted(rowan)
    assert "Send it like this: bash ../bin/body.sh aspire well-7 'go and water the garden'" in first and "key" not in first
    keep_aspire(rowan, minutes_ago=0, goal="go and water the garden")
    assert [line.split(":")[0] for line in _acted(rowan)] == ["HOLD"]  # taken: only the wait is left to say
    assert bm._json_file(rowan.session / bm.MANNERS_STATE)["first_taken"] == "boot-1:41"


def test_an_aspire_sent_once_more_is_read_as_the_minds_before_the_bodys_beat(rowan):
    """A run that began inside an earlier wait was asked for the same aspire every five minutes: the Mind had sent it
    again, nothing had read that mark, and the beat had written its own over it (offline: five sends in 21 minutes)."""
    now = datetime.now().replace(microsecond=0)
    start_run(rowan, 1, now)
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-001", [
        goal("g-001-01", body_aspire=send(6, now, phrase="fill the well"))])])
    keep_aspire(rowan, minutes_ago=6, marked_after=100, now=now)  # as the earlier run left it, after a beat
    first, _ = _acted(rowan, now)
    manners = rowan.root / "core" / "scripts" / "body-manners.sh"
    manners.parent.mkdir(parents=True)
    manners.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$(dirname "$0")/asked.txt"\n', encoding="utf-8")
    command = first.split("Send it like this: ", 1)[1].splitlines()[0]
    assert _typed(rowan, command.replace("well-7", "the-village")) != 0 and not (manners.parent / "asked.txt").exists()  # refused
    assert _typed(rowan, command) == 0
    assert (manners.parent / "asked.txt").read_text(encoding="utf-8").split() == ["act"]
    said = _acted(rowan, now)  # what that second half does: it finds the Mind's own mark, so there is nothing to send again
    assert [text.split()[0] for text in said] == ["HOLD:"] and "ERROR" not in said[0]
    _beat(rowan)
    for minutes in (2, 7, 12):
        said = _acted(rowan, now + timedelta(minutes=minutes))
        assert [text.split()[0] for text in said] == ["HOLD:"] and "Do not send a second" in said[0] and "ERROR" not in said[0]


def _beat(place):
    """The body's next beat: it sends the kept aspire again and writes its own mark over the Mind's."""
    os.utime(place.base / "aspire.sent", ((place.base / "aspire.last").stat().st_mtime + 100,) * 2)


@pytest.mark.parametrize("sent_ago", [6, 0], ids=["an earlier run's wait", "recorded after the beat"])
def test_a_send_whose_mark_the_beat_wrote_over_is_not_asked_for_again(rowan, sent_ago):
    """The send and what reads its mark (its record, or act where nothing is to be recorded) were two calls, and the beat came
    between them. The files then read as after a refused call and the beat's later copy, so the text makes another send a
    condition. Asked for again, it went out every five minutes while it waited (offline)."""
    now = datetime.now().replace(microsecond=0)
    start_run(rowan, 1, now)
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-001", [
        goal("g-001-01", body_aspire=send(sent_ago, now, phrase="fill the well"))])])
    assert [text.split()[0] for text in _acted(rowan, now)] == ["FIRST", "HOLD:"]
    once_more = "bash ../bin/body.sh aspire well-7 'fill the well'"
    assert _typed(rowan, once_more.replace("well-7", "the-village")) != 0
    assert _acted(rowan, now)[0].startswith("FIRST (this run)")  # the body never had that one: asked for again at once
    assert _typed(rowan, once_more) == 0
    _beat(rowan)
    for minutes in (2, 7, 12):
        at = now + timedelta(minutes=minutes)
        said = _acted(rowan, at)
        assert [text.split()[0] for text in said] == ["HOLD:"] and "Do not send a second" in said[0]
        lines = said[0].splitlines()
        assert lines[lines.index("  Only if your own call for it ended in ERROR, send that same aspire once more: it is not a second "
                                 "one:") + 1] == f"    {once_more} && bash core/scripts/body-manners.sh act"
        assert bm.status(rowan.agent, rowan.root, rowan.world, at)["due"] == ["hold"]
        assert "first aspire" not in bm.owes(rowan.agent, rowan.root, rowan.world, at)


@pytest.mark.parametrize("why", ["marked later than one beat", "another process took the last one"])
def test_a_body_that_restarted_in_a_wait_is_owed_an_aspire_all_the_same(rowan, why):
    start_run(rowan, 6)
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-001", [goal("g-001-01", body_aspire=send(5, phrase="fill the well"))])])
    keep_aspire(rowan, minutes_ago=5, marked_after=bm.ASPIRE_BEAT_S, by=BEAT_MARK)
    assert bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"] == ["hold"]  # THE CONTROL: that beat's own mark
    if why == "marked later than one beat":
        keep_aspire(rowan, minutes_ago=5, marked_after=bm.ASPIRE_BEAT_S + 1, by=BEAT_MARK)
    else:
        assert bm.stamp_taken(rowan.agent, "boot-0:7")
    assert bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"] == ["first", "hold"]
    assert "so send the one for g-001-01 once more" in _acted(rowan)[0]


def test_a_second_ask_waits_until_there_is_something_to_aim_at(rowan):
    assert _acted(rowan)[0].startswith("FIRST (this run)")
    (rowan.base / "units.txt").write_text("", encoding="utf-8")
    assert _acted(rowan)[0].startswith("body-manners FIRST: your body counts no aspire from you yet, and its units list names nothing")
    assert bm.first_aspire(rowan.agent, rowan.root, NOW)["asks"] == 1  # nothing was asked, so nothing was counted
    (rowan.base / "units.txt").write_text(UNITS, encoding="utf-8")
    assert _acted(rowan)[0].startswith("FIRST (this run)")


def test_status_reads_a_taken_aspire_and_writes_nothing(rowan):
    keep_aspire(rowan)
    _log_of(rowan, _goal_entry(8))  # and the body has acted on it
    assert bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"] == []
    assert not (rowan.session / bm.MANNERS_STATE).exists()


# --- the aspire and its record are one command, and an aspire no goal records is a wait too () ---------------------

def _log_of(place, *entries):
    BodyLog(*entries).save(place.base / "log.txt")


def test_the_first_ask_sends_and_records_in_one_command(rowan):
    """The record came as a call of its own, and when the body's beat came first the mark of the Mind's own send was gone: the
    body then counted no aspire, and the next ask had the Mind send the waiting one again."""
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", title="fill the well")])])
    said = _acted(rowan)[0]
    assert ('  Send it like this: bash ../bin/body.sh aspire "<key>" "<the goal phrase>" && bash core/scripts/character-record.sh '
            '--source <its source> <goal-id> sent "<the goal phrase>"') in said.splitlines()
    assert said.count("character-record.sh") == 1 and "That is ONE command" in said
    unread = bm.first_text(rowan.agent)  # no keys were read: the body skill says how to send, the record stands alone
    assert "&&" not in unread and "    bash core/scripts/character-record.sh --source <its source> <goal-id> sent" in unread


def test_an_aspire_that_no_goal_records_is_held_like_one_that_is(rowan):
    """Run 4 of : both records of the first aspire were refused, so the queue showed no wait, and nothing told the Mind
    to send no second one. The record is asked for by name, with the phrase the body has."""
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", title="look after the well")])])
    keep_aspire(rowan)
    _log_of(rowan, dict(_goal_entry(7), t="2026-12-19T11:57:30.000Z"), _goal_entry(9, "done", "seed"))  # neither is its end
    st = bm.status(rowan.agent, rowan.root, rowan.world, NOW)
    assert st["due"] == ["hold"] and st["hold"] == {"goal": None, "phrase": "fill the well", "copy": False,
                                                    "sent": "2026-12-19T11:58:00", "until": "2026-12-19T12:28:00"}
    assert bm.owes(rowan.agent, rowan.root, rowan.world, NOW) == (
        "body owes: the record of your aspire (run bash core/scripts/body-manners.sh act)")
    said = _acted(rowan)
    assert len(said) == 1 and said[0].startswith("HOLD: your body is at your aspire 'fill the well', sent at 2026-12-19T11:58:00,")
    assert "Do not send a second aspire before its goal entry is in your body log or 2026-12-19T12:28:00 has passed" in said[0]
    assert "    bash core/scripts/character-record.sh --source <its source> <goal-id> sent 'fill the well'" in said[0].splitlines()
    assert ("The goals the record takes: g-101-01 (agent) look after the well. "
            "Put in the id and the source of the one the aspire serves.") in said[0]
    assert "ask the selector NOW (bash core/scripts/goal-selector.sh)" in said[0] and "None" not in said[0]
    assert "body.sh aspire" not in said[0]  # the marks show the Mind's own call was taken: nothing is to be sent


def test_the_bodys_copy_of_an_unrecorded_aspire_is_not_answered_with_a_new_one(rowan):
    """Once the beat has marked the aspire as its own send, the marks do not say whether the Mind's call was taken. Only the
    Mind knows: a refused call is made again, word for word, and a taken one is left alone. Neither is a second aspire."""
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01")])])
    keep_aspire(rowan, marked_after=68, by=BEAT_MARK)
    assert bm.first_aspire(rowan.agent, rowan.root, NOW)["due"] is True  # the copy is still no aspire of the Mind's
    st = bm.status(rowan.agent, rowan.root, rowan.world, NOW)
    assert st["due"] == ["hold"] and st["hold"]["copy"] is True
    said = _acted(rowan)
    assert len(said) == 1 and said[0].startswith("HOLD: your body is at your aspire 'fill the well'")
    lines = said[0].splitlines()
    assert lines[lines.index("  Only if your own call for it ended in ERROR, send that same aspire once more: it is not a second "
                             "one:") + 1] == "    bash ../bin/body.sh aspire well-7 'fill the well'"
    assert not (rowan.session / bm.MANNERS_STATE).exists()  # no ask was made, so none is counted
    keep_aspire(rowan, minutes_ago=0, by=OWN_MARK)  # it was made again and taken
    assert "ERROR" not in _acted(rowan)[0]


@pytest.mark.parametrize("why, due", [
    ("it ended", ["first"]), ("it failed", ["first"]), ("recorded", ["hold"]), ("recorded and answered", ["first"]),
    ("the window is over", ["first"]), ("cleared", ["first"]), ("refused", ["first"]), ("a body that restarted", ["first"]),
    ("the log cannot be read", ["hold"]), ("only the act before it is recorded", ["hold"])])
def test_what_ends_the_wait_of_an_unrecorded_aspire(rowan, why, due):
    """The marks are the beat's, so the run's first aspire is still owed; the wait only puts that ask off."""
    keep_aspire(rowan, marked_after=68, by=BEAT_MARK)
    now, sent = NOW, {"phrase": "fill the well", "sent_at": "2026-12-19T11:57:30"}  # recorded as it was sent, by a clock 30 s off
    if why in ("it ended", "it failed"):
        _log_of(rowan, _goal_entry(8, "done" if why == "it ended" else "stuck"))
    elif why == "recorded":
        write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-001", [goal("g-001-01", body_aspire=sent)])])
    elif why == "recorded and answered":  # failed: the goal is put off, so the queue's own wait is over too
        write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-001", [goal(
            "g-001-01", body_aspire=sent, deferred_until="2026-12-19T12:29:00")])])
    elif why == "the window is over":
        now = NOW + timedelta(minutes=28)
    elif why == "cleared":
        for name in ("aspire.last", "aspire.sent"):
            (rowan.base / name).unlink()
    elif why == "refused":  # the same aspire once more, refused: the mark is the one from before
        keep_aspire(rowan, minutes_ago=0, marked_after=-120, by=BEAT_MARK)
    elif why == "a body that restarted":
        assert bm.stamp_taken(rowan.agent, "boot-1:41")
    elif why == "only the act before it is recorded":  # that one was sent, done and closed within the same minute
        write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-001", [goal(
            "g-001-01", "completed", body_aspire={"phrase": "light the lamp", "sent_at": "2026-12-19T11:57:30"})])])
    else:
        (rowan.base / "log.txt").write_text("not a log page\n", encoding="utf-8")
    st = bm.status(rowan.agent, rowan.root, rowan.world, now)
    assert st["due"] == due and "closed" not in (st["hold"] or {})  # no goal of these is said to have recorded this aspire


FILL = {"phrase": "fill the well", "sent_at": "2026-12-19T11:58:00"}  # recorded as the aspire of keep_aspire was sent


@pytest.mark.parametrize("closed", [
    goal("g-200-01", recurring=True, lastAchievedAt="2026-12-19T11:59:00", body_aspire=FILL),
    goal("g-200-01", "completed", body_aspire=FILL)], ids=["a check-up", "a one-off"])
def test_a_wait_whose_goal_the_fleet_closed_is_still_held(rowan, closed):
    """The first ask names a home's standing goal, the selector offers that goal next, and the fleet's close asks for no proof: the
    queue then showed no wait while the body was still on its way, and the next aspire would have replaced this one."""
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-200", [closed, goal("g-200-02", title="meet the village")])])
    keep_aspire(rowan)
    _log_of(rowan, dict(_goal_entry(7), t="2026-12-19T11:57:30.000Z"), _goal_entry(9, "done", "seed"))  # neither is its end
    st = bm.status(rowan.agent, rowan.root, rowan.world, NOW)
    assert st["due"] == ["hold"] and st["hold"] == {
        "goal": None, "phrase": "fill the well", "copy": False, "closed": "g-200-01",
        "sent": "2026-12-19T11:58:00", "until": "2026-12-19T12:28:00"}
    assert bm.owes(rowan.agent, rowan.root, rowan.world, NOW) == ""  # no record is owed for it
    said = _acted(rowan)
    lines = said[0].splitlines()
    assert len(said) == 1 and lines[0] == ("HOLD: your body is still at your aspire 'fill the well', sent at 2026-12-19T11:58:00, "
                                           "though g-200-01, the goal that recorded it, is closed or set aside.")
    assert "Do not send a second aspire before its goal entry is in your body log or 2026-12-19T12:28:00 has passed" in lines[1]
    assert "There is nothing to record." in lines[2] and "character-record.sh" not in said[0] and "body.sh aspire" not in said[0]
    assert "ask the selector NOW (bash core/scripts/goal-selector.sh)" in said[0]
    _log_of(rowan, _goal_entry(12))  # the act is over: with proof or without, nothing waits
    assert bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"] == [] and _acted(rowan) == ["body-manners: nothing is due."]


@pytest.mark.parametrize("queue, status, fields", [
    ("aspirations-archive.jsonl", "completed", {"status": "completed"}), ("aspirations.jsonl", "paused", {}),
    ("aspirations.jsonl", "active", {"status": "blocked", "recurring": True})],
    ids=["archived with its aspiration", "its aspiration set aside", "a check-up that was blocked"])
def test_a_wait_whose_goal_left_the_live_ones_is_still_that_goals(rowan, queue, status, fields):
    """The last one-off of an aspiration is archived with it. HOLD then said that no goal records the aspire and printed the record
    for another goal, which would have taken this act's entry."""
    record = goal("g-201-01", body_aspire=FILL, **fields)
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-200", [goal("g-200-02", title="meet the village")])])
    write_queue(rowan.agent / queue, [asp("asp-201", [record], status=status)])
    keep_aspire(rowan)
    assert bm.status(rowan.agent, rowan.root, rowan.world, NOW)["hold"]["closed"] == "g-201-01"
    said = _acted(rowan)[0]
    assert "though g-201-01, the goal that recorded it, is closed or set aside." in said and "character-record.sh" not in said
    if "status" not in fields or fields.get("recurring"):  # recorded failed, which put it off: nothing waits
        write_queue(rowan.agent / queue, [asp("asp-201", [dict(record, deferred_until="2026-12-19T12:29:00")], status=status)])
        assert bm.status(rowan.agent, rowan.root, rowan.world, NOW)["hold"] is None


@pytest.mark.parametrize("why, due", [
    ("the act failed on the Mind's word", []), ("lapsed", []), ("closed with its entry, which the log has dropped since", []),
    ("its entry was recorded after the close, and the log has dropped it since", []),
    ("the log cannot be read", []), ("the window is over", []), ("the record names no phrase", []),
    ("closed before the send", ["hold"]), ("the beat's marks", ["hold"])])
def test_what_ends_the_wait_of_a_closed_goal(rowan, why, due):
    keep_aspire(rowan, **({"marked_after": 68, "by": BEAT_MARK} if why == "the beat's marks" else {}))
    now, fields = NOW, {"body_aspire": FILL, "lastAchievedAt": "2026-12-19T11:59:00"}
    if why == "the act failed on the Mind's word":
        fields = {"body_aspire": FILL, "deferred_until": "2026-12-19T12:29:00"}
    elif why == "lapsed":
        fields = {"body_aspire": dict(FILL, lapsed_at="2026-12-19T11:59:30")}
    elif why.startswith("closed with its entry"):  # the recorder's own note says which send was proven
        fields["outcome_note"] = cl._proof_note(goal("g-200-01"), ("fill the well", NOW - timedelta(minutes=2)), "rowan-1.a", 9,
                                                "2026-12-19T11:58:40.000Z")
    elif why.startswith("its entry was recorded after"):
        fields["body_aspire"] = dict(FILL, outcome="done rowan-1.a:9")
    elif why == "the log cannot be read":  # a done may leave another writer's note as it was: only a log that was read tells
        (rowan.base / "log.txt").write_text("not a log page\n", encoding="utf-8")
    elif why == "the window is over":
        now = NOW + timedelta(minutes=28)
    elif why == "the record names no phrase":  # nothing says that this goal is closed
        fields = {"body_aspire": {"sent_at": FILL["sent_at"]}}
    elif why == "closed before the send":  # the goal's cycle of before: its own wait is the open one
        fields["lastAchievedAt"] = "2026-12-19T11:30:00"
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-200", [goal("g-200-01", recurring=True, **fields)])])
    st = bm.status(rowan.agent, rowan.root, rowan.world, now)
    assert st["due"] == due and (not due or st["hold"]["goal"] == ("g-200-01" if why == "closed before the send" else None))


OWED_RECORD = "body owes: the record of your aspire (run bash core/scripts/body-manners.sh act)"


@pytest.mark.parametrize("entry, reads, record", [
    (dict(_goal_entry(9), verdict="hollow", reason="arrival only"), "done (hollow: arrival only)",
     '--body-entry rowan-1.a:9 g-201-01 done "<note>"'),
    (_goal_entry(9), "done", '--body-entry rowan-1.a:9 g-201-01 done "<note>"'),
    (dict(_goal_entry(9, "unmet"), reason="end state not met: open"), "unmet (end state not met: open)", 'g-201-01 failed "<why>"'),
    (dict(_goal_entry(9, "failed"), reason="no way `in`"), "failed (no way ?in?)", 'g-201-01 failed "<why>"'),
    (_goal_entry(9, "stuck"), "stuck", 'g-201-01 failed "<why>"')], ids=["done", "done, no verdict", "unmet", "failed", "stuck"])
def test_a_wait_whose_act_is_over_names_its_entry_and_the_whole_record(rowan, entry, reads, record):
    """HOLD went on saying the proof was awaited with the entry in the log, and left the source and the entry to look up. No
    leg of runs 3 and 4 of g-391-337 ever recorded a proven act."""
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-201", [goal("g-201-01", body_aspire=FILL)])])
    keep_aspire(rowan)
    _log_of(rowan, _goal_entry(4, title="light the lamp"), entry, _goal_entry(11, origin="seed"))
    said = _acted(rowan)
    lines = said[0].splitlines()
    # an act that ended otherwise than the Mind had said is asked about at once as well, by the same entry ()
    assert [text.split(":")[0] for text in said] == ["HOLD", *["KEEP (a surprise)"] * (entry["outcome"] == "unmet")]
    assert lines[0] == f"HOLD: your body log says how your aspire for g-201-01 went: entry rowan-1.a:9 reads {reads}."
    assert lines[2] == f"    bash core/scripts/character-record.sh --source world {record}"
    assert "Send no other aspire before this record." in lines[3] and "goal-selector.sh" in said[0]
    # a body may try a failed or stuck act again, so the wait may go on: only then is there a goal to pass over
    assert ("Unless your body is still at it" in lines[1]) == ("Pass over the goal that waits" in said[0]) == (entry["outcome"] != "done")
    # the SELECTION line and a rest's answer carry this, and run 5's Mind read no more than that line: act has to be named there,
    # but not on every pass while the body tries again, unless the Mind has nothing else to do. An unmet act isn't tried again.
    assert bm.owes(rowan.agent, rowan.root, rowan.world, NOW) == (OWED_RECORD if entry["outcome"] in ("done", "unmet") else "")
    assert bm.owes(rowan.agent, rowan.root, rowan.world, NOW, resting=True) == OWED_RECORD


def test_a_parked_mind_owes_no_record_of_an_act_its_body_did_before(rowan):
    """act tells it only to wait for its body, so the line must not send it there for a record. It does once the body is back."""
    write_queue(rowan.world / "aspirations.jsonl",
                [asp("asp-201", [goal("g-201-01", body_aspire=dict(FILL, sent_at="2026-12-19T11:50:00"))])])
    keep_aspire(rowan)
    did = dict(_goal_entry(9), t="2026-12-19T11:53:00.000Z")
    _log_of(rowan, did, DOWN)
    assert bm.owes(rowan.agent, rowan.root, rowan.world, NOW) == "body owes: park (run bash core/scripts/body-manners.sh act)"
    _log_of(rowan, did, DOWN, BACK)
    assert bm.owes(rowan.agent, rowan.root, rowan.world, NOW) == OWED_RECORD


@pytest.mark.parametrize("log", [
    [], [_goal_entry(9, title="light the lamp")], [_goal_entry(9, origin="seed")],
    [dict(_goal_entry(9), t="2026-12-19T11:56:59.000Z")], None], ids=["empty", "another act", "not the Mind's", "older", "unreadable"])
def test_a_wait_with_no_entry_of_its_own_still_waits(rowan, log):
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", body_aspire=FILL)])])
    keep_aspire(rowan)
    if log is None:
        (rowan.base / "log.txt").write_text("not a log page\n", encoding="utf-8")
    else:
        _log_of(rowan, *log)
    said = _acted(rowan)
    assert len(said) == 1 and said[0].startswith("HOLD: an aspire for g-101-01 waits for the body log's proof until 2026-12-19T12:28:00.")
    assert "<its source> --body-entry <logId>:<seq> g-101-01 done" in said[0]
    assert bm.owes(rowan.agent, rowan.root, rowan.world, NOW) == bm.owes(rowan.agent, rowan.root, rowan.world, NOW, resting=True) == ""


@pytest.mark.parametrize("outcome", ["done", "failed"])
def test_an_ended_wait_from_before_this_run_is_recorded_first_and_its_aspire_not_sent_again(rowan, outcome):
    """The body did it while the Mind was away. FIRST asked for that same aspire once more, above the record that ends it."""
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", body_aspire=FILL), goal("g-101-02")])])
    start_run(rowan, 1)
    _log_of(rowan, _goal_entry(9, outcome))
    record, first = _acted(rowan)
    assert f"entry rowan-1.a:9 reads {outcome}." in record and f"g-101-01 {outcome} " in record
    assert "from before this run and does not hold this run's first one." in record and "Send no other" not in record
    assert first.startswith("FIRST (this run)") and "once more" not in first and "Keys it lists now: well-7" in first
    assert "The goals the record takes: g-101-02 (agent)" in first and "g-101-01" not in first  # the record above closes that one


def test_a_recorders_rule_that_cannot_be_read_names_no_entry(rowan, monkeypatch, capsys):
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", body_aspire=FILL)])])
    keep_aspire(rowan)
    _log_of(rowan, _goal_entry(9))
    monkeypatch.setattr(bm, "SCRIPTS", rowan.base)
    assert _acted(rowan)[0].startswith("HOLD: an aspire for g-101-01 waits for the body log's proof")
    assert "the entry that ends the wait was not looked up (FileNotFoundError" in capsys.readouterr().err


def test_a_read_of_the_log_that_failed_is_made_again_for_the_next_who_asks(rowan):
    """The park's read failing for a moment must not cost the wait its entry, nor the keep ask the act it names."""
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", body_aspire=FILL)])])
    keep_aspire(rowan)
    body, said = BodyLog(_goal_entry(9), instead=[UNREADABLE[-2]]), []
    assert bm.act(rowan.agent, rowan.root, rowan.world, NOW, FakeRunner(rowan), said.append, body) == 0
    assert "entry rowan-1.a:9 reads done." in said[0]


# --- the loop's own looks at the body log are not the Mind's recalls () ------------------------------------------
# Run 5 of : the loop's own checks used most of the 150 reads an hour, and at minute 36.7 the Mind could not read the
# answer to its own question. The vessel's tool leaves one form uncounted, and every look of the loop's asks in it.

@pytest.mark.parametrize("out", ["a goal's aspire", "an aspire no goal records", "one whose wait is over", "none"])
def test_no_look_of_the_loops_counts_against_the_minds_recalls(rowan, monkeypatch, out):
    waits, over = out == "a goal's aspire", out == "one whose wait is over"
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", body_aspire=FILL if waits else None)])])
    start_run(rowan, 40 if over else 15)
    write_diary(rowan, [(5, "did a thing")])
    if out != "none":
        keep_aspire(rowan, minutes_ago=35 if over else 2)
    body, said = BodyLog(dict(BACK, seq=6), _goal_entry(8, "stuck"), _goal_entry(20, origin="seed"), _goal_entry(30)), []
    monkeypatch.setattr(bm, "_run_body", body)
    assert bm.act(rowan.agent, rowan.root, rowan.world, NOW, FakeRunner(rowan), said.append) == 0
    assert said[-1].startswith("KEEP") and "rowan-1.a:30" in said[-1]
    assert not waits or "entry rowan-1.a:30 reads done." in said[0]
    asked = len(body.asked)
    bm.status(rowan.agent, rowan.root, rowan.world, NOW)
    bm.owes(rowan.agent, rowan.root, rowan.world, NOW)
    assert body.counted == [] and asked >= 1
    # nothing new was written: each of the two asks what is new of the body, and while an aspire is out what is new of its goals
    assert len(body.asked) - asked <= 2 * 3


def test_the_first_look_of_a_run_asks_only_how_the_body_is(rowan):
    """The first aspire has two minutes, and the goal entries of a full log take a call each: they wait until one is needed."""
    body = BodyLog(*(_goal_entry(n, "failed", origin="seed") for n in range(2, 90)))
    said = []
    assert bm.act(rowan.agent, rowan.root, rowan.world, NOW, FakeRunner(rowan), said.append, body) == 0
    assert said[0].startswith("FIRST") and len(body.asked) == 1


@pytest.mark.parametrize("keeps", [False, True])
@pytest.mark.parametrize("seed", range(12))
def test_a_look_says_what_a_read_of_the_whole_log_would(rowan, seed, keeps):
    """A body's log grows, drops its oldest entries, gives no answer now and then, and is replaced by the next body's, with looks
    in between. The goals named are always the ones the log holds, and the body's state is the newest that the log told.
    In a log that `keeps` only the goals are looked for: it still holds them when the entries around them are gone."""
    import random
    rng, lives = random.Random(seed), 0
    # `life` is what the log told of the body's life, and `upto` the entry the last look ended at.
    body, life, upto = BodyLog(past=2, keeps=keeps), [], 0
    for _ in range(120):
        for _ in range(rng.choice([0, 1, 1, 2, 7])):
            seq = max(body.last, 2) + rng.choice([1, 1, 2, 15])
            body.add(rng.choice([dict(DOWN, seq=seq), dict(BACK, seq=seq), dict(BAND, seq=seq), _goal_entry(seq, "failed"),
                                 _goal_entry(seq), _goal_entry(seq, origin="operator"), {"seq": seq, "kind": "retract"}]))
        body.first = max(body.first, body.last - rng.choice([400, 60, 20]))
        if rng.random() < 0.04:
            lives += 1
            body, life, upto = BodyLog(log_id=f"rowan-1.{lives}", past=rng.choice([None, 2]), keeps=keeps), [], 0
        body.instead = [rng.choice(UNREADABLE)] * rng.choice([0] * 9 + [1])
        look = _look(rowan, body)
        for kind in ["goal"] if keeps else rng.sample(["health", "goal"], rng.choice([1, 2])):
            seen = look(kind)
            if seen is False:  # only a call that failed says so, and the next who asks looks again
                assert body.asked and not body.instead
                seen = look(kind)
            assert seen[0] == body.log_id and look(kind) == seen
            held = [e for seq, e in sorted(body.entries.items()) if (keeps or seq >= body.first) and bm._look_keeps(kind, e)]
            if kind == "health":
                missed = upto + 1 < body.first  # entries went by unseen, so nothing from before them stands
                held = life = held[-1:] or ([] if missed else life)
                upto = body.last
            assert seen[1] == held[-bm.LOOK_KEEPS[kind]:]
        assert body.counted == []


def test_an_entry_the_log_dropped_is_no_longer_offered(rowan):
    """A record that cites one is refused, and a refused record is an error the loop led the Mind into."""
    body = BodyLog(_goal_entry(9), _goal_entry(30), _goal_entry(31, origin="seed"))
    assert [e["seq"] for e in bm.own_goal_entries(rowan.root, _look(rowan, body))[1]] == [30, 9]
    body.first = 25
    assert [e["seq"] for e in bm.own_goal_entries(rowan.root, _look(rowan, body))[1]] == [30]
    body.first = 31
    assert bm.own_goal_entries(rowan.root, _look(rowan, body)) == ("rowan-1.a", [])


def test_an_end_seen_once_is_still_offered_when_hundreds_of_entries_went_by(rowan):
    """A look is made again before the Mind has recorded its goal's end, and on a busy body hundreds of entries lie between."""
    body = BodyLog(_goal_entry(9), keeps=True)
    assert [e["seq"] for e in bm.own_goal_entries(rowan.root, _look(rowan, body))[1]] == [9]
    body.first, body.last = 700, 1100
    assert [e["seq"] for e in bm.own_goal_entries(rowan.root, _look(rowan, body))[1]] == [9]


def test_a_look_asks_no_more_than_it_needs(rowan):
    """Each call starts the body's tool, and a round looks for the goal entries more than once."""
    body = BodyLog(*(_goal_entry(n) for n in range(1, 41)))
    assert len(_look(rowan, body)("goal")[1]) == 40
    body.first, asked, look = 40, len(body.asked), _look(rowan, body)
    seen = look("goal")
    assert [e["seq"] for e in seen[1]] == [40] and look("goal") == seen
    assert len(body.asked) - asked == 3  # what is new, the oldest entry still held, and that it is the one kept


def test_a_log_that_changes_during_a_look_names_nothing_of_the_one_before(rowan):
    """The body's server starts again between the look's last page and its check of what the log still holds."""
    old, new = BodyLog(_goal_entry(9)), BodyLog(_goal_entry(9), log_id="rowan-1.b")
    assert _look(rowan, lambda root, args: (old if "--kind" in args else new)(root, args))("goal") is False
    log_id, entries = _look(rowan, new)("goal")
    assert log_id == "rowan-1.b" and [e["seq"] for e in entries] == [9]


def test_a_look_that_runs_out_of_time_goes_on_where_it_stopped(rowan, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(bm, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    body = BodyLog(*(_goal_entry(n) for n in range(1, 13)))

    def slow(root, args):
        clock[0] += 10
        return body(root, args)
    assert bm.own_goal_entries(rowan.root, _look(rowan, slow)) is None and len(body.asked) == 5  # 45 s are up
    assert bm.own_goal_entries(rowan.root, _look(rowan, slow)) is None and len(body.asked) == 10
    assert len(bm.own_goal_entries(rowan.root, _look(rowan, slow))[1]) == 12 and len(body.asked) == 13


@pytest.mark.parametrize("odd", ["", "{half", "[]", '{"goal": 3, "health": null}', '{"goal": {"log_id": 7, "cursor": 30, "entries": []}}',
                                 '{"goal": {"log_id": "", "cursor": 30, "entries": []}}',
                                 '{"goal": {"log_id": "rowan-1.a", "cursor": "30", "entries": []}}',
                                 '{"goal": {"log_id": "rowan-1.a", "cursor": 30, "entries": [{"kind": "goal"}]}}',
                                 '{"goal": {"log_id": "rowan-1.a", "cursor": 30}}'])
def test_a_memory_that_does_not_read_as_one_is_no_memory(rowan, odd):
    (rowan.session / bm.LOOK_STATE).write_text(odd, encoding="utf-8")
    body = BodyLog(_goal_entry(9), dict(DOWN, seq=12))
    look = _look(rowan, body)
    assert [e["seq"] for e in look("goal")[1]] == [9] and [e["seq"] for e in look("health")[1]] == [12]


def test_a_memory_that_cannot_be_written_costs_only_the_next_look(rowan, monkeypatch, capsys):
    monkeypatch.setattr(bm, "LOOK_STATE", "no-such-folder/body-look.json")
    body = BodyLog(_goal_entry(9), dict(DOWN, seq=12))
    for _ in range(2):
        look = _look(rowan, body)
        assert [e["seq"] for e in look("goal")[1]] == [9] and bm.body_down_read(rowan.root, look) == DOWN_AT
    assert "body-look.json could not be written" in capsys.readouterr().err


def test_the_wait_says_which_goal_to_pass_over(vessel):
    """The selector offers the goal that waits too, and often first: its skill would send its aspire again."""
    text = bm.hold_text({"goal": "g-200-01", "until": iso(NOW), "sent": iso(NOW - timedelta(minutes=5))}, "zed", NOW)
    assert "Pass over the goal that waits, and any other that needs an aspire of its own: take the next." in text


@pytest.mark.parametrize("run", [None, NOW])
def test_the_wait_says_what_to_do_when_the_body_cannot_find_the_target(vessel, run):
    """The world takes such an aspire and says so in its answer. No entry comes, so the wait would last its 30 minutes. It counts
    as no second aspire only when the goal is recorded failed first and the next one goes to another key (g-391-337)."""
    hold = {"goal": "g-200-01", "until": iso(NOW), "sent": iso(NOW - timedelta(minutes=5))}
    text = " ".join(bm.hold_text(hold, "zed", NOW, run).split())
    assert "said \"placeable\": false, no proof will come" in text
    assert "character-record.sh --source <its source> g-200-01 failed \"<why>\" and aspire at another key, one you have perceived." in text
    entry = {"seq": 9, "outcome": "done"}
    assert "placeable" not in bm.hold_text(hold, "zed", NOW, run, ("world", "rowan-1.a:9", entry))  # it has its proof
    assert "placeable" not in bm.hold_text(hold, "zed", NOW, run, None, False)  # a whole environment's resident


def test_a_whole_environments_resident_reads_the_hold_it_always_did(vessel, commons):
    give_body(vessel)
    for place, said in ((vessel, True), (commons, False)):
        write_queue(place.world / "aspirations.jsonl", [asp("asp-201", [goal("g-201-01", **_waiting())])])
        lines = []
        bm.act(place.agent, place.root, place.world, NOW, run=lambda *a, **k: (0, ""), out=lines.append, body_run=BodyLog())
        assert ("placeable" in "\n".join(lines)) is said and "HOLD: an aspire for g-201-01" in "\n".join(lines)


def test_the_wait_prints_the_code_a_claim_past_its_goal_needs(vessel):
    """The goal that waits is often the selector's first, and the claim refuses any other goal without a code. So the text
    that says to pass over it names one, and the claim's own gate takes it."""
    gate = _load("scorer_verdict_gate_bm", "scorer-verdict-gate.py")
    hold = {"goal": "g-200-01", "until": iso(NOW), "sent": iso(NOW - timedelta(minutes=5))}
    first = {"top_goal_id": "g-200-01", "ts": NOW.strftime("%Y-%m-%dT%H:%M:%S")}
    code = re.search(r"--deviation (\S+):", bm.hold_text(hold, "zed", NOW)).group(1)
    assert gate.evaluate(first, "g-300-01", "", NOW)[0] == 2
    allowed, said, logged = gate.evaluate(first, "g-300-01", code, NOW)
    assert (allowed, said) == (0, "") and logged["code"] == code


# --- the session manifest registers the state files -------------------------------------------------------------------

@pytest.mark.parametrize("const", ["MANNERS_STATE", "LEARN_STATE", "PARK_STATE", "LOOK_STATE"])
def test_each_state_file_the_manners_write_is_registered_in_the_session_manifest(const):
    """session-manifest.yaml is the one list of what may live in <agent>/session/: a file it does not name is an orphan
    finding of the desync check (guard-1076 is why the registry is read, not assumed). Renaming a state-file constant
    here has to move its row there."""
    import yaml
    manifest = yaml.safe_load((PROJECT / "core" / "config" / "session-manifest.yaml").read_text(encoding="utf-8"))
    rows = [row for row in manifest["files"] if row.get("file") == getattr(bm, const)]
    assert len(rows) == 1, getattr(bm, const)
    row = rows[0]
    assert row["sync_tier"] == "machine_local"  # the run key is this machine's agent-state mtime: never synced
    assert row["recovery_action"] == "preserve"
    assert row["required_when_idle"] is False and row["required_when_running"] is False
    assert "body_manners.py" in row["writer"]


# --- the init scripts: the guarded seeding step, replayed from each script's own text ---------------------------------

def _between(path, start, end):
    text = path.read_text(encoding="utf-8")
    first = text.index(start)
    return text[first:text.index(end, first)]


@pytest.fixture()
def init_root(tmp_path):
    """A root that holds only what the guarded steps touch: body_manners.py (so its predicate reads THIS root), the
    shipped seed files and a no-op stand-in for the progress recompute."""
    base = tmp_path / "game"
    scripts = base / "mind" / "core" / "scripts"
    config = base / "mind" / "core" / "config"
    scripts.mkdir(parents=True)
    config.mkdir(parents=True)
    shutil.copy(CORE_SCRIPTS / "body_manners.py", scripts / "body_manners.py")
    (scripts / "aspirations.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    for name in bm.FRAMEWORK_SEED_FILES:
        shutil.copy(PROJECT / "core" / "config" / name, config / name)
    (base / "mind" / "world").mkdir()
    (base / "mind" / "agent").mkdir()
    return types.SimpleNamespace(base=base, core=base / "mind" / "core", config=config, world=base / "mind" / "world",
                                 agent=base / "mind" / "agent")


def _replay(block, init_root, extra_env=None, prelude=""):
    # CORE_ROOT, CONFIG, WORLD and AGENT are plain shell variables in the real scripts (_paths.sh keeps CORE_ROOT
    # unexported on purpose; init-world.sh and init-agent.sh set the rest), so a child process sees one only when its
    # call site passes it. Exporting them here hid a body-present branch whose Python read them from os.environ: every
    # Mind with a body failed its birth at init-agent.sh (). Set them in the shell, never in the environment.
    shell_vars = {"CORE_ROOT": str(init_root.core), "CONFIG": str(init_root.config), "WORLD": str(init_root.world),
                  "AGENT": str(init_root.agent)}
    env = {k: v for k, v in os.environ.items() if k not in shell_vars}
    env["STORAGE_BACKEND"] = "local"
    env.update(extra_env or {})
    assigns = "".join("%s=%s\n" % (k, shlex.quote(v)) for k, v in shell_vars.items())
    proc = subprocess.run([BASH, "-c", assigns + prelude + block], capture_output=True, text=True, timeout=120, env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # the real scripts run under set -e, so a Python traceback inside a replayed block is fatal there; here it would
    # only leave stdout empty, so name it
    assert "Traceback" not in proc.stderr, proc.stderr
    return proc.stdout


def _world_block():
    return _between(CORE_SCRIPTS / "init-world.sh", 'if seed_needed "$WORLD/aspirations.jsonl"; then',
                    'if seed_needed "$WORLD/aspirations-archive.jsonl"; then')


def _agent_block():
    return _between(CORE_SCRIPTS / "init-agent.sh", "BODY_HERE=0\n", "# Single recompute after all aspirations are assembled")


def test_init_world_seeds_no_maintenance_aspiration_for_a_mind_with_a_body(init_root):
    out = _replay(_world_block(), init_root, prelude="seed_needed() { return 0; }\n")
    assert "Seeded world aspirations.jsonl" in out  # the control: no body verb here
    assert (init_root.world / "aspirations.jsonl").read_bytes() == (init_root.config / "world-aspirations-initial.jsonl").read_bytes()
    (init_root.base / "bin").mkdir()
    (init_root.base / "bin" / "body.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    other = types.SimpleNamespace(**{**vars(init_root), "world": init_root.base / "mind" / "world2"})
    other.world.mkdir()
    out = _replay(_world_block(), other, prelude="seed_needed() { return 0; }\n")
    assert "Created empty world aspirations.jsonl" in out
    assert (other.world / "aspirations.jsonl").read_bytes() == b""


@pytest.mark.parametrize("mode", ["first", "subsequent"])
def test_init_agent_seeds_the_maintenance_aspirations_only_without_a_body(init_root, mode):
    initial = (init_root.config / "agent-aspirations-initial.jsonl").read_bytes()
    onboard = (init_root.config / "agent-aspirations-onboard.jsonl").read_bytes()
    out = _replay(_agent_block(), init_root, {"AGENT_MODE": mode})  # the control: no body verb here
    expected = initial + (onboard if mode == "subsequent" else b"")
    assert (init_root.agent / "aspirations.jsonl").read_bytes() == expected
    assert "Seeded agent aspirations" in out
    (init_root.base / "bin").mkdir()
    (init_root.base / "bin" / "body.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    with_body = types.SimpleNamespace(**{**vars(init_root), "agent": init_root.base / "mind" / "agent2"})
    with_body.agent.mkdir()
    out = _replay(_agent_block(), with_body, {"AGENT_MODE": mode})
    queue = with_body.agent / "aspirations.jsonl"
    assert "Body present" in out
    # : a body Mind KEEPS the learning-loop seeds (KEPT_SEED_KEYS) — asp-001 "Maintain Agent Health"
    # is the Mind's own background learning and runs under the body. Only the fleet-only seeds stay out.
    assert "learning-loop seeds" in out
    kept_lines = [ln for ln in initial.splitlines(keepends=True) if ln.strip()]
    kept_ids = []
    for ln in kept_lines:
        asp = json.loads(ln)
        if bm._seed_key(asp) in bm.KEPT_SEED_KEYS:
            kept_ids.append(asp["id"])
    assert kept_ids == ["asp-001"], kept_ids  # the one kept seed: asp-001 "Maintain Agent Health"
    queue_ids = [a["id"] for a in bm._read_queue(queue)]
    assert queue_ids == kept_ids, queue_ids
    keys = bm.framework_seed_keys(init_root.base / "mind")
    # the non-kept framework seeds are gone; the kept one is present and NOT filtered (it is offered)
    assert [a for a in bm._read_queue(queue) if bm.is_framework_seed(a, keys) and not bm.is_kept_seed(a)] == []
    assert [a["id"] for a in bm._read_queue(queue) if bm.is_kept_seed(a)] == kept_ids
    # subsequent body Minds also skip the fleet-only onboarding seed (asp-003)
    assert "Orient and Specialize" not in out


def test_both_init_scripts_ask_the_one_predicate():
    for name in ("init-world.sh", "init-agent.sh"):
        text = (CORE_SCRIPTS / name).read_text(encoding="utf-8")
        assert 'python3 "$CORE_ROOT/scripts/body_manners.py" present' in text, name


# --- : what the body is owed reaches the Mind, and the ask names a goal the record takes -----------------


def test_owed_words_name_what_is_due_and_say_nothing_without_a_body(vessel):
    write_diary(vessel, [(3, "walked to the well")])
    start_run(vessel, bm.LEARN_FIRST_MINUTES + 1)
    assert bm.owes(vessel.agent, vessel.root, vessel.world, NOW) == ""
    give_body(vessel)
    assert bm.owes(vessel.agent, vessel.root, vessel.world, NOW) == (
        "body owes: a first aspire, keep (run bash core/scripts/body-manners.sh act)")


def test_the_first_ask_names_the_goals_the_record_takes_and_leaves_the_choice_to_the_mind(vessel):
    seed_agent_queue(vessel)
    seeds = bm._read_queue(vessel.agent / "aspirations.jsonl")
    write_queue(vessel.agent / "aspirations.jsonl", seeds + [asp("asp-101", [goal("g-101-01", title="walk to the well")])])
    pairs = bm.recordable_goals(vessel.agent, vessel.world, vessel.root)
    assert [(s, g["id"]) for s, g in pairs] == [("agent", "g-101-01")]  # the framework's upkeep is left out
    text = bm.first_text(vessel.agent, goals=pairs)
    assert 'bash core/scripts/character-record.sh --source <its source> <goal-id> sent "<the goal phrase>"' in text
    assert "The goals the record takes: g-101-01 (agent) walk to the well. Put in the id and the source of the one your aspire serves." in text
    assert "add its goal first" not in text


def test_the_asks_name_a_goal_by_its_whole_title(rowan):
    """: the title was cut at 40 characters, with nothing to show for it. A Mind read "Walk to a part of this place I have
    not ", put "been" behind it, and closed the goal after the walk. It never learnt that the goal goes on to keep a map."""
    title = "Walk to a part of this place I have not visited yet, note what it is for, and keep my map of this place up to date"
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", title=title)])])
    [first] = _acted(rowan)
    keep_aspire(rowan, goal="walk to the well")
    [hold] = _acted(rowan)
    for said in (first, hold):
        assert f"The goals the record takes: g-101-01 (agent) {title}. Put in the id" in said


@pytest.mark.parametrize("title, shown", [
    ("a" * bm.GOAL_TITLE_CHARS, "a" * bm.GOAL_TITLE_CHARS),
    ("a" * (bm.GOAL_TITLE_CHARS + 1), "a" * (bm.GOAL_TITLE_CHARS - 3) + "..."),  # what is cut shows as cut
    ("去看看我还没去过的地方", "去看看我还没去过的地方"),
    ('say "hi"; then\nrest `now` $(x)\u202e', "say ?hi?? then rest ?now? ?(x)?"),
])
def test_a_goal_is_named_in_any_language_and_without_marks_that_lead_astray(title, shown):
    assert bm.named_goals([("world", {"id": "g-101-01", "title": title})]) == f"g-101-01 (world) {shown}"


def test_no_ask_puts_the_first_open_goal_into_its_command(rowan):
    """: the first open goal was a writing goal. The command had its id, the Mind filled in the lamp it aimed at, and the
    lamp's proof completed the writing goal. Typed with the goal left open, nothing goes out and nothing is recorded."""
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", title="Write down what I heard"),
                                                                    goal("g-101-02", title="Light the lamp by the gate")])])
    [first] = _acted(rowan)
    command = first.split("Send it like this: ", 1)[1].splitlines()[0]
    command = command.replace("<key>", "well-7").replace("<the goal phrase>", "light the lamp")
    assert _typed(rowan, command) != 0 and _recorded(rowan) is None and not (rowan.base / "aspire.last").exists()
    keep_aspire(rowan, goal="light the lamp")
    [hold] = _acted(rowan)
    command = next(line.strip() for line in hold.splitlines() if "character-record.sh" in line)
    assert _typed(rowan, command) != 0 and _recorded(rowan) is None
    for said in (first, hold):
        assert "g-101-01 (agent) Write down what I heard; g-101-02 (agent) Light the lamp by the gate" in said
        assert not re.search(r"character-record\.sh [^\n]*g-101-0", said)


def _file_into_the_upkeep(place, **fields):
    """A one-off goal in asp-001 of the agent queue, as aspirations-add-goal.sh leaves it there: the add stamps its filer. The
    world queue holds a goal of the character's own."""
    seed_agent_queue(place)
    seeds = bm._read_queue(place.agent / "aspirations.jsonl")
    seeds[0]["goals"].append(goal("g-001-11", title="see who sits at the well", filed_by_agent="rowan", **fields))
    write_queue(place.agent / "aspirations.jsonl", seeds)
    write_queue(place.world / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", title="fill the well")])])


def test_a_goal_filed_into_the_upkeep_is_named_after_the_characters_own(rowan):
    _file_into_the_upkeep(rowan)
    pairs = bm.recordable_goals(rowan.agent, rowan.world, rowan.root)
    assert [(s, g["id"]) for s, g in pairs] == [("world", "g-101-01"), ("agent", "g-001-11")]  # none of the framework's own
    said = "\n".join(_acted(rowan))
    assert "The goals the record takes: g-101-01 (world)" in said and "; g-001-11 (agent) see who sits at the well" in said


def test_the_asks_print_no_ready_record_for_a_goal_that_may_be_a_scripts(rowan):
    """omni on 612: a script files goals there too, such as the ritual of a starved cadence. With no goal of the character's own
    open, a record typed as printed closed the ritual, and it never ran. So the asks name the goal and leave the choice open."""
    _file_into_the_upkeep(rowan)
    seeds = bm._read_queue(rowan.agent / "aspirations.jsonl")
    seeds[0]["goals"].append(goal("g-001-12", "completed", filed_by_agent="rowan"))  # closed, so the record takes it no more
    write_queue(rowan.agent / "aspirations.jsonl", seeds)
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", "completed", title="fill the well")])])
    pairs = bm.recordable_goals(rowan.agent, rowan.world, rowan.root)
    assert [(s, g["id"]) for s, g in pairs] == [("agent", "g-001-11")]
    [first] = _acted(rowan)
    keep_aspire(rowan, goal="water the garden")
    [hold] = _acted(rowan)
    assert hold.startswith("HOLD: your body is at your aspire 'water the garden'")
    for said, whose in ((first, "your"), (hold, "the")):
        assert "character-record.sh --source <its source> <goal-id> sent" in said and "--source agent" not in said
        assert ("The goals the record takes: g-001-11 (agent) see who sits at the well. "
                f"Put in the id and the source of the one {whose} aspire serves. If it serves none of them, add its goal first.") in said


def test_an_aspire_for_a_filed_goal_that_the_body_never_took_is_asked_for_once_more(rowan):
    _file_into_the_upkeep(rowan, body_aspire=send(1))
    first, hold = _acted(rowan)
    assert "so send the one for g-001-11 once more" in first and hold.startswith("HOLD: an aspire for g-001-11 waits")
    assert "Record nothing: g-001-11 already waits for its proof." in first and "character-record.sh" not in first


def test_an_aspire_for_a_goal_filed_into_the_upkeep_waits_and_its_entry_ends_the_wait(rowan):
    _file_into_the_upkeep(rowan, body_aspire=send(2))
    keep_aspire(rowan, goal="go and water the garden")
    st = bm.status(rowan.agent, rowan.root, rowan.world, NOW)
    assert st["due"] == ["hold"] and st["hold"]["goal"] == "g-001-11"
    assert "waits for the body log's proof" in "\n".join(_acted(rowan))
    entry = {"seq": 7, "t": iso(NOW - timedelta(minutes=1)), "kind": "goal", "origin": "mind", "outcome": "done",
             "title": "go and water the garden"}
    _log_of(rowan, entry)
    assert "character-record.sh --source agent --body-entry rowan-1.a:7 g-001-11 done" in "\n".join(_acted(rowan))


@pytest.mark.parametrize("outcome, printed", [("done", ["--body-entry", "rowan-1.a:7", "g-001-01", "done", "<note>"]),
                                              ("failed", ["g-001-01", "failed", "<why>"])])
def test_an_aspire_for_an_upkeep_goal_waits_and_holds_printed_record_ends_the_wait(rowan, monkeypatch, capsys, outcome, printed):
    """The framework's own goals are offered to a Mind with a body, and run 4's one loop sent two aspires for them. HOLD names
    such a wait, and the record it prints is taken: it says how the send went, and the goal stays the loop's to close."""
    seed_agent_queue(rowan)
    seeds = bm._read_queue(rowan.agent / "aspirations.jsonl")
    upkeep = seeds[0]["goals"][0]
    upkeep["body_aspire"] = send(2)
    write_queue(rowan.agent / "aspirations.jsonl", seeds)
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", title="fill the well")])])
    keep_aspire(rowan, goal="go and water the garden")
    st = bm.status(rowan.agent, rowan.root, rowan.world, NOW)
    assert st["due"] == ["hold"] and st["hold"]["goal"] == upkeep["id"]
    entry = {"seq": 7, "t": iso(NOW - timedelta(minutes=1)), "kind": "goal", "origin": "mind", "outcome": outcome,
             "title": "go and water the garden"}
    _log_of(rowan, entry)
    said = "\n".join(_acted(rowan))
    argv = shlex.split(next(l for l in said.splitlines() if "character-record.sh" in l))
    assert argv[2:] == ["--source", "agent", *printed]
    _record_on(monkeypatch, rowan)
    ran = []
    monkeypatch.setattr(cl, "_run", lambda argv, timeout, text=None, env=None, cwd=None: (
        (0, raw_page([json.dumps(entry)])) if Path(argv[1]).name == "body.sh" else (ran.append(argv[1:]), (0, ""))[1]))
    assert cl.main(["record", *argv[2:]]) == 0
    assert json.loads(capsys.readouterr().out)["recorded"] == outcome
    assert [Path(a[0]).name for a in ran] == ["aspirations-update-goal.sh", "execution-diary.sh"]
    upkeep["body_aspire"] = json.loads(ran[0][5])
    write_queue(rowan.agent / "aspirations.jsonl", seeds)
    assert "hold" not in bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"]


def test_act_hands_the_first_ask_the_goals_of_the_queue(rowan):
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", title="fill the well")])])
    said = "\n".join(_acted(rowan))
    assert "The goals the record takes: g-101-01 (agent) fill the well." in said


def _record_on(monkeypatch, place):
    monkeypatch.setattr(cl, "AGENT_DIR", place.agent)
    monkeypatch.setattr(cl, "WORLD_DIR", place.world)
    monkeypatch.setattr(cl, "PROJECT_ROOT", place.root)
    monkeypatch.setattr(cl, "_now", lambda: NOW)


def test_a_refused_send_record_still_remembers_the_aspire_the_body_took(rowan, monkeypatch, capsys):
    keep_aspire(rowan)  # the Mind sent it and the body took it
    _record_on(monkeypatch, rowan)
    assert cl.record("g-404-01", "sent", "fill the well") == cl.RC_NOT_SENT
    for name in ("aspire.last", "aspire.sent"):  # the Mind cleared its finished aspire
        (rowan.base / name).unlink()
    assert bm.first_aspire(rowan.agent, rowan.root, NOW)["due"] is False
    keep_aspire(rowan, marked_after=60, by="boot-1:97")  # a body that restarted is still owed one
    assert bm.first_aspire(rowan.agent, rowan.root, NOW)["due"] is True


def _recording(monkeypatch, place, entry=None):
    """cl.record on this home; returns the list its goal writes go to, as (script, arguments). `entry` is all the body log holds."""
    _record_on(monkeypatch, place)
    ran = []
    monkeypatch.setattr(cl, "_run", lambda argv, timeout, text=None, env=None, cwd=None: (
        (0, raw_page([json.dumps(entry)])) if Path(argv[1]).name == "body.sh" else (ran.append((Path(argv[1]).name, argv[2:])), (0, ""))[1]))
    return ran


def _asked_after_sent(capsys, *argv):
    assert cl.main(["record", *argv]) == 0
    return json.loads(capsys.readouterr().out.splitlines()[-1])["reflect"]


@pytest.mark.parametrize("words", ["see what the well needs", "<the goal phrase>"], ids=["its own", "the blank, as printed"])
def test_a_send_recorded_in_other_words_is_told_whose_words_its_proof_carries(rowan, monkeypatch, capsys, words):
    """The body's entry has the words of the call. Recorded in other ones, the act is done, never proven, and done again after the
    wait. The Mind reads that at the record, and the command it reads there is the record that finds the proof."""
    entry = {"seq": 7, "t": iso(NOW - timedelta(minutes=1)), "kind": "goal", "origin": "mind", "outcome": "done",
             "title": "fill Bob's well"}
    own = goal("g-001-01")
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-001", [own])])
    keep_aspire(rowan, goal="fill Bob's well")
    ran = _recording(monkeypatch, rowan, entry)

    def done():
        write_queue(rowan.world / "aspirations.jsonl", [asp("asp-001", [dict(own, body_aspire=json.loads(ran[0][1][-1]))])])
        return cl.record("g-001-01", "done", "the bucket is heavy", "world", "rowan-1.a:7")

    said = _asked_after_sent(capsys, "--source", "world", "g-001-01", "sent", words)
    assert f"does not keep this aspire: the last one it keeps is \"fill Bob's well\", sent at {iso(NOW - timedelta(minutes=2))}." in said
    assert json.loads(ran[0][1][-1]) == {"phrase": words, "sent_at": iso(NOW)} and done() == cl.RC_NO_PROOF
    argv = shlex.split(said.split("not be found: ", 1)[1])  # nothing stands behind the command
    assert " ".join(argv[:2]) == "bash core/scripts/character-record.sh"
    ran.clear()
    assert "does not keep this aspire" not in _asked_after_sent(capsys, *argv[2:])
    assert json.loads(ran[0][1][-1]) == {"phrase": "fill Bob's well", "sent_at": iso(NOW - timedelta(minutes=2))} and done() == 0


def test_a_send_recorded_in_other_words_is_not_offered_for_a_goal_the_kept_words_are_not_of(rowan, monkeypatch, capsys):
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-001", [goal("g-001-01", title="Write a letter home"),
                                                                    goal("g-001-02", title="Light the lamps by the gate")])])
    keep_aspire(rowan, goal="light the lamp")
    _recording(monkeypatch, rowan)
    said = _asked_after_sent(capsys, "--source", "world", "g-001-01", "sent", "write the letter")
    assert ('About "light the lamp": Its words fit another goal better, g-001-02 (world) Light the lamps by the gate, '
            "than the one you named, g-001-01 (world) Write a letter home.") in said
    assert said.endswith("the one you sent it for, or its proof will not be found: "
                         "bash core/scripts/character-record.sh --source <its source> <goal-id> sent 'light the lamp'")


@pytest.mark.parametrize("before", [None, "fill the well"], ids=["the first", "after one that another goal records"])
def test_a_send_recorded_after_a_refused_call_is_told_that_nothing_went_out(rowan, monkeypatch, capsys, before):
    """The body's tool refuses a key that no unit has and keeps nothing. Recorded all the same, HOLD asks for no second aspire,
    and the body stands idle for the whole wait."""
    now = datetime.now().replace(microsecond=0)
    start_run(rowan, 5, now)
    goals = [goal("g-001-01")]
    if before:
        keep_aspire(rowan, now=now)
        goals.append(goal("g-001-02", body_aspire={"phrase": before, "sent_at": iso(now - timedelta(minutes=2))}))
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-001", goals)])
    ran = _recording(monkeypatch, rowan)
    monkeypatch.setattr(cl, "_now", lambda: now)
    assert _typed(rowan, 'bash ../bin/body.sh aspire "the-village" "greet the baker"') != 0
    said = _asked_after_sent(capsys, "--source", "world", "g-001-01", "sent", "greet the baker")
    assert ("the last one it keeps is \"fill the well\"" if before else "it keeps none.") in said and "character-record.sh" not in said
    assert "ended in ERROR, nothing went out and no proof will come: correct it" in said and said.endswith("send it once more. That is not a second aspire.")
    assert [name for name, _ in ran] == ["aspirations-update-goal.sh", "execution-diary.sh"]  # taken all the same: no refusal
    assert _typed(rowan, 'bash ../bin/body.sh aspire "well-7" "greet the baker"') == 0  # corrected, as the answer says
    assert "does not keep this aspire" not in _asked_after_sent(capsys, "--source", "world", "g-001-01", "sent", "greet the baker")


@pytest.mark.parametrize("change, doubt", [
    ({}, False), ({"marked_after": None}, False), ({"digest": "0" * 16}, False), ({"goal": "Fill the Well!"}, False),
    ({"goal": "Fill the Well!", "marked_after": None}, False), ({"minutes_ago": 40, "run": 60}, True),
    ({"minutes_ago": 29, "run": 60}, False), ({"tool": "older"}, False), ({"loop": "small"}, None)],
    ids=["the world took it", "not answered yet", "the world refused it", "a capital and a mark", "a capital, and not answered yet",
         "the same words, 40 minutes ago", "the same words, 29 minutes ago", "a tool that keeps none", "the small loop"])
def test_a_send_record_doubts_only_an_aspire_that_the_body_does_not_keep(rowan, monkeypatch, capsys, change, doubt):
    """An aspire that the world did not take yet is sent again by the body itself, so its proof can still come."""
    start_run(rowan, change.pop("run", 3))
    tool, loop = change.pop("tool", None), change.pop("loop", None)
    keep_aspire(rowan, **change)
    if tool:
        give_body(rowan)
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-001", [goal("g-001-01")])])
    _recording(monkeypatch, rowan)
    monkeypatch.setattr(cl, "_runs_this_loop", lambda: bool(loop))
    assert cl.record("g-001-01", "sent", "fill the well", "world") == 0
    said = json.loads(capsys.readouterr().out).get("reflect")
    assert (said is None) if doubt is None else ("does not keep this aspire" in said) is doubt


def test_a_kept_aspire_that_cannot_be_read_leaves_the_record_as_it_was(rowan, monkeypatch, capsys):
    keep_aspire(rowan)
    write_queue(rowan.world / "aspirations.jsonl", [asp("asp-001", [goal("g-001-01")])])
    ran = _recording(monkeypatch, rowan)
    (rowan.base / "aspire.last").write_text("{", encoding="utf-8")
    assert "does not keep this aspire" not in _asked_after_sent(capsys, "--source", "world", "g-001-01", "sent", "fill the well")
    assert json.loads(ran[0][1][-1]) == {"phrase": "fill the well", "sent_at": iso(NOW)}
    keep_aspire(rowan)
    monkeypatch.setattr(bm, "aspire_records", lambda *a, **k: 1 / 0)
    assert cl.record("g-001-01", "sent", "fill the well", "world") == 0 and "was not read: ZeroDivisionError" in capsys.readouterr().err


def test_an_idle_sleeps_end_says_what_the_body_is_owed(tmp_path):
    """The real sleep script in a tmp tree; body_manners.py is a stand-in that answers only the owes verb."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    agent = tmp_path / "agent"
    (agent / "session").mkdir(parents=True)
    shutil.copy(CORE_SCRIPTS / "interruptible-sleep.sh", scripts / "interruptible-sleep.sh")
    (scripts / "_paths.sh").write_text(f'AGENT_DIR="{agent.as_posix()}"\nPROJECT_ROOT="{tmp_path.as_posix()}"\n',
                                       encoding="utf-8", newline="\n")
    (scripts / "background-jobs.sh").write_text("exit 0\n", encoding="utf-8", newline="\n")
    (scripts / "body_manners.py").write_text(
        "import sys\nif sys.argv[1:] == ['owes']:\n    print('body owes: keep (stand-in)')\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("QUIESCENCE_SLEEP", "DRY_SLEEP", "EXTERNAL_WAIT")}

    def slept(rc=0, **flags):
        done = subprocess.run([BASH, str(scripts / "interruptible-sleep.sh"), "1"], capture_output=True, text=True,
                              env={**env, **flags}, timeout=60)
        assert done.returncode == rc, done.stderr
        return done.stdout

    assert "body owes: keep (stand-in)" in slept(QUIESCENCE_SLEEP="1")
    assert "body owes: keep (stand-in)" in slept(DRY_SLEEP="1")
    assert "body owes" not in slept()  # a short backoff sleep says nothing
    say = tmp_path / ".say"
    say.write_text("hello", encoding="utf-8")
    woken = slept(rc=2, QUIESCENCE_SLEEP="1", MIND_SAY_FILE=say.as_posix())  # a wake keeps its exit code
    assert "WAKE_SOURCE say" in woken and "body owes: keep (stand-in)" in woken
    say.unlink()
    (agent / "session" / "stop-requested").write_text("", encoding="utf-8")
    assert "body owes" not in slept(QUIESCENCE_SLEEP="1")


def test_the_keep_ask_with_nothing_of_its_own_to_cite_offers_only_the_uncited_form():
    text = bm.keep_text({"since": "2026-12-19T11:00:00"}, acts=("rowan-1.a", []))
    assert "--not-an-act" in text and "--body-entry" not in text


def test_the_acts_offered_are_the_ones_since_the_last_line_that_cites_one(vessel):
    """A line kept without a citation used no act up (): before, one such line hid the walk it was not about."""
    give_body(vessel)
    start_run(vessel, 30)
    cited = {"created": "2026-12-19T11:00:00", "title": "kept once", "tags": [bm.KEPT_TAG], bm.KEPT_ENTRY_FIELD: "rowan-1.a:3"}
    uncited = [{"created": "2026-12-19T11:45:00", "title": "the lane is dark", "tags": [bm.KEPT_TAG]},
               _lesson(9, 19, "Look for the keeper first.", created="2026-12-19T11:46:00")]
    _bank(vessel, [cited] + uncited)
    log = BodyLog(dict(_goal_entry(3, title="old"), t="2026-12-19T10:00:00.000Z"),
                  dict(_goal_entry(9, title="new"), t="2026-12-19T11:30:00.000Z"))
    log_id, entries = bm.acts_since_kept(vessel.agent, vessel.world, vessel.root, _look(vessel, log))
    assert log_id == "rowan-1.a" and [e["seq"] for e in entries] == [9]


def _due(place):
    due = bm.next_due(place.agent, place.world, place.root, NOW)
    return due and (*due[:2], due[2]["id"])


def test_next_due_names_the_earliest_goal_that_comes_due(vessel):
    write_queue(vessel.agent / "aspirations.jsonl", [asp("asp-101", [
        goal("g-101-01", title="water the garden", recurring=True, interval_hours=4,
             lastAchievedAt=iso(NOW - timedelta(hours=1))),
        goal("g-101-02", title="sweep", deferred_until=iso(NOW + timedelta(hours=1))),
        goal("g-101-03", status="completed", deferred_until=iso(NOW + timedelta(minutes=1)))])])
    assert _due(vessel) == (NOW + timedelta(hours=1), "agent", "g-101-02")
    write_queue(vessel.agent / "aspirations.jsonl", [])
    assert _due(vessel) is None


def test_next_due_names_no_goal_the_selector_would_not_offer_then(vessel):
    soon, later = iso(NOW + timedelta(minutes=5)), iso(NOW + timedelta(hours=2))
    write_queue(vessel.agent / "aspirations.jsonl", [asp("asp-101", [
        goal("g-101-01", deferred_until=soon, participants=["user"]),
        goal("g-101-02", deferred_until=soon, intended_agent="rowan"),
        goal("g-101-03", deferred_until=soon, defer_reason="precondition_unmet: the gate is shut"),
        goal("g-101-04", deferred_until=soon, blocked_by=["g-101-05"]),
        goal("g-101-05", recurring=True, interval_hours=1, lastAchievedAt=iso(NOW), cadence_signal={"type": "x"}),
        goal("g-101-06", deferred_until=soon, claimed_by="rowan"),
        goal("g-101-07", title="water the garden", deferred_until=later)])])
    assert _due(vessel) == (NOW + timedelta(hours=2), "agent", "g-101-07")


@pytest.mark.parametrize("fields, hours", [
    ({"resolves_no_earlier_than": iso(NOW + timedelta(hours=3))}, 3),
    ({"resolves_no_earlier_than": "2026-12-20"}, 12),
    ({"resolves_no_earlier_than": iso(NOW + timedelta(hours=3)), "deferred_until": iso(NOW + timedelta(hours=1))}, 3),
    ({"recurring": True, "interval_hours": 1, "lastAchievedAt": iso(NOW), "deferred_until": iso(NOW + timedelta(hours=5))}, 5)],
    ids=["a hypothesis", "a hypothesis with a date", "a hypothesis that is deferred too", "a round that is deferred too"])
def test_a_goal_comes_due_when_the_last_of_its_times_has_passed(vessel, fields, hours):
    write_queue(vessel.world / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", **fields)])])
    assert _due(vessel) == (NOW + timedelta(hours=hours), "world", "g-101-01")


def test_a_goal_whose_times_have_all_passed_does_not_end_the_rest(vessel):
    """The selector holds it back for some other reason. A rest until its time would end at once, round after round."""
    past = {"deferred_until": iso(NOW - timedelta(hours=1))}
    write_queue(vessel.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", **past)])])
    assert _due(vessel) is None and bm.rest(vessel.agent, vessel.world, vessel.root, NOW)[0] == REST_500
    write_queue(vessel.world / "aspirations.jsonl", [asp("asp-102", [goal("g-102-01", deferred_until=iso(NOW + timedelta(hours=1)))])])
    assert _due(vessel) == (NOW + timedelta(hours=1), "world", "g-102-01")


# --- : what a Mind with a body does while the selector offers it nothing --------------------------------

REST_500 = 'Bash("bash core/scripts/body-manners.sh rest 500", timeout=600000)'
NEXT_ROUND = " Next round: Skill('aspirations') with args='loop'."


@pytest.mark.parametrize("due_in, seconds", [(None, 500), (7200, 500), (500, 500), (90.2, 91), (0.3, 1)])
def test_the_rest_lasts_until_the_next_goal_comes_due_and_at_most_as_long_as_the_small_loops_wait(vessel, due_in, seconds):
    assert bm.WAIT_MAX_S == cl.MAX_WAIT_S
    now = NOW if due_in is None else NOW - timedelta(seconds=due_in)
    write_queue(vessel.agent / "aspirations.jsonl", [asp("asp-101", [
        goal("g-101-01", title="water the garden", **({} if due_in is None else {"deferred_until": iso(NOW)}))])])
    call, line = bm.rest(vessel.agent, vessel.world, vessel.root, now)
    assert call == REST_500.replace("500", str(seconds))
    said = "" if due_in is None else f"; next due: g-101-01 (agent) water the garden at {iso(NOW)}Z"
    assert line == f"REST: {call}, then the next round{said}"


def _waiting(minutes=5, **fields):
    return dict(body_aspire={"phrase": "look at the well", "sent_at": iso(NOW - timedelta(minutes=minutes))}, **fields)


@pytest.mark.parametrize("sent_minutes_ago, due_in, seconds, said", [
    (25, None, 300, "the wait for g-101-01 ends at 2026-12-19T12:05:00Z"),
    (5, None, 500, "the wait for g-101-01 ends at 2026-12-19T12:25:00Z"),
    (25, 400, 300, "the wait for g-101-01 ends at 2026-12-19T12:05:00Z"),
    (25, 120, 120, "next due: g-101-02 (agent) t at 2026-12-19T12:02:00Z"),
    (30, None, 500, None)], ids=["its end", "far off", "before the next goal", "after the next goal", "over"])
def test_a_rest_ends_when_the_wait_for_an_aspires_entry_does(vessel, sent_minutes_ago, due_in, seconds, said):
    """The goal can be taken up again then. A rest that lasted on would sleep over that, and over an entry whose wake was lost."""
    other = {} if due_in is None else {"deferred_until": iso(NOW + timedelta(seconds=due_in))}
    write_queue(vessel.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-02", title="t", **other)])])
    write_queue(vessel.world / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", status="in-progress", **_waiting(sent_minutes_ago))])])
    call = REST_500.replace("500", str(seconds))
    assert bm.rest(vessel.agent, vessel.world, vessel.root, NOW) == (
        call, f"REST: {call}, then the next round" + (f"; {said}" if said else ""))


@pytest.mark.parametrize("world, agent, offered, only", [
    ([goal("g-101-01", **_waiting())], [], [("world", "g-101-01")], True),
    ([goal("g-101-01", **_waiting())], [goal("g-101-02", **_waiting(2))], [("world", "g-101-01"), ("agent", "g-101-02")], True),
    ([goal("g-101-01", **_waiting()), goal("g-101-02")], [], [("world", "g-101-01"), ("world", "g-101-02")], False),
    ([goal("g-101-01", **_waiting()), goal("g-101-02")], [], [("world", "g-101-02")], False),
    ([goal("g-101-01", **_waiting())], [goal("g-101-01")], [("agent", "g-101-01")], False),
    ([goal("g-101-01", **_waiting(31))], [], [("world", "g-101-01")], False),
    ([goal("g-101-01")], [], [("world", "g-101-01")], False),
    ([goal("g-101-01", **_waiting())], [], [], False)],
    ids=["the goal that waits", "two that wait", "another goal beside it", "another goal", "the other queue's goal with its id",
         "a wait that is over", "no aspire", "nothing offered"])
def test_only_goals_whose_own_aspire_waits_count_as_nothing_offered(vessel, world, agent, offered, only):
    write_queue(vessel.world / "aspirations.jsonl", [asp("asp-101", world)])
    write_queue(vessel.agent / "aspirations.jsonl", [asp("asp-101", agent)])
    rows = [{"source": source, "goal_id": gid} for source, gid in offered]
    assert bm.only_the_wait(vessel.agent, vessel.world, rows, vessel.root, NOW) is only


def _claimed(sent_minutes_ago, claimed_minutes_ago=50, failed_minutes_ago=None, **fields):
    """A goal the Mind claimed as the loop does (in-progress), with the aspire it sent for it."""
    if failed_minutes_ago is not None:
        fields["deferred_until"] = iso(NOW + timedelta(minutes=cl.FAILED_RETRY_MINUTES - failed_minutes_ago))   # as the record does
    return dict({"status": "in-progress", "claimed_by": "zed", "claimed_at": iso(NOW - timedelta(minutes=claimed_minutes_ago)),
                 "body_aspire": send(sent_minutes_ago)}, **fields)


OVER, FAILED, LAPSED = "its aspire is over without a proof", "it was recorded failed", "its aspire lapsed without a proof"


@pytest.mark.parametrize("fields, left", [
    (_claimed(30), OVER), (_claimed(29), None), (_claimed(45, claimed_minutes_ago=40), OVER), (_claimed(45, claimed_minutes_ago=14), None),
    (_claimed(5, failed_minutes_ago=2), FAILED), (_claimed(45, failed_minutes_ago=31), FAILED),
    (_claimed(8, claimed_minutes_ago=1, failed_minutes_ago=4), None), (_claimed(40, claimed_minutes_ago=41, failed_minutes_ago=75), OVER),
    (_claimed(0, failed_minutes_ago=2, body_aspire=None), FAILED), (_claimed(0, 1, failed_minutes_ago=2, body_aspire=None), None),
    (_claimed(0, failed_minutes_ago=2, body_aspire=None, defer_reason="x"), None), (_claimed(0, failed_minutes_ago=-1, body_aspire=None), None),
    (_claimed(45, recurring=True, body_aspire=send(45, lapsed_at=iso(NOW)), deferred_until=iso(NOW + timedelta(hours=1))), LAPSED),
    (_claimed(45, 1, recurring=True, body_aspire=send(45, lapsed_at=iso(NOW - timedelta(minutes=2)))), None),
    (_claimed(45, claimed_by="bravo"), None), (_claimed(45, claimed_by=None), None), (_claimed(45, claimed_at=None), None),
    (_claimed(45, status="pending"), None), (_claimed(45, status="completed"), None), (_claimed(45, body_aspire=None), None),
    (_claimed(45, failed_minutes_ago=2, body_aspire=send(45, outcome="failed x")), None),
    (_claimed(45, recurring=True, lastAchievedAt=iso(NOW - timedelta(minutes=44))), None), (_claimed(-20), None)],
    ids=["the wait is over", "the wait runs", "claimed after the send", "claimed again after the wait", "recorded failed",
         "failed, its delay over", "claimed again after the failure", "failed, tried again, that wait over too",
         "failed, no aspire on record", "that one claimed again", "put off by the fleet, with its reason", "put off for longer than a retry",
         "lapsed", "claimed again after the lapse", "another's claim", "no claimer",
         "no claim time", "never claimed", "closed", "no aspire", "answered", "closed since the send", "a send ahead of the clock"])
def test_the_claims_an_aspire_without_a_proof_leaves_behind(vessel, fields, left):
    """The selector offers no claimed goal. Such a goal stayed claimed to the end of the run, with nothing that named it."""
    until = fields.get("deferred_until") if (fields.get("deferred_until") or "") > iso(NOW) else None
    for base, source in ((vessel.world, "world"), (vessel.agent, "agent")):
        write_queue(vessel.world / "aspirations.jsonl", [])
        write_queue(base / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", **fields), goal("g-101-02")])])
        assert bm.left_claims(vessel.agent, vessel.world, vessel.root, NOW) == ([(source, "g-101-01", left, until)] if left else [])
        write_queue(base / "aspirations.jsonl", [])


@pytest.mark.parametrize("said, tries", [
    (["sent"], ""), (["sent", "failed", "sent"], " (try 2 since 2026-12-19T11:00:00Z)"), (["sent", "sent", "lapsed", "sent"], " (try 3 since 2026-12-19T11:00:00Z)"),
    (["failed", "failed"], " (try 2 since 2026-12-19T11:00:00Z)"), (["sent", "done", "sent"], ""),
    (["sent", "failed", "done", "sent", "sent"], " (try 2 since 2026-12-19T11:03:00Z)"), ([], "")],
    ids=["the first try", "a second one", "three sends", "refused twice, so no send on record", "done in between", "two since the last done", "a trimmed diary"])
def test_a_goal_given_back_names_how_often_the_mind_tried_it(vessel, said, tries):
    """A goal the body can never do comes back each time, and nothing told the Mind that it had tried it before."""
    rows = [{"timestamp": iso(NOW - timedelta(minutes=60 - n)), "goal_id": "g-101-01", "content": f"character-record: {what} (x): y"}
            for n, what in enumerate(said)]
    rows += [{"timestamp": iso(NOW), "goal_id": "g-101-02", "content": "character-record: sent (x): y"},
             {"timestamp": iso(NOW), "goal_id": "g-101-01", "content": "claim-time liveness breadcrumb"}, {"timestamp": iso(NOW), "content": None}]
    (vessel.session / "execution-diary.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    write_queue(vessel.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", **_claimed(45))])])
    assert bm.left_claims(vessel.agent, vessel.world, vessel.root, NOW) == [("agent", "g-101-01", OVER + tries, None)]


def _done_late(place, sent_minutes_ago, entry_minutes_ago, outcome="done", title="go and water the garden", failed_minutes_ago=None, **fields):
    """The world queue's goal  as the Mind claimed it, with the aspire it sent, and the body log's entry of the act."""
    fields = _claimed(sent_minutes_ago, failed_minutes_ago=failed_minutes_ago, **dict({"claimed_by": place.agent.name}, **fields))
    write_queue(place.world / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", **fields)])])
    entry = dict(_goal_entry(7, outcome, title=title), t=iso(NOW - timedelta(minutes=entry_minutes_ago)) + ".000Z")
    _log_of(place, entry)
    return entry


@pytest.mark.parametrize("sent, entry, fields", [
    (45, 44, {}), (45, 5, {"status": "pending", "claimed_by": None, "claimed_at": None}), (45, 5, {"failed_minutes_ago": 10}),
    (20, 5, {"failed_minutes_ago": 10}), (45, 44, {"recurring": True, "lastAchievedAt": iso(NOW - timedelta(hours=9))})],
    ids=["nobody recorded it", "done after the goal was given back", "done after a failed record", "that one inside the wait", "a recurring goal"])
def test_an_act_the_log_shows_done_owes_its_record_when_no_wait_holds_it(rowan, monkeypatch, capsys, sent, entry, fields):
    """Without this the goal went back to the selector "without a proof", and a Mind that took it had its body do the act twice."""
    entry = _done_late(rowan, sent, entry, **fields)
    assert bm.left_claims(rowan.agent, rowan.world, rowan.root, NOW) == []
    assert bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"] == ["first", "record"]
    assert bm.owes(rowan.agent, rowan.root, rowan.world, NOW) == "body owes: a first aspire, the record of your aspire (run bash core/scripts/body-manners.sh act)"
    said, ask = _acted(rowan)  # the record comes ahead of the first aspire, and that one is asked for no goal whose act is done
    assert said.startswith(f"RECORD: your body log shows g-101-01 done at {entry['t']} (entry rowan-1.a:7), and nothing recorded it.")
    assert "FIRST" in ask and "g-101-01" not in ask
    done, failed = [shlex.split(line) for line in said.splitlines() if "character-record.sh" in line]
    assert done[2:] == ["--source", "world", "--body-entry", "rowan-1.a:7", "g-101-01", "done", "<note>"]
    assert failed[2:] == ["--source", "world", "g-101-01", "failed", "<why>"]
    _record_on(monkeypatch, rowan)
    monkeypatch.setattr(cl, "_run", lambda argv, timeout, text=None, env=None, cwd=None: (
        0, raw_page([json.dumps(entry)]) if Path(argv[1]).name == "body.sh" else ""))
    for argv, recorded in ((done, "done"), (failed, "failed")):
        assert cl.main(["record", *argv[2:]]) == 0 and json.loads(capsys.readouterr().out.splitlines()[-1])["recorded"] == recorded


@pytest.mark.parametrize("sent, entry, fields, left", [
    (45, 20, {"failed_minutes_ago": 10}, FAILED), (45, 10, {"failed_minutes_ago": 10}, FAILED), (45, 44, {"outcome": "failed"}, OVER),
    (45, 44, {"outcome": "unmet"}, OVER), (45, 44, {"title": "light the lamp"}, OVER), (45, 47, {}, OVER),
    (45, 44, {"status": "completed"}, None), (45, 44, {"status": "expired", "recurring": True}, None),
    (45, 44, {"body_aspire": send(45, outcome="done rowan-1.a:7")}, None)],
    ids=["the Mind judged it failed later", "at that moment, by a clock ahead", "it failed", "unmet", "another act", "an earlier aspire's",
         "closed", "a recurring goal that is over", "on record"])
def test_no_record_is_owed_for_an_act_that_is_not_done_or_was_judged(rowan, sent, entry, fields, left):
    _done_late(rowan, sent, entry, **fields)
    assert "record" not in bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"] and "RECORD" not in "".join(_acted(rowan))
    assert [row[:3] for row in bm.left_claims(rowan.agent, rowan.world, rowan.root, NOW)] == ([("world", "g-101-01", left)] if left else [])


def test_no_late_record_is_named_while_the_wait_runs_the_body_is_down_or_the_log_cannot_be_read(rowan):
    _done_late(rowan, 20, 19)
    assert [d for d in bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"] if d in ("hold", "record")] == ["hold"]
    entry = _done_late(rowan, 45, 44)
    _log_of(rowan, entry, DOWN)
    assert bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"] == ["park"]
    (rowan.base / "log.txt").write_text("not a log page\n", encoding="utf-8")
    assert "record" not in bm.status(rowan.agent, rowan.root, rowan.world, NOW)["due"]
    assert bm.left_claims(rowan.agent, rowan.world, rowan.root, NOW) == [("world", "g-101-01", OVER, None)]   # as before


def test_a_claim_on_an_upkeep_goal_is_left_behind_as_well_and_named_once(rowan):
    """An aspire can serve a goal of the framework's own and one that was filed beside it."""
    mine = dict(_claimed(45), claimed_by=rowan.agent.name)
    _file_into_the_upkeep(rowan, **mine)
    queue = rowan.agent / "aspirations.jsonl"
    seeds = bm._read_queue(queue)
    seeds[0]["goals"][0].update(mine)
    write_queue(queue, seeds)
    assert sorted(row[:2] for row in bm.left_claims(rowan.agent, rowan.world, rowan.root, NOW)) == [("agent", "g-001-01"), ("agent", "g-001-11")]


def test_a_mind_without_a_world_store_has_the_waits_and_the_claims_of_its_own_queue(vessel):
    write_queue(vessel.agent / "aspirations.jsonl", [asp("asp-101", [goal("g-101-01", **_waiting()), goal("g-101-02", **_claimed(45))])])
    assert [(source, gid) for source, gid, _ in bm.open_waits(vessel.agent, None, vessel.root, NOW)] == [("agent", "g-101-01")]
    assert bm.left_claims(vessel.agent, None, vessel.root, NOW) == [("agent", "g-101-02", OVER, None)]


def test_a_rest_is_for_the_mind_of_one_character(vessel, commons, monkeypatch):
    """The rest replaces what the fleet's loop does with an empty queue: new goals from the Mind's own purpose, or research. A
    resident that speaks for a whole environment has the body verb too, and is to go on with those."""
    assert not bm.rests(vessel.root)
    give_body(vessel)
    assert bm.rests(vessel.root) and bm.body_present(commons.root) and not bm.rests(commons.root)
    for place, rests in ((vessel, True), (commons, False)):  # the report asks without a folder: a fault there would say nothing
        monkeypatch.setattr(bm, "project_root", lambda place=place: place.root)
        assert bm.rests() is rests


def test_the_rests_command_runs_as_printed(vessel):
    """As the Mind types it, but for its length. It has to end with 0 and to name the way on."""
    command = REST_500.split('"')[1].replace("500", "1")
    env = dict(os.environ, MIND_AGENT="zed", MIND_AGENT_DIR=str(vessel.agent), MIND_SAY_FILE=str(vessel.base / ".say"))
    done = subprocess.run([BASH, "-c", command], cwd=PROJECT, env=env, capture_output=True, text=True, timeout=120)
    assert (done.returncode, done.stdout) == (0, "REST over: its time is up." + NEXT_ROUND + "\n"), done.stderr


@pytest.fixture()
def rest_for(vessel, monkeypatch):
    """bm.take_rest on the real sleep script, for a Mind whose body is owed a line to keep. The wall clock that bounds a rest
    gets 30 s more, so that a slow start of bash on a loaded box is not read as a rest that ran out."""
    for name, value in (("MIND_AGENT", "zed"), ("MIND_AGENT_DIR", vessel.agent), ("MIND_SAY_FILE", vessel.base / ".say")):
        monkeypatch.setenv(name, str(value))
    monkeypatch.setattr(bm, "owes", lambda *a, **k: "body owes: keep")
    real = subprocess.run
    monkeypatch.setattr(bm.subprocess, "run", lambda *a, **kw: real(*a, **dict(kw, timeout=kw["timeout"] + 30)))
    return lambda seconds: bm.take_rest(vessel.agent, vessel.root, vessel.world, seconds)


def _wake(vessel, name, seconds_ago):
    """A wake signal written that long before the rest; a negative number is one that comes while it runs."""
    path = vessel.session / name
    path.write_text("", encoding="utf-8")
    os.utime(path, (time.time() - seconds_ago,) * 2)


@pytest.mark.parametrize("name, seconds_ago, ended", [
    ("perception-received", -60, "woken by perception-received"), ("perception-received", 15, "woken by perception-received"),
    ("perception-received", 90, "its time is up"), ("board-activity", -60, "its time is up")],
    ids=["a perception", "a perception that came while the Mind typed the call", "a perception it was handed before",
         "a partner's board post"])
def test_what_ends_a_rest(vessel, rest_for, name, seconds_ago, ended):
    _wake(vessel, name, seconds_ago)
    assert rest_for(2) == f"REST over: {ended} | body owes: keep." + NEXT_ROUND
    assert not (vessel.session / name).exists()  # used up: it can end no second rest


def test_a_wake_ends_the_rest_however_soon_it_follows_the_last(vessel, rest_for):
    """The sleep script keeps a wake that follows the last one within half its length from ending it, unless it is told not to."""
    for _ in range(2):
        _wake(vessel, "perception-received", -60)
        assert "woken by perception-received" in rest_for(30)


def test_an_urgent_event_still_queued_ends_the_rest_however_long_the_mind_typed(vessel, rest_for, monkeypatch):
    """It came 90 s before the rest, longer ago than a wake counts for, and the harness has not handed it over (). The
    script looks for the queue in the project root, so it runs in a tree of its own here."""
    scripts = vessel.base / "core" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(bm.SCRIPTS / "interruptible-sleep.sh", scripts / "interruptible-sleep.sh")
    (scripts / "_paths.sh").write_text(f'AGENT_DIR="{vessel.agent.as_posix()}"\nPROJECT_ROOT="{vessel.base.as_posix()}"\n',
                                       encoding="utf-8", newline="\n")
    monkeypatch.setattr(bm, "SCRIPTS", scripts)
    _wake(vessel, "perception-received", 90)
    queue = vessel.base / ".observation-urgent"
    queue.write_text("{}", encoding="utf-8")
    os.utime(queue, (time.time() - 90,) * 2)
    assert "woken by observation-urgent" in rest_for(30) and queue.exists()


def test_a_members_line_ends_the_rest_and_is_left_for_the_harness(vessel, rest_for):
    (vessel.base / ".say").write_text("Is anybody home?\n", encoding="utf-8")
    assert "woken by say" in rest_for(30) and (vessel.base / ".say").exists()


@pytest.mark.parametrize("outcome", ["done", "failed"])
def test_a_rest_that_the_bodys_own_arrival_ends_names_the_record(rowan, monkeypatch, outcome):
    """The arrival wakes the Mind out of its rest. The answer named nothing to do, so the next pass sent it to rest again, with
    the act's entry in the log. A failed act is named too: a resting Mind has nothing else to do."""
    now = bm._now()
    write_queue(rowan.agent / "aspirations.jsonl", [asp("asp-101", [
        goal("g-101-01", body_aspire=dict(FILL, sent_at=iso(now - timedelta(minutes=2))))])])
    keep_aspire(rowan, now=now)
    start_run(rowan, 5, now=now)
    _log_of(rowan, dict(_goal_entry(9, outcome), t=iso(now) + ".000Z"))
    for name, value in (("MIND_AGENT", "zed"), ("MIND_AGENT_DIR", rowan.agent), ("MIND_SAY_FILE", rowan.base / ".say")):
        monkeypatch.setenv(name, str(value))
    _wake(rowan, "perception-received", -60)
    assert bm.take_rest(rowan.agent, rowan.root, rowan.world, 30) == (
        f"REST over: woken by perception-received | {OWED_RECORD}." + NEXT_ROUND)


@pytest.mark.parametrize("name", ["stop-requested", "stop-loop"])
def test_a_stop_ends_the_rest_and_asks_nothing_of_the_body(vessel, rest_for, monkeypatch, name):
    monkeypatch.setattr(bm, "owes", lambda *a, **k: pytest.fail("a stop must not wait for a body read"))
    (vessel.session / name).write_text("", encoding="utf-8")
    assert rest_for(30) == "REST over: a stop was asked for." + NEXT_ROUND


@pytest.mark.parametrize("asked, slept", [(500, 500), (9999, 500), (0, 1)])
def test_a_rest_keeps_within_its_bounds_and_the_wall_clock_ends_it(vessel, monkeypatch, asked, slept):
    seen = []

    def run_out(argv, **kw):
        seen.append((argv[-1], kw["timeout"]))
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    monkeypatch.setattr(bm.subprocess, "run", run_out)
    assert bm.take_rest(vessel.agent, vessel.root, vessel.world, asked) == "REST over: its time is up." + NEXT_ROUND
    assert seen == [(str(slept), slept)]


def test_a_sleep_script_that_fails_does_not_turn_the_rest_into_a_spin(vessel, monkeypatch):
    paused = []
    monkeypatch.setattr(bm.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 127, "", ""))
    monkeypatch.setattr(bm.time, "sleep", paused.append)
    assert "the sleep script failed (127)" in bm.take_rest(vessel.agent, vessel.root, vessel.world, 500) and paused == [60]


# --- look it up before answering a person () -----------------------------------------------------------

def _run(command):
    return {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": command}}


def _heard(vessel, *turns):
    """The runtime's record of a person's message and then the Mind's turns, each a list of content blocks."""
    (vessel.session / "running-session-id").write_text("s-1\n", encoding="utf-8")
    home = vessel.root / ".zakcode" / "transcripts"
    home.mkdir(parents=True, exist_ok=True)
    lines = [transcript_row(NOW - timedelta(seconds=60), "person")]
    lines += [json.dumps({"type": "assistant", "message": {"role": "assistant", "content": blocks}}) for blocks in turns]
    (home / "s-1.jsonl").write_text("".join(line + "\n" for line in lines), encoding="utf-8")


@pytest.fixture()
def hearing(vessel, monkeypatch):
    monkeypatch.delenv("ZAKCODE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(vessel.base))
    give_body(vessel)
    return vessel


def test_a_waiting_message_carries_the_ask_to_look_it_up(hearing):
    _heard(hearing)
    assert bm.person_ask(hearing.agent, hearing.root) == bm.PERSON_ASK
    assert "bash core/scripts/retrieve.sh" in bm.PERSON_ASK


@pytest.mark.parametrize("turn", [
    [_run('export MIND_AGENT=zed && bash core/scripts/retrieve.sh --category "the garden" --depth shallow')],
    [_run("bash core/scripts/character-recall.sh --who ada")],
    [{"type": "tool_use", "id": "t1", "name": "Skill", "input": {"skill": "respond"}}],
    [{"type": "tool_use", "id": "t1", "name": "read_rule", "input": {"name": "user-interaction"}}],
    [_run('bash ../bin/body.sh say "$(cat draft/say.txt)" && rm draft/say.txt')],
    [_run('bash "../bin/body.sh" whisper ada "hello"')],
    [{"type": "text", "text": "I was watering the garden."}],
])
def test_a_lookup_or_an_answer_ends_the_ask(hearing, turn):
    _heard(hearing, turn)
    assert bm.person_ask(hearing.agent, hearing.root) == ""


def test_the_ask_stays_over_other_work_for_a_few_turns_only(hearing):
    other = [_run("bash ../bin/body.sh units"), {"type": "thinking", "thinking": "hm"}]
    for turns in range(bm.ASK_TURNS + 1):
        _heard(hearing, *[other] * turns)
        assert bm.person_ask(hearing.agent, hearing.root) == (bm.PERSON_ASK if turns < bm.ASK_TURNS else ""), turns


def test_a_newer_message_is_asked_about_again(hearing):
    _heard(hearing, [_run("bash core/scripts/retrieve.sh --category x --depth shallow")])
    path = hearing.root / ".zakcode" / "transcripts" / "s-1.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(transcript_row(NOW, "person") + "\n")
    assert bm.person_ask(hearing.agent, hearing.root) == bm.PERSON_ASK


@pytest.mark.parametrize("who", ["viewer", "frame", "result", "mind"])
def test_only_a_persons_message_waits(hearing, who):
    write_transcript(hearing, [(60, who)])
    assert bm.person_ask(hearing.agent, hearing.root) == ""


@pytest.mark.parametrize("opening", [
    "[Your maker changed how you were made, 2026-12-27 01:49:37 UTC]",
    "[Your maker changed your work list, 2026-12-27 01:49:37 UTC]",
])
def test_a_maker_notice_through_the_person_door_is_not_asked_about(hearing, opening):
    """The server's notice that a maker edited the character arrives through the same door a person's words take
    (the /say inbox), framed as a person's message, and is not one: the ask stays silent for it (omni,
    msg-20261227-014937-omni-293). Both openings are the server's own words, as TestMakerNotice.java pins them."""
    notice = opening + "\nYour maker has changed something from outside your world.\n"
    (hearing.session / "running-session-id").write_text("s-1\n", encoding="utf-8")
    home = hearing.root / ".zakcode" / "transcripts"
    home.mkdir(parents=True, exist_ok=True)
    row = json.dumps({"type": "user", "timestamp": iso(NOW - timedelta(seconds=60)) + ".445674Z",
                      "message": {"role": "user", "content": [
                          {"type": "text", "text": "[user message — arrived mid-task]\n" + notice + "\n(Address the message.)"}]}})
    (home / "s-1.jsonl").write_text(row + "\n", encoding="utf-8")
    assert bm.person_ask(hearing.agent, hearing.root) == ""


@pytest.mark.parametrize("said, asks", [("/stop\n", False), ("/stop lamp-keeper --reader", False),
                                        ("/home/me/list.txt is that yours?", True), ("please /stop that", True)])
def test_a_typed_command_through_the_person_door_is_not_asked_about(hearing, said, asks):
    (hearing.session / "running-session-id").write_text("s-1\n", encoding="utf-8")
    home = hearing.root / ".zakcode" / "transcripts"
    home.mkdir(parents=True, exist_ok=True)
    row = json.dumps({"type": "user", "timestamp": iso(NOW - timedelta(seconds=60)) + ".445674Z",
                      "message": {"role": "user", "content": [
                          {"type": "text", "text": "[user message — arrived mid-task]\n" + said}]}})
    (home / "s-1.jsonl").write_text(row + "\n", encoding="utf-8")
    assert bm.person_ask(hearing.agent, hearing.root) == (bm.PERSON_ASK if asks else "")


def test_a_persons_question_after_a_notice_still_gets_the_ask(hearing):
    """The control: a maker notice does not silence the ask for a person's real question that follows it."""
    _heard(hearing)
    notice = bm.MAKER_NOTICE_MARK + ", 2026-12-27T01:49:37Z]\nThe player who made you has changed your story...\n"
    path = hearing.root / ".zakcode" / "transcripts" / "s-1.jsonl"
    row = json.dumps({"type": "user", "timestamp": iso(NOW - timedelta(seconds=30)) + ".445674Z",
                      "message": {"role": "user", "content": [
                          {"type": "text", "text": "[user message — arrived mid-task]\n" + notice}]}})
    with path.open("a", encoding="utf-8") as fh:
        fh.write(row + "\n")
    assert bm.person_ask(hearing.agent, hearing.root) == bm.PERSON_ASK


def test_without_a_body_nothing_is_asked(vessel, monkeypatch):
    monkeypatch.delenv("ZAKCODE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(vessel.base))
    _heard(vessel)
    assert bm.person_ask(vessel.agent, vessel.root) == ""
