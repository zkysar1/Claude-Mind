"""Tests for core/scripts/run-scoped-suite.py — the impact-scoped verification tier.

The property under test that matters most is the TRI-STATE contract: an empty
selection must NEVER return PASS. Measured 2026-09-10 over 14 real source-touching
commits, 3 selected zero tests, so a runner that printed green on an empty
selection would have manufactured confidence on 21% of real changes (g-115-9602).

The module name is hyphenated, so it loads by file location rather than import.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = PROJECT_ROOT / "core" / "scripts" / "run-scoped-suite.py"
WRAPPER_PATH = PROJECT_ROOT / "core" / "scripts" / "run-scoped-suite.sh"


def _load():
    spec = importlib.util.spec_from_file_location("run_scoped_suite", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mod():
    return _load()


def test_module_and_wrapper_exist():
    assert MODULE_PATH.is_file(), MODULE_PATH
    assert WRAPPER_PATH.is_file(), WRAPPER_PATH


def test_variants_normalises_underscore_dash_and_py_sh_siblings(mod):
    names, stem = mod._variants("core/scripts/dependency-timeout-check.py")
    assert stem == "dependency_timeout_check"
    # both the .sh sibling and the underscore form must be candidates, because
    # tests invoke wrappers by path string rather than importing them
    assert "dependency-timeout-check.sh" in names
    assert "dependency-timeout-check.py" in names
    assert "dependency_timeout_check.py" in names


def test_select_maps_a_source_file_to_a_test_that_names_it(mod):
    idx = {
        Path("t/test_alpha.py"): "subprocess.run(['bash', 'core/scripts/foo-bar.sh'])",
        Path("t/test_beta.py"): "nothing relevant here",
    }
    per_file, unmapped = mod.select(["core/scripts/foo-bar.py"], idx)
    assert per_file["core/scripts/foo-bar.py"] == {Path("t/test_alpha.py")}
    assert unmapped == []


def test_select_maps_by_module_import(mod):
    idx = {Path("t/test_gamma.py"): "from foo_bar import thing\n"}
    per_file, unmapped = mod.select(["core/scripts/foo_bar.py"], idx)
    assert per_file["core/scripts/foo_bar.py"] == {Path("t/test_gamma.py")}
    assert unmapped == []


def test_select_maps_by_test_filename_convention(mod):
    idx = {Path("t/test_foo_bar.py"): "unrelated body"}
    per_file, unmapped = mod.select(["core/scripts/foo-bar.py"], idx)
    assert per_file["core/scripts/foo-bar.py"] == {Path("t/test_foo_bar.py")}


@pytest.mark.parametrize("text", [
    pytest.param('gs = importlib.import_module("foo-bar")', id="import_module"),
    pytest.param("gs = importlib.import_module(\n    'foo-bar'\n)", id="split-call"),
    pytest.param('gs = __import__("foo-bar")', id="dunder-import"),
    pytest.param('lane = _load("foo-bar", env)', id="helper"),
    pytest.param('for name in ("other", "foo-bar"):\n    _wrapper(name)', id="name-list"),
])
def test_select_maps_a_hyphen_module_loaded_by_name(mod, text):
    # : no import statement can name a hyphen module, so a test that loads
    # it by name matched none of rules (a) to (c) and was silently left out.
    idx = {Path("t/test_x.py"): text, Path("t/test_y.py"): "unrelated"}
    per_file, unmapped = mod.select(["core/scripts/foo-bar.py"], idx)
    assert per_file["core/scripts/foo-bar.py"] == {Path("t/test_x.py")}
    assert unmapped == []


@pytest.mark.parametrize("text", [
    pytest.param('assert out == "foo-bar-baz"', id="longer-name"),
    pytest.param('"""see the foo-bar notes"""', id="in-prose"),
    pytest.param('importlib.import_module("foo-barista")', id="other-module"),
])
def test_select_by_name_needs_the_whole_name(mod, text):
    idx = {Path("t/test_x.py"): text}
    per_file, unmapped = mod.select(["core/scripts/foo-bar.py"], idx)
    assert per_file["core/scripts/foo-bar.py"] == set()
    assert unmapped == ["core/scripts/foo-bar.py"]


def test_select_matches_an_underscore_module_by_name_only_in_a_load_call(mod):
    idx = {Path("t/test_x.py"): 'm = importlib.import_module("foo_bar")',
           Path("t/test_y.py"): 'record = {"kind": "foo_bar"}'}
    per_file, _ = mod.select(["core/scripts/foo_bar.py"], idx)
    assert per_file["core/scripts/foo_bar.py"] == {Path("t/test_x.py")}


@pytest.mark.parametrize("text", [
    pytest.param("from pkg.sub.foo_bar import thing\n", id="from-dotted-module"),
    pytest.param("import pkg.sub.foo_bar as fb\n", id="import-dotted-module"),
    pytest.param("def t():\n    from pkg.sub.foo_bar import thing\n", id="indented"),
    pytest.param("from pkg.sub import foo_bar\n", id="from-package-import"),
    pytest.param("from pkg.sub import other, foo_bar as fb\n", id="package-import-list"),
    pytest.param("from pkg.sub import (\n    other,\n    foo_bar,\n)\n",
                 id="package-import-parens"),
    pytest.param('m = importlib.import_module("pkg.sub.foo_bar")', id="import-module-dotted"),
])
def test_select_maps_a_module_reached_by_its_dotted_package_path(mod, text):
    # : a change to a package module selected none of the 8 test files
    # that reach it only these ways, the test file of the changed function among them.
    idx = {Path("t/test_x.py"): text, Path("t/test_y.py"): "unrelated"}
    per_file, unmapped = mod.select(["mind_api/src/foo_bar.py"], idx)
    assert per_file["mind_api/src/foo_bar.py"] == {Path("t/test_x.py")}
    assert unmapped == []


@pytest.mark.parametrize("text", [
    pytest.param("from pkg.sub.foo_bar_baz import thing\n", id="longer-module"),
    pytest.param("from pkg.sub import foo_bar_baz\n", id="longer-listed-name"),
    pytest.param("from pkg.sub import (\n    other,\n)\nfoo_bar = 1\n", id="after-the-parens"),
    pytest.param("from pkg.sub import other\nfoo_bar = 1\n", id="next-line"),
    pytest.param('m = importlib.import_module("pkg.sub.foo_bar_baz")', id="longer-dotted-load"),
])
def test_select_by_dotted_package_path_needs_the_whole_module_name(mod, text):
    idx = {Path("t/test_x.py"): text}
    per_file, unmapped = mod.select(["mind_api/src/foo_bar.py"], idx)
    assert per_file["mind_api/src/foo_bar.py"] == set()
    assert unmapped == ["mind_api/src/foo_bar.py"]


def test_select_reports_unmapped_when_nothing_references_the_file(mod):
    """The load-bearing case: an unreferenced file must surface, not vanish."""
    idx = {Path("t/test_alpha.py"): "totally unrelated"}
    per_file, unmapped = mod.select(["core/scripts/never-referenced.py"], idx)
    assert per_file["core/scripts/never-referenced.py"] == set()
    assert unmapped == ["core/scripts/never-referenced.py"]


def test_discover_changed_leaves_out_only_files_no_test_is_about(mod, monkeypatch):
    """main() names what it drops from this list, so the config file and CLAUDE.md stay in it ()."""
    monkeypatch.setattr(mod, "_git", lambda args: (
        " M CLAUDE.md\n"
        " M agents/a/journal.jsonl\n"              # an agent's own file, left out
        " M core/config/aspirations.yaml\n"
        " M core/scripts/foo.py\n"
        " M core/scripts/tests/_kit.py\n"
        "?? core/scripts/tests/test_foo.py\n"
        " M docs/readme.md\n"                      # under no reported root, left out
        " M docs/kit/test_kit.py\n"                # a test, wherever it stands
        " M mind_api/src/bar.py\n"
    ))
    assert mod.discover_changed(None) == [
        "CLAUDE.md", "core/config/aspirations.yaml", "core/scripts/foo.py", "core/scripts/tests/_kit.py",
        "core/scripts/tests/test_foo.py", "docs/kit/test_kit.py", "mind_api/src/bar.py"]


def test_discover_changed_keeps_a_git_hook(mod, monkeypatch):
    monkeypatch.setattr(mod, "_git", lambda args: (
        " M core/githooks/pre-push\n"
        " M core/githooks.md\n"                     # beside the directory, not in it
    ))
    assert [f for f in mod.discover_changed(None) if mod._is_source(f)] == ["core/githooks/pre-push"]


def test_discover_changed_handles_renames(mod, monkeypatch):
    monkeypatch.setattr(mod, "_git", lambda args: "R  core/scripts/old.py -> core/scripts/new.py\n")
    assert mod.discover_changed(None) == ["core/scripts/new.py"]


def test_testpaths_are_read_from_pytest_ini(mod):
    roots = mod._testpaths()
    names = {r.name for r in roots}
    # pytest.ini is the single source of truth; a new tree joins by being declared
    # there. Hardcoding here would re-create the drift that hid 1,448 tests.
    assert "tests" in names or "gates" in names
    assert all(r.is_dir() for r in roots)


def test_log_dir_is_outside_the_repo(mod):
    """guard-3375: a runner that writes near a Body's working memory destroys it
    (measured 166,024 B -> 8,705 B). This tier must write nowhere near the tree."""
    d = mod._log_dir("echo")
    assert PROJECT_ROOT not in d.parents and d != PROJECT_ROOT
    assert "agents" not in d.parts


# ── The tri-state contract, exercised through the real CLI ────────────────────

def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(MODULE_PATH), *args],
        cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=300,
    )


def test_empty_selection_is_inconclusive_not_pass():
    """A change with no test that references it returns 2 (INCONCLUSIVE) and NEVER
    0 — UNLESS the change sits under a scanner root, where the tree-scanner set
    (g-306-811) is added and the selection is non-empty by design.

    The probe name is generated, not literal, because the map is TEXTUAL: a test
    file that merely MENTIONS a path is selected for it, and a literal name here
    would appear in this very file and self-match (it did — the first version of
    this test selected 1 of 1443 and returned 0). That over-selection is the safe
    direction and is by design; it is only a problem for a test of the selector.
    """
    import uuid
    # core/config/ is NOT a scanner root, so the empty-selection contract holds.
    probe = f"core/config/zz-{uuid.uuid4().hex}.yaml"
    r = _run_cli("--changed", probe, "--list-only")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "INCONCLUSIVE" in r.stdout


def test_a_source_change_under_a_scanner_root_is_not_empty():
    """ outcome 1: a change to one core script lists the whole-tree
    scanner set, so the selection is NON-EMPTY and the run is not silent about
    the scanners. This is the behaviour the old empty-selection contract missed:
    a core-script change that named no test used to read INCONCLUSIVE, hiding the
    scanners; now the set is added and the verdict reports its count."""
    import json
    import uuid
    probe = f"core/scripts/zz-{uuid.uuid4().hex}.py"
    r = _run_cli("--changed", probe, "--list-only", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    payload = json.loads(r.stdout)
    assert payload["tree_scanner_count"] > 0, payload
    # The two seeded scanners must be in the reported set.
    scanners = payload["tree_scanners"]
    assert "core/scripts/tests/test_no_import_time_clock_read.py" in scanners, scanners
    assert "core/scripts/tests/test_daemon_import_surface.py" in scanners, scanners


def test_no_changed_source_file_is_inconclusive():
    r = _run_cli("--changed", "core/config/aspirations.yaml", "--list-only")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "INCONCLUSIVE" in r.stdout


def test_changed_and_since_are_mutually_exclusive():
    r = _run_cli("--changed", "core/scripts/foo.py", "--since", "HEAD~1")
    assert r.returncode == 3


def test_json_output_carries_the_population_control():
    """Every count is reported beside the corpus size it came from (guard-2298)."""
    import json
    r = _run_cli("--changed", "core/scripts/dependency-timeout-check.py",
                 "--list-only", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    payload = json.loads(r.stdout)
    assert payload["corpus_count"] > 0
    assert payload["selected_count"] > 0
    assert payload["selected_share_pct"] == pytest.approx(
        100.0 * payload["selected_count"] / payload["corpus_count"], abs=0.01)


# ── The PASS path, exercised for real ─────────────────────────────────────────
#
# Every other CLI test above stops at --list-only or at an argument error, so
# until 2026-09-10 nothing in this file ever ran pytest through the tier: the
# one verdict the tier exists to produce — 0/PASS — was covered only by
# hand-runs (sq-019, ). An untested PASS is the worst gap this file
# could carry, because PASS is what licenses skipping the full suite.
#
# It runs in a repository of its own (_repo_with_runner), never in this one: here a
# source change also brings every tree scanner, so the case took 589 s on a busy
# machine, the 600 s watchdog of pytest.ini then ended the whole file with it, and
# the run could pick THIS file and re-enter itself (, 2026-12-26).


def test_pass_path_runs_pytest_for_real_and_returns_zero(tmp_path):
    root = _repo_with_runner(tmp_path, {
        "core/scripts/zz_mod.py": "VALUE = 1\n",
        "core/scripts/tests/test_zz_mod.py": "def test_zz_mod():\n    assert True\n",
    })
    r = subprocess.run(
        [sys.executable, str(root / "core/scripts/run-scoped-suite.py"),
         "--changed", "core/scripts/zz_mod.py"],
        cwd=root, capture_output=True, text=True, timeout=300,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "VERDICT: PASS" in r.stdout
    # a PASS must never be reachable on an empty selection — the tri-state's
    # whole point; assert the selection was non-empty in the same breath.
    # The empty-selection verdict prints "selection is EMPTY" and never
    # "0 test file(s) selected", so a guard on that phrase could not fail. The
    # check is positive instead: the verdict names a count of at least one
    # file, read as a whole number so "10 test file(s) selected" is ten, not a
    # contained "0" (, measured 2026-12-17).
    assert "selection is EMPTY" not in r.stdout, r.stdout
    assert re.search(r"(?<!\d)[1-9]\d* test file\(s\) selected", r.stdout), r.stdout


# ──  F3: the filter's removals are REPORTED, not silent ──────────────
# What was wrong is that a caller saw only `changed_count: 0` and an INCONCLUSIVE
# reading "no changed source file found", which asserts the caller changed nothing
# when the truth is the runner discarded everything it was handed. Same
# silent-signal class the parent goal audits (guard-1760: a runner reports what it
# RAN, never what it declined to look at). An edited test file is not among the
# removals any more: it runs itself (the last section of this file).

A_HELPER = "core/scripts/tests/conftest.py"   # beside the tests, and no test itself


def test_a_supplied_helper_is_reported_as_dropped_not_as_nothing_changed():
    import json
    r = _run_cli("--changed", A_HELPER, "--list-only", "--json")
    assert r.returncode == 2, r.stdout + r.stderr
    payload = json.loads(r.stdout)
    assert payload["changed_count"] == 0
    assert payload["dropped_count"] == 1
    assert payload["dropped_inputs"] == [A_HELPER]
    # The reason must say what happened, not merely that nothing was found.
    assert "DROPPED" in payload["reason"]
    assert A_HELPER in payload["reason"]
    assert "/tests/" in payload["reason"], (
        "the reason must NAME the filter that removed the path, or the caller "
        "cannot tell a dropped input from an absent one")


def test_a_real_source_file_is_not_dropped_positive_control():
    """The drop pin must be able to fail in BOTH directions.

    A generated name is used for the same reason the empty-selection test uses
    one: the selection map is TEXTUAL, so a literal source path written here
    would self-match this very file. The generated path is a legitimate source
    path (prefix + suffix, no '/tests/' segment), so it must survive the filter
    — dropped_count 0 beside changed_count 1. Under a scanner root (g-306-811)
    the tree-scanner set makes the selection non-empty, so the verdict is the
    LIST_ONLY/PASS shape rather than INCONCLUSIVE; the drop contract is what this
    test pins, and that contract holds either way.
    """
    import json
    import uuid
    probe = f"core/scripts/zz-{uuid.uuid4().hex}.py"
    r = _run_cli("--changed", probe, "--list-only", "--json")
    assert r.returncode in (0, 2), r.stdout + r.stderr
    payload = json.loads(r.stdout)
    assert payload["dropped_count"] == 0, (
        "a valid source path must never be reported as dropped")
    assert payload["changed_count"] == 1
    assert payload["dropped_inputs"] == []


def test_a_git_hook_selects_the_tests_that_name_it():
    """: a hook has no suffix and sits outside the source roots, so it was
    dropped, the tier read INCONCLUSIVE, and every hook change owed the full suite."""
    import json
    hook = "core/githooks/post-merge"
    r = _run_cli("--changed", hook, "--list-only", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    payload = json.loads(r.stdout)
    assert payload["changed_files"] == [hook]
    assert payload["dropped_inputs"] == []
    assert payload["unmapped_files"] == []
    assert "test_githooks_linked_worktree_skip.py" in {Path(p).name for p in payload["selected"]}


def test_a_git_hook_no_test_names_stays_inconclusive():
    """Generated, because the map is textual: a literal name would match this file."""
    import json
    import uuid
    hook = f"core/githooks/zz-{uuid.uuid4().hex}"
    r = _run_cli("--changed", hook, "--list-only", "--json")
    assert r.returncode == 2, r.stdout + r.stderr
    payload = json.loads(r.stdout)
    assert payload["verdict"] == "INCONCLUSIVE"
    assert payload["unmapped_files"] == [hook]
    assert payload["dropped_inputs"] == []


def test_kept_and_dropped_reconcile_against_the_supplied_list():
    """changed_count + dropped_count == what the caller passed.

    Without this the two counts can drift apart silently and a caller auditing
    its own inputs would have no way to notice a third, unreported outcome.
    """
    import json
    import uuid
    kept = f"core/scripts/zz-{uuid.uuid4().hex}.py"
    supplied = [kept, A_HELPER, "CLAUDE.md"]
    r = _run_cli("--changed", *supplied, "--list-only", "--json")
    payload = json.loads(r.stdout)
    assert payload["changed_count"] + payload["dropped_count"] == len(supplied)
    assert payload["dropped_count"] == 2
    assert "CLAUDE.md" in payload["dropped_inputs"]


def test_human_readable_output_separates_dropped_from_unmapped():
    """DROPPED and UNMAPPED are different findings and must not share a line.

    UNMAPPED means 'this file survived the filter and no test references it' —
    a coverage finding. DROPPED means 'this file never reached selection at
    all'. Collapsing them would re-hide exactly what this change exposes.
    """
    import uuid
    kept = f"core/scripts/zz-{uuid.uuid4().hex}.py"
    r = _run_cli("--changed", kept, A_HELPER, "--list-only")
    out = r.stdout
    assert "DROPPED before selection" in out
    assert A_HELPER in out.split("DROPPED before selection")[1]


def test_unmapped_can_never_contain_a_dropped_path(mod):
    """The comment above SOURCE_PREFIXES claimed the opposite until 2026-09-13.

    select() is only ever handed the SURVIVORS, so a path outside the source
    prefixes cannot appear in `unmapped`. Pinned at the unit level because the
    claim was a comment, and a comment that contradicts its code is the exact
    silent signal this goal audits.
    """
    idx = {Path("core/scripts/tests/test_zzz.py"): "nothing references anything"}
    per_file, unmapped = mod.select(["CLAUDE.md"], idx)
    # select() does not filter — main() does — so this proves the ORDER matters:
    # handed a non-source path directly, select() reports it unmapped, which is
    # precisely why main() must record its own drops separately.
    assert unmapped == ["CLAUDE.md"]
    assert per_file["CLAUDE.md"] == set()


# ── : a REPEATED --changed must accumulate, not keep the last ──────
# `--changed` was declared nargs='+' with argparse's default store action, so
# `--changed A --changed B --changed C` REPLACED the list on every repeat and
# only C reached selection (measured 2026-09-24: "every one of the 1 supplied
# path(s)" for three). Had C been a mappable source file the tier would have
# printed VERDICT PASS over one of three changed files — a false fast-tier
# closure (guard-7376). action='extend' keeps the one-flag `--changed a b c` form.

def test_repeated_changed_flags_accumulate_every_path():
    """Both forms must hand select() the SAME paths, and every one must reach it.

    Asserting on the parser alone would not do: a flag the parser accepts is not
    a flag the script wires (guard-3893). The probe paths are generated names no
    test references, so the proof that each one REACHED selection is that
    select() reports it in unmapped_files. The helper keeps the kept/dropped
    reconciliation honest across repeats.
    """
    import json
    import uuid
    a = f"core/scripts/zz-{uuid.uuid4().hex}.py"
    b = f"core/scripts/zz-{uuid.uuid4().hex}.py"

    repeated = _run_cli("--changed", a, "--changed", b, "--changed", A_HELPER,
                        "--list-only", "--json")
    single = _run_cli("--changed", a, b, A_HELPER, "--list-only", "--json")
    for r in (repeated, single):
        # The probes are core/scripts paths (a scanner root), so under 
        # the tree-scanner set makes the selection non-empty and the verdict is
        # LIST_ONLY (rc 0) rather than the old empty-selection INCONCLUSIVE (rc 2).
        # This test pins ACCUMULATION, not the empty contract: both forms must
        # carry the same three paths and report both probes unmapped.
        assert r.returncode in (0, 2), r.stdout + r.stderr
    got, want = json.loads(repeated.stdout), json.loads(single.stdout)

    assert got["changed_files"] == [a, b], got["changed_files"]
    assert got["dropped_inputs"] == [A_HELPER]
    assert got["changed_count"] + got["dropped_count"] == 3
    assert got["unmapped_files"] == [a, b]
    # the repeated form must be indistinguishable from the one-flag form
    for key in ("changed_files", "dropped_inputs", "unmapped_files"):
        assert got[key] == want[key], key


def test_zero_test_files_flags_main_style_only(mod, tmp_path):
    """: pytest collects nothing from a main()-style file."""
    main_style = tmp_path / "test_main_style.py"
    main_style.write_text("def main():\n    assert True\n\nif __name__ == '__main__':\n    main()\n")
    plain = tmp_path / "test_plain.py"
    plain.write_text("def test_ok():\n    assert True\n")
    klass = tmp_path / "test_klass.py"
    klass.write_text("class TestThing:\n    def test_ok(self):\n        assert True\n")
    # pytest collects a unittest.TestCase subclass whatever its name.
    unit = tmp_path / "test_unit.py"
    unit.write_text("import unittest\n\nclass Advisory(unittest.TestCase):\n"
                    "    def test_ok(self):\n        self.assertTrue(True)\n")
    assert mod._zero_test_files([main_style, plain, klass, unit]) == [str(main_style)]


# ──  outcome 2: zero-test files are EXECUTED, not named ────────────
#  first made this tier NAME the main()-style files a green run
# could not execute (PASS_WITH_GAPS). Outcome 2 closes the gap properly: the
# green pytest half is EXTENDED with a delegation to run-invisible-suites.sh
# --files — the only runner that can execute a zero-test file. The old pin
# below was rewritten 2026-09-27: it asserted the gap the delegation removes.
# run_pytest is monkeypatched so these pins never re-enter the real tier
# (this file names capability-gate.py's selection, so a nested run would
# select THIS file — the recursion guard the real PASS-path test documents).

def _zero_selection_argv(target="core/scripts/capability-gate.py"):
    return ["run-scoped-suite.py", "--changed", target, "--json"]


def test_zero_test_files_are_delegated_not_left_as_a_gap(mod, monkeypatch, capsys):
    """A green run whose selection includes main()-style files delegates them
    to the invisible runner and reports PASS when the delegation is green."""
    import json
    monkeypatch.setattr(mod, "run_pytest", lambda files, log_path, timeout: (0, ""))
    monkeypatch.setattr(mod, "run_invisible_delegation",
                        lambda zero_files, timeout: (0, "invisible-suites: 6/6 files passed"))
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["verdict"] == "PASS", out["verdict"]
    assert out["zero_test_delegated"] is True
    assert "core/scripts/tests/test_layer_d_telemetry.py" in out["zero_test_files"]
    assert "delegated to run-invisible-suites.sh" in out["reason"]


def test_zero_test_delegation_failure_fails_the_tier(mod, monkeypatch, capsys):
    """A RED main()-style file in the selection must not read as pass."""
    import json
    monkeypatch.setattr(mod, "run_pytest", lambda files, log_path, timeout: (0, ""))
    monkeypatch.setattr(mod, "run_invisible_delegation",
                        lambda zero_files, timeout: (1, "FAIL(rc=1) test_layer_d_telemetry.py"))
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["verdict"] == "FAIL", out["verdict"]
    assert "invisible delegation FAILED" in out["reason"]


def test_zero_test_delegation_refusal_is_inconclusive_not_pass(mod, monkeypatch, capsys):
    """An unbound / missing-path delegation REFUSES (runner exit 2) — 'did not
    run' must not read as pass (silent-signal class, guard-1760)."""
    import json
    monkeypatch.setattr(mod, "run_pytest", lambda files, log_path, timeout: (0, ""))
    monkeypatch.setattr(mod, "run_invisible_delegation",
                        lambda zero_files, timeout: (2, "invisible-suites: --files REFUSED — no resolvable agent binding"))
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["verdict"] == "INCONCLUSIVE", out["verdict"]
    assert "REFUSED" in out["reason"]
    assert "did not run" in out["reason"] or "must not read as pass" in out["reason"]


