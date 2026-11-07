"""A failed command_succeeds carries the head of its command's stdout ().

A gate script says what its exit MEANS in its own words (0 OPEN / 1 CLOSED / 2 UNKNOWN);
the evaluator used to report only "exit N", so an UNKNOWN gate read as still true.

All subprocess calls are monkeypatched; nothing runs. The cache fixture mirrors
test_predicate_command_cache.py (tmp agent dir + MIND_AGENT).
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import predicate  # noqa: E402
from gates import check_schema  # noqa: E402


CMD = "bash core/scripts/widget-probe.sh"
MARK = predicate.STDOUT_HEAD_MARK


def _pc(**extra):
    p = {"id": "pc-widget", "type": "command_succeeds", "command": CMD}
    p.update(extra)
    return p


@pytest.fixture()
def agent_cache(tmp_path, monkeypatch):
    agent_root = tmp_path / "agents" / "testag"
    (agent_root / "session").mkdir(parents=True)
    monkeypatch.setenv("MIND_AGENT", "testag")
    monkeypatch.setattr(predicate, "_agent_dir", lambda name: agent_root)


def _prints(monkeypatch, rc, stdout):
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=rc, stdout=stdout, stderr=b"")
    monkeypatch.setattr(predicate.subprocess, "run", fake_run)


def test_failed_command_reason_carries_the_scripts_own_verdict_words(agent_cache, monkeypatch):
    _prints(monkeypatch, 2, b"UNKNOWN -- x gate not measured\n")
    r = predicate.evaluate(_pc())
    assert r.passed is False
    assert r.observed_value == 2 and isinstance(r.observed_value, int)
    assert r.reason == "exit 2" + MARK + "UNKNOWN -- x gate not measured"


def test_silent_failure_keeps_the_bare_exit_reason(agent_cache, monkeypatch):
    _prints(monkeypatch, 1, b"")
    assert predicate.evaluate(_pc()).reason == "exit 1"
    _prints(monkeypatch, 1, b"  \n\t\n")
    assert predicate.evaluate(_pc()).reason == "exit 1"


def test_a_passing_command_is_ok_whatever_it_prints(agent_cache, monkeypatch):
    _prints(monkeypatch, 0, b"OPEN -- all good\n")
    r = predicate.evaluate(_pc())
    assert r.passed is True and r.reason == "ok" and r.observed_value == 0


def test_the_head_is_one_line_and_bounded(agent_cache, monkeypatch):
    _prints(monkeypatch, 1, ("CLOSED\nline two\r\n" + "z" * 400).encode("utf-8"))
    head = predicate.evaluate(_pc()).reason.split(MARK, 1)[1]
    assert "\n" not in head and "\r" not in head
    assert head.startswith("CLOSED line two zzz")
    assert len(head) == predicate.STDOUT_HEAD_CHARS


def test_undecodable_bytes_do_not_raise(agent_cache, monkeypatch):
    _prints(monkeypatch, 3, b"bad \xff\xfe bytes")
    r = predicate.evaluate(_pc())
    assert r.reason.startswith("exit 3" + MARK + "bad ") and r.observed_value == 3


def test_the_cache_carries_the_head_into_the_replayed_reason(agent_cache, monkeypatch):
    _prints(monkeypatch, 2, b"UNKNOWN -- x\n")
    first = predicate.evaluate(_pc(cache_ttl_minutes=60))
    second = predicate.evaluate(_pc(cache_ttl_minutes=60))
    assert first.reason == "exit 2" + MARK + "UNKNOWN -- x"
    assert second.reason.startswith(first.reason + " (cached from ")
    assert second.observed_value == 2


def test_a_scripts_words_never_make_a_well_formed_check_read_as_malformed(agent_cache, monkeypatch):
    # The control: the word the script prints IS a schema marker, so judging the whole
    # reason (what is_schema_failure did before) would call this check malformed.
    _prints(monkeypatch, 1, b"required file missing")
    reason = predicate.evaluate(_pc()).reason
    assert any(s in reason for s in check_schema.SCHEMA_REASONS)
    assert check_schema.is_schema_failure(reason) is False
    # ...and the evaluator's own schema reasons are still judged.
    assert check_schema.is_schema_failure("missing command") is True
    assert check_schema.is_schema_failure(predicate.evaluate({"id": "x", "type": "command_succeeds"}).reason) is True
