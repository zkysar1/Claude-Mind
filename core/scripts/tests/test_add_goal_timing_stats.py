""": add-goal-timing-stats.py reads the daemon's add-goal timing lines."""
import importlib.util, statistics, sys
from pathlib import Path

_P = Path(__file__).resolve().parent.parent / "add-goal-timing-stats.py"
_spec = importlib.util.spec_from_file_location("add_goal_timing_stats", _P)
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)


def _t(status, total, gate):
    return (f"[daemon add_goal] timing status={status} asp=asp-1 goal=g-1-1 total={total}s "
            f"gate={gate} lock=0.05 read=1.0 snapshot=2.0 write=2.0 changelog=0.0 unlock=0.0 "
            f"verify=0.3 audit=0.4 cpu=1.5 load1=na")


def _start(ts):
    return f'[runtime] {{"ts": "{ts}", "event": "started", "version": "2.12.123", "port": 1, "pid": 2}}'


LOG = [
    "[2026-11-24T09:59:55] daemon-start: spawning daemon with: py -3 -m mind_api.src",
    _start("2026-11-24T10:00:00"),
    "noise line",
    _t(200, 100.0, 90.0),   # cold
    _t(200, 20.0, 10.0),
    # A spawn that lost a race prints the launcher line with no new process behind it.
    "[2026-11-24T11:00:00] daemon-start: spawning daemon with: py -3 -m mind_api.src",
    _t(400, 30.0, 30.0),    # not cold
    # An rt_spawn restart prints no launcher line at all, only the daemon's own record.
    "[2026-11-25T01:59:50] rt_spawn — attempting daemon start",
    "    " + _start("2026-11-25T02:00:00"),   # interleaved stderr can indent a line
    "[2026-11-25T02:00:05] daemon-start: daemon came up during lock wait (PID=2, port=1)",
    _t(200, 12.0, 4.0),     # cold
    _t(200, 8.0, 2.0),
    _t(200, 10.0, 3.0),
    "garbled [daemon add_goal] timing status=abc",
    _start("2026-11-25T03:00:00"),
]


def test_window_after_marks_cold_and_filters_status():
    recs = S.window(S.parse(LOG), "2026-11-25T00:00:00")
    assert [(r["total"], r["cold"]) for r in recs] == [(12.0, True), (8.0, False), (10.0, False)]
    res = S.summarize(recs)
    assert res["n"] == 3 and res["cold_n"] == 1 and res["over_15s"] == 0
    assert res["total"]["max"] == 12.0 and res["gate"]["max"] == 4.0


def test_markers_are_the_daemon_start_records_only():
    assert [v for k, v in S.parse(LOG) if k == "marker"] == [
        "2026-11-24T10:00:00", "2026-11-25T02:00:00", "2026-11-25T03:00:00"]


def test_whole_log_and_status_any():
    recs = S.window(S.parse(LOG))
    assert len(recs) == 6 and sum(r["cold"] for r in recs) == 2
    assert S.summarize(recs)["n"] == 5
    any_ = S.summarize(recs, "any")
    assert any_["n"] == 6 and any_["over_90s"] == 1


def test_percentiles_are_inclusive_linear_interpolation():
    vals = [10.93, 15.01, 20.14, 24.05, 3.0, 7.5, 11.0]
    q = statistics.quantiles(vals, n=20, method="inclusive")
    got = S.pct(vals)
    assert got == {"n": 7, "p50": round(q[9], 2), "p75": round(q[14], 2),
                   "p90": round(q[17], 2), "max": 24.05}
    assert got["p50"] == 11.0  # the median of seven values


def test_cli_exit_codes(tmp_path, capsys):
    log = tmp_path / "spawn.log"
    log.write_text("\n".join(LOG), encoding="utf-8")
    assert S.main(["--log", str(log), "--after", "2026-11-25T00:00:00", "--json"]) == 0
    out = capsys.readouterr().out
    assert '"n": 3' in out and '"window_start": "2026-11-25T02:00:00"' in out
    empty = tmp_path / "empty.log"
    empty.write_text("no timing here\n", encoding="utf-8")
    assert S.main(["--log", str(empty)]) == 2
    assert S.main(["--log", str(tmp_path / "missing.log")]) == 2
    # A window that opened at the last start but holds no filing yet: exit 0, n=0, start named.
    assert S.main(["--log", str(log), "--after", "2026-11-25T02:30:00"]) == 0
    out = capsys.readouterr().out
    assert "n=0" in out and "window opened at 2026-11-25T03:00:00" in out
    # No daemon start at or after --after: the window never opened, so no count at all.
    assert S.main(["--log", str(log), "--after", "2027-01-01T00:00:00"]) == 2
    assert "NO DAEMON START" in capsys.readouterr().err