def test_zero_test_delegation_timeout_is_inconclusive(mod, monkeypatch, capsys):
    import json
    monkeypatch.setattr(mod, "run_pytest", lambda files, log_path, timeout: (0, ""))

    def _hang(zero_files, timeout):
        raise subprocess.TimeoutExpired(cmd="delegation", timeout=timeout)
    monkeypatch.setattr(mod, "run_invisible_delegation", _hang)
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["verdict"] == "INCONCLUSIVE", out["verdict"]
    assert "timed out during invisible delegation" in out["reason"]


def test_delegation_receives_exactly_the_zero_test_files(mod, monkeypatch, capsys):
    """The delegation is handed the zero-test list, not the whole selection —
    re-running pytest-collectable files through the invisible runner would
    double-run them (and its .py dispatch is `python3 file`, which imports,
    not collects)."""
    import json
    seen = {}
    monkeypatch.setattr(mod, "run_pytest", lambda files, log_path, timeout: (0, ""))

    def _capture(zero_files, timeout):
        seen["files"] = list(zero_files)
        return (0, "ok")
    monkeypatch.setattr(mod, "run_invisible_delegation", _capture)
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    mod.main()
    capsys.readouterr()
    per_file, _ = mod.select(["core/scripts/capability-gate.py"],
                             mod._index_tests(mod._testpaths()))
    assert seen["files"] == sorted(mod._zero_test_files(
        [Path(p) for p in per_file["core/scripts/capability-gate.py"]]))


