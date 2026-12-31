"""goal-precondition-set.py step 4c: a wait keyed on a board tag nothing defines is refused ().

A wait whose command filters the board on a tag that no convention defines and no post has carried
opens only if a poster happens to use the word. g-374-1538 waited on such a tag with no safety time.
Every read is stubbed: the convention text and the board are fixtures, never the live stores (guard-708).
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load():
    spec = importlib.util.spec_from_file_location("goal_precondition_set_tags",
                                                  CORE_SCRIPTS / "goal-precondition-set.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PCS = _load()

GATE = "precondition-undefined-tag"
OVERRIDE = "--override-undefined-tag"
CONVENTIONS = ("A post names its goal in its tags. Route it with requires_action_by:<agent> or "
               "requires_action_by:<goal>-holder. The job posts its result tagged run-result. "
               "A slot is billed.")


def _cmd(tag_part: str, channel: str = "coordination") -> str:
    return f"bash core/scripts/board-read.sh --channel {channel} {tag_part} --json | grep -q ."


def _wait(tag_part: str, channel: str = "coordination") -> dict:
    return {"type": "command_succeeds", "id": "pc-tag-wait", "command": _cmd(tag_part, channel),
            "timeout_seconds": 60}


class _Board:
    """The board as a fixture: which tags were carried on which channel; records every read."""

    def __init__(self, carried=None, fail=False):
        self.carried = carried or {}
        self.fail = fail
        self.reads = []

    def __call__(self, tag, channels):
        self.reads.append((tag, tuple(channels)))
        if self.fail:
            raise OSError("board-read.sh rc=1 on coordination")
        return any(tag in self.carried.get(ch, ()) for ch in channels)


@pytest.fixture
def board(monkeypatch):
    b = _Board()
    monkeypatch.setattr(PCS, "_board_carried", b)
    monkeypatch.setattr(PCS, "_convention_text", lambda: CONVENTIONS)
    # step 4e reads the board folder; these tests cover step 4c only
    monkeypatch.setattr(PCS, "channel_file_verdict", lambda e: ("noop", None))
    return b


# ── 1. which tags the command filters on ──────────────────────────────────────

@pytest.mark.parametrize("part, expected", [
    ("--tag prod-reading", ["prod-reading"]),
    ('--tag "prod-reading"', ["prod-reading"]),
    ("--tag 'prod-reading'", ["prod-reading"]),
    ("--tag=prod-reading", ["prod-reading"]),
    ("--holder-tag requires_action_by:g-1-01-holder --board-tag pr-12", ["requires_action_by:g-1-01-holder", "pr-12"]),
    ("--tag a-b --tag a-b", ["a-b"]),
    ("--author alpha", []),
])
def test_board_tags_reads_every_tag_flag_once(part, expected):
    assert PCS.board_tags({"command": _cmd(part)}) == expected


def test_a_tag_written_inside_a_grep_is_not_read_as_a_tag_flag():
    entry = {"command": 'bash core/scripts/board-read.sh --channel coordination --json | grep -q \'"tags": \\["prod-reading"\''}
    assert PCS.board_tags(entry) == []


# ── 2. what defines a tag ─────────────────────────────────────────────────────

@pytest.mark.parametrize("tag", ["g-374-1538", "g-370-12294", "pr-1205"])
def test_a_family_tag_is_defined_without_any_convention_text(tag):
    assert PCS.tag_defined(tag, "")


@pytest.mark.parametrize("tag", ["requires_action_by:g-374-2857-holder", "requires_action_by:bravo", "run-result"])
def test_a_tag_a_convention_names_is_defined(tag):
    assert PCS.tag_defined(tag, CONVENTIONS)


@pytest.mark.parametrize("tag", ["prod-reading", "billed-slot", "run", "target:g-1-01"])
def test_a_tag_no_convention_names_is_not_defined(tag):
    # 'billed' and 'result' are in the text, 'run' only inside 'run-result': whole words only
    assert not PCS.tag_defined(tag, CONVENTIONS)


def test_a_prefix_inside_a_longer_word_does_not_define_a_colon_tag():
    assert not PCS.tag_defined("target:g-1-01", "the retarget:g-1-01 note")
    assert PCS.tag_defined("target:g-1-01", "a post tagged target:<goal> opens the turn")


# ── 3. the verdict ────────────────────────────────────────────────────────────

def test_an_undefined_tag_no_post_carried_is_blocked_and_named(board):
    decision, why = PCS.board_tag_verdict(_wait("--tag prod-reading"))
    assert decision == "block"
    assert "'prod-reading'" in why and "reply_to" in why and OVERRIDE in why
    assert board.reads == [("prod-reading", ("coordination",))]


def test_an_undefined_tag_a_post_carried_passes(board):
    board.carried = {"coordination": {"use-reader-independent-read"}}
    assert PCS.board_tag_verdict(_wait("--tag use-reader-independent-read")) == ("pass", None)


def test_the_board_is_read_on_the_channel_the_wait_reads(board):
    board.carried = {"coordination": {"prod-reading"}}
    assert PCS.board_tag_verdict(_wait("--tag prod-reading", channel="decisions"))[0] == "block"
    assert board.reads == [("prod-reading", ("decisions",))]


def test_a_defined_tag_never_reads_the_board(board):
    verdict = PCS.board_tag_verdict(_wait("--holder-tag requires_action_by:g-1-01-holder --tag g-1-01 --tag run-result"))
    assert verdict == ("pass", None) and board.reads == []


def test_a_wait_with_no_tag_is_a_noop_and_reads_nothing(board, monkeypatch):
    monkeypatch.setattr(PCS, "_convention_text", lambda: pytest.fail("conventions read for a wait with no tag"))
    assert PCS.board_tag_verdict({"type": "after_time", "id": "x", "after": "2026-12-20T00:00:00"}) == ("noop", None)
    assert board.reads == []


def test_a_board_read_that_fails_is_a_fail_open_naming_the_error(board):
    board.fail = True
    assert PCS.board_tag_verdict(_wait("--tag prod-reading")) == ("fail_open", "OSError: board-read.sh rc=1 on coordination")


def test_an_unreadable_convention_set_is_a_fail_open_before_any_board_read(monkeypatch):
    def boom():
        raise OSError("no convention file was read")
    monkeypatch.setattr(PCS, "_convention_text", boom)
    monkeypatch.setattr(PCS, "_board_carried", lambda t, c: pytest.fail("board read after a failed convention read"))
    assert PCS.board_tag_verdict(_wait("--tag prod-reading")) == ("fail_open", "OSError: no convention file was read")


# ── 4. main(): the write path and its gate-firings rows ───────────────────────

class _Res:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


class _Store:
    def __init__(self, pcs=None):
        self.goal = {"id": "g-1-01", "status": "pending", "title": "t", "description": "d",
                     "verification": {"outcomes": ["o"], "checks": [], "preconditions": copy.deepcopy(pcs or [])}}
        self.writes = []

    def run(self, argv, input=None, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            return _Res(json.dumps([self.goal]))
        if "aspirations-update-goal.sh" in joined:
            self.writes.append(argv)
            self.goal["verification"] = json.loads(input)
            return _Res(json.dumps(self.goal))
        raise AssertionError(f"unexpected call: {joined}")


def _main(monkeypatch, capsys, store, entry, *flags):
    monkeypatch.setattr(PCS._gfa, "_run", store.run)
    monkeypatch.setattr(PCS, "_evaluate", lambda e: {"passed": False, "evaluable": True, "reason": "stubbed"})
    monkeypatch.setattr(PCS, "own_pr_wait_refusal", lambda g, s, e: None)
    logged = []
    monkeypatch.setitem(sys.modules, "_gate_log",
                        type("GL", (), {"log": staticmethod(lambda *a, **k: logged.append((a, k)))}))
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(json.dumps(entry)))
    try:
        rc = PCS.main(["--source", "world", store.goal["id"], "--entry-stdin", *flags])
    except SystemExit as exc:
        rc = exc.code
    out, err = capsys.readouterr()
    return rc, out, err, logged


def _rows(logged):
    """(decision, kwargs) of every row written under this gate's id."""
    return [(a[1], k) for a, k in logged if a and a[0] == GATE]


