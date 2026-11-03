"""daemon-rss-census.py (, hook-tax plan A5): the statistic, the verdict and the instrument on a real server.

fit and judge are tested on built series. The instrument is tested against the daemon's own Server in a process of its
own (_rss_census_server.py), with a handler that keeps memory as the positive control, and against stubs for the cases a
real server will not produce on demand: a refused envelope, a restart, a pid that stops answering.

The production mix (u27) is tested in three layers. What it SENDS is read off a stub that records every request: the
proportions, the envelopes, the warm-up and the count that excludes it. What it is REFUSED for is read off the refusal
rules, each with the run that passes them as its control. What it DOES is read off the daemon's own Server on a root
with an agent staged: every served pair answers through its real handler and leaves what a live box would, and a leak
kept by any ONE pair, or a cost kept by the first call of each, reads as what it is.
"""
import collections
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CENSUS_PATH = HERE.parents[1] / "core" / "scripts" / "daemon-rss-census.py"
SERVER_PATH = HERE / "_rss_census_server.py"
CORE_SCRIPTS = HERE.parents[1] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from mind_api.src.endpoints import hooks_eval as he  # noqa: E402

pytestmark = pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="the census reads /proc")

_spec = importlib.util.spec_from_file_location("daemon_rss_census", CENSUS_PATH)
census = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(census)

T = census.THRESHOLD_KB_PER_1000
SILENT = json.dumps({"ok": True, "hook_id": "h", "event": "e", "decision": "pass",
                     "exit_code": 0, "stdout": "", "stderr": ""})


def _fits(load_kb_per_1000, served=2000, seconds=10.0, se=0.01, control=0.0):
    """Three window fits whose load window grew `load_kb_per_1000` kB per 1000 calls more than the controls."""
    load_slope = control + load_kb_per_1000 * (served / 1000) / seconds
    return [(control, se, 11), (load_slope, se, 11), (control, se, 11)]


# --- the statistic -------------------------------------------------------------------------------------------------

def test_fit_recovers_a_known_slope():
    slope, se, n = census.fit([(i * 0.5, 1000 + 8 * i * 0.5) for i in range(21)])
    assert slope == pytest.approx(8.0) and n == 21
    assert se == pytest.approx(census.RSS_SD_FLOOR_KB / math.sqrt(sum((i * 0.5 - 5) ** 2 for i in range(21))))


def test_fit_ignores_unread_samples_and_wants_three():
    assert census.fit([(0, 10), (1, None), (2, 14), (3, 16)])[2] == 3
    assert census.fit([(0, 10), (1, None), (2, 14)]) is None


def test_a_flat_series_still_has_a_band_of_one_pages_rounding():
    slope, se, _ = census.fit([(i, 5000) for i in range(30)])
    assert slope == 0 and se > 0


ZIGZAG = [(t, v) for t, v in zip(range(9), (0, 50, 100, 50, 0, 50, 100, 50, 0))]


def test_wander_is_the_spread_of_growth_over_stretches_about_each_windows_mean_scaled_to_the_window():
    # four 2 s stretches growing +100, -100, +100, -100 kB in each of two windows: pooled sd sqrt(80000 / 6) x sqrt(4)
    assert census.wander_sd([ZIGZAG, ZIGZAG], 8) == pytest.approx(230.940, rel=1e-4)


def test_a_steady_drift_or_a_leak_is_not_wander_a_step_is_and_a_sparse_window_gives_no_estimate():
    drifting = [(t, 25 * t) for t in range(9)]                  # 50 kB in every stretch of every window
    step = [(t, 400 if t >= 5 else 0) for t in range(9)]        # all of its growth in one stretch
    assert census.wander_sd([drifting, drifting], 8) == pytest.approx(0, abs=1e-9)
    # the step window's stretches grow 0, 0, 400, 0 (ss 120000), the drifting one's all alike: sqrt(120000 / 6) x 2
    assert census.wander_sd([drifting, step], 8) == pytest.approx(282.843, rel=1e-5)
    assert census.wander_sd([[(0, 1), (4, 2), (8, 3)]], 8) == 0.0


