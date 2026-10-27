"""test_hermetic_env.py —  regression tests for _hermetic_env.

The env-scrub and env-overlay tests write down what a child process inherited.
These pin the two properties that keep that safe: the child environment is built
from an allow-list (a credential is excluded because it is not listed, whatever
it is called), and a scratch directory is gone when its block exits, assert
failures included.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _hermetic_env import SAFE_NAMES, hermetic_env, scratch_dir  # noqa: E402

# Shapes that mark a credential-bearing name; applied to the allow-list itself.
_CREDENTIAL_SHAPE = re.compile(r"KEY|TOKEN|SECRET|PASS|CRED|AUTH|SESSION|COOKIE")


def test_credential_names_never_reach_the_child(monkeypatch):
    """Excluded because unlisted, not because the name matches a pattern: the
    second name is one no deny-list of key/token/secret would catch."""
    monkeypatch.setenv("ACME_API_KEY", "needle-one")
    monkeypatch.setenv("WIDGET_SERVICE_LOGIN_BLOB", "needle-two")
    env = hermetic_env()
    assert "ACME_API_KEY" not in env
    assert "WIDGET_SERVICE_LOGIN_BLOB" not in env
    assert not {"needle-one", "needle-two"} & set(env.values())
    assert env.get("PATH") == os.environ["PATH"], "positive control: a listed name passes"


def test_test_markers_and_pins_are_not_inherited(monkeypatch):
    """pytest sets PYTEST_CURRENT_TEST in this very process while a test runs,
    and a runner may pin STORAGE_BACKEND: neither may ride into a child env."""
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("MOTO_CALL_RESET_API", "false")
    assert "PYTEST_CURRENT_TEST" in os.environ, "positive control: the marker is set here"
    env = hermetic_env()
    assert not {"PYTEST_CURRENT_TEST", "STORAGE_BACKEND", "MOTO_CALL_RESET_API"} & set(env)


def test_the_allow_list_holds_no_credential_shaped_name():
    """Guards the list against the easy way to turn a failing test green: adding
    a credential's name to it."""
    shaped = sorted(n for n in SAFE_NAMES if _CREDENTIAL_SHAPE.search(n))
    assert not shaped, f"credential-shaped names in SAFE_NAMES: {shaped}"


def test_scratch_dir_is_removed_on_exit_and_on_failure():
    with scratch_dir("hermetic-env-test-") as d:
        (d / "f.txt").write_text("x", encoding="utf-8")
        assert d.is_dir() and d.name.startswith("hermetic-env-test-")
    assert not d.exists()
    with pytest.raises(RuntimeError):
        with scratch_dir("hermetic-env-test-") as failed:
            raise RuntimeError("boom")
    assert not failed.exists(), "a failing block must not leave its directory behind"