# ──  outcome 3: module-level importorskip is a QUALIFICATION ──────
# Measured on the deciding box (zc-10, 2026-09-27): 12 test files gate on
# module-level `importorskip` (moto/ absent). pytest rc=0 with skips in a
# mixed selection, rc=5 when the ENTIRE selection is skipped (pre-fix: FAIL —
# the wrong direction, nothing failed, nothing ran). The qualification is
# evidence-based: it reads the run's OWN -rs summary ('could not import'),
# never the source text (the same file runs normally where the dep exists).

def test_module_skip_files_parses_rs_evidence_only(mod, tmp_path):
    """The -rs 'could not import' clause is the module-skip discriminator:
    test-level skips name no import and must NOT qualify a PASS."""
    selected = [tmp_path / "test_owncloud_backend.py",
                tmp_path / "test_layer_d_telemetry.py"]
    log = (
        "20 passed, 114 skipped in 3.2s\n"
        "SKIPPED [114] " + str(tmp_path / "test_owncloud_backend.py") +
        ":29: could not import 'boto3': No module named 'boto3'\n"
        "SKIPPED [1] " + str(tmp_path / "test_layer_d_telemetry.py") +
        ":41: linux-only feature\n"
    )
    # resolve() puts the tmp file outside PROJECT_ROOT, so the name fallback
    # applies: the module-skipped file is named, the test-level one is not.
    assert mod._module_skip_files(selected, log) == ["test_owncloud_backend.py"]