def test_vmrss_is_read_from_a_proc_file_that_reports_size_zero():
    # guard-3168: a size test would reject every entry. The premise is asserted so the lines below mean something.
    assert os.path.getsize("/proc/self/status") == 0
    mine = census.read_rss_kb(os.getpid())
    independent = int(re.search(r"VmRSS:\s+(\d+)", Path("/proc/self/status").read_text()).group(1))
    assert mine and abs(mine - independent) < 4096
    assert census.read_rss_kb(2 ** 22 + 12345) is None


def test_rss_follows_the_process_down_as_well_as_up():
    # VmHWM is the peak and never comes down: a window in which the daemon gave memory back has to read as shrinking
    base = census.read_rss_kb(os.getpid())
    block = bytearray(b"\x01" * (32 * 1024 * 1024))
    high = census.read_rss_kb(os.getpid())
    del block
    low = census.read_rss_kb(os.getpid())
    assert high - base > 24 * 1024 and high - low > 24 * 1024, (base, high, low)


def test_a_window_is_read_at_its_start_and_at_its_end():
    window = census.sample_window(os.getpid(), 0.3, 0.1)
    assert len(window) == 4 and window[0][0] < 0.05 and window[-1][0] >= 0.29
    assert all(reading for _, reading in window)


# --- the verdict ---------------------------------------------------------------------------------------------------

def test_fit_standard_error_on_a_noisy_series():
    # exact arithmetic on t = 0..5, y = 0, 30, 30, 70, 70, 100: slope 33 x 10 / 17.5, sd = sqrt(sse / (n - 2))
    slope, se, n = census.fit(list(zip(range(6), (0, 30, 30, 70, 70, 100))))
    assert (slope, se, n) == (pytest.approx(18.857142857, rel=1e-9), pytest.approx(2.32115383, rel=1e-7), 6)


def test_flat_windows_pass():
    assert census.judge(_fits(0), 10.0, 2000, 2000, T)["verdict"] == "PASS"


def test_growth_over_twice_the_threshold_fails():
    r = census.judge(_fits(2 * T), 10.0, 2000, 2000, T)
    assert r["verdict"] == "FAIL" and r["excess_kb_per_1000"] == pytest.approx(2 * T, rel=0.01)


def test_growth_at_the_threshold_is_neither_a_pass_nor_a_fail_when_the_band_straddles_it():
    r = census.judge(_fits(T), 10.0, 2000, 2000, T)
    assert r["verdict"] == "INCONCLUSIVE" and "straddles" in r["reason"]


def test_a_noisy_daemon_cannot_buy_a_pass_with_a_small_excess():
    tight = census.judge(_fits(0.5 * T, se=0.001), 10.0, 2000, 2000, T)
    noisy = census.judge(_fits(0.5 * T, se=10.0), 10.0, 2000, 2000, T)
    assert tight["verdict"] == "PASS"
    assert noisy["verdict"] == "INCONCLUSIVE" and noisy["excess_kb_per_1000"] == tight["excess_kb_per_1000"]


def test_a_wandering_daemon_widens_the_band_past_what_independent_readings_say():
    steady = census.judge(_fits(0.5 * T, se=0.001), 10.0, 2000, 2000, T)
    wandering = census.judge(_fits(0.5 * T, se=0.001), 10.0, 2000, 2000, T, wander=2000.0)
    assert steady["verdict"] == "PASS"
    assert wandering["verdict"] == "INCONCLUSIVE"
    assert wandering["band_kb"] == pytest.approx(census.BAND * 2000.0 * math.sqrt(1.5), abs=0.1)


def test_a_drift_common_to_all_three_windows_is_not_charged_to_the_load():
    # 5 kB/s is 300 kB/min: over any threshold if it were the load's. It is the daemon's own, in every window.
    flat = census.judge([(5.0, 0.01, 11)] * 3, 10.0, 2000, 2000, T)
    assert flat["verdict"] == "PASS" and flat["excess_kb"] == 0
    ramp = census.judge([(4.0, 0.01, 11), (5.0, 0.01, 11), (6.0, 0.01, 11)], 10.0, 2000, 2000, T)
    assert ramp["verdict"] == "PASS" and ramp["excess_kb"] == 0           # a linear ramp cancels between the controls


def test_the_figure_is_per_served_call_not_per_attempted_call():
    r = census.judge(_fits(100), 10.0, 1990, 2000, T)           # 200 kB of excess over 1990 served calls
    # 100.5, reported to 0.1; it would read 100.0 per attempted call
    assert r["excess_kb_per_1000"] == pytest.approx(200 / 1.99, abs=0.06)


