"""Tests for core/scripts/_scoped_triage.py and run-scoped-suite --triage ().

The fast tier used to accept only a PASS, so one standing red in a commonly
selected file denied it to every later change (rb-11248). --triage labels each
red pre-existing / owned / outside the change, and the tier accepts a FAIL only
when every red carries all three. What matters most here is that a label the
triage cannot establish FAILS CLOSED: a red it cannot clear must never read as
cleared. Whether a label it DID establish is right is a separate question; the
reach check's blind spots are listed in _scoped_triage.py.

Both modules load by file location: run-scoped-suite.py is hyphenated, and
loading _scoped_triage.py the same way pins the copy beside this test.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
CHANGED = "core/scripts/widget-tool.sh"
TESTS = "core/scripts/tests"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ST = _load("scoped_triage_under_test", "_scoped_triage.py")
RSS = _load("run_scoped_suite_for_triage", "run-scoped-suite.py")


def _project(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return root


def _reach(root, nodeid, *changed):
    spelled = ST.spellings(changed or (CHANGED,), RSS._variants)
    return ST.reference_evidence(root, nodeid, spelled, ST.ReachCache())


# ── the red list must reconcile with the run's own JUnit report ─────────────

def _junit(path, *cases):
    body = "".join(
        f'<testcase classname="{c}" name="{n}">'
        + (f'<{k} message="{m}">{t}</{k}>' if k else "") + "</testcase>"
        for c, n, k, m, t in cases)
    path.write_text('<?xml version="1.0" encoding="utf-8"?><testsuites>'
                    f'<testsuite name="pytest">{body}</testsuite></testsuites>',
                    encoding="utf-8")
    return path


_LOG = ("..F.FE\n"
        "FAILED core\\scripts\\tests\\test_w.py::TestK::test_m - AssertionError: x\n"
        "FAILED core\\scripts\\tests\\test_w.py::test_p[2] - assert 2 == 1\n"
        "ERROR core\\scripts\\tests\\test_w.py::test_err - RuntimeError: boom\n")
_CASES = [("core.scripts.tests.test_w.TestK", "test_m", "failure", "x", ""),
          ("core.scripts.tests.test_w", "test_p[1]", None, "", ""),
          ("core.scripts.tests.test_w", "test_p[2]", "failure", "assert 2 == 1", ""),
          ("core.scripts.tests.test_w", "test_err", "error", "boom", "")]


def test_reds_are_the_named_node_ids_when_the_report_agrees(tmp_path):
    reds, problem = ST.parse_reds(_LOG, _junit(tmp_path / "r.xml", *_CASES))
    assert problem is None
    assert reds == ["core/scripts/tests/test_w.py::TestK::test_m",
                    "core/scripts/tests/test_w.py::test_p[2]",
                    "core/scripts/tests/test_w.py::test_err"]


def test_a_failing_case_the_log_does_not_name_refuses_the_list(tmp_path):
    extra = ("core.scripts.tests.test_w", "test_hidden", "failure", "y", "")
    reds, problem = ST.parse_reds(_LOG, _junit(tmp_path / "r.xml", *_CASES, extra))
    assert reds == [] and "cannot be listed" in problem
    named_but_green = _CASES[:2] + [("core.scripts.tests.test_w", "test_p[2]", None, "", ""),
                                    _CASES[3]]
    reds, problem = ST.parse_reds(_LOG, _junit(tmp_path / "g.xml", *named_but_green))
    assert reds == [] and "cannot be listed" in problem


def test_a_collection_error_has_no_test_to_label(tmp_path):
    log = "ERROR core/scripts/tests/test_broken.py - ImportError: no module\n"
    reds, problem = ST.parse_reds(log, _junit(tmp_path / "r.xml"))
    assert reds == [] and "outside any test" in problem


def test_no_report_and_too_many_reds_both_refuse(tmp_path, monkeypatch):
    assert "no readable JUnit report" in ST.parse_reds(_LOG, tmp_path / "absent.xml")[1]
    monkeypatch.setattr(ST, "MAX_REDS", 2)
    assert "more than the 2" in ST.parse_reds(_LOG, _junit(tmp_path / "r.xml", *_CASES))[1]


def test_the_real_double_quiet_log_still_lists_the_reds(tmp_path):
    """Measured shape (2026-10-23): pytest.ini's `addopts = -q` plus the
    runner's -q print NO closing "N failed" line, so the report is the count.
    This pins both halves with a real pytest run, not a hand-written log."""
    root = _project(tmp_path, {
        "pytest.ini": "[pytest]\naddopts = -q\n",
        f"{TESTS}/test_w.py": '''
            import pytest

            class TestK:
                def test_m(self):
                    assert 1 == 2

            @pytest.mark.parametrize("v", [1, 2])
            def test_p(v):
                assert v == 1

            @pytest.fixture
            def boom():
                raise RuntimeError("boom")

            def test_err(boom):
                pass
        '''})
    xml = tmp_path / "run.xml"
    log = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rfEs", "-p", "no:cacheprovider",
                          f"--junitxml={xml}", f"{TESTS}/test_w.py"],
                         cwd=root, capture_output=True, text=True).stdout
    assert " failed" not in log.splitlines()[-1], "a closing count line came back"
    reds, problem = ST.parse_reds(log, xml)
    assert problem is None, problem
    assert sorted(reds) == sorted([f"{TESTS}/test_w.py::TestK::test_m",
                                   f"{TESTS}/test_w.py::test_p[2]",
                                   f"{TESTS}/test_w.py::test_err"])


# ── (iii) does the red test reach the change? ───────────────────────────────

def test_a_constant_naming_the_changed_script_is_reached_and_prose_is_not(tmp_path):
    root = _project(tmp_path, {f"{TESTS}/test_w.py": '''
        """Module prose: widget-tool.sh is named here and runs nowhere."""
        import subprocess

        SCRIPT = "core/scripts/widget-tool.sh"


        def test_runs_it():
            subprocess.run(["bash", SCRIPT])


        def test_unrelated():
            """widget-tool.sh named in a docstring is prose."""
            # widget-tool.sh named in a comment is prose too
            assert 1 + 1 == 2
    '''})
    ev = _reach(root, f"{TESTS}/test_w.py::test_runs_it")
    assert ev and "names 'widget-tool.sh'" in ev and "test_w.py:4" in ev, ev
    assert _reach(root, f"{TESTS}/test_w.py::test_unrelated") is None


def test_a_module_stem_used_as_an_identifier_is_reached(tmp_path):
    root = _project(tmp_path, {f"{TESTS}/test_w.py": '''
        import widget_tool


        def test_calls_it():
            assert widget_tool.run()
    '''})
    ev = _reach(root, f"{TESTS}/test_w.py::test_calls_it", "core/scripts/widget_tool.py")
    assert ev and "widget_tool" in ev, ev


@pytest.mark.parametrize("line", [
    "assert widget_tool.run()",
    'assert widget_tool.run("the widget_tool queue is empty")',
    'assert widget_tool.run("core/scripts/widget_tool.py")',
], ids=["identifier", "prose", "the-module-file"])
def test_a_config_is_not_reached_through_a_module_of_the_same_stem(tmp_path, line):
    root = _project(tmp_path, {f"{TESTS}/test_w.py": f"""
        import widget_tool


        def test_calls_it():
            {line}
    """})
    assert _reach(root, f"{TESTS}/test_w.py::test_calls_it", "core/config/widget_tool.yaml") is None


def test_a_wrapper_is_not_reached_through_the_module_it_launches(tmp_path):
    root = _project(tmp_path, {f"{TESTS}/test_w.py": """
        import widget_tool


        def test_calls_it():
            assert widget_tool.run()
    """})
    assert _reach(root, f"{TESTS}/test_w.py::test_calls_it", "core/scripts/widget-tool.sh") is None


@pytest.mark.parametrize("spelling, named", [
    ('"core/config/widget_tool.yaml"', "widget_tool.yaml"),
    ('"widget_tool"', "widget_tool"),
    ('"widget-tool"', "widget-tool"),
    ('"core/config/widget_tool"', "widget_tool"),
    ('r"core\\config\\widget_tool"', "widget_tool"),
], ids=["own-name", "whole-string", "dashed", "path-segment", "backslash-segment"])
def test_a_config_is_reached_by_its_name_or_a_path_built_at_run_time(tmp_path, spelling, named):
    root = _project(tmp_path, {f"{TESTS}/test_w.py": f"""
        def test_reads_it():
            assert len({spelling})
    """})
    ev = _reach(root, f"{TESTS}/test_w.py::test_reads_it", "core/config/widget_tool.yaml")
    assert ev and f"names '{named}'" in ev, ev


def test_conftest_fixtures_are_followed_and_builtins_are_not_unknown(tmp_path):
    root = _project(tmp_path, {
        f"{TESTS}/conftest.py": '''
            import pytest


            @pytest.fixture
            def widget():
                return "core/scripts/widget-tool.sh"
        ''',
        f"{TESTS}/test_w.py": '''
            def test_uses_it(widget):
                assert widget


            def test_does_not(tmp_path, monkeypatch):
                assert tmp_path
        '''})
    ev = _reach(root, f"{TESTS}/test_w.py::test_uses_it")
    assert ev and "conftest.py" in ev, ev
    assert _reach(root, f"{TESTS}/test_w.py::test_does_not") is None


def test_an_autouse_fixture_reaches_every_test_beside_it(tmp_path):
    root = _project(tmp_path, {f"{TESTS}/test_w.py": '''
        import pytest


        @pytest.fixture(autouse=True)
        def _env(monkeypatch):
            monkeypatch.setenv("TOOL", "widget-tool.sh")


        def test_plain():
            assert True
    '''})
    assert _reach(root, f"{TESTS}/test_w.py::test_plain")


def test_a_fixture_it_cannot_find_is_cannot_tell_never_outside(tmp_path):
    root = _project(tmp_path, {f"{TESTS}/test_w.py": '''
        def test_needs_a_plugin(some_plugin_fixture):
            assert some_plugin_fixture
    '''})
    ev = _reach(root, f"{TESTS}/test_w.py::test_needs_a_plugin")
    assert ev and ev.startswith("cannot tell") and "some_plugin_fixture" in ev, ev


def test_parametrize_names_are_not_fixtures_and_the_id_is_stripped(tmp_path):
    root = _project(tmp_path, {f"{TESTS}/test_w.py": '''
        import pytest


        @pytest.mark.parametrize("value, expected", [(1, 1)])
        def test_p(value, expected):
            assert value == expected
    '''})
    assert _reach(root, f"{TESTS}/test_w.py::test_p[1-1]") is None


def test_a_method_reaches_what_its_class_holds(tmp_path):
    root = _project(tmp_path, {f"{TESTS}/test_w.py": '''
        import pytest


        class TestWidget:
            TOOL = "core/scripts/widget-tool.sh"

            def test_m(self):
                assert self.TOOL


        class TestOther:
            @pytest.fixture
            def thing(self):
                return 1

            def test_m(self, thing):
                assert thing
    '''})
    assert _reach(root, f"{TESTS}/test_w.py::TestWidget::test_m")
    assert _reach(root, f"{TESTS}/test_w.py::TestOther::test_m") is None, \
        "a fixture defined in the test's own class is not an unknown fixture"


def test_an_imported_helper_module_is_followed(tmp_path):
    root = _project(tmp_path, {
        f"{TESTS}/_widget_helpers.py": 'TOOL = "core/scripts/widget-tool.sh"\n',
        f"{TESTS}/_plain_helpers.py": 'VALUE = 3\n',
        f"{TESTS}/test_w.py": '''
            from _widget_helpers import TOOL
            from _plain_helpers import VALUE


            def test_via_helper():
                assert TOOL


            def test_plain():
                assert VALUE == 3
        '''})
    ev = _reach(root, f"{TESTS}/test_w.py::test_via_helper")
    assert ev and "reached through" in ev and "_widget_helpers.py" in ev, ev
    assert _reach(root, f"{TESTS}/test_w.py::test_plain") is None


def test_a_test_it_cannot_find_or_parse_is_cannot_tell(tmp_path):
    root = _project(tmp_path, {
        f"{TESTS}/test_w.py": "def test_real():\n    pass\n",
        f"{TESTS}/test_bad.py": "def test_x(:\n"})
    assert _reach(root, f"{TESTS}/test_w.py::test_made_by_a_loop").startswith("cannot tell")
    assert _reach(root, f"{TESTS}/test_bad.py::test_x").startswith("cannot tell")


# ── (i) pre-existing: the A/B labels ────────────────────────────────────────

_F = ("failure", "a:1: E | m")


@pytest.mark.parametrize("live, head, base, want", [
    (_F, _F, _F, True),
    (("error", "a:1: E | m"), ("error", "a:1: E | m"), ("error", "a:1: E | m"), True),
    (_F, _F, ("passed", ""), False),
    (_F, _F, ("missing", ""), False),
    (_F, _F, ("failure", "a:2: E | m"), False),
    (_F, ("passed", ""), _F, False),
    (("failure", "a:1: E | other"), _F, _F, False),
])
def test_preexisting_needs_the_same_failure_in_all_three_readings(live, head, base, want):
    assert ST.preexisting(live, head, base)[0] is want


def test_the_copy_gets_the_working_tree_version_of_every_changed_file(tmp_path):
    root, tree = _project(tmp_path / "root", {"a.py": "new\n", "d/new.py": "added\n"}), \
        _project(tmp_path / "tree", {"a.py": "old\n", "gone.py": "x\n", "kept.py": "k\n"})
    ST.overlay_change(root, tree, ["a.py", "d/new.py", "gone.py"])
    assert (tree / "a.py").read_text() == "new\n" and (tree / "d/new.py").read_text() == "added\n"
    assert not (tree / "gone.py").exists() and (tree / "kept.py").read_text() == "k\n"


def test_the_copy_runs_without_the_live_pythonpath(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, cwd=None, env=None, **kw):
        seen.update(cmd=cmd, cwd=cwd, env=env)
        return types.SimpleNamespace(returncode=1)

    monkeypatch.setenv("PYTHONPATH", "/live/core/scripts")
    monkeypatch.setattr(ST.subprocess, "run", fake_run)
    ST.run_nodeids(tmp_path, ["t.py::test_a"], tmp_path / "r.xml", tmp_path / "r.log", 60)
    assert "PYTHONPATH" not in seen["env"], "the copy would import the live tree's modules"
    assert seen["env"]["RT_NO_AUTOSPAWN"] == "1" and seen["env"]["STORAGE_BACKEND"] == "local"
    assert seen["cwd"] == tmp_path and seen["cmd"][-1] == "t.py::test_a"


def test_signatures_ignore_the_tree_path_but_not_the_failure(tmp_path):
    def report(tree, message):
        xml = tmp_path / f"{tree.name}.xml"
        text = f"def test_x():\n&gt;  assert 0\nE  assert 0\n\ncore/scripts/tests/test_w.py:2: AssertionError"
        return _junit(xml, ("core.scripts.tests.test_w", "test_x", "failure", message, text))

    a, b = tmp_path / "head-tree", tmp_path / "base-tree"
    node = f"{TESTS}/test_w.py::test_x"
    head = ST.junit_outcomes(report(a, f"FileNotFoundError: {a}\\data.json"), a, [node])
    base = ST.junit_outcomes(report(b, f"FileNotFoundError: {b}\\data.json"), b, [node])
    assert head[node][0] == "failure" and head[node] == base[node]
    other = ST.junit_outcomes(report(b, "KeyError: 'other'"), b, [node])
    assert other[node] != head[node]
    assert ST.junit_outcomes(report(b, "x"), b, [f"{TESTS}/test_w.py::test_gone"]) == \
        {f"{TESTS}/test_w.py::test_gone": ("missing", "")}


# ── (ii) ownership, through run-full-suite's join, read once ────────────────

class _FakeRFS:
    OWNER_NOT_SELECTABLE = {}

    def __init__(self, owners=(), scanned=5, unsearched=()):
        self._owners, self._scanned = list(owners), scanned
        self._UNSEARCHED_STATUSES = list(unsearched)
        self.reads, self.asked = 0, []

    def _read_open_queues(self, root):
        self.reads += 1
        return [[{"goal_id": "g-1"}]], []

    def _owning_goals(self, path, root, tests=(), queues=None):
        self.asked.append((path, tuple(tests), queues is not None))
        return self._owners, self._scanned


def test_ownership_is_exact_only_when_the_join_says_so():
    node = f"{TESTS}/test_w.py::TestK::test_m[2]"
    exact = _FakeRFS([("g-115-1", "pending", "t", "exact")])
    assert ST.ownership(exact, Path("."), node, ([], [])) == ("exact", ["g-115-1"], "")
    assert exact.asked == [(f"{TESTS}/test_w.py", ("test_m",), True)], \
        "the join must get the file and the bare test name"
    assert ST.ownership(_FakeRFS([("g-2", "p", "t", "partial")]), Path("."), node, None)[0] == "partial"
    assert ST.ownership(_FakeRFS([], scanned=9), Path("."), node, None)[0] == "none"
    unknown = ST.ownership(_FakeRFS([], 0, ["pending (TimeoutExpired)"]), Path("."), node, None)
    assert unknown[0] == "unknown" and "pending (TimeoutExpired)" in unknown[2]


def test_a_candidate_naming_the_red_owns_it_through_the_real_join(monkeypatch):
    """ at the seam: run-full-suite's own join, the store answering per
    status. A candidate naming the test owns it, the label says no Body selects it
    yet, and the red qualifies; a completed goal naming it is never asked for."""
    rfs = ST.load_full_suite(SCRIPTS.parents[1])
    asked = []
    store = {"candidate": [{"goal_id": "g-999-05", "status": "candidate",
                            "title": "Fix: test_w.py::test_m fails on Windows"}],
             "completed": [{"goal_id": "g-999-06", "status": "completed",
                            "title": "Fix: test_w.py::test_m"}]}

    def query(cmd, *a, **k):
        status = cmd[cmd.index("--goal-status") + 1]
        asked.append(status)
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(store.get(status, [])))

    monkeypatch.setattr(rfs.subprocess, "run", query)
    node = f"{TESTS}/test_w.py::test_m"
    strength, goals, note = ST.ownership(rfs, Path("."), node, rfs._read_open_queues("."))
    assert "candidate" in asked and "completed" not in asked
    assert (strength, goals) == ("exact", ["g-999-05"])
    assert note == "g-999-05 is " + rfs.OWNER_NOT_SELECTABLE["candidate"]
    red = {"nodeid": node, "pre_existing": True, "pre_existing_why": "", "references": None,
           "owner": {"strength": strength, "goals": goals, "note": note}}
    assert ST.decide([red])[0] is True
    block = "\n".join(ST.format_block({"reds": [red], "base": "abc", "elapsed_s": 1.0,
                                       "qualifies": True, "reason": "r"}))
    assert f"owned by g-999-05 ({note})" in block


# ── the decision ────────────────────────────────────────────────────────────

def _red(nodeid="t.py::test_a", pre=True, owner="exact", refs=None):
    return {"nodeid": nodeid, "pre_existing": pre, "pre_existing_why": "",
            "references": refs, "owner": {"strength": owner, "goals": ["g-1"], "note": ""}}


def test_a_fail_of_pre_existing_owned_outside_reds_qualifies():
    ok, why = ST.decide([_red("t.py::test_a"), _red("t.py::test_b")])
    assert ok is True and "all 2" in why


@pytest.mark.parametrize("bad, label", [
    (_red("t.py::test_b", refs="core/scripts/widget-tool.sh: t.py:3 names it"), "outside the change"),
    (_red("t.py::test_b", owner="partial"), "owned"),
    (_red("t.py::test_b", owner="unknown"), "owned"),
    (_red("t.py::test_b", pre=False), "pre-existing"),
])
def test_one_red_that_misses_a_condition_does_not_qualify(bad, label):
    ok, why = ST.decide([_red("t.py::test_a"), bad])
    assert ok is False and "t.py::test_b" in why and label in why and "t.py::test_a" not in why


def test_no_reds_never_qualifies():
    assert ST.decide([])[0] is False


# ── end to end on a throwaway repo: real git, real pytest, both arms ────────

def _git(root, *args):
    subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                   cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = _project(tmp_path / "repo", {
        "pytest.ini": "[pytest]\naddopts = -q\n",
        ".gitignore": "__pycache__/\n",
        "core/scripts/widget-tool.sh": "echo v1\n",
        "core/scripts/other-tool.sh": "echo o1\n",
        f"{TESTS}/test_w.py": '''
            from pathlib import Path

            TOOL = Path(__file__).resolve().parents[1] / "widget-tool.sh"


            def test_standing_red():
                assert {"k": 1}["k"] == 2


            def test_reads_the_tool():
                assert "v1" in TOOL.read_text()
        '''})
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _scoped_run(root, work, test=f"{TESTS}/test_w.py"):
    xml = work / "scoped.xml"
    log = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rfEs", f"--junitxml={xml}",
                          test], cwd=root, capture_output=True, text=True).stdout
    return log, xml


def _owned_by_everyone():
    return _FakeRFS([("g-115-9", "pending", "t", "exact")])


def test_end_to_end_a_fail_of_one_standing_red_qualifies(repo, tmp_path):
    (repo / "core/scripts/other-tool.sh").write_text("echo o2\n", encoding="utf-8")
    log, xml = _scoped_run(repo, tmp_path)
    tri = ST.triage(repo, log, xml, ["core/scripts/other-tool.sh"], None, RSS._variants,
                    tmp_path, 300, rfs=_owned_by_everyone())
    assert [r["nodeid"] for r in tri["reds"]] == [f"{TESTS}/test_w.py::test_standing_red"]
    red = tri["reds"][0]
    assert red["pre_existing"] is True, red["pre_existing_why"]
    assert red["references"] is None and red["owner"]["strength"] == "exact"
    assert tri["qualifies"] is True, tri["reason"]
    assert "QUALIFIES" in "\n".join(ST.format_block(tri))
    worktrees = subprocess.run(["git", "worktree", "list"], cwd=repo, capture_output=True,
                               text=True).stdout.strip().splitlines()
    assert len(worktrees) == 1, "the base copy must be removed after the A/B"


def test_end_to_end_a_red_the_change_caused_does_not_qualify(repo, tmp_path):
    (repo / CHANGED).write_text("echo v2\n", encoding="utf-8")
    log, xml = _scoped_run(repo, tmp_path)
    tri = ST.triage(repo, log, xml, [CHANGED], None, RSS._variants, tmp_path, 300,
                    rfs=_owned_by_everyone())
    by_name = {r["nodeid"].split("::")[1]: r for r in tri["reds"]}
    assert set(by_name) == {"test_standing_red", "test_reads_the_tool"}
    caused = by_name["test_reads_the_tool"]
    assert caused["pre_existing"] is False and "this change made it fail" in caused["pre_existing_why"]
    assert caused["references"] and "widget-tool.sh" in caused["references"]
    assert by_name["test_standing_red"]["pre_existing"] is True
    assert tri["qualifies"] is False and "test_reads_the_tool" in tri["reason"]
    assert "DOES NOT QUALIFY" in "\n".join(ST.format_block(tri))


def test_end_to_end_a_red_that_fails_otherwise_alone_is_not_pre_existing(repo, tmp_path):
    """Test-order pollution: in the scoped run the red follows a test that
    feeds it shared state, and re-run alone it does not, so the copy never
    reproduces the failure the scoped run saw."""
    (repo / TESTS / "test_order.py").write_text(textwrap.dedent('''
        SEEN = []


        def test_a_first():
            SEEN.append(1)


        def test_b_after():
            assert len(SEEN) == 5
    ''').lstrip("\n"), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "order")
    (repo / "core/scripts/other-tool.sh").write_text("echo o2\n", encoding="utf-8")
    log, xml = _scoped_run(repo, tmp_path, f"{TESTS}/test_order.py")
    tri = ST.triage(repo, log, xml, ["core/scripts/other-tool.sh"], None, RSS._variants,
                    tmp_path, 300, rfs=_owned_by_everyone())
    red = tri["reds"][0]
    assert red["nodeid"] == f"{TESTS}/test_order.py::test_b_after"
    assert red["pre_existing"] is False and "otherwise than in the scoped run" in red["pre_existing_why"]
    assert tri["qualifies"] is False


def _head(repo):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True,
                          text=True).stdout.strip()


def test_the_copy_finds_the_live_world_and_gets_no_daemon_port(repo, tmp_path):
    """guard-5253: a worktree holds tracked files only. The conf is copied, and
    on a .mind-data box the two paths are written where _paths reads first --
    in a form both _paths.py and _paths.sh (which sources it) read back."""
    conf = repo / "agents" / "alpha" / "local-paths.conf"
    port = repo / "mind_api" / "state" / "daemon.port"
    for path, text in ((conf, "WORLD_PATH=/w\n"), (port, "12345")):
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
    world, meta = tmp_path / "live world", tmp_path / "live meta"
    tree = ST.build_base_tree(repo, _head(repo), conf,
                              {"WORLD_PATH": str(world), "META_PATH": str(meta)})
    try:
        assert (tree / "agents/alpha/local-paths.conf").read_text(encoding="utf-8") == "WORLD_PATH=/w\n"
        assert not (tree / "mind_api/state/daemon.port").exists(), "guard-6394: no daemon from a copy"
        env_local = tree / ".mind-data" / ".env.local"
        assert b"\r" not in env_local.read_bytes()
        from _paths import _parse_conf
        assert _parse_conf(env_local) == {"WORLD_PATH": world.as_posix(),
                                          "META_PATH": meta.as_posix()}
        from _runtime_bash import bash_cmd
        reader = tmp_path / "read.sh"
        with reader.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write('unset WORLD_PATH META_PATH\n. "$1"\nprintf "%s|%s" "$WORLD_PATH" "$META_PATH"\n')
        out = subprocess.run(bash_cmd(reader, env_local.as_posix()), capture_output=True, text=True)
        assert out.stdout == f"{world.as_posix()}|{meta.as_posix()}", out.stderr
    finally:
        ST.remove_base_tree(repo, tree)
    assert not tree.exists()


def test_the_copy_holds_every_agent_conf_the_live_tree_holds(repo, tmp_path, monkeypatch):
    """, measured before the fix: test_tree_sync_check_refused_advisory's
    red failed in the live tree with six agent confs, PASSED in a copy holding
    only the running agent's, and failed again with all six copied in. A
    one-conf copy labelled a standing red as made by the change. A conf outside
    the tree has nowhere to go in the copy and is left out."""
    confs = {name: repo / "agents" / name / "local-paths.conf" for name in ("alpha", "bravo")}
    elsewhere = tmp_path / "elsewhere" / "agents" / "zeta" / "local-paths.conf"
    for path in (*confs.values(), elsewhere):
        path.parent.mkdir(parents=True)
        path.write_text(f"WORLD_PATH=/{path.parent.name}\n", encoding="utf-8")
    monkeypatch.setattr(ST._paths, "enumerate_agent_confs",
                        lambda: sorted([*confs.values(), elsewhere]))
    tree = ST.build_base_tree(repo, _head(repo), confs["alpha"])
    try:
        for name in confs:
            assert (tree / "agents" / name / "local-paths.conf").read_text(
                encoding="utf-8") == f"WORLD_PATH=/{name}\n"
        assert not (tree / "agents" / "zeta").exists()
    finally:
        ST.remove_base_tree(repo, tree)


def test_a_world_path_holding_a_quote_is_refused_before_any_copy(repo):
    with pytest.raises(ST.TriageError, match="quote"):
        ST.build_base_tree(repo, _head(repo), None, {"WORLD_PATH": "/it's", "META_PATH": "/m"})
    listed = subprocess.run(["git", "worktree", "list"], cwd=repo, capture_output=True, text=True)
    assert len(listed.stdout.strip().splitlines()) == 1


def test_a_copy_that_does_not_hold_the_change_is_refused(tmp_path, monkeypatch):
    root, tree = _project(tmp_path / "root", {"a.py": "new\n"}), _project(tmp_path / "tree", {})
    monkeypatch.setattr(ST.filecmp, "cmp", lambda *a, **k: False)
    with pytest.raises(ST.TriageError, match="does not hold the change to a.py"):
        ST.overlay_change(root, tree, ["a.py"])


def test_a_base_that_already_holds_the_change_proves_nothing(repo, tmp_path):
    """--changed naming a COMMITTED file with HEAD as the base: both arms carry
    the change, so every red would look pre-existing. It must not."""
    (repo / CHANGED).write_text("echo v2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "the change, committed")
    log, xml = _scoped_run(repo, tmp_path)
    tri = ST.triage(repo, log, xml, [CHANGED], None, RSS._variants, tmp_path, 300,
                    rfs=_owned_by_everyone())
    assert tri["reds"] and all(r["pre_existing"] is False for r in tri["reds"])
    assert "already holds the change" in tri["reds"][0]["pre_existing_why"]
    assert tri["qualifies"] is False


def test_a_changed_test_file_is_part_of_the_change(repo, tmp_path):
    test = repo / TESTS / "test_w.py"
    test.write_text(test.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    (repo / "core/scripts/other-tool.sh").write_text("echo o2\n", encoding="utf-8")
    log, xml = _scoped_run(repo, tmp_path)
    tri = ST.triage(repo, log, xml, ["core/scripts/other-tool.sh"], None, RSS._variants,
                    tmp_path, 300, rfs=_owned_by_everyone())
    assert tri["reds"][0]["references"] == "the test file itself is part of the change"
    assert tri["qualifies"] is False


def test_every_failed_step_leaves_its_label_unmet(repo, tmp_path, monkeypatch):
    (repo / "core/scripts/other-tool.sh").write_text("echo o2\n", encoding="utf-8")
    log, xml = _scoped_run(repo, tmp_path)

    def no_tree(*a, **k):
        raise ST.TriageError("git worktree add failed (simulated)")

    class Broken(_FakeRFS):
        def _read_open_queues(self, root):
            raise RuntimeError("daemon unreachable (simulated)")

    monkeypatch.setattr(ST, "build_base_tree", no_tree)
    monkeypatch.setattr(ST, "reference_evidence",
                        lambda *a, **k: (_ for _ in ()).throw(ValueError("analyser bug")))
    tri = ST.triage(repo, log, xml, ["core/scripts/other-tool.sh"], None, RSS._variants,
                    tmp_path, 300, rfs=Broken())
    red = tri["reds"][0]
    assert red["pre_existing"] is False and "could not run" in red["pre_existing_why"]
    assert red["references"].startswith("cannot tell") and "analyser bug" in red["references"]
    assert red["owner"]["strength"] == "unknown" and "daemon unreachable" in red["owner"]["note"]
    assert tri["qualifies"] is False


# ── run-scoped-suite.py wiring ──────────────────────────────────────────────

def test_the_scoped_run_names_its_failures_and_writes_a_report(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(RSS.subprocess, "run", fake_run)
    log = tmp_path / "scoped-x.log"
    RSS.run_pytest([RSS.PROJECT_ROOT / TESTS / "test_w.py"], log, 60)
    assert "-rfEs" in seen["cmd"], "a bare -rs drops pytest's default fE: no FAILED lines"
    assert f"--junitxml={log.with_suffix('.xml')}" in seen["cmd"]


def _fail_argv(*extra):
    return ["run-scoped-suite.py", "--changed", CHANGED, "--json", *extra]


@pytest.fixture
def one_selected(monkeypatch):
    fake = RSS.PROJECT_ROOT / TESTS / "test_fake_selected.py"
    monkeypatch.setattr(RSS, "_testpaths", lambda: [RSS.PROJECT_ROOT / TESTS])
    monkeypatch.setattr(RSS, "_index_tests", lambda roots: {fake: "runs widget-tool.sh"})
    monkeypatch.setattr(RSS, "run_pytest",
                        lambda files, log_path, timeout: (1, "FAILED x.py::test_a - boom"))


def test_triage_attaches_its_labels_and_the_exit_code_stays_fail(one_selected, monkeypatch, capsys):
    calls = []

    def fake_triage(*a):
        calls.append(a)
        return {"qualifies": True, "reason": "all 1 red(s) are pre-existing, owned and "
                "outside the change", "problem": None, "base": "abc", "reds": [], "elapsed_s": 1.0}

    monkeypatch.setattr(RSS, "_triage_fail", fake_triage)
    monkeypatch.setattr(sys, "argv", _fail_argv("--triage"))
    rc = RSS.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["verdict"] == "FAIL", "the tests did fail: the verdict says so"
    assert out["triage"]["qualifies"] is True and len(calls) == 1


def test_a_fail_without_triage_points_at_it(one_selected, monkeypatch, capsys):
    monkeypatch.setattr(RSS, "_triage_fail", lambda *a: pytest.fail("triage ran unasked"))
    monkeypatch.setattr(sys, "argv", _fail_argv())
    assert RSS.main() == 1
    out = json.loads(capsys.readouterr().out)
    assert "--triage" in out["reason"] and "triage" not in out


@pytest.mark.parametrize("mind_data_box", [False, True])
def test_triage_fail_hands_over_the_run_and_where_the_world_is(monkeypatch, tmp_path,
                                                               mind_data_box):
    got = {}
    fake = types.ModuleType("_scoped_triage")
    fake.triage = lambda *a, **k: got.update(args=a, kw=k) or {"qualifies": False}
    paths = types.ModuleType("_paths")
    paths.agent_dir = lambda name: tmp_path / "agents" / name
    paths.MIND_DATA_DIR = tmp_path / ".mind-data"
    paths.WORLD_DIR, paths.META_DIR = tmp_path / "w", tmp_path / "m"
    if mind_data_box:
        paths.MIND_DATA_DIR.mkdir()
    monkeypatch.setitem(sys.modules, "_scoped_triage", fake)
    monkeypatch.setitem(sys.modules, "_paths", paths)
    log = tmp_path / "scoped-1.log"
    RSS._triage_fail("LOG", log, [CHANGED], "origin/main", "alpha", 77)
    root, text, junit, listed, since, variants, work_dir, timeout = got["args"]
    assert (root, text, junit, listed, since) == (RSS.PROJECT_ROOT, "LOG", log.with_suffix(".xml"),
                                                  [CHANGED], "origin/main")
    assert variants is RSS._variants and work_dir == tmp_path and timeout == 77
    assert got["kw"]["conf"] == tmp_path / "agents" / "alpha" / "local-paths.conf"
    assert got["kw"]["mind_data"] == ({"WORLD_PATH": str(tmp_path / "w"),
                                       "META_PATH": str(tmp_path / "m")}
                                      if mind_data_box else None)


def test_emit_prints_the_triage_block(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "_scoped_triage", ST)
    tri = {"qualifies": False, "reason": "1 of 1 red(s) fail a condition", "problem": None,
           "base": "0123456789ab", "elapsed_s": 2.0,
           "reds": [_red(f"{TESTS}/test_w.py::test_a", pre=False)]}
    result = {"verdict": "FAIL", "reason": "pytest exited 1", "changed_count": 1,
              "selected_count": 1, "corpus_count": 9, "selected_share_pct": 11.1,
              "dropped_inputs": [], "unmapped_files": [], "elapsed_s": 3.0, "log": "l",
              "triage": tri}
    RSS._emit(result, as_json=False)
    out = capsys.readouterr().out
    assert out.index("VERDICT: FAIL") < out.index("TRIAGE: 1 red(s)")
    assert "FAST TIER: DOES NOT QUALIFY" in out and "full tier is owed" in out


# ── the two A/B arms must be this run's, in the copy's own environment () ──

def _arm_tree(tmp_path, body):
    tree = tmp_path / "t"
    tree.mkdir()
    (tree / "test_arm.py").write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return tree


def test_an_arm_killed_before_its_report_leaves_no_stale_report(tmp_path):
    tree = _arm_tree(tmp_path, '''
        import time
        def test_slow():
            time.sleep(60)
    ''')
    nodeid = "test_arm.py::test_slow"
    xml = _junit(tmp_path / "triage-head.xml", ("test_arm", "test_slow", None, "", ""))  # the last triage's
    rc = ST.run_nodeids(tree, [nodeid], xml, tmp_path / "arm.log", timeout=3)
    assert rc == 124 and not xml.exists()
    with pytest.raises(ST.TriageError, match="no readable JUnit report"):
        ST.junit_outcomes(xml, tree, [nodeid])


def test_an_arm_runs_with_the_copys_project_root_not_the_live_one(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path / "live"))
    tree = _arm_tree(tmp_path, '''
        import os, pathlib
        def test_root():
            pathlib.Path("seen-root.txt").write_text(os.environ.get("PROJECT_ROOT", ""))
    ''')
    rc = ST.run_nodeids(tree, ["test_arm.py::test_root"], tmp_path / "arm.xml", tmp_path / "arm.log", 120)
    assert rc == 0
    assert (tree / "seen-root.txt").read_text() == str(tree)


def test_a_rename_lists_both_its_old_and_its_new_path(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    (root / "old_name.py").write_text("VALUE = 1\n" * 20, encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base = ST.base_commit(root, None)
    git("mv", "old_name.py", "new_name.py")
    assert {"old_name.py", "new_name.py"} <= set(ST.change_set(root, base, []))


# ── the triage's own error paths () ──────────────────────────────

def test_a_change_set_that_cannot_be_read_leaves_every_label_unmet(tmp_path, monkeypatch):
    """Probe A4. base_commit answered and change_set raised, so `changed` was never
    bound and the A/B setup died with UnboundLocalError, out of a function that
    documents it never raises. The base alone proves nothing: every label stays
    unmet, and the reason names the step that failed."""
    def unreadable(*a, **k):
        raise ST.TriageError("git diff failed (simulated)")

    monkeypatch.setattr(ST, "base_commit", lambda root, since: "a" * 40)
    monkeypatch.setattr(ST, "change_set", unreadable)
    tri = ST.triage(tmp_path, _LOG, _junit(tmp_path / "r.xml", *_CASES), [CHANGED], None,
                    RSS._variants, tmp_path, 60, rfs=_owned_by_everyone())
    assert tri["reds"] and tri["qualifies"] is False
    assert "git diff failed" in tri["problem"]
    for red in tri["reds"]:
        assert red["pre_existing"] is False and "git diff failed" in red["pre_existing_why"]
        assert red["references"].startswith("cannot tell"), "no change set is not 'outside the change'"


def test_a_worktree_add_that_times_out_leaves_no_temp_dir(repo, tmp_path, monkeypatch):
    """Probe A8. build_base_tree cleaned up on a failed `worktree add` and on OSError
    but not on the timeout, which leaves the ayoai-sb-* directory behind."""
    monkeypatch.setattr(ST.tempfile, "tempdir", str(tmp_path))
    real_git = ST._git

    def add_times_out(root, *args, **kw):
        if "add" in args:
            raise subprocess.TimeoutExpired(["git", *args], 900)
        return real_git(root, *args, **kw)

    monkeypatch.setattr(ST, "_git", add_times_out)
    with pytest.raises(subprocess.TimeoutExpired):
        ST.build_base_tree(repo, _head(repo), None)
    assert list(tmp_path.glob("ayoai-sb-*")) == []


def test_a_wedged_git_does_not_stop_the_copy_being_removed(tmp_path, monkeypatch):
    """remove_base_tree asked git first and nothing after it ran if git timed out:
    each step has to run whatever the one before it did."""
    tree = tmp_path / "ayoai-sb-x" / "t"
    tree.mkdir(parents=True)
    (tree / "f.txt").write_text("x", encoding="utf-8")

    def wedged(root, *args, **kw):
        raise subprocess.TimeoutExpired(["git", *args], 600)

    monkeypatch.setattr(ST, "_git", wedged)
    ST.remove_base_tree(tmp_path, tree)
    assert not tree.parent.exists()


def test_a_copy_that_cannot_be_removed_is_reported_not_swallowed(tmp_path, monkeypatch, capsys):
    tree = tmp_path / "ayoai-sb-y" / "t"
    tree.mkdir(parents=True)
    monkeypatch.setattr(ST, "_git", lambda root, *a, **k: types.SimpleNamespace(returncode=0))
    monkeypatch.setattr(ST.shutil, "rmtree", lambda *a, **k: None)
    ST.remove_base_tree(tmp_path, tree)
    assert str(tree.parent) in capsys.readouterr().err


def _real_failure(path, message, text):
    """A JUnit report the way pytest writes it: the message attribute keeps its
    newlines as &#10;, which a hand-built attribute string cannot (a parser folds a
    literal newline in an attribute to a space)."""
    from xml.etree import ElementTree as ET
    suites = ET.Element("testsuites")
    case = ET.SubElement(ET.SubElement(suites, "testsuite", name="pytest"), "testcase",
                         classname="core.scripts.tests.test_w", name="test_x")
    ET.SubElement(case, "failure", message=message).text = text
    ET.ElementTree(suites).write(path, encoding="utf-8", xml_declaration=True)
    return path


def _assert_failure(tmp_path, tag, statement, cause, line):
    """The signature of `assert proc.returncode == 0, proc.stderr` failing with this
    cause: the message's first line is 'AssertionError: Traceback...' whatever the cause."""
    message = f"AssertionError: Traceback (most recent call last):\n  {cause}\nassert 1 == 0"
    text = ("def test_x():\n"
            f">       {statement}\n"
            "E       AssertionError: Traceback (most recent call last):\n"
            f"E         {cause}\n"
            "E       assert 1 == 0\n\n"
            f"core/scripts/tests/test_w.py:{line}: AssertionError")
    node = f"{TESTS}/test_w.py::test_x"
    return ST.junit_outcomes(_real_failure(tmp_path / f"{tag}.xml", message, text),
                             tmp_path, [node])[node]


