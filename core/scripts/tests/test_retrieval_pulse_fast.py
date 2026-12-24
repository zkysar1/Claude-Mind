"""The zero-retrieval pulse hook answered in the dispatcher's own process (_retrieval_pulse_fast.py; ).

Every claim that module makes about the launcher is held against the launcher itself, in a scratch project that holds the real
retrieval-pulse-hook.sh and everything it starts. For each call the answer and the launcher are given the same project twice, and
  - stdout, exit code and stderr are the same (an answer is exit 0 with nothing on either stream),
  - the files the answer's commit leaves under agents/ are the files the launcher leaves, byte for byte,
  - what the answer says is unlike, after the launcher ran, is nothing.
Every call the answerer declines is checked as a decline: no answer, so the child runs, and nothing is left on disk.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import _retrieval_pulse_fast as fast  # noqa: E402
import context_reads as engine  # noqa: E402
import hook_dispatch as hd  # noqa: E402
import hook_inprocess as hi  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

SID = "0f0e0d0c-1111-4222-8333-444455556666"
OTHER = "0f0e0d0c-1111-4222-8333-44445555ffff"
AGENT = "a1"
FLAG = {fast.PATHS_FROM_FILES: "1"}
LAUNCHER = "retrieval-pulse-hook.sh"
THRESHOLD = engine.DEFAULT_PULSE_THRESHOLD
# the launcher, and everything it starts for a tick, a held-goal news and the resolution of the agent
FILES = (LAUNCHER, "_hook_payload.sh", "_paths.sh", "_platform.sh", "_python_launcher.sh", "session-binding-read.sh", "_session_binding.py",
         "context-reads.py", "context_reads.py", "_context_reads_fast.py", "_paths.py", "_path_roots.py", "_path_helpers.py",
         "held_goal_news.py", "gate-log.sh")
BINDING = "session_id: %s\nagent: %s\nmode: assistant\nstarted_at: '2026-12-14T12:15:20'\nstarted_by: claude-code\n"


def payload(sid=SID):
    return ('{"session_id":"%s","transcript_path":"/t/x.jsonl","cwd":"/repo","hook_event_name":"PostToolUse","tool_name":"Bash",'
            '"tool_input":{"command":"ls"},"tool_response":{"stdout":"x"}}' % sid).encode("utf-8")


class Proj:
    """A scratch project: the real launcher beside one agent with one bound session, and nothing else yet."""

    def __init__(self, root):
        self.root = Path(root)
        scripts = self.root / "core" / "scripts"
        scripts.mkdir(parents=True)
        for name in FILES:
            shutil.copyfile(SCRIPTS / name, scripts / name)
        self.agent = self.add_agent(AGENT)
        self.place()

    def place(self):
        self.sdir = self.agent / "sessions" / SID
        self.state = self.sdir / "body-context-reads-pulse.txt"
        self.tracker = self.sdir / "body-context-reads.txt"
        self.news = self.sdir / "held-goal-news.stamp"

    def add_agent(self, name, binding=True, conf=True, session=SID):
        folder = self.root / "agents" / name
        (folder / "session").mkdir(parents=True, exist_ok=True)
        (folder / "sessions" / session).mkdir(parents=True, exist_ok=True)
        if conf:
            (folder / "local-paths.conf").write_text("WORLD_PATH=%s\n" % (self.root.parent / "world").as_posix(), encoding="utf-8")
        if binding:
            self.write(folder / "sessions" / session / "binding.yaml", BINDING % (session, name))
        return folder

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))

    def tracked(self, deliberate, auto=0, header=SID):
        rows = ["#session:%s" % header] + ["#prov:search|2026-12-17T00:00:00|q%d" % i for i in range(deliberate)]
        rows += ["#prov:retrieval-auto|2026-12-17T00:00:00|a%d" % i for i in range(auto)]
        self.write(self.tracker, "\n".join(rows) + "\n")

    def counter(self, last, streak):
        self.write(self.state, "%d %d\n" % (last, streak))

    def mode(self, text):
        self.write(self.agent / "session" / "agent-mode", text)

    def news_raw(self, raw):
        """A session that holds a goal, with this in its stamp."""
        self.write(self.sdir / "body-claims", "g-1\n")
        self.write(self.news, raw)

    now = None      # agrees() gives its two projects ONE reading of the clock: two readings part at the edge of a second

    def clock(self):
        return int(time.time()) if self.now is None else self.now

    def stamp(self, age, now=None):
        self.news_raw("%d\n" % ((self.clock() if now is None else int(now)) - age))

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in sorted((self.root / "agents").rglob("*")) if p.is_file()}


def tick(last=None, streak=None, deliberate=None, auto=0, header=SID, mode=None, after=None):
    """A setup: the tracker and the counter of a session some way into its streak."""
    def setup(p):
        if deliberate is not None:
            p.tracked(deliberate, auto, header)
        if last is not None:
            p.counter(last, streak)
        if mode is not None:
            p.mode(mode)
        if after:
            after(p)
    return setup


def clean_env(**more):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "HOOK_", "RETRIEVAL_PULSE"))}
    env["STORAGE_BACKEND"] = "local"
    env.update(more)
    return env


def launch(p, raw=None, script=LAUNCHER, **more):
    done = subprocess.run([BASH, (p.root / "core" / "scripts" / script).as_posix()], input=payload() if raw is None else raw,
                          capture_output=True, env=clean_env(**more), timeout=300)
    return done.returncode, done.stdout, done.stderr


def age(p):
    """The counter as an earlier call left it, ten seconds ago: two writes inside one tick of the clock would carry one time."""
    if p.state.exists():
        os.utime(p.state, (time.time() - 10,) * 2)


def agrees(tmp_path, setup, raw=None, told=None, env=None):
    """The answer for a project, then the launcher over the same project: what each says and leaves. Returns the answer."""
    a, b = Proj(tmp_path / "launch"), Proj(tmp_path / "answer")
    a.now = b.now = int(time.time())
    for p in (a, b):
        setup(p)
        age(p)
    asked = dict(told) if told is not None else dict(FLAG, **(env or {}))
    said = fast.pulse(payload() if raw is None else raw, str(b.root), asked)
    assert said is not None, "declined"
    stdout, commit, unlike = said
    before = b.snapshot()
    assert before == a.snapshot()                          # the answer left nothing
    if commit is not None:
        commit()
    assert launch(a, raw, **(env or {})) == (0, b"", b"") and stdout == b""
    assert a.snapshot() == b.snapshot()                    # the launcher left what the commit leaves, byte for byte
    if commit is None:
        assert b.snapshot() == before
    assert unlike is None or unlike(child()) == ""
    return said


def declines(tmp_path, setup=None, raw=None, told=None, env=None):
    p = Proj(tmp_path / "answer")
    (setup or (lambda proj: None))(p)
    before = p.snapshot()
    asked = dict(told) if told is not None else dict(FLAG, **(env or {}))
    assert fast.pulse(payload() if raw is None else raw, str(p.root), asked) is None
    assert p.snapshot() == before                          # a decline leaves nothing
    return p


# --------------------------------------------------------------------------- the silent tick, beside the launcher

TICKS = {
    "no counter, no tracker": tick(),
    "the first tick": tick(0, 0, deliberate=0),
    "mid streak": tick(0, 7, deliberate=0),
    "two under the threshold": tick(0, THRESHOLD - 2, deliberate=0),
    "retrievals, none new": tick(3, 5, deliberate=3),
    "automatic retrievals do not count": tick(0, 3, deliberate=0, auto=4),
    "a new retrieval resets": tick(2, 5, deliberate=3),
    "a manifest cleared resets": tick(5, 4, deliberate=0),
    "a counter that cannot be read": tick(after=lambda p: p.write(p.state, "x y\n")),
    "a counter of one number": tick(after=lambda p: p.write(p.state, "4\n")),
    "a tracker of another session": tick(0, 3, deliberate=4, header=OTHER),
    "news not yet due": tick(0, 2, deliberate=0, after=lambda p: p.stamp(30)),
    "news padded with space and tab": tick(0, 2, deliberate=0, after=lambda p: p.news_raw(b" \t%d \t\n" % (p.clock() - 30))),
    "news with no line end": tick(0, 2, deliberate=0, after=lambda p: p.news_raw(b"%d" % (p.clock() - 30))),
    "news with a second line": tick(0, 2, deliberate=0, after=lambda p: p.news_raw(b"%d\nx y\n" % (p.clock() - 30))),
    "news stamped a minute from now": tick(0, 2, deliberate=0, after=lambda p: p.stamp(-60)),
    "a claims folder is no claims file": tick(0, 2, deliberate=0, after=lambda p: (p.sdir / "body-claims").mkdir()),
    "an old stamp but no claims file": tick(0, 2, deliberate=0, after=lambda p: p.write(p.news, "1\n")),
    "an explicit assistant mode": tick(0, 2, deliberate=0, mode="assistant\n"),
    "a mode of another word": tick(0, 2, deliberate=0, mode="autonomous2\n"),
    "an empty mode file": tick(0, 2, deliberate=0, mode=""),
    "a mode of the word in capitals": tick(0, 2, deliberate=0, mode="AUTONOMOUS\n"),
    "a mode file that is a folder": tick(0, 2, deliberate=0, after=lambda p: (p.agent / "session" / "agent-mode").mkdir()),
}


@pytest.mark.parametrize("name", sorted(TICKS))
def test_a_silent_tick_is_answered_as_the_launcher_answers_it(tmp_path, name):
    agrees(tmp_path, TICKS[name])


def test_a_tick_leaves_the_counter_in_the_trackers_own_folder(tmp_path):
    p = Proj(tmp_path / "p")
    p.tracked(0)
    p.counter(0, 4)
    fast.pulse(payload(), str(p.root), FLAG)[1]()
    assert p.state.read_text(encoding="utf-8").split() == ["0", "5"]
    assert [x.name for x in p.sdir.iterdir() if "pulse" in x.name] == ["body-context-reads-pulse.txt"]


SPACED = b'{ "session_id" : "' + SID.encode() + b'" , "tool_name" : "Bash" , "tool_input" : { "command" : "ls" } }'


@pytest.mark.parametrize("raw", [payload() + b"\n", SPACED], ids=["a document that ends in a newline", "space and tab around the key"])
def test_the_payloads_the_launcher_reads_the_same_way_are_answered(tmp_path, raw):
    agrees(tmp_path, TICKS["mid streak"], raw=raw)


def test_an_upper_case_id_is_answered_as_the_launcher_answers_it(tmp_path):
    upper = SID.upper()

    def setup(p):
        shutil.rmtree(p.agent / "sessions")
        (p.agent / "sessions" / upper).mkdir(parents=True)
        p.write(p.agent / "sessions" / upper / "binding.yaml", BINDING % (upper, AGENT))
        p.sdir = p.agent / "sessions" / upper
        p.state, p.tracker = p.sdir / "body-context-reads-pulse.txt", p.sdir / "body-context-reads.txt"
        p.tracked(0, header=upper)
        p.counter(0, 3)

    agrees(tmp_path, setup, raw=payload(upper))


# --------------------------------------------------------------------------- a loop session


LOOPS = {
    "autonomous": "autonomous\n",
    "no line end": "autonomous",
    "spaces, tabs and a carriage return inside the word": " au to\tnomous \r\n",
    "an empty line first": "\n\r\nautonomous\n",
}


@pytest.mark.parametrize("name", sorted(LOOPS))
def test_a_loop_session_with_no_news_due_is_answered_with_nothing_to_leave(tmp_path, name):
    said = agrees(tmp_path, tick(0, 4, deliberate=0, mode=LOOPS[name]))
    assert said[1] is None                      # and the launcher left the counter as it was: agrees() compared the two folders


def test_a_loop_session_whose_news_is_not_due_is_answered_too(tmp_path):
    agrees(tmp_path, tick(0, 4, deliberate=0, mode="autonomous\n", after=lambda p: p.stamp(30)))


@pytest.mark.parametrize("rest", [b"abc", b"abc\n", b"1\n", b"\n\n", b" 7"])
def test_only_the_first_line_of_the_stamp_is_the_time(tmp_path, rest):
    """The launcher reads one line, so a time with more after it is that time, wherever the rest ends."""
    said = agrees(tmp_path, tick(0, 4, deliberate=0, after=lambda p: p.news_raw(b"%d\n" % (p.clock() - 30) + rest)))
    assert said[0] == b""


@pytest.mark.parametrize("mode", ["autonomous\n", "assistant\n"])
def test_a_session_whose_news_was_never_read_is_the_childs(tmp_path, mode):
    """No stamp at all: the launcher writes one, and starts the interpreter that reads the board."""
    def setup(p):
        p.write(p.sdir / "body-claims", "g-1\n")
        p.mode(mode)

    declines(tmp_path, setup)
    p = Proj(tmp_path / "launch")
    setup(p)
    launch(p)
    assert p.news.is_file()


# Each is a stamp that holds a time 30 s ago (%d), or none, written in a way the launcher does not read as that time.
STAMPS = {"an empty stamp": b"", "a carriage return": b"%d\r\n", "a leading zero": b"0%d\n", "a zero": b"0\n", "a word": b"abc\n",
          "two numbers": b"%d 34\n", "a sign": b"+%d\n", "a fraction": b"%d.5\n", "a number past what bash counts": b"9" * 40 + b"\n",
          "a number, blanks past what is read, a letter": b"%d" + b" " * 300 + b"x\n", "a NUL": b"%d\x00\n",
          "a number a letter follows": b"%dx\n", "a number only on the second line": b"\n%d\n", "hex": b"0x1\n"}


@pytest.mark.parametrize("name", sorted(STAMPS))
def test_a_stamp_that_is_not_a_plain_number_is_the_childs(tmp_path, name):
    raw = STAMPS[name]
    raw = raw % (int(time.time()) - 30) if b"%d" in raw else raw
    declines(tmp_path, tick(0, 2, deliberate=0, after=lambda p: p.news_raw(raw)))


def test_a_stamp_that_cannot_be_read_is_the_childs(tmp_path):
    declines(tmp_path, tick(0, 2, deliberate=0, after=lambda p: (p.write(p.sdir / "body-claims", "g-1\n"), p.news.mkdir())))


# --------------------------------------------------------------------------- the clock of the news


NOW = 1_800_000_037                      # not a whole minute, so a clock that rounds down is told from one that does not
EVERY = int(re.search(r"^NEWS_EVERY_S=(\d+)", (SCRIPTS / LAUNCHER).read_text(encoding="utf-8"), re.M).group(1))
GUARD = fast.NEWS_GUARD_S


def test_the_news_period_is_the_launchers():
    assert fast.NEWS_EVERY_S == EVERY == 120
    assert 0 < GUARD < EVERY
    assert GUARD == 3


def timed(p, now):
    """The launcher in this project, told by the environment what the time is: the one line that reads the clock is replaced."""
    text = (SCRIPTS / LAUNCHER).read_text(encoding="utf-8")
    line = "printf -v _now '%(%s)T' -1"
    assert text.count(line) == 1
    path = p.root / "core" / "scripts" / "retrieval-pulse-timed.sh"
    path.write_bytes(text.replace(line, '_now="$PULSE_TEST_NOW"').encode("utf-8"))
    return launch(p, script="retrieval-pulse-timed.sh", PULSE_TEST_NOW=str(now))


def clocked(monkeypatch, now):
    monkeypatch.setattr(fast, "time", types.SimpleNamespace(time=lambda: float(now)))


@pytest.mark.parametrize("age,answered", [(0, True), (59, True), (EVERY - GUARD - 1, True), (EVERY - GUARD, False), (EVERY - 1, False),
                                          (EVERY, False), (EVERY + 1, False), (3600, False), (-5, True)])
def test_the_news_is_the_childs_from_the_age_at_which_it_may_fall_due_before_the_launcher_looks(tmp_path, monkeypatch, age, answered):
    clocked(monkeypatch, NOW)
    p = Proj(tmp_path / "p")
    tick(0, 3, deliberate=0, after=lambda q: q.stamp(age, NOW))(p)
    assert (fast.pulse(payload(), str(p.root), FLAG) is not None) is answered


@pytest.mark.parametrize("age,shift,due", [(EVERY - GUARD - 1, GUARD, False), (EVERY - GUARD, 0, False), (EVERY - GUARD, GUARD, True),
                                           (EVERY - 1, 0, False), (EVERY, 0, True)])
def test_a_call_the_answer_takes_is_never_one_the_launcher_finds_due_within_the_guard(tmp_path, monkeypatch, age, shift, due):
    """The launcher reads the clock later than the answerer: 'shift' seconds later here. An answered call must not be due then, and the
    first age declined is due at exactly the guard, so the guard is no wider than it has to be."""
    clocked(monkeypatch, NOW)
    p = Proj(tmp_path / "p")
    tick(0, 3, deliberate=0, after=lambda q: q.stamp(age, NOW))(p)
    answer = fast.pulse(payload(), str(p.root), FLAG)
    assert (answer is not None) == (age < EVERY - GUARD)
    assert answer is None or not due
    timed(p, NOW + shift)
    assert (p.news.read_bytes() == b"%d\n" % (NOW + shift)) is due


# --------------------------------------------------------------------------- the tick that is not silent, the pulse that is off


def test_a_tick_that_fires_is_the_childs_and_the_launcher_speaks_and_writes_it(tmp_path):
    setup = tick(0, THRESHOLD - 1, deliberate=0)
    declines(tmp_path, setup)
    p = Proj(tmp_path / "launch")
    setup(p)
    code, out, err = launch(p)
    assert code == 0 and b"retrieval-pulse" in err
    assert json.loads(out)["hookSpecificOutput"]["additionalContext"].startswith("[retrieval-pulse] ADVISORY")
    assert p.state.read_text(encoding="utf-8").split() == ["0", "0"]


@pytest.mark.parametrize("value,state,answered", [("3", (0, 0), True), ("3", (0, 1), True), ("3", (0, 2), False), ("1", (0, 0), False),
                                                  ("20", (0, 14), True), ("20", (0, 19), False), (" 7 ", (0, 5), True), ("+7", (0, 5), True),
                                                  ("x", (0, 3), True), ("1_0", (0, 8), True), ("1_0", (0, 9), False), ("", (0, 13), True)])
def test_a_threshold_of_the_environment_moves_the_tick_that_fires(tmp_path, value, state, answered):
    env = {"RETRIEVAL_PULSE_THRESHOLD": value}
    setup = tick(*state, deliberate=0)
    if answered:
        agrees(tmp_path, setup, env=env)
    else:
        declines(tmp_path, setup, env=env)
        p = Proj(tmp_path / "launch")
        setup(p)
        assert b"retrieval-pulse" in launch(p, **env)[2]


@pytest.mark.parametrize("value", ["0", "-1", "-20"])
def test_a_pulse_that_is_off_is_answered_with_nothing_written(tmp_path, value):
    said = agrees(tmp_path, tick(0, 4, deliberate=0), env={"RETRIEVAL_PULSE_THRESHOLD": value})
    assert said[1] is None


# --------------------------------------------------------------------------- who is calling


def with_agents(*names):
    def setup(p):
        p.tracked(0)
        p.counter(0, 3)
        for name in names:
            p.add_agent(name)
    return setup


def rebound(text):
    def setup(p):
        p.write(p.sdir / "binding.yaml", text)
    return setup


def bound_as(name, **kwargs):
    def setup(p):
        shutil.rmtree(p.agent)
        p.agent = p.add_agent(name, **kwargs)
        p.place()
        p.tracked(0)
        p.counter(0, 3)
    return setup


NO_ANSWER = {
    "no binding": bound_as(AGENT, binding=False),
    "two bindings": with_agents("b2"),
    "a binding of another shape": rebound(BINDING % (SID, AGENT) + "nested:\n  a: 1\n"),
    "a binding of another session": rebound(BINDING % (OTHER, AGENT)),
    "a binding of another agent": rebound(BINDING % (SID, "b2")),
    "a binding that names the session twice": rebound(BINDING % (SID, AGENT) + "session_id: %s\n" % SID),
    "a binding of a long document": rebound(BINDING % (SID, AGENT) + "x: y\n" * 17),
    "a binding that is not text": rebound(b"\xff\xfe" + (BINDING % (SID, AGENT)).encode()),
    "a binding with a date": rebound(BINDING % (SID, AGENT) + "date: 2026-12-14\n"),
    "no local paths": bound_as(AGENT, conf=False),
    "a reserved name": bound_as("meta"),
    "a name that YAML reads as a boolean": bound_as("yes"),
    "a name that YAML reads as null": bound_as("null"),
    "a name with a capital": bound_as("Alpha"),
    "a name with a dot": bound_as("a.b"),
    "a name that starts with a digit": bound_as("1a"),
}


@pytest.mark.parametrize("name", sorted(NO_ANSWER))
def test_a_session_the_binding_reader_would_not_settle_in_bash_is_the_childs(tmp_path, name):
    declines(tmp_path, NO_ANSWER[name])


def test_a_session_with_a_legacy_binding_only_is_the_childs(tmp_path):
    p = Proj(tmp_path / "p")
    (p.sdir / "binding.yaml").unlink()
    (p.root / "agents" / (".active-agent-" + SID)).write_text(AGENT + "\n", encoding="utf-8")
    assert fast.pulse(payload(), str(p.root), FLAG) is None


def test_a_session_id_that_is_not_a_uuid_is_the_childs_even_where_it_is_bound(tmp_path):
    odd = "not-a-session-id"
    p = Proj(tmp_path / "p")
    p.add_agent(AGENT, session=odd)
    assert fast.pulse(payload(odd), str(p.root), FLAG) is None
    assert fast.pulse(payload(), str(p.root), FLAG) is not None                  # the control: the same project, the id that is one


def test_a_binding_or_a_mode_file_of_more_than_the_bytes_read_is_the_childs(tmp_path):
    declines(tmp_path / "a", rebound(BINDING % (SID, AGENT) + "x: " + "y" * 5000 + "\n"))
    declines(tmp_path / "b", tick(0, 3, deliberate=0, mode=" " * 5000 + "autonomous\n"))
    agrees(tmp_path / "c", tick(0, 3, deliberate=0, mode=" " * 3000 + "assistant\n"))


def test_a_binding_that_is_a_folder_is_the_childs(tmp_path):
    def setup(p):
        (p.sdir / "binding.yaml").unlink()
        (p.sdir / "binding.yaml").mkdir()

    declines(tmp_path, setup)


def test_a_folder_named_as_a_binding_under_another_agent_is_not_a_second_binding(tmp_path):
    """The resolver counts files: the launcher settles on the one agent that has one, and so does the answer."""
    def setup(p):
        tick(0, 3, deliberate=0)(p)
        (p.add_agent("b2", binding=False) / "sessions" / SID / "binding.yaml").mkdir()

    agrees(tmp_path, setup)


def test_a_project_with_no_agents_folder_is_the_childs(tmp_path):
    p = Proj(tmp_path / "answer")
    shutil.rmtree(p.root / "agents")
    assert fast.pulse(payload(), str(p.root), FLAG) is None


@pytest.mark.parametrize("other", ["scripts", "node_modules", "x.y"])
def test_a_name_the_resolver_does_not_count_does_not_make_a_second_binding(tmp_path, other):
    """A folder with a reserved name or a dot, holding a binding of the same session, is not a second agent: the launcher counts one."""
    agrees(tmp_path, with_agents(other))


def test_the_names_of_the_folders_are_the_resolvers_and_the_binding_reader_is_the_injectors():
    import _bash_inject_fast as inj

    assert (inj._AGENTS_PARENT_DIR, inj._SESSIONS_DIRNAME, inj._SESSION_DIRNAME) == ("agents", "sessions", "session")
    text = (SCRIPTS / "session-binding-read.sh").read_text(encoding="utf-8")
    assert '_APD="agents"' in text and '_SDN="sessions"' in text
    source = Path(fast.__file__).read_text(encoding="utf-8")
    for word in ('"agents"', '"sessions"', '"session"'):       # a name of those folders is written once, in the module that owns it
        assert word not in source


# --------------------------------------------------------------------------- what is not a call to answer


RAW_NO_ANSWER = {
    "nothing": b"",
    "not a document": b"not json",
    "cut short": payload()[:-2],
    "text, not bytes": payload().decode(),
    "a carriage return at the end": payload() + b"\r\n",
    "two newlines at the end": payload() + b"\n\n",
    "session id not first": b'{"tool_name":"Bash","session_id":"' + SID.encode() + b'","tool_input":{"command":"ls"}}',
    "a byte before the document": b" x" + payload(),
    "a name that is not an id": payload("not-a-session-id"),
    "an id of another length": payload(SID + "0"),
    "an id with a letter past hex": payload(SID[:-1] + "g"),
    "an id with an escape in it": payload(SID[:-1] + chr(92) + "u0036"),
    "an empty id": payload(""),
    "a NUL": payload().replace(b"/repo", b"/r\x00o"),
    "no id at all": b'{"tool_name":"Bash"}',
    "a session with no binding": payload(OTHER),
    "an id past the head": b'{"x":"' + b"y" * 4100 + b'","session_id":"' + SID.encode() + b'"}',
    "blanks past the head before the key": b"{" + b" " * 4100 + payload()[1:],
}


@pytest.mark.parametrize("name", sorted(RAW_NO_ANSWER))
def test_a_payload_that_is_not_one_the_launcher_reads_the_session_of_in_bash_is_the_childs(tmp_path, name):
    declines(tmp_path, tick(0, 3, deliberate=0), raw=RAW_NO_ANSWER[name])


def test_an_environment_that_names_an_agent_or_a_path_is_the_childs(tmp_path):
    setup = tick(0, 3, deliberate=0)
    declines(tmp_path / "a", setup, told={})
    declines(tmp_path / "b", setup, told={fast.PATHS_FROM_FILES: "0"})
    declines(tmp_path / "c", setup, told={fast.PATHS_FROM_FILES: ""})
    declines(tmp_path / "d", setup, told=dict(FLAG, MIND_AGENT=AGENT))
    agrees(tmp_path / "e", setup, told=dict(FLAG, MIND_AGENT=""))                      # an empty word names nobody, for the launcher too


def test_the_dispatcher_vouches_for_the_environment_by_the_word_the_answerer_reads():
    assert fast.PATHS_FROM_FILES == "HOOK_PATHS_FROM_FILES"
    assert 'env["HOOK_PATHS_FROM_FILES"] = "1"' in (SCRIPTS / "hook_dispatch.py").read_text(encoding="utf-8")
    assert "MIND_AGENT" in hd.PATH_ENV_NAMES


# --------------------------------------------------------------------------- the call that is only compared


def child(stdout=b"", stderr=b"", code=0):
    """What the dispatcher holds of a started child that has ended."""
    res = hd.ChildResult(hi.ANSWERERS["retrieval-pulse"][0], 5)
    res.code, res.stdout, res.stderr = code, stdout, stderr
    return res


def fired(threshold=THRESHOLD):
    """A child whose tick fired at this threshold."""
    text = engine.PULSE_ADVISORY.format(n=threshold)
    said = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}
    return child(json.dumps(said).encode("utf-8"), text.encode("utf-8"))


def ask(p, notes):
    """One call whose answer is only compared, counted in the project's own folder."""
    (p.root / "core" / "logs").mkdir(exist_ok=True)
    spec = {"command": hi.ANSWERERS["retrieval-pulse"][0], "in_process": "retrieval-pulse", "answers_on": []}
    return hi.Ask(spec, payload(), str(p.root), dict(FLAG), "parallel", notes)


