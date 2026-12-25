"""Once .mind-data/ exists, it decides where world and meta are, for every agent, and what an agent's
local-paths.conf names is not looked at. A further agent with folders in it took the memory of the others out of
their sight, and validate-paths.sh told them to remove it. Now the setup of such an agent stops before it creates
anything, and at each session start validate-paths.sh names the folders that nobody uses."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]


@pytest.fixture
def home(tmp_path):
    """A project with the real path scripts. The three that create the folders only say that they ran."""
    root = tmp_path / "mind"
    (root / "core" / "scripts").mkdir(parents=True)
    for name in ("_paths.sh", "_platform.sh", "validate-paths.sh", "init-mind.sh", "session-state-get.sh"):
        if (SCRIPTS / name).exists():
            shutil.copy(SCRIPTS / name, root / "core" / "scripts" / name)
    for name in ("init-world.sh", "init-agent.sh", "init-meta.sh"):
        (root / "core" / "scripts" / name).write_text(f"echo ran {name}\n", encoding="utf-8")
    return root


def agent(home, name, world, meta, state=None, mkdir=True):
    """An agent whose conf names these two folders, relative to the project or absolute, created as the interview does."""
    folder = home / "agents" / name
    (folder / "session").mkdir(parents=True)
    (folder / "local-paths.conf").write_text(f"WORLD_PATH={(home / world).as_posix()}\nMETA_PATH={(home / meta).as_posix()}\n", encoding="utf-8")
    if state:
        (folder / "session" / "agent-state").write_text(state + "\n", encoding="utf-8")
    for path in (world, meta) if mkdir else ():
        (home / path).mkdir(parents=True, exist_ok=True)


def memory(home, *folders):
    for folder in folders:
        (home / folder).mkdir(parents=True, exist_ok=True)
        (home / folder / "a-lesson.md").write_text("learned\n", encoding="utf-8")


def run(home, script, *args, who, **env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "WORLD_", "META_"))}
    return subprocess.run([BASH, str(home / "core" / "scripts" / script), *args], capture_output=True, text=True,
                          timeout=60, cwd=str(home), env={**clean, "MIND_AGENT": who, **env})


@pytest.mark.parametrize("mkdir", [True, False], ids=["created by the interview", "only named"])
def test_a_further_agent_cannot_take_the_others_memory_out_of_sight(home, mkdir):
    for name in ("ann", "amy"):
        agent(home, name, "world", "meta", state="IDLE")
    memory(home, "world", "meta")
    agent(home, "ben", ".mind-data/world", ".mind-data/meta", mkdir=mkdir)
    proc = run(home, "init-mind.sh", "ben", who="ben")
    assert proc.returncode == 1 and "ran init-" not in proc.stdout, proc.stdout + proc.stderr
    assert proc.stderr.count("NOT IN USE") == 2, proc.stderr  # each folder once
    assert f"NOT IN USE: {(home / 'world').as_posix()}, the WORLD_PATH of agent 'amy'" in proc.stderr, proc.stderr
    assert f"NOT IN USE: {(home / 'meta').as_posix()}, the META_PATH of agent 'amy'" in proc.stderr, proc.stderr
    assert (home / ".mind-data").exists() == mkdir


@pytest.mark.parametrize("first, further", [
    (("world", "meta"), ("world", "meta")),
    ((".mind-data/world", ".mind-data/meta"), (".mind-data/world", ".mind-data/meta")),
    (("../shared/world", "../shared/meta"), ("../shared/world", "../shared/meta")),
    (("world", "meta"), ("../other/world", "../other/meta")),  # each has its own, and each finds it
    (None, (".mind-data/world", ".mind-data/meta")), (None, ("world", "meta")), (None, ("world", "../shared/meta"))])
def test_control_an_agent_whose_folders_are_used_is_set_up(home, first, further):
    if first:
        agent(home, "ann", *first, state="IDLE")
        memory(home, *first)
    agent(home, "ben", *further)
    proc = run(home, "init-mind.sh", "ben", who="ben")
    assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr
    seen = run(home, "validate-paths.sh", who="ben")
    assert "NOT IN USE" not in proc.stderr + seen.stderr and "STRAY" not in seen.stderr, seen.stderr


@pytest.mark.parametrize("world, meta, line", [
    ("../shared/world", ".mind-data/meta", "WORLD_PATH"), (".mind-data/world", "../shared/meta", "META_PATH")])
def test_a_shared_folder_beside_mind_data_has_to_be_named_there_too(home, world, meta, line):
    agent(home, "ann", world, meta)
    proc = run(home, "init-mind.sh", "ann", who="ann")
    shared = home / (world if line == "WORLD_PATH" else meta)
    assert proc.returncode == 1 and f"NOT IN USE: {shared.as_posix()}, the {line} of agent 'ann'" in proc.stderr, proc.stderr
    (home / ".mind-data" / ".env.local").write_text(f"{line}={shared.as_posix()}\n", encoding="utf-8")
    proc = run(home, "init-mind.sh", "ann", who="ann")
    assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr


def test_a_mind_that_runs_is_told_and_not_stopped(home):
    agent(home, "ann", "world", "meta", state="RUNNING")
    agent(home, "ben", ".mind-data/world", ".mind-data/meta", state="RUNNING")
    memory(home, "world", "meta", ".mind-data/world")
    proc = run(home, "init-mind.sh", "ann", who="ann")
    assert proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr
    for who in ("ann", "ben"):
        proc = run(home, "validate-paths.sh", who=who)
        assert proc.returncode == 0 and "NOT IN USE: " + (home / "world").as_posix() in proc.stderr, proc.stderr
        assert "PATH VALIDATOR: ok" not in proc.stderr, proc.stderr
        assert "Nothing in there is lost" in proc.stderr and "STRAY" not in proc.stderr and "Migrate" not in proc.stderr, proc.stderr


def test_an_empty_folder_and_one_that_is_gone_are_not_reported(home):
    agent(home, "ann", "world", "meta", state="IDLE")
    agent(home, "cid", "../gone/world", "../gone/meta", state="IDLE", mkdir=False)
    agent(home, "ben", ".mind-data/world", ".mind-data/meta", state="IDLE")
    proc = run(home, "validate-paths.sh", who="ben")
    assert "PATH VALIDATOR: ok" in proc.stderr, proc.stderr


def test_control_a_folder_that_no_agent_names_is_still_a_stray(home):
    agent(home, "ann", "../shared/world", "../shared/meta", state="IDLE")
    memory(home, "world")
    proc = run(home, "validate-paths.sh", who="ann")
    assert "STRAY world/ AT REPO ROOT" in proc.stderr and "1 warning(s)" in proc.stderr, proc.stderr


@pytest.mark.parametrize("under, told_in", [("", "conf"), (".mind-data/", "conf"), ("", ".env.local")])
def test_a_folder_in_use_is_recognised_when_the_home_is_reached_by_way_of_a_link(home, tmp_path, under, told_in):
    try:
        (tmp_path / "link").symlink_to(home, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"no links here: {exc}")
    agent(home, "ann", under + "world", under + "meta", state="IDLE")
    memory(home, under + "world", under + "meta")
    named = (tmp_path / "link").as_posix() + "/" + under
    conf = home / "agents" / "ann" / "local-paths.conf"
    if told_in == ".env.local":
        conf.write_text("", encoding="utf-8")
        (home / ".mind-data").mkdir()
        conf = home / ".mind-data" / ".env.local"
    conf.write_text(f"WORLD_PATH={named}world\nMETA_PATH={named}meta\n", encoding="utf-8")
    proc = run(home, "validate-paths.sh", who="ann")
    assert "PATH VALIDATOR: ok" in proc.stderr and "WARN" not in proc.stderr, proc.stderr


def test_folders_that_the_caller_names_are_the_callers_business(home, tmp_path):
    agent(home, "ann", "world", "meta", state="IDLE")
    memory(home, "world", "meta")
    agent(home, "ben", ".mind-data/world", ".mind-data/meta")
    proc = run(home, "init-mind.sh", "ben", who="ben", MIND_WORLD=str(tmp_path / "w"), MIND_META=str(tmp_path / "m"))
    assert proc.returncode == 0 and proc.stdout.count("ran init-") == 3, proc.stdout + proc.stderr