def test_two_causes_behind_one_assert_are_not_the_same_failure(tmp_path):
    """Probe A9, the coarse half: 'same failure' was the last location plus the
    message's FIRST line, which for an assert carrying a child's stderr is the same
    for every cause."""
    stmt = "assert proc.returncode == 0, proc.stderr"
    boom = _assert_failure(tmp_path, "a", stmt, "ValueError: boom", 12)
    other = _assert_failure(tmp_path, "b", stmt, "KeyError: 'other'", 12)
    assert boom[0] == other[0] == "failure"
    assert boom == _assert_failure(tmp_path, "c", stmt, "ValueError: boom", 12)  # control: same in, same out
    assert boom[1] != other[1]


def test_the_same_failure_at_a_shifted_line_reads_the_same_but_another_statement_does_not(tmp_path):
    """Probe A9, the fine half: a line number moves with any edit above it, so it
    cannot be part of what 'the same failure' means. The statement text can: a red
    that moved from one assert to another is not the standing one."""
    stmt = "assert proc.returncode == 0, proc.stderr"
    here = _assert_failure(tmp_path, "a", stmt, "ValueError: boom", 12)
    assert here == _assert_failure(tmp_path, "b", stmt, "ValueError: boom", 15)
    other_stmt = _assert_failure(tmp_path, "c", "assert proc.stdout == '', proc.stderr",
                                 "ValueError: boom", 20)
    assert here[1] != other_stmt[1]