def tallied(p):
    return {f.name.rsplit(".", 1)[1]: f.stat().st_size for f in (p.root / "core" / "logs" / "hook-soak").iterdir()}


def child_ticks(p):
    """One child's tick, the engine's own as the launcher's python start makes it, and that child."""
    scope = fast._scope(engine, str(p.root), str(p.agent), AGENT)
    return fired() if engine.run_retrieval_pulse(scope, session_id=SID, threshold=THRESHOLD)[0] == 0 else child()


NEWS = {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                               "additionalContext": "[held-goal-news] You hold g-1, and b posted about it at 12:53Z (msg-1)"}}


def news(stderr=b""):
    """A child whose tick was silent and that printed the held-goal news."""
    return child(json.dumps(NEWS).encode("utf-8"), stderr)


@pytest.mark.parametrize("mode", ["autonomous\n", "assistant\n"])
@pytest.mark.parametrize("read_at,stderr,tally", [(GUARD + 1, b"", {"unpaired": 1}), (GUARD, b"", {"mismatch": 1}),
                                                  (GUARD + 1, b"warning", {"mismatch": 1})],
                         ids=["past the guard", "within the guard", "past the guard, with a word on stderr"])
def test_news_the_child_found_due_is_a_mismatch_unless_its_clock_was_past_the_guard(tmp_path, monkeypatch, mode, read_at, stderr, tally):
    """Live 2026-12-23T12:58: a child printed the held-goal news where the answer said nothing. The launcher reads the clock after the
    answer was worked out, and more than the guard later the news can have fallen due in between; answered, it goes out on the next call."""
    clocked(monkeypatch, NOW)
    p, notes = Proj(tmp_path / "p"), []
    tick(0, 3, deliberate=0, mode=mode, after=lambda q: q.stamp(EVERY - GUARD - 1, NOW))(p)
    asked = ask(p, notes)
    assert asked.stdout == b""
    p.news_raw("%d\n" % (NOW + read_at))
    asked.compare(news(stderr), notes)
    assert tallied(p) == tally


