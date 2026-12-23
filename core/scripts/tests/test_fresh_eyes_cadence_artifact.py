""" - a cadence stamp with no ritual artifact is not a firing.

THE DEFECT: the cadence gate trusted every stamp. A write with no ritual behind
it (measured: a test whose writes reached the live stores) marked a review as
run, and the whole review window was silently spent. A real ritual leaves a
staged briefing and a completion post on the general board, so a stamp older
than the artifact window with neither is now treated as not-a-firing.

Hermetic: config, counts, working memory, the shared stamp and the board are
stubbed, and the briefing folders live under tmp_path.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

SLOT = "last_fresh_eyes_review"
TAG = "fresh-eyes-review"
NOT_A_FIRING = "is not a firing"


@pytest.fixture
def mod():
    spec = importlib.util.spec_from_file_location(
        "fresh_eyes_cadence_check_artifact",
        str(SCRIPT_DIR / "fresh-eyes-cadence-check.py"),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _at(hours_ago: float) -> datetime:
    return datetime.now() - timedelta(hours=hours_ago)


def _iso(hours_ago: float) -> str:
    return _at(hours_ago).strftime("%Y-%m-%dT%H:%M:%S")


def _post(hours_ago, author="alpha", tags=(TAG,), pid="msg-ritual"):
    return {"id": pid, "author": author, "timestamp": _iso(hours_ago),
            "tags": list(tags)}


def _span():
    """Unrelated posts on both sides of a 10h-old stamp's window [12h, 4h ago],
    so an absence inside the window is a real absence."""
    return [_post(15, author="zeta", tags=("status",), pid="msg-before"),
            _post(0.1, author="zeta", tags=("status",), pid="msg-after")]


def _stamp(hours_ago=10.0, count=70, **extra):
    return {"timestamp": _iso(hours_ago), "goals_count_at_last_fire": count, **extra}


def _wire(monkeypatch, mod, tmp_path, *, slot_value, current=80, board=None,
          artifact_tag=TAG, me="alpha", team_stamp=None, current_world=None):
    """Return (board_reads, slot_writes). board=None means the board must not be
    read at all; an exception instance is raised by the read."""
    block = {"goal_cadence": 25, "wm_slot": SLOT, "min_session_goals": 0,
             "report_glob": "fresh-eyes-[0-9]*.md"}
    if artifact_tag:
        block["artifact_tag"] = artifact_tag
    if team_stamp is not None:
        block["team_aware"] = True
    monkeypatch.setattr(mod, "_load_yaml", lambda _p: {"fresh_eyes_review": block})
    monkeypatch.setattr(
        mod, "count_completed_goals",
        lambda world_only=False: current_world if world_only else current)
    monkeypatch.setattr(
        mod, "wm_slot_value", lambda name: slot_value if name == SLOT else {})
    monkeypatch.setattr(
        mod, "team_stamp_value",
        lambda name: None if str(name).endswith("__inflight_claim") else team_stamp)
    monkeypatch.setattr(mod._paths, "agent_dir",
                        lambda name: tmp_path / "agents" / name)
    reads, writes = [], []

    def fake_board(hours):
        reads.append(hours)
        if board is None:
            raise AssertionError("the board must not be read here")
        if isinstance(board, BaseException):
            raise board
        return list(board)

    def fake_run(cmd, **kw):
        writes.append(kw.get("input"))

        class _R:
            returncode = 0
            stdout = ""
            stderr = ""

        return _R()

    monkeypatch.setattr(mod, "_board_posts", fake_board)
    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    if me:
        monkeypatch.setenv("MIND_AGENT", me)
    else:
        monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.setattr(sys, "argv", ["fresh-eyes-cadence-check.py"])
    return reads, writes


def _briefing(tmp_path, when: datetime, sub="temp/drained", agent="alpha"):
    folder = tmp_path / "agents" / agent / sub
    folder.mkdir(parents=True, exist_ok=True)
    name = "fresh-eyes-" + when.strftime("%Y-%m-%dT%H-%M-%S") + ".md"
    (folder / name).write_text("briefing\n", encoding="utf-8")


# ── the per-agent (working memory) stamp ────────────────────────────────────

def test_stamp_with_no_artifact_does_not_hold_the_gate(mod, monkeypatch, tmp_path, capsys):
    """diff 10 < cadence 25 would noop, but nothing shows the ritual ran."""
    reads, writes = _wire(monkeypatch, mod, tmp_path, slot_value=_stamp(), board=_span())
    rc = mod.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert NOT_A_FIRING in out and "g-115-6065" in out, out
    assert reads, "the verdict must come from a board read"
    assert writes == [], "the gate must not re-stamp a slot it judged unproven"


def test_completion_post_holds_the_gate(mod, monkeypatch, tmp_path, capsys):
    """POSITIVE CONTROL: the same stamp with its ritual's post noops as before."""
    _wire(monkeypatch, mod, tmp_path, slot_value=_stamp(),
          board=_span() + [_post(9.9)])
    rc = mod.main()
    out = capsys.readouterr().out
    assert rc == 1, out
    assert NOT_A_FIRING not in out, out


