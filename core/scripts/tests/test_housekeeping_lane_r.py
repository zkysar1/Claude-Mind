"""Lane R - stale temp items of agents whose main session runs on another machine ().

The lane runs temp-stale-archive.py --apply --format json as a subprocess, reads the verdict from
the JSON it prints, and records it on its own channel, gated by the MACHINE stamp alone. These
tests pin what a stub cannot reach on its own: the default command must be accepted by the REAL
script (a flag it does not know fails every tick with rc 2 and reads like a quiet lane), a refusal
must read as a SKIP with a stable reason so the skip-streak detector files when it never clears (so
must a run that moved nothing, or could not take an agent's census), and no skip stamps.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HK = _load("housekeeping_tick_lane_r", "housekeeping-tick.py")
TSA = _load("temp_stale_archive_lane_r", "temp-stale-archive.py")

RCFG = {"shadow": True, "temp_stale_archive_interval_hours": 24, "skip_streak_ticks": 0}
DOC = {"meta": {"claims": {"provenance": "live-claims"}},
       "agents": {"agent-a": {"status": "candidate"}, "agent-b": {"status": "runs-here"}},
       "totals": {"move": {"items": 2, "files": 3, "bytes": 10}},
       "apply": {"planned": 2, "moved": 2, "moved_files": 3, "moved_bytes": 10, "unlogged": 0,
                 "deferred": 0, "not_moved": [], "run_dirs": ["core/logs/temp-archive/agent-a/x"],
                 "errors": []}}


def _stub(body, rc=0) -> list:
    """The script's contract: one JSON document on stdout, whatever the exit code."""
    return [sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1]); sys.exit(int(sys.argv[2]))",
            json.dumps(body), str(rc)]


def _stamp(sp):
    return HK.load_state(HK._machine_state_path(sp)).get("last_temp_stale_archive")


def test_the_lane_is_off_when_the_interval_is_zero_or_absent(tmp_path):
    sp = tmp_path / "s.json"
    assert HK.run_lane_r(dict(RCFG, temp_stale_archive_interval_hours=0), state_path=sp,
                         archive_cmd=_stub(DOC)) == {"verdict": "disabled"}
    assert HK.run_lane_r({}, state_path=sp, archive_cmd=_stub(DOC)) == {"verdict": "disabled"}


def test_a_run_that_moved_reads_ok_and_stamps_the_machine(tmp_path):
    sp = tmp_path / "s.json"
    out = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(DOC))
    assert out["verdict"] == "ok" and "skipped" not in out
    assert out["apply"]["moved"] == 2 and out["claims"] == "live-claims"
    assert out["agents"] == {"agent-a": "candidate", "agent-b": "runs-here"}
    assert _stamp(sp)


def test_a_stamped_machine_is_not_due_within_the_interval(tmp_path):
    sp = tmp_path / "s.json"
    t0 = dt.datetime(2026, 12, 13, 12, 0, 0)
    assert HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(DOC), now=t0)["verdict"] == "ok"
    again = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=["/no/such/binary-xyz"],
                          now=t0 + dt.timedelta(hours=23))
    assert again["verdict"] == "not-due"
    later = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(DOC), now=t0 + dt.timedelta(hours=25))
    assert later["verdict"] == "ok"


def test_the_local_backend_is_routine_not_a_skip(tmp_path):
    sp = tmp_path / "s.json"
    doc = {"meta": {"claims": {"provenance": "local-backend"}}, "agents": {}, "items": [], "totals": {},
           "apply": None, "not_applicable": "local backend: one machine runs every agent"}
    out = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(doc))
    assert out["verdict"] == "not-applicable" and "skipped" not in out
    assert _stamp(sp)


@pytest.mark.parametrize("code", ["claims-unreadable", "cited-set-unreadable", "live-scan-unavailable"])
def test_a_refusal_is_a_stable_skip_and_does_not_stamp(tmp_path, code):
    sp = tmp_path / "s.json"
    doc = dict(DOC, apply=None, refused="why it refused, with detail that varies: %s" % code,
               refused_code=code)
    out = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(doc, rc=3))
    assert out["verdict"] == "refused" and out["skipped"] == "refused: " + code
    assert not _stamp(sp)


def test_a_partial_run_stamps_unless_items_were_left_for_the_next_run(tmp_path):
    sp = tmp_path / "a" / "s.json"
    doc = dict(DOC, apply=dict(DOC["apply"], moved=1,
                               not_moved=[{"item": "agent-a/x", "outcome": "kept: move refused"}]))
    out = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(doc, rc=4))
    assert out["verdict"] == "partial" and out["apply"]["not_moved_total"] == 1 and _stamp(sp)
    assert "skipped" not in out          # it moved something: not a skip, and it stamps
    sp = tmp_path / "b" / "s.json"
    doc = dict(DOC, apply=dict(DOC["apply"], moved=1, deferred=1))
    out = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(doc, rc=4))
    assert out["verdict"] == "partial" and not _stamp(sp)


@pytest.mark.parametrize("shape", ["refused-move", "no-run-folder"])
def test_a_partial_run_that_moved_nothing_is_a_skip_and_does_not_stamp(tmp_path, shape):
    """A cause that never clears (a rename this machine always refuses, a run folder it cannot make)
    must reach the skip-streak detector: a stamp would make the next ticks not-due, and a not-due
    tick records no skip, so the streak would never form."""
    nothing = dict(DOC["apply"], moved=0, moved_files=0, moved_bytes=0, run_dirs=[])
    aps = {"refused-move": dict(nothing, not_moved=[{"item": "agent-a/x",
                                                    "outcome": "kept: move refused (denied)"}]),
           "no-run-folder": dict(nothing, deferred=2, errors=["agent-a: no run folder: denied"])}
    sp = tmp_path / "s.json"
    out = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(dict(DOC, apply=aps[shape]), rc=4))
    assert out["verdict"] == "partial" and out["skipped"] == "no-progress"
    assert not _stamp(sp)


