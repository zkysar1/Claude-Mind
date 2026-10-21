"""aspirations-claim.sh --start forwards the start request and reports its fate ().

The daemon folds the unit-start status write into the claim when it is sent
`&start=true` (mind_api/tests/test_claim_start_one_write.py pins that side). This
file pins the WRAPPER half:

  * `--start` is forwarded as `&start=true`, and without it the request is the one
    the wrapper always sent (a pre-change daemon sees no new parameter).
  * An applied or already-started goal is silent on stderr.
  * Anything else is said ONCE on stderr -- including a reply with no `start` key at
    all, which is what a daemon that predates the flag sends. That is the version
    skew window between a wrapper merge and the daemon recycle.
  * The claim STANDS and the wrapper makes NO second daemon call. A fallback to the
    old per-field status write would hide the skew this advisory exists to show
    (no-python-cli-fallback / communication-clarity rule 5: fail visibly).
  * A plain claim never complains about a flag it was not given.

HARNESS. test_claim_closed_pipe_effects.py's shape: the REAL wrapper in a tmp tree
beside the real helpers it sources, a stub _runtime.sh, and stub effect scripts. The
stub rt_call RECORDS the query it is sent and answers from a canned reply, so the
request the daemon would have received is an assertion target, not an inference.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from test_claim_closed_pipe_effects import (  # noqa: E402  (stubs kept in ONE place)
    DIARY_STUB, IN_FLIGHT_STUB, LOOP_STATE_STUB, PULL_STUB)

CORE_SCRIPTS = SCRIPT_DIR.parent
CLAIM = CORE_SCRIPTS / "aspirations-claim.sh"
LAUNCHER = "py -3" if sys.platform == "win32" else "python3"
GOAL = "g-999-01"
ADVISORY = "ADVISORY: --start was not applied"

# rt_call's argv is: POST <path> --query <query>. $4 is the query the daemon gets.
RUNTIME_STUB = textwrap.dedent("""\
    rt_python_launcher() { printf '%s' "${STUB_LAUNCHER}"; }
    rt_url_encode() { printf '%s' "$1"; }
    rt_try_autospawn() { return 0; }
    rt_no_daemon_error() { echo "no daemon: $1" >&2; exit 1; }
    rt_call() {
      printf '%s\\n' "$4" >> "${STUB_QUERIES}"
      cat "${STUB_REPLY}"
    }
    """)


def _tree(tmp_path: Path) -> Path:
    """tmp PROJECT_ROOT holding the real wrapper, its real helpers and the stubs."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    wrapper = scripts / CLAIM.name
    wrapper.write_text(CLAIM.read_text(encoding="utf-8"), encoding="utf-8", newline="")
    for helper in ("_goal-arg-normalize.sh", "_argv_strict.sh"):
        shutil.copy(CORE_SCRIPTS / helper, scripts / helper)
    stubs = {
        "_runtime.sh": RUNTIME_STUB,
        "loop-state-save.sh": LOOP_STATE_STUB,
        "team-state-in-flight.sh": IN_FLIGHT_STUB,
        "execution-diary.sh": DIARY_STUB,
        "iteration-push.sh": PULL_STUB,
        "board-post.sh": "cat >/dev/null\nexit 0\n",
        "scorer-verdict-gate.py": "import sys\nsys.exit(0)\n",
        "worker_execute.py": "import sys\nsys.stdin.read()\n",
    }
    for stub, body in stubs.items():
        (scripts / stub).write_text(body, encoding="utf-8", newline="")
    # A stub that does not parse fails every call, which reads exactly like a
    # defect in the code under test (test_claim_checkpoint_anchor.py's lesson).
    for stub in [s for s in stubs if s.endswith(".sh")]:
        chk = subprocess.run([BASH, "-n", str(scripts / stub)],
                             capture_output=True, text=True, timeout=60)
        assert chk.returncode == 0, f"stub {stub} does not parse: {chk.stderr}"
    return wrapper


