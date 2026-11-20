"""seed-transplant.sh step 3c also asks box-busy.sh about the DESTINATION (, unit 5).

Step 3c refused a plant when a destination agent-state file read RUNNING. That is the REDUCER
question: a worker Body never writes agent-state, so a destination whose only Body is a worker
read IDLE there. 3c now also runs `box-busy.sh --agents-root "$DEST/agents"` and refuses (exit 4,
the existing 3c code) unless the probe printed a NONE_SEEN verdict AND exited 1.

Hermetic: the destination is a staged tree in tmp_path, and the probe reads ONLY that tree
(--agents-root implies --local-only), so the live box is never consulted. The script is run with
--dry-run --force as a subprocess, exactly as production shells it (guard-920); a plant that
clears 3c goes on to later steps and may exit for other reasons, so the "proceeds" cases assert
"not exit 4 and no box-busy refusal", never exit 0.
"""
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPT = Path(__file__).resolve().parents[1] / "seed-transplant.sh"
MARK = "box-busy.sh did not report NONE_SEEN"


def _dest(tmp_path, case):
    dest = tmp_path / "dest"
    dest.mkdir()
    if case == "no-agents-dir":
        return dest
    agents = dest / "agents"
    agents.mkdir()
    if case == "busy":
        tick = agents / "alpha" / "sessions" / "sid-seed-probe" / "body-heartbeat"
        tick.parent.mkdir(parents=True)
        tick.write_text("tick\n")  # a fresh local tick with no carrier verdict is a live Body
    elif case == "unreadable":
        d = agents / "alpha" / "session"
        d.mkdir(parents=True)
        (d / "body-heartbeat-bad.json").write_text("{not json", encoding="utf-8")
    elif case == "state-running":
        d = agents / "alpha" / "session"
        d.mkdir(parents=True)
        (d / "agent-state").write_text("RUNNING\n")
    return dest


def _plant(dest):
    return subprocess.run(
        [BASH, SCRIPT.as_posix(), dest.as_posix(), "--dry-run", "--force"],
        capture_output=True, text=True, timeout=300,
    )


@pytest.mark.parametrize("case", ["busy", "unreadable"])
def test_refuses_when_the_probe_says_busy_or_unknown(tmp_path, case):
    res = _plant(_dest(tmp_path, case))
    assert res.returncode == 4, (res.returncode, res.stderr[-500:])
    assert MARK in res.stderr and "NO --force override" in res.stderr


def test_the_state_read_still_refuses_on_its_own(tmp_path):
    """Control: an agent-state RUNNING refuses as before (the new probe is ADDED, not a replacement)."""
    res = _plant(_dest(tmp_path, "state-running"))
    assert res.returncode == 4, res.stderr[-500:]
    assert "agent RUNNING at" in res.stderr


@pytest.mark.parametrize("case", ["none", "no-agents-dir"])
def test_proceeds_past_3c_when_nothing_is_seen(tmp_path, case):
    res = _plant(_dest(tmp_path, case))
    assert res.returncode != 4, (res.returncode, res.stderr[-500:])
    assert MARK not in res.stderr