# Rows are builders: a post stamped at import ages while the chunk runs and
# drifts into or out of the window the test is about ().
@pytest.mark.parametrize("post", [
    pytest.param(partial(_post, 9.9, author="bravo"), id="another-agent"),
    pytest.param(partial(_post, 9.9, tags=("fresh-eyes-program",)), id="sibling-ritual-tag"),
    pytest.param(partial(_post, 3.0), id="after-the-window"),
    pytest.param(partial(_post, 13.0), id="before-the-lead"),
])
def test_a_post_that_is_not_this_rituals_does_not_count(mod, monkeypatch, tmp_path, post):
    _wire(monkeypatch, mod, tmp_path, slot_value=_stamp(), board=_span() + [post()])
    assert mod.main() == 0


@pytest.mark.parametrize("sub", ["temp", "temp/drained"])
def test_staged_briefing_proves_the_ritual_without_a_board_read(mod, monkeypatch, tmp_path, sub):
    _briefing(tmp_path, _at(10.1), sub=sub)
    reads, _ = _wire(monkeypatch, mod, tmp_path, slot_value=_stamp(), board=None)
    assert mod.main() == 1
    assert reads == []


def test_briefing_written_long_before_the_stamp_does_not_count(mod, monkeypatch, tmp_path):
    _briefing(tmp_path, _at(13.0))
    _wire(monkeypatch, mod, tmp_path, slot_value=_stamp(), board=_span())
    assert mod.main() == 0


@pytest.mark.parametrize("slot_value, why", [
    pytest.param(partial(_stamp, hours_ago=1.0), "younger than the window", id="young"),
    pytest.param(partial(_stamp, hours_ago=24 * 40), "past the lookback", id="old"),
    pytest.param(lambda: {"timestamp": "0000-00-00T00:00:00",
                          "goals_count_at_last_fire": 70, "seeded_for_stagger": True},
                 "a seed claims no firing", id="seed"),
    pytest.param(partial(_stamp, auto_reconciled=True), "re-stamped from a briefing",
                 id="auto-reconciled"),
])
def test_stamps_that_cannot_be_judged_are_trusted(mod, monkeypatch, tmp_path, slot_value, why):
    reads, _ = _wire(monkeypatch, mod, tmp_path, slot_value=slot_value(), board=None)
    assert mod.main() == 1, why
    assert reads == [], why


def test_unreadable_board_trusts_the_stamp(mod, monkeypatch, tmp_path):
    reads, _ = _wire(monkeypatch, mod, tmp_path, slot_value=_stamp(),
                     board=mod._rt.RtError("daemon unreachable (test)"))
    assert mod.main() == 1
    assert reads, "the read must have been tried"


@pytest.mark.parametrize("board", [
    pytest.param(lambda: [_post(15, author="zeta", tags=("status",)),
                          _post(5, author="zeta", tags=("status",))],
                 id="stops-inside-the-window"),
    pytest.param(lambda: [_post(0.1, author="zeta", tags=("status",))],
                 id="starts-after-the-lead"),
    pytest.param(list, id="empty"),
])
def test_a_board_read_that_does_not_span_the_window_proves_nothing(mod, monkeypatch, tmp_path, board):
    _wire(monkeypatch, mod, tmp_path, slot_value=_stamp(), board=board())
    assert mod.main() == 1


def test_block_without_artifact_tag_never_reads_the_board(mod, monkeypatch, tmp_path):
    reads, _ = _wire(monkeypatch, mod, tmp_path, slot_value=_stamp(),
                     artifact_tag=None, board=None)
    assert mod.main() == 1
    assert reads == []


def test_without_an_agent_name_the_stamp_is_not_judged(mod, monkeypatch, tmp_path):
    reads, _ = _wire(monkeypatch, mod, tmp_path, slot_value=_stamp(), me="", board=None)
    assert mod.main() == 1
    assert reads == []


