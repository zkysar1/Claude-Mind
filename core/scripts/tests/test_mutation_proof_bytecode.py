"""mutation-proof-test.sh must not let cached bytecode stand in for the mutant.

CPython runs a cached .pyc whose recorded source mtime (whole seconds) and size
match the source, and never checks an unchecked-hash .pyc at all. So a same-size
mutant written in the second the baseline run compiled the target ran the
baseline's bytecode. Measured 2026-12-04 (g-115-12315, proving a hardware-monitor
change): a correct test read VACUOUS on a freshly copied target, and PASS on the
same copy backdated 10 s. guard-4843, guard-3028 and guard-1528 tell every caller
to clear __pycache__ between steps, which a caller of this script cannot do: all
three runs happen inside it.

Two ways the unmutated bytecode survives, one test each: a target written in the
second the run starts (the field case), and a stale unchecked-hash .pyc planted
before the run (the same masking made deterministic). The planted case runs both
with and without PYTHONPYCACHEPREFIX, because _paths.sh exports it, which moves
every .pyc out of __pycache__/ into core/.pycache/: the first fix cleared only
__pycache__/ and still read VACUOUS under run-scoped-suite.sh. The positive control
backdates the target and plants nothing, so it proves with or without the fix:
what reddens the other cases is the bytecode, not the harness.

Each test builds its own environment, so the result does not depend on whether
the runner sourced _paths.sh.
"""

import os
import subprocess
import sys
import time
import json
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "mutation-proof-test.sh"
SOURCE = "def f():\n    return 18\n"


def env_with(prefix=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONPYCACHEPREFIX", "PYTHONDONTWRITEBYTECODE")}
    if prefix is not None:
        env["PYTHONPYCACHEPREFIX"] = str(prefix)
    return env


def make(tmp_path, backdate=False):
    target = tmp_path / "mod.py"
    target.write_text(SOURCE, encoding="utf-8")
    (tmp_path / "check.py").write_text("import mod\nassert mod.f() == 18\n", encoding="utf-8")
    if backdate:
        old = time.time() - 60
        os.utime(target, (old, old))
    return target


def plant_stale_pyc(target, env):
    """Compile the unmutated target where an interpreter with this env looks for it."""
    subprocess.run(
        [sys.executable, "-c",
         "import importlib.util, py_compile, sys; t = sys.argv[1]; "
         "print(py_compile.compile(t, cfile=importlib.util.cache_from_source(t), "
         "invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH))", str(target)],
        env=env, check=True, capture_output=True, text=True, timeout=60)


def prove(tmp_path, target, env):
    # "return 99" is the same size as "return 18": only the mtime can tell them apart.
    proc = subprocess.run(
        [BASH, str(SCRIPT), "--target", str(target), "--workdir", str(tmp_path),
         "--test-cmd", f'"{sys.executable}" check.py',
         "--sabotage-old", "return 18", "--sabotage-new", "return 99"],
        capture_output=True, text=True, timeout=180, env=env,
    )
    line = proc.stdout[proc.stdout.find("{"):].strip()
    assert line, f"no JSON verdict on stdout; stderr={proc.stderr[-400:]}"
    assert target.read_text(encoding="utf-8") == SOURCE, "the target was not restored"
    return proc.returncode, json.loads(line)


def test_a_target_written_in_the_second_the_run_starts_still_proves(tmp_path):
    rc, v = prove(tmp_path, make(tmp_path), env_with())
    assert (rc, v["verdict"], v["sabotage_red"]) == (0, "PASS", "true"), v


@pytest.mark.parametrize("prefixed", [False, True], ids=["pycache-dir", "pycache-prefix"])
def test_stale_bytecode_of_the_target_cannot_stand_in_for_the_mutant(tmp_path, prefixed):
    env = env_with(tmp_path / "pycache-prefix" if prefixed else None)
    target = make(tmp_path, backdate=True)
    plant_stale_pyc(target, env)
    rc, v = prove(tmp_path, target, env)
    assert (rc, v["verdict"], v["sabotage_red"]) == (0, "PASS", "true"), v


def test_positive_control_a_backdated_target_with_no_cached_bytecode_proves(tmp_path):
    rc, v = prove(tmp_path, make(tmp_path, backdate=True), env_with())
    assert (rc, v["verdict"], v["sabotage_red"]) == (0, "PASS", "true"), v
