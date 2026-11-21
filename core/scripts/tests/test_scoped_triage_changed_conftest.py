"""A red whose fixture comes from a CHANGED conftest.py reaches the change ().

reference_evidence() asked each reached node whether it NAMES a changed file. A
fixture never names the conftest.py it is defined in, so a changed conftest in the
red's chain was named by nothing and the triage block printed FAST TIER: QUALIFIES.

Pins: the fixture-from-changed-conftest case reaches; a changed conftest OUTSIDE
the red's chain still qualifies (None); the imported-helper control still reaches.
"""

from __future__ import annotations

import importlib.util
import textwrap
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
TESTS = "core/scripts/tests"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ST = _load("scoped_triage_conftest_under_test", "_scoped_triage.py")
RSS = _load("run_scoped_suite_conftest_under_test", "run-scoped-suite.py")


def _project(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return root


def _reach(root, nodeid, *changed):
    spelled = ST.spellings(changed, RSS._variants)
    return ST.reference_evidence(root, nodeid, spelled, ST.ReachCache())


_FIXTURE_CONFTEST = """
    import pytest

    @pytest.fixture
    def data():
        return {"a": 2, "b": 3}
"""

_TEST_USING_DATA = """
    def test_red(data):
        assert data["a"] == 2
        assert data["b"] == 3
"""


def test_changed_conftest_in_the_chain_reaches_the_change(tmp_path):
    root = _project(tmp_path, {
        f"{TESTS}/conftest.py": _FIXTURE_CONFTEST,
        f"{TESTS}/test_red.py": _TEST_USING_DATA,
    })
    why = _reach(root, f"{TESTS}/test_red.py::test_red", f"{TESTS}/conftest.py")
    assert why and "reaches the change" in why and "conftest.py" in why


def test_changed_conftest_outside_the_chain_still_qualifies(tmp_path):
    root = _project(tmp_path, {
        f"{TESTS}/conftest.py": _FIXTURE_CONFTEST,
        f"{TESTS}/test_red.py": _TEST_USING_DATA,
        "core/other/conftest.py": _FIXTURE_CONFTEST,
    })
    assert _reach(root, f"{TESTS}/test_red.py::test_red", "core/other/conftest.py") is None


def test_unchanged_conftest_does_not_reach(tmp_path):
    # Control: the conftest is in the chain but not in the change set.
    root = _project(tmp_path, {
        f"{TESTS}/conftest.py": _FIXTURE_CONFTEST,
        f"{TESTS}/test_red.py": _TEST_USING_DATA,
        "core/scripts/widget_tool.py": "X = 1\n",
    })
    assert _reach(root, f"{TESTS}/test_red.py::test_red", "core/scripts/widget_tool.py") is None


def test_imported_helper_control_still_reaches(tmp_path):
    root = _project(tmp_path, {
        f"{TESTS}/test_red.py": """
            import widget_tool

            def test_red():
                assert widget_tool.X == 2
        """,
        "core/scripts/widget_tool.py": "X = 1\n",
    })
    why = _reach(root, f"{TESTS}/test_red.py::test_red", "core/scripts/widget_tool.py")
    assert why and "widget_tool" in why
