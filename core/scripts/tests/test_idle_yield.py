"""Tests for idle-yield.py: runners are injected, no commit, WM write or diary append runs."""
import importlib.util
import json
import subprocess
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "idle-yield.py"
spec = importlib.util.spec_from_file_location("idle_yield", SCRIPT)
iy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iy)

NOW = datetime(2026, 12, 19, 18, 10, 0)


class Runner:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if script in self.fail:
            raise OSError("boom")
        return subprocess.CompletedProcess([], 0, "ok\n", "")


def test_dry_path_commits_stamps_logs_in_order():
    r = Runner()
    out = iy.yield_idle(1800, "dry", "dry-idle", True, "/repo", run=r, now=NOW)
    assert [c[0] for c in r.calls] == ["iteration-commit.sh", "wm-set.sh", "execution-diary.sh"]
    commit = r.calls[0][1]
    assert commit[commit.index("--goal-id") + 1] == "dry-idle"
    assert commit[commit.index("--outcome") + 1] == "deep"
    assert r.calls[1][2] == '"2026-12-19T18:40:00"' and out["wake_at"] == "2026-12-19T18:40:00"
    row = json.loads(r.calls[2][2])
    assert row["entry_type"] == "finding" and "1800s (dry)" in row["content"]
    assert out["sleep_cmd"] == "DRY_SLEEP=1 bash core/scripts/interruptible-sleep.sh 1800"


def test_all_blocked_paths_skip_stamp_and_pick_prefix():
    r = Runner()
    out = iy.yield_idle(600, "quiescence", "all-blocked", False, "/repo", run=r, now=NOW)
    assert "wm-set.sh" not in [c[0] for c in r.calls] and "wake_at" not in out
    assert out["sleep_cmd"].startswith("QUIESCENCE_SLEEP=1 bash core/scripts/interruptible-sleep.sh 600")
    assert iy.yield_idle(300, "backoff", "all-blocked", False, "/r", run=Runner(),
                         now=NOW)["sleep_cmd"] == "bash core/scripts/interruptible-sleep.sh 300"


def test_failed_commit_never_blocks_the_sleep():
    r = Runner(fail={"iteration-commit.sh"})
    out = iy.yield_idle(300, "backoff", "all-blocked", False, "/r", run=r, now=NOW)
    assert out["commit"]["rc"] is None and "boom" in out["commit"]["error"]
    assert out["diary"]["rc"] == 0 and "sleep_cmd" in out


def test_bad_args():
    assert iy.main(["--seconds", "0", "--mode", "dry"]) == 2
    assert iy.main(["--seconds", "60", "--mode", "nap"]) == 2