def test_no_call_served_is_inconclusive():
    r = census.judge(_fits(0), 10.0, 0, 0, T)
    assert r["verdict"] == "INCONCLUSIVE" and "no call was served" in r["reason"]


def test_a_load_that_was_mostly_not_delivered_is_inconclusive_and_a_stray_failure_is_not():
    assert census.judge(_fits(0), 10.0, 1900, 2000, T)["verdict"] == "INCONCLUSIVE"
    assert census.judge(_fits(0), 10.0, 1995, 2000, T)["verdict"] == "PASS"


def test_the_threshold_is_at_most_half_the_envelope_so_keeping_every_request_body_fails_it_with_margin():
    body = census.envelope("alpha", "daemon-rss-census", "/opt/ayoai-mind")          # 275 bytes, before object overhead
    assert T * 1024 / 1000 <= len(body) / 2


# --- the instrument ------------------------------------------------------------------------------------------------

def _spawn(project_root, tmp_path, *extra, env=None):
    rt = tmp_path / "rt"
    rt.mkdir()
    log = tmp_path / "server.log"
    proc = subprocess.Popen(
        [sys.executable, str(SERVER_PATH), str(project_root), *extra],
        env={**os.environ, "RUNTIME_DIR": str(rt), "STORAGE_BACKEND": "local", **(env or {})},
        stdout=log.open("wb"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(HERE.parent.parent))
    published = ("daemon.port", "daemon.pid")       # the port is written first and the pid after it (lifecycle.write_pid_and_port_atomic)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not all((rt / name).exists() for name in published):
        assert proc.poll() is None, log.read_text()
        time.sleep(0.05)
    assert all((rt / name).exists() for name in published), "the server did not publish its port and pid: " + log.read_text()
    return proc, rt


@pytest.fixture
def server(project_root, tmp_path):
    started = []

    def start(*extra, env=None):
        proc, rt = _spawn(project_root, tmp_path, *extra, env=env)
        started.append(proc)
        return rt

    yield start
    for proc in started:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


class _Stub(BaseHTTPRequestHandler):
    status = 200
    body = SILENT
    seen = None                # a list: each request's (X-Mind-Agent, body bytes), in arrival order

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.seen is not None:
            self.seen.append((self.headers.get("X-Mind-Agent"), raw))
        body = (self.body if self.status == 200 else json.dumps({"ok": False})).encode()
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def stub(tmp_path):
    started = []

    def start(status=200, pid=None, body=SILENT):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), type("H", (_Stub,), {
            "status": status, "body": body, "seen": start.seen}))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        started.append(httpd)
        rt = tmp_path / f"stub{len(started)}"
        rt.mkdir()
        (rt / "daemon.pid").write_text(f"{os.getpid() if pid is None else pid}\n")
        (rt / "daemon.port").write_text(f"{httpd.server_address[1]}\n")
        return rt

    start.seen = []                # every request any stub of this test received
    yield start
    for httpd in started:
        httpd.shutdown()
        httpd.server_close()


def _census(capsys, rt, *argv, agent="alpha"):
    rc = census.main(["--dir", str(rt), "--agent", agent, "--seconds", "1.5", "--interval", "0.1", "--json", *argv])
    out = capsys.readouterr()
    return rc, json.loads(out.out or out.err)


def test_the_real_endpoint_serves_the_census_envelope_and_the_daemon_counts_the_same_calls(server, capsys):
    rt = server()
    rc, r = _census(capsys, rt, "--rps", "40")
    calls = r["calls"]
    assert calls["other"] == {}, calls
    assert 0.5 * 60 <= calls["attempted"] <= 1.5 * 60, calls    # 40 calls a second for the 1.5 s load window
    seen = [json.loads(line) for line in (rt / "access.log").read_text().splitlines() if line.strip()]
    served = [e for e in seen if e["path"] == "/v1/hooks/eval" and e["status"] == 200]
    assert len(served) == calls["served"]                       # two readings of the same calls (rb-10455)
    assert r["pid"] == int((rt / "daemon.pid").read_text().split()[0])
    assert r["wander_kb"] >= 0


