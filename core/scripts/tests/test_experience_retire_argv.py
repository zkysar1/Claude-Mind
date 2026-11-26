""" outcome 3 — experience-retire.sh argument contract.

The wrapper takes ONE live experience record out of retrieval service in one
daemon call. Its endpoint is covered end to end in
mind_api/tests/test_runtime_experience_write.py (test_retire_*) and the wrapper
itself against a fixture daemon in mind_api/tests/test_wrapper_experience_retire.py;
this file pins the wrapper's own argv contract, which is the argv_strict_parse
family's (experience-update-fields.sh's siblings): an unknown leading-dash
argument and a third positional are refused with rc=2 BEFORE _runtime.sh is
sourced, and an absent reason is refused rc=1 with usage.

Hermetic: bogus record id + STORAGE_BACKEND=local (guard-955); every refusal
fires in the parse, so no daemon client exists. rc is pinned exactly: the
daemon path also exits non-zero, so `!= 0` would stay green on a revert.
"""

import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2].parent
SCRIPTS = PROJECT_ROOT / "core" / "scripts"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _runtime_bash import bash_cmd  # noqa: E402

WRAPPER = SCRIPTS / "experience-retire.sh"
BOGUS = "exp-refusal-fixture-999999"
REASON = "superseded by a repaired record"


def _run(argv):
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"
    return subprocess.run(
        bash_cmd(WRAPPER, *argv),
        capture_output=True,
        text=True,
        input="",
        env=env,
        cwd=str(PROJECT_ROOT),
        timeout=120,
    )


def test_wrapper_exists_and_is_daemon_only():
    text = WRAPPER.read_text(encoding="utf-8")
    assert "/v1/experience/retire" in text
    assert "rt_no_daemon_error" in text
    assert "_fallback_exec" not in text and "core.scripts" not in text


def test_unknown_flag_refused_rc2_names_token():
    r = _run(["--nonexistent-flag", BOGUS, REASON])
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
    assert "--nonexistent-flag" in r.stderr
    assert r.stdout == ""


def test_extra_positional_refused_rc2():
    r = _run([BOGUS, REASON, "extra-word"])
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "extra-word" in r.stderr


def test_missing_reason_refused_rc1_with_usage():
    r = _run([BOGUS])
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "experience-retire.sh" in r.stderr
    assert r.stdout == ""