def test_the_fail_verdict_is_printed_before_the_triage_starts(one_selected, monkeypatch, capsys):
    """The triage runs two pytest arms, a worktree add and the queue reads: minutes.
    main() printed nothing until it returned, so a caller that stopped waiting never
    learned the run had FAILED. The verdict line comes first and is not printed twice."""
    seen = {}

    def slow_triage(*a):
        seen["before"] = capsys.readouterr().out
        return {"qualifies": False, "reason": "1 of 1 red(s) fail a condition", "problem": None,
                "base": "abc", "reds": [], "elapsed_s": 1.0}

    monkeypatch.setitem(sys.modules, "_scoped_triage", ST)
    monkeypatch.setattr(RSS, "_triage_fail", slow_triage)
    monkeypatch.setattr(sys, "argv", ["run-scoped-suite.py", "--changed", CHANGED, "--triage"])
    assert RSS.main() == 1
    after = capsys.readouterr().out
    assert seen["before"].startswith("VERDICT: FAIL"), "the verdict waited for the triage"
    assert "VERDICT" not in after and "TRIAGE:" in after


# --- normalize: the tree's MSYS spellings () ----------------------

LIVE_TREE = "C:/DevTree/GitHub/Ayoai-Mind"
COPY_TREE = "C:/Users/u/AppData/Local/Temp/ayoai-sb-q1/t"


