"""team-state-update.sh --value-stdin sends the value as the request body ().

A JSON value with quotes and backslashes cannot cross a Windows command line (bash_cmd refuses it,
g-115-4284), and a long value in the query string was cut short (guard-7525). The wrapper runs from a
tmp tree beside a stub runtime that records the query and the body each call would send.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from test_claim_start_flag import LAUNCHER  # noqa: E402

CORE_SCRIPTS = SCRIPT_DIR.parent
VALUE = json.dumps({"key_finding": 'Fix the "broken" C:\\path\\thing'})

RUNTIME_STUB = textwrap.dedent("""\
    rt_python_launcher() { printf '%s' "${STUB_LAUNCHER}"; }
    rt_url_encode() { printf '%s' "$1"; }
    rt_try_autospawn() { return 1; }
    rt_no_daemon_error() { exit 1; }
    rt_call() {
      shift 2
      while [ $# -gt 0 ]; do
        case "$1" in
          --query) printf '%s' "$2" > "${STUB_OUT}.query"; shift 2;;
          --body-string) printf '%s' "$2" > "${STUB_OUT}.body"; shift 2;;
          *) shift;;
        esac
      done
      printf '{"field": "recent_completions"}'
    }
    """)


def _run(tmp_path: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("team-state-update.sh", "_stdin_body.sh"):
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    (scripts / "_runtime.sh").write_bytes(RUNTIME_STUB.encode("utf-8"))
    env = {**os.environ, "STUB_LAUNCHER": LAUNCHER, "STUB_OUT": (tmp_path / "sent").as_posix()}
    return subprocess.run([BASH, (scripts / "team-state-update.sh").as_posix(), *args], input=stdin,
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)


def test_a_stdin_value_is_sent_as_the_body_byte_for_byte(tmp_path):
    proc = _run(tmp_path, "--field", "recent_completions", "--operation", "append", "--value-stdin", stdin=VALUE)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "sent.body").read_bytes() == VALUE.encode("utf-8")
    query = (tmp_path / "sent.query").read_text(encoding="utf-8")
    assert query == "field=recent_completions&operation=append"


def test_value_and_value_stdin_together_are_refused(tmp_path):
    proc = _run(tmp_path, "--field", "x", "--value", "1", "--value-stdin", stdin="2")
    assert proc.returncode == 2
    assert not (tmp_path / "sent.query").exists()


def test_a_value_flag_still_travels_in_the_query(tmp_path):
    proc = _run(tmp_path, "--field", "x", "--value", "1")
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "sent.query").read_text(encoding="utf-8") == "field=x&value=1"
    assert not (tmp_path / "sent.body").exists()
