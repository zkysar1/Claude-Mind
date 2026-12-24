"""test_turn_open.py —  (2026-12-15).

Pins the open-merge-TURN recogniser SSOT that goal-selector._open_turn_goal_ids,
worker_execute._open_turn_allow_early_reason, and the daemon claim endpoint
(aspirations_write.py) now share (g-370-12354). Before this module every consumer
re-derived "is a TURN open for goal X?" inline and they could drift; the measured
defect was a merge TURN (PR 1470, handoff-watch cause 'open') that lapsed
unstarted because the daemon still refused the open-turn claim the selector had
surfaced.

Contracts pinned:
  * parse_open_turns: an open unstarted TURN is recognised; a TURN with a
    `TURN STARTED` reply (by reply_to id OR by a goal-id in its text) is NOT;
    an expired TURN (expires: in the past) is NOT; a non-goal target
    (`target:pr-<n>`) names no goal and is NOT; a corrupt board row costs that
    row, not the parse; a missing `expires:` tag is treated as still open.
  * open_turn_goal_ids: the set form of the same condition.
  * goal_has_open_turn: reads the board under world_dir/board/ and FAILS OPEN —
    a missing board, an unreadable file, or a parse fault returns False, never
    raises. This is the daemon's claim gate; a board fault must not wedge it.
  * The daemon claim endpoint imports the SSOT (not a re-derivation) and wires
    the admission so an open turn admits a not-yet-due recurring goal.

Pattern mirrors test_goal_selector_open_turn_floor.py (g-370-12303): pure
in-memory rows, no subprocess, no daemon, no live board. The board-read path
uses a tmp_path.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from turn_open import (
    parse_open_turns,
    open_turn_goal_ids,
    goal_has_open_turn,
)

GID = "g-370-09"


def _iso(minutes):
    """An ISO stamp `minutes` from now (negative = in the past)."""
    return (datetime.now() + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _turn_post(gid=GID, *, expires_min=20, minutes_ago=5, pid="msg-turn-1",
               text=None):
    return {
        "id": pid,
        "type": "directive",
        "text": text if text is not None else (
            f"TURN: Vinheim-Web-App PR 1470 -> dev ({gid}). The turn is open now."),
        "reply_to": None,
        "timestamp": _iso(-minutes_ago),
        "tags": ["dev-plane-order", "turn-open", "merge-queue", "pr-1470", gid,
                 f"target:{gid}", f"expires:{_iso(expires_min)}"],
    }


# ── parse_open_turns ────────────────────────────────────────────────────────

def test_an_open_unstarted_turn_is_recognised():
    posts = [_turn_post()]
    result = parse_open_turns(posts, now=datetime.now())
    assert len(result) == 1
    gid, post = result[0]
    assert gid == GID
    assert post["id"] == "msg-turn-1"


def test_a_started_turn_is_not_open():
    """A TURN with a `TURN STARTED` reply (by reply_to id) is taken, not open.
    Fixture text mirrors the measured PR 1470 miss (g-370-12354, handoff-watch
    cause 'open')."""
    turn = _turn_post(pid="msg-turn-1")
    started = {
        "id": "msg-started",
        "type": "turn-started",
        "text": f"TURN STARTED: landing Vinheim-Web-App PR 1470 ({GID})",  # PR 1470 (), handoff-watch cause 'open'
        "reply_to": "msg-turn-1",
        "timestamp": _iso(-2),
        "tags": ["dev-plane-order", "turn-open", "pr-1470", GID, f"target:{GID}"],
    }
    result = parse_open_turns([turn, started], now=datetime.now())
    assert result == [], f"started turn still recognised as open: {result}"


def test_a_started_turn_is_not_open_by_text_gid():
    """A reply whose TEXT carries the goal id closes that goal's turn (:
    a reply carries the gid in its TEXT, not always its tags)."""
    turn = _turn_post(pid="msg-turn-1")
    # reply_to points at a DIFFERENT post id, but the text names GID
    started = {
        "id": "msg-started",
        "type": "turn-started",
        "text": f"TURN STARTED: landing {GID} now",
        "reply_to": "some-other-post",
        "timestamp": _iso(-2),
        "tags": ["dev-plane-order", "turn-open", "pr-1470"],
    }
    result = parse_open_turns([turn, started], now=datetime.now())
    assert result == [], f"text-gid-started turn still recognised as open: {result}"


def test_an_expired_turn_is_not_open():
    """A TURN past its start-by has lapsed: handoff-watch records it as a miss;
    flooring a lapsed goal would hoist work whose turn is over."""
    turn = _turn_post(expires_min=-5)
    result = parse_open_turns([turn], now=datetime.now())
    assert result == []


def test_a_non_goal_target_names_no_goal():
    """target:pr-<n> is not a goal id: no goal is named, so no open turn."""
    post = {
        "id": "msg-turn-1",
        "type": "directive",
        "text": "TURN: Vinheim-Web-App PR 1470 -> dev",
        "reply_to": None,
        "timestamp": _iso(-5),
        "tags": ["dev-plane-order", "turn-open", "pr-1470", "target:pr-1470",
                 f"expires:{_iso(20)}"],
    }
    result = parse_open_turns([post], now=datetime.now())
    assert result == []


def test_a_missing_expires_tag_is_still_open():
    """A TURN with no `expires:` tag is treated as still open (selector parity)."""
    post = _turn_post()
    post["tags"] = [t for t in post["tags"] if not t.startswith("expires:")]
    result = parse_open_turns([post], now=datetime.now())
    assert len(result) == 1
    assert result[0][0] == GID


def test_a_corrupt_row_costs_that_row_not_the_parse():
    """goal_has_open_turn skips a corrupt JSONL row; parse_open_turns likewise
    ignores non-dict entries."""
    posts = [_turn_post(), "not a dict", 42, None]
    result = parse_open_turns(posts, now=datetime.now())
    assert len(result) == 1
    assert result[0][0] == GID


def test_two_open_turns_yield_their_goals():
    posts = [
        _turn_post(gid="g-370-09", pid="msg-a"),
        _turn_post(gid="g-370-10", pid="msg-b"),
    ]
    result = parse_open_turns(posts, now=datetime.now())
    gids = {gid for gid, _ in result}
    assert gids == {"g-370-09", "g-370-10"}


# ── open_turn_goal_ids ───────────────────────────────────────────────────────

def test_open_turn_goal_ids_returns_the_set():
    posts = [_turn_post(gid="g-370-09"), _turn_post(gid="g-370-10", pid="msg-b")]
    assert open_turn_goal_ids(posts, now=datetime.now()) == {"g-370-09", "g-370-10"}


def test_open_turn_goal_ids_empty_on_no_turns():
    assert open_turn_goal_ids([], now=datetime.now()) == set()


# ── goal_has_open_turn (board read, FAILS OPEN) ──────────────────────────────

def _write_board(world_dir, posts):
    board_dir = Path(world_dir) / "board"
    board_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    for p in posts:
        if isinstance(p, str):
            lines.append(p)  # corrupt row, written verbatim
        else:
            lines.append(json.dumps(p))
    (board_dir / "coordination.jsonl").write_text("\n".join(lines), encoding="utf-8")


def test_goal_has_open_turn_reads_the_board(tmp_path):
    world = tmp_path / "world"
    _write_board(world, [_turn_post()])
    assert goal_has_open_turn(GID, world, now=datetime.now()) is True


def test_goal_has_open_turn_false_for_a_different_goal(tmp_path):
    world = tmp_path / "world"
    _write_board(world, [_turn_post(gid="g-370-10")])
    assert goal_has_open_turn(GID, world, now=datetime.now()) is False


def test_goal_has_open_turn_false_when_no_board(tmp_path):
    """Missing board: fail open to False, never raise."""
    world = tmp_path / "nonexistent-world"
    assert goal_has_open_turn(GID, world, now=datetime.now()) is False


def test_goal_has_open_turn_false_on_corrupt_board(tmp_path):
    """A board with only corrupt rows: fail open to False, never raise."""
    world = tmp_path / "world"
    _write_board(world, ["{not json", "also not json"])
    assert goal_has_open_turn(GID, world, now=datetime.now()) is False


def test_goal_has_open_turn_false_on_unreadable_board(tmp_path, monkeypatch):
    """An unreadable board file: fail open to False, never raise."""
    world = tmp_path / "world"
    board_dir = world / "board"
    board_dir.mkdir(parents=True, exist_ok=True)
    board_file = board_dir / "coordination.jsonl"
    board_file.write_text("{}", encoding="utf-8")

    def boom(*a, **kw):
        raise IOError("board unreadable")

    # Patch Path.read_text on the specific file to raise.
    orig = Path.read_text
    def patched(self, *a, **kw):
        if self == board_file:
            raise IOError("board unreadable")
        return orig(self, *a, **kw)
    monkeypatch.setattr(Path, "read_text", patched)
    assert goal_has_open_turn(GID, world, now=datetime.now()) is False


# ── daemon wiring: the endpoint imports the SSOT, not a re-derivation ─────────

def test_daemon_endpoint_imports_the_ssot():
    """aspirations_write.py must import goal_has_open_turn from turn_open —
    the single recogniser — not re-derive the condition inline."""
    # SCRIPT_DIR = core/scripts/tests; parent.parent = core; repo root = one more up.
    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    endpoint = repo_root / "mind_api" / "src" / "endpoints" / "aspirations_write.py"
    if not endpoint.exists():
        pytest.skip("mind_api endpoint not present in this checkout")
    src = endpoint.read_text(encoding="utf-8")
    assert "from turn_open import goal_has_open_turn" in src, (
        "daemon endpoint does not import the SSOT — it may have re-derived the "
        "open-turn condition inline (the drift g-370-12354 was filed against)")
    assert "_goal_open_turn" in src, (
        "daemon endpoint does not reference the imported SSOT predicate")


def test_daemon_endpoint_records_open_turn_admission():
    """The claim summary must record WHY an early claim happened via the open-turn
    path, the same way the --allow-early path records its reason."""
    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    endpoint = repo_root / "mind_api" / "src" / "endpoints" / "aspirations_write.py"
    if not endpoint.exists():
        pytest.skip("mind_api endpoint not present in this checkout")
    src = endpoint.read_text(encoding="utf-8")
    assert "open_turn_admitted" in src, (
        "daemon endpoint does not track the open-turn admission flag")
    assert "open-turn" in src, (
        "daemon claim summary does not record the open-turn admission reason")


# ── : plane-qualified targets (multi-char suffix) ─────────────────
#
# Measured 2026-12-20: PR 1487's TURN (alpha-143, opened 01:48Z, lapsed 02:18Z,
# handoff-watch cause 'open') carried `target:-widget`. The recogniser's
# _GID_RE admitted only a SINGLE-letter suffix (`(?:-[a-z])?`), so the target
# resolved to no goal, the goal never entered open_turn_ids, and BOTH the open-turn
# floor () and the precondition bypass ( — closed 4 days
# earlier, "its fix did not hold") missed it. Every consumer tests membership
# against the goal ids the store holds, and a suffixed goal (-a) is a
# real id too, so every resolution emits the suffixed token AND its g-<asp>-<n>
# prefix: whichever id the store holds matches.

def test_a_plane_qualified_target_resolves_to_its_base_goal():
    """target:-widget names goal : the open TURN is open for
    the BASE id (what the store holds) as well as the suffixed token."""
    post = _turn_post(gid="g-374-2573-widget", pid="msg-turn-widget")
    result = parse_open_turns([post], now=datetime.now())
    gids = {gid for gid, _ in result}
    assert "g-374-2573" in gids, f"base goal not resolved from suffixed target: {gids}"
    assert "g-374-2573-widget" in gids, f"suffixed token lost: {gids}"


def test_open_turn_goal_ids_includes_the_base_for_a_suffixed_target():
    posts = [_turn_post(gid="g-374-2573-widget", pid="msg-turn-widget")]
    gids = open_turn_goal_ids(posts, now=datetime.now())
    assert "g-374-2573" in gids
    assert "g-374-2573-widget" in gids


def test_a_real_suffixed_goal_keeps_its_own_id():
    """A suffixed goal (-a is live in the store) is recognised under
    its OWN id — the base emission must not drop it."""
    posts = [_turn_post(gid="g-370-12419-a", pid="msg-turn-suf")]
    gids = open_turn_goal_ids(posts, now=datetime.now())
    assert "g-370-12419-a" in gids


def test_a_started_reply_with_a_suffixed_target_closes_the_base_turn():
    """A TURN STARTED whose target tag is plane-qualified closes the BASE goal's
    turn too (g-370-12306 text/tag resolution must not drift on the suffix)."""
    turn = _turn_post(gid="g-374-2573-widget", pid="msg-turn-widget")
    started = {
        "id": "msg-started-widget",
        "type": "turn-started",
        "text": "TURN STARTED: landing Acme-Environment-Server PR 1487",
        "reply_to": "some-other-post",          # NOT the turn's id: the tags must answer
        "timestamp": _iso(-2),
        "tags": ["dev-plane-order", "turn-open", "pr-1487",
                 "target:g-374-2573-widget"],
    }
    result = parse_open_turns([turn, started], now=datetime.now())
    assert result == [], f"started turn still recognised as open: {result}"


def test_goal_has_open_turn_admits_the_base_id_of_a_suffixed_turn(tmp_path):
    """The daemon claim gate (goal_has_open_turn) admits the BASE goal when the
    board's open TURN targets its plane-qualified id — the miss PR 1487 filed."""
    world = tmp_path / "world"
    _write_board(world, [_turn_post(gid="g-374-2573-widget", pid="msg-turn-widget")])
    assert goal_has_open_turn("g-374-2573", world, now=datetime.now()) is True
    assert goal_has_open_turn("g-374-2573-widget", world, now=datetime.now()) is True