@pytest.fixture
def msys_trees(monkeypatch):
    """cygpath as Git Bash answers it on Windows: /tmp is a mount of the temp dir."""
    answers = {LIVE_TREE: "/c/DevTree/GitHub/Ayoai-Mind", COPY_TREE: "/tmp/ayoai-sb-q1/t"}
    monkeypatch.setattr(ST, "_cygpath_u", answers.get)
    monkeypatch.setattr(ST, "_TREE_FORMS", {})


@pytest.mark.parametrize("message", [
    r"E | open 'C:\DevTree\GitHub\Ayoai-Mind\core\scripts\gate.py'",
    r"E | open 'C:\\DevTree\\GitHub\\Ayoai-Mind\\core\\scripts\\gate.py'",
    r"E | open '/c/DevTree/GitHub/Ayoai-Mind/core/scripts/gate.py'",
    r"E | open 'C:\\c\\DevTree\\GitHub\\Ayoai-Mind\\core\\scripts\\gate.py'",
], ids=["windows", "repr-doubled", "msys", "msys-read-by-windows-python"])
def test_normalize_takes_every_spelling_of_the_tree_out(msys_trees, message):
    assert ST.normalize(message, Path(LIVE_TREE)) == "E | open '<ROOT>/core/scripts/gate.py'"