def test_a_handler_that_keeps_32_kb_a_call_fails_and_the_census_reads_about_that_much(server, capsys):
    rt = server("--leak-bytes", str(32 * 1024))
    rc, r = _census(capsys, rt, "--rps", "60")
    assert rc == 1 and r["verdict"] == "FAIL", r
    assert 0.5 * 32000 < r["excess_kb_per_1000"] < 1.5 * 32000, r      # 32768 bytes x 1000 calls, in kB


def test_without_load_the_run_has_nothing_to_charge_and_says_so(server, capsys):
    rc, r = _census(capsys, server(), "--rps", "0")
    assert rc == 2 and r["verdict"] == "INCONCLUSIVE" and "no call was served" in r["reason"]
    assert r["calls"]["attempted"] == 0 and r["readings"]["carried"] == r["readings"]["expected"] > 0


def test_a_refused_envelope_is_inconclusive_never_a_pass(stub, capsys):
    rc, r = _census(capsys, stub(status=400), "--rps", "40")
    assert rc == 2 and "not delivered" in r["reason"]
    assert r["calls"]["served"] == 0 and r["calls"]["other"] == {"400": r["calls"]["attempted"]}


def test_a_200_that_is_not_the_silent_pass_is_not_a_served_call(stub, capsys):
    denied = json.dumps({"ok": True, "exit_code": 2, "stdout": "", "stderr": "denied"})
    rc, r = _census(capsys, stub(body=denied), "--rps", "40")
    assert rc == 2 and r["calls"]["served"] == 0 and r["calls"]["other"] == {"body": r["calls"]["attempted"]}


def test_a_step_inside_the_load_window_widens_the_band_instead_of_failing_the_stage(stub, capsys, monkeypatch):
    # Flat controls and a 600 kB step in the load window. Read on its own that is a FAIL (400 +- 262 kB per 1000 calls),
    # but its stretches grew unevenly, which a leak's do not, so the run has to say it cannot tell.
    flat = [(t, 1000) for t in range(9)]
    stepped = [(t, 1000 + (600 if t >= 5 else 0)) for t in range(9)]
    canned = iter([flat, stepped, flat])
    monkeypatch.setattr(census, "sample_window", lambda *args, **kwargs: next(canned))
    monkeypatch.setattr(census, "Load", lambda *args: types.SimpleNamespace(counts=collections.Counter(served=2000)))
    rc, r = _census(capsys, stub(), "--seconds", "8", "--interval", "1", "--rps", "10")
    assert rc == 2 and r["verdict"] == "INCONCLUSIVE" and "straddles" in r["reason"], r
    assert r["excess_kb_per_1000"] == pytest.approx(400.0, abs=0.1) and r["wander_kb"] > 0


def test_a_restart_during_the_run_is_inconclusive(stub, capsys):
    rt = stub()
    threading.Timer(0.5, lambda: (rt / "daemon.pid").write_text(f"{os.getppid()}\n")).start()
    rc, r = _census(capsys, rt, "--rps", "40")
    assert rc == 2 and "changed from" in r["reason"]


@pytest.mark.parametrize("kill_after", [0.6, 3.9], ids=["early", "late"])
def test_a_pid_that_stops_answering_is_inconclusive(stub, capsys, kill_after):
    # late: every window still has readings, so only the share of missing readings can say so
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

    def kill():
        victim.kill()
        victim.wait()

    try:
        rt = stub(pid=victim.pid)
        threading.Timer(kill_after, kill).start()
        rc, r = _census(capsys, rt, "--rps", "40")
    finally:
        kill()
    assert rc == 2 and "found no VmRSS" in r["reason"], r
    assert r["readings"]["carried"] < r["readings"]["expected"]


def test_setup_errors_exit_3_and_name_the_cause(tmp_path, capsys, monkeypatch):
    rc, r = _census(capsys, tmp_path)
    assert rc == 3 and "no daemon.pid" in r["error"]
    (tmp_path / "daemon.pid").write_text("999999999\n")
    (tmp_path / "daemon.port").write_text("1\n")
    rc, r = _census(capsys, tmp_path)
    assert rc == 3 and "no VmRSS" in r["error"]
    (tmp_path / "daemon.pid").write_text(f"{os.getpid()}\n")
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert census.main(["--dir", str(tmp_path), "--seconds", "1", "--json"]) == 3
    assert "no agent" in capsys.readouterr().err


