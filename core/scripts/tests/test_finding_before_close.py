"""test_finding_before_close.py: a home's standing subject goal is asked ONCE for the finding its round owes; the second
close always passes, nothing holds a stop, and the asked round earns no early return (g-374-17938)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _paths  # noqa: E402
import body_manners  # noqa: E402
import env  # noqa: E402
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash")
from test_standing_goal_recall import BEFORE, NOW, _asp, _at, _standing, sgr  # noqa: E402

GOAL = "g-101-02"
LAST = datetime(2026, 12, 24, 20, 16, 40)
CLOSE = LAST + timedelta(minutes=10)
WORLD_ID = "0f0e0d0c"
VESSEL = "AYO" + "AI_"     # the vessel's own prefix, in two parts so that the release export leaves it as it is


class Home:
    """The store a home lives in: <store>/MindSidecars/<instance>/mind-workspace beside <store>/Accounts/<account>/<world>."""

    def __init__(self, tmp, instance=WORLD_ID, **goal):
        self.instance = tmp / "MindSidecars" / instance
        self.root = self.instance / "mind-workspace"
        self.agent = self.root / "agents" / "resident"
        self.world = self.root / "world"
        self.findings = tmp / "Accounts" / "acct" / WORLD_ID / "world" / "findings"
        for folder in (self.agent / "session", self.world, self.findings, self.instance / "bin"):
            folder.mkdir(parents=True)
        (self.instance / "bin" / "body.sh").write_text("", encoding="utf-8")
        self.queue(**goal)

    def queue(self, tags=("birth", "resident"), **over):
        goal = {"id": GOAL, "title": "Keep learning", "recurring": True, "status": "in-progress", "interval_hours": 0.2,
                "lastAchievedAt": LAST.isoformat(), **over}
        (self.world / "aspirations.jsonl").write_text(json.dumps(
            {"id": "asp-101", "status": "active", "tags": list(tags), "goals": [goal]}) + "\n", encoding="utf-8")

    def put(self, path, minutes):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        stamp = (LAST + timedelta(minutes=minutes)).timestamp()
        os.utime(path, (stamp, stamp))

    def ask(self, goal=GOAL, now=CLOSE):
        return body_manners.finding_ask(goal, self.agent, self.world, self.root, now)

    @property
    def mark(self):
        return self.agent / "session" / "finding-ask.json"


@pytest.fixture
def keys(monkeypatch):
    local = {VESSEL + "ACCT": "acct", VESSEL + "REAL_ENV_ID": WORLD_ID}
    monkeypatch.setattr(env, "parse_local", lambda: local)
    return local


@pytest.fixture
def home(tmp_path, keys):
    return Home(tmp_path)


def test_a_round_without_a_finding_is_asked_once_and_then_passes(home):
    home.put(home.findings / "2026-12-24-old.txt", -5)
    words = home.ask()
    assert GOAL in words and "asked only once" in words and "body.sh finding" in words
    assert home.ask() is None and home.ask(now=CLOSE + timedelta(hours=1)) is None


def test_the_next_round_is_asked_again(home):
    assert home.ask()
    home.queue(lastAchievedAt=CLOSE.isoformat())
    assert home.ask() and home.ask() is None


@pytest.mark.parametrize("where", [
    lambda h: h.findings / "2026-12-24-new.txt",
    lambda h: h.instance / "pending-writes" / "w1.json",                # queued, not carried over yet
    lambda h: h.instance / "pending-writes" / "applied" / "w1.json",
])
def test_a_finding_since_the_last_close_is_not_asked_for(home, where):
    home.put(where(home), 3)
    assert home.ask() is None and not home.mark.exists()


@pytest.mark.parametrize("name", ["README.txt", ".partial.txt"])
def test_a_file_that_is_no_finding_does_not_count(home, name):
    home.put(home.findings / name, 3)
    assert home.ask()


@pytest.mark.parametrize("signal", ["stop-requested", "stop-loop", "stop-checkpoint.json"])
def test_nothing_holds_a_stop(home, signal):
    (home.agent / "session" / signal).write_text("", encoding="utf-8")
    assert home.ask() is None and not home.mark.exists()


def test_the_first_round_counts_from_the_goals_birth(home):
    home.queue(lastAchievedAt=None, created_at=LAST.isoformat())
    assert home.ask()


@pytest.mark.parametrize("over", [
    {"tags": ("birth",)}, {"interval_hours": 20}, {"recurring": False}, {"lastAchievedAt": None}, {"id": "g-101-03"}])
def test_any_other_goal_is_never_asked(home, over):
    home.queue(**over)
    assert home.ask() is None


def test_a_repeat_of_a_close_that_landed_is_not_asked(home):
    """The round is booked and nobody took the goal again: its own finding is older than its close (seen 2026-12-24)."""
    home.put(home.findings / "2026-12-24-sent.txt", -1)
    home.queue(status="pending")
    assert home.ask() is None and not home.mark.exists()
    home.queue(status="pending", claimed_by="resident")
    assert home.ask()


def test_a_mind_without_a_body_is_never_asked(home):
    (home.instance / "bin" / "body.sh").unlink()
    assert home.ask() is None


def test_any_doubt_asks_nothing(home, keys, monkeypatch):
    account = keys.pop(VESSEL + "ACCT")
    assert home.ask() is None                                           # no account key
    keys[VESSEL + "ACCT"] = account
    monkeypatch.setattr(body_manners, "_write_json", lambda path, data: False)
    assert home.ask() is None                                           # a mark that did not land would ask for ever
    monkeypatch.undo()
    monkeypatch.setattr(env, "parse_local", lambda: keys)
    home.findings.rmdir()
    assert home.ask() is None                                           # no folder to read


def test_a_home_without_the_second_key_is_read_by_its_own_name(tmp_path, keys):
    del keys[VESSEL + "REAL_ENV_ID"]
    assert Home(tmp_path / "a").ask()
    assert Home(tmp_path / "b", instance=f"{WORLD_ID}+c1").ask() is None    # one of several characters: the name is no world


def test_the_release_export_still_reads_the_names_of_the_vessel(home):
    """A home runs the export, where the prefix is renamed in every shipped file. The vessel goes on writing its own."""
    text = Path(body_manners.__file__).read_text(encoding="utf-8").replace(VESSEL, "MIND_")
    exported = {**vars(body_manners), "__name__": "exported"}
    exec(compile(text, body_manners.__file__, "exec"), exported)
    assert exported["finding_ask"](GOAL, home.agent, home.world, home.root, CLOSE)


# --- the close itself: the shipped block ---------------------------------------------------------------------------


SRC = (SCRIPT_DIR / "recurring-close.sh").read_text(encoding="utf-8")


def _close(tmp_path, source, says, rc=0):
    """The shipped block, run with a python3 that answers for body_manners; returns (exit, stderr, what it was asked)."""
    lines = SRC.split("\n")
    at = next(i for i, x in enumerate(lines) if "body_manners.py\" finding-ask" in x)
    start = max(i for i in range(at) if lines[i].startswith("if [["))
    end = next(i for i in range(at, len(lines)) if lines[i] == "fi")
    tools = tmp_path / "tools"
    shutil.rmtree(tools, ignore_errors=True)
    tools.mkdir()
    fake = tools / "python3"
    fake.write_text(f"#!/bin/sh\necho \"$@\" >> '{tools}/asked'\nprintf '%s' '{says}'\nexit {rc}\n", encoding="utf-8")
    fake.chmod(0o755)
    script = "set -uo pipefail\n" + "\n".join(lines[start:end + 1]) + "\necho BOOKED\n"
    done = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30, env={
        **os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "SOURCE": source, "GOAL_ID": GOAL,
        "SCRIPT_DIR": "/s"})
    asked = tools / "asked"
    return done, asked.read_text(encoding="utf-8").strip() if asked.exists() else None


def test_an_asked_close_books_nothing(tmp_path):
    done, asked = _close(tmp_path, "world", "NOT CLOSED YET")
    assert done.returncode == 3 and "NOT CLOSED YET" in done.stderr and "BOOKED" not in done.stdout
    assert asked == f"/s/body_manners.py finding-ask {GOAL}"


@pytest.mark.parametrize("source,says,rc", [("world", "", 0), ("world", "half a line", 1), ("agent", "NOT CLOSED YET", 0)])
def test_no_question_a_failed_check_and_an_agent_goal_all_close(tmp_path, source, says, rc):
    done, _asked = _close(tmp_path, source, says, rc)
    assert done.returncode == 0 and done.stdout == "BOOKED\n" and done.stderr == ""


def test_the_question_comes_before_anything_is_booked():
    ask = SRC.index("body_manners.py\" finding-ask")
    assert ask < SRC.index("deliverable-verify.py\"") and ask < SRC.index("--phase verify", SRC.index("set -uo pipefail"))


def test_the_command_prints_the_question_and_exits_0(home, monkeypatch, capsys):
    monkeypatch.setattr(_paths, "AGENT_DIR", home.agent)
    monkeypatch.setattr(_paths, "WORLD_DIR", home.world)
    monkeypatch.setattr(body_manners, "project_root", lambda: home.root)
    assert body_manners.main(["finding-ask", GOAL]) == 0 and "NOT CLOSED YET" in capsys.readouterr().out
    assert body_manners.main(["finding-ask", GOAL]) == 0 and capsys.readouterr().out == ""


# --- the asked round earns no early return ---------------------------------------------------------------------------


@pytest.fixture
def body(monkeypatch):
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: True)


def _decide(state, asked, note=200.0, last=-1):
    return sgr.decide([_asp(_standing(last=last))], state, note, NOW, "alpha", asked=asked)


def test_an_asked_round_comes_back_by_the_clock_only(body):
    assert _decide(BEFORE, None)[0] == GOAL                             # the control: not asked, it comes back
    goal_id, _reason, new = _decide(BEFORE, _at(-2))
    assert goal_id is None and new["earned"] is False and new["asked"] == _at(-2)
    assert _decide(new, _at(-2), note=300.0)[0] is None                 # an upkeep close after it pays nothing either


def test_the_round_after_an_asked_one_earns_as_ever(body):
    _id, _reason, new = _decide(BEFORE, _at(-20), last=-15)
    assert _decide(new, _at(-20), note=300.0)[0] == GOAL


def test_a_question_whose_close_is_still_to_come_is_kept_for_it(body):
    """Another goal closed between the question and the second close: the mark is not spent on it."""
    _id, _reason, new = _decide(BEFORE, _at(-1), last=-5)
    assert "asked" not in new


@pytest.mark.parametrize("asked", [False, True])
def test_the_close_hands_the_time_of_the_question_on(body, monkeypatch, tmp_path, asked):
    """main() reads the mark finding_ask() wrote: without that hand-over every asked round earns its early return."""
    world, session = tmp_path / "world", tmp_path / "alpha" / "session"
    world.mkdir()
    session.mkdir(parents=True)
    now = datetime.now().replace(microsecond=0)
    at = lambda minutes: (now + timedelta(minutes=minutes)).isoformat()  # noqa: E731
    (world / "aspirations.jsonl").write_text(json.dumps(_asp(_standing(lastAchievedAt=at(-1)))) + "\n", encoding="utf-8")
    (session / sgr.STATE_NAME).write_text(json.dumps({**BEFORE, "closed": at(-30)}), encoding="utf-8")
    if asked:
        (session / body_manners.FINDING_ASK_STATE).write_text(json.dumps({"goal": GOAL, "asked_at": at(-2)}), encoding="utf-8")
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agent_dir", lambda name: tmp_path / "alpha")
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setattr(sgr, "newest_note", lambda world: 200.0)
    offered = []
    monkeypatch.setattr(sgr, "signal", lambda goal_id, *args: offered.append(goal_id) or "SET")
    assert sgr.main() == 0
    assert offered == ([] if asked else [GOAL])


@pytest.mark.parametrize("text", [".claude/skills/aspirations/SKILL.md", "core/config/execute-protocol-digest.md"])
def test_the_loop_text_says_what_exit_3_is(text):
    """Both say "fix the script" when a close fails; an asked close is no failure, and single phases would go round it."""
    words = " ".join((SCRIPT_DIR.parent.parent / text).read_text(encoding="utf-8").split())
    rule = words[words.index("Exit 3 of `recurring-close.sh`"):][:170]
    assert "not a failure" in rule and "SAME call again" in rule and "never the single phases" in rule
