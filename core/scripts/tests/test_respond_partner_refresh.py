"""Tests for respond-partner-refresh.py: wm, team-state, liveness and the board are faked."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "respond-partner-refresh.py"
spec = importlib.util.spec_from_file_location("respond_partner_refresh", SCRIPT)
rpr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rpr)

STATUS = {"me": {"last_active": "x"},
          "bravo": {"last_active": "2026-12-19T10:00:00", "in_flight": {"goal_id": "g-1-2", "phase": "4"}},
          "charlie": {"last_active": "2026-12-10T10:00:00"}}
VERDICT = {"bravo": {"verdict": "alive", "last_active_age_min": 12},
           "charlie": {"verdict": "unknown", "last_active_age_min": 13000}}


class Runner:
    def __init__(self, counter="12", marker=None, ts_rc=0):
        self.slots = {"assistant_turn_count": counter, "last_partner_refresh_turn": marker}
        self.ts_rc, self.calls, self.set = ts_rc, [], []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args))
        if script == "wm-read.sh":
            v = self.slots.get(args[0])
            return subprocess.CompletedProcess([], 0 if v is not None else 1, (v or "") + "\n", "")
        if script == "wm-set.sh":
            self.set.append((args[0], stdin))
            return subprocess.CompletedProcess([], 0, "", "")
        if script == "team-state-read.sh":
            assert args == ("--field", "agent_status", "--json")
            return subprocess.CompletedProcess([], self.ts_rc, json.dumps(STATUS), "")
        if script == "liveness-check.sh":
            return subprocess.CompletedProcess([], 0, json.dumps(VERDICT[args[1]]), "")
        if script == "board-read.sh":
            assert args == ("--channel", "coordination", "--since", "2h", "--json")
            rows = [{"timestamp": "t1", "author": "bravo", "text": "claimed  g-1-2\nnow"}]
            return subprocess.CompletedProcess([], 0, "".join(json.dumps(r) + "\n" for r in rows), "")
        raise AssertionError(script)


def test_a_mention_fires_and_reports_each_partner_with_its_verdict():
    r = Runner(counter="3")
    out = rpr.refresh(mentioned=True, run=r, me="me")
    assert out["fired"] and out["reason"] == "mentioned"
    assert [p["agent"] for p in out["partners"]] == ["bravo", "charlie"]
    assert out["partners"][0] == {"agent": "bravo", "verdict": "alive", "last_active_age_min": 12,
                                  "in_flight": "g-1-2", "phase": "4"}
    assert out["partners"][1]["verdict"] == "unknown"        # stale is never reported as dormant
    assert out["board"] == [{"at": "t1", "author": "bravo", "text": "claimed g-1-2 now"}]
    assert r.set == [("last_partner_refresh_turn", "3")] and out["stamped"]


def test_the_turn_delta_fires_from_the_marker_not_from_the_raw_count():
    assert rpr.refresh(run=Runner(counter="12", marker="5"), me="me")["fired"] is False
    out = rpr.refresh(run=Runner(counter="15", marker="5"), me="me")
    assert out["fired"] and out["reason"] == "turns"
    assert rpr.refresh(run=Runner(counter="10"), me="me")["reason"] == "turns"   # no marker counts as 0


def test_a_counter_reset_fires_and_no_count_skips():
    assert rpr.refresh(run=Runner(counter="2", marker="20"), me="me")["reason"] == "counter-reset"
    out = rpr.refresh(run=Runner(counter=None), me="me")
    assert out["fired"] is False and out["reason"] == "no turn count"


def test_no_stamp_writes_nothing():
    r = Runner(counter="11")
    out = rpr.refresh(stamp=False, run=r, me="me")
    assert out["fired"] and r.set == [] and not out["stamped"]


def test_a_failed_team_state_read_still_reads_the_board():
    out = rpr.refresh(mentioned=True, run=Runner(ts_rc=1), me="me")
    assert out["partners"] == [] and out["board"] and "team-state rc=1" in out["errors"]


def test_bad_args():
    assert rpr.main(["--every", "x"]) == 2