def test_the_text_report_opens_on_the_target_and_ends_on_the_verdict_line(stub, capsys):
    rc = census.main(["--dir", str(stub(status=400)), "--agent", "alpha", "--seconds", "1", "--interval", "0.1",
                      "--rps", "20"])
    lines = capsys.readouterr().out.strip().splitlines()
    assert rc == 2 and lines[0].startswith("daemon-rss-census") and lines[-1].startswith("VERDICT: INCONCLUSIVE")


# --- the production mix (u27) --------------------------------------------------------------------------------------

AGENT = "rss-census"            # an agent only the isolated daemon has: the census refuses one that the project has
SID = "daemon-rss-census"       # the census's default --sid
REDUCER_SID = "rss-census-reducer"
TICK = {"MIND_DIARY_SHARED_TICK_TEST": "1"}      # the sanctioned opt-in: under pytest the liveness tick never fires
PRE, POST = ("presence-tick", "PreToolUse"), ("presence-tick", "PostToolUse")
READ, EVOLVE = ("context-reads-record", "PostToolUse"), ("evolution-record", "PostToolUse")
BASH_EDIT = ("bash-edit-record", "PostToolUse")
LINT = ("lock-symmetry-lint", "PostToolUse")
TREE_SYNC = ("tree-sync-check", "PostToolUse")
WARM =census.WARMUP_CYCLES * len(census.PRODUCTION_CYCLE)


def _of_pair(pair, n):
    """How many of the first n calls of the production mix are `pair`'s. The load takes its turns from one counter, so n
    calls are exactly turns 0..n-1 whichever worker sent them."""
    cycle = census.PRODUCTION_CYCLE
    return sum(1 for i in range(n) if cycle[i % len(cycle)] == pair)


def _stage(project_root):
    """The agent an isolated daemon has and the project does not: its own local-paths.conf onto the fixture's world, a
    worker session bound, the carrier the liveness tick wants, ANOTHER session as the reducer (so this one is a worker
    and its tick is due), and a file in the tracker's scope. Returns that file."""
    adir = project_root / "agents" / AGENT
    (adir / "sessions" / SID).mkdir(parents=True)
    (adir / "session").mkdir()
    conf = (project_root / "agents" / "alpha" / "local-paths.conf").read_text(encoding="utf-8")
    (adir / "local-paths.conf").write_text(conf, encoding="utf-8")
    (adir / "sessions" / SID / "binding.yaml").write_text(f"agent: {AGENT}\n", encoding="utf-8")
    (adir / "session" / f"body-heartbeat-{SID}.json").write_text(json.dumps({"sid": SID}), encoding="utf-8")
    (adir / "session" / "running-session-id").write_text(REDUCER_SID, encoding="utf-8")
    target = project_root / "core" / "scripts" / "z.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x = 1\n", encoding="utf-8")
    return target


def _production(capsys, rt, target, *argv):
    return _census(capsys, rt, "--rps", "100", "--seconds", "1.0", "--mix", "production", "--target-file", str(target),
                   *argv, agent=AGENT)


# what the mix sends

def test_the_production_cycle_is_the_proportions_a_live_box_counted_and_covers_every_served_pair():
    cycle = census.PRODUCTION_CYCLE
    assert len(cycle) == 22
    assert collections.Counter(cycle) == {PRE: 7, POST: 7, BASH_EDIT: 4, READ: 1, EVOLVE: 1, LINT: 1, TREE_SYNC: 1}
    # a pair the daemon starts serving has to arrive in the mix, or the census silently stops covering it
    assert set(cycle) == set(he.HOOKS)


