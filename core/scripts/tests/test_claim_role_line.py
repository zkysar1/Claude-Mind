"""aspirations-claim.sh tells a worker Body what a role reason is, second in its output ().

When the role check cannot judge a goal (undetermined: no skill, or one the table does not map),
Phase 2.9 leaves the call to the Body. Measured 2026-11-18 over 24 h: all 79 worker claims read
undetermined, and 8 of the 10 claims on two Bodies ended in a role release citing a missing skill,
role field or one-unit line. A role release hides the goal from every worker for 24 h, and a worker
closed one of those goals the same day.

Pinned here: on a worker (BODY_WM_PATH set), a successful claim of an undetermined goal prints one
`[aspirations-claim] ROLE:` line right after the CLAIMED line, ahead of the held pull output; a
judged goal (eligible, reducer-only), a non-worker and a refusal print none; stdout stays the goal
JSON alone. The line ran behind a per-session trial flag on two Bodies first (2026-11-18/19): role
releases naming no reducer-only action fell from 8 of 10 claims to 1 of 10, so it is on for every
worker Body.

HARNESS: test_claim_verdict_line.py's (the real wrapper in test_claim_start_flag.py's tmp tree),
with the worker_execute.py stub answering the role word the test names.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from reducer_selection_policy import ROLE_RELEASE_ACTS  # noqa: E402
from test_claim_closed_pipe_effects import PULL_MARKER  # noqa: E402
from test_claim_start_flag import GOAL, LAUNCHER, _tree  # noqa: E402
from test_claim_verdict_line import INLINE, LINE, PREVIEW, RUNTIME_STUB, SID, _goal  # noqa: E402

ROLE = "[aspirations-claim] ROLE: "
WORD_STUB = "import os, sys\nsys.stdin.read()\nprint(os.environ.get('STUB_ROLE_WORD', ''))\n"
REDUCER_ONLY_WORK = ("tree, reasoning bank or guardrails", "resolving a hypothesis",
                     "draining a capture lane", "consuming worker refs",
                     "pushing this Mind repository's own main",
                     "agent-wide working-memory.yaml")


def _run(tmp_path: Path, *, reply: dict, word: str = "undetermined",
         worker: bool = True, merged: bool = True, rc: int = 0, pull_pad: int = 0):
    wrapper = _tree(tmp_path)
    (wrapper.parent / "_runtime.sh").write_text(RUNTIME_STUB, encoding="utf-8", newline="")
    (wrapper.parent / "worker_execute.py").write_text(WORD_STUB, encoding="utf-8", newline="")
    logs = tmp_path / "logs"
    logs.mkdir()
    replyfile = tmp_path / "reply.json"
    replyfile.write_text(json.dumps(reply), encoding="utf-8")
    body_wm = tmp_path / "sessions" / SID / "working-memory.yaml"
    body_wm.parent.mkdir(parents=True)
    env = dict(os.environ)
    for var in ("MIND_SID", "BODY_WM_PATH", "MIND_GOAL_ID"):
        env.pop(var, None)
    env.update({"MIND_AGENT": "alpha", "MIND_SID": SID, "STUB_LAUNCHER": LAUNCHER,
                "STUB_REPLY": str(replyfile), "STUB_RC": str(rc), "STUB_ROLE_WORD": word,
                "LOG_DIR": str(logs), "PULL_PAD": str(pull_pad)})
    if worker:
        env["BODY_WM_PATH"] = str(body_wm)
    if merged:
        cmd = [BASH, "-c", '"$1" "$2" "$3" 2>&1', "_", BASH, str(wrapper), GOAL]
    else:
        cmd = [BASH, str(wrapper), GOAL]
    proc = subprocess.run(cmd, capture_output=True, timeout=120, cwd=str(tmp_path), env=env)
    proc.stdout = proc.stdout.decode("utf-8", "replace")
    proc.stderr = proc.stderr.decode("utf-8", "replace")
    return proc


def test_an_undetermined_claim_prints_the_role_line_second(tmp_path):
    proc = _run(tmp_path, reply={"ok": True, "goal": _goal()}, pull_pad=300)
    assert proc.returncode == 0, proc.stdout
    lines = proc.stdout.splitlines()
    assert lines[0].startswith(f"{LINE}{GOAL} for this session"), lines[0]
    assert lines[1].startswith(ROLE), lines[1]
    for work in REDUCER_ONLY_WORK:
        assert work in lines[1], work
    # : each one carries the word its release names, or the release is recorded as other.
    for act in ROLE_RELEASE_ACTS:
        assert f"({act})" in lines[1], act
    assert "--reason-kind role --role-act" in lines[1]
    assert "not a missing skill, executable_by_role or one-unit line" in lines[1]
    out = proc.stdout
    assert out.index(ROLE) < out.index(PULL_MARKER) < out.index('"claimed_by"')


def test_the_role_line_is_inside_the_preview_of_a_cut_output(tmp_path):
    proc = _run(tmp_path, reply={"ok": True, "goal": _goal(description="d" * 40_000)},
                pull_pad=3_000)
    assert proc.returncode == 0, proc.stdout[:500]
    assert len(proc.stdout) > INLINE, "the output must be past the cut, or this proves nothing"
    line = next(ln for ln in proc.stdout.splitlines() if ROLE in ln)
    assert line in proc.stdout[:PREVIEW], "the whole line, its acts included, must be in the part a Body reads"


def test_a_judged_goal_gets_no_role_line(tmp_path):
    for i, word in enumerate(("eligible", "reducer-only")):
        sub = tmp_path / word
        sub.mkdir()
        proc = _run(sub, reply={"ok": True, "goal": _goal()}, word=word)
        assert proc.returncode == 0, proc.stdout
        assert ROLE not in proc.stdout, word
    # Control: the stubbed word reaches the wrapper, which still refuses a reducer-only goal.
    assert "ROLE REFUSAL" in proc.stdout


def test_a_non_worker_claim_gets_no_role_line(tmp_path):
    proc = _run(tmp_path, reply={"ok": True, "goal": _goal()}, worker=False)
    assert proc.returncode == 0, proc.stdout
    assert ROLE not in proc.stdout
    assert proc.stdout.startswith("{"), "a non-worker's merged output still opens with the goal JSON"


def test_a_refusal_prints_no_role_line(tmp_path):
    proc = _run(tmp_path, reply={"error": "already_claimed", "goal_id": GOAL}, rc=2)
    assert proc.returncode != 0
    assert "already_claimed" in proc.stdout, "control: the refusal itself must still be printed"
    assert ROLE not in proc.stdout


def test_stdout_stays_the_goal_json_alone(tmp_path):
    goal = _goal()
    proc = _run(tmp_path, reply={"ok": True, "goal": goal}, merged=False)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == json.dumps(goal, indent=2, ensure_ascii=False) + "\n"
    assert proc.stderr.splitlines()[1].startswith(ROLE), proc.stderr[:400]
