"""Tests for two more holes in the FAST TIER call of run-scoped-suite --triage ().

criterion (a) of run-full-suite-after-deep-code.md accepts a FAIL whose triage
block reads FAST TIER: QUALIFIES. Two ways that call was wrong, each pinned
below by a probe that fails on the code as it stood:

  A3  a FAIL that qualifies never ran the selection's main()-style files. A PASS
      runs them by delegation to run-invisible-suites.sh, because pytest collects
      0 tests from them, and criterion (a) read the two as equal (rb-100254,
      guard-7767 case 4)
  B   change_set counted every tracked file the running loop keeps dirty
      (agents/<agent>/aspirations.jsonl, changelog.jsonl ...) as "the change". A
      test that merely names a store ('aspirations') then read as reaching the
      change and its red could never qualify: the opposite, safe direction, but
      it sends every such closure to the 3-5 h full tier (echo, g-115-13149 u7b-2)

The fix for B drops the agents namespace and nothing else. Narrowing the change
set to the runner's source prefixes would be wrong: overlay_change copies only
the change set into the A/B copy, so a changed config or skill file left out of
it is absent from the head arm too, the arms agree, and 'pre-existing' reads
true over a change that could have caused the red (guard-1901, guard-7186). The
controls below pin that direction.

Loaded by file location, as test_scoped_triage.py does, so the copy under test
is the one beside this file.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
TESTS = "core/scripts/tests"
OTHER = "core/scripts/other-tool.sh"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ST = _load("scoped_triage_gaps_under_test", "_scoped_triage.py")
RSS = _load("run_scoped_suite_gaps_under_test", "run-scoped-suite.py")


def _project(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return root


def _git(root, *args):
    subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                   cwd=root, check=True, capture_output=True)


def _head(root):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                          text=True).stdout.strip()


# ── B: the loop's own dirty stores are not the change ───────────────────────

STORE = "agents/agent-a/aspirations.jsonl"
LOOK_ALIKE = "docs/aspirations.jsonl"


@pytest.fixture
def repo(tmp_path):
    """A repo whose one standing red sits beside an autouse fixture that names
    two store file names, as the real conftest does, with stores tracked inside and
    outside the agents namespace. A non-Python file is reached only through a string
    holding its own file name (g-115-14347), so the fixture names the stores that way."""
    root = _project(tmp_path / "repo", {
        "pytest.ini": "[pytest]\naddopts = -q\n",
        ".gitignore": "__pycache__/\n",
        "core/scripts/widget-tool.sh": "echo v1\n",
        OTHER: "echo o1\n",
        "core/scripts/agents/widget.py": "V = 1\n",
        STORE: '{"n": 1}\n',
        "agents/agent-a/changelog.jsonl": '{"n": 1}\n',
        LOOK_ALIKE: '{"n": 1}\n',
        f"{TESTS}/conftest.py": '''
            import pytest


            @pytest.fixture(autouse=True)
            def _store_names(monkeypatch):
                monkeypatch.setenv("STORE_NAMES", "aspirations.jsonl,changelog.jsonl")
        ''',
        f"{TESTS}/test_w.py": '''
            def test_standing_red():
                assert {"k": 1}["k"] == 2
        '''})
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _dirty(root, rel):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write('{"n": 2}\n')


def test_the_agents_namespace_is_not_the_change_and_nothing_else_leaves_it(repo):
    """Negative control: the stores the loop keeps dirty, tracked and untracked,
    leave the set. Positive controls: a dirty source file, a dirty config at the
    root, a dirty skill file, a same-named store outside the namespace, a look-alike
    directory and a nested 'agents' directory all stay."""
    (repo / OTHER).write_text("echo o2\n", encoding="utf-8")
    (repo / "pytest.ini").write_text("[pytest]\naddopts = -q\n# edited\n", encoding="utf-8")
    (repo / ".claude/skills/x").mkdir(parents=True)
    (repo / ".claude/skills/x/SKILL.md").write_text("new\n", encoding="utf-8")
    (repo / "agentsmith").mkdir()
    (repo / "agentsmith/tool.py").write_text("V = 1\n", encoding="utf-8")
    (repo / "core/scripts/agents/widget.py").write_text("V = 2\n", encoding="utf-8")
    for rel in (STORE, "agents/agent-a/changelog.jsonl", LOOK_ALIKE,
                "agents/agent-a/journal/2026-10-28.md"):
        _dirty(repo, rel)
    got = ST.change_set(repo, _head(repo), ())
    assert sorted(got) == sorted([
        OTHER, "pytest.ini", ".claude/skills/x/SKILL.md", "agentsmith/tool.py",
        "core/scripts/agents/widget.py", LOOK_ALIKE])


def test_a_path_the_runner_lists_stays_in_the_set_even_inside_the_namespace(repo):
    """The runner's own list is the change by definition: only what git adds on
    top of it is filtered."""
    assert ST.change_set(repo, _head(repo), [STORE]) == [STORE]


def test_with_no_agents_parent_dir_nothing_is_taken_for_the_loops_state(repo, monkeypatch):
    """If agent dirs ever live at the root, 'the namespace' names no prefix: the
    filter turns itself off and the set stays wide, the safe direction."""
    monkeypatch.setattr(ST._paths, "AGENTS_PARENT_DIR", "")
    _dirty(repo, STORE)
    assert ST.change_set(repo, _head(repo), ()) == [STORE]


def _owned_by_everyone():
    class _Rfs:
        _UNSEARCHED_STATUSES = []
        OWNER_NOT_SELECTABLE = {}

        def _read_open_queues(self, root):
            return [[{"goal_id": "g-1"}]], []

        def _owning_goals(self, path, root, tests=(), queues=None):
            return [("g-115-9", "pending", "t", "exact")], 5
    return _Rfs()


def _triage(repo, work):
    xml = work / "scoped.xml"
    log = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rfEs", f"--junitxml={xml}",
                          f"{TESTS}/test_w.py"], cwd=repo, capture_output=True, text=True).stdout
    return ST.triage(repo, log, xml, [OTHER], None, RSS._variants, work, 300,
                     rfs=_owned_by_everyone())


@pytest.mark.parametrize("dirty, qualifies", [
    (STORE, True),        # the loop's own store: not the change
    (LOOK_ALIKE, False),  # the same name outside the namespace: still the change
])
def test_end_to_end_a_dirty_store_beside_a_qualifying_red(repo, tmp_path, dirty, qualifies):
    (repo / OTHER).write_text("echo o2\n", encoding="utf-8")
    _dirty(repo, dirty)
    _dirty(repo, "agents/agent-a/journal/2026-10-28.md")
    tri = _triage(repo, tmp_path)
    red = tri["reds"][0]
    assert red["nodeid"] == f"{TESTS}/test_w.py::test_standing_red"
    assert red["pre_existing"] is True, red["pre_existing_why"]
    assert tri["qualifies"] is qualifies, tri["reason"]
    if qualifies:
        assert tri["change_set"] == [OTHER] and red["references"] is None
        assert "QUALIFIES" in "\n".join(ST.format_block(tri))
    else:
        assert dirty in tri["change_set"]
        assert dirty in red["references"] and "names 'aspirations.jsonl'" in red["references"]
        assert "DOES NOT QUALIFY" in "\n".join(ST.format_block(tri))


# ── A3: a FAIL that qualifies has run the selection's main()-style files ────

@functools.lru_cache(maxsize=1)
def _a_main_style_test_file():
    for p in sorted((SCRIPTS / "tests").glob("test_*.py")):
        if RSS._zero_test_files([p]):
            return p
    raise AssertionError("no main()-style file in core/scripts/tests: the selection cannot be built")


def _qualifying(*a):
    return {"qualifies": True, "reason": "all 1 red(s) are pre-existing, owned and outside the change",
            "problem": None, "base": "abc", "reds": [], "elapsed_s": 1.0}


def _not_qualifying(*a):
    return dict(_qualifying(), qualifies=False, reason="1 of 1 red(s) fail a condition")


class _Delegation:
    def __init__(self, rc=0, out="invisible-suites: 1/1 files passed", boom=None):
        self.rc, self.out, self.boom, self.calls = rc, out, boom, []

    def __call__(self, zero_files, timeout):
        self.calls.append((list(zero_files), timeout))
        if self.boom:
            raise self.boom
        return self.rc, self.out


@pytest.fixture
def selected(monkeypatch):
    """A selection of two files whose pytest half FAILs: one main()-style (the
    return value) and this file, which pytest collects and the runner must not
    hand to the invisible runner."""
    zero = _a_main_style_test_file()
    monkeypatch.setattr(RSS, "_testpaths", lambda: [zero.parent])
    monkeypatch.setattr(RSS, "_index_tests", lambda roots: {
        zero: "runs widget-tool.sh", Path(__file__).resolve(): "runs widget-tool.sh"})
    monkeypatch.setattr(RSS, "run_pytest",
                        lambda files, log_path, timeout: (1, "FAILED x.py::test_a - boom"))
    # The runner names files with forward slashes on every OS (as_posix() is str() off Windows).
    return zero.relative_to(RSS.PROJECT_ROOT).as_posix()


def _run(monkeypatch, capsys, *extra):
    monkeypatch.setattr(sys, "argv", ["run-scoped-suite.py", "--changed",
                                      "core/scripts/widget-tool.sh", *extra])
    rc = RSS.main()
    return rc, capsys.readouterr().out


def test_a_qualifying_fail_runs_the_main_style_files_and_stays_qualified_when_they_pass(
        selected, monkeypatch, capsys):
    spy = _Delegation(0, "invisible-suites: 1/1 files passed")
    monkeypatch.setattr(RSS, "_triage_fail", _qualifying)
    monkeypatch.setattr(RSS, "run_invisible_delegation", spy)
    rc, out = _run(monkeypatch, capsys, "--json", "--triage")
    got = json.loads(out)
    assert rc == 1 and got["verdict"] == "FAIL", "the tests did fail: the verdict says so"
    assert spy.calls == [([selected], 1800)], "the runner is handed exactly the zero-test files"
    assert got["zero_test_delegated"] is True
    assert got["zero_test_result"] == "invisible-suites: 1/1 files passed"
    assert got["triage"]["qualifies"] is True
    assert "main()-style" in got["triage"]["reason"] and selected in got["triage"]["reason"]


@pytest.mark.parametrize("delegation, why", [
    (_Delegation(1, "FAIL(rc=1) x"), "FAILED run-invisible-suites.sh"),
    (_Delegation(2, "REFUSED: no agent binding"), "NOT RUN"),
    (_Delegation(boom=subprocess.TimeoutExpired(cmd="delegation", timeout=1800)), "timed out"),
])
def test_a_main_style_file_that_is_red_or_did_not_run_denies_the_fast_tier(
        selected, monkeypatch, capsys, delegation, why):
    monkeypatch.setattr(RSS, "_triage_fail", _qualifying)
    monkeypatch.setattr(RSS, "run_invisible_delegation", delegation)
    rc, out = _run(monkeypatch, capsys, "--triage")
    assert rc == 1 and "VERDICT: FAIL" in out
    assert "FAST TIER: DOES NOT QUALIFY" in out and "FAST TIER: QUALIFIES" not in out
    block = out[out.index("FAST TIER:"):]
    assert selected in block and why in block
    assert "full tier is owed" in block


def test_a_fail_that_does_not_qualify_does_not_pay_for_the_delegation(selected, monkeypatch, capsys):
    """Control: the run is owed only to a FAIL that would otherwise qualify."""
    spy = _Delegation()
    monkeypatch.setattr(RSS, "_triage_fail", _not_qualifying)
    monkeypatch.setattr(RSS, "run_invisible_delegation", spy)
    _, out = _run(monkeypatch, capsys, "--json", "--triage")
    got = json.loads(out)
    assert spy.calls == [] and "zero_test_delegated" not in got
    assert got["triage"]["qualifies"] is False


def test_without_triage_the_fail_runs_no_delegation(selected, monkeypatch, capsys):
    """Control: the delegation belongs to the triage, not to every FAIL."""
    spy = _Delegation()
    monkeypatch.setattr(RSS, "run_invisible_delegation", spy)
    _, out = _run(monkeypatch, capsys, "--json")
    assert spy.calls == [] and "triage" not in json.loads(out)


def test_a_selection_with_no_main_style_file_is_left_alone(monkeypatch, capsys):
    """Control: nothing to delegate means the triage verdict stands as it was."""
    plain = Path(__file__).resolve()
    assert RSS._zero_test_files([plain]) == [], "this file must be collectable"
    monkeypatch.setattr(RSS, "_testpaths", lambda: [plain.parent])
    monkeypatch.setattr(RSS, "_index_tests", lambda roots: {plain: "runs widget-tool.sh"})
    monkeypatch.setattr(RSS, "run_pytest", lambda files, log_path, timeout: (1, "FAILED x - boom"))
    spy = _Delegation()
    monkeypatch.setattr(RSS, "_triage_fail", _qualifying)
    monkeypatch.setattr(RSS, "run_invisible_delegation", spy)
    _, out = _run(monkeypatch, capsys, "--json", "--triage")
    got = json.loads(out)
    assert spy.calls == [] and "zero_test_delegated" not in got
    assert got["triage"]["qualifies"] is True
    assert got["triage"]["reason"] == _qualifying()["reason"]