def test_a_red_in_the_live_tree_and_in_a_temp_copy_reads_the_same(msys_trees):
    """The  pair: Windows python read each tree's MSYS path as
    drive-root-relative, and the JUnit message doubled the backslashes. Unequal,
    preexisting() stopped at head-vs-live and never compared head with base."""
    live = r"E | can't open file 'C:\\c\\DevTree\\GitHub\\Ayoai-Mind\\core\\scripts\\gate.py'"
    copy = r"E | can't open file 'C:\\tmp\\ayoai-sb-q1\\t\\core\\scripts\\gate.py'"
    assert ST.normalize(live, Path(LIVE_TREE)) == ST.normalize(copy, Path(COPY_TREE))


def test_normalize_leaves_a_path_outside_the_tree_alone(msys_trees):
    message = r"E | open 'C:\\Other\\core\\gate.py' and '/c/DevTreeX/gate.py'"
    assert ST.normalize(message, Path(LIVE_TREE)) == "E | open 'C:/Other/core/gate.py' and '/c/DevTreeX/gate.py'"


def test_preexisting_reaches_head_versus_base_once_the_paths_agree(msys_trees):
    """ outcomes 1 and 3: a mangled-path red no longer stops at
    head-vs-live, and a red that fails differently without the change is still
    not pre-existing."""
    msg = r"E | can't open file '{}\\core\\scripts\\gate.py': [Errno {}]"
    live_spelling = r"C:\\c\\DevTree\\GitHub\\Ayoai-Mind"
    copy_spelling = r"C:\\tmp\\ayoai-sb-q1\\t"
    live = ("failure", ST.normalize(msg.format(live_spelling, 2), Path(LIVE_TREE)))
    head = ("failure", ST.normalize(msg.format(copy_spelling, 2), Path(COPY_TREE)))
    other = ("failure", ST.normalize(msg.format(copy_spelling, 13), Path(COPY_TREE)))
    assert ST.preexisting(live, head, head) == (True, "same failure with and without the change")
    assert ST.preexisting(live, head, other) == (False, "fails without the change too, but differently")
