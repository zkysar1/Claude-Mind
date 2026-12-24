"""turn-wait.sh runs as a SCRIPT, not just as a module ( F4).

test_turn_wait.py drives turn_open.wait_for_turn and main() in-process, so a
regression in the shell wrapper, in _read_coordination's board-read call, or in
the exit-code contract (0 open / 3 timeout / 4 unreadable / 2 usage) stays green.
These tests run the real turn-wait.sh through the runtime's curl layer with a
stand-in that answers as the daemon (health ok, then the board posts), the same
shape as test_board_post_fast_paths.py.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv

GOAL = "g-100-2"


def _bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) > 1 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def _real(cmd: str) -> str:
    r = subprocess.run([BASH, "-c", f"type -P {cmd}"], capture_output=True, text=True)
    return r.stdout.strip()


def _turn_post():
    at = datetime.now() - timedelta(minutes=5)
    return {"id": "msg-t1", "timestamp": at.strftime("%Y-%m-%dT%H:%M:%S"),
            "text": "TURN: service PR 7 -> dev (%s). The turn is open now." % GOAL,
            "tags": ["turn-open", "target:%s" % GOAL,
                     "expires:" + (at + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")]}


def _run_turn_wait(tmp_path: Path, body: str, args=(), extra_env=None):
    """Run the real turn-wait.sh with a curl stand-in that answers health then `body`.

    The daemon's json=1 board read emits one JSON object per line (board.py
    Response.text of json.dumps lines), so `body` is passed as JSONL. Returns
    CompletedProcess. The stand-in is found first on PATH, so the script's board
    read reaches it and never a real daemon."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    real_curl = _real("curl")
    (bin_dir / "curl").write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n'
        '    */v1/admin/health*) printf \'{"status":"ok"}\\n\\037__RT_STATUS__:200\'; exit 0 ;;\n'
        'esac\n'
        'printf \'%s\\037__RT_STATUS__:200\' "$STUB_BOARD_BODY"\n'
        'exit 0\n',
        encoding="utf-8", newline="\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    # The client asks only where a daemon.port stands. The checkout has one while its own daemon runs, so the
    # stand-in gets a state folder of its own: a fresh clone runs no daemon.
    rt_dir = tmp_path / "state"
    rt_dir.mkdir()
    (rt_dir / "daemon.port").write_text("1\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "MIND_API_TOKEN"}
    env["RT_DIR"] = _bash_path(rt_dir)
    env["PATH"] = _bash_path(bin_dir) + os.pathsep + env.get("PATH", "")
    env["STUB_BOARD_BODY"] = body
    env.update(extra_env or {})
    r = subprocess.run([BASH, "-c", "exec bash \"$0\" \"$@\"",
                        str(SCRIPTS / "turn-wait.sh"), *args],
                       env=env, cwd=str(tmp_path), capture_output=True, timeout=120)
    return r, []


def test_the_script_exits_zero_when_the_board_answers_with_an_open_turn(tmp_path):
    body = json.dumps(_turn_post()) + "\n"
    r, _ = _run_turn_wait(tmp_path, body, (GOAL, "--every", "1", "--timeout-min", "1"))
    assert r.returncode == 0, r.stderr[-800:]
    out = r.stdout.decode("utf-8", "replace")
    assert "TURN OPEN for %s" % GOAL in out and "msg-t1" in out
    assert "dedicated lane hold" in out and "BEFORE merging" in out


def test_the_script_exits_three_when_the_board_has_no_open_turn(tmp_path):
    # A readable but empty coordination board: one non-TURN post so the reply is
    # non-empty (empty body => rc=4 "unreadable"), but no turn-open tag.
    body = json.dumps({"id": "msg-x", "timestamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                       "text": "not a TURN", "tags": ["info"]}) + "\n"
    r, _ = _run_turn_wait(tmp_path, body, (GOAL, "--every", "1", "--timeout-min", "1"))
    assert r.returncode == 3, r.stderr[-800:]
    assert "no open TURN" in r.stdout.decode("utf-8", "replace")


def test_the_script_exits_two_on_a_usage_error(tmp_path):
    r, _ = _run_turn_wait(tmp_path, "[]", ("not-a-goal-id",))
    assert r.returncode == 2, r.stderr[-800:]