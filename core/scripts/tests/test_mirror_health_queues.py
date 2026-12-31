"""mirror_health's agent-queue lane: what the verdict says about agents/*/aspirations.jsonl.

THE DEFECT (g-115-9927, user directive 2026-12-01). The sweeps never walk
agents/, so a queue there could be both-diverged while the streaks file read {}
and mirror-health read "healthy" -- agents/bravo/aspirations.jsonl sat that way
after a git fast-forward re-imposed an older committed blob. The lane records
what a three-way comparison with the store finds; probe() only reads that record,
so the verdict stays file-only and fast (SessionStart runs it).

The CONTROLS carry the weight, because the visible change is a verdict that moves
to wedged: a queue diverged for less than the quiet period must NOT wedge
(a local-first append is not a wedge), a record nobody refreshed must NOT count as
an observation, and a classify() call that never consulted the lane must read
exactly as it did before it existed (guard-4166, guard-1901).
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import mirror_health as mh  # noqa: E402

REL = "agents/bravo/aspirations.jsonl"
T0, T15, T3 = "2026-12-01T10:00:00", "2026-12-01T10:15:00", "2026-12-01T10:03:00"


def _rec(first, last, stale=True, unobserved=None):
    return {"observed": True, "observed_at": last, "checked": 7,
            "states": {"AGREE": 6, "BOTH-DIVERGED": 1},
            "diverged": {REL: {"first_seen": first, "last_seen": last,
                               "stale_copy": stale, "reason": "r"}},
            "unobserved": unobserved or {}, "healed": {}}


def test_a_queue_diverged_past_the_quiet_period_wedges_an_otherwise_healthy_box():
    v = mh.classify({}, 1.0, queues=_rec(T0, T15), queues_age_min=2.0)
    assert v["verdict"] == "wedged"
    assert v["wedged_count"] == 1
    assert v["queue_files"] == {REL: {"minutes": 15.0, "stale_copy": True, "reason": "r"}}
    assert "agent queue" in v["reason"] and "mirror-health.sh --queues" in v["reason"]


def test_a_queue_diverged_for_less_than_the_quiet_period_is_not_yet_a_wedge():
    """CONTROL: a local-first append or a peer write the push lane is about to
    merge looks identical for a few minutes. Wedging on it would be a false alarm."""
    v = mh.classify({}, 1.0, queues=_rec(T0, T3), queues_age_min=2.0)
    assert v["verdict"] == "healthy" and v["queue_files"] == {}
    assert "none both-diverged for long enough to count" in v["reason"]


def test_a_missing_record_says_the_queues_were_not_observed():
    v = mh.classify({}, 1.0, queues=False)
    assert v["verdict"] == "healthy" and v["queues_observed"] is False
    assert "NOT observed" in v["reason"] and "peer-advanced" not in v["reason"]


def test_a_record_older_than_the_window_is_not_an_observation():
    """CONTROL: the lane that wrote it may have stopped. Old news is no news."""
    v = mh.classify({}, 1.0, queues=_rec(T0, T15), queues_age_min=45.0)
    assert v["verdict"] == "healthy" and v["queues_observed"] is False
    assert v["queue_files"] == {} and "NOT observed" in v["reason"]


def test_a_classify_that_never_consulted_the_lane_reads_as_it_always_did():
    """CONTROL: the lane is additive. No queues argument, no new keys, same text."""
    v = mh.classify({}, 1.0)
    assert v["verdict"] == "healthy"
    assert v["reason"].endswith(mh._OLD_SCOPE)
    assert "queue_files" not in v and "queues_observed" not in v


def test_a_queue_wedge_outranks_a_sweep_that_is_not_running():
    """The streaks file being stale says nothing about the queue record."""
    v = mh.classify(None, None, queues=_rec(T0, T15), queues_age_min=2.0)
    assert v["verdict"] == "wedged" and "streaks file absent" in v["reason"]


def test_a_streak_wedge_and_a_queue_wedge_are_both_counted():
    v = mh.classify({"world/x.jsonl": 5}, 1.0, queues=_rec(T0, T15), queues_age_min=2.0)
    assert v["verdict"] == "wedged" and v["wedged_count"] == 2
    assert v["files"] == {"world/x.jsonl": 5} and list(v["queue_files"]) == [REL]


def test_unobserved_queues_are_named_in_the_note():
    v = mh.classify({}, 1.0, queues=_rec(T0, T3, unobserved={"agents/zeta/aspirations.jsonl": "NO-STORE: x"}),
                    queues_age_min=2.0)
    assert "1 unobserved" in v["reason"]


def test_probe_reads_the_queue_record_from_the_runtime_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    (tmp_path / "owncloud-conflict-streaks.json").write_text("{}", encoding="utf-8")
    quiet = mh.probe()
    assert quiet["verdict"] == "healthy" and "NOT observed" in quiet["reason"]
    (tmp_path / "owncloud-agent-queue-drift.json").write_text(
        json.dumps(_rec(T0, T15)), encoding="utf-8")
    wedged = mh.probe()
    assert wedged["verdict"] == "wedged" and list(wedged["queue_files"]) == [REL]


def test_the_cli_prints_the_wedged_queue_and_exits_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    (tmp_path / "owncloud-conflict-streaks.json").write_text("{}", encoding="utf-8")
    (tmp_path / "owncloud-agent-queue-drift.json").write_text(
        json.dumps(_rec(T0, T15)), encoding="utf-8")
    rc = mh.main([])
    out = capsys.readouterr().out
    assert rc == 1 and REL in out and "(stale copy)" in out


def test_queues_cli_prints_the_table_and_exits_by_what_it_found(monkeypatch, capsys):
    rec = _rec(T0, T3)
    rec.update(files={REL: "BOTH-DIVERGED", "agents/zeta/aspirations.jsonl": "AGREE"})
    monkeypatch.setattr(mh, "observe_queues", lambda **k: rec)
    assert mh.main(["--queues"]) == 1
    out = capsys.readouterr().out
    assert "BOTH-DIVERGED" in out and "stale copy" in out and "AGREE" in out
    monkeypatch.setattr(mh, "observe_queues", lambda **k: {"observed": False, "reason": "no backend"})
    assert mh.main(["--queues"]) == 2
    assert "NOT observed" in capsys.readouterr().out


def test_heal_without_queues_is_refused(capsys):
    assert mh.main(["--heal"]) == 2
    assert "--heal needs --queues" in capsys.readouterr().err


def test_observe_if_stale_skips_a_fresh_record_and_reobserves_an_old_one(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    calls = []
    monkeypatch.setattr(mh, "observe_queues", lambda **k: calls.append(k) or {"observed": True})
    rec = tmp_path / "owncloud-agent-queue-drift.json"
    assert mh.observe_queues_if_stale() == {"observed": True}      # no record yet
    rec.write_text("{}", encoding="utf-8")
    assert mh.observe_queues_if_stale() is None                    # fresh: skipped
    old = time.time() - 3600
    os.utime(rec, (old, old))
    assert mh.observe_queues_if_stale() == {"observed": True}      # old: re-observed
    assert len(calls) == 2


def test_observe_if_stale_does_nothing_off_own_cloud(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setattr(mh, "observe_queues", lambda **k: pytest.fail("must not observe"))
    assert mh.observe_queues_if_stale() is None


# ---- the watchdog lane -----------------------------------------------------

@pytest.fixture(scope="module")
def wd():
    spec = importlib.util.spec_from_file_location("agent_watchdog", SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _probe(wd, tmp_path):
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    return wd.MirrorWedgeProbe(ctx)


QWEDGE = {"verdict": "wedged", "wedged_count": 1, "files": {},
          "queue_files": {REL: {"minutes": 15.0, "stale_copy": True, "reason": "r"}}}


def test_the_watchdog_refreshes_the_queue_record_before_it_reads_the_verdict(wd, tmp_path):
    order = []

    class FakeMH:
        @staticmethod
        def observe_queues_if_stale():
            order.append("observe")

        @staticmethod
        def probe():
            order.append("probe")
            return {"verdict": "healthy", "wedged_count": 0, "files": {}}
    probe = _probe(wd, tmp_path)
    probe._close_wedge_goal = lambda v="healthy": {"attempted": False, "detail": None}
    with patch.dict(sys.modules, {"mirror_health": FakeMH}):
        probe.check()
    assert order == ["observe", "probe"]


def test_a_failing_observation_does_not_stop_the_probe_and_a_queue_wedge_escalates(
        wd, tmp_path, capsys):
    class FakeMH:
        @staticmethod
        def observe_queues_if_stale():
            raise RuntimeError("store unreachable")

        @staticmethod
        def probe():
            return QWEDGE
    probe = _probe(wd, tmp_path)
    filed = []
    probe._file_wedge_goal = lambda v: (filed.append(v) or
                                        {"filed": True, "goal_id": "g-test-1", "error": None})
    events = []
    with patch.dict(sys.modules, {"mirror_health": FakeMH}):
        events += probe.check()
        probe.wedged_since -= wd.MirrorWedgeProbe.WEDGED_HOURS_TO_FILE * 3600
        events += probe.check()
    assert len(filed) == 1 and [e.event for e in events] == ["mirror_wedged"], events
    assert events[0].payload["queue_files"] == QWEDGE["queue_files"]
    assert "queue observation error" in capsys.readouterr().err


def _file_goal(wd, tmp_path, monkeypatch, verdict):
    import importlib
    probe = _probe(wd, tmp_path)
    pf = importlib.import_module("pointer_freshness")
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a, **k: False)
    captured = {}

    class _Proc:
        returncode, stdout, stderr = 0, '{"id": "g-test-99"}', ""

    def _run(argv, **kwargs):
        captured["body"] = json.loads(kwargs["input"])
        return _Proc()
    monkeypatch.setattr(wd.subprocess, "run", _run)
    return probe._file_wedge_goal(verdict), captured.get("body")


def test_the_filed_goal_names_the_queue_its_minutes_and_the_command(wd, tmp_path, monkeypatch):
    res, body = _file_goal(wd, tmp_path, monkeypatch, QWEDGE)
    assert res["filed"] is True, res
    assert f"{REL} (agent queue, 15 min)" in body["description"]
    assert "mirror-health.sh --queues" in body["description"]


def test_a_sweep_only_wedge_goal_carries_no_queue_text(wd, tmp_path, monkeypatch):
    """CONTROL: the addition is conditional; the old goal text is otherwise unchanged."""
    res, body = _file_goal(wd, tmp_path, monkeypatch,
                           {"verdict": "wedged", "wedged_count": 1, "files": {"world/x.jsonl": 5}})
    assert res["filed"] is True, res
    assert "world/x.jsonl (5 sweeps)" in body["description"]
    assert "agent queue" not in body["description"] and "--queues" not in body["description"]
