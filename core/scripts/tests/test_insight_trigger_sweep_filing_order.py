""": the per-run cap spends in AGE order across channels, never in channel-file-name order.

Before this change load_triggers() read the board channels sorted by FILE NAME and main() filed
`pending` in that order, so with more typed posts than MAX_GOALS_PER_RUN a channel that sorts late
only saw the capacity the earlier channels left over. Measured 2026-11-30: no goal had been filed
from the findings channel since 2026-11-17, and none of its 27 resolvable typed posts of the last
seven days had converted, among them the only `invalidates` post of a six-run replay.

What this file pins. Each fixture is one where the OLD order and the NEW order DISAGREE, because a
fixture where they agree proves nothing (guard-3092):

  1. oldest-first across channels: a late channel's older posts are filed before an early
     channel's younger ones, and the overflow is the youngest posts;
  2. equal ages break on msg_id, not on the channel they came from;
  3. a post addressed to a role keeps its place in the age order. That is the KEPT decision
     recorded at MAX_GOALS_PER_RUN (no class tier), so a future class tier fails here and sends
     its author to the measured record instead of past it;
  4. `order_inversions` is reported on every run and reads 0;
  5. the same fixture with the OLD order swapped back in reads order_inversions > 0, which is the
     positive control that the instrument can read non-zero at all (a counter that cannot fail
     proves nothing, guard-1082).

Run: py -3 -m pytest core/scripts/tests/test_insight_trigger_sweep_filing_order.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent

SWEEP_PATH = CORE_SCRIPTS / "insight-trigger-sweep.py"
_spec = importlib.util.spec_from_file_location("its_filing_order", SWEEP_PATH)
its = importlib.util.module_from_spec(_spec)
sys.modules["its_filing_order"] = its
_spec.loader.exec_module(its)

CAP = 3


def _stamp(hours_ago):
    return (datetime.now() - timedelta(hours=hours_ago)).isoformat(timespec="seconds")


def _post(msg_id, *, channel, target, hours_ago=None, timestamp=None):
    return json.dumps({
        "id": msg_id,
        "author": "charlie",
        "channel": channel,
        "type": "finding",
        "text": f"order trigger {msg_id}",
        "tags": [f"requires_action_by:{target}", "action_type:extend-filter", "severity:informs"],
        "timestamp": timestamp or _stamp(hours_ago),
    }) + "\n"


@pytest.fixture
def sandbox(monkeypatch, tmp_path: Path):
    """Same sandbox shape as test_insight_trigger_sweep_conservation.py, with a board directory that
    holds several channels and the cap lowered to CAP so a handful of posts overflows it."""
    world = tmp_path / "world"
    board = world / "board"
    board.mkdir(parents=True)
    asp_jsonl = world / "aspirations.jsonl"
    asp_jsonl.write_text("", encoding="utf-8")
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    test_agent = agents_dir / "zeta-test"
    test_agent.mkdir()
    (test_agent / "local-paths.conf").write_text(
        f'WORLD_PATH="{world}"\nMETA_PATH="{tmp_path / "meta"}"\n', encoding="utf-8",
    )
    (test_agent / "aspirations.jsonl").write_text("", encoding="utf-8")

    monkeypatch.setattr(its, "WORLD_ASPS", asp_jsonl)
    # guard-7706 / : pin the run mutex into tmp, and assert the pin took.
    monkeypatch.setattr(its, "SWEEP_LOCK", tmp_path / "insight-trigger-sweep.lock")
    assert its.SWEEP_LOCK.is_relative_to(tmp_path), f"SWEEP_LOCK not under tmp: {its.SWEEP_LOCK}"
    monkeypatch.setattr(its, "BOARD_DIR", board)
    monkeypatch.setattr(its, "_agents_root", lambda: agents_dir)
    # Hermeticity (): never read the REAL registry or roster.
    monkeypatch.setattr(its, "ENV_REGISTRY_DIR", tmp_path / "no-environments")
    monkeypatch.setattr(its, "_self_env", lambda: "test-env")
    monkeypatch.setattr(its, "_local_roster", lambda: (set(), "empty"))
    monkeypatch.setattr(its, "MAX_GOALS_PER_RUN", CAP)

    filed_calls = []

    def fake_file_goal(trigger, *, dry_run=False):
        filed_calls.append(trigger["msg_id"])
        return {"would_file": dry_run, "rc": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(its, "file_goal", fake_file_goal)

    def write_channel(name, *lines):
        (board / f"{name}.jsonl").write_text("".join(lines), encoding="utf-8")

    return {"write_channel": write_channel, "filed_calls": filed_calls}


def _run(argv):
    saved = sys.argv
    sys.argv = ["insight-trigger-sweep.py"] + argv
    try:
        return its.main()
    finally:
        sys.argv = saved


def _seed_three_channels(sandbox):
    """Seven posts across three channels. File-name order is coordination, decisions, findings,
    so the OLD order files c1 c2 c3 and leaves the two oldest posts (f-old 20 h, d-mid 15 h) and
    f-new (10 h) waiting behind younger coordination posts. Oldest-first files f-old, d-mid, f-new."""
    sandbox["write_channel"](
        "coordination",
        _post("msg-c1", channel="coordination", target="alpha", hours_ago=5),
        _post("msg-c2", channel="coordination", target="alpha", hours_ago=4),
        _post("msg-c3", channel="coordination", target="alpha", hours_ago=3),
        _post("msg-c4", channel="coordination", target="alpha", hours_ago=2),
    )
    sandbox["write_channel"]("decisions", _post("msg-d-mid", channel="decisions", target="alpha", hours_ago=15))
    sandbox["write_channel"](
        "findings",
        _post("msg-f-old", channel="findings", target="alpha", hours_ago=20),
        _post("msg-f-new", channel="findings", target="alpha", hours_ago=10),
    )


def test_cap_spends_oldest_first_across_channels(sandbox, capsys):
    _seed_three_channels(sandbox)

    _run(["--json"])
    summary = json.loads(capsys.readouterr().out)

    assert sandbox["filed_calls"] == ["msg-f-old", "msg-d-mid", "msg-f-new"], (
        "the cap must spend on the OLDEST posts whatever channel they sit in; the old file-name "
        f"order would have filed msg-c1 msg-c2 msg-c3. Got {sandbox['filed_calls']}"
    )
    assert summary["scanned"] == 7
    assert summary["filed"] == CAP
    assert summary["overflow"] == 4
    assert {o["msg_id"] for o in summary["overflow_details"]} == {"msg-c1", "msg-c2", "msg-c3", "msg-c4"}, (
        "the overflow must be the YOUNGEST posts"
    )
    assert summary["order_inversions"] == 0
    assert summary["conservation"]["holds"] is True


def test_equal_ages_break_on_msg_id_not_on_channel(sandbox, capsys, monkeypatch):
    same = _stamp(6)
    sandbox["write_channel"]("coordination", _post("msg-zz", channel="coordination", target="alpha", timestamp=same))
    sandbox["write_channel"]("findings", _post("msg-aa", channel="findings", target="alpha", timestamp=same))
    monkeypatch.setattr(its, "MAX_GOALS_PER_RUN", 1)

    _run(["--json"])
    summary = json.loads(capsys.readouterr().out)

    assert sandbox["filed_calls"] == ["msg-aa"], (
        "two posts of one age must order by msg_id on every box; file-name order would file msg-zz"
    )
    assert summary["overflow"] == 1
    assert summary["order_inversions"] == 0


def test_role_addressed_post_keeps_its_place_in_the_age_order(sandbox, capsys, monkeypatch):
    """The KEPT decision at MAX_GOALS_PER_RUN: a goal holder's post spends the cap by age like any
    other. The agent-addressed post is written FIRST in the file, so file order and a class tier that
    puts agent posts first both pick it; only the age order picks the older role-addressed post."""
    sandbox["write_channel"](
        "coordination",
        _post("msg-agent", channel="coordination", target="alpha", hours_ago=5),
        _post("msg-role", channel="coordination", target="g-9-9-holder", hours_ago=10),
    )
    monkeypatch.setattr(its, "MAX_GOALS_PER_RUN", 1)

    _run(["--json"])
    summary = json.loads(capsys.readouterr().out)

    assert sandbox["filed_calls"] == ["msg-role"]
    assert {o["msg_id"] for o in summary["overflow_details"]} == {"msg-agent"}
    assert summary["order_inversions"] == 0


def test_no_overflow_reports_zero_inversions(sandbox, capsys):
    sandbox["write_channel"](
        "findings",
        _post("msg-only-1", channel="findings", target="alpha", hours_ago=3),
        _post("msg-only-2", channel="findings", target="alpha", hours_ago=2),
    )

    _run(["--dry-run", "--json"])
    summary = json.loads(capsys.readouterr().out)

    assert summary["overflow"] == 0
    assert summary["order_inversions"] == 0, "the key is present on every run, the healthy 0 included"


def test_positive_control_old_file_name_order_reads_inversions(sandbox, capsys, monkeypatch):
    """The instrument can read non-zero: swap the OLD order back in over the same fixture and the
    cap files c1 c2 c3 while f-old, d-mid and f-new, all older than c3, wait. 3 inversions."""
    _seed_three_channels(sandbox)
    monkeypatch.setattr(its, "_filing_order_key", lambda t: (t["channel"], t["msg_id"]))

    _run(["--json"])
    summary = json.loads(capsys.readouterr().out)

    assert sandbox["filed_calls"] == ["msg-c1", "msg-c2", "msg-c3"], "the old order is in place"
    assert summary["order_inversions"] == 3


def test_overflow_warning_names_order_inversions(sandbox, capsys):
    _seed_three_channels(sandbox)

    _run([])
    out = capsys.readouterr().out

    assert "4 additional triggers exceeded MAX_GOALS_PER_RUN=3 (order_inversions=0)" in out