def test_news_that_was_due_at_the_answer_is_a_mismatch_however_late_the_child(tmp_path, monkeypatch):
    """A due check that misses a news is not excused by a child that tells it past the guard."""
    clocked(monkeypatch, NOW)
    monkeypatch.setattr(fast, "_news_may_be_due", lambda *args: False)      # the broken check
    p, notes = Proj(tmp_path / "p"), []
    tick(0, 3, deliberate=0, after=lambda q: q.stamp(3600, NOW))(p)
    asked = ask(p, notes)
    assert asked.stdout == b""
    p.news_raw("%d\n" % (NOW + GUARD + 1))
    asked.compare(news(), notes)
    assert tallied(p) == {"mismatch": 1}


@pytest.mark.parametrize("claimed_at,tally", [(NOW + 1, {"unpaired": 1}), (NOW, {"unpaired": 1}), (NOW - 60, {"mismatch": 1})],
                         ids=["since the answer", "in its second", "before it"])
def test_news_of_a_goal_claimed_after_the_answer_proves_nothing(tmp_path, monkeypatch, claimed_at, tally):
    clocked(monkeypatch, NOW)
    p, notes = Proj(tmp_path / "p"), []
    tick(0, 3, deliberate=0)(p)                      # nothing claimed yet, so no news to fall due
    asked = ask(p, notes)
    p.news_raw("%d\n" % (NOW + 1))
    os.utime(p.sdir / "body-claims", (claimed_at, claimed_at))
    asked.compare(news(), notes)
    assert tallied(p) == tally


