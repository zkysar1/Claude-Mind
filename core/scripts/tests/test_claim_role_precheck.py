"""aspirations-claim.sh refuses a worker's claim of a reducer-only goal BEFORE the POST ().

The walk (select-walk, claim-top) already drops a goal whose own record reserves it for the
reducer, but a claim made BY HAND skips the walk. Measured 2026-11-21: a worker Body claimed
reducer-stamped g-374-822 by hand, the post-claim ROLE REFUSAL warning went into a 60,738-byte
output it read only the head of, and the goal stayed claimed 19 h through 6 compactions.

Pinned here, on a worker (BODY_WM_PATH set): a goal whose record the role judge reads as
`reducer-only` is refused with exit 2 and a `role_reducer_only` error that claim-top's refusal
parser reads, and NO claim is posted; an unstamped goal is claimed exactly as before; a
non-worker never pays for the read; and a failed read fails open, so the post-claim warning
stays the net for a goal stamped after the read.

HARNESS: test_claim_start_flag.py's tmp tree (the real wrapper beside its real helpers), with
three stubs of this file's own: an rt_call that RECORDS each daemon call before it answers, an
aspirations-query.sh that answers the goal record a test names (a one-element list, the shape
the real one prints), and a worker_execute.py judge that answers `reducer-only` for a record
stamped executable_by_role=reducer. The real judge is pinned in test_worker_skill_eligibility.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
for _p in (SCRIPT_DIR, SCRIPT_DIR.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from test_claim_start_flag import GOAL, LAUNCHER, _tree  # noqa: E402
from test_claim_verdict_line import SID, _goal  # noqa: E402
import worker_execute as we  # noqa: E402

CLAIM_CALL = "POST /v1/aspirations/claim"
STAMP = {"executable_by_role": "reducer"}

# rt_call's argv is: POST <path> --query <query>. Each call is recorded before it is answered.
RUNTIME_STUB = textwrap.dedent("""\
    rt_python_launcher() { printf '%s' "${STUB_LAUNCHER}"; }
    rt_url_encode() { printf '%s' "$1"; }
    rt_try_autospawn() { return 0; }
    rt_no_daemon_error() { echo "no daemon: $1" >&2; exit 1; }
    rt_call() {
      printf '%s %s\\n' "$1" "$2" >> "${STUB_CALLS}"
      cat "${STUB_REPLY}"
      return "${STUB_RC:-0}"
    }
    """)
QUERY_STUB = textwrap.dedent("""\
    printf '%s\\n' "$*" >> "${STUB_QUERY_ARGS}"
    [ -n "${STUB_RECORD:-}" ] && cat "${STUB_RECORD}"
    exit "${STUB_QRC:-0}"
    """)
JUDGE_STUB = textwrap.dedent("""\
    import os, sys
    text = sys.stdin.read()
    with open(os.environ["STUB_JUDGED"], "a", encoding="utf-8") as fh:
        fh.write(text + "\\n<<END>>\\n")
    print("reducer-only" if '"executable_by_role": "reducer"' in text else "undetermined")
    """)


def _run(tmp_path: Path, *, record=None, reply=None, worker=True, qrc=0):
    """One claim of GOAL. -> (proc, daemon calls, query argv lines, texts the judge was handed)."""
    wrapper = _tree(tmp_path)
    scripts = wrapper.parent
    for name, body in (("_runtime.sh", RUNTIME_STUB), ("aspirations-query.sh", QUERY_STUB),
                       ("worker_execute.py", JUDGE_STUB)):
        (scripts / name).write_text(body, encoding="utf-8", newline="")
    for stub in ("_runtime.sh", "aspirations-query.sh"):
        chk = subprocess.run([BASH, "-n", str(scripts / stub)],
                             capture_output=True, text=True, timeout=60)
        assert chk.returncode == 0, f"stub {stub} does not parse: {chk.stderr}"
    logs = tmp_path / "logs"
    logs.mkdir()
    replyfile = tmp_path / "reply.json"
    replyfile.write_text(json.dumps(reply or {"ok": True, "goal": _goal()}), encoding="utf-8")
    env = dict(os.environ)
    for var in ("MIND_SID", "BODY_WM_PATH", "MIND_GOAL_ID", "STUB_RECORD"):
        env.pop(var, None)
    env.update({"MIND_AGENT": "alpha", "MIND_SID": SID, "STUB_LAUNCHER": LAUNCHER,
                "STUB_REPLY": str(replyfile), "STUB_CALLS": str(tmp_path / "calls"),
                "STUB_QUERY_ARGS": str(tmp_path / "query-args"),
                "STUB_JUDGED": str(tmp_path / "judged"), "STUB_QRC": str(qrc),
                "LOG_DIR": str(logs), "PULL_PAD": "0"})
    if record is not None:
        recfile = tmp_path / "record.json"
        recfile.write_text(json.dumps([record]), encoding="utf-8")
        env["STUB_RECORD"] = str(recfile)
    if worker:
        body_wm = tmp_path / "sessions" / SID / "working-memory.yaml"
        body_wm.parent.mkdir(parents=True)
        env["BODY_WM_PATH"] = str(body_wm)
    proc = subprocess.run([BASH, str(wrapper), GOAL], capture_output=True, timeout=120,
                          cwd=str(tmp_path), env=env)
    proc.stdout = proc.stdout.decode("utf-8", "replace")
    proc.stderr = proc.stderr.decode("utf-8", "replace")

    def read(name):
        f = tmp_path / name
        return f.read_text(encoding="utf-8") if f.exists() else ""

    judged = [t for t in read("judged").split("\n<<END>>\n") if t]
    return proc, read("calls").splitlines(), read("query-args").splitlines(), judged


def test_a_worker_claim_of_a_reducer_stamped_goal_is_refused_before_the_post(tmp_path):
    proc, calls, queried, judged = _run(tmp_path, record=_goal(**STAMP))
    assert proc.returncode == 2, proc.stderr
    assert CLAIM_CALL not in calls, f"the claim was posted anyway: {calls}"
    assert queried == [f"--goal-field id {GOAL} --full"], queried
    assert len(judged) == 1 and '"executable_by_role": "reducer"' in judged[0], \
        "the verdict must come from the goal's own record, read before the POST"
    assert proc.stdout.strip() == "", "a refused claim hands the caller no goal JSON"
    assert "NOT CLAIMED" in proc.stderr and "nothing to release" in proc.stderr, proc.stderr
    # The post-claim ROLE REFUSAL tells the Body to RELEASE; no claim was made here.
    assert "ROLE REFUSAL" not in proc.stderr, proc.stderr
    # claim-top reads this code from the wrapper's output and passes on to its next row.
    assert we._refusal_code(proc.stderr) == "role_reducer_only", proc.stderr
    assert "role_reducer_only" in we._CLAIM_ROLE_CODES


def test_an_unstamped_goal_is_claimed_as_before(tmp_path):
    proc, calls, queried, _ = _run(tmp_path, record=_goal())
    assert proc.returncode == 0, proc.stderr
    assert queried, "control: the worker's claim did read the record"
    assert calls.count(CLAIM_CALL) == 1, calls
    assert json.loads(proc.stdout)["id"] == GOAL
    assert "role_reducer_only" not in proc.stderr


def test_a_non_worker_never_reads_the_record(tmp_path):
    """A reducer-stamped goal is the reducer's own work, and its claim costs no extra read."""
    proc, calls, queried, _ = _run(tmp_path, record=_goal(**STAMP), worker=False)
    assert proc.returncode == 0, proc.stderr
    assert queried == [], queried
    assert calls.count(CLAIM_CALL) == 1, calls


@pytest.mark.parametrize("record", [None, _goal(**STAMP)], ids=["no-output", "stamped-output"])
def test_a_failed_read_fails_open_and_the_post_claim_warning_stays_the_net(tmp_path, record):
    """A read that exits non-zero is never judged, even when it printed a stamped record: the
    claim proceeds, and a reply that turns out stamped still draws the post-claim warning."""
    stamped_reply = {"ok": True, "goal": _goal(**STAMP)}
    proc, calls, queried, _ = _run(tmp_path, record=record, reply=stamped_reply, qrc=1)
    assert queried, "control: the read was attempted"
    assert proc.returncode == 0, proc.stderr
    assert calls.count(CLAIM_CALL) == 1, calls
    assert "role_reducer_only" not in proc.stderr
    assert "RELEASE it" in proc.stderr, proc.stderr