def test_each_production_envelope_is_one_the_daemon_accepts_and_names_the_tool_its_handler_acts_on():
    where = "/work/repo/core/scripts/z.py"
    bodies = census.production_bodies(AGENT, SID, "/work/repo", where)
    assert len(bodies) == len(census.PRODUCTION_CYCLE)
    for (hook_id, event), raw in zip(census.PRODUCTION_CYCLE, bodies):
        env = json.loads(raw)
        assert he._bad_fields(env) == [], (hook_id, event)
        assert (env["hook_id"], env["event"], env["agent"], env["sid"]) == (hook_id, event, AGENT, SID)
        payload = env["payload"]
        assert payload["session_id"] == SID and payload["hook_event_name"] == event
        # a Pre for Bash returns before it does anything, evolution-record, lock-symmetry-lint and tree-sync-check run on a
        # write tool only, and bash-edit-record on a Bash call, which carries a command and no path
        if hook_id in ("evolution-record", LINT[0], TREE_SYNC[0]):
            assert payload["tool_input"] == {"file_path": where}
            assert payload["tool_name"] in he._EVOLUTION_TOOLS
        elif hook_id == "bash-edit-record":
            assert payload["tool_input"] == {"command": "true"}
            assert payload["tool_name"] == "Bash"
        else:
            assert payload["tool_input"] == {"file_path": where}
            assert payload["tool_name"] == "Read"


def test_the_production_mix_sends_the_cycle_in_proportion_after_a_warm_up_it_does_not_count(stub, capsys, tmp_path):
    target = tmp_path / "scope.py"
    target.write_text("x = 1\n", encoding="utf-8")
    rc, r = _production(capsys, stub(), target)
    sent = [(header, json.loads(raw)) for header, raw in stub.seen]
    warm, load = sent[:WARM], sent[WARM:]
    assert [(e["hook_id"], e["event"]) for _, e in warm] == list(census.PRODUCTION_CYCLE) * census.WARMUP_CYCLES
    assert census.WARMUP_CYCLES >= 2          # every pair twice: the second takes the branches only a repeat reaches
    assert r["warmup"] == {"attempted": WARM, "served": WARM}
    assert r["calls"]["attempted"] == len(load) >= len(census.PRODUCTION_CYCLE) and r["calls"]["other"] == {}, r
    expected = collections.Counter(census.PRODUCTION_CYCLE[i % len(census.PRODUCTION_CYCLE)] for i in range(len(load)))
    assert collections.Counter((e["hook_id"], e["event"]) for _, e in load) == expected
    assert {header for header, _ in sent} == {e["agent"] for _, e in sent} == {AGENT}
    assert {e["sid"] for _, e in sent} == {SID}
    assert {e["payload"]["tool_input"]["file_path"] for _, e in sent if e["hook_id"] != BASH_EDIT[0]} == {str(target)}
    assert r["mix"] == "production"


def test_the_empty_mix_is_the_default_and_sends_one_envelope_and_no_warm_up(stub, capsys):
    rc, r = _census(capsys, stub(), "--rps", "50", "--seconds", "0.6")
    sent = [json.loads(raw) for _, raw in stub.seen]
    assert r["mix"] == "empty" and r["warmup"] == {"attempted": 0, "served": 0}
    assert len(sent) == r["calls"]["attempted"] > 0
    assert {(e["hook_id"], e["event"], e["payload"]["tool_input"]["file_path"]) for e in sent} == {(*READ, "")}


def test_with_no_load_the_production_mix_sends_nothing_not_even_the_warm_up(stub, capsys, tmp_path):
    target = tmp_path / "scope.py"
    target.write_text("x = 1\n", encoding="utf-8")
    rc, r = _census(capsys, stub(), "--rps", "0", "--seconds", "0.6", "--mix", "production",
                    "--target-file", str(target), agent=AGENT)
    assert rc == 2 and stub.seen == [] and r["warmup"] == {"attempted": 0, "served": 0}, r


# what the mix is refused for: each rule alone, and the run that meets all four as the control

def _refused(capsys, rt, *argv):
    rc = census.main(["--mix", "production", "--dir", str(rt), "--seconds", "0.5", "--interval", "0.1", "--rps", "10",
                      "--json", *argv])
    err = capsys.readouterr().err
    return rc, (json.loads(err) if err.strip() else {})


@pytest.fixture
def scope_file(tmp_path):
    f = tmp_path / "scope.py"
    f.write_text("x = 1\n", encoding="utf-8")
    return f


def test_the_refusals_let_through_a_run_that_meets_all_four(tmp_path, scope_file):
    args = types.SimpleNamespace(agent=AGENT, target_file=str(scope_file))
    assert census.refuse_production(args, tmp_path) is None