@pytest.mark.parametrize("calls,read,tally", [(9, "as each child ends", {"match": 1, "unpaired": 8}), (9, "once all have ended", {"unpaired": 9}),
                                              (40, "as each child ends", {"match": 3, "unpaired": 37}), (40, "once all have ended", {"unpaired": 40})])
def test_calls_that_end_side_by_side_are_never_a_mismatch(tmp_path, calls, read, tally):
    """Every call is worked out while the counter holds 1:6, then their children tick one after another: the ninth fires, and whoever reads
    the counter after it finds the count begun again. Seen live on the first day (2026-12-17: expected 1:7, found 1:0), once for a silent
    child and once for the one that fired. Of forty, the sixteenth and the thirty-first come round to the same numbers."""
    p, notes = Proj(tmp_path / "p"), []
    tick(1, 6, deliberate=1)(p)
    age(p)
    asked = [ask(p, notes) for _ in range(calls)]
    assert [a.stdout for a in asked] == [b""] * calls
    if read == "as each child ends":
        for a in asked:
            a.compare(child_ticks(p), notes)
    else:
        ended = [child_ticks(p) for _ in asked]
        assert [i for i, res in enumerate(ended, 1) if res.stdout] == [i for i in (9, 24, 39) if i <= calls]
        for a, res in zip(asked, ended):
            a.compare(res, notes)
    assert (notes, tallied(p)) == ([], tally)


