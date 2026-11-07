"""A landed claim resumes a parked worker Body, on every claim path ().

WHAT WAS MEASURED. 2026-11-06, one worker Body: body_state read parked from 11:31Z through
every claim after it, because worker-loop Phase 2's direct aspirations-claim.sh
left the resume to two prose Bash lines. The stop hook's park valve then let six
turn-ends go in 10 h, the last one holding g-374-1025, and the Body slept to its
hourly wake with its GPU idle. worker_execute.py's claim-top already resumed.

WHAT IS PINNED. _post_claim_effects runs `body-manifest.py resume` on a claim that
landed and carries MIND_SID, and `stop-reason-record.py --clear` only on a real
resume. A refusal resumes nothing, and no failure here fails the claim.

HARNESS. test_claim_closed_pipe_effects.py's tree: the REAL wrapper beside stub
helpers. body-manifest.py and stop-reason-record.py are stubs that log their argv,
so the test reads the wrapper's wiring; resume_body's own behaviour is pinned in
test_body_manifest.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from test_claim_closed_pipe_effects import CLAIM, GOAL, LAUNCHER, _lines, _tree  # noqa: E402

SID = "aaaabbbbccccddddeeeeffff00001111"
RESUME_STUB = (
    "import os, sys\n"
    "with open(os.path.join(os.environ['LOG_DIR'], 'resume'), 'a') as fh:\n"
    "    fh.write(' '.join(sys.argv[1:]) + chr(10))\n"
    "print('body-manifest: noise on stdout before the answer')\n"
    "print(os.environ['STUB_RESUME'])\n"
    "sys.exit(int(os.environ.get('STUB_RESUME_RC', '0')))\n"
)
CLEAR_STUB = (
    "import os, sys\n"
    "with open(os.path.join(os.environ['LOG_DIR'], 'clear'), 'a') as fh:\n"
    "    fh.write(' '.join(sys.argv[1:]) + chr(10))\n"
    "sys.exit(int(os.environ.get('STUB_CLEAR_RC', '0')))\n"
)


def _claim(tmp_path: Path, *, sid: str | None = SID, resume: str = "resumed",
           reply: dict | None = None, first_rc: str = "", stub_rc: dict | None = None,
           text: str | None = None):
    """Run one claim -> (proc, resume log lines, clear log lines)."""
    wrapper = _tree(tmp_path, text if text is not None else CLAIM.read_text(encoding="utf-8"))
    scripts = wrapper.parent
    (scripts / "body-manifest.py").write_text(RESUME_STUB, encoding="utf-8")
    (scripts / "stop-reason-record.py").write_text(CLEAR_STUB, encoding="utf-8")
    logs = tmp_path / "logs"
    logs.mkdir()
    reply_file = tmp_path / "reply.json"
    reply_file.write_text(json.dumps(reply if reply is not None else {"ok": True, "goal": {
        "id": GOAL, "title": "T", "claimed_by": "alpha", "description": "d"}}), encoding="utf-8")
    env = dict(os.environ)
    for var in ("MIND_SID", "BODY_WM_PATH", "MIND_GOAL_ID"):
        env.pop(var, None)
    env.update({
        "MIND_AGENT": "alpha", "STUB_LAUNCHER": LAUNCHER, "STUB_REPLY": str(reply_file),
        "STUB_FIRST_RC": first_rc, "STUB_COUNT": str(tmp_path / "calls"), "LOG_DIR": str(logs),
        "PULL_PAD": "0", "STUB_RESUME": resume,
    })
    env.update(stub_rc or {})
    if sid:
        env["MIND_SID"] = sid
    proc = subprocess.run([BASH, str(wrapper), GOAL], capture_output=True, text=True, timeout=120,
                          cwd=str(tmp_path), env=env)
    return proc, _lines(logs / "resume"), _lines(logs / "clear")


def test_a_landed_claim_resumes_a_parked_body_and_clears_the_latch(tmp_path):
    proc, resumed, cleared = _claim(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert resumed == [f"resume --sid {SID} --agent alpha"]
    assert cleared == ["--clear --agent alpha"]
    assert "the claim resumed it" in proc.stderr
    assert json.loads(proc.stdout)["id"] == GOAL


def test_the_autospawn_retry_arm_resumes_too(tmp_path):
    proc, resumed, cleared = _claim(tmp_path, first_rc="3")
    assert proc.returncode == 0, proc.stderr
    assert resumed == [f"resume --sid {SID} --agent alpha"]
    assert cleared == ["--clear --agent alpha"]


@pytest.mark.parametrize("answer", ["not-parked", "no-forked-wm", ""])
def test_a_body_that_was_not_parked_clears_nothing(tmp_path, answer):
    proc, resumed, cleared = _claim(tmp_path, resume=answer)
    assert proc.returncode == 0, proc.stderr
    assert len(resumed) == 1
    assert cleared == []
    assert "the claim resumed it" not in proc.stderr


def test_a_claim_with_no_session_id_touches_no_manifest(tmp_path):
    proc, resumed, cleared = _claim(tmp_path, sid=None)
    assert proc.returncode == 0, proc.stderr
    assert (resumed, cleared) == ([], [])


def test_a_reply_that_names_no_holder_resumes_nothing(tmp_path):
    proc, resumed, cleared = _claim(tmp_path, reply={"ok": True, "goal": {"id": GOAL}})
    assert proc.returncode == 0, proc.stderr
    assert (resumed, cleared) == ([], [])


def test_a_refused_claim_resumes_nothing(tmp_path):
    proc, resumed, cleared = _claim(tmp_path, first_rc="1")
    assert proc.returncode != 0
    assert (resumed, cleared) == ([], [])


def test_a_crashed_resume_never_fails_the_claim(tmp_path):
    proc, resumed, cleared = _claim(tmp_path, resume="", stub_rc={"STUB_RESUME_RC": "7"})
    assert proc.returncode == 0, proc.stderr
    assert len(resumed) == 1
    assert cleared == []
    assert json.loads(proc.stdout)["id"] == GOAL


def test_a_failed_clear_warns_and_never_fails_the_claim(tmp_path):
    proc, resumed, cleared = _claim(tmp_path, stub_rc={"STUB_CLEAR_RC": "7"})
    assert proc.returncode == 0, proc.stderr
    assert len(resumed) == 1 and len(cleared) == 1
    assert "stop-reason --clear failed" in proc.stderr
    assert json.loads(proc.stdout)["id"] == GOAL