def _run(tmp_path: Path, args: list, reply: dict):
    """Run one claim. -> (proc, [the query strings the daemon would have received])."""
    wrapper = _tree(tmp_path)
    logs = tmp_path / "logs"
    logs.mkdir()
    replyfile = tmp_path / "reply.json"
    replyfile.write_text(json.dumps(reply), encoding="utf-8")
    queries = tmp_path / "queries"
    env = dict(os.environ)
    for var in ("MIND_SID", "BODY_WM_PATH", "MIND_GOAL_ID"):
        env.pop(var, None)
    env.update({
        "MIND_AGENT": "alpha",
        "STUB_LAUNCHER": LAUNCHER,
        "STUB_REPLY": str(replyfile),
        "STUB_QUERIES": str(queries),
        "LOG_DIR": str(logs),
    })
    proc = subprocess.run([BASH, str(wrapper), GOAL, *args], capture_output=True,
                          text=True, timeout=120, cwd=str(tmp_path), env=env)
    sent = queries.read_text(encoding="utf-8").splitlines() if queries.exists() else []
    return proc, sent


def _reply(**extra) -> dict:
    return {"ok": True, "goal": {"id": GOAL, "title": "T", "claimed_by": "alpha",
                                 "status": "in-progress"}, **extra}


def test_the_flag_is_forwarded_as_start_true(tmp_path):
    proc, sent = _run(tmp_path, ["--start"], _reply(start="applied"))
    assert proc.returncode == 0, proc.stderr
    assert len(sent) == 1 and "&start=true" in sent[0], sent


def test_without_the_flag_the_request_carries_no_start(tmp_path):
    """Byte-identical to what a pre-change daemon always received."""
    proc, sent = _run(tmp_path, [], _reply())
    assert proc.returncode == 0, proc.stderr
    assert sent == [f"id={GOAL}&agent=alpha"], sent


@pytest.mark.parametrize("answer", ["applied", "already-in-progress"])
def test_a_started_goal_is_silent(tmp_path, answer):
    proc, _sent = _run(tmp_path, ["--start"], _reply(start=answer))
    assert proc.returncode == 0, proc.stderr
    assert ADVISORY not in proc.stderr, proc.stderr
    assert json.loads(proc.stdout)["id"] == GOAL


def test_a_daemon_that_predates_the_flag_is_reported_and_not_worked_around(tmp_path):
    """No `start` key in the reply = version skew. The claim stands, the skew is
    SAID, and the wrapper makes exactly one daemon call: no fallback write."""
    proc, sent = _run(tmp_path, ["--start"], _reply())
    assert proc.returncode == 0, "the claim itself landed; skew must not fail it"
    assert ADVISORY in proc.stderr and "predates --start" in proc.stderr, proc.stderr
    assert json.loads(proc.stdout)["id"] == GOAL, "the goal JSON is still delivered"
    assert len(sent) == 1, f"a fallback status write would be a second daemon call: {sent}"


def test_a_not_applied_reason_is_passed_through(tmp_path):
    reason = "not-applied: status is 'blocked', only pending starts"
    proc, sent = _run(tmp_path, ["--start"], _reply(start=reason))
    assert proc.returncode == 0, proc.stderr
    assert ADVISORY in proc.stderr and reason in proc.stderr, proc.stderr
    assert len(sent) == 1


def test_a_plain_claim_never_complains_about_a_flag_it_was_not_given(tmp_path):
    proc, _sent = _run(tmp_path, [], _reply())
    assert proc.returncode == 0, proc.stderr
    assert ADVISORY not in proc.stderr, proc.stderr


def test_the_unknown_flag_refusal_lists_start(tmp_path):
    proc, sent = _run(tmp_path, ["--bogus"], _reply())
    assert proc.returncode == 1 and "unrecognized flag '--bogus'" in proc.stderr
    assert "--start" in proc.stderr, "the accepted-flag list must name the new flag"
    assert not sent, "a refused argv must not reach the daemon"
