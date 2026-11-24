"""The suites hold MIND_API_DESIGNATED_MINTER out of every hermetic test ().

store.append() answers 403 `designated_minter_only` for a reasoning-bank / guardrails
append when the daemon's MIND_API_DESIGNATED_MINTER names another box, and the daemon
reads the variable on every request. A process that carries it into a test run (a box
that arms the gate, an operator who exported it) turned appends that have nothing to do
with the gate into 403s. Measured with the variable engaged: 65 tests in 8 files across
mind_api/tests and core/scripts/tests went red, and test_jsonl_id_race.py and
test_jsonl_id_race.sh in the invisible half.

Three pins hold it out, one per way a test file gets run: the conftest of each pytest
tree, and the invisible-suite runner (main()-style and shell files, which no conftest
ever reaches). Each is proven by RUNNING it under an engaged value, never by reading its
source text, and every probe has a positive control: the same subprocess shape with
nothing pinning must see the engaged value, or "blank" would prove nothing.

The pin is BLANK, not absent. A daemon a test spawns runs _load_env_local, which only
fills a variable that is absent, so a pop would let the real .env.local re-arm the gate
inside that daemon; blank is the gate's own "no designated minter" reading and blocks
the fill. The gate's own tests opt in with monkeypatch.setenv / env=.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MINTER_ENV = "MIND_API_DESIGNATED_MINTER"
ENGAGED = "another-box"
ABSENT = "<absent>"
RUNNER = REPO_ROOT / "core" / "scripts" / "tests" / "run-invisible-suites.sh"

CONFTESTS = [
    pytest.param("mind_api/tests/conftest.py", id="mind_api-conftest"),
    pytest.param("core/scripts/tests/conftest.py", id="core-scripts-conftest"),
]

# What the variable holds once a process has run the prelude; an ABSENT variable is told
# apart from a BLANK one, because the pin is blank, never absent.
_REPORT = f"print('MINTER=' + os.environ.get({MINTER_ENV!r}, {ABSENT!r}))"
_PROBE_BARE = f"import os; {_REPORT}"
# Loads a conftest the way pytest does at collection: its module-level code runs once.
_PROBE_AFTER_CONFTEST = (
    f"import os, runpy, sys; runpy.run_path(sys.argv[1], run_name='conftest_probe'); {_REPORT}"
)

# A suite file as the runner dispatches it: exits 0 only when the variable is set AND blank.
_SHELL_PROBE = """#!/usr/bin/env bash
if [ "${MIND_API_DESIGNATED_MINTER+set}" = "set" ] && [ -z "$MIND_API_DESIGNATED_MINTER" ]; then
  exit 0
fi
echo "MIND_API_DESIGNATED_MINTER reached the suite as: ${MIND_API_DESIGNATED_MINTER-<unset>}"
exit 1
"""


def _bash() -> str:
    return shutil.which("bash") or "bash"


def _engaged_env() -> dict:
    env = os.environ.copy()
    env[MINTER_ENV] = ENGAGED
    return env


def _held_after(code: str, *argv: str) -> str:
    proc = subprocess.run(
        [sys.executable, "-c", code, *argv],
        cwd=REPO_ROOT, env=_engaged_env(), capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, f"probe rc={proc.returncode}: {proc.stderr[-600:]}"
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("MINTER=")]
    assert lines, f"probe printed no MINTER= line: {proc.stdout[-300:]!r}"
    return lines[-1][len("MINTER="):]


@pytest.fixture(scope="module")
def engaged_control():
    """POSITIVE CONTROL: with nothing pinning, the probe's own subprocess DOES receive the
    engaged value. Without it, "blank after the conftest" is also what a probe that drops
    the variable on the way in would report."""
    seen = _held_after(_PROBE_BARE)
    assert seen == ENGAGED, f"the probe cannot deliver an engaged value (got {seen!r})"


@pytest.mark.parametrize("conftest", CONFTESTS)
def test_each_pytest_tree_pins_the_setting_blank(conftest, engaged_control):
    seen = _held_after(_PROBE_AFTER_CONFTEST, str(REPO_ROOT / conftest))
    assert seen == "", (
        f"{conftest} left {MINTER_ENV}={seen!r} under an engaged value; a hermetic append "
        "would meet the gate (absent is not enough either: _load_env_local refills it)"
    )


def test_this_session_holds_the_setting_blank():
    """pytest imported mind_api/tests/conftest.py itself, so this is the value a hermetic
    test observes here, whatever the launching shell exported. An unset value fails it
    too: the pin is not a pop."""
    assert os.environ.get(MINTER_ENV) == ""


def test_the_invisible_suite_runner_exports_the_setting_blank(tmp_path, engaged_control):
    probe = tmp_path / "test_probe_minter_env.sh"
    probe.write_text(_SHELL_PROBE, encoding="utf-8")
    # POSITIVE CONTROL: run directly under the engaged value, the probe reports it and fails.
    direct = subprocess.run([_bash(), probe.as_posix()], env=_engaged_env(),
                            capture_output=True, text=True, timeout=60)
    assert direct.returncode == 1 and ENGAGED in direct.stdout, (direct.returncode, direct.stdout)
    # THE RUNNER: --files dispatches the same probe as a suite, under the same engaged value.
    env = _engaged_env()
    env["MIND_AGENT"] = "probe-agent"          # --files refuses an unbound run
    env["MIND_AGENTS_ROOT"] = str(tmp_path)    # nothing under the real agents/ is consulted
    via = subprocess.run([_bash(), RUNNER.as_posix(), "--files", probe.as_posix()],
                         cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert via.returncode == 0, (via.returncode, via.stdout[-600:], via.stderr[-400:])
    assert f"PASS {probe.name}" in via.stdout, via.stdout[-600:]


def test_a_blank_pin_survives_the_daemons_env_local_load_and_absence_does_not(tmp_path):
    """WHY THE PIN IS BLANK AND NOT A POP. The daemon a test spawns runs _load_env_local
    against the real .env.local, and that loader only FILLS a variable that is absent.
    This drives the real loader against a real .env.local carrying the setting, with ONE
    variable changed between the arms: absent (the control, which must be filled, so the
    file really does arm the gate) against blank (the pin, which must stay blank)."""
    from mind_api.src.__main__ import _load_env_local

    (tmp_path / ".env.local").write_text(f"{MINTER_ENV}={ENGAGED}\n", encoding="utf-8")
    saved = dict(os.environ)
    try:
        os.environ.pop(MINTER_ENV, None)
        _load_env_local(tmp_path)
        after_absent = os.environ.get(MINTER_ENV)
        os.environ[MINTER_ENV] = ""
        _load_env_local(tmp_path)
        after_blank = os.environ.get(MINTER_ENV)
    finally:
        os.environ.clear()
        os.environ.update(saved)

    assert after_absent == ENGAGED, "control: an absent variable must be filled from .env.local"
    assert after_blank == "", f"a blank pin must survive the load (got {after_blank!r})"
