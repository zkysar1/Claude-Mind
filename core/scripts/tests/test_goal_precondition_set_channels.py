"""goal-precondition-set.py step 4e: a wait on a board channel with no file is refused ().

board-read.sh answers a channel that does not exist with rc 0, so a wait on a mistyped name reads nothing
for ever. The board is a tmp folder and the store pull is a stub: no live store is read (guard-708).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from test_goal_precondition_set_board_tags import PCS, _Store, _main

import _paths
import storage_backend

GATE = "precondition-missing-channel"
OVERRIDE = "--override-missing-channel"


def _wait(flags: str) -> dict:
    return {"type": "command_succeeds", "id": "pc-channel-wait",
            "command": f"bash core/scripts/board-read.sh {flags} --since 7d --json | grep -q msg-1",
            "timeout_seconds": 60}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A board folder with a quiet channel (an empty file), an archive-only one and a segment-only one,
    and a store pull that records each name it is asked for and materializes what the store holds."""
    board = tmp_path / "board"
    board.mkdir()
    (board / "coordination.jsonl").write_text("", encoding="utf-8")
    (board / "findings-archive.jsonl").write_text('{"id": "msg-old"}\n', encoding="utf-8")
    (board / "decisions-2026-12-20.jsonl").write_text('{"id": "msg-seg"}\n', encoding="utf-8")
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path)
    w = SimpleNamespace(board=board, held={}, asked=[], error=None)

    def pull(path, *, op="ensure_local"):
        w.asked.append(path.name)
        if path.name in w.held:
            path.write_text(w.held[path.name], encoding="utf-8")
        return w.error

    monkeypatch.setattr(storage_backend, "ensure_local_before_append", pull)
    return w


def _rows(logged):
    return [(a[1], k) for a, k in logged if a and a[0] == GATE]


# ── 1. which channels the command reads ───────────────────────────────────────

@pytest.mark.parametrize("flags, expected", [
    ("--channel coordination", ["coordination"]),
    ('--channel "decisions"', ["decisions"]),
    ("--channel=product", ["product"]),
    ("--channel coordination --board-channel decisions", ["coordination", "decisions"]),
    ("--board-channel coordination --channel coordination", ["coordination"]),
    ("--author alpha", []),
])
def test_read_channels_reads_every_channel_flag_once(flags, expected):
    assert PCS.read_channels(_wait(flags)) == expected


# ── 2. the verdict ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("channel", ["coordination", "findings", "decisions"])
def test_an_existing_channel_passes_quiet_archived_or_segmented(world, channel):
    assert PCS.channel_file_verdict(_wait(f"--channel {channel}")) == ("pass", None)
    assert world.asked == []


def test_a_channel_with_no_file_is_blocked_and_named(world):
    decision, why = PCS.channel_file_verdict(_wait("--channel coordinaton"))
    assert decision == "block"
    assert "'coordinaton'" in why and OVERRIDE in why
    assert "coordinaton.jsonl" in world.asked  # asked the store before refusing


def test_one_missing_channel_among_existing_ones_is_blocked_and_only_it_is_named(world):
    decision, why = PCS.channel_file_verdict(_wait("--channel coordination --board-channel releases"))
    assert decision == "block" and "'releases'" in why and "'coordination'" not in why


def test_a_channel_only_the_store_holds_is_pulled_and_passes(world):
    world.held["product.jsonl"] = ""
    assert PCS.channel_file_verdict(_wait("--channel product")) == ("pass", None)


def test_a_store_that_cannot_be_read_is_a_fail_open_naming_the_error(world):
    world.error = "ClientError: throttled"
    decision, why = PCS.channel_file_verdict(_wait("--channel product"))
    assert decision == "fail_open"
    assert why.startswith("OSError: the store could not be read") and "throttled" in why


def test_an_unreadable_board_folder_is_a_fail_open(world, monkeypatch, tmp_path):
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path / "nowhere")
    decision, why = PCS.channel_file_verdict(_wait("--channel coordinaton"))
    assert decision == "fail_open" and why.startswith("FileNotFoundError")