def test_main_refuses_the_wait_writes_nothing_and_logs_one_block_row(board, monkeypatch, capsys):
    store = _Store()
    rc, out, err, logged = _main(monkeypatch, capsys, store, _wait("--tag prod-reading"))
    assert rc == 2 and store.writes == [] and "NOTHING WAS WRITTEN" in err and "'prod-reading'" in err
    rows = _rows(logged)
    assert [d for d, _ in rows] == ["block"]
    assert rows[0][1]["trigger_matched"] == "prod-reading" and rows[0][1]["extra"] == {"goal_id": "g-1-01"}


def test_the_refusal_covers_dry_run_too(board, monkeypatch, capsys):
    store = _Store()
    rc, out, err, _ = _main(monkeypatch, capsys, store, _wait("--tag prod-reading"), "--dry-run")
    assert rc == 2 and store.writes == []


def test_the_override_writes_the_wait_and_logs_an_override_row_with_its_reason(board, monkeypatch, capsys):
    store = _Store()
    why = "the lead posts it under this tag, agreed on the thread"
    rc, out, err, logged = _main(monkeypatch, capsys, store, _wait("--tag prod-reading"), OVERRIDE, why)
    assert rc == 0 and len(store.writes) == 1
    rows = _rows(logged)
    assert [d for d, _ in rows] == ["override"] and rows[0][1]["override_reason"] == why
    # the gate is still asked, so the row records a refusal that was overridden, not an unneeded flag
    assert board.reads == [("prod-reading", ("coordination",))]