@pytest.mark.parametrize("label,after,res,verdict,named", [
    ("its own tick", lambda p: p.counter(0, 5), child(), "match", None),
    ("no tick", lambda p: None, child(), "mismatch", "pulse state (expected 0:5, not written)"),
    ("no tick, and it fired", lambda p: None, fired(), "mismatch", "pulse state (expected 0:5, not written)"),
    ("ticks beside its own", lambda p: p.counter(0, 6), child(), "unpaired", None),
    ("a pulse that fired beside it", lambda p: p.counter(0, 0), child(), "unpaired", None),
    ("the numbers it was worked out from, written again", lambda p: p.counter(0, 4), child(), "unpaired", None),
    ("its own tick is the one that fired", lambda p: p.counter(0, 0), fired(), "unpaired", None),
    ("it fired, and the ticks after it came to the same numbers", lambda p: p.counter(0, 5), fired(), "unpaired", None),
    ("it fired at another threshold", lambda p: p.counter(0, 0), fired(THRESHOLD + 1), "mismatch", "none"),
    ("another text", lambda p: p.counter(0, 5), child(b"x"), "mismatch", "none"),
    ("another text beside other ticks", lambda p: p.counter(0, 7), child(b"x"), "mismatch", "none"),
    ("a word on stderr beside other ticks", lambda p: p.counter(0, 7), child(b"", b"warning"), "mismatch", "none"),
    ("exit 2 beside other ticks", lambda p: p.counter(0, 7), child(code=2), "mismatch", "none"),
    ("a retrieval recorded beside it", lambda p: (p.tracked(1), p.counter(1, 0)), child(), "unpaired", None),
    ("a count nothing explains", lambda p: p.counter(9, 5), child(), "mismatch", "pulse state (expected 0:5, found 9:5)"),
    ("no counter", lambda p: p.state.unlink(), child(), "mismatch", "pulse state (expected 0:5, found none)"),
    ("no numbers", lambda p: p.write(p.state, "junk\n"), child(), "mismatch", "pulse state (expected 0:5, found none)"),
    ("one number", lambda p: p.write(p.state, "0\n"), child(), "mismatch", "pulse state (expected 0:5, found none)"),
])
def test_what_the_child_left_and_said_decides_the_verdict(tmp_path, label, after, res, verdict, named):
    """One call worked out while the counter holds 0:4, so that its answer would leave 0:5."""
    p, notes = Proj(tmp_path / "p"), []
    tick(0, 4, deliberate=0)(p)
    age(p)
    call = ask(p, notes)
    after(p)
    call.compare(res, notes)
    assert tallied(p) == {verdict: 1}
    assert [n["detail"].rsplit("; files unlike: ", 1)[1] for n in notes] == ([named] if verdict == "mismatch" else [])


