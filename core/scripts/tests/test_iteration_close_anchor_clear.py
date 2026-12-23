#!/usr/bin/env python3
"""test_iteration_close_anchor_clear.py —  regression tests.

A completed close left the session's iteration-checkpoint anchor naming the
finished goal for up to 6 h: the only removal of the anchor was the
`rm -f "$AGENT_DIR/session/iteration-checkpoint.json"` inside --phase
productivity-check (the loop's terminal phase), which an assistant or observer
close never reaches, so the owning session kept exporting its finished goal as
MIND_GOAL_ID until the 6 h age gate or its next claim. Measured 2026-11-07 on
g-115-13550 (relay block anchor-clear): at 17:58:56 the file still named
g-115-14366, which completed at 17:11:14.

The fix clears the anchor with the CAS (`loop-state-save.sh clear --if-goal`,
g-115-4990) right after do_verify's status write, guarded completed + not
drained (the checkpoint is the drainer's, g-375-146).

WHAT THESE TESTS PIN, and why both halves:

1. BEHAVIOR (outcome 1): an anchor naming goal A is cleared on A's completed
   close and LEFT ALONE when it names another goal B. The behavior half drives
   `cmd_clear` IN-PROCESS with `_checkpoint_path` monkeypatched — the method
   test_loop_state_clear_if_goal.py recorded as load-bearing after a live
   artifact: the shell-level version (export a tmp dir, call the wrapper)
   LOOKS hermetic and is NOT, because `loop-state-save._agent_dir()` reads
   MIND_AGENT and resolves through `_paths.agent_dir(name)`, so the override
   never reaches it and the "tmp" test destroys the REAL session's checkpoint
   while reporting green (guard-1165 class).

2. CALL SITE (the wiring the behavior test cannot reach): the completed-close
   path in iteration-close.sh must invoke the CAS clear with --if-goal, inside
   the do_verify status-write branch, guarded `GOAL_STATUS == completed` and
   `-z DRAIN`. Pinning the writer says nothing about the wiring — the sibling
   worker-heartbeat defect shipped a correct writer that nothing invoked and
   its tests stayed green throughout (guard-1943).

Outcome 2 (the next claim still writes a new anchor) is pinned by the EXISTING
claim-path tests (test_claim_checkpoint_anchor.py and siblings), which this fix
does not touch; running them is part of this goal's verification, not a new
test here.

Pure unit + source-shape test: tmpdir + monkeypatch + regex over the .sh. No
S3, no daemon, no world I/O.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
PROJECT_ROOT = SCRIPTS.parents[1]
for _p in (str(SCRIPTS), str(PROJECT_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _load(mod_name, file_name):
    spec = importlib.util.spec_from_file_location(mod_name, str(SCRIPTS / file_name))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_lss = _load("loop_state_save_g115_16248", "loop-state-save.py")

ITERATION_CLOSE = SCRIPTS / "iteration-close.sh"


class _Args:
    """Stand-in for the argparse namespace cmd_clear receives."""

    def __init__(self, if_goal=None):
        self.if_goal = if_goal


class _Ckpt:
    """A tmp checkpoint file plus a seed helper (same wrapper shape as
    test_loop_state_clear_if_goal.py: a PosixPath uses __slots__, so the seed
    helper lives on the wrapper, not the Path)."""

    def __init__(self, path):
        self.path = path

    def exists(self):
        return self.path.exists()

    def read_text(self, **kw):
        return self.path.read_text(**kw)

    def write_text(self, text, **kw):
        return self.path.write_text(text, **kw)

    def seed(self, goal_id):
        self.path.write_text(json.dumps({
            "goal_id": goal_id, "aspiration_id": "asp-115",
            "source": "world", "phase": "selected",
            "selected_at": "2026-12-18T00:00:00",
        }), encoding="utf-8")


@pytest.fixture()
def ckpt(tmp_path, monkeypatch):
    """A checkpoint path under tmp_path, with a seed helper."""
    path = tmp_path / "session" / "iteration-checkpoint.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_lss, "_checkpoint_path", lambda: path)
    return _Ckpt(path)


# ─────────────────────────────── behavior (outcome 1) ───────────────────────

def test_anchor_naming_goal_a_is_cleared_on_a_completed_close(ckpt):
    """The defect's own shape: the session that just closed goal A must stop
    exporting A. The completed close routes through the CAS clear; the anchor
    naming A is gone."""
    ckpt.seed("g-115-14366")
    assert _lss.cmd_clear(_Args(if_goal="g-115-14366")) == 0
    assert not ckpt.exists(), "a completed close must clear its own anchor"


def test_anchor_naming_goal_b_is_left_alone_when_close_names_a(ckpt):
    """The CAS half of outcome 1: closing goal A must never unlink an anchor
    naming a DIFFERENT, live goal B — B may be genuinely in flight. A mismatch
    is the writer's normal no-op outcome (exit 0), not an error."""
    ckpt.seed("g-115-9999")
    assert _lss.cmd_clear(_Args(if_goal="g-115-14366")) == 0
    assert ckpt.exists(), "an anchor naming another goal must survive"
    assert json.loads(ckpt.read_text(encoding="utf-8"))["goal_id"] == "g-115-9999"