def test_an_unneeded_override_logs_a_pass_row(board, monkeypatch, capsys):
    store = _Store()
    rc, out, err, logged = _main(monkeypatch, capsys, store, _wait("--tag run-result"), OVERRIDE, "belt and braces")
    assert rc == 0 and len(store.writes) == 1
    assert [(d, k["override_reason"]) for d, k in _rows(logged)] == [("pass", None)]


def test_a_wait_on_a_defined_tag_is_written_with_one_pass_row(board, monkeypatch, capsys):
    store = _Store()
    rc, out, err, logged = _main(monkeypatch, capsys, store, _wait("--tag run-result"))
    assert rc == 0 and len(store.writes) == 1
    assert [d for d, _ in _rows(logged)] == ["pass"]


def test_a_check_that_cannot_run_writes_the_wait_and_logs_a_fail_open_row(board, monkeypatch, capsys):
    board.fail = True
    store = _Store()
    rc, out, err, logged = _main(monkeypatch, capsys, store, _wait("--tag prod-reading"))
    assert rc == 0 and len(store.writes) == 1 and "could not run" in err
    rows = _rows(logged)
    assert [d for d, _ in rows] == ["fail_open"]
    assert rows[0][1]["gate_error"] == "OSError: board-read.sh rc=1 on coordination"


def test_a_wait_with_no_board_tag_is_written_and_leaves_no_row(board, monkeypatch, capsys):
    store = _Store()
    entry = {"type": "after_time", "id": "pc-later", "after": "2026-12-20T00:00:00"}
    rc, out, err, logged = _main(monkeypatch, capsys, store, entry)
    assert rc == 0 and len(store.writes) == 1 and _rows(logged) == [] and board.reads == []


@pytest.mark.parametrize("limit, writes", [({"net_at": "2099-01-01T00:00:00"}, 0), ({}, 1)],
                         ids=["unchanged", "gets-only-its-time-limit"])  # 
def test_an_unchanged_wait_is_not_asked_and_leaves_no_row(board, monkeypatch, capsys, limit, writes):
    entry = _wait("--tag prod-reading")
    store = _Store([{**entry, **limit}])
    rc, out, err, logged = _main(monkeypatch, capsys, store, entry)
    assert rc == 0 and len(store.writes) == writes and board.reads == [] and _rows(logged) == []


@pytest.mark.parametrize("why", ["", "   ", "line one\nline two"])
def test_a_blank_or_two_line_override_is_a_usage_error(board, monkeypatch, capsys, why):
    store = _Store()
    rc, out, err, _ = _main(monkeypatch, capsys, store, _wait("--tag prod-reading"), OVERRIDE, why)
    assert rc == 2 and store.writes == [] and f"{OVERRIDE} needs one line" in err