def answered(tmp_path, streak=4, retrieved=0, last=None):
    p = Proj(tmp_path / "p")
    tick(retrieved if last is None else last, streak, deliberate=retrieved)(p)
    age(p)
    said = fast.pulse(payload(), str(p.root), FLAG)
    assert said is not None
    return p, said


@pytest.mark.parametrize("now,left,unlike", [(5, (4, 0), None), (5, (5, 3), None), (5, (6, 0), "found 6:0"), (5, (2, 0), "found 2:0"),
                                             (0, (0, 0), None), (0, (1, 2), None), (1, (0, 0), "found 0:0")])
def test_a_count_is_the_neighbours_only_between_the_one_worked_from_and_the_one_there_is_now(tmp_path, now, left, unlike):
    """Retrievals recorded, or the tracker begun again, between the answer and this look: the child may have seen any count on the way."""
    p, said = answered(tmp_path, streak=3, retrieved=3)
    p.tracked(now)
    p.counter(*left)
    assert said[2](child()) == (unlike and "pulse state (expected 3:4, %s)" % unlike)


def test_a_tick_that_begins_the_count_again_is_matched_at_streak_zero(tmp_path):
    p, said = answered(tmp_path, streak=5, retrieved=3, last=2)
    assert said[2](child()) == "pulse state (expected 3:0, not written)"
    p.counter(3, 0)
    assert said[2](child()) == ""
    p.counter(3, 1)
    assert said[2](child()) is None


