"""loop-state-save read --field (LLM-reduction item 435).

aspirations-execute's Phase 4 Setup, and the cross-agent branch file that repeats
it, read cross_agent_owner by piping `loop-state-save.sh read` through a typed
interpreter one-liner wrapped in `2>/dev/null ... || echo ""`, so an unreadable
checkpoint became a silent empty owner. `read --field <key>` prints the one line
`<key>=<value>` itself. It stays fail-open (the line is printed empty on a fault)
but names the fault on stderr and exits 3, apart from "no checkpoint" (exit 1).

Each test points the writer at its own temporary file with MIND_CHECKPOINT_PATH,
the module's documented test seam."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPT = CORE_SCRIPTS / "loop-state-save.py"


def _run(tmp_path, *args, env_extra=None):
    env = {"MIND_CHECKPOINT_PATH": str(tmp_path / "ck.json"), "PATH": "/usr/bin:/bin"}
    env.update(env_extra or {})
    out = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                         text=True, timeout=60, env=env)
    # On a box with two or more agents _paths warns on stderr in this bare env
    # (); that is not the reader's fault, so it is not judged here.
    out.stderr = "".join(line for line in out.stderr.splitlines(keepends=True)
                         if not line.startswith("[_paths] WARN:"))
    return out


def _write(tmp_path, text):
    (tmp_path / "ck.json").write_text(text, encoding="utf-8")


def test_present_value(tmp_path):
    _write(tmp_path, json.dumps({"goal_id": "g-115-1", "cross_agent_owner": "bravo"}))
    out = _run(tmp_path, "read", "--field", "cross_agent_owner")
    assert out.returncode == 0
    assert out.stdout == "cross_agent_owner=bravo\n" and out.stderr == ""


def test_absent_and_null_key_read_empty(tmp_path):
    for ck in ({"goal_id": "g-115-1"}, {"goal_id": "g-115-1", "cross_agent_owner": None}):
        _write(tmp_path, json.dumps(ck))
        out = _run(tmp_path, "read", "--field", "cross_agent_owner")
        assert out.returncode == 0 and out.stdout == "cross_agent_owner=\n", ck


def test_missing_checkpoint_is_rc1_and_empty(tmp_path):
    out = _run(tmp_path, "read", "--field", "cross_agent_owner")
    assert out.returncode == 1
    assert out.stdout == "cross_agent_owner=\n" and out.stderr == ""


def test_non_object_json_is_rc3_with_a_fault(tmp_path):
    for text in ("[]", '["bravo"]', "null", '"bravo"', "5"):
        _write(tmp_path, text)
        out = _run(tmp_path, "read", "--field", "cross_agent_owner")
        assert out.returncode == 3, text
        assert out.stdout == "cross_agent_owner=\n", text
        assert "not a JSON object" in out.stderr, text


def test_unparseable_is_rc3_with_a_fault(tmp_path):
    _write(tmp_path, "{nope")
    out = _run(tmp_path, "read", "--field", "cross_agent_owner")
    assert out.returncode == 3
    assert out.stdout == "cross_agent_owner=\n"
    assert "could not be read" in out.stderr


def test_unreadable_path_is_rc3_not_missing(tmp_path):
    (tmp_path / "ck.json").mkdir()  # exists, but cannot be read as a file
    out = _run(tmp_path, "read", "--field", "cross_agent_owner")
    assert out.returncode == 3 and out.stdout == "cross_agent_owner=\n"
    assert "could not be read" in out.stderr


def test_unresolvable_path_is_rc3_not_missing(tmp_path):
    # No seam and no MIND_AGENT: _agent_dir() refuses to guess the path.
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    out = subprocess.run([sys.executable, str(SCRIPT), "read", "--field", "cross_agent_owner"],
                         capture_output=True, text=True, timeout=60, env=env, cwd=str(tmp_path))
    assert out.returncode == 3 and out.stdout == "cross_agent_owner=\n"
    assert "could not be read" in out.stderr


def test_non_string_value_stays_on_one_line(tmp_path):
    _write(tmp_path, json.dumps({"goal_id": "g-115-1", "phase_progress": {"q1": True},
                                 "skill": "a\nb"}))
    out = _run(tmp_path, "read", "--field", "phase_progress")
    assert out.returncode == 0 and out.stdout == 'phase_progress={"q1": true}\n'
    out = _run(tmp_path, "read", "--field", "skill")
    assert out.returncode == 0 and out.stdout == 'skill="a\\nb"\n'


def test_unknown_key_is_refused(tmp_path):
    _write(tmp_path, json.dumps({"goal_id": "g-115-1", "cross_agent_owner": "bravo"}))
    out = _run(tmp_path, "read", "--field", "cross_agent_ownr")
    assert out.returncode == 2 and out.stdout == ""
    assert "not a checkpoint key" in out.stderr


def test_field_with_age_is_refused(tmp_path):
    _write(tmp_path, json.dumps({"goal_id": "g-115-1", "cross_agent_owner": "bravo"}))
    out = _run(tmp_path, "read", "--field", "cross_agent_owner", "--with-age")
    assert out.returncode == 2 and out.stdout == ""
    assert "--with-age" in out.stderr


def test_plain_read_is_byte_identical(tmp_path):
    for text in ('{"goal_id": "g-115-1", "cross_agent_owner": "bravo"}\n', "[1, 2]", "{nope"):
        _write(tmp_path, text)
        out = _run(tmp_path, "read")
        assert out.returncode == 0 and out.stdout == text and out.stderr == ""
    os.unlink(tmp_path / "ck.json")
    out = _run(tmp_path, "read")
    assert out.returncode == 1 and out.stdout == "null\n"
