"""DaemonFixture leaves nothing of itself to later tests, also when its daemon fails to start.

__exit__ never runs when __enter__ raises, so the fixture must undo its own
pins before it re-raises. Measured 2026-12-16: a daemon start that raised (a
pytest.skip included) left RT_DIR on the fixture's deleted runtime dir for
every later test in the process.
"""
from __future__ import annotations

import os
import sys

import pytest

import _daemon_fixture
from _daemon_fixture import DaemonFixture

# The names DaemonFixture.__enter__ writes before it starts the daemon.
PINNED = ("RT_DIR", "MIND_AGENT", "STORAGE_BACKEND", "MIND_WORLD", "MIND_META")


@pytest.mark.parametrize("prior", ["set", "unset"])
@pytest.mark.parametrize("exc_type", [RuntimeError, pytest.skip.Exception],
                         ids=["error", "skip"])
def test_env_rolled_back_when_daemon_start_raises(tmp_path, monkeypatch, prior, exc_type):
    world = tmp_path / "world"
    world.mkdir()
    before = {k: (f"before-{k}" if prior == "set" else None) for k in PINNED}
    for k, v in before.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)

    seen = {}

    def start_that_raises(project_root):
        seen.update({k: os.environ.get(k) for k in PINNED})
        seen["runtime_dir"] = str(project_root / "mind_api" / "state")
        raise exc_type("daemon did not start")

    monkeypatch.setattr(_daemon_fixture, "_start_daemon", start_that_raises)

    with pytest.raises(exc_type):
        with DaemonFixture(world, agent="fixture-agent"):
            pytest.fail("the body ran although the daemon never started")

    # Control: the fixture HAD pinned the env when the start failed, so the last
    # assertion measures a rollback, not a fixture that never pinned anything.
    assert seen["RT_DIR"] == seen["runtime_dir"]
    assert seen["MIND_WORLD"] == str(world)
    assert seen["MIND_AGENT"] == "fixture-agent"
    assert {k: os.environ.get(k) for k in PINNED} == before


def test_an_inherited_port_file_does_not_route_out_of_the_fixture(tmp_path, monkeypatch):
    """RT_PORT_FILE beats RT_DIR in every daemon client, so the fixture must hide it."""
    import _rt

    foreign = tmp_path / "foreign.port"
    foreign.write_text("1", encoding="utf-8")
    monkeypatch.setenv("RT_PORT_FILE", str(foreign))
    assert _rt._port() == "1"          # control: outside the fixture it does win
    world = tmp_path / "world"
    world.mkdir()
    with DaemonFixture(world) as df:
        assert _rt._port() == str(df.port)
    assert os.environ["RT_PORT_FILE"] == str(foreign)     # and it is put back


def test_nothing_loaded_from_the_projects_own_files_is_left(tmp_path, monkeypatch):
    """A project that holds a copy of core/ handed that copy, deleted by then, to every later test of the process."""
    world = tmp_path / "world"
    world.mkdir()
    before = list(sys.path)
    monkeypatch.setattr(sys, "path", list(before))
    with DaemonFixture(world) as df:
        scripts = df.project_root / "core" / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "only_in_this_project.py").write_text("HERE = __file__\n", encoding="utf-8")
        sys.path.insert(0, str(scripts))     # as the daemon's endpoints do before they import from there
        import only_in_this_project
        assert only_in_this_project.HERE == str(scripts / "only_in_this_project.py")
    assert sys.path == before
    assert "only_in_this_project" not in sys.modules
