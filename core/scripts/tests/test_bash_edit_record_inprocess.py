#!/usr/bin/env python3
"""bash-edit-record worked out in the dispatcher's own process and held against its real launcher (_bash_edit_record_fast.py; ).

Four layers, each able to fail alone:
  - the two halves of the engine: the read half leaves no byte behind, the write half appends before it closes the command's window;
  - the answer beside the REAL launcher in a scratch project: what commit leaves is what the launcher leaves, and a child that did just
    that reads "";
  - which calls are left to the launcher;
  - the compared call: a difference is named only where no call beside this one can have made it, and the calls of many sessions at once
    are never a mismatch.
"""
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import _bash_edit_record as engine  # noqa: E402
import _bash_edit_record_fast as fast  # noqa: E402
import _bash_inflight as inflight  # noqa: E402
import hook_dispatch as hd  # noqa: E402
import hook_inprocess as hi  # noqa: E402
import test_bash_edit_record as rec  # noqa: E402  -- the scratch repo that holds the real launcher and its files

NAME = "bash-edit-record"
COMMAND = hi.ANSWERERS[NAME][0]
AGENT = "alpha"
SID = "0f0e0d0c-1111-4222-8333-444455556666"
OTHER = "0f0e0d0c-1111-4222-8333-44445555ffff"
BINDING = "session_id: %s\nagent: %s\nmode: assistant\nstarted_at: '2026-12-14T12:15:20'\nstarted_by: claude-code\n"
LOG = "agents/%s/session/uncommitted-edits.jsonl" % AGENT
CURSOR = "agents/%s/session/.bash-edit-cursor" % AGENT
PENDING = "agents/%s/session/.bash-edit-pending" % AGENT


