"""Tests for program-alignment-record.py (aspirations-select Program-alignment bookkeeping)."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "program-alignment-record.py"
_spec = importlib.util.spec_from_file_location("program_alignment_record", SCRIPT)
par = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(par)


class FakeRuntime:
    """Stands in for board-post.sh / wm-read.sh / wm-set.sh; never touches live WM."""

    def __init__(self, streak="null", read_rc=0, post_rc=0, set_rc=0):
        self.streak, self.read_rc, self.post_rc, self.set_rc = streak, read_rc, post_rc, set_rc
        self.calls = []

    def __call__(self, cmd, stdin=None):
        joined = " ".join(cmd)
        self.calls.append((joined, stdin))
        if "board-post.sh" in joined:
            return self.post_rc, "msg-123\n", "" if self.post_rc == 0 else "board down"
        if "wm-read.sh" in joined:
            return self.read_rc, self.streak + "\n", "" if self.read_rc == 0 else "daemon down"
        if "wm-set.sh" in joined:
            return self.set_rc, "", "" if self.set_rc == 0 else "stale write"
        raise AssertionError("unexpected command " + joined)

    def sets(self):
        return [(c.split("wm-set.sh")[1].split()[0], v) for c, v in self.calls if "wm-set.sh" in c]


@pytest.mark.parametrize("current,aligned,expect", [
    (0, True, (0, False)), (2, True, (0, False)),
    (0, False, (1, False)), (1, False, (2, False)), (2, False, (0, True)), (7, False, (0, True)),
])
def test_next_state(current, aligned, expect):
    assert par.next_state(current, aligned, 3) == expect


def test_parse_streak_null_is_zero_and_bool_refused():
    assert par.parse_streak("null") == 0 and par.parse_streak(" 2\n") == 2
    with pytest.raises(ValueError):
        par.parse_streak("true")
    with pytest.raises(ValueError):
        par.parse_streak("not json")


def test_aligned_posts_and_resets_without_reading():
    rt = FakeRuntime(streak="2")
    out = par.record("g-9-01", True, "serves the program", run=rt)
    assert not any("wm-read.sh" in c for c, _ in rt.calls)
    assert rt.sets() == [("program_misalignment_streak", "0")]
    post = [v for c, v in rt.calls if "board-post.sh" in c][0]
    assert post == "goal=g-9-01; aligned=true; note=serves the program"
    assert out["board"] == {"posted": True, "id": "msg-123"} and out["boost_fired"] is False


def test_misaligned_increments():
    rt = FakeRuntime(streak="1")
    out = par.record("g-9-01", False, "tactical drift", run=rt)
    assert rt.sets() == [("program_misalignment_streak", "2")]
    assert out["streak"] == {"before": 1, "after": 2, "updated": True}


def test_third_misalignment_fires_boost_and_resets():
    rt = FakeRuntime(streak="2")
    out = par.record("g-9-01", False, "x", run=rt)
    assert rt.sets() == [("boost_generative_sparks", "true"), ("program_misalignment_streak", "0")]
    assert out["boost_fired"] is True


def test_unreadable_streak_left_alone():
    rt = FakeRuntime(read_rc=1)
    out = par.record("g-9-01", False, "x", run=rt)
    assert rt.sets() == []
    assert out["streak"]["updated"] is False and "unreadable" in out["streak"]["error"]
    assert out["board"]["posted"] is True


def test_board_failure_does_not_block_streak():
    rt = FakeRuntime(streak="null", post_rc=1)
    out = par.record("g-9-01", False, "x", run=rt)
    assert out["board"]["posted"] is False and "board down" in out["board"]["error"]
    assert rt.sets() == [("program_misalignment_streak", "1")]


def test_set_failure_reported():
    rt = FakeRuntime(streak="0", set_rc=9)
    out = par.record("g-9-01", False, "x", run=rt)
    assert out["streak"]["updated"] is False and "stale write" in out["streak"]["errors"][0]


def test_note_newlines_collapsed():
    assert par.board_body("g", False, "a\n  b") == "goal=g; aligned=false; note=a b"


def test_dry_run_writes_nothing_but_reads_streak():
    rt = FakeRuntime(streak="2")
    out = par.record("g-9-01", False, "x", dry_run=True, run=rt)
    assert [c for c, _ in rt.calls if "wm-set.sh" in c or "board-post.sh" in c] == []
    assert out["boost_fired"] is True and out["board"]["would_post"].startswith("goal=g-9-01")


def test_cli_dry_run_aligned_needs_no_runtime():
    proc = subprocess.run([sys.executable, str(SCRIPT), "--goal", "g-1-01", "--aligned", "true",
                           "--note", "ok", "--dry-run"], capture_output=True, text=True)
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    assert out["streak"] == {"before": None, "after": 0} and out["dry_run"] is True


def test_cli_rejects_bad_aligned_value():
    proc = subprocess.run([sys.executable, str(SCRIPT), "--goal", "g", "--aligned", "maybe"],
                          capture_output=True, text=True)
    assert proc.returncode == 2
