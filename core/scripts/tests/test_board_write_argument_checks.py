"""The board's writer argument rules (P7 review, 2026-12-01).

A channel is ONE path segment under world/board, and a post names its own author: the
calling agent's, or an automation's (_board_paths.AUTOMATION_AUTHORS). Both write lanes take
the rules from _board_paths: board.py (cmd_post, cmd_mark_read) and the daemon's board_write
(post, mark_read). The review found that an agent could post under any name through either
lane and could steer a channel argument out of world/board. This pins the closed doors on
the pure rules, on the CLI lane against a scratch world, and on the daemon handlers. The
daemon's read (GET /v1/board/read, which also appends read receipts with mark_read=1) takes
the same channel rule.

Closing the override does not make a post's author proof of anything: a process that writes
the store directly picks any name. That is why _owner_cite no longer reads the board at all.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "core" / "scripts"
for _p in (SCRIPTS, REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import _board_paths  # noqa: E402
from mind_api.src.endpoints import board as board_read  # noqa: E402
from mind_api.src.endpoints import board_write  # noqa: E402

#: channels the live board holds (2026-12-01), the test fixtures' among them
LIVE_CHANNELS = ("general", "findings", "coordination", "decisions", "fresh-eyes-code",
                 "reasoning", "__guardtest__", "probe-g358221", "test-g12589", "pack-lift")
BAD_CHANNELS = ("", "..", "../x", "a/b", "a\\b", "x:y", "a b", ".hidden", "-x",
                "general\n", "x" * 65)


@pytest.mark.parametrize("channel", LIVE_CHANNELS)
def test_every_channel_the_board_holds_is_a_channel(channel):
    assert _board_paths.channel_refusal(channel) is None


@pytest.mark.parametrize("channel", BAD_CHANNELS)
def test_a_channel_that_is_not_one_segment_is_refused(channel):
    assert _board_paths.channel_refusal(channel)


def test_a_post_names_its_own_author_or_an_automations():
    refuse = _board_paths.author_refusal
    assert refuse("", "alpha") is None and refuse(None, "alpha") is None   # the default
    assert refuse("alpha", "alpha") is None and refuse(" alpha ", "alpha") is None
    assert refuse("owncloud-sync", "alpha") is None
    for other in ("bravo", "zak", "owner", "system", "omni@zds-mind"):
        assert refuse(other, "alpha"), other
    assert refuse("alpha", "")            # no calling agent: no name is its own


def test_the_automation_that_posts_as_itself_is_listed():
    src = (SCRIPTS / "owncloud_sync.py").read_text(encoding="utf-8")
    assert '"--author", "owncloud-sync"' in src
    assert "owncloud-sync" in _board_paths.AUTOMATION_AUTHORS


# -- the CLI lane ------------------------------------------------------------------------

def _scratch(tmp_path: Path):
    world, meta = tmp_path / "world", tmp_path / "meta"
    (world / "board").mkdir(parents=True)
    meta.mkdir()
    return world, meta


def _rows(world: Path, channel: str) -> list:
    """Every post in the channel's files (the live file, or a date segment when
    BOARD_SEGMENTED_CHANNELS names it); a read-receipt row carries no author."""
    rows = []
    for f in sorted((world / "board").glob(f"{channel}*.jsonl")):
        rows += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r for r in rows if "author" in r]


def _cli(world: Path, meta: Path, *argv):
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "alpha",
                "STORAGE_BACKEND": "local"})
    env.pop("MIND_SID", None)
    env.pop("BOARD_SEGMENTED_CHANNELS", None)
    return subprocess.run([sys.executable, str(SCRIPTS / "board.py"), *argv], input="hello",
                          text=True, env=env, cwd=str(REPO_ROOT), capture_output=True,
                          timeout=60)


def test_the_cli_lane_refuses_another_author_and_a_channel_outside_the_board(tmp_path):
    world, meta = _scratch(tmp_path)
    for author in (None, "alpha", "owncloud-sync"):
        argv = ["post", "--channel", "general"] + (["--author", author] if author else [])
        res = _cli(world, meta, *argv)
        assert res.returncode == 0 and res.stdout.strip().startswith("msg-"), res.stderr
    res = _cli(world, meta, "post", "--channel", "general", "--author", "zak")
    assert res.returncode == 1 and "author 'zak'" in res.stderr, res.stderr
    res = _cli(world, meta, "post", "--channel", "../escaped")
    assert res.returncode == 1 and "not a board channel name" in res.stderr, res.stderr
    res = _cli(world, meta, "mark-read", "--channel", "../escaped", "--ids", "msg-1")
    assert res.returncode == 1 and "not a board channel name" in res.stderr, res.stderr
    assert [r["author"] for r in _rows(world, "general")] == ["alpha", "alpha", "owncloud-sync"]
    assert not list(tmp_path.rglob("escaped*")), list(tmp_path.rglob("escaped*"))


# -- the daemon lane ---------------------------------------------------------------------

class _Paths:
    agent_name = "alpha"

    def __init__(self, world):
        self.world = world


class _Ctx:
    def __init__(self, world, query):
        self.paths = _Paths(world)
        self.query = query
        self.body = b"hello"
        self.headers = {"x-mind-agent": "alpha"}


def _call(handler, world, query):
    resp = handler(_Ctx(world, query))
    raw = resp.body.decode("utf-8") if isinstance(resp.body, bytes) else str(resp.body)
    status = getattr(resp, "status", None) or getattr(resp, "status_code", None)
    return status, json.loads(raw)


def test_the_daemon_lane_refuses_another_author_and_a_channel_outside_the_board(tmp_path,
                                                                               monkeypatch):
    monkeypatch.delenv("BOARD_SEGMENTED_CHANNELS", raising=False)
    world, _meta = _scratch(tmp_path)
    for author in ("", "alpha", "owncloud-sync"):
        status, out = _call(board_write.post, world, {"channel": "general", "author": author})
        assert status == 200 and out.get("ok"), (status, out)
    status, out = _call(board_write.post, world, {"channel": "general", "author": "zak"})
    assert status == 400 and out["error"] == "author_refused", (status, out)
    status, out = _call(board_write.post, world, {"channel": "../escaped"})
    assert status == 400 and out["error"] == "invalid_channel", (status, out)
    status, out = _call(board_write.mark_read, world, {"channel": "../escaped", "ids": "msg-1"})
    assert status == 400 and out["error"] == "invalid_channel", (status, out)
    assert [r["author"] for r in _rows(world, "general")] == ["alpha", "alpha", "owncloud-sync"]
    assert not list(tmp_path.rglob("escaped*")), list(tmp_path.rglob("escaped*"))


def _raw(handler, world, query):
    resp = handler(_Ctx(world, query))
    raw = resp.body.decode("utf-8") if isinstance(resp.body, bytes) else str(resp.body)
    return getattr(resp, "status", None) or getattr(resp, "status_code", None), raw


def test_the_daemon_read_refuses_a_channel_outside_the_board(tmp_path, monkeypatch):
    monkeypatch.delenv("BOARD_SEGMENTED_CHANNELS", raising=False)
    world, _meta = _scratch(tmp_path)
    (world / "aspirations.jsonl").write_text('{"id": "asp-1", "goals": []}\n', encoding="utf-8")
    status, out = _call(board_write.post, world, {"channel": "general"})
    assert status == 200 and out.get("ok"), (status, out)
    outside = sorted(p for p in world.rglob("*") if "board" not in p.relative_to(world).parts)
    # the control: a channel read still answers, receipts and all
    status, raw = _raw(board_read.read, world, {"channel": "general", "json": "1",
                                                "mark_read": "1"})
    assert status == 200 and '"hello"' in raw, (status, raw)
    for bad in ("../aspirations", "..", "a/b", "a\\b", ".hidden"):
        status, raw = _raw(board_read.read, world, {"channel": bad, "json": "1",
                                                    "mark_read": "1"})
        assert status == 400 and json.loads(raw)["error"] == "invalid_channel", (bad, status, raw)
    assert sorted(p for p in world.rglob("*")
                  if "board" not in p.relative_to(world).parts) == outside