def test_the_first_tick_of_a_session_is_matched_by_the_counter_it_makes(tmp_path):
    p = Proj(tmp_path / "p")
    p.tracked(0)
    said = fast.pulse(payload(), str(p.root), FLAG)
    assert not p.state.exists() and said[2](child()) == "pulse state (expected 0:1, found none)"
    p.counter(0, 1)
    assert said[2](child()) == ""


def test_a_look_that_fails_is_taken_once_more(tmp_path, monkeypatch):
    """The counter is replaced under its name, and on Windows a look at that instant can fail."""
    p, said = answered(tmp_path)
    p.state.unlink()
    slept = []
    monkeypatch.setattr(fast.time, "sleep", lambda s: slept.append(s) or p.counter(0, 5))
    assert said[2](child()) == "" and slept == [fast.RELOOK_S]
    p.state.unlink()
    monkeypatch.setattr(fast.time, "sleep", slept.append)
    assert said[2](child()) == "pulse state (expected 0:5, found none)" and slept == [fast.RELOOK_S] * 2


def test_the_commit_leaves_the_counter_the_engine_writes(tmp_path):
    p, said = answered(tmp_path, streak=6)
    said[1]()
    assert p.state.read_bytes() == ("0 7" + "\n").replace("\n", os.linesep).encode("ascii")
    assert said[2](child()) == ""


@pytest.mark.parametrize("threshold", [None, 3])
def test_a_child_that_fires_is_known_by_the_words_the_launcher_prints(tmp_path, threshold):
    """The real launcher one tick short of its threshold, beside an answer worked out at the start of the streak."""
    env = {} if threshold is None else {"RETRIEVAL_PULSE_THRESHOLD": str(threshold)}
    p = Proj(tmp_path / "p")
    tick(0, 0, deliberate=0)(p)
    age(p)
    said = fast.pulse(payload(), str(p.root), dict(FLAG, **env))
    other = fast.pulse(payload(), str(p.root), dict(FLAG, RETRIEVAL_PULSE_THRESHOLD=str((threshold or THRESHOLD) + 1)))
    p.counter(0, (threshold or THRESHOLD) - 1)                 # the calls beside it ticked first
    code, out, err = launch(p, **env)
    assert code == 0 and out.strip() and err.strip() and p.state.read_text(encoding="utf-8").split() == ["0", "0"]
    assert said[2](child(out, err)) is None and said[2](child(b"", err)) is None
    assert other[2](child(out, err)) == ""                     # an answer that counts to another threshold does not know them: a mismatch


# --------------------------------------------------------------------------- the engine


@pytest.mark.parametrize("last,streak", [(None, None), (0, 0), (0, 5), (0, 14), (3, 2), (1, 0)])
@pytest.mark.parametrize("threshold", [None, 0, 3, -1])
def test_the_step_writes_nothing_and_the_run_is_the_step_and_its_write(tmp_path, monkeypatch, last, streak, threshold):
    monkeypatch.delenv("RETRIEVAL_PULSE_THRESHOLD", raising=False)
    p, q = Proj(tmp_path / "step"), Proj(tmp_path / "run")
    for one in (p, q):
        tick(last, streak, deliberate=1)(one)
    before = p.snapshot()
    result, path, state = engine.retrieval_pulse_step(fast._scope(engine, str(p.root), str(p.agent), AGENT), session_id=SID,
                                                      threshold=threshold)
    assert p.snapshot() == before and not (p.root / "core" / "logs").exists()
    off = threshold is not None and threshold <= 0
    assert (path is None, state is None) == (off, off)
    assert engine.run_retrieval_pulse(fast._scope(engine, str(q.root), str(q.agent), AGENT), session_id=SID, threshold=threshold) == result
    if state is not None:
        engine._write_pulse_state(path, *state)
    assert p.snapshot() == q.snapshot()