def test_completed_close_with_no_checkpoint_is_a_silent_no_op(ckpt):
    """An assistant/observer close may run where no checkpoint was ever
    written: the clear must not fail, and must not create anything."""
    assert not ckpt.exists()
    assert _lss.cmd_clear(_Args(if_goal="g-115-14366")) == 0
    assert not ckpt.exists()


# ─────────────────────────── call site pins (the wiring) ────────────────────

def _clear_invocations():
    """Every raw `loop-state-save.sh" clear` invocation in iteration-close.sh,
    each flattened across its line continuations (same shape as the g-357-84
    update pins, so a trailing --if-goal on a continued line is visible)."""
    lines = ITERATION_CLOSE.read_text(encoding="utf-8").splitlines()
    out = []
    for i, ln in enumerate(lines):
        if 'loop-state-save.sh" clear' not in ln:
            continue
        buf, j = [ln], i
        while lines[j].rstrip().endswith("\\") and j + 1 < len(lines):
            j += 1
            buf.append(lines[j])
        out.append(" ".join(x.strip() for x in buf))
    return out


def test_completed_close_path_calls_the_cas_clear():
    """The fix's call site exists at all: exactly one raw clear invocation in
    iteration-close.sh, and it forwards --if-goal (the CAS is inert without
    the flag — the same guard-1802 shape the g-357-84 update pins catch)."""
    invs = _clear_invocations()
    assert len(invs) == 1, (
        "expected exactly 1 raw `loop-state-save.sh clear` invocation in "
        "iteration-close.sh; found:\n" + "\n".join(invs))
    assert "--if-goal" in invs[0], (
        f"the clear call does not forward the goal identity: {invs[0]}")


def test_clear_sits_inside_the_do_verify_status_write_branch():
    """The clear must run AFTER the status write landed and BEFORE the
    owed-close sentinel, inside do_verify — a pre-write clear would strand the
    loop with no anchor on a close that then fails, and a post-phase clear is
    what the defect was."""
    text = ITERATION_CLOSE.read_text(encoding="utf-8")
    body = text.split("\ndo_verify() {", 1)[1].split("\n}", 1)[0]
    inv = [ln for ln in body.splitlines() if 'loop-state-save.sh" clear' in ln]
    assert len(inv) == 1, (
        "the clear invocation must live inside do_verify; found "
        f"{len(inv)}")
    # Order: status write, then clear, then the owed-close sentinel comment.
    i_write = body.index('status write:"')
    i_clear = body.index('loop-state-save.sh" clear')
    i_sentinel = body.index("Owed-close sentinel (g-115-11905)")
    assert i_write < i_clear < i_sentinel, (
        "clear must sit between the status write and the owed-close sentinel")


def test_clear_is_guarded_completed_and_not_drained():
    """The two guards the fix's own comment names: completed-only (a blocked
    or skipped status must not clear — the goal is not finished) and not
    drained (the checkpoint is the drainer's, g-375-146)."""
    text = ITERATION_CLOSE.read_text(encoding="utf-8")
    body = text.split("\ndo_verify() {", 1)[1].split("\n}", 1)[0]
    lines = body.splitlines()
    inv_idx = next(i for i, ln in enumerate(lines)
                   if 'loop-state-save.sh" clear' in ln)
    # Walk back to the enclosing if: the guard line precedes the invocation.
    guard_lines = [ln for ln in lines[max(0, inv_idx - 3):inv_idx]]
    joined = " ".join(g.strip() for g in guard_lines)
    assert '"$GOAL_STATUS" == "completed"' in joined, (
        "the clear must be guarded on completed status")
    assert '-z "$DRAIN"' in joined, (
        "the clear must be skipped on a drained close (checkpoint is the "
        "drainer's, g-375-146)")
    # And the invocation itself must stay fail-open.
    assert "|| true" in lines[inv_idx + 1] or "|| true" in lines[inv_idx], (
        "|| true must stay: the status write is the close, and a clear "
        "failure must not abort do_verify")