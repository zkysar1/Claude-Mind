""" outcome 2 — experience-update-fields.sh argument contract.

The wrapper sets several flat fields on one experience record in one daemon
call (the one-call repair of a record that lacks two required fields). Its
endpoint is covered end to end in mind_api/tests/test_runtime_experience_write.py
(test_update_fields_*); this file pins the wrapper's own argv contract, which
is the argv_strict_parse family's (experience-update-field.sh's siblings):
an unknown leading-dash argument and a third positional are refused with
rc=2 BEFORE _runtime.sh is sourced, and an absent JSON object is refused rc=1
with usage.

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

WRAPPER = SCRIPTS / "experience-update-fields.sh"
BOGUS = "exp-refusal-fixture-999999"
FIELDS = '{"category": "chat"}'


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
    assert "/v1/experience/update-field" in text and "fields=" in text
    assert "rt_no_daemon_error" in text
    assert "_fallback_exec" not in text and "core.scripts" not in text


def test_unknown_flag_refused_rc2_names_token():
    r = _run(["--nonexistent-flag", BOGUS, FIELDS])
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
    assert "--nonexistent-flag" in r.stderr
    assert r.stdout == ""


def test_extra_positional_refused_rc2():
    r = _run([BOGUS, FIELDS, "extra-word"])
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "extra-word" in r.stderr


def test_missing_fields_object_refused_rc1_with_usage():
    r = _run([BOGUS])
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "experience-update-fields.sh" in r.stderr
    assert r.stdout == ""


def test_flag_text_never_becomes_the_fields_payload():
    """`--value-file` as the second positional must not be sent as the JSON."""
    r = _run([BOGUS, "--value-file", "/nonexistent/refusal-fixture"])
    assert r.returncode in (1, 2), (r.returncode, r.stdout, r.stderr)
    assert r.stdout == ""
