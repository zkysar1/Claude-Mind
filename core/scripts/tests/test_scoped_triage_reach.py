"""Tests for two holes in _scoped_triage.py's FAST TIER: QUALIFIES ().

g-115-13120's triage qualifies a FAIL when every red is pre-existing, owned and
outside the change. Two ways a red the change CAUSED still reads as all three,
each pinned below by a probe that fails on the code as it stood:

  A1  a test that loops over a directory names none of the files in it, so the
      name-keyed reach check finds nothing; and a red already standing inside the
      loop fails the same way with and without the change, so the A/B agrees
      (rb-100252, guard-7767 case 1)
  A5  a changed path git does not hold (a world/ or meta/ script, or any
      ignored file) is in neither tree of the A/B: the base copy cannot be made
      to lack the change, both arms read the live file, and the arms agree
      (rb-100253, guard-7767 case 3)

Loaded by file location, as test_scoped_triage.py does, so the copy under test
is the one beside this file.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import textwrap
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


ST = _load("scoped_triage_reach_under_test", "_scoped_triage.py")
RSS = _load("run_scoped_suite_reach_under_test", "run-scoped-suite.py")


def _project(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return root


def _reach(root, nodeid, *changed):
    spelled = ST.spellings(changed or (CHANGED,), RSS._variants)
    return ST.reference_evidence(root, nodeid, spelled, ST.ReachCache())


# ── A1: a sweep reaches every file its pattern can list ─────────────────────

_SWEEPS = '''
    import ast
    from pathlib import Path

    SCRIPTS = Path(__file__).resolve().parents[1]


    def test_every_script_is_short():
        for p in sorted(SCRIPTS.glob("*.sh")):
            assert len(p.read_text()) < 100


    def test_every_doc_is_short():
        for p in sorted(SCRIPTS.glob("*.md")):
            assert len(p.read_text()) < 100


    def test_walks_a_syntax_tree():
        for n in ast.walk(ast.parse("x = 1")):
            assert n is not None
'''


def test_a_glob_reaches_the_changed_file_its_pattern_can_list(tmp_path):
    root = _project(tmp_path, {f"{TESTS}/test_s.py": _SWEEPS})
    ev = _reach(root, f"{TESTS}/test_s.py::test_every_script_is_short")
    assert ev and CHANGED in ev and "glob('*.sh')" in ev and "test_s.py:8" in ev, ev


def test_a_glob_its_pattern_cannot_match_does_not_reach_the_change(tmp_path):
    """The positive control's other half: a sweep over docs is not a sweep over
    the script, and ast.walk walks a syntax tree, not a directory."""
    root = _project(tmp_path, {f"{TESTS}/test_s.py": _SWEEPS})
    assert _reach(root, f"{TESTS}/test_s.py::test_every_doc_is_short") is None
    assert _reach(root, f"{TESTS}/test_s.py::test_walks_a_syntax_tree") is None


def test_a_glob_reaches_a_changed_file_in_a_subdirectory_by_its_basename(tmp_path):
    root = _project(tmp_path, {f"{TESTS}/test_s.py": '''
        from pathlib import Path

        ROOT = Path(__file__).resolve().parents[3]


        def test_every_tool_is_short():
            for p in ROOT.rglob("*-tool.sh"):
                assert len(p.read_text()) < 100
    '''})
    assert _reach(root, f"{TESTS}/test_s.py::test_every_tool_is_short", "deep/er/widget-tool.sh")


@pytest.mark.parametrize("sweep", [
    "SCRIPTS.iterdir()",
    "os.listdir(SCRIPTS)",
    "os.scandir(SCRIPTS)",
    "os.walk(SCRIPTS)",
    "SCRIPTS.glob(PATTERN)",
    "glob.glob(str(SCRIPTS / PATTERN))",
    "SCRIPTS.rglob('*')",
])
def test_a_sweep_that_lists_everything_or_cannot_be_read_reaches_the_change(tmp_path, sweep):
    """An iterdir or a variable pattern could list any file: it counts as
    reaching the change, never as a clean miss."""
    root = _project(tmp_path, {f"{TESTS}/test_s.py": f'''
        import glob
        import os
        from pathlib import Path

        SCRIPTS = Path(__file__).resolve().parents[1]
        PATTERN = os.environ.get("PATTERN", "*.sh")


        def test_sweeps():
            for p in {sweep}:
                assert p
    '''})
    ev = _reach(root, f"{TESTS}/test_s.py::test_sweeps")
    assert ev and "test_s.py:10" in ev, ev


def test_a_sweep_in_a_binding_the_test_names_is_reached(tmp_path):
    """The idiom the probe is named for: the list is built at module level and
    the test, or its parametrize, only names the list."""
    root = _project(tmp_path, {f"{TESTS}/test_s.py": '''
        from pathlib import Path

        import pytest

        SCRIPTS = Path(__file__).resolve().parents[1]
        ALL = sorted(SCRIPTS.glob("*.sh"))


        @pytest.mark.parametrize("p", ALL)
        def test_each_is_short(p):
            assert len(p.read_text()) < 100
    '''})
    ev = _reach(root, f"{TESTS}/test_s.py::test_each_is_short[x]")
    assert ev and "glob('*.sh')" in ev and "test_s.py:6" in ev, ev


def test_a_sweep_in_an_imported_module_is_not_followed(tmp_path):
    """A stated limit, pinned because lifting it nullifies the tier. The import
    closure of a typical test holds dozens of sweeps (rglob('*'), iterdir() in
    shared helpers): following them made 99.3% of 2,299 sampled tests reach a
    change that touched nothing they use, so no FAIL could ever qualify. The
    imports are still followed for the NAME of a changed file, as before."""
    root = _project(tmp_path, {
        "core/scripts/shared.py": '''
            from pathlib import Path

            HERE = Path(__file__).resolve().parent


            def everything():
                return [p.name for p in HERE.rglob("*")] + [p.name for p in HERE.iterdir()]
        ''',
        f"{TESTS}/test_s.py": '''
            import shared


            def test_uses_the_helper():
                assert shared.everything() is not None
        '''})
    assert _reach(root, f"{TESTS}/test_s.py::test_uses_the_helper") is None


# ── the end to end the goal's check names: real git, real pytest, both arms ──

class _FakeRFS:
    _UNSEARCHED_STATUSES = ()
    OWNER_NOT_SELECTABLE = {}

    def _read_open_queues(self, root):
        return [[{"goal_id": "g-1"}]], []

    def _owning_goals(self, path, root, tests=(), queues=None):
        return [("g-115-9", "pending", "t", "exact")], 5


def _git(root, *args):
    subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                   cwd=root, check=True, capture_output=True)


def _repo(tmp_path, files):
    root = _project(tmp_path / "repo", {
        "pytest.ini": "[pytest]\naddopts = -q\n",
        ".gitignore": "__pycache__/\nignored/\n",
        **files})
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _triage(root, work, listed, test):
    xml = work / "scoped.xml"
    log = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rfEs", f"--junitxml={xml}",
                          test], cwd=root, capture_output=True, text=True).stdout
    return ST.triage(root, log, xml, listed, None, RSS._variants, work, 300, rfs=_FakeRFS())


_LONG = "echo " + "o" * 200 + "\n"


def test_end_to_end_a_standing_red_inside_a_sweep_the_change_deepened_does_not_qualify(tmp_path):
    """other-tool.sh is already over the limit, so the loop fails on it with and
    without the change; widget-tool.sh, which the change makes long too, sorts
    after it and is never reached. Every label the old triage computed is true
    and the verdict is false."""
    root = _repo(tmp_path, {
        CHANGED: "echo v1\n",
        "core/scripts/other-tool.sh": _LONG,
        f"{TESTS}/test_s.py": '''
            from pathlib import Path

            SCRIPTS = Path(__file__).resolve().parents[1]


            def test_every_script_is_short():
                for p in sorted(SCRIPTS.glob("*.sh")):
                    assert len(p.read_text()) < 100, p.name
        '''})
    (root / CHANGED).write_text(_LONG, encoding="utf-8")
    tri = _triage(root, tmp_path, [CHANGED], f"{TESTS}/test_s.py")
    red = tri["reds"][0]
    assert red["nodeid"] == f"{TESTS}/test_s.py::test_every_script_is_short"
    assert red["pre_existing"] is True, red["pre_existing_why"]
    assert red["references"] and CHANGED in red["references"], red["references"]
    assert tri["qualifies"] is False
    assert "REACHES THE CHANGE" in "\n".join(ST.format_block(tri))


_STANDING = {
    "core/scripts/other-tool.sh": "echo o1\n",
    f"{TESTS}/test_w.py": '''
        def test_standing_red():
            assert {"k": 1}["k"] == 2
    '''}


# ── A5: a path git does not hold cannot be taken out of the base copy ───────

@pytest.mark.parametrize("outside", ["world/scripts/y.sh", "ignored/y.sh"])
def test_end_to_end_a_change_git_does_not_hold_does_not_qualify(tmp_path, outside):
    """world/scripts/y.sh is absent from the tree; ignored/y.sh is present and
    gitignored. Neither is in the base copy, so neither can be left out of it."""
    root = _repo(tmp_path, _STANDING)
    (root / "core/scripts/other-tool.sh").write_text("echo o2\n", encoding="utf-8")
    if outside.startswith("ignored/"):
        (root / outside).parent.mkdir()
        (root / outside).write_text("echo y\n", encoding="utf-8")
    tri = _triage(root, tmp_path, ["core/scripts/other-tool.sh", outside], f"{TESTS}/test_w.py")
    red = tri["reds"][0]
    assert red["pre_existing"] is False
    assert outside in red["pre_existing_why"] and "outside the git tree" in red["pre_existing_why"]
    assert tri["qualifies"] is False


def test_end_to_end_a_new_untracked_file_inside_the_tree_still_qualifies(tmp_path):
    """The positive control: refusing every path git does not know yet would make
    the check above pass for the wrong reason."""
    root = _repo(tmp_path, _STANDING)
    (root / "core/scripts/other-tool.sh").write_text("echo o2\n", encoding="utf-8")
    (root / "core/scripts/new-tool.sh").write_text("echo n\n", encoding="utf-8")
    tri = _triage(root, tmp_path, ["core/scripts/other-tool.sh", "core/scripts/new-tool.sh"],
                  f"{TESTS}/test_w.py")
    assert tri["reds"][0]["pre_existing"] is True, tri["reds"][0]["pre_existing_why"]
    assert tri["qualifies"] is True, tri["reason"]


def test_outside_git_names_only_what_the_base_copy_cannot_reproduce(tmp_path):
    root = _repo(tmp_path, {**_STANDING, "core/scripts/gone-tool.sh": "echo g\n"})
    base = ST.base_commit(root, None)
    (root / "core/scripts/other-tool.sh").write_text("echo o2\n", encoding="utf-8")   # modified
    (root / "core/scripts/gone-tool.sh").unlink()                                      # deleted
    (root / "core/scripts/new-tool.sh").write_text("echo n\n", encoding="utf-8")      # untracked
    (root / "core/scripts/staged-tool.sh").write_text("echo s\n", encoding="utf-8")   # staged
    _git(root, "add", "core/scripts/staged-tool.sh")
    (root / "ignored").mkdir()
    (root / "ignored/y.sh").write_text("echo y\n", encoding="utf-8")                  # ignored
    listed = ["core/scripts/other-tool.sh", "core/scripts/gone-tool.sh",
              "core/scripts/new-tool.sh", "core/scripts/staged-tool.sh",
              "ignored/y.sh", "world/scripts/y.sh", "/etc/hostname"]
    assert ST.outside_git(root, base, listed) == ["ignored/y.sh", "world/scripts/y.sh",
                                                  "/etc/hostname"]