# ── a start closes the TURN it answers, not every later TURN of the goal ─────

def _started_post(pid, *, reply_to, minutes_ago, text=None):
    return {
        "id": pid,
        "type": "turn-started",
        "text": text or f"TURN STARTED: landing Vinheim-Web-App PR 1470 ({GID})",
        "reply_to": reply_to,
        "timestamp": _iso(-minutes_ago),
        "tags": ["dev-plane-order", "turn-open", "pr-1470", GID, f"target:{GID}"],
    }


def test_an_older_started_turn_does_not_close_a_newer_turn_for_the_same_goal():
    """A recurring goal's earlier TURN was started; its next TURN is open. The start
    replied to the OLD TURN, so it closes that one only (research repo
    mind-code-findings.md, entry 2026-12-15 afternoon ET, finding 1)."""
    old_turn = _turn_post(pid="msg-turn-old", minutes_ago=600, expires_min=-500)
    old_start = _started_post("msg-start-old", reply_to="msg-turn-old", minutes_ago=590)
    new_turn = _turn_post(pid="msg-turn-new", minutes_ago=5)
    posts = [old_turn, old_start, new_turn]
    result = parse_open_turns(posts, now=datetime.now())
    assert [(gid, p["id"]) for gid, p in result] == [(GID, "msg-turn-new")], result
    assert open_turn_goal_ids(posts, now=datetime.now()) == {GID}


