"""aspirations-claim.sh says a worker Body's claim landed in its FIRST output line ().

A worker Body's harness shows the first 2,000 characters of a command output past 30,000 and
saves the rest to a file. The claim prints the held pull output, then the whole goal record,
and the caller's own rc echo comes last, so on a large record the preview held nothing that
said the claim landed. Measured 2026-11-18 over 24 h on ten worker Bodies: 25 of 86 claim
outputs were cut that way, and after 10 of them the Body acted without the result (5
re-claims, 3 releases, 2 claims of another goal that left the first one held).

Pinned here: on a worker (BODY_WM_PATH set) a successful claim's merged output OPENS with one
`[aspirations-claim] CLAIMED <id> ...` line, ahead of the held pull output, and the line says
whether the record's executed_by_sid is this session; stdout stays the goal JSON alone; a
refusal prints no such line; a non-worker caller's output is unchanged.

HARNESS: test_claim_start_flag.py's tmp tree (the real wrapper beside its real helpers and the
shared stubs), with a runtime stub whose rt_call can also refuse.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from test_claim_closed_pipe_effects import PULL_MARKER  # noqa: E402
from test_claim_start_flag import GOAL, LAUNCHER, _tree  # noqa: E402  (stubs kept in ONE place)

LINE = "[aspirations-claim] CLAIMED "
SID = "e1c6ddf7a0b1c2d3e4f5a6b7c8d9e0f1"     # the 32-hex shape of a worker Body's session id
PREVIEW = 2_000                              # what the Body harness shows of a cut output
INLINE = 30_000                              # the length past which it cuts

RUNTIME_STUB = textwrap.dedent("""\
    rt_python_launcher() { printf '%s' "${STUB_LAUNCHER}"; }
    rt_url_encode() { printf '%s' "$1"; }
    rt_try_autospawn() { return 0; }
    rt_no_daemon_error() { echo "no daemon: $1" >&2; exit 1; }
    rt_call() {
      cat "${STUB_REPLY}"
      return "${STUB_RC:-0}"
    }
    """)


def _goal(**extra) -> dict:
    return {"id": GOAL, "title": "T", "claimed_by": "alpha", "status": "in-progress",
            "claimed_by_sid": SID, "executed_by_sid": SID, **extra}


def _run(tmp_path: Path, *, reply: dict, worker: bool = True, sid: str = SID,
         merged: bool = True, rc: int = 0, pull_pad: int = 0):
    """One claim. merged: stdout and stderr in one stream, as a Body's harness reads it."""
    wrapper = _tree(tmp_path)
    (wrapper.parent / "_runtime.sh").write_text(RUNTIME_STUB, encoding="utf-8", newline="")
    logs = tmp_path / "logs"
    logs.mkdir()
    replyfile = tmp_path / "reply.json"
    replyfile.write_text(json.dumps(reply), encoding="utf-8")
    env = dict(os.environ)
    for var in ("MIND_SID", "BODY_WM_PATH", "MIND_GOAL_ID"):
        env.pop(var, None)
    env.update({
        "MIND_AGENT": "alpha",
        "STUB_LAUNCHER": LAUNCHER,
        "STUB_REPLY": str(replyfile),
        "STUB_RC": str(rc),
        "LOG_DIR": str(logs),
        "PULL_PAD": str(pull_pad),
    })
    if sid:
        env["MIND_SID"] = sid
    if worker:
        env["BODY_WM_PATH"] = str(tmp_path / "body-wm.yaml")
    if merged:
        cmd = [BASH, "-c", '"$1" "$2" "$3" 2>&1', "_", BASH, str(wrapper), GOAL]
    else:
        cmd = [BASH, str(wrapper), GOAL]
    proc = subprocess.run(cmd, capture_output=True, timeout=120, cwd=str(tmp_path), env=env)
    # Decoded by hand, as test_claim_closed_pipe_effects.py does (text=True drops CRs).
    proc.stdout = proc.stdout.decode("utf-8", "replace")
    proc.stderr = proc.stderr.decode("utf-8", "replace")
    return proc


def test_a_worker_claim_opens_with_the_claimed_line(tmp_path):
    proc = _run(tmp_path, reply={"ok": True, "goal": _goal()}, pull_pad=300)
    assert proc.returncode == 0, proc.stdout
    first = proc.stdout.splitlines()[0]
    assert first == f"{LINE}{GOAL} for this session (status in-progress). The full goal record follows.", first
    out = proc.stdout
    assert out.index(LINE) < out.index(PULL_MARKER) < out.index('"claimed_by"'), (
        "the result line, then the held pull output, then the goal JSON")


def test_the_line_is_inside_the_preview_of_a_cut_output(tmp_path):
    """The case it exists for: a record far past the inline limit, behind a long pull."""
    proc = _run(tmp_path, reply={"ok": True, "goal": _goal(description="d" * 40_000)}, pull_pad=3_000)
    assert proc.returncode == 0, proc.stdout[:500]
    assert len(proc.stdout) > INLINE, "the output must be past the cut, or this proves nothing"
    preview = proc.stdout[:PREVIEW]
    assert f"{LINE}{GOAL} for this session" in preview, preview[:300]
    # Control: the record's own success marker is past the preview -- the defect's shape.
    assert '"executed_by_sid"' not in preview


def test_stdout_stays_the_goal_json_alone(tmp_path):
    goal = _goal()
    proc = _run(tmp_path, reply={"ok": True, "goal": goal}, merged=False)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == json.dumps(goal, indent=2, ensure_ascii=False) + "\n"
    assert proc.stderr.splitlines()[0].startswith(f"{LINE}{GOAL} for this session"), proc.stderr


def test_a_record_naming_another_session_says_so(tmp_path):
    proc = _run(tmp_path, reply={"ok": True, "goal": _goal(executed_by_sid="0" * 32)})
    first = proc.stdout.splitlines()[0]
    assert first.startswith(f"{LINE}{GOAL}, but its executed_by_sid is not this session's"), first


def test_without_a_session_id_it_says_it_did_not_compare(tmp_path):
    proc = _run(tmp_path, reply={"ok": True, "goal": _goal()}, sid="")
    first = proc.stdout.splitlines()[0]
    assert first.startswith(f"{LINE}{GOAL}, not compared with this session"), first


def test_a_refusal_prints_no_claimed_line(tmp_path):
    proc = _run(tmp_path, reply={"error": "already_claimed", "goal_id": GOAL}, rc=2)
    assert proc.returncode != 0
    assert "already_claimed" in proc.stdout, "control: the refusal itself must still be printed"
    assert LINE not in proc.stdout


def test_a_non_worker_claim_is_unchanged(tmp_path):
    proc = _run(tmp_path, reply={"ok": True, "goal": _goal()}, worker=False)
    assert proc.returncode == 0, proc.stdout
    assert LINE not in proc.stdout
    assert proc.stdout.startswith("{"), "a non-worker's merged output still opens with the goal JSON"