class Proj:
    """A scratch project: the real launcher, one agent with its bound sessions and a cursor a minute old."""

    def __init__(self, tmp, sessions=(SID,), now=None):
        tmp.mkdir(parents=True, exist_ok=True)
        self.root = rec._setup_repo(tmp)
        (self.root / "core" / "logs").mkdir(exist_ok=True)
        rec._age_setup_files(self.root, int(time.time()) - 3600)
        self.now = int(time.time()) if now is None else now
        for sid in sessions:
            self.bind(sid)
        self.seed(self.now - 60)

    def bind(self, sid, agent=AGENT):
        folder = self.root / "agents" / agent / "sessions" / sid
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "binding.yaml").write_bytes((BINDING % (sid, agent)).encode())

    def seed(self, epoch):
        (self.root / CURSOR).write_bytes(b"%d\n" % epoch)

    def cursor(self):
        return (self.root / CURSOR).read_bytes()

    def window(self, sid, command, start):
        return rec._open(rec._session_dir(self.root, AGENT, sid), command, start)

    def windows(self):
        """{(session, window key)} of every window file there is."""
        return {(p.parent.parent.name, p.name) for p in (self.root / "agents" / AGENT / "sessions").glob("*/.bash-inflight/*")}

    def change(self, rel, age=5):
        """A file written "age" seconds before the clock of this project."""
        return rec._make_file(self.root, rel, self.now - age)

    def change_now(self, rel):
        return rec._make_file(self.root, rel, int(time.time()), "# written since\n")

    def append(self, **row):
        with open(self.root / LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")

    def payload(self, sid=SID, command="ls"):
        """As the harness sends it: compact, the session id first, the text in UTF-8 rather than escaped."""
        return json.dumps({"session_id": sid, "tool_name": "Bash", "tool_input": {"command": command}}, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8")

    def env(self, **more):
        """The environment of the dispatcher and of its child: it names no agent, session or path, and no test run (the tally counts)."""
        env = rec._hermetic_env(**{"CLAUDE_PROJECT_DIR": str(self.root), "HOOKS_DAEMON_ENABLED": "0", fast.PATHS_FROM_FILES: "1", **more})
        env.pop("PYTEST_CURRENT_TEST", None)
        return env

    def ask(self, payload=None):
        said = fast.record(payload or self.payload(), str(self.root), self.env())
        assert said is not None and said[0] == b"", said
        return said

    def child(self, payload=None):
        res = hd.run_child(COMMAND, str(self.root), payload or self.payload(), 60, self.env())
        assert (res.code, res.stdout, res.stderr, res.spawn_error) == (0, b"", b"", None), (res.code, res.stdout, res.stderr, res.spawn_error)
        return res

    def rows(self):
        return rec._records(self.root, AGENT)

    def stamps(self):
        return {(r["file"], r["sid"], tuple(r.get("candidates", ()))) for r in self.rows()}

    def tally(self):
        folder = self.root / "core" / "logs" / "hook-soak"
        return {p.name.rsplit(".", 1)[1]: p.stat().st_size for p in folder.iterdir()} if folder.is_dir() else {}


def _snapshot(root):
    return {p.relative_to(root).as_posix(): (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def _args(p, sid=SID, command="ls"):
    return dict(proot=str(p.root), logp=str(p.root / LOG), cur=p.now - 60, nowe=int(time.time()), sid=sid,
                sroot=str(p.root / "agents" / AGENT / "sessions"), key=inflight.command_key(command))


# --------------------------------------------------------------------------- the two halves of the engine


def test_the_read_half_names_the_rows_and_leaves_no_byte_behind(tmp_path):
    p = Proj(tmp_path / "p")
    p.window(SID, "ls", p.now - 30)
    p.change("core/scripts/new-tool.py")
    before = _snapshot(p.root)

    rows = engine.find_rows(**_args(p))

    assert [(r["file"], r["sid"]) for r in rows] == [("core/scripts/new-tool.py", SID)]
    assert _snapshot(p.root) == before, "the read half wrote something"


def test_the_read_half_names_no_row_for_a_change_that_is_logged(tmp_path):
    p = Proj(tmp_path / "p")
    _logged_already(p)

    assert engine.find_rows(**_args(p)) == []


def test_the_rows_are_in_the_log_before_the_window_of_the_command_is_closed(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p")
    p.window(SID, "ls", p.now - 30)
    p.change("core/scripts/new-tool.py")
    close, at_close = inflight.close_window, []

    def closing(session_dir, key):
        log = p.root / LOG
        at_close.append(log.is_file() and b"core/scripts/new-tool.py" in log.read_bytes())
        return close(session_dir, key)

    monkeypatch.setattr(inflight, "close_window", closing)

    assert engine.record(**_args(p)) == 1
    assert at_close == [True] and p.windows() == set()


def test_a_command_that_outran_its_window_is_still_credited(tmp_path):
    p = Proj(tmp_path / "p")
    rec._open(rec._session_dir(p.root, AGENT, SID), "ls", p.now - 30, expires=p.now - 1)
    p.change("core/scripts/slow.py")

    assert engine.record(**_args(p)) == 1
    assert p.stamps() == {("core/scripts/slow.py", SID, ())} and p.windows() == set()


def test_a_log_that_cannot_be_written_still_ends_the_window(tmp_path):
    p = Proj(tmp_path / "p")
    p.window(SID, "ls", p.now - 30)
    p.change("core/scripts/new-tool.py")
    (p.root / LOG).mkdir()

    assert engine.record(**_args(p)) == 0
    assert p.windows() == set()


def test_a_window_a_reader_holds_for_a_moment_is_still_closed(tmp_path, monkeypatch):
    """Windows refuses the delete while another process has the file open: the recorders and answers beside this call read it."""
    p = Proj(tmp_path / "p")
    window = p.window(SID, "ls", p.now - 30)
    unlink, held = Path.unlink, [3]

    def busy(self, *args, **kwargs):
        if self == window and held[0]:
            held[0] -= 1
            raise PermissionError(13, "being used by another process")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", busy)

    assert inflight.close_window(p.root / "agents" / AGENT / "sessions" / SID, inflight.command_key("ls")) == p.now - 30
    assert p.windows() == set() and held == [0]


def test_a_window_a_later_command_of_the_same_text_opened_during_the_scan_is_left_open(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p")
    p.window(SID, "ls", p.now - 30)
    p.change("core/scripts/new-tool.py")
    walk = engine._changed_files

    def and_again(*args):
        p.window(SID, "ls", p.now)       # the same command text, started again while the scan of the first still runs
        return walk(*args)

    monkeypatch.setattr(engine, "_changed_files", and_again)

    assert engine.record(**_args(p)) == 1
    assert p.windows() == {(SID, inflight.command_key("ls"))}


# --------------------------------------------------------------------------- the answer beside its real launcher


ZETA_SID = "0f0e0d0c-9999-4222-8333-444455556666"       # a session of another agent of the checkout ()


def _zeta_row(p, rel, mtime, **fields):
    """A row of zeta's log: with `rec` as its Write/Edit recorder writes it, without as its scan does."""
    with open(p.root / "agents" / "zeta" / "session" / "uncommitted-edits.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"file": rel, "mtime": mtime, **fields}) + "\n")


def _zeta_window(p, start):
    return rec._open(rec._session_dir(p.root, "zeta", ZETA_SID), "zeta-build", start)


def _nothing(p):
    p.window(SID, "ls", p.now - 30)


def _own_change(p):
    p.window(SID, "ls", p.now - 30)
    p.change("core/scripts/mine.py")


def _two_commands_running(p):
    p.window(SID, "ls", p.now - 30)
    p.window(OTHER, "sleep 9", p.now - 20)
    p.change("core/config/both.yaml")


def _changed_before_the_command(p):
    p.window(SID, "ls", p.now - 2)
    p.change(".claude/rules/early.md", age=40)


def _only_the_siblings_was_running(p):
    p.window(SID, "ls", p.now - 3)
    p.window(OTHER, "sleep 9", p.now - 50)
    p.change("core/scripts/theirs.py", age=20)


def _no_window_at_all(p):
    p.change("core/scripts/unwindowed.py")


def _logged_already(p):
    p.window(SID, "ls", p.now - 30)
    p.change("core/scripts/written-by-a-tool.py")
    p.append(file="core/scripts/written-by-a-tool.py", mtime=p.now - 5, sid=OTHER, rec=2)


def _ignored_trees_only(p):
    p.window(SID, "ls", p.now - 30)
    p.change("core/logs/touched.log")
    p.change("core/scripts/.platform-memo.sh")


def _another_agents_work(p):
    p.window(SID, "ls", p.now - 30)
    _zeta_window(p, p.now - 50)                         # a command of zeta's ran too
    p.change("core/scripts/mine.py")
    p.change("core/scripts/theirs.py", age=6)
    _zeta_row(p, "core/scripts/theirs.py", p.now - 6, sid=ZETA_SID, rec=2)


SCENARIOS = [_nothing, _own_change, _two_commands_running, _changed_before_the_command, _only_the_siblings_was_running, _no_window_at_all,
             _logged_already, _ignored_trees_only, _another_agents_work]


@pytest.mark.parametrize("prepare", SCENARIOS, ids=lambda f: f.__name__.strip("_"))
def test_what_commit_leaves_is_what_the_launcher_leaves(tmp_path, prepare):
    here = Proj(tmp_path / "here")
    there = Proj(tmp_path / "there", now=here.now)
    for p in (here, there):
        prepare(p)

    commit = here.ask()[1]
    said = there.ask()
    res = there.child()
    commit()

    def bare(rows):
        return [{k: v for k, v in row.items() if k != "edit_ts"} for row in rows]

    assert bare(here.rows()) == bare(there.rows())
    assert here.windows() == there.windows()
    for p in (here, there):
        assert re.fullmatch(rb"[1-9][0-9]+\n", p.cursor()) and int(p.cursor()) >= p.now
    assert said[2](res) == "", "a child that left exactly what commit leaves reads unlike"


def test_the_scenarios_credit_what_their_names_say(tmp_path):
    """The positive control of the scenarios above: the two sides agreeing on an empty log would prove nothing."""
    want = {
        _own_change: {("core/scripts/mine.py", SID, ())},
        _two_commands_running: {("core/config/both.yaml", "", (SID, OTHER))},
        _changed_before_the_command: {(".claude/rules/early.md", "", ())},
        _only_the_siblings_was_running: {("core/scripts/theirs.py", OTHER, ())},
        _no_window_at_all: {("core/scripts/unwindowed.py", "", ())},
        _logged_already: {("core/scripts/written-by-a-tool.py", OTHER, ())},
        _ignored_trees_only: set(),
        _another_agents_work: {("core/scripts/mine.py", "", (SID, ZETA_SID))},
    }
    for i, (prepare, stamps) in enumerate(want.items()):
        p = Proj(tmp_path / str(i))
        prepare(p)
        p.ask()[1]()
        assert p.stamps() == stamps, prepare.__name__


def test_a_command_beyond_ascii_has_the_same_window_key_on_both_sides(tmp_path):
    p = Proj(tmp_path / "p")
    command = "echo 'é → ✓'"
    p.window(SID, command, p.now - 30)
    p.change("core/scripts/mine.py")
    payload = p.payload(command=command)
    said = p.ask(payload)

    assert said[2](p.child(payload)) == ""
    assert p.stamps() == {("core/scripts/mine.py", SID, ())} and p.windows() == set()


def test_where_the_entry_names_this_kind_of_box_the_answer_is_used_and_no_child_starts(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)
    spec = {"command": COMMAND, "in_process": NAME, "answers_on": [hi.box_kind("parallel")]}
    notes, started = [], len(hd._STARTED)

    res = hd.child_result(spec, p.payload(), str(p.root), p.env(), 60, "parallel", notes)

    assert (res.code, res.stdout, notes, len(hd._STARTED)) == (0, b"", [], started)
    assert p.stamps() == {("core/scripts/mine.py", SID, ())}
    assert p.windows() == set() and int(p.cursor()) >= p.now
    assert p.tally() == {"answered": 1}


def test_a_row_logged_since_the_walk_is_not_appended_again(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)
    commit = p.ask()[1]
    p.append(file="core/scripts/mine.py", mtime=p.now - 5, sid=OTHER)      # a call beside this one, which read the older cursor

    commit()

    assert [(r["file"], r["sid"]) for r in p.rows()] == [("core/scripts/mine.py", OTHER)] and p.windows() == set()


def test_commit_leaves_open_the_window_a_later_command_of_the_same_text_opened(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)
    commit = p.ask()[1]
    p.window(SID, "ls", p.now)

    commit()

    assert p.windows() == {(SID, inflight.command_key("ls"))}


@pytest.mark.parametrize("stops_in", ["_other_agents", "write_rows"])
def test_a_commit_stopped_before_its_rows_are_in_the_log_leaves_the_cursor_for_the_next_call(tmp_path, monkeypatch, stops_in):
    """The dispatcher gives commit a deadline, abandons one that overruns it and starts no child after it. With the cursor moved first,
    a commit stopped in its reads or in its write left the cursor past changes it never logged, and no later call would scan them again."""
    p = Proj(tmp_path / "p")
    _own_change(p)
    commit = p.ask()[1]
    before = (p.cursor(), p.rows())

    def stopped(*args, **kwargs):
        raise TimeoutError("abandoned")

    monkeypatch.setattr(engine, stops_in, stopped)
    with pytest.raises(TimeoutError):
        commit()

    assert (p.cursor(), p.rows()) == before


# --------------------------------------------------------------------------- which calls are left to the launcher


@pytest.mark.parametrize("spoil", ["an agent named in the environment", "not from a dispatcher that names none", "the session id not first",
                                   "a document that does not close", "no binding", "two bindings", "no cursor", "a cursor that is no number",
                                   "a cursor that ends in CR", "a scan a daemon still owes"])
def test_a_call_the_answer_cannot_read_is_left_to_the_launcher(tmp_path, spoil):
    p = Proj(tmp_path / "p")
    _own_change(p)
    payload, env = p.payload(), p.env()
    assert fast.record(payload, str(p.root), env) is not None, "the unspoiled call must be answered"

    if spoil == "an agent named in the environment":
        env["MIND_AGENT"] = AGENT
    elif spoil == "not from a dispatcher that names none":
        del env[fast.PATHS_FROM_FILES]
    elif spoil == "the session id not first":
        payload = b'{"tool_name":"Bash",' + payload[1:]
    elif spoil == "a document that does not close":
        payload = payload[:-1]
    elif spoil == "no binding":
        (p.root / "agents" / AGENT / "sessions" / SID / "binding.yaml").unlink()
    elif spoil == "two bindings":
        p.bind(SID, agent="zeta")
    elif spoil == "no cursor":
        (p.root / CURSOR).unlink()
    elif spoil == "a cursor that is no number":
        (p.root / CURSOR).write_bytes(b"yesterday\n")
    elif spoil == "a scan a daemon still owes":
        (p.root / PENDING).write_bytes(b"%d\n" % (p.now - 60))
    else:
        (p.root / CURSOR).write_bytes(b"%d\r\n" % (p.now - 60))

    assert fast.record(payload, str(p.root), env) is None


# --------------------------------------------------------------------------- the compared call


def _compared(p, before_child=None):
    said = p.ask()
    if before_child:
        before_child(p)
    return said[2](p.child())


def test_a_file_the_walk_here_cannot_see_is_named(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p")
    _own_change(p)
    p.change("core/scripts/hidden.py")
    walk = engine._changed_files
    monkeypatch.setattr(engine, "_changed_files",
                        lambda *a: (row for row in walk(*a) if row[0] != "core/scripts/hidden.py"))

    assert _compared(p) == fast.LOG


def test_a_child_that_scans_from_later_than_the_answer_is_named(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)

    assert _compared(p, lambda p: p.seed(p.now + 100)) == fast.LOG


def test_a_child_that_left_nothing_is_named_by_every_file_it_owed(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)
    unlike = p.ask()[2]

    assert unlike(hd.ChildResult(COMMAND, 60)) == " ".join(sorted([fast.LOG, fast.CURSOR, inflight.DIRNAME]))


def test_a_stamp_the_child_read_otherwise_is_named(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)

    assert _compared(p, lambda p: p.window(SID, "ls", p.now + 100)) == fast.LOG


def _sibling_advanced_the_cursor(p):
    p.seed(int(time.time()) + 1)


def test_a_row_another_running_session_may_still_write_is_unpaired(tmp_path):
    p = Proj(tmp_path / "p", sessions=(SID, OTHER))
    _own_change(p)
    p.window(OTHER, "sleep 9", p.now - 1)

    assert _compared(p, _sibling_advanced_the_cursor) is None


def test_what_a_child_left_beside_a_running_session_proves_nothing(tmp_path):
    p = Proj(tmp_path / "p", sessions=(SID, OTHER))
    _own_change(p)
    p.window(OTHER, "sleep 9", p.now - 1)
    unlike = p.ask()[2]

    assert unlike(hd.ChildResult(COMMAND, 60)) is None


def test_a_stamp_a_closed_sibling_window_moved_is_unpaired(tmp_path):
    p = Proj(tmp_path / "p", sessions=(SID, OTHER))
    _two_commands_running(p)

    closed = lambda p: inflight.close_window(p.root / "agents" / AGENT / "sessions" / OTHER, inflight.command_key("sleep 9"))
    assert _compared(p, closed) is None
    assert p.stamps() == {("core/config/both.yaml", SID, ())}


def test_a_file_another_recorder_logged_beside_the_call_is_unpaired(tmp_path):
    """The row of a Write edit of this session, say, is not one of this recorder's: what this one would have stamped is not in the log."""
    p = Proj(tmp_path / "p")
    _own_change(p)

    assert _compared(p, lambda p: p.append(file="core/scripts/mine.py", mtime=p.now - 5, sid=SID, rec=2)) is None


def test_a_file_written_after_the_answer_is_unpaired(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)

    assert _compared(p, lambda p: p.change_now("core/scripts/late.py")) is None
    assert "core/scripts/late.py" in {row["file"] for row in p.rows()}


def test_a_file_written_again_after_the_answer_is_unpaired(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)

    assert _compared(p, lambda p: p.change_now("core/scripts/mine.py")) is None


def test_a_file_moved_in_with_its_old_time_after_the_answer_is_unpaired(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)
    outside = rec._make_file(p.root, "elsewhere/moved.py", p.now - 10)

    assert _compared(p, lambda p: os.replace(outside, p.root / "core" / "scripts" / "moved.py")) is None
    assert "core/scripts/moved.py" in {row["file"] for row in p.rows()}


def test_a_file_whose_listing_lagged_for_the_answer_is_unpaired(tmp_path, monkeypatch):
    """Windows can list the old time of a file a writer holds open: the walk here passes it over, the child's walk finds it."""
    p = Proj(tmp_path / "p")
    _own_change(p)
    p.change("core/scripts/held.py")
    walk, walks = engine._changed_files, []

    def lagging(*args):
        walks.append(args)
        first = len(walks) == 1
        return [row for row in walk(*args) if not (first and row[0] == "core/scripts/held.py")]

    monkeypatch.setattr(engine, "_changed_files", lagging)

    assert _compared(p) is None
    assert len(walks) == 2, "the second walk is what tells a lag from a walk that differs"


def test_a_file_that_moves_while_the_walk_is_asked_again_is_unpaired(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p")
    _own_change(p)
    p.change("core/scripts/busy.py")
    walk, walks = engine._changed_files, []

    def busy(*args):
        walks.append(args)
        rows = [row for row in walk(*args) if row[0] != "core/scripts/busy.py"]
        if len(walks) == 2:
            p.change_now("core/scripts/busy.py")
        return rows

    monkeypatch.setattr(engine, "_changed_files", busy)

    assert _compared(p) is None


def test_a_log_rewritten_beside_the_call_is_unpaired(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)
    p.append(file="core/scripts/gone.py", mtime=1, sid="")

    assert _compared(p, lambda p: (p.root / LOG).write_bytes(b"")) is None


def test_a_scan_the_daemon_still_has_to_run_is_unpaired(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p")
    _own_change(p)
    monkeypatch.setattr(fast, "PENDING_WAIT_S", 0.05)

    assert _compared(p, lambda p: (p.root / PENDING).write_bytes(b"%d\n" % p.now)) is None


def _between_two_reads(monkeypatch, names, then):
    """"then" runs once, when the first of these reads of the answerer has returned: the moment between the two."""
    done = []
    for name in names:
        def read(*args, _read=getattr(fast, name)):
            got = _read(*args)
            if not done:
                done.append(True)
                then()
            return got

        monkeypatch.setattr(fast, name, read)


def test_a_sibling_that_ends_between_the_two_reads_of_the_answer_leaves_the_call_comparable(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p", sessions=(SID, OTHER))
    _own_change(p)
    p.window(OTHER, "sleep 9", p.now - 20)

    def ends():                          # as a recorder ends: its row, then its window
        p.append(file="core/scripts/mine.py", mtime=p.now - 5, sid="", candidates=[SID, OTHER])
        inflight.close_window(p.root / "agents" / AGENT / "sessions" / OTHER, inflight.command_key("sleep 9"))

    _between_two_reads(monkeypatch, ("_end_of", "_others"), ends)

    assert _compared(p) == ""


def test_a_sibling_that_ends_between_the_two_reads_of_the_compare_is_not_named(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p", sessions=(SID, OTHER))
    _own_change(p)

    def ends():
        p.append(file="core/scripts/mine.py", mtime=p.now - 5, sid=SID)     # it started after the change: this session alone
        inflight.close_window(p.root / "agents" / AGENT / "sessions" / OTHER, inflight.command_key("sleep 9"))

    def meanwhile(p):                    # a sibling starts, and its recorder moves the cursor before the child reads it
        p.window(OTHER, "sleep 9", int(time.time()))
        p.seed(int(time.time()) + 1)
        _between_two_reads(monkeypatch, ("_added", "_others"), ends)

    assert _compared(p, meanwhile) == ""


def test_a_stamp_that_names_a_session_seen_at_neither_read_is_unpaired(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p", sessions=(SID, OTHER))
    p.window(SID, "ls", p.now - 30)
    walk, walks = engine._changed_files, []

    def during(*args):
        if not walks:                    # a sibling starts and writes a file while the walk here runs
            p.window(OTHER, "sleep 9", int(time.time()))
            p.change_now("core/scripts/theirs.py")
        walks.append(args)
        return walk(*args)

    monkeypatch.setattr(engine, "_changed_files", during)

    def it_ends(p):                      # before the child: it logs the file, this command still running, and closes its window
        mtime = int((p.root / "core" / "scripts" / "theirs.py").stat().st_mtime)
        p.append(file="core/scripts/theirs.py", mtime=mtime, sid="", candidates=[SID, OTHER])
        inflight.close_window(p.root / "agents" / AGENT / "sessions" / OTHER, inflight.command_key("sleep 9"))

    assert _compared(p, it_ends) is None


def test_no_second_walk_is_begun_that_the_compare_has_no_time_for(tmp_path, monkeypatch):
    p = Proj(tmp_path / "p")
    _own_change(p)
    p.change("core/scripts/held.py")
    walk, walks = engine._changed_files, []

    def slow(*args):
        walks.append(args)
        time.sleep(0.3)
        return [row for row in walk(*args) if not (len(walks) == 1 and row[0] == "core/scripts/held.py")]

    monkeypatch.setattr(engine, "_changed_files", slow)
    monkeypatch.setattr(hi, "DEADLINE_S", 0.5)

    assert _compared(p) is None
    assert len(walks) == 1


@pytest.mark.parametrize("sessions", [9, 40])
def test_the_calls_of_many_sessions_at_once_are_never_a_mismatch(tmp_path, monkeypatch, sessions):
    sids = ["0f0e0d0c-1111-4222-8333-%012x" % i for i in range(sessions)]
    p = Proj(tmp_path / "p", sessions=sids)
    for i, sid in enumerate(sids):
        p.window(sid, "edit %d" % i, p.now - 30)
        p.change("core/scripts/tool_%d.py" % i)
    spec = {"command": COMMAND, "in_process": NAME, "answers_on": []}
    env, notes = p.env(), []

    def one(i):
        payload = p.payload(sids[i], "edit %d" % i)
        ask = hi.Ask(spec, payload, str(p.root), env, "parallel", notes)
        ask.compare(hd.run_child(COMMAND, str(p.root), payload, 120, env), notes)

    # Real calls are one dispatcher process each. Threads of one interpreter queue for its lock at every small read, and on Linux the
    # answer of the fortieth took 11 s, so the answer's time limit is lifted here: the test is about what the compare says.
    monkeypatch.setattr(hi, "DEADLINE_S", 120.0)
    # the verdicts themselves: on Windows two calls that end in one moment can add one byte between them to the tally file
    verdicts, count = [], hi.Ask._count
    monkeypatch.setattr(hi.Ask, "_count", lambda ask, verdict: (verdicts.append(verdict), count(ask, verdict))[1])
    threads = [threading.Thread(target=one, args=(i,)) for i in range(sessions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(240)

    # "declined": the sessions share one cursor file, and a call that reads it while another rewrites it finds it empty. The child answers.
    assert len(verdicts) == sessions and set(verdicts) <= {"match", "unpaired", "declined"}, (sorted(verdicts), notes[:5])
    assert set(p.tally()) == set(verdicts) and notes == []
    assert {row["file"] for row in p.rows()} == {"core/scripts/tool_%d.py" % i for i in range(sessions)}
    assert p.windows() == set()


# --------------------------------------------------------------------------- another agent of the checkout ()


def test_an_edit_another_agent_logged_beside_the_call_is_not_named(tmp_path):
    """The child leaves out what the Write/Edit recorder of another agent has logged by then: its missing row proves nothing."""
    p = Proj(tmp_path / "p")
    _own_change(p)

    assert _compared(p, lambda p: _zeta_row(p, "core/scripts/mine.py", p.now - 5, sid=ZETA_SID, rec=2)) is None
    assert p.rows() == []


def test_a_window_of_another_agent_that_closed_beside_the_call_leaves_the_stamp_uncompared(tmp_path):
    """The answer names nobody, for zeta's command can have made the change; by the child that command is over and logged nothing."""
    p = Proj(tmp_path / "p")
    p.window(SID, "ls", p.now - 30)
    window = _zeta_window(p, p.now - 50)
    p.change("core/scripts/mine.py")

    assert _compared(p, lambda p: window.unlink()) is None
    assert p.stamps() == {("core/scripts/mine.py", SID, ())}


def test_a_stamp_the_child_read_otherwise_is_named_beside_another_agents_work(tmp_path):
    """What zeta knows did not move, so the difference is the answer's own."""
    p = Proj(tmp_path / "p")
    _another_agents_work(p)

    assert _compared(p, lambda p: p.window(SID, "ls", p.now + 100)) == fast.LOG


def test_a_row_of_another_agent_that_left_its_log_beside_the_call_is_not_named(tmp_path):
    """A prune of zeta's log: the child records what the answer left to zeta, and the walk asked again names it too."""
    p = Proj(tmp_path / "p")
    _own_change(p)
    _zeta_row(p, "core/scripts/mine.py", p.now - 5, sid=ZETA_SID, rec=2)
    zeta_log = p.root / "agents" / "zeta" / "session" / "uncommitted-edits.jsonl"

    assert _compared(p, lambda p: zeta_log.write_bytes(b"")) is None
    assert {row["file"] for row in p.rows()} == {"core/scripts/mine.py"}


def test_an_edit_another_agent_logged_since_the_walk_is_not_appended(tmp_path):
    p = Proj(tmp_path / "p")
    _own_change(p)
    commit = p.ask()[1]
    _zeta_row(p, "core/scripts/mine.py", p.now - 5, sid=ZETA_SID, rec=2)

    commit()

    assert p.rows() == [] and p.windows() == set()


# --------------------------------------------------------------------------- the registry


def test_the_recorder_is_answered_on_windows_and_compared_on_every_other_kind_of_box():
    """windows did on 2026-12-23 (): a Windows desktop read 19,748 match and no mismatch at version 1."""
    registry = json.loads((ROOT / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))
    hooks = [h for blocks in registry["hooks"].values() for block in blocks for h in block["hooks"] if h["command"] == COMMAND]
    assert [(h.get("in_process"), h.get("answers_on")) for h in hooks] == [(NAME, ["windows"])]