def test_an_agent_whose_census_failed_is_a_skip_and_does_not_stamp(tmp_path):
    sp = tmp_path / "s.json"
    doc = dict(DOC, unmeasured=["agent-a"], agents={"agent-a": {"status": "tracked-lookup-failed"}})
    out = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(doc, rc=4))
    assert out["verdict"] == "partial" and out["skipped"] == "census-unmeasured"
    assert out["unmeasured"] == ["agent-a"] and not _stamp(sp)


@pytest.mark.parametrize("shape", ["unparseable", "no-meta", "bad-exit", "spawn-error"])
def test_a_run_that_measured_nothing_reads_as_a_skip(tmp_path, shape):
    cmds = {"unparseable": [sys.executable, "-c", "print('not json')"],
            "no-meta": _stub({"agents": {}}),
            "bad-exit": _stub(DOC, rc=2),
            "spawn-error": ["/no/such/binary-xyz"]}
    sp = tmp_path / "s.json"
    out = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=cmds[shape])
    assert out["verdict"] in ("archive-error", "spawn-error") and out["skipped"] == out["verdict"]
    assert not _stamp(sp)


def test_another_run_on_the_machine_holds_the_lock(tmp_path):
    sp = tmp_path / "s.json"
    lock = HK._machine_state_path(sp).parent / HK.LANE_R_LOCK_NAME
    lock.write_text("1 now\n", encoding="utf-8")
    out = HK.run_lane_r(RCFG, state_path=sp, archive_cmd=_stub(DOC))
    assert out["verdict"] == "running" and lock.exists() and not _stamp(sp)


def test_the_lane_refuses_the_real_script_under_pytest(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "pinned::test (call)")
    assert HK.run_lane_r(RCFG, state_path=tmp_path / "s.json") == {"verdict": "skipped-under-pytest"}


def test_the_lane_is_not_gated_by_shadow(tmp_path):
    out = HK.run_lane_r(dict(RCFG, shadow=True), state_path=tmp_path / "s.json", archive_cmd=_stub(DOC))
    assert out["verdict"] == "ok"


def test_the_default_command_is_accepted_by_the_real_script(tmp_path, monkeypatch):
    """The contract no stub reaches: every flag the lane passes must parse in the real script."""
    seen = {}

    class Done:
        returncode, stdout, stderr = 0, json.dumps(DOC), ""

    def run(cmd, **kw):
        seen["cmd"] = cmd
        return Done()

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(HK.subprocess, "run", run)
    out = HK.run_lane_r(RCFG, state_path=tmp_path / "s.json")
    assert out["verdict"] == "ok"
    cmd = seen["cmd"]
    assert Path(cmd[1]).name == "temp-stale-archive.py"
    args = TSA.build_parser().parse_args(cmd[2:])
    assert args.apply and args.format == "json" and args.time_budget_s == HK.LANE_R_TIMEOUT - 300


def test_the_shipped_interval_turns_the_lane_on():
    """Both sources are pinned: the config file wins where it carries the key, and DEFAULTS is
    what a box whose config lags its scripts runs on."""
    for shipped in (HK.load_config()["temp_stale_archive_interval_hours"],
                    HK.DEFAULTS["temp_stale_archive_interval_hours"]):
        assert 0 < shipped <= 7 * 24


def _do_run(tmp_path, monkeypatch, lane_r_result):
    monkeypatch.setenv("MIND_AGENT", "zed")
    monkeypatch.setattr(HK, "run_lane_a", lambda shadow, purge_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_b", lambda shadow, cfg, scratch_root=None, cited_blob="UNSET",
                        now=None: {"stub": True})
    monkeypatch.setattr(HK, "run_lane_c", lambda agents_root_fn=None: [])
    for lane in ("d", "e", "f", "g", "l", "m", "t"):
        monkeypatch.setattr(HK, f"run_lane_{lane}", lambda *a, **k: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_s", lambda cfg, sweep_cmd=None: {"verdict": "ok"})
    monkeypatch.setattr(HK, "run_lane_w", lambda cfg, agent, sweep_cmd=None: {"verdict": "ok"})
    calls = []
    monkeypatch.setattr(HK, "run_lane_r",
                        lambda cfg, archive_cmd=None: (calls.append(archive_cmd), lane_r_result)[1])
    rec = HK.do_run(dict(RCFG), "test", log_path=tmp_path / "log.jsonl")
    return rec, calls


def test_do_run_records_lane_r_on_its_own_channel(tmp_path, monkeypatch):
    rec, calls = _do_run(tmp_path, monkeypatch, {"verdict": "refused", "skipped": "refused: claims-unreadable"})
    assert calls == [None] and rec["lane_r"]["verdict"] == "refused"
    assert rec["verdict"] == "ok", "lane R reports on its own channel, never lane A's"
    logged = json.loads((tmp_path / "log.jsonl").read_text(encoding="utf-8"))
    assert logged["lane_r"]["skipped"] == "refused: claims-unreadable"


def test_do_run_warns_only_for_a_lane_r_that_went_unmeasured(tmp_path, monkeypatch, capsys):
    _do_run(tmp_path, monkeypatch, {"verdict": "archive-error", "skipped": "archive-error"})
    assert "lane R verdict=archive-error" in capsys.readouterr().err
    for quiet in ("ok", "partial", "refused", "not-applicable", "not-due", "running"):
        _do_run(tmp_path, monkeypatch, {"verdict": quiet})
        assert "lane R" not in capsys.readouterr().err