def test_the_step_says_what_the_run_says_for_every_branch(tmp_path):
    p = Proj(tmp_path / "p")
    scope = fast._scope(engine, str(p.root), str(p.agent), AGENT)
    p.tracked(0)
    p.counter(0, THRESHOLD - 1)
    result, path, state = engine.retrieval_pulse_step(scope, session_id=SID, environ={})
    assert (result[0], result[1].startswith("[retrieval-pulse] ADVISORY: %d " % THRESHOLD), path, state) == (0, True, p.state, (0, 0))
    assert engine.retrieval_pulse_step(scope, session_id=SID, quiet=True, environ={})[0] == (0, "", "")
    p.counter(0, 2)
    assert engine.retrieval_pulse_step(scope, session_id=SID, environ={}) == ((1, "", ""), p.state, (0, 3))
    p.counter(5, 2)
    assert engine.retrieval_pulse_step(scope, session_id=SID, environ={}) == ((1, "", ""), p.state, (0, 0))
    assert engine.retrieval_pulse_step(scope, session_id=SID, environ={"RETRIEVAL_PULSE_THRESHOLD": "0"}) == ((1, "", ""), None, None)
    nowhere = engine.Scope(p.root, None, None, None, ())
    assert engine.retrieval_pulse_step(nowhere, session_id=SID, environ={}) == ((1, "", ""), None, None)
    assert engine.pulse_threshold(None, {}) == THRESHOLD and engine.pulse_threshold(4, {"RETRIEVAL_PULSE_THRESHOLD": "9"}) == 4
    assert engine.pulse_threshold(None, {"RETRIEVAL_PULSE_THRESHOLD": "9"}) == 9
    assert engine.pulse_threshold(None, {"RETRIEVAL_PULSE_THRESHOLD": "x"}) == THRESHOLD


def test_the_environment_the_step_reads_is_the_one_it_is_given(tmp_path, monkeypatch):
    monkeypatch.setenv("RETRIEVAL_PULSE_THRESHOLD", "2")
    p = Proj(tmp_path / "p")
    p.tracked(0)
    p.counter(0, 1)
    scope = fast._scope(engine, str(p.root), str(p.agent), AGENT)
    assert engine.retrieval_pulse_step(scope, session_id=SID)[0][0] == 0
    assert engine.retrieval_pulse_step(scope, session_id=SID, environ={})[0][0] == 1


# --------------------------------------------------------------------------- the file the child writes


@pytest.mark.parametrize("with_session_dir", [True, False])
def test_the_scope_built_here_keeps_the_counter_where_the_childs_does(tmp_path, with_session_dir):
    """With the folder of the session (a binding.yaml puts it there) and without (a legacy binding): the engine's own routing, held
    against a start of the child's script."""
    p = Proj(tmp_path / "p")
    if not with_session_dir:
        shutil.rmtree(p.sdir)
    done = subprocess.run([sys.executable, str(p.root / "core" / "scripts" / "context-reads.py"), "retrieval-pulse", "--session-id", SID],
                          env=clean_env(MIND_AGENT=AGENT), capture_output=True, timeout=300)
    assert done.returncode == 1 and done.stdout == b"", done.stderr
    found = sorted(x.relative_to(p.root).as_posix() for x in (p.root / "agents").rglob("*") if x.is_file() and "pulse" in x.name)
    mine = engine.pulse_state_path(fast._scope(engine, str(p.root), str(p.agent), AGENT), session_id=SID)
    assert found == [mine.relative_to(p.root).as_posix()]
    assert (mine.parent == p.sdir) is with_session_dir


# --------------------------------------------------------------------------- the dispatcher's python


def test_the_answerer_runs_where_the_dispatcher_runs_with_no_site_packages(tmp_path):
    p = Proj(tmp_path / "p")
    p.tracked(0)
    p.counter(0, 2)
    raw = tmp_path / "payload.json"
    raw.write_bytes(payload())
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import _retrieval_pulse_fast as fast; "
            "said = fast.pulse(open(sys.argv[3], 'rb').read(), sys.argv[2], {'HOOK_PATHS_FROM_FILES': '1'}); "
            "import types; said[1](); print(said[0], said[2](types.SimpleNamespace(code=0, stdout=b'', stderr=b'')) == '', sorted(set(sys.modules) & {'yaml', '_paths', 'dataclasses', 'inspect', 'typing', 'site'}))")
    done = subprocess.run([sys.executable, "-S", "-c", code, str(SCRIPTS), str(p.root), str(raw)], capture_output=True, text=True, timeout=120)
    assert (done.returncode, done.stdout.split(" ", 1), done.stderr) == (0, ["b''", "True []\n"], "")
    assert p.state.read_text(encoding="utf-8").split() == ["0", "3"]


def test_an_answerer_that_raises_is_the_childs(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p")
    tick(0, 3, deliberate=0)(p)
    monkeypatch.setattr(engine, "retrieval_pulse_step", lambda *a, **k: 1 / 0)
    assert fast.pulse(payload(), str(p.root), FLAG) is None


def test_the_registry_and_the_dispatcher_name_the_answerer_as_the_one_beside_the_launcher():
    command, answerer, version = hi.ANSWERERS["retrieval-pulse"]
    assert command == "bash $CLAUDE_PROJECT_DIR/core/scripts/" + LAUNCHER and callable(answerer) and version == 3
