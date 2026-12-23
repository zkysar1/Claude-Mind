"""Tests for assistant-turn-tick.py (/respond Step 7.6 cadence nudge)."""

import importlib.util
import json

import pytest

from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "assistant-turn-tick.py"
_spec = importlib.util.spec_from_file_location("assistant_turn_tick", SCRIPT)
att = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(att)


class FakeRuntime:
    """Stands in for the session and WM scripts; never touches live working memory."""

    def __init__(self, mode="assistant", state="IDLE", count="null", debt="null",
                 read_rc=0, set_rc=0, diary_rc=0):
        self.v = dict(mode=mode, state=state, count=count, debt=debt)
        self.read_rc, self.set_rc, self.diary_rc = read_rc, set_rc, diary_rc
        self.calls = []

    def __call__(self, cmd, stdin=None):
        j = " ".join(cmd)
        self.calls.append((j, stdin))
        if "session-mode-get" in j:
            return 0, self.v["mode"] + "\n", ""
        if "session-state-get" in j:
            return 0, self.v["state"] + "\n", ""
        if "wm-read.sh assistant_turn_count" in j:
            return self.read_rc, self.v["count"] + "\n", "daemon down" if self.read_rc else ""
        if "wm-read.sh knowledge_debt" in j:
            return 0, self.v["debt"] + "\n", ""
        if "wm-set.sh" in j:
            return self.set_rc, "", "stale write" if self.set_rc else ""
        if "execution-diary.sh" in j:
            return self.diary_rc, "", "diary down" if self.diary_rc else ""
        raise AssertionError(j)

    def writes(self):
        return [(c.split()[-1], v) for c, v in self.calls if "wm-set.sh" in c]

    def diary(self):
        return [json.loads(v) for c, v in self.calls if "execution-diary.sh" in c]


@pytest.mark.parametrize("mode,state", [("reader", "IDLE"), ("reader", "RUNNING"), ("autonomous", "RUNNING")])
def test_skips_without_reading_or_writing(mode, state):
    rt = FakeRuntime(mode=mode, state=state)
    out = att.tick(run=rt)
    assert "skipped" in out and rt.writes() == [] and not any("wm-read" in c for c, _ in rt.calls)


def test_observer_session_counts():
    rt = FakeRuntime(mode="assistant", state="RUNNING", count="3")
    assert att.tick(run=rt) == {"count": 4, "nudge": None}
    assert rt.writes() == [("assistant_turn_count", "4")]


def test_null_counter_starts_at_one():
    rt = FakeRuntime(count="null")
    assert att.tick(run=rt)["count"] == 1


def test_cadence_nudge_with_debt_and_diary():
    rt = FakeRuntime(count="9", debt='[{"a":1},{"b":2},{"c":3}]')
    out = att.tick(run=rt)
    assert out["count"] == 10 and out["debt_count"] == 3
    assert out["nudge"] == ("▸ 10 substantive turns this session. 3 knowledge_debt entries queued. "
                            "Consider `/encode-session` to flush in-flight learning to the tree.")
    assert rt.diary() == [{"entry_type": "observation",
                           "content": "Step 7.6 cadence nudge surfaced at turn 10 with 3 debt entries"}]


@pytest.mark.parametrize("n,text", [(0, "No knowledge_debt queued"), (1, "1 knowledge_debt entry queued"),
                                    (2, "2 knowledge_debt entries queued")])
def test_debt_summary(n, text):
    assert att.debt_summary(n) == text


def test_debt_null_or_garbage_is_zero():
    assert att.debt_count("null") == 0 and att.debt_count("oops") == 0 and att.debt_count('{"x":1}') == 0


def test_unreadable_counter_writes_nothing():
    rt = FakeRuntime(read_rc=1)
    out = att.tick(run=rt)
    assert "unreadable" in out["error"] and rt.writes() == []
    with pytest.raises(ValueError):
        att.parse_count("true")


def test_write_and_diary_failures_reported():
    rt = FakeRuntime(count="19", set_rc=9, diary_rc=1)
    out = att.tick(run=rt)
    assert out["count"] == 20 and "stale write" in out["write_error"] and "diary down" in out["diary_error"]


def test_dry_run_reads_but_writes_nothing():
    rt = FakeRuntime(count="9")
    out = att.tick(dry_run=True, run=rt)
    assert out["nudge"] and rt.writes() == [] and rt.diary() == []


def test_custom_cadence(capsys):
    rt = FakeRuntime(count="4")
    att.main(["--cadence", "5"], run=rt)
    out = json.loads(capsys.readouterr().out)
    assert out["count"] == 5 and out["nudge"].startswith("▸ 5 substantive turns")
