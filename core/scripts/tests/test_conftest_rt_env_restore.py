"""test_conftest_rt_env_restore.py: the per-test restore of the daemon-routing env names.

RT_DIR, RT_PORT_FILE and RUNTIME_DIR tell a daemon client which daemon to talk
to, and RUNTIME_DIR also says where a test's own daemon lives. Measured
2026-12-16: a fixture that pinned RT_DIR and never put it back (an __enter__
that raised before its restore was armed, and a monkeypatch undo that ran after
the fixture's own restore) left every later test in the process routed at a
deleted runtime dir. This tree's conftest now restores the three names before
every test (_BOOTSTRAP_RT_ENV in _restore_env_per_test), as it already restored
MIND_WORLD and its neighbours.

Shape, mirrored from test_conftest_mind_api_env_scrub.py: the first test leaks
the names with RAW os.environ writes (monkeypatch would undo itself and prove
nothing) and records what they held first; the second asserts each name holds
exactly that again. The recorded value is what the conftest set at the first
test's setup, so the comparison target is the conftest's own snapshot, not a
value this file made up (guard-2336). Red against the conftest before the
restore was added (measured 2026-12-16).

The twin in mind_api/tests is deliberately parallel: the two test packages load
independently and each conftest carries its own copy of the restore.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

_NAMES = ("RT_DIR", "RT_PORT_FILE", "RUNTIME_DIR")
_SENTINEL = "/nonexistent/rt-env-leaked-by-a-prior-test"

# Filled by the leak test, read by the containment test. Without it the
# containment test passes VACUOUSLY if the two ever run out of order.
_BEFORE: dict = {}


@pytest.fixture(scope="module", autouse=True)
def _put_back_what_the_leak_test_wrote():
    """If the restore under test is ever removed, this file's own leak must not
    reach the rest of the suite: that is the incident the file pins."""
    yield
    for name, value in _BEFORE.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def test_leak_forward_the_way_a_broken_fixture_would() -> None:
    """Positive control: a raw os.environ write persists in-process."""
    _BEFORE.update({name: os.environ.get(name) for name in _NAMES})
    for name in _NAMES:
        os.environ[name] = f"{_SENTINEL}/{name}"
    assert {name: os.environ.get(name) for name in _NAMES} == {
        name: f"{_SENTINEL}/{name}" for name in _NAMES}


def test_a_prior_tests_leak_does_not_reach_the_next_test() -> None:
    """Each name holds again what it held before the leak above."""
    assert _BEFORE, (
        "precondition: test_leak_forward_the_way_a_broken_fixture_would must run "
        "before this test, or the comparison below proves nothing")
    after = {name: os.environ.get(name) for name in _NAMES}
    assert after == _BEFORE, (
        "conftest _restore_env_per_test did not put the daemon-routing names "
        f"back after a prior test leaked them: before={_BEFORE!r} now={after!r}")


def test_no_port_file_is_inherited_from_the_launching_shell() -> None:
    value = os.environ.get("RT_PORT_FILE")      # bound first: a failure must not print the env (guard-7475)
    assert value is None


def test_a_suite_launched_with_a_port_file_exported_drops_it(tmp_path) -> None:
    """The test above, in a child run whose shell exports the name (guard-2334: a restore
    fixture hands an inherited value back, so the conftest must drop it first)."""
    port_file = tmp_path / "daemon.port"
    port_file.write_text("1", encoding="utf-8")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider",
         f"{__file__}::test_no_port_file_is_inherited_from_the_launching_shell"],
        env={**os.environ, "RT_PORT_FILE": str(port_file)},
        capture_output=True, text=True, timeout=300)
    assert run.returncode == 0, run.stdout[-1500:]      # 5 when nothing was selected