def test_module_skip_files_ignores_repo_relative_lines(mod, tmp_path):
    selected = [Path("core/scripts/tests/test_owncloud_backend.py")]
    log = ("SKIPPED [114] core/scripts/tests/test_owncloud_backend.py:29: "
           "could not import 'boto3': No module named 'boto3'\n")
    assert mod._module_skip_files(selected, log) == [
        "core/scripts/tests/test_owncloud_backend.py"]


def test_green_run_with_module_skip_is_qualified_not_bare_pass(mod, monkeypatch, capsys):
    """A green run over importorskip-gated files returns 0 but the verdict is
    PASS_WITH_SKIPS and the files are named — never a bare PASS."""
    import json
    monkeypatch.setattr(mod, "run_pytest",
                        lambda files, log_path, timeout: (0,
                            "SKIPPED [114] core/scripts/tests/test_owncloud_backend.py:29: "
                            "could not import 'boto3': No module named 'boto3'\n"
                            "20 passed, 114 skipped in 3.2s"))
    # The selection holds main()-style files: stub their delegation, as the sibling test does, so this
    # pin never runs the real invisible runner ().
    monkeypatch.setattr(mod, "run_invisible_delegation",
                        lambda zero_files, timeout: (0, "invisible-suites: 6/6 files passed"))
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    assert out["verdict"] == "PASS_WITH_SKIPS", out["verdict"]
    assert out["skipped_module_files"] == [
        "core/scripts/tests/test_owncloud_backend.py"]
    assert "QUALIFIED" in out["reason"]