def test_a_wait_that_reads_no_channel_is_a_noop_and_opens_no_folder(monkeypatch):
    monkeypatch.setattr(PCS, "_board_dir", lambda: pytest.fail("board folder opened for a wait with no channel"))
    assert PCS.channel_file_verdict({"type": "after_time", "id": "x", "after": "2026-12-20T00:00:00"}) == ("noop", None)


# ── 3. main(): the write path and its gate-firings rows ───────────────────────

def test_main_refuses_names_the_channel_writes_nothing_and_logs_one_block_row(world, monkeypatch, capsys):
    store = _Store()
    rc, _, err, logged = _main(monkeypatch, capsys, store, _wait("--channel coordinaton"))
    assert rc == PCS.RC_USAGE and store.writes == []
    assert "'coordinaton'" in err and "NOTHING WAS WRITTEN" in err
    rows = _rows(logged)
    assert [d for d, _ in rows] == ["block"]
    assert rows[0][1]["trigger_matched"] == "coordinaton" and rows[0][1]["extra"] == {"goal_id": "g-1-01"}


def test_the_refusal_covers_dry_run_too(world, monkeypatch, capsys):
    store = _Store()
    rc, _, _, _ = _main(monkeypatch, capsys, store, _wait("--channel coordinaton"), "--dry-run")
    assert rc == PCS.RC_USAGE and store.writes == []


def test_main_writes_a_wait_on_a_quiet_channel(world, monkeypatch, capsys):
    store = _Store()
    rc, _, _, logged = _main(monkeypatch, capsys, store, _wait("--channel coordination"))
    assert rc == 0 and len(store.writes) == 1
    assert [d for d, _ in _rows(logged)] == ["pass"]


@pytest.mark.parametrize("limit, writes", [({"net_at": "2099-01-01T00:00:00"}, 0), ({}, 1)],
                         ids=["unchanged", "gets-only-its-time-limit"])  # 
def test_an_unchanged_wait_is_not_asked(world, monkeypatch, capsys, limit, writes):
    entry = _wait("--channel coordinaton")
    store = _Store([{**entry, **limit}])
    rc, _, _, logged = _main(monkeypatch, capsys, store, entry)
    assert rc == 0 and len(store.writes) == writes and _rows(logged) == [] and world.asked == []


def test_an_unreadable_board_folder_still_stores_the_wait(world, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path / "nowhere")
    store = _Store()
    rc, _, err, logged = _main(monkeypatch, capsys, store, _wait("--channel coordinaton"))
    assert rc == 0 and len(store.writes) == 1 and "board-channel check could not run" in err
    rows = _rows(logged)
    assert [d for d, _ in rows] == ["fail_open"] and rows[0][1]["gate_error"].startswith("FileNotFoundError")


def test_the_override_writes_the_wait_and_logs_its_reason(world, monkeypatch, capsys):
    store = _Store()
    why = "the run's first post creates it"
    rc, _, _, logged = _main(monkeypatch, capsys, store, _wait("--channel releases"), OVERRIDE, why)
    assert rc == 0 and len(store.writes) == 1
    assert [(d, k["override_reason"]) for d, k in _rows(logged)] == [("override", why)]


@pytest.mark.parametrize("why", ["", "   ", "line one\nline two"])
def test_a_blank_or_two_line_override_is_a_usage_error(world, monkeypatch, capsys, why):
    store = _Store()
    rc, _, err, _ = _main(monkeypatch, capsys, store, _wait("--channel releases"), OVERRIDE, why)
    assert rc == PCS.RC_USAGE and store.writes == [] and f"{OVERRIDE} needs one line" in err


def test_a_missing_channel_is_refused_as_a_channel_before_the_tag_check(world, monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_board_carried", lambda tag, channels: False)
    monkeypatch.setattr(PCS, "_convention_text", lambda: "nothing here")
    store = _Store()
    rc, _, err, logged = _main(monkeypatch, capsys, store, _wait("--channel coordinaton --tag prod-reading"))
    assert rc == PCS.RC_USAGE and "'coordinaton'" in err and "board tag(s)" not in err
    assert [a[0] for a, _ in logged] == [GATE]
