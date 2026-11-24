"""test_goal_selector_applog_sampling.py -- .

Every goal-selector select appended one entry to the SHARED meta-strategy file's
applications_log through a locked whole-file read-modify-write. Measured 2026-11-22 on the
worker Bodies: 3-18 s of a selection's main thread, 20-25 appends an hour fleet-wide, and no
reader decides on the log. _record_strategy_application now skips the locked write while the
LOCAL copy already holds an entry younger than _APPLICATIONS_LOG_MIN_INTERVAL_S.

What this file pins: a recent entry skips the write and says so on stderr; an old entry, a
missing or unreadable file, a missing or empty log and unreadable stamps all still append
(fail-open to the old behaviour); a future-stamped entry (skewed clock) cannot hold the
window open; the window edge; the residence short-circuit still runs first; and, end to end
with the real locked writer, a second call inside the window adds nothing.
"""

from __future__ import annotations

import importlib
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector.py needs MIND_AGENT to load; capture-restore so the env cannot
# leak into other tests (rb-1096, guard-588).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

WINDOW = gs._APPLICATIONS_LOG_MIN_INTERVAL_S


def _stamp(seconds_ago):
    return (datetime.now() - timedelta(seconds=seconds_ago)).isoformat(timespec="seconds")


def _strategy(tmp_path, log=None, raw=None):
    p = tmp_path / "goal-selection-strategy.yaml"
    if raw is not None:
        p.write_text(raw, encoding="utf-8")
    elif log is not None:
        p.write_text(yaml.safe_dump({"weights": {"priority": 1.0}, "applications_log": log}),
                     encoding="utf-8")
    return p


@pytest.fixture
def writes(monkeypatch):
    """Resident agent; the locked writer replaced by a recorder."""
    calls = []
    monkeypatch.setattr(gs, "_agent_is_resident", lambda: True)
    monkeypatch.setattr(gs, "locked_modify_yaml", lambda path, fn, *a, **k: calls.append(str(path)))
    return calls


def test_a_recent_entry_skips_the_locked_write_and_says_so(tmp_path, writes, capsys):
    p = _strategy(tmp_path, log=[{"ts": _stamp(60), "agent": "alpha", "sid": "x", "summary": {}}])
    gs._record_strategy_application(p, {"skill": "t"})
    assert writes == []
    assert "sampled out" in capsys.readouterr().err


def test_an_old_entry_appends(tmp_path, writes):
    p = _strategy(tmp_path, log=[{"ts": _stamp(WINDOW + 300)}])
    gs._record_strategy_application(p, {"skill": "t"})
    assert writes == [str(p)]


@pytest.mark.parametrize("raw", [None, "weights: [unclosed\n", "just a string\n",
                                 "weights: {}\n", "applications_log: []\n",
                                 "applications_log: not-a-list\n"])
def test_fail_open_cases_still_append(tmp_path, writes, raw):
    p = tmp_path / "goal-selection-strategy.yaml"
    if raw is not None:
        p.write_text(raw, encoding="utf-8")
    gs._record_strategy_application(p, {"skill": "t"})
    assert writes == [str(p)], f"raw={raw!r} must keep the old append behaviour"


def test_a_future_stamp_cannot_hold_the_window_open(tmp_path, writes):
    p = _strategy(tmp_path, log=[{"ts": (datetime.now() + timedelta(hours=1)).isoformat(timespec="seconds")}])
    gs._record_strategy_application(p, {"skill": "t"})
    assert writes == [str(p)]


def test_a_recent_entry_counts_even_beside_future_and_unreadable_stamps(tmp_path, writes):
    future = (datetime.now() + timedelta(hours=1)).isoformat(timespec="seconds")
    p = _strategy(tmp_path, log=[{"ts": "garbage"}, {"ts": None}, "not-a-dict", {"ts": future},
                                 {"ts": _stamp(120)}, {"ts": _stamp(WINDOW + 999)}])
    gs._record_strategy_application(p, {"skill": "t"})
    assert writes == []


def test_only_unreadable_stamps_appends(tmp_path, writes):
    p = _strategy(tmp_path, log=[{"ts": "garbage"}, {"no_ts": 1}, "x"])
    gs._record_strategy_application(p, {"skill": "t"})
    assert writes == [str(p)]


@pytest.mark.parametrize("seconds_ago,expect_write", [(WINDOW - 30, False), (WINDOW + 30, True)])
def test_the_window_edge(tmp_path, writes, seconds_ago, expect_write):
    p = _strategy(tmp_path, log=[{"ts": _stamp(seconds_ago)}])
    gs._record_strategy_application(p, {"skill": "t"})
    assert (writes == [str(p)]) is expect_write


def test_residence_short_circuit_still_runs_first(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(gs, "_agent_is_resident", lambda: False)
    monkeypatch.setattr(gs, "_newest_application_age_s", lambda p: seen.append(p))
    monkeypatch.setattr(gs, "locked_modify_yaml", lambda *a, **k: seen.append("write"))
    gs._record_strategy_application(_strategy(tmp_path, log=[]), {"skill": "t"})
    assert seen == []


def test_end_to_end_with_the_real_locked_writer(tmp_path, monkeypatch):
    """Real _fileops.locked_modify_yaml (STORAGE_BACKEND=local under pytest)."""
    monkeypatch.setattr(gs, "_agent_is_resident", lambda: True)
    p = _strategy(tmp_path, log=[])
    gs._record_strategy_application(p, {"skill": "first"})
    log = yaml.safe_load(p.read_text(encoding="utf-8"))["applications_log"]
    assert [e["summary"]["skill"] for e in log] == ["first"]

    gs._record_strategy_application(p, {"skill": "second"})          # inside the window
    log = yaml.safe_load(p.read_text(encoding="utf-8"))["applications_log"]
    assert [e["summary"]["skill"] for e in log] == ["first"]

    data = yaml.safe_load(p.read_text(encoding="utf-8"))           # age the entry past the window
    data["applications_log"][0]["ts"] = _stamp(WINDOW + 60)
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    gs._record_strategy_application(p, {"skill": "third"})
    log = yaml.safe_load(p.read_text(encoding="utf-8"))["applications_log"]
    assert [e["summary"]["skill"] for e in log] == ["first", "third"]
