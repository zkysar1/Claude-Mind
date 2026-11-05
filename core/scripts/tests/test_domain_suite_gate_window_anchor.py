"""test_domain_suite_gate_window_anchor.py -- the gate's changed-since window opens at the EARLIER of the
goal's `started` and its current `claimed_at` (g-115-14172).

`claimed_at` is the CURRENT claim's stamp. A goal whose domain scripts were edited under an earlier claim,
then released and re-claimed, has no file newer than it, so the close ran no suite and printed no line
(g-374-1247: the first close ran the suite for 18 minutes and refused on a new red; after the fix, release
and re-claim, the second close took about 20 s and exit 0). `started` is stamped once, at the first claim
(setdefault in the claim endpoint), and survives release and re-claim, so it reaches back to those edits.

Every file under the world's scripts is given ONE mtime, inside the window the record under test opens or
outside it, so the record alone decides what counts as newer than the window. A tree left at its creation
time is newer than every claim: the first test would then pass at the unfixed gate, for the wrong reason.

  1. the defect: edits between `started` and `claimed_at` still run the suite;
  2. controls: a record with no `started`, or `started` equal to `claimed_at`, keeps the old window;
  3. the EARLIER of the two wins, so the rule is not just "use `started`";
  4. an unreadable `started` is ignored, and `started` alone still opens a window when `claimed_at` is gone.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_domain_suite_gate_own_writes import (  # noqa: E402
    SID,
    _evaluate,
    _gate,
    _ledger,
    _row,
    _tree,
)

NOW = datetime.now().replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _ago(**delta) -> datetime:
    return NOW - timedelta(**delta)


def _unit(monkeypatch, tmp_path, rec: dict, edited_at: datetime):
    """(gate, world, root, ledger, marker): the world's scripts all last written at `edited_at`,
    one edit-log row of THIS session's for pkg/config.py at that time, and `rec` as the goal's record."""
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, scripts = _tree(tmp_path, marker)
    when = edited_at.timestamp()
    for p in [scripts, *scripts.rglob("*")]:
        os.utime(p, (when, when))
    g.claim_record = lambda goal, source: {"id": goal, **rec}
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, when)])
    return g, world, root, ledger, marker


# ─── 1. the defect ────────────────────────────────────────────────────────

def test_edits_between_started_and_claimed_at_still_run_the_suite(monkeypatch, tmp_path, capsys):
    # First claim 3 h ago, edits 2 h ago, released, re-claimed 30 min ago, closed now by the same session.
    rec = {"started": _iso(_ago(hours=3)), "claimed_at": _iso(_ago(minutes=30)),
           "claimed_by_sid": SID, "executed_by_sid": SID}
    g, world, root, ledger, marker = _unit(monkeypatch, tmp_path, rec, _ago(hours=2))
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "pass", doc
    assert marker.exists(), "the runner hook did not run: the edits made under the first claim were skipped"
    assert [t[0] for t in doc["touched"]] == ["pkg/config.py"]


# ─── 2. controls: the old window where there is nothing earlier ───────────

@pytest.mark.parametrize("started", [None, "claimed"], ids=["no-started", "started-equals-claimed_at"])
def test_a_goal_claimed_once_keeps_the_claimed_at_window(monkeypatch, tmp_path, capsys, started):
    # The ordinary close: edits older than the one claim are not this unit's, so nothing runs.
    claimed = _iso(_ago(minutes=30))
    rec = {"claimed_at": claimed, "claimed_by_sid": SID, "executed_by_sid": SID}
    if started:
        rec["started"] = claimed
    g, world, root, ledger, marker = _unit(monkeypatch, tmp_path, rec, _ago(hours=2))
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "noop", doc
    assert not marker.exists(), "the suite ran for edits that predate the only claim"
    assert "no domain script modified since " + claimed in doc["reason"]


# ─── 3. the earlier of the two, not simply `started` ──────────────────────

def test_the_earlier_stamp_wins_even_when_started_is_the_later_one(monkeypatch, tmp_path, capsys):
    # started 10 min ago, claimed_at 30 min ago, an edit 20 min ago: only the earlier stamp covers it.
    rec = {"started": _iso(_ago(minutes=10)), "claimed_at": _iso(_ago(minutes=30)),
           "claimed_by_sid": SID, "executed_by_sid": SID}
    g, world, root, ledger, marker = _unit(monkeypatch, tmp_path, rec, _ago(minutes=20))
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "pass" and marker.exists(), doc


# ─── 4. a stamp that cannot be read ───────────────────────────────────────

@pytest.mark.parametrize("edit_age, decision", [({"minutes": 10}, "pass"), ({"hours": 2}, "noop")],
                         ids=["edit-inside-claimed_at", "edit-before-claimed_at"])
def test_an_unreadable_started_is_ignored_and_claimed_at_decides(monkeypatch, tmp_path, capsys, edit_age, decision):
    rec = {"started": "not-a-date", "claimed_at": _iso(_ago(minutes=30)),
           "claimed_by_sid": SID, "executed_by_sid": SID}
    g, world, root, ledger, marker = _unit(monkeypatch, tmp_path, rec, _ago(**edit_age))
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == decision, doc
    assert marker.exists() is (decision == "pass")


def test_started_alone_opens_the_window_when_claimed_at_is_gone(monkeypatch, tmp_path, capsys):
    # A record read after a terminal transition has lost claimed_at (the claim keys are popped) but keeps
    # `started` and executed_by_sid. The edit is 8 h old: outside the 6 h fallback, inside `started`.
    rec = {"started": _iso(_ago(hours=9)), "executed_by_sid": SID}
    g, world, root, ledger, marker = _unit(monkeypatch, tmp_path, rec, _ago(hours=8))
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "pass" and marker.exists(), doc
