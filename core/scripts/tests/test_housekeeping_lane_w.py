"""Lane W - working-memory temps for the bound agent ().

The lane runs wm_temp_hygiene.py sweep --apply as a subprocess, reads the verdict from the
JSON it prints, and records it on its own channel. These tests pin what a stub-driven test
cannot reach on its own, the way test_housekeeping_lane_e.py does: the default command must
be accepted by the REAL script (a flag the script does not know fails every tick with rc 2
and reads like a quiet lane), and a run that leaves a temp behind or cannot archive must
read as a SKIP so the skip-streak detector files when it never clears.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))

import wm_temp_hygiene  # noqa: E402


def _load():
    spec = importlib.util.spec_from_file_location(
        "housekeeping_tick_lane_w", SCRIPT_DIR / "housekeeping-tick.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HK = _load()

WCFG = {"shadow": True, "wm_temp_sweep_age_minutes": 120, "skip_streak_ticks": 0}
SWEPT = {"status": "swept", "found": 2, "eligible": 1, "younger_than_gate": 1, "removed": 1,
         "archive": "agent/temp/wm-temp-sweep-x", "receipt": "agent/temp/wm-temp-sweep-x/RECEIPT.json",
         "entries": [{"n": 1, "creator": {"pid": 7}}]}


def _stub(body, rc=0) -> list:
    """The sweep's contract: one JSON document on stdout, whatever the exit code."""
    return [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1]); sys.exit(int(sys.argv[2]))",
            json.dumps(body), str(rc)]


def test_the_lane_is_off_when_the_age_key_is_zero_or_absent():
    assert HK.run_lane_w(dict(WCFG, wm_temp_sweep_age_minutes=0), "zed", sweep_cmd=_stub(SWEPT)) == {
        "verdict": "disabled"}
    assert HK.run_lane_w({}, "zed", sweep_cmd=_stub(SWEPT)) == {"verdict": "disabled"}


def test_a_sweep_that_removed_a_temp_reads_ok_and_keeps_the_record_small():
    out = HK.run_lane_w(WCFG, "zed", sweep_cmd=_stub(SWEPT))
    assert out["verdict"] == "ok" and "skipped" not in out
    assert (out["found"], out["eligible"], out["younger_than_gate"], out["removed"]) == (2, 1, 1, 1)
    assert out["receipt"] == SWEPT["receipt"] and out["archive"] == SWEPT["archive"]
    assert "entries" not in out, "the per-temp detail lives in the receipt, not in the tick ledger"


def test_a_sweep_with_nothing_to_do_reads_ok():
    out = HK.run_lane_w(WCFG, "zed", sweep_cmd=_stub({"status": "nothing-to-sweep", "found": 0, "eligible": 0,
                                                       "younger_than_gate": 0}))
    assert out["verdict"] == "ok" and "skipped" not in out


@pytest.mark.parametrize("status", ["partial", "archive-failed"])
def test_a_temp_left_in_place_or_an_archive_that_failed_reads_as_a_skip(status):
    out = HK.run_lane_w(WCFG, "zed", sweep_cmd=_stub({"status": status, "found": 1, "eligible": 1}, rc=1))
    assert out["verdict"] == status and out["skipped"] == status
    assert HK._skip_reasons({"lane_w": out}) == {("lane_w", "skipped"): status}
    streak = HK.skip_streaks({"lane_w": out}, [{"lane_w": out}] * 2, 3)
    assert [(s["lane"], s["reason"]) for s in streak] == [("lane_w", status)]


@pytest.mark.parametrize("shape", ["timeout", "spawn-error", "unparseable"])
def test_a_run_that_measured_nothing_reads_as_a_skip(monkeypatch, shape):
    cmds = {"timeout": [sys.executable, "-c", "import time; time.sleep(20)"],
            "spawn-error": ["/no/such/binary-xyz"],
            "unparseable": [sys.executable, "-c", "print('not json')"]}
    monkeypatch.setattr(HK, "LANE_W_TIMEOUT", 1)
    out = HK.run_lane_w(WCFG, "zed", sweep_cmd=cmds[shape])
    assert out["verdict"] == shape
    assert HK._skip_reasons({"lane_w": out}) == {("lane_w", "skipped"): shape}


def test_the_lane_refuses_the_real_sweep_under_pytest(monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "pinned::test (call)")
    assert HK.run_lane_w(WCFG, "zed") == {"verdict": "skipped-under-pytest"}


