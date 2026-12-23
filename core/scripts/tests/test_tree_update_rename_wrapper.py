"""tree-update.sh --rename: the wrapper half of the daemon-only rename op ().

The request body builder and the response translator are python heredocs inside bash
functions, which pytest cannot collect. Like test_tree_update_value_bytes_assert.py,
this lifts each snippet verbatim out of tree-update.sh and runs THAT, so a wrapper that
drifts cannot stay green over a copy. A missing translate branch is the failure that
matters most: an op with no branch prints NOTHING, so the caller would get no
file_moves to hand world-move.sh. The control below pins that.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
TREE_UPDATE = SCRIPTS / "tree-update.sh"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

_ENV = {"STORAGE_BACKEND": "local", "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": "/tmp", "PYTHONIOENCODING": "utf-8"}


def _snippet(function: str, end: str) -> str:
    text = TREE_UPDATE.read_text(encoding="utf-8")
    m = re.search(function + r"\(\)\s*\{.*?-c '(?P<py>.*?)'" + end, text, re.DOTALL)
    assert m, (function + " python body not found in tree-update.sh: it was renamed or "
               "restructured, so re-point this test rather than delete it")
    return m.group("py")


def _build(op: str, *args: str):
    snippet = _snippet("_build_body", r"\s*\"\$\{BODY_ARGS")
    return subprocess.run(
        [sys.executable, "-c", snippet, *args],
        env={**_ENV, "TU_OP": op, "TU_BACKLOG": "false", "TU_STOP": "false",
             "TU_WRR": "false", "TU_NODEDUP": "false", "TU_HAVE_ACCEPT": "false",
             "TU_ACCEPT": "", "TU_STDIN": "", "TU_ENC_SOURCE": "", "TU_ENC_REASON": ""},
        capture_output=True, text=True, encoding="utf-8")


def _translate(op: str, response: dict):
    snippet = _snippet("_translate", r"\s*\n\}")
    return subprocess.run(
        [sys.executable, "-c", snippet],
        input=json.dumps(response), env={**_ENV, "TU_OP": op},
        capture_output=True, text=True, encoding="utf-8")


RESPONSE = {"ok": True, "op": "rename", "old_key": "a", "new_key": "b", "parent": "p",
            "file_moves": [{"key": "b", "old": "world/knowledge/tree/p/a.md",
                            "new": "world/knowledge/tree/p/b.md"}]}


def test_the_body_names_both_keys():
    proc = _build("rename", "a", "b")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"op": "rename", "key": "a", "new_key": "b"}


def test_the_response_prints_without_ok_and_op_so_world_move_can_read_it():
    proc = _translate("rename", RESPONSE)
    assert proc.returncode == 0, proc.stderr
    printed = json.loads(proc.stdout)
    assert printed == {k: v for k, v in RESPONSE.items() if k not in ("ok", "op")}
    assert proc.stdout == json.dumps(printed, indent=2, ensure_ascii=False) + "\n"
    assert printed["file_moves"] == RESPONSE["file_moves"]


def test_an_op_with_no_translate_branch_prints_nothing():
    # the control for the test above: this is the failure a missing rename branch makes
    proc = _translate("no-such-op", RESPONSE)
    assert proc.returncode == 0 and proc.stdout == ""


def _run(*args: str):
    return subprocess.run([BASH, TREE_UPDATE.as_posix(), *args],
                          cwd=str(SCRIPTS.parents[1]), stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=30, env=_ENV)


def test_rename_needs_both_keys():
    for args in (("--rename",), ("--rename", "only-one")):
        proc = _run(*args)
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "--rename requires two arguments" in proc.stderr


def test_help_lists_rename():
    proc = _run("--help")
    assert proc.returncode == 0
    assert "--rename NODE NEW_KEY" in proc.stdout
