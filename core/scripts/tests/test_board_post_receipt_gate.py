"""test_board_post_receipt_gate.py -- , the write-time half.

board-post.sh refuses a body that is the bare directive receipt, "Acknowledged directive <id>",
unless BOARD_ACK_RECEIPT_BY_SCRIPT=1 marks the call as board-ack-directive.sh's own. The skill text
that typed the receipt by hand was replaced, but a session keeps the text it loaded: measured, one
long session typed 15 receipts after the fix had reached its checkout and never ran the script,
which is the only path that declines a directive addressed to another agent or another goal's
holder. A check in the script every post runs reaches that session on its next post.

Pinned against the real board-post.sh with the stand-ins of test_board_post_fast_paths.py on PATH
(the curl stand-in is the daemon, so nothing reaches a real one):
  * the bare receipt, with a full stop or without and with white space round it, is refused before
    the daemon is called, and the refusal names the script to run;
  * a post that says more than the receipt goes out as before;
  * only the marker value 1 lets the bare receipt through;
  * through the real caller (rb-10290): board-ack-directive.py's post_ack and _run as shipped get
    the receipt past the check, and the same body without the marker does not.

Run: python3 -m pytest core/scripts/tests/test_board_post_receipt_gate.py
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv[0]
from test_board_post_fast_paths import (  # noqa: E402  (the harness is shared)
    EOL, PLAIN_ID, _TRAMPOLINE, _bash_path, _env, _log, _post, _reply, _stand_ins)

MARKER = "BOARD_ACK_RECEIPT_BY_SCRIPT"
DIRECTIVE = "msg-20261212-214708-alpha-1819"

RECEIPTS = [
    ("bare", f"Acknowledged directive {DIRECTIVE}"),
    ("full-stop", f"Acknowledged directive {DIRECTIVE}."),
    ("padded-crlf", f"  Acknowledged directive {DIRECTIVE}\r\n"),
]

SAYS_MORE = [
    ("a-reason", f"Acknowledged directive {DIRECTIVE} - on it after the merge window closes"),
    ("a-second-line", f"Acknowledged directive {DIRECTIVE}\ng-391-162 claimed; read-back at 23:40Z"),
    ("a-tail", f"Acknowledged directive {DIRECTIVE}. It is addressed to the holder of g-391-162;"
               " no action owed by zeta."),
    ("not-a-receipt", f"Directive {DIRECTIVE} was acknowledged by its holder"),
]


@pytest.mark.parametrize("desc,body", RECEIPTS, ids=[r[0] for r in RECEIPTS])
def test_a_typed_receipt_is_refused_before_the_daemon(tmp_path, monkeypatch, desc, body):
    monkeypatch.delenv(MARKER, raising=False)
    r, log = _post(tmp_path, body.encode("utf-8"), _reply(PLAIN_ID))
    assert r.returncode == 1, r.stderr[-400:]
    assert b"board-ack-directive.sh <directive-id>" in r.stderr, r.stderr[-400:]
    assert r.stdout == b""
    assert "curl" not in log, log


@pytest.mark.parametrize("desc,body", SAYS_MORE, ids=[s[0] for s in SAYS_MORE])
def test_a_post_that_says_more_goes_out(tmp_path, monkeypatch, desc, body):
    monkeypatch.delenv(MARKER, raising=False)
    r, log = _post(tmp_path, body.encode("utf-8"), _reply(PLAIN_ID))
    assert r.returncode == 0, r.stderr[-400:]
    assert r.stdout == (PLAIN_ID + EOL).encode()
    assert "curl" in log, log


@pytest.mark.parametrize("value,passes", [("1", True), ("0", False), ("", False), ("yes", False)])
def test_only_the_marker_value_1_lets_the_bare_receipt_through(tmp_path, monkeypatch, value, passes):
    monkeypatch.setenv(MARKER, value)
    r, log = _post(tmp_path, RECEIPTS[0][1].encode("utf-8"), _reply(PLAIN_ID))
    assert (r.returncode == 0) is passes, r.stderr[-400:]
    assert ("curl" in log) is passes, log


def _load_ack_script():
    spec = importlib.util.spec_from_file_location("board_ack_directive_gate", SCRIPTS / "board-ack-directive.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_ack_scripts_receipt_passes_through_its_real_caller(tmp_path, monkeypatch):
    """post_ack and _run as shipped; only the process launch moves onto the stand-ins, carrying
    whatever marker the caller put in the env and nothing else of the runner's."""
    bad = _load_ack_script()
    bin_dir = _stand_ins(tmp_path)
    rt = tmp_path / "rt"
    rt.mkdir()
    (rt / "daemon.port").write_text("9\n", encoding="utf-8")
    (tmp_path / "reply").write_text(_reply(PLAIN_ID), encoding="utf-8")
    real_run = subprocess.run
    markers = []

    def launch(cmd, **kw):
        marker = (kw.get("env") or {}).get(MARKER)
        markers.append(marker)
        env = _env(tmp_path, bin_dir, {"RT_DIR": _bash_path(rt), "RT_NO_AUTOSPAWN": "1",
                                        "STUB_REPLY": _bash_path(tmp_path / "reply"), "STUB_STATUS": "200"})
        env.pop(MARKER, None)
        if marker is not None:
            env[MARKER] = marker
        kw["env"] = env
        return real_run([BASH, "-c", _TRAMPOLINE, "stand-ins", _bash_path(cmd[1]), *cmd[2:]], **kw)

    monkeypatch.setattr(bad.subprocess, "run", launch)
    monkeypatch.delenv(MARKER, raising=False)

    # the same body through _run with no marker: refused, and nothing reaches the daemon stand-in
    plain = bad._run([str(SCRIPTS / "board-post.sh"), "--channel", "coordination", "--type", "status",
                      "--reply-to", DIRECTIVE], stdin="Acknowledged directive " + DIRECTIVE)
    assert plain.returncode == 1 and "board-ack-directive.sh" in plain.stderr, plain.stderr[-400:]
    assert "curl" not in _log(tmp_path)

    assert bad.post_ack(DIRECTIVE, "alpha") == PLAIN_ID
    assert markers == [None, "1"]
    assert "curl" in _log(tmp_path)
