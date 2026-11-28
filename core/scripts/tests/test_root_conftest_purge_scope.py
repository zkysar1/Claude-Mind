"""The repo-root conftest.py sets up its phantom-shard purge only for the Mind's own tests ().

The purge retires team-state rows, which is a write to shared state. A test tree placed
under the repo with no ini of its own (a product-repo copy in an agent's temp dir) takes
this repo as rootdir, so the root conftest loads for it (g-115-16282; rb-100717 covers the
ini inheritance). These tests copy the real conftest.py and pytest.ini into a throwaway
tree and run pytest there with --setup-plan, which lists the fixtures a run would set up
and executes none of them, so no store is touched.
"""
from __future__ import annotations

import configparser
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
PURGE = "_purge_phantom_team_state_shards"

# The seed plants pytest.ini but no repo-root conftest.py (seed-manifest.yaml lists the one and
# not the other), so a planted tree has no purge scope to test and every test here would read
# FileNotFoundError there. The reason names the gap, so the skip is counted and readable.
# Delete this guard once the seed ships the conftest; if the seed declares it dev-only instead, keep
# the guard and point the reason at that declaration ().
pytestmark = pytest.mark.skipif(
    not (REPO / "conftest.py").is_file(),
    reason="this tree ships no repo-root conftest.py (the seed manifest does not list it), "
    "so there is no purge scope to test (g-115-16484)",
)

OWN_FUNCTION = """def test_own_function():
    pass
"""
OWN_UNITTEST = """import unittest


class OwnCase(unittest.TestCase):
    def test_own_case(self):
        pass
"""
OWN_API = """def test_own_api():
    pass
"""
FOREIGN = """import pytest


@pytest.fixture
def foreign_marker():
    return 1


def test_foreign(foreign_marker):
    pass
"""
LAYOUT = {
    "core/scripts/tests/test_own_function.py": OWN_FUNCTION,
    "core/scripts/tests/test_own_unittest.py": OWN_UNITTEST,
    "mind_api/tests/test_own_api.py": OWN_API,
    "agents/agent-a/temp/probe/test_foreign.py": FOREIGN,
}


@pytest.fixture(scope="module")
def mind_copy(tmp_path_factory):
    root = tmp_path_factory.mktemp("mind_copy")
    shutil.copyfile(REPO / "conftest.py", root / "conftest.py")
    shutil.copyfile(REPO / "pytest.ini", root / "pytest.ini")
    for rel, body in LAYOUT.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


def _setup_plan(root, *paths):
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"}
    env["STORAGE_BACKEND"] = "local"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--setup-plan", "-p", "no:cacheprovider", *paths],
        cwd=root, env=env, capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def test_foreign_only_session_never_sets_up_the_purge(mind_copy):
    out = _setup_plan(mind_copy, "agents/agent-a/temp/probe")
    assert "SETUP    F foreign_marker" in out, out  # the foreign test was collected and planned
    assert PURGE not in out, out


@pytest.mark.parametrize("rel", [r for r in LAYOUT if not r.startswith("agents/")])
def test_each_kind_of_mind_test_sets_up_the_purge(mind_copy, rel):
    out = _setup_plan(mind_copy, rel)
    assert f"SETUP    S {PURGE}" in out, out


def test_mixed_session_sets_up_the_purge_once_and_not_for_the_foreign_test(mind_copy):
    out = _setup_plan(mind_copy, *LAYOUT)
    assert out.count(f"SETUP    S {PURGE}") == 1, out
    assert out.count(f"TEARDOWN S {PURGE}") == 1, out
    foreign = [line for line in out.splitlines() if "test_foreign.py::test_foreign" in line]
    assert foreign and PURGE not in foreign[0], out


def test_every_declared_testpath_counts_as_mind_code():
    spec = importlib.util.spec_from_file_location("root_conftest_under_test", REPO / "conftest.py")
    root_conftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(root_conftest)
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(REPO / "pytest.ini", encoding="utf-8")
    testpaths = ini["pytest"]["testpaths"].split()
    assert testpaths, "pytest.ini declares no testpaths; this check would prove nothing"
    uncovered = [rel for rel in testpaths if not root_conftest._is_mind_test(REPO / rel / "test_x.py")]
    assert not uncovered, f"add these testpaths to _MIND_TEST_ROOTS in conftest.py: {uncovered}"
