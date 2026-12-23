"""Tests for capability-propagate.py: tree-propagate and the evolution log are faked; no daemon runs."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "capability-propagate.py"
spec = importlib.util.spec_from_file_location("capability_propagate", SCRIPT)
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)


class Runner:
    def __init__(self, changes=(), prop_rc=0, log_rc=0, raw=None):
        self.changes, self.prop_rc, self.log_rc, self.raw = list(changes), prop_rc, log_rc, raw
        self.logged = []

    def __call__(self, script, *args, stdin=None):
        if script == "tree-propagate.sh":
            body = self.raw if self.raw is not None else json.dumps(
                {"source_node": args[0], "ancestors_updated": [{"key": "p"}], "capability_changes": self.changes})
            return subprocess.CompletedProcess([], self.prop_rc, body, "daemon down" if self.prop_rc else "")
        assert script == "evolution-log-append.sh" and not args
        self.logged.append(json.loads(stdin))
        return subprocess.CompletedProcess([], self.log_rc, "", "post failed" if self.log_rc else "")


def test_a_rise_logs_one_dated_event():
    r = Runner([{"key": "p", "old_level": "EXPLORE", "new_level": "CALIBRATE"}])
    out = cp.propagate("k", run=r, today="2026-12-19")
    assert r.logged == [{"date": "2026-12-19", "event": "capability_unlock",
                         "details": "p upgraded from EXPLORE to CALIBRATE"}]
    assert out["unlocks_logged"] == 1 and out["capability_changes"][0]["direction"] == "rise"
    assert out["ancestors_updated"] == [{"key": "p"}]


def test_a_fall_and_an_unranked_level_log_nothing():
    r = Runner([{"key": "p", "old_level": "EXPLOIT", "new_level": "CALIBRATE"},
                {"key": "q", "old_level": "CALIBRATE", "new_level": "REFERENCE"}])
    out = cp.propagate("k", run=r)
    assert r.logged == [] and out["unlocks"] == []
    assert [c["direction"] for c in out["capability_changes"]] == ["fall", "unranked"]


def test_no_changes_logs_nothing():
    r = Runner([])
    out = cp.propagate("k", run=r)
    assert r.logged == [] and out["unlocks_logged"] == 0 and out["propagate_rc"] == 0


def test_a_failed_or_garbled_propagate_logs_nothing():
    r = Runner([{"key": "p", "old_level": "EXPLORE", "new_level": "MASTER"}], prop_rc=1)
    out = cp.propagate("k", run=r)
    assert r.logged == [] and out["propagate_rc"] == 1 and "daemon down" in out["error"]
    r = Runner(raw="not json")
    out = cp.propagate("k", run=r)
    assert r.logged == [] and "not JSON" in out["error"]


def test_dry_run_and_a_failed_log_append():
    r = Runner([{"key": "p", "old_level": "EXPLORE", "new_level": "CALIBRATE"}])
    out = cp.propagate("k", dry_run=True, run=r)
    assert r.logged == [] and out["unlocks"] == [{"key": "p", "new_level": "CALIBRATE"}]
    r = Runner([{"key": "p", "old_level": "EXPLORE", "new_level": "CALIBRATE"}], log_rc=1)
    out = cp.propagate("k", run=r)
    assert out["unlocks_logged"] == 0 and out["log_errors"][0]["rc"] == 1


def test_bad_args():
    assert cp.main([]) == 2