def test_pytest_rc5_all_module_skip_is_inconclusive_not_fail(mod, monkeypatch, capsys):
    """pytest exit 5 = no tests ran. Pre-fix this fell through to FAIL — the
    wrong direction: nothing FAILED, nothing RAN (measured zc-10 2026-09-27)."""
    import json
    monkeypatch.setattr(mod, "run_pytest",
                        lambda files, log_path, timeout: (5,
                            "SKIPPED [114] core/scripts/tests/test_owncloud_backend.py:29: "
                            "could not import 'boto3': No module named 'boto3'\n"
                            "1 skipped in 0.1s"))
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["verdict"] == "INCONCLUSIVE", out["verdict"]
    assert "ran 0 tests" in out["reason"]
    assert "core/scripts/tests/test_owncloud_backend.py" in out["skipped_module_files"]


def test_pytest_rc5_without_importorskip_evidence_stays_inconclusive(mod, monkeypatch, capsys):
    """rc=5 with NO visible module-skip evidence: still 'nothing was verified',
    and the reason points at the log rather than blaming importorskip."""
    import json
    monkeypatch.setattr(mod, "run_pytest", lambda files, log_path, timeout: (5, ""))
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["verdict"] == "INCONCLUSIVE", out["verdict"]
    assert "check the log" in out["reason"]


# ── A red run whose log names a refused spawn is void (guard-7847) ────────────
# Measured 2026-11-05 (alpha, desktop-host, ): a pytest that
# outlived TaskStop failed 315 tests, 313 of them naming 3221225794. The full
# runner already calls that evidence INVALID; the scoped tier called it FAIL.

def test_a_red_run_that_names_a_refused_spawn_is_void_not_fail(mod, monkeypatch, capsys):
    import json
    monkeypatch.setattr(mod, "run_pytest", lambda files, log_path, timeout: (1,
        "FAILED core/scripts/tests/test_x.py::test_y - subprocess.CalledProcessError: "
        "Command '['git', 'init']' returned non-zero exit status 3221225794."))
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["verdict"] == "INCONCLUSIVE", out["verdict"]
    assert "refused to start a process" in out["reason"]
    assert "triage" not in out, "a void run must not be triaged"


def test_a_red_run_without_a_marker_still_fails(mod, monkeypatch, capsys):
    """Positive control: the void branch must not swallow an ordinary red."""
    import json
    monkeypatch.setattr(mod, "run_pytest", lambda files, log_path, timeout: (1,
        "FAILED core/scripts/tests/test_x.py::test_y - AssertionError: assert 1 == 2"))
    monkeypatch.setattr(sys, "argv", _zero_selection_argv())
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["verdict"] == "FAIL", out["verdict"]


def test_contention_markers_match_the_full_runner(mod):
    """One evidence rule across both tiers: a drifted copy would let one tier
    call a run void that the other calls genuine."""
    spec = importlib.util.spec_from_file_location(
        "run_full_suite_markers", PROJECT_ROOT / "core" / "scripts" / "run-full-suite.py")
    full = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(full)
    assert mod.CONTENTION_MARKERS == full.CONTENTION_MARKERS