# ── the shared (team-state) stamp ───────────────────────────────────────────

def _shared(monkeypatch, mod, tmp_path, *, fired_by, board):
    """Per-agent diff 30 >= 25 would fire; the shared stamp (world diff 15) holds."""
    old_own = {"timestamp": _iso(24 * 90), "goals_count_at_last_fire": 70}
    return _wire(
        monkeypatch, mod, tmp_path, slot_value=old_own, current=100,
        current_world=80, board=board,
        team_stamp={"timestamp": _iso(10), "world_goals_count_at_last_fire": 65,
                    "fired_by": fired_by})


def test_shared_stamp_with_no_artifact_stops_suppressing(mod, monkeypatch, tmp_path, capsys):
    _, writes = _shared(monkeypatch, mod, tmp_path, fired_by="bravo", board=_span())
    rc = mod.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "shared_cadences." in out and NOT_A_FIRING in out, out
    assert writes == []


def test_shared_stamp_with_its_fired_by_post_still_suppresses(mod, monkeypatch, tmp_path, capsys):
    _shared(monkeypatch, mod, tmp_path, fired_by="bravo",
            board=_span() + [_post(9.9, author="bravo")])
    rc = mod.main()
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "team-aware" in out, out


def test_shared_stamp_is_judged_by_fired_by_not_by_this_agent(mod, monkeypatch, tmp_path):
    _shared(monkeypatch, mod, tmp_path, fired_by="bravo",
            board=_span() + [_post(9.9, author="alpha")])
    assert mod.main() == 0


def test_shared_stamp_with_unknown_fired_by_accepts_any_author(mod, monkeypatch, tmp_path):
    _shared(monkeypatch, mod, tmp_path, fired_by="unknown",
            board=_span() + [_post(9.9, author="zeta")])
    assert mod.main() == 1


# ── the daemon seam ─────────────────────────────────────────────────────────

def test_board_posts_reads_the_general_channel_as_jsonl(mod, monkeypatch):
    seen = {}

    def fake_rt_call(method, path, query=None, **kw):
        seen.update(method=method, path=path, query=query)
        return 'noise\n{"id": "a"}\n\n[1]\n{"id": "b"}\n'

    monkeypatch.setattr(mod._rt, "rt_call", fake_rt_call)
    assert mod._board_posts(58) == [{"id": "a"}, {"id": "b"}]
    assert seen == {"method": "GET", "path": "/v1/board/read",
                    "query": {"channel": "general", "since": "58h", "json": "1"}}


# ── the producer/consumer seam: skill steps vs gate config ──────────────────

RITUAL_BLOCKS = ["fresh_eyes_review", "fresh_eyes_program", "fresh_eyes_tree"]


@pytest.mark.parametrize("block", RITUAL_BLOCKS)
def test_each_ritual_skill_stages_and_finishes_through_its_own_block(block):
    """The gate looks for `artifact_tag` and reads `wm_slot`. The skill no longer
    types either: it names its block, and fresh-eyes-finish.sh reads both from it
    (test_fresh_eyes_finish.py pins that the script posts the tag and ticks the slot)."""
    cfg = yaml.safe_load((PROJECT_ROOT / "core" / "config" / "aspirations.yaml")
                         .read_text(encoding="utf-8"))
    assert cfg[block]["artifact_tag"] and cfg[block]["wm_slot"], block
    skill = (PROJECT_ROOT / ".claude" / "skills" / block.replace("_", "-") / "SKILL.md"
             ).read_text(encoding="utf-8")
    for cmd in ("stage", "finish"):
        call = (r"^\s*Bash: bash core/scripts/fresh-eyes-finish\.sh " + cmd
                + r" --config-block " + re.escape(block) + r"(?![\w-])")
        assert re.search(call, skill, re.MULTILINE), f"{block}: no {cmd} call on its block"
    assert not re.search(r"\|\s*bash core/scripts/board-post\.sh --channel general", skill), \
        f"{block}: a hand-typed completion post is back beside the finish call"


def test_the_three_rituals_use_distinct_completion_tags():
    cfg = yaml.safe_load((PROJECT_ROOT / "core" / "config" / "aspirations.yaml")
                         .read_text(encoding="utf-8"))
    tags = [cfg[b]["artifact_tag"] for b in RITUAL_BLOCKS]
    assert len(set(tags)) == len(tags), tags
