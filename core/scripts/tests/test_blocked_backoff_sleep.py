"""Tests for blocked-backoff-sleep.py (all-blocked Step B7) and the
--advance-blocked-sleeps option it adds to loop-state-bump-counters.py."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
_spec = importlib.util.spec_from_file_location("blocked_backoff_sleep", SCRIPTS / "blocked-backoff-sleep.py")
bbs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bbs)

NOW = datetime(2026, 12, 18, 12, 0, 0)


class FakeRuntime:
    """Stands in for dry-idle-tick, wm-read, wm-set, the bump helper and the
    diary; never touches live working memory."""

    def __init__(self, tick=None, tick_rc=0, loop_state=None, read_rc=0, fail=()):
        self.tick, self.tick_rc = tick, tick_rc
        self.loop_state, self.read_rc, self.fail = loop_state, read_rc, set(fail)
        self.calls = []

    def __call__(self, cmd, stdin=None):
        j = " ".join(str(c) for c in cmd)
        self.calls.append((j, stdin))
        if "dry-idle-tick.py" in j:
            return self.tick_rc, (json.dumps(self.tick) + "\n") if self.tick is not None else "", ""
        if "wm-read.sh" in j:
            return self.read_rc, json.dumps(self.loop_state), "daemon down" if self.read_rc else ""
        for name in ("wm-set.sh", "loop-state-bump-counters.py", "execution-diary.sh"):
            if name in j:
                return (1, "", "%s failed" % name) if name in self.fail else (0, "", "")
        raise AssertionError("unexpected command: " + j)

    def called(self, name):
        return [c for c in self.calls if name in c[0]]


def _ls(n):
    return {"goals_completed": 4, "signals": {"consecutive_blocked_sleeps": n, "quiescence": {"streak": 2}}}


def test_legacy_schedule_first_sleep_is_level_zero():
    rt = FakeRuntime(tick={"dry": False, "enabled": False}, loop_state=_ls(0))
    out = bbs.run_b7(run=rt, now=NOW)
    assert (out["sleep_seconds"], out["source"], out["level"]) == (300, "legacy", 0)
    assert out["wake_at"] == "2026-12-18T12:05:00"
    assert out["dry_sleep_env"] == "" and out["consecutive_blocked_sleeps"] == 1
    assert out["errors"] == []


def test_legacy_schedule_caps_at_the_last_level():
    for n, secs in ((1, 600), (2, 1200), (3, 1800), (9, 1800)):
        out = bbs.run_b7(run=FakeRuntime(tick={"dry": False, "enabled": True}, loop_state=_ls(n)), now=NOW)
        assert out["sleep_seconds"] == secs and out["level"] == min(n, 3)


def test_dry_tick_sets_the_sleep_and_the_env():
    rt = FakeRuntime(tick={"dry": True, "enabled": True, "streak": 3, "sleep_seconds": 960}, loop_state=_ls(5))
    out = bbs.run_b7(run=rt, now=NOW)
    assert (out["sleep_seconds"], out["source"], out["level"]) == (960, "dry_idle_tick", 3)
    assert out["dry_sleep_env"] == "DRY_SLEEP=1"
    assert out["wake_at"] == "2026-12-18T12:16:00"


def test_dry_tick_without_a_usable_sleep_falls_back_to_legacy():
    for tick in ({"dry": True, "enabled": True, "sleep_seconds": 0},
                 {"dry": True, "enabled": True, "sleep_seconds": "x"},
                 {"dry": True, "enabled": False, "sleep_seconds": 900}):
        out = bbs.run_b7(run=FakeRuntime(tick=tick, loop_state=_ls(1)), now=NOW)
        assert (out["sleep_seconds"], out["source"]) == (600, "legacy")


def test_tick_failure_is_reported_and_falls_back():
    for rt in (FakeRuntime(tick=None, loop_state=_ls(0)),
               FakeRuntime(tick={"dry": True}, tick_rc=2, loop_state=_ls(0))):
        out = bbs.run_b7(run=rt, now=NOW)
        assert out["source"] == "legacy" and out["sleep_seconds"] == 300
        assert any(e.startswith("dry-idle-tick") for e in out["errors"])


def test_writes_are_the_slot_the_bump_and_the_diary():
    rt = FakeRuntime(tick={"dry": False, "enabled": False}, loop_state=_ls(1))
    bbs.run_b7(run=rt, now=NOW)
    (cmd, stdin), = rt.called("wm-set.sh")
    assert "blocked_sleep_until" in cmd and json.loads(stdin) == "2026-12-18T12:10:00"
    (cmd, _), = rt.called("loop-state-bump-counters.py")
    assert "--all-blocked-sleep" in cmd and "--sleep-seconds 600" in cmd and "--advance-blocked-sleeps" in cmd
    (cmd, stdin), = rt.called("execution-diary.sh")
    row = json.loads(stdin)
    assert row["entry_type"] == "finding" and "600s" in row["content"] and "2026-12-18T12:10:00" in row["content"]


def test_never_writes_the_whole_loop_state():
    rt = FakeRuntime(tick={"dry": False, "enabled": False}, loop_state=_ls(1))
    bbs.run_b7(run=rt, now=NOW)
    assert not [c for c in rt.called("wm-set.sh") if "loop_state" in c[0]]


def test_unreadable_loop_state_counts_as_zero_and_is_reported():
    out = bbs.run_b7(run=FakeRuntime(tick={"dry": False}, loop_state=None, read_rc=1), now=NOW)
    assert out["sleep_seconds"] == 300 and out["consecutive_blocked_sleeps"] == 1
    assert any(e.startswith("loop_state") for e in out["errors"])


def test_missing_or_bad_counter_is_zero():
    for ls in ({}, {"signals": None}, {"signals": {"consecutive_blocked_sleeps": "two"}},
               {"signals": {"consecutive_blocked_sleeps": -3}}, None):
        out = bbs.run_b7(run=FakeRuntime(tick={"dry": False}, loop_state=ls), now=NOW)
        assert out["level"] == 0 and out["sleep_seconds"] == 300


def test_a_failed_write_does_not_stop_the_rest():
    rt = FakeRuntime(tick={"dry": False}, loop_state=_ls(0), fail=("wm-set.sh",))
    out = bbs.run_b7(run=rt, now=NOW)
    assert rt.called("loop-state-bump-counters.py") and rt.called("execution-diary.sh")
    assert any(e.startswith("blocked_sleep_until") for e in out["errors"])


def test_dry_run_writes_nothing_and_skips_the_tick():
    rt = FakeRuntime(tick={"dry": True, "enabled": True, "sleep_seconds": 960}, loop_state=_ls(2))
    out = bbs.run_b7(run=rt, now=NOW, dry_run=True)
    assert out["dry_run"] is True and out["sleep_seconds"] == 1200 and out["source"] == "legacy"
    assert [c[0] for c in rt.calls if "wm-read.sh" not in c[0]] == []


def test_schedule_is_the_documented_one():
    assert bbs.BACKOFF_SCHEDULE == [300, 600, 1200, 1800]


# --- loop-state-bump-counters.py --advance-blocked-sleeps ------------------

def _seed(tmp, signals):
    (tmp / "session").mkdir(parents=True)
    wm = {"slots": {"loop_state": {"goals_completed": 7, "signals": signals},
                    "active_context": {"session_id": "t"}}}
    p = tmp / "session" / "working-memory.yaml"
    p.write_text(yaml.safe_dump(wm, sort_keys=False), encoding="utf-8")
    return p


def _bump(tmp, *args):
    env = dict(os.environ, MIND_AGENT_DIR=str(tmp), MIND_AGENT="test-agent-isolated")
    r = subprocess.run([sys.executable, str(SCRIPTS / "loop-state-bump-counters.py"), *args],
                       env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def _signals(p):
    return yaml.safe_load(p.read_text(encoding="utf-8"))["slots"]["loop_state"]["signals"]


def test_advance_increments_and_stamps_the_marker():
    with tempfile.TemporaryDirectory() as d:
        p = _seed(Path(d), {"consecutive_blocked_sleeps": 2, "quiescence": {"streak": 2},
                            "last_all_blocked": {"at": "x", "sleep_registered": False, "sleep_seconds": None}})
        _bump(Path(d), "--all-blocked-sleep", "--sleep-seconds", "1200", "--advance-blocked-sleeps")
        s = _signals(p)
        assert s["consecutive_blocked_sleeps"] == 3
        assert s["last_all_blocked"]["sleep_registered"] is True and s["last_all_blocked"]["sleep_seconds"] == 1200
        assert s["quiescence"] == {"streak": 2}


def test_advance_increments_without_a_marker():
    with tempfile.TemporaryDirectory() as d:
        p = _seed(Path(d), {"quiescence": {"streak": 1}})
        _bump(Path(d), "--all-blocked-sleep", "--sleep-seconds", "300", "--advance-blocked-sleeps")
        s = _signals(p)
        assert s["consecutive_blocked_sleeps"] == 1 and "last_all_blocked" not in s


def test_without_advance_the_old_behavior_holds():
    with tempfile.TemporaryDirectory() as d:
        p = _seed(Path(d), {"consecutive_blocked_sleeps": 2})
        _bump(Path(d), "--all-blocked-sleep", "--sleep-seconds", "300")
        assert _signals(p) == {"consecutive_blocked_sleeps": 2}


def test_skill_b7_calls_the_script_and_no_longer_writes_loop_state():
    text = (REPO / ".claude" / "skills" / "aspirations-all-blocked" / "SKILL.md").read_text(encoding="utf-8")
    b7 = text[text.index("## Step B7: Exponential Backoff Sleep"):text.index("## Step B7.1")]
    assert "blocked-backoff-sleep.sh run" in b7
    assert "wm-set.sh loop_state" not in b7