# ── The tree-scanner set () ──────────────────────────────────────────
#
# The fast tier selects by name reference, so a test that reads the WHOLE tree at
# collection is never selected and a PASS is silent about it. The runner now reads
# a maintained `tree_scanner` pytest marker and adds the set to any selection whose
# change set holds a source file under a scanner root. These tests pin that the
# set is FOUND (marker-driven, not a name heuristic), ADDED only on a source change
# under a root, REPORTED as its own count, and that the two seeded scanners are
# actually marked.


def test_find_tree_scanners_is_marker_driven_not_a_name_heuristic(mod):
    idx = {
        Path("t/test_whole_tree.py"): "@pytest.mark.tree_scanner\ndef test_a(): pass",
        Path("t/test_pytestmark_form.py"): "pytestmark = [pytest.mark.tree_scanner]\ndef test_b(): pass",
        Path("t/test_plain.py"): "def test_c(): pass",
        Path("t/test_lookalike.py"): "# tree_scanner is a marker, not this test\ndef test_d(): pass",
    }
    found = mod._find_tree_scanners(idx)
    assert found == {Path("t/test_whole_tree.py"), Path("t/test_pytestmark_form.py")}
    # A comment mentioning the marker word is NOT a scanner: the match is on the
    # `pytest.mark.tree_scanner` call, not the bare word.
    assert Path("t/test_lookalike.py") not in found


def test_scanner_set_is_added_only_on_a_source_change_under_a_root(mod, monkeypatch, capsys):
    """A source file under a scanner root pulls the set in; a non-source change
    (dropped before selection) does not, and a source file outside the roots does
    not either. The count is reported separately from the change's own selection."""
    import json
    # Fake scanner paths must sit under PROJECT_ROOT: main() reports them
    # relative_to(PROJECT_ROOT), and a path outside it raises ValueError.
    fake = PROJECT_ROOT / "core" / "scripts" / "tests" / "test_zz_fake_scan.py"
    monkeypatch.setattr(mod, "_find_tree_scanners", lambda idx: {fake})
    monkeypatch.setattr(mod, "_testpaths", lambda: [PROJECT_ROOT / "core" / "scripts" / "tests"])
    monkeypatch.setattr(mod, "run_pytest", lambda files, log_path, timeout: (0, "1 passed"))
    monkeypatch.setattr(sys, "argv", ["run-scoped-suite", "--changed",
                                      "core/scripts/some-source.py", "--json"])
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    assert out["tree_scanner_count"] == 1, out
    assert "core/scripts/tests/test_zz_fake_scan.py" in out["tree_scanners"], out
    # The scanner is IN the selection, not just counted.
    assert "core/scripts/tests/test_zz_fake_scan.py" in out["selected"], out


def test_tree_scanner_count_is_zero_without_a_root_hit(mod, monkeypatch, capsys):
    """A change outside every scanner root reports 0 scanners even though the set
    exists in the corpus — the set is added only when a source file under a root
    is in the change set."""
    import json
    # In-repo fake path: main() serializes tree_scanners relative_to(PROJECT_ROOT)
    # even when the count is 0, so the path must sit under the repo root.
    fake = PROJECT_ROOT / "core" / "scripts" / "tests" / "test_zz_fake_scan.py"
    monkeypatch.setattr(mod, "_find_tree_scanners", lambda idx: {fake})
    monkeypatch.setattr(mod, "_testpaths", lambda: [PROJECT_ROOT / "core" / "scripts" / "tests"])
    # core/githooks/ is a source root for _is_source but NOT in TREE_SCANNER_ROOTS,
    # so a hook change must NOT add the scanner set.
    monkeypatch.setattr(sys, "argv", ["run-scoped-suite", "--changed",
                                      "core/githooks/pre-commit", "--list-only", "--json"])
    rc = mod.main()
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    # tree_scanner_count is the ADDED count (0 without a root hit); tree_scanners
    # is the diagnostic full set the corpus carries, populated regardless.
    assert out["tree_scanner_count"] == 0, out
    assert out["tree_scanners"] == ["core/scripts/tests/test_zz_fake_scan.py"], out


def test_verdict_line_prints_the_scanner_count(mod, monkeypatch, capsys):
    """The verdict carries the scanner count as its own line, so a PASS says what
    it covered (the goal's outcome 2)."""
    import json
    result = {
        "verdict": "PASS", "reason": "green", "changed_count": 1,
        "dropped_inputs": [], "unmapped_files": [], "selected_count": 3,
        "corpus_count": 100, "selected_share_pct": 3.0, "tree_scanner_count": 2,
        "tree_scanners": ["core/scripts/tests/test_a.py", "core/scripts/tests/test_b.py"],
        "selected": [], "zero_test_files": [], "testpaths": [], "log": None,
        "elapsed_s": None, "skipped_module_files": [],
    }
    mod._emit(result, as_json=False)
    out = capsys.readouterr().out
    assert "TREE-SCANNER SET: +2" in out, out
    assert "test_a.py" in out and "test_b.py" in out, out


def test_the_two_seeded_scanners_are_marked():
    """The whole-tree readers that seeded the set carry the marker, so the runner
    finds them by the maintained marker rather than a name list that would drift."""
    for rel in ("core/scripts/tests/test_no_import_time_clock_read.py",
                "core/scripts/tests/test_daemon_import_surface.py"):
        text = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        assert "pytest.mark.tree_scanner" in text, f"{rel} is not marked tree_scanner"


# ── Deleted files: a referrer check in place of a test () ────────────

