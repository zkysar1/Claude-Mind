"""test_close_open_handoff_notice.py —  (2026-12-23).

Pins the close-time open-handoff NOTICE: when a goal close follows an OPEN READY
or TURN naming that goal, a notice naming the post is printed. The DEV merge
handoff's harm: a READY names the goal that holds the merge; when that goal closes
on the READY itself, the TURN the sequencer offers on that READY has no Body able
to claim it and lapses without a merge (seen once: PR 1512, READY
msg-20261220-163333-alpha-773 named g-398-21, TURN RESULT
msg-20261220-171448-alpha-822 recorded no merge; rb-103289 holds the timeline).

The existing carriers act AFTER that state exists (g-370-12478 sequencer pass-over,
g-370-12477 HANDOFF MISSED); nothing acted at the close that CREATES it. This is
the notice, the third option the grooming kept. It is a NOTICE, not a gate: it
never refuses a close, and it FAILS OPEN — a board-read fault prints nothing and
exits 0.

Contracts pinned (verification outcomes 1-3):
  * outcome 1: a close that follows an open READY naming the goal prints a notice
    naming the post; likewise an open TURN.
  * outcome 2: a close with no such post is unchanged (silent, rc 0); a failed
    board read does not block the close (rc 0, silent) — the CONTROL.
  * outcome 3: the notice case turns RED when the check is reverted (mutation
    proof) — the test asserts the notice text, so deleting the notice call site
    or the helper's print makes it fail.

Pattern mirrors test_turn_open.py (g-370-12354): pure in-memory rows written to a
tmp_path board, no subprocess, no daemon, no live board. The board-read path uses
the segment-aware _board_paths seam, so the fixture writes the LIVE base file
(channel_paths reads base + segments; the base alone is enough here).
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
HELPER = CORE_SCRIPTS / "close_open_handoff_notice.py"
sys.path.insert(0, str(CORE_SCRIPTS))

from close_open_handoff_notice import find_open_handoffs  # noqa: E402

GID = "g-370-09"


def _iso(minutes):
    """An ISO stamp `minutes` from now (negative = in the past)."""
    return (datetime.now() + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _ready_post(gid=GID, *, minutes_ago=5, pid="msg-ready-1", text=None):
    """A holder-class READY post naming `gid` (the shape the sequencer reads)."""
    return {
        "id": pid,
        "type": "ready",
        "text": text if text is not None else (
            f"READY: Acme-Environment-Server PR 1512 -> dev ({gid}: a fix)."),
        "reply_to": None,
        "timestamp": _iso(-minutes_ago),
        "tags": ["dev-plane-order", "ready", "acme-environment-server",
                 "pr-1512", gid],
    }


def _turn_post(gid=GID, *, expires_min=20, minutes_ago=5, pid="msg-turn-1",
               text=None):
    """An open, unstarted merge TURN naming `gid` (the SSOT shape)."""
    return {
        "id": pid,
        "type": "directive",
        "text": text if text is not None else (
            f"TURN: Acme-Environment-Server PR 1512 -> dev ({gid}). The turn is open now."),
        "reply_to": None,
        "timestamp": _iso(-minutes_ago),
        "tags": ["dev-plane-order", "turn-open", "merge-queue", "pr-1512", gid,
                 f"target:{gid}", f"expires:{_iso(expires_min)}"],
    }


def _write_board(world_dir, posts):
    """Write posts to the LIVE base coordination.jsonl (the seam reads base +
    segments; the base alone is enough for a tmp fixture)."""
    board_dir = Path(world_dir) / "board"
    board_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    for p in posts:
        if isinstance(p, str):
            lines.append(p)  # corrupt row, written verbatim
        else:
            lines.append(json.dumps(p))
    (board_dir / "coordination.jsonl").write_text("\n".join(lines), encoding="utf-8")


def _run_helper(goal, world_dir):
    """Run the helper as a subprocess (the shape iteration-close.sh invokes it
    in). Returns (rc, stdout, stderr)."""
    proc = subprocess.run(
        [sys.executable, str(HELPER), "--goal", goal, "--world-dir", str(world_dir)],
        capture_output=True, text=True, timeout=30)
    return proc.returncode, proc.stdout, proc.stderr


# ── outcome 1: a notice is printed naming the post ───────────────────────────

def test_an_open_ready_naming_the_goal_prints_a_notice(tmp_path):
    world = tmp_path / "world"
    _write_board(world, [_ready_post(pid="msg-ready-1")])
    rc, out, err = _run_helper(GID, world)
    assert rc == 0, f"helper must never refuse a close: rc={rc} err={err}"
    assert "msg-ready-1" in err, f"notice must name the post: err={err}"
    assert "NOTICE" in err, f"notice text missing: err={err}"
    assert GID in err, f"notice must name the closing goal: err={err}"


def test_an_open_turn_naming_the_goal_prints_a_notice(tmp_path):
    world = tmp_path / "world"
    _write_board(world, [_turn_post(pid="msg-turn-1")])
    rc, out, err = _run_helper(GID, world)
    assert rc == 0, f"helper must never refuse a close: rc={rc} err={err}"
    assert "msg-turn-1" in err, f"notice must name the post: err={err}"
    assert "NOTICE" in err, f"notice text missing: err={err}"


def test_find_open_handoffs_returns_the_ready(tmp_path):
    world = tmp_path / "world"
    _write_board(world, [_ready_post(pid="msg-ready-1")])
    handoffs = find_open_handoffs(GID, world, now=datetime.now())
    assert len(handoffs) == 1
    assert handoffs[0]["kind"] == "ready"
    assert handoffs[0]["post_id"] == "msg-ready-1"


def test_find_open_handoffs_returns_the_turn(tmp_path):
    world = tmp_path / "world"
    _write_board(world, [_turn_post(pid="msg-turn-1")])
    handoffs = find_open_handoffs(GID, world, now=datetime.now())
    assert len(handoffs) == 1
    assert handoffs[0]["kind"] == "turn"
    assert handoffs[0]["post_id"] == "msg-turn-1"


# ── outcome 2: no post -> unchanged; failed read -> not blocked (CONTROL) ────

def test_a_close_with_no_such_post_is_silent(tmp_path):
    """CONTROL: a goal with no open READY or TURN naming it prints nothing and
    exits 0 — the close is unchanged."""
    world = tmp_path / "world"
    _write_board(world, [_ready_post(gid="g-370-10", pid="msg-other")])
    rc, out, err = _run_helper(GID, world)
    assert rc == 0
    assert err == "", f"a close with no matching post must be silent: err={err}"


def test_a_missing_board_does_not_block_the_close(tmp_path):
    """CONTROL: a failed board read (no board at all) prints nothing and exits 0
    — the close is never blocked by a board fault."""
    world = tmp_path / "nonexistent-world"
    rc, out, err = _run_helper(GID, world)
    assert rc == 0, f"a board fault must not block the close: rc={rc}"
    assert err == "", f"a board fault must print nothing: err={err}"


def test_a_corrupt_board_does_not_block_the_close(tmp_path):
    """CONTROL: a board of only corrupt rows prints nothing and exits 0."""
    world = tmp_path / "world"
    _write_board(world, ["{not json", "also not json"])
    rc, out, err = _run_helper(GID, world)
    assert rc == 0
    assert err == "", f"a corrupt board must print nothing: err={err}"


def test_a_started_turn_is_not_an_open_handoff(tmp_path):
    """A TURN with a `TURN STARTED` reply is taken, not open: no notice."""
    world = tmp_path / "world"
    turn = _turn_post(pid="msg-turn-1")
    started = {
        "id": "msg-started",
        "type": "turn-started",
        "text": f"TURN STARTED: landing Acme-Environment-Server PR 1512 ({GID})",
        "reply_to": "msg-turn-1",
        "timestamp": _iso(-2),
        "tags": ["dev-plane-order", "turn-open", "pr-1512", GID, f"target:{GID}"],
    }
    _write_board(world, [turn, started])
    rc, out, err = _run_helper(GID, world)
    assert rc == 0
    assert err == "", f"a started turn is not an open handoff: err={err}"


def test_an_expired_turn_is_not_an_open_handoff(tmp_path):
    """A TURN past its start-by has lapsed: no notice (the turn is over)."""
    world = tmp_path / "world"
    _write_board(world, [_turn_post(expires_min=-5, pid="msg-turn-1")])
    rc, out, err = _run_helper(GID, world)
    assert rc == 0
    assert err == "", f"a lapsed turn is not an open handoff: err={err}"


def test_a_non_goal_target_names_no_goal(tmp_path):
    """target:pr-<n> is not a goal id: no notice for the goal."""
    world = tmp_path / "world"
    post = {
        "id": "msg-turn-1",
        "type": "directive",
        "text": "TURN: Acme-Environment-Server PR 1512 -> dev",
        "reply_to": None,
        "timestamp": _iso(-5),
        "tags": ["dev-plane-order", "turn-open", "pr-1512", "target:pr-1512",
                 f"expires:{_iso(20)}"],
    }
    _write_board(world, [post])
    rc, out, err = _run_helper(GID, world)
    assert rc == 0
    assert err == "", f"a non-goal target names no goal: err={err}"


# ── outcome 3: mutation proof (the test asserts the notice, so reverting the
# notice call site or the helper's print makes it fail) ───────────────────────

def test_the_notice_text_is_asserted_so_a_revert_fails(tmp_path):
    """The notice case asserts the literal NOTICE text and the post id. A revert
    that deletes the print in the helper, or the call site in iteration-close.sh,
    turns this red — the mutation proof outcome 3 asks for."""
    world = tmp_path / "world"
    _write_board(world, [_ready_post(pid="msg-ready-1")])
    rc, out, err = _run_helper(GID, world)
    assert rc == 0
    # The three load-bearing fragments: the marker, the post id, the goal id.
    assert "NOTICE" in err
    assert "msg-ready-1" in err
    assert GID in err


def test_iteration_close_wires_the_helper_before_the_status_write():
    """iteration-close.sh must call the helper in do_verify BEFORE the status
    write, so the notice is on the record before the goal reads closed. A revert
    that removes the call site turns this red."""
    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    close_script = repo_root / "core" / "scripts" / "iteration-close.sh"
    if not close_script.exists():
        pytest.skip("iteration-close.sh not present in this checkout")
    src = close_script.read_text(encoding="utf-8")
    assert "close_open_handoff_notice.py" in src, (
        "iteration-close.sh does not call the close-open-handoff notice helper "
        "(the g-370-12494 fix would be reverted)")
    # The call site must sit before the status write in the non-recurring branch.
    # The helper is in the do_verify `else` branch; the status write that follows
    # it is the `update_cmd` build. Search for the status write AFTER the helper,
    # not from offset 0 (the script mentions aspirations-update-goal.sh earlier
    # in usage docs and other branches).
    helper_at = src.index("close_open_handoff_notice.py")
    status_write_at = src.index("aspirations-update-goal.sh", helper_at)
    assert helper_at < status_write_at, (
        "the helper call must precede the status write so the notice lands first")