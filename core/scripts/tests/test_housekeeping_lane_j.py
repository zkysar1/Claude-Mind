"""Lane J of the housekeeping tick: this machine's timed jobs, read once a day and kept."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("housekeeping_tick_j", SCRIPT_DIR / "housekeeping-tick.py")
HK = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(HK)

NOW = dt.datetime(2030, 1, 10, 12, 0, 0)
CFG = {"timed_jobs_interval_hours": 24, "shadow": True}
OK = {"verdict": "ok", "machine": "box-a", "jobs": 4, "failed": ["x"], "parts": {"cron": "ok"}}


def said(body, rc=0, before="") -> list:
    return [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1]); sys.exit(int(sys.argv[2]))",
            before + json.dumps(body), str(rc)]


def machine(tmp_path) -> dict:
    p = tmp_path / HK.MACHINE_STATE_NAME
    return json.loads(p.read_text()) if p.exists() else {}


def lane(tmp_path, cmd, cfg=CFG):
    return HK.run_lane_j(cfg, state_path=tmp_path / "s.json", read_cmd=cmd, now=NOW)


def test_a_stored_reading_takes_the_machine_stamp_and_keeps_the_others(tmp_path):
    (tmp_path / HK.MACHINE_STATE_NAME).write_text(json.dumps({"last_stale_scan": "2030-01-01T00:00:00"}))
    assert lane(tmp_path, said(OK, before="a word on the way\n")) == OK
    assert machine(tmp_path) == {"last_stale_scan": "2030-01-01T00:00:00", "last_timed_jobs": "2030-01-10T12:00:00"}
    assert not (tmp_path / "s.json").exists(), "a machine's schedules take the machine's stamp, never the binding's"


@pytest.mark.parametrize("hours, due", [(23, False), (24, True)])
def test_it_waits_for_its_interval(tmp_path, hours, due):
    last = (NOW - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")
    (tmp_path / HK.MACHINE_STATE_NAME).write_text(json.dumps({"last_timed_jobs": last}))
    assert lane(tmp_path, said(OK))["verdict"] == ("ok" if due else "not-due")


@pytest.mark.parametrize("cmd, verdict", [
    ([sys.executable, "-c", "import time; time.sleep(20)"], "timeout"), (["/no/such/program"], "spawn-error"),
    ([sys.executable, "-c", "print('no json')"], "unparseable"), ([sys.executable, "-c", ""], "unparseable"),
    (said({"verdict": "NO_SIGNAL", "reason": "why"}, rc=2), "not-stored"),
    (said({"verdict": "NO_SIGNAL", "reason": "why"}), "not-stored"), (said(OK, rc=1), "not-stored")])
def test_a_reading_that_was_not_kept_is_tried_again_and_counts_as_a_skip(tmp_path, monkeypatch, cmd, verdict):
    monkeypatch.setattr(HK, "LANE_J_TIMEOUT", 1)
    out = lane(tmp_path, cmd)
    assert out["verdict"] == verdict and machine(tmp_path) == {}
    assert HK._skip_reasons({"lane_j": out}) == {("lane_j", "skipped"): verdict}
    assert out.get("reason") == ("why" if "NO_SIGNAL" in str(cmd) else None)


def test_a_world_without_the_list_is_no_failure(tmp_path):
    out = lane(tmp_path, said({"verdict": "NO_LIST"}))
    assert out == {"verdict": "no-list"} and machine(tmp_path) == {}


def test_zero_turns_it_off(tmp_path):
    assert lane(tmp_path, ["/no/such/program"], {"timed_jobs_interval_hours": 0}) == {"verdict": "disabled"}


def test_a_test_that_did_not_ask_reads_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "pinned::test (call)")
    assert HK.run_lane_j(CFG, state_path=tmp_path / "s.json") == {"verdict": "skipped-under-pytest"}


def test_the_tick_runs_it_with_the_script_that_stores_a_reading(tmp_path, monkeypatch):
    asked = {}

    def fake(argv, **kw):
        asked["argv"] = argv
        return type("P", (), {"stdout": json.dumps(OK), "stderr": "", "returncode": 0})()
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(HK.subprocess, "run", fake)
    assert HK.run_lane_j(CFG, state_path=tmp_path / "s.json", now=NOW)["verdict"] == "ok"
    assert asked["argv"][1:] == [str(SCRIPT_DIR / "timed_jobs.py"), "read", "--store"]
    assert (SCRIPT_DIR / "timed_jobs.py").is_file()


@pytest.mark.parametrize("verdict, warns", [("ok", False), ("no-list", False), ("not-due", False),
                                            ("not-stored", True)])
def test_the_run_records_the_lane_and_warns_when_it_read_nothing(tmp_path, monkeypatch, capsys, verdict, warns):
    for name in [n for n in dir(HK) if n.startswith("run_lane_")]:
        monkeypatch.setattr(HK, name, lambda *a, **k: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_j", lambda cfg: {"verdict": verdict})
    record = HK.do_run(dict(HK.DEFAULTS), "test", investigate_fn=lambda *a: None, log_path=tmp_path / "log.jsonl")
    assert record["lane_j"] == {"verdict": verdict}
    assert ("lane J verdict=" + verdict in capsys.readouterr().err) is warns


def test_the_interval_is_the_same_in_the_settings_and_in_the_code():
    import yaml
    text = (SCRIPT_DIR.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(text)["housekeeping_tick"]["timed_jobs_interval_hours"] == \
        HK.DEFAULTS["timed_jobs_interval_hours"] == 24
