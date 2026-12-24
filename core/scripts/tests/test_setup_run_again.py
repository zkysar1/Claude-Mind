"""A setup that was cut off is finished by the next run, and a lost .initialized resets nothing.

init-world.sh, init-agent.sh and init-meta.sh each write .initialized last, so two kinds of
directory come back to them without it: one whose first run was cut off (a full disk, a crash),
and one that has lived and lost the marker (a restore that left dotfiles out, a clean-up). Until
2026-12-23 the first kept an empty or half-written seed for good, because a file that exists
counted as seeded, and the second had its queue, profile, curriculum and strategies written over
with the starter ones.

The full disk is a file-size limit with SIGXFSZ ignored: the write that crosses it stops part-way
with an error, as on a full disk, and needs no root.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPTS = Path(__file__).resolve().parents[1]
CONFIG = SCRIPTS.parent / "config"
STAMP = re.compile(rb"\d{4}-\d\d-\d\d(T[\d:.]+)?")
SETUPS = ("init-world.sh", "init-agent.sh", "init-meta.sh")


class Home:
    """One setup script, a place for it to write, and what it wrote there."""

    def __init__(self, base: Path, script: str):
        self.base, self.script, self.scripts, self.args = base, script, SCRIPTS, []
        for name in ("world", "meta"):
            (base / name).mkdir(parents=True)
        self.root = base / ("world" if script == "init-world.sh" else "meta")
        if script == "init-agent.sh":
            # It writes to agents/<name> beside its own core/, and no override moves that: give it a project of its
            # own. The scripts it calls that need the service are stand-ins.
            self.scripts, self.args = base / "project" / "core" / "scripts", ["alpha"]
            self.root = base / "project" / "agents" / "alpha"
            config = self.scripts.parent / "config"
            self.scripts.mkdir(parents=True)
            config.mkdir()
            for name in ("init-agent.sh", "_paths.sh", "_platform.sh", "body_manners.py"):
                shutil.copy(SCRIPTS / name, self.scripts / name)
            for name in ("profile.yaml", "developmental-stage.yaml", "curriculum.yaml",
                         "agent-aspirations-initial.jsonl", "agent-aspirations-onboard.jsonl"):
                shutil.copy(CONFIG / name, config / name)
            (self.scripts / "aspirations.py").write_text("", encoding="utf-8")
            for name in ("wm-init.sh", "session-persona-set.sh"):
                (self.scripts / name).write_text("", encoding="utf-8")
            # a second agent, so that the queue takes two writes
            (base / "world" / ".initialized").touch()
            (base / "world" / "program.md").write_text("why we are here\n", encoding="utf-8")

    def setup(self, limit_kb: int | None = None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in ("INIT_BACKFILL", "MIND_AGENT_DIR")}
        env.update(STORAGE_BACKEND="local", MIND_WORLD=str(self.base / "world"), MIND_META=str(self.base / "meta"),
                   PYTHONDONTWRITEBYTECODE="1", RT_NO_AUTOSPAWN="1", RT_DIR=str(self.base / "rt"))
        limit = "trap '' XFSZ; ulimit -f %d; " % limit_kb if limit_kb else ""
        return subprocess.run([BASH, "-c", limit + 'exec "$BASH" "$@"', "_", str(self.scripts / self.script), *self.args],
                              capture_output=True, text=True, env=env, timeout=120)

    def finish(self) -> dict:
        r = self.setup()
        assert r.returncode == 0 and (self.root / ".initialized").exists(), r.stdout + r.stderr
        return self.files()

    def files(self) -> dict:
        """Every file but the write history, whose names and lines carry the time."""
        return {p.relative_to(self.root).as_posix(): STAMP.sub(b"", p.read_bytes()) for p in self.root.rglob("*")
                if p.is_file() and ".history" not in p.parts and p.name != "changelog.jsonl"}


@pytest.mark.skipif(sys.platform == "win32", reason="Git Bash has no file-size limit")
@pytest.mark.parametrize("script", SETUPS)
def test_a_first_run_cut_off_by_a_full_disk_is_finished_by_the_next(tmp_path, script):
    clean = Home(tmp_path / "clean", script)
    whole = clean.finish()
    # just under the size of each file that a limit in KB can cut, so that each has its turn
    limits = sorted({(p.stat().st_size - 1) // 1024 for p in clean.root.rglob("*")
                     if p.is_file() and ".history" not in p.parts and p.stat().st_size > 1024})
    assert limits
    for limit_kb in limits:
        home = Home(tmp_path / str(limit_kb), script)
        r = home.setup(limit_kb)
        assert r.returncode != 0 and not (home.root / ".initialized").exists(), (limit_kb, r.stdout)
        again = home.finish()
        assert {f for f in whole.keys() | again.keys() if whole.get(f) != again.get(f)} == set(), limit_kb


@pytest.mark.parametrize("script, seed", [("init-world.sh", "aspirations.jsonl"), ("init-agent.sh", "aspirations.jsonl"),
                                          ("init-meta.sh", "cognitive-horizons.yaml"),
                                          ("init-meta.sh", "goal-selection-strategy.yaml")])
def test_a_seed_a_crash_left_empty_is_written_by_the_next_run(tmp_path, script, seed):
    home = Home(tmp_path, script)
    whole = home.finish()
    assert whole[seed]
    (home.root / ".initialized").unlink()
    (home.root / seed).write_bytes(b"")
    assert home.finish() == whole


@pytest.mark.parametrize("script", SETUPS)
def test_an_empty_file_of_a_finished_setup_is_left_alone(tmp_path, script):
    """An agent that has archived every plan has an empty queue. It must not get the starter one back."""
    home = Home(tmp_path, script)
    whole = home.finish()
    for name in [n for n, content in whole.items() if content]:
        (home.root / name).write_bytes(b"")
    r = home.setup()
    assert r.returncode == 0, r.stdout + r.stderr
    assert not any(home.files().values())


@pytest.mark.parametrize("script", SETUPS)
def test_a_lost_marker_resets_nothing(tmp_path, script):
    home = Home(tmp_path, script)
    for name in home.finish():
        if name != ".initialized":
            with open(home.root / name, "ab") as f:
                f.write(b"learned here\n")
    lived = home.files()
    (home.root / ".initialized").unlink()
    after = home.finish()
    assert {f for f in lived if after.get(f) != lived[f]} == set()


@pytest.mark.parametrize("script", ["init-world.sh", "init-agent.sh"])
def test_a_queue_whose_plans_are_all_archived_stays_empty_without_the_marker(tmp_path, script):
    home = Home(tmp_path, script)
    home.finish()
    (home.root / "aspirations-archive.jsonl").write_text('{"id": "asp-001", "status": "completed"}\n', encoding="utf-8")
    (home.root / "aspirations.jsonl").write_bytes(b"")
    lived = home.files()
    (home.root / ".initialized").unlink()
    assert home.finish() == lived
    # A queue that is gone altogether is seeded as before.
    (home.root / ".initialized").unlink()
    (home.root / "aspirations.jsonl").unlink()
    assert home.finish()["aspirations.jsonl"]


def test_the_world_and_the_strategies_share_one_rule_for_a_cut_off_seed():
    """Both scripts carry their own copy of seed_needed: the two must not drift apart."""
    rule = [re.search(r'^SEEDING=""\ntrap .*?^}\n', (SCRIPTS / name).read_text(encoding="utf-8"), re.S | re.M)
            for name in ("init-world.sh", "init-meta.sh")]
    assert rule[0] and rule[1] and rule[0].group(0) == rule[1].group(0)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
