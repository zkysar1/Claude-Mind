"""test_conftest_body_identity_scrub.py: the per-test scrub of the forked-Body identity names.

MIND_SID, BODY_WM_PATH, BODY_ROLE and MIND_CHECKPOINT_PATH are a worker Body's
live session identity (g-115-11509). This tree's conftest pops them once at
import and, since 2026-12-16, again before every test (_scrub_body_identity_env),
as mind_api/tests/conftest.py already did. A pop at import cannot stop a test that
sets one of them with a raw os.environ write from handing it to every later test
in the process. Measured 2026-12-16: test_tree_lock.py's TestCliContract set
MIND_SID that way and never put it back, so every core test collected after it
ran with a fake session id, while the mind_api copy's docstring said this
conftest carried the same scrub.

Shape, mirrored from test_conftest_rt_env_restore.py: the first test leaks the
names with RAW os.environ writes (monkeypatch would undo itself and prove
nothing); the second asserts none of them is set. Red against the conftest before
the scrub was added (measured 2026-12-16).

The twin in mind_api/tests is deliberately parallel: the two test packages load
independently and each conftest carries its own copy of the scrub.
"""
from __future__ import annotations

import os

import pytest

_NAMES = ("MIND_SID", "BODY_WM_PATH", "BODY_ROLE", "MIND_CHECKPOINT_PATH")
_SENTINEL = "/nonexistent/body-identity-leaked-by-a-prior-test"

# Filled by the leak test, read by the scrub test. Without it the scrub test
# passes VACUOUSLY if the two ever run out of order.
_LEAKED: dict = {}


@pytest.fixture(scope="module", autouse=True)
def _remove_what_the_leak_test_wrote():
    """If the scrub under test is ever removed, this file's own leak must not
    reach the rest of the suite: that is the incident the file pins."""
    yield
    for name in _LEAKED:
        os.environ.pop(name, None)


def test_leak_forward_the_way_a_careless_test_would() -> None:
    """Positive control: a raw os.environ write persists in-process."""
    for name in _NAMES:
        os.environ[name] = f"{_SENTINEL}/{name}"
        _LEAKED[name] = os.environ[name]
    assert {name: os.environ.get(name) for name in _NAMES} == _LEAKED


def test_a_prior_tests_identity_does_not_reach_the_next_test() -> None:
    """The conftest scrub ran before this test: none of the names is set."""
    assert _LEAKED, (
        "precondition: test_leak_forward_the_way_a_careless_test_would must run "
        "before this test, or the check below proves nothing")
    held = {name: os.environ[name] for name in _NAMES if name in os.environ}
    assert not held, (
        "conftest _scrub_body_identity_env did not remove the forked-Body identity "
        f"names a prior test left behind: {held!r}")
