""" -- pin the embedding-index redirect in this directory's conftest.

WHY THIS FILE EXISTS. The in-process daemon these tests run answers a retrieve
call through `_embedding_retrieval.cosine_scores(query)` with no index_dir, so
`_resolve_index_dir(None)` falls through to the checkout-default index unless
MIND_EMBEDDING_INDEX_DIR names somewhere else. On a box that has built that
index, the call then loads the real encoder stack INSIDE the pytest process.
core/scripts/tests/conftest.py has pinned the variable at a path that never
exists since g-115-3387; this directory had no such pin. Measured 2026-12-16
with test_runtime_retrieve.py and test_retrieve_goal_experiences.py against a
copy of a real index: run alone and unpinned, the native encoder modules were
imported in-process; with the pin, none were. The two test trees load
independently, so a pin in one conftest does not reach the other when it runs
alone (g-115-5651).

WHY TWO TESTS FOR THE CONFTEST. The effect assertion is VACUOUSLY TRUE whenever
core/scripts/tests is collected in the same run, because that tree's conftest
sets the same variable for the whole process -- and the full suite runs the two
trees in one chunk. So it cannot see this pin removed there. The structural
assertion reads this directory's conftest and carries the pin in every run; the
effect assertion proves the pin works when this tree runs alone, which is
where the gap was. Neither alone is sufficient.

THE THIRD TEST covers the half no conftest reaches. run-invisible-suites.sh runs
main()-style and shell test files with a bare interpreter, so its own export is
their only pin (guard-4269). No such file reaches the embedding channel today,
so nothing else would turn red if that export were dropped; the test runs the
runner on a probe file to keep it honest.
"""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
_RUNNER = _REPO_ROOT / "core" / "scripts" / "tests" / "run-invisible-suites.sh"
_CORE_SCRIPTS = _REPO_ROOT / "core" / "scripts"
if str(_CORE_SCRIPTS) not in sys.path:  # module-level: guard against per-test growth
    sys.path.insert(0, str(_CORE_SCRIPTS))

import _embedding_retrieval as er  # noqa: E402  (the module whose lookup the pin redirects)


def _top_level_environ_assignments(source: str) -> list[str]:
    """Keys of the `os.environ[<key>] = ...` statements at the top of a module.

    Only the module body is read, so a pin moved under an `if` or into a
    function does not count: it has to run, unconditionally, when the conftest
    is imported. Comments are not code, so prose that names the variable
    cannot satisfy this (rb-6003).
    """
    keys = []
    for node in ast.parse(source).body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Attribute)
                    and target.value.attr == "environ"
                    and isinstance(target.value.value, ast.Name)
                    and target.value.value.id == "os"
                    and isinstance(target.slice, ast.Constant)):
                keys.append(target.slice.value)
    return keys


def test_conftest_pins_the_variable_the_retriever_reads():
    """Structural: this directory's conftest sets the variable at import, unconditionally."""
    keys = _top_level_environ_assignments(
        (_HERE / "conftest.py").read_text(encoding="utf-8"))

    # Positive control: the walker finds the conftest's storage pin, so a
    # walker that matches nothing cannot pass the assertion below by accident.
    assert "STORAGE_BACKEND" in keys, (
        "the walker no longer finds the conftest's top-level STORAGE_BACKEND "
        f"pin, so this test's control is stale: {keys!r}")

    # Keyed on the name the retriever READS, so renaming that variable without
    # moving this pin turns this red instead of leaving a pin that pins nothing.
    assert er._INDEX_DIR_ENV in keys, (
        "mind_api/tests/conftest.py has no unconditional top-level "
        f"os.environ[{er._INDEX_DIR_ENV!r}] = ... statement. Without it this "
        "tree, run alone, reads the box's real embedding index and loads the "
        "encoder inside the pytest process (g-378-17296).")


def test_retriever_cannot_reach_a_real_index_during_tests():
    """Effect: with no index_dir given, the retriever resolves to a path that does not exist."""
    resolved = er._resolve_index_dir(None)
    assert resolved != er.DEFAULT_INDEX_DIR, (
        f"{er._INDEX_DIR_ENV} is unset while a test runs, so a retrieve call "
        f"resolves to the checkout-default index {resolved} (g-378-17296).")
    assert not resolved.exists(), (
        f"the pinned index dir {resolved} exists; the pin must name a path "
        "that never holds an index.")
    assert not er.index_available(), "an embedding index is reachable during tests"


# A suite file as the runner dispatches it (a bare `python3 FILE`, no conftest): it exits 0
# only when the retriever resolves to a path that is not the checkout default and does not exist.
_RUNNER_PROBE = """import sys
sys.path.insert(0, {core!r})
import _embedding_retrieval as er
resolved = er._resolve_index_dir(None)
if resolved != er.DEFAULT_INDEX_DIR and not resolved.exists():
    sys.exit(0)
print("index dir reached the suite as:", resolved, "from", er.__file__)
sys.exit(1)
"""


def test_the_invisible_suite_runner_pins_the_files_it_dispatches(tmp_path):
    """Executing: a file run by run-invisible-suites.sh cannot reach a real index, even
    when the launching shell names one. An index the shell names is the engaged value: it
    catches a dropped export, a conditional one and one that names a real index."""
    named = tmp_path / "an-index-the-shell-names"
    named.mkdir()
    probe = tmp_path / "test_probe_embedding_index.py"
    probe.write_text(_RUNNER_PROBE.format(core=str(_CORE_SCRIPTS)), encoding="utf-8")
    env = os.environ.copy()
    env[er._INDEX_DIR_ENV] = str(named)

    # POSITIVE CONTROL: run directly under the engaged value, the probe sees it and fails.
    direct = subprocess.run([sys.executable, str(probe)], env=env,
                            capture_output=True, text=True, timeout=60)
    assert direct.returncode == 1 and str(named) in direct.stdout, (
        direct.returncode, direct.stdout[-400:], direct.stderr[-400:])

    # THE RUNNER: --files dispatches the same probe as a suite, under the same engaged value.
    env["MIND_AGENT"] = "probe-agent"          # --files refuses an unbound run
    env["MIND_AGENTS_ROOT"] = str(tmp_path)    # nothing under the real agents/ is consulted
    via = subprocess.run([shutil.which("bash") or "bash", _RUNNER.as_posix(), "--files",
                          probe.as_posix()],
                         cwd=_REPO_ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert via.returncode == 0 and f"PASS {probe.name}" in via.stdout, (
        via.returncode, via.stdout[-600:], via.stderr[-400:])
