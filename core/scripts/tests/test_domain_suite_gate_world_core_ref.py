"""Pins the  wiring: domain-suite-gate.py calls world-core-ref-check.py ()
advisory over the world scripts a close's unit wrote, in the close step.

Every test is a control pair (guard-1082): a fixture where the checker MUST report a finding
is paired with the same fixture minus the finding, which must report none. The gate's real
evaluate() runs in-process against a tmp world and a fixture git repo passed as project_root,
so the checker's real code path runs and `refs/heads/main` stands in for origin/main (the
checker reads that ref with no remote configured). No store, no network, no real-repo ref is
touched. The suite itself runs (the fixture world holds one green test) — the advisory must
not change its decision either way.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
GATE = CORE_SCRIPTS / "domain-suite-gate.py"
CHECKER = CORE_SCRIPTS / "world-core-ref-check.py"

OLD = datetime(2000, 1, 1)  # every fixture file is newer than this -> touched

GREEN_TEST = "def test_ok():\n    assert 1 + 1 == 2\n"
MISSING_NAME_SCRIPT = (
    "import aspirations\n"
    "\n"
    "\n"
    "def main():\n"
    "    return aspirations.this_name_does_not_exist_in_any_main()\n"
)
PRESENT_NAME_SCRIPT = (
    "import aspirations\n"
    "\n"
    "\n"
    "def main():\n"
    "    return aspirations.list_aspirations()\n"
)


@pytest.fixture(autouse=True)
def _own_retained_dir(tmp_path, monkeypatch):
    """The gate keeps its run logs and its no-verdict notes under DOMAIN_SUITE_LOG_DIR, read when it is imported. These
    tests run a real suite, so without this one a green run would delete a box's live notes (g-353-13680)."""
    monkeypatch.setenv("DOMAIN_SUITE_LOG_DIR", str(tmp_path / "retained"))


def _load_gate(name: str):
    spec = importlib.util.spec_from_file_location(name, GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True, text=True)


def _fixture(tmp_path: Path) -> tuple[Path, Path]:
    """A fake project root: core/scripts holds a stub module whose main ref lacks
    `this_name_does_not_exist_in_any_main`, and world/scripts holds the unit's script plus
    one green domain test (so the gate proceeds past has_domain_tests and runs its suite).
    Returns (project_root, world)."""
    root = tmp_path / "proj"
    (root / "core" / "scripts").mkdir(parents=True)
    (root / "world" / "scripts" / "tests").mkdir(parents=True)
    (root / "core" / "scripts" / "aspirations.py").write_text(
        "def list_aspirations():\n    return []\n", encoding="utf-8")
    (root / "world" / "scripts" / "tests" / "test_green.py").write_text(GREEN_TEST, encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "test")
    _git(root, "add", "core/scripts/aspirations.py",
         "world/scripts/tests/test_green.py")
    _git(root, "commit", "-qm", "fixture: stub module without the missing name")
    # The checker's default ref is origin/main; a fixture repo with no remote has no such
    # ref, and every module then reads as module-missing-from-ref. Stand one up.
    _git(root, "update-ref", "refs/remotes/origin/main", "main")
    return root, root / "world"


def _evaluate(mod, root: Path, world: Path, scripts: dict[str, str], *,
              pre_suite_exit: bool = False):
    """Write the fixture's world scripts and run the gate's evaluate() against them."""
    for name, body in scripts.items():
        (world / "scripts" / name).write_text(body, encoding="utf-8")
    rc = mod.evaluate("g-999-01", "world", OLD, None, 300, world,
                      project_root=root, pre_suite_exit=pre_suite_exit)
    return rc


def test_the_advisory_reports_a_missing_core_name_and_never_refuses(tmp_path, capsys):
    mod = _load_gate("dsg_wcr_t1")
    root, world = _fixture(tmp_path)
    rc = _evaluate(mod, root, world, {"u_missing.py": MISSING_NAME_SCRIPT})
    err = capsys.readouterr().err
    # The gate's decision is the suite gate's own: the fixture suite is green, so pass.
    assert rc == 0
    assert "world-core-ref-check advisory:" in err, err
    assert "this_name_does_not_exist_in_any_main" in err, err
    assert "name-missing-from-ref: aspirations.this_name_does_not_exist_in_any_main" in err, err


def test_the_advisory_is_silent_on_a_clean_script(tmp_path, capsys):
    mod = _load_gate("dsg_wcr_t2")
    root, world = _fixture(tmp_path)
    rc = _evaluate(mod, root, world, {"u_clean.py": PRESENT_NAME_SCRIPT})
    err = capsys.readouterr().err
    assert rc == 0
    assert "world-core-ref-check advisory:" not in err, err


def test_the_advisory_runs_on_the_pre_suite_call_too_but_prints_no_verdict(tmp_path, capsys):
    """: --pre-suite-exit returns 4 before the suite; the advisory stays quiet
    there (the full call that follows re-runs and prints it), and no verdict JSON is emitted."""
    mod = _load_gate("dsg_wcr_t3")
    root, world = _fixture(tmp_path)
    rc = _evaluate(mod, root, world, {"u_missing.py": MISSING_NAME_SCRIPT},
                   pre_suite_exit=True)
    out, err = capsys.readouterr().out, capsys.readouterr().err
    assert rc == 4
    assert out.strip() == "", out
    assert "world-core-ref-check advisory:" not in err, err


def test_the_advisory_skips_silently_when_the_checker_is_absent(tmp_path, capsys, monkeypatch):
    """A harness that copies a subset of core/scripts: no checker next to the gate, no
    advisory, no crash, and the gate's own decision is unchanged."""
    mod = _load_gate("dsg_wcr_t4")
    monkeypatch.setattr(mod, "SCRIPT_DIR", tmp_path / "empty-scripts")
    root, world = _fixture(tmp_path)
    rc = _evaluate(mod, root, world, {"u_missing.py": MISSING_NAME_SCRIPT})
    out, err = capsys.readouterr().out, capsys.readouterr().err
    assert rc == 0
    assert "world-core-ref-check" not in err, err