def test_the_production_mix_is_refused_without_an_agent_and_never_reads_one_from_the_environment(
        tmp_path, scope_file, capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    rc, r = _refused(capsys, tmp_path, "--target-file", str(scope_file))
    assert rc == 3 and "pass --agent" in r["error"], r


def test_the_production_mix_is_refused_for_the_projects_live_runtime_dir(tmp_path, scope_file, capsys, monkeypatch):
    fake = tmp_path / "proj"                    # a project of its own, so that no real daemon is ever in reach
    (fake / "mind_api" / "state").mkdir(parents=True)
    monkeypatch.setattr(census, "ROOT", fake)
    rc, r = _refused(capsys, fake / "mind_api" / "state", "--agent", AGENT, "--target-file", str(scope_file))
    assert rc == 3 and "live runtime dir" in r["error"], r


def test_the_production_mix_is_refused_for_an_agent_the_project_has(tmp_path, scope_file, capsys):
    from _paths import agents_root
    have = [p.name for p in sorted(agents_root().iterdir()) if p.is_dir() and not p.name.startswith(".")]
    if not have:
        pytest.skip("this project has no agent dir to name")
    rc, r = _refused(capsys, tmp_path, "--agent", have[0], "--target-file", str(scope_file))
    assert rc == 3 and "is an agent of this project" in r["error"], r


@pytest.mark.parametrize("target", ["omitted", "relative", "missing", "directory"])
def test_the_production_mix_is_refused_without_an_existing_absolute_target_file(tmp_path, scope_file, capsys, target):
    # "relative" names a file that EXISTS from here, so only the absolute-path rule can refuse it
    argv = {"omitted": [], "relative": ["--target-file", os.path.relpath(scope_file)],
            "missing": ["--target-file", str(tmp_path / "nope.py")],
            "directory": ["--target-file", str(tmp_path)]}[target]
    if target == "relative":
        assert Path(argv[1]).is_file() and not Path(argv[1]).is_absolute(), argv       # the premise of the case
    rc, r = _refused(capsys, tmp_path, "--agent", AGENT, *argv)
    assert rc == 3 and "--target-file" in r["error"], r


# what the mix does to a real daemon

def test_the_production_mix_runs_the_real_handlers_and_leaves_what_a_live_box_leaves(server, project_root, capsys):
    target = _stage(project_root)
    rt = server(env=TICK)
    rc, r = _production(capsys, rt, target)
    n = r["calls"]["attempted"]
    assert r["calls"]["other"] == {} and n >= len(census.PRODUCTION_CYCLE), r       # every call served, none declined
    assert r["warmup"] == {"attempted": WARM, "served": WARM}
    seen = [json.loads(line) for line in (rt / "access.log").read_text().splitlines() if line.strip()]
    ok = [e for e in seen if e["path"] == "/v1/hooks/eval" and e["status"] == 200]
    assert len(ok) == r["calls"]["served"] + WARM           # the daemon counts the warm-up too: two readings of one run

    world, posts = project_root / "world", _of_pair(POST, WARM) + _of_pair(POST, n)
    rows = [json.loads(line) for line in (world / "presence" / f"{AGENT}.jsonl").read_text().splitlines()]
    assert len(rows) == posts
    assert {(row["agent"], row["session_id"], row["tool"]) for row in rows} == {(AGENT, SID, "Read")}
    assert (world / "presence" / f".seq-{AGENT}").read_text().strip() == str(posts)
    changelog = [json.loads(line) for line in (world / "changelog.jsonl").read_text().splitlines() if line.strip()]
    assert sum(1 for c in changelog if c["file"] == f"presence/{AGENT}.jsonl") == posts
    tracker = project_root / "agents" / AGENT / "sessions" / SID / "body-context-reads.txt"
    assert tracker.is_file() and "core/scripts/z.py" in tracker.read_text(encoding="utf-8")
    assert (project_root / "agents" / AGENT / "session" / ".bash-edit-cursor").is_file(), "bash-edit-record never ran"

    # the tick was reached by a worker session, once per interval, and was logged, not run (a Pre and a Post can race to
    # the first stamp, so a second row is the same tick twice)
    spawned = [json.loads(line) for line in (rt / "spawn-calls.jsonl").read_text().splitlines()]
    assert 1 <= len(spawned) <= 2 and {(s["agent"], s["sid"]) for s in spawned} == {(AGENT, SID)}, spawned
    assert (project_root / "core" / "logs" / "heartbeat-hook" / SID).is_file()

    # nothing reached the repo this test runs from
    live = HERE.parents[1]
    assert not (live / "agents" / AGENT).exists()
    assert not (live / "core" / "logs" / "heartbeat-hook" / SID).exists()


LEAK = {PRE: 32 * 1024, POST: 32 * 1024, BASH_EDIT: 128 * 1024, READ: 512 * 1024, EVOLVE: 512 * 1024,
        LINT: 512 * 1024, TREE_SYNC: 512 * 1024}     # bytes kept per call of that pair


@pytest.mark.parametrize("pair", list(LEAK), ids=lambda pair: "/".join(pair))
def test_a_leak_kept_by_any_one_served_pair_fails_the_production_mix_at_about_its_share(
        server, project_root, capsys, pair):
    target = _stage(project_root)
    rt = server("--leak-bytes", str(LEAK[pair]), "--leak-pair", "/".join(pair), env=TICK)
    rc, r = _production(capsys, rt, target)
    kept_kb = _of_pair(pair, r["calls"]["served"]) * LEAK[pair] / 1024
    assert r["calls"]["other"] == {}, r
    assert rc == 1 and r["verdict"] == "FAIL", r
    assert 0.5 * kept_kb < r["excess_kb"] < 1.5 * kept_kb, (kept_kb, r)
    # the control sits on the branch the mix drives: the pair's REAL handler ran before it kept its bytes. Each probe is
    # an effect only that pair leaves; evolution-record's real answer, with no sidecar, is a bare pass and leaves none,
    # lock-symmetry-lint's is a verdict kept in memory, and tree-sync-check's is the row in the agent's edit log.
    spawns = rt / "spawn-calls.jsonl"
    via = [json.loads(line)["via"] for line in spawns.read_text().splitlines()] if spawns.is_file() else []
    ran = {PRE: "pre-tool" in via,
           POST: (project_root / "world" / "presence" / f"{AGENT}.jsonl").is_file(),
           BASH_EDIT: (project_root / "agents" / AGENT / "session" / ".bash-edit-cursor").is_file(),
           READ: (project_root / "agents" / AGENT / "sessions" / SID / "body-context-reads.txt").is_file(),
           EVOLVE: True, LINT: True,
           TREE_SYNC: (project_root / "agents" / AGENT / "session" / "uncommitted-edits.jsonl").is_file()}
    assert ran[pair], f"{pair}: the real handler did not run under the leak wrapper"


COLD = 2 * 1024 * 1024


def test_a_cost_kept_by_the_first_call_of_each_pair_is_visible_to_the_instrument_when_nothing_absorbs_it(
        server, project_root):
    """The control the next test leans on: the stand-in's first-call cost does show in its RSS."""
    target = _stage(project_root)
    rt = server("--cold-bytes", str(COLD), env=TICK)
    pid, port = census.read_int(rt / "daemon.pid"), census.read_int(rt / "daemon.port")
    before = census.read_rss_kb(pid)
    sent = census.warm_up(port, AGENT, census.production_bodies(AGENT, SID, str(project_root), str(target)), cycles=1)
    assert sent["served"] == len(census.PRODUCTION_CYCLE), sent
    assert census.read_rss_kb(pid) - before > 0.75 * len(he.HOOKS) * COLD / 1024


def test_the_warm_up_keeps_a_first_call_cost_out_of_the_load(server, project_root, capsys):
    target = _stage(project_root)
    rt = server("--cold-bytes", str(COLD), env=TICK)
    rc, r = _production(capsys, rt, target)
    pair_kb = COLD / 1024
    shown = f"one pair's first-call cost {pair_kb} kB, result={json.dumps(r, sort_keys=True)}"      # a str: pytest cuts a dict or tuple message at 240 characters below -vv
    assert "calls" in r and r["calls"]["other"] == {} and r["warmup"]["served"] == WARM, shown      # a refused run answers {"error": ...}
    # Not the verdict: a 1 s window of ~95 calls grows 2 to 70 kB on its own (u30, 60 runs: 18 FAIL, 0 PASS), which the production
    # threshold reads as a leak. One pair whose first call lands in it adds its whole cost: a quarter of that is 4x under it and 7x over the growth.
    assert abs(r["excess_kb"]) < pair_kb / 4, shown