def _tree(root: Path, files: dict) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def _git_in(root: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r.stdout.strip()


@pytest.mark.parametrize("line", [
    pytest.param("bash core/scripts/zz_gone.py --x", id="repo-path"),
    pytest.param('_tool("X", "zz_gone.py")', id="file-name"),
    pytest.param("from pkg.zz_gone import thing", id="module-import"),
    pytest.param('m = importlib.import_module("zz_gone")', id="module-load"),
    pytest.param("python3 -m core.scripts.zz_gone", id="dotted-module-path"),
])
def test_find_referrers_names_every_way_a_file_can_still_name_a_module(mod, tmp_path, line):
    root = _tree(tmp_path, {"core/scripts/caller.py": "x = 1\n" + line + "\n", "core/other.md": "unrelated\n"})
    assert mod.find_referrers(root, ["core/scripts/zz_gone.py"]) == (
        {"core/scripts/zz_gone.py": ["core/scripts/caller.py:2"]}, 2)


@pytest.mark.parametrize("line", [
    pytest.param("bash test_zz_gone.sh", id="longer-name-underscore"),
    pytest.param("bash my-zz_gone.sh", id="longer-name-dash"),
    pytest.param("sha256sum zz_gone.sha256", id="longer-suffix"),
    pytest.param("zz_gone was removed", id="bare-stem"),
])
def test_find_referrers_needs_the_whole_file_name(mod, tmp_path, line):
    root = _tree(tmp_path, {"core/scripts/caller.sh": line + "\n"})
    assert mod.find_referrers(root, ["core/scripts/zz_gone.sh"]) == ({}, 1)


def test_find_referrers_reads_a_moved_file_by_its_old_path_only(mod, tmp_path):
    """The file name still exists elsewhere, so only the OLD path is a dangling reference."""
    root = _tree(tmp_path, {"core/scripts/sub/zz_moved.sh": "echo\n",
                            "core/a.md": "run zz_moved.sh\n",
                            "core/b.md": "run core/scripts/zz_moved.sh\n"})
    refs, _ = mod.find_referrers(root, ["core/scripts/zz_moved.sh"])
    assert refs == {"core/scripts/zz_moved.sh": ["core/b.md:1"]}


def test_find_referrers_does_not_read_ignored_files_in_a_checkout(mod, tmp_path):
    root = _tree(tmp_path, {".gitignore": "*.log\n", "core/scripts/run.log": "zz_gone.sh\n",
                            "core/scripts/keep.sh": "echo\n"})
    _git_in(root, "init", "-q")
    assert mod.find_referrers(root, ["core/scripts/zz_gone.sh"]) == ({}, 1)


def _repo_with_runner(tmp_path: Path, files: dict) -> Path:
    """A git repo holding a copy of the runner, so its PROJECT_ROOT is the fixture."""
    root = _tree(tmp_path / "repo", {
        "pytest.ini": "[pytest]\ntestpaths =\n    core/scripts/tests\n",
        "core/scripts/run-scoped-suite.py": MODULE_PATH.read_text(encoding="utf-8"),
        "core/scripts/tests/test_keep.py": "def test_keep():\n    assert True\n",
        **files})
    _git_in(root, "init", "-q", "--initial-branch=main")
    _git_in(root, "config", "user.email", "t@t")
    _git_in(root, "config", "user.name", "t")
    _git_in(root, "add", "-A")
    _git_in(root, "commit", "-q", "-m", "base")
    return root


def _commit_all(root: Path) -> None:
    _git_in(root, "add", "-A")
    _git_in(root, "commit", "-q", "-m", "change")


def _cli_in(root: Path, *args: str) -> tuple:
    import json
    r = subprocess.run([sys.executable, str(root / "core/scripts/run-scoped-suite.py"), *args, "--json"],
                       cwd=root, capture_output=True, text=True, timeout=300)
    return r.returncode, json.loads(r.stdout)


def test_a_deletion_no_file_names_is_verified_without_a_test(tmp_path):
    root = _repo_with_runner(tmp_path, {"core/scripts/zz_gone.sh": "echo old\n"})
    _git_in(root, "rm", "-q", "core/scripts/zz_gone.sh")
    _commit_all(root)
    rc, out = _cli_in(root, "--since", "HEAD~1")
    assert (rc, out["verdict"]) == (0, "PASS"), out
    assert out["deleted_files"] == ["core/scripts/zz_gone.sh"] and out["unmapped_files"] == []
    assert out["deleted_referrers"] == {} and out["referrer_scan_files"] > 0


def test_a_deletion_a_file_still_names_is_not_a_pass(tmp_path):
    root = _repo_with_runner(tmp_path, {"core/scripts/zz_gone.sh": "echo old\n",
                                        "core/scripts/caller.sh": "#!/bin/sh\nbash core/scripts/zz_gone.sh\n"})
    _git_in(root, "rm", "-q", "core/scripts/zz_gone.sh")
    _commit_all(root)
    rc, out = _cli_in(root, "--since", "HEAD~1")
    assert (rc, out["verdict"]) == (2, "INCONCLUSIVE"), out
    assert out["deleted_referrers"] == {"core/scripts/zz_gone.sh": ["core/scripts/caller.sh:2"]}
    assert "still named by core/scripts/caller.sh:2" in out["reason"]


def test_a_named_deletion_beside_a_green_selection_is_a_gap(tmp_path):
    root = _repo_with_runner(tmp_path, {
        "core/scripts/zz_gone.sh": "echo old\n", "core/scripts/zz_mod.py": "X = 1\n",
        "core/scripts/tests/test_zz_mod.py": "def test_mod():\n    assert True\n",
        "core/scripts/note.md": "see zz_gone.sh\n"})
    _git_in(root, "rm", "-q", "core/scripts/zz_gone.sh")
    (root / "core/scripts/zz_mod.py").write_text("X = 2\n", encoding="utf-8")
    _commit_all(root)
    rc, out = _cli_in(root, "--since", "HEAD~1")
    assert (rc, out["verdict"]) == (2, "PASS_WITH_GAPS"), out
    assert "still named by core/scripts/note.md:1" in out["reason"]
    assert "referenced by NO test" not in out["reason"] and out["unmapped_files"] == []


def test_a_renamed_script_is_checked_under_its_old_name(tmp_path):
    root = _repo_with_runner(tmp_path, {"core/scripts/zz_old.sh": "echo one\necho two\necho three\n",
                                        "core/scripts/caller.sh": "bash core/scripts/zz_old.sh\n"})
    _git_in(root, "mv", "core/scripts/zz_old.sh", "core/scripts/zz_new.sh")
    _commit_all(root)
    rc, out = _cli_in(root, "--since", "HEAD~1")
    assert rc == 2 and out["deleted_files"] == ["core/scripts/zz_old.sh"], out
    assert out["deleted_referrers"] == {"core/scripts/zz_old.sh": ["core/scripts/caller.sh:1"]}


def test_an_uncommitted_deletion_is_checked_too(tmp_path):
    root = _repo_with_runner(tmp_path, {"core/scripts/zz_gone.sh": "echo old\n"})
    (root / "core/scripts/zz_gone.sh").unlink()
    rc, out = _cli_in(root)
    assert (rc, out["verdict"], out["deleted_files"]) == (0, "PASS", ["core/scripts/zz_gone.sh"]), out


def test_a_path_git_never_had_is_not_a_deletion(tmp_path):
    root = _repo_with_runner(tmp_path, {})
    rc, out = _cli_in(root, "--changed", "core/scripts/zz_never.sh")
    assert (rc, out["deleted_files"], out["unmapped_files"]) == (2, [], ["core/scripts/zz_never.sh"]), out


# ── An edited test file runs itself ───────────────────────────────────────────
#
# Until 2026-12-24 it was left out, and with --since or the uncommitted set not
# even named: a change that broke only its own test read as PASS.

_KIT = "def helper():\n    return 1\n\n\ndef test_helper():\n    assert helper() == 1\n"
_USER = "from test_kit import helper\n\n\ndef test_user():\n    assert helper() == 1\n"


def _edited(root: Path, rel: str, text: str) -> None:
    path = root / "core/scripts/tests" / rel
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("how", ["--since", "uncommitted"])
def test_a_change_that_breaks_only_its_own_test_fails(tmp_path, how):
    """The source is covered by a green test, and the edited test names nothing that changed."""
    root = _repo_with_runner(tmp_path, {
        "core/scripts/zz_mod.py": "X = 1\n",
        "core/scripts/tests/test_zz_mod.py": "def test_mod():\n    assert True\n",
        "core/scripts/tests/test_kit.py": _KIT})
    (root / "core/scripts/zz_mod.py").write_text("X = 2\n", encoding="utf-8")
    _edited(root, "test_kit.py", _KIT.replace("== 1", "== 2"))
    if how == "--since":
        _commit_all(root)
    rc, out = _cli_in(root, *(["--since", "HEAD~1"] if how == "--since" else []))
    assert (rc, out["verdict"]) == (1, "FAIL"), out
    assert out["selected"] == ["core/scripts/tests/test_kit.py", "core/scripts/tests/test_zz_mod.py"]
    assert out["unmapped_files"] == out["dropped_inputs"] == []


def test_a_change_of_tests_alone_runs_them(tmp_path):
    root = _repo_with_runner(tmp_path, {"core/scripts/tests/test_kit.py": _KIT})
    _edited(root, "test_kit.py", _KIT + "    assert helper() < 2\n")
    _edited(root, "test_new.py", "def test_new():\n    assert True\n")
    _commit_all(root)
    rc, out = _cli_in(root, "--since", "HEAD~1")
    assert (rc, out["verdict"]) == (0, "PASS"), out
    assert out["selected"] == out["changed_files"] == ["core/scripts/tests/test_kit.py", "core/scripts/tests/test_new.py"]


def test_a_test_that_uses_an_edited_test_s_helper_runs_too(tmp_path):
    root = _repo_with_runner(tmp_path, {"core/scripts/tests/test_kit.py": _KIT, "core/scripts/tests/test_user.py": _USER})
    _edited(root, "test_kit.py", _KIT.replace("return 1", "return 2").replace("== 1", "== 2"))
    _commit_all(root)
    rc, out = _cli_in(root, "--since", "HEAD~1")
    assert (rc, out["verdict"]) == (1, "FAIL"), out
    assert out["selected"] == ["core/scripts/tests/test_kit.py", "core/scripts/tests/test_user.py"]


@pytest.mark.parametrize("how", ["--since", "uncommitted"])
def test_a_found_change_names_the_files_nothing_checked(tmp_path, how):
    """: only --changed named them, so a PASS over a change that held a config file was silent about it."""
    root = _repo_with_runner(tmp_path, {
        "CLAUDE.md": "old\n", "agents/a/journal.jsonl": "{}\n", "core/config/zz.yaml": "a: 1\n",
        "core/scripts/zz_mod.py": "X = 1\n",
        "core/scripts/tests/test_zz_mod.py": "def test_mod():\n    assert True\n"})
    for rel in ("CLAUDE.md", "agents/a/journal.jsonl", "core/config/zz.yaml", "core/scripts/zz_mod.py"):
        (root / rel).write_text("# new\n", encoding="utf-8")
    if how == "--since":
        _commit_all(root)
    rc, out = _cli_in(root, *(["--since", "HEAD~1"] if how == "--since" else []))
    assert (rc, out["verdict"], out["changed_files"]) == (0, "PASS", ["core/scripts/zz_mod.py"]), out
    assert out["dropped_inputs"] == ["CLAUDE.md", "core/config/zz.yaml"]


def test_new_files_in_a_new_folder_are_found(tmp_path):
    root = _repo_with_runner(tmp_path, {})
    _tree(root, {"core/scripts/zz_dir/notes.md": "n\n", "core/scripts/zz_dir/zz_new.py": "X = 1\n",
                 "core/scripts/tests/test_zz_new.py": "def test_new():\n    assert True\n"})
    rc, out = _cli_in(root)
    assert (rc, out["verdict"]) == (0, "PASS"), out
    assert out["changed_files"] == ["core/scripts/tests/test_zz_new.py", "core/scripts/zz_dir/zz_new.py"]
    assert out["dropped_inputs"] == ["core/scripts/zz_dir/notes.md"]


def test_a_change_of_prose_alone_names_the_file_nothing_checked(tmp_path):
    root = _repo_with_runner(tmp_path, {"core/config/zz.md": "old\n"})
    (root / "core/config/zz.md").write_text("new\n", encoding="utf-8")
    rc, out = _cli_in(root)
    assert (rc, out["verdict"]) == (2, "INCONCLUSIVE"), out
    assert "the 1 changed path(s) was DROPPED" in out["reason"] and "core/config/zz.md" in out["reason"]


def test_a_deleted_test_file_is_named_as_dropped(tmp_path):
    """There is nothing left of it to run."""
    root = _repo_with_runner(tmp_path, {"core/scripts/tests/test_kit.py": _KIT})
    _git_in(root, "rm", "-q", "core/scripts/tests/test_kit.py")
    _commit_all(root)
    rc, out = _cli_in(root, "--since", "HEAD~1")
    assert (rc, out["verdict"], out["selected"]) == (2, "INCONCLUSIVE", []), out
    assert out["dropped_inputs"] == ["core/scripts/tests/test_kit.py"] and "DROPPED" in out["reason"]


@pytest.mark.parametrize("folder", ["core/scripts/tests", "core/tests/gates", "mind_api/tests"])
def test_an_edited_test_file_brings_the_tree_scanners(mod, monkeypatch, capsys, folder):
    """They read every test tree, for example for a clock read at import."""
    import json
    edited = next(iter(sorted((PROJECT_ROOT / folder).glob("test_*.py")))).relative_to(PROJECT_ROOT).as_posix()
    monkeypatch.setattr(sys, "argv", ["run-scoped-suite", "--changed", edited, "--list-only", "--json"])
    assert mod.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["changed_files"] == [edited] and out["dropped_inputs"] == out["unmapped_files"] == []
    assert out["tree_scanner_count"] == len(out["tree_scanners"]) > 0
    assert {edited, *out["tree_scanners"]} <= set(out["selected"])