def test_an_unthreaded_start_closes_only_the_turns_before_it():
    """A start with no reply_to that names the goal closes the TURNs posted before
    it, not one posted after it; a start after the new TURN still closes it."""
    old_turn = _turn_post(pid="msg-turn-old", minutes_ago=600, expires_min=-500)
    old_start = _started_post("msg-start-old", reply_to=None, minutes_ago=590)
    new_turn = _turn_post(pid="msg-turn-new", minutes_ago=5)
    assert open_turn_goal_ids([old_turn, old_start, new_turn], now=datetime.now()) == {GID}
    late_start = _started_post("msg-start-new", reply_to=None, minutes_ago=2)
    assert open_turn_goal_ids([old_turn, old_start, new_turn, late_start],
                              now=datetime.now()) == set()


def test_goal_has_open_turn_sees_the_newer_turn_past_an_older_start(tmp_path):
    board = tmp_path / "board"
    board.mkdir()
    rows = [_turn_post(pid="msg-turn-old", minutes_ago=600, expires_min=-500),
            _started_post("msg-start-old", reply_to="msg-turn-old", minutes_ago=590),
            _turn_post(pid="msg-turn-new", minutes_ago=5)]
    (board / "coordination.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert goal_has_open_turn(GID, tmp_path, now=datetime.now()) is True