def test_the_lane_is_not_gated_by_shadow():
    out = HK.run_lane_w(dict(WCFG, shadow=True), "zed", sweep_cmd=_stub(SWEPT))
    assert out["verdict"] == "ok"


def test_the_default_command_applies_for_the_bound_agent_with_the_configured_gate(tmp_path, monkeypatch):
    argv_file = tmp_path / "argv.txt"
    (tmp_path / "wm_temp_hygiene.py").write_text(
        "import json, sys\n"
        f"open({argv_file.as_posix()!r}, 'w').write('\\n'.join(sys.argv[1:]))\n"
        "print(json.dumps({'status': 'nothing-to-sweep', 'found': 0, 'eligible': 0, 'younger_than_gate': 0}))\n",
        encoding="utf-8")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(HK, "SCRIPT_DIR", tmp_path)
    out = HK.run_lane_w(dict(WCFG, wm_temp_sweep_age_minutes=90), "zed")
    assert argv_file.read_text(encoding="utf-8").split("\n") == [
        "sweep", "--agent", "zed", "--age-minutes", "90.0", "--apply", "--caller", "housekeeping-tick lane W"]
    assert out["verdict"] == "ok"


def test_the_default_command_is_accepted_by_the_real_script(monkeypatch):
    """The contract no stub reaches: an agent with no dirs on disk must read nothing-to-sweep
    through the REAL script, so a flag the script rejects cannot hide behind a stub."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    out = HK.run_lane_w(WCFG, "no-such-agent-for-lane-w")
    assert out["verdict"] == "ok", out
    assert (out["status"], out["found"], out["eligible"]) == ("nothing-to-sweep", 0, 0)


def test_the_shipped_age_gate_is_armed_and_above_the_scripts_floor():
    """Both sources are pinned: the config file wins where it carries the key, and DEFAULTS
    is what a box whose config lags its scripts runs on."""
    for shipped in (HK.load_config()["wm_temp_sweep_age_minutes"], HK.DEFAULTS["wm_temp_sweep_age_minutes"]):
        assert wm_temp_hygiene.MIN_AGE_MINUTES <= shipped <= 24 * 60, (
            "a shipped gate under the floor makes every tick's sweep exit 2; 0 would switch the lane off")


def _do_run(tmp_path, monkeypatch, agent, lane_w_result):
    if agent:
        monkeypatch.setenv("MIND_AGENT", agent)
    else:
        monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.setattr(HK, "run_lane_a", lambda shadow, purge_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_b", lambda shadow, cfg, scratch_root=None, cited_blob="UNSET",
                        now=None: {"stub": True})
    monkeypatch.setattr(HK, "run_lane_c", lambda agents_root_fn=None: [])
    for lane in ("d", "e", "f", "g", "l", "m"):
        monkeypatch.setattr(HK, f"run_lane_{lane}", lambda *a, **k: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_s", lambda shadow, sweep_cmd=None: {"verdict": "ok"})
    calls = []
    monkeypatch.setattr(HK, "run_lane_w", lambda cfg, agent, sweep_cmd=None: (calls.append(agent), lane_w_result)[1])
    rec = HK.do_run(dict(WCFG), "test", log_path=tmp_path / "log.jsonl")
    return rec, calls


def test_do_run_records_lane_w_on_its_own_channel_for_the_bound_agent(tmp_path, monkeypatch):
    rec, calls = _do_run(tmp_path, monkeypatch, "zed", {"verdict": "partial", "skipped": "partial"})
    assert calls == ["zed"] and rec["lane_w"]["verdict"] == "partial"
    assert rec["verdict"] == "ok", "lane W reports on its own channel, never lane A's"
    logged = json.loads((tmp_path / "log.jsonl").read_text(encoding="utf-8"))
    assert logged["lane_w"]["skipped"] == "partial"


def test_do_run_skips_lane_w_when_no_agent_is_bound(tmp_path, monkeypatch):
    rec, calls = _do_run(tmp_path, monkeypatch, None, {"verdict": "ok"})
    assert calls == [] and rec["lane_w"]["verdict"] == "not-applicable-unbound"


def test_do_run_warns_for_a_lane_w_that_left_a_temp_and_stays_quiet_for_ok(tmp_path, monkeypatch, capsys):
    _do_run(tmp_path, monkeypatch, "zed", {"verdict": "partial", "skipped": "partial"})
    assert "lane W verdict=partial" in capsys.readouterr().err
    _do_run(tmp_path, monkeypatch, "zed", {"verdict": "ok"})
    assert "lane W" not in capsys.readouterr().err
