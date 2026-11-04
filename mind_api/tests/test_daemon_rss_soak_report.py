"""daemon-rss-census.py --soak ( u40, hook-tax plan A5): the report on the rows the daemon writes about itself.

The sampler (test_hook_eval_soak.py) writes one row every SOAK_EVERY_S: a process's VmRSS, VmHWM and the hook calls it had
answered. A daemon pid on the box this was written for lives a median 1.3 hours and ramps from its own loading, so the file
is a set of per-process series. What the report must get right, and what pins it:

  1. It reads what the sampler writes. One test aims the real sampler at a directory and reads its file back through the report,
     so a renamed field is a red test here and not an empty report in a week.
  2. It reads within a process. A pid the OS hands out again is another process; interleaved pids are separate; a repeated row
     counts once; a missing row, a stalled sample or a counter that went back drops the interval and says so.
  3. The fit is the dose-response and nothing else. The slope per served call is recovered exactly whatever drift each process
     has and wherever it starts, scales with the growth, and refuses to fit what has no variation to fit.
  4. The band is honest about how little a week holds. The error is taken over processes, a week-sized series without a leak
     rarely trips the wire, a ramp alone never does, a leak at the threshold is NOT a pass (the band is far wider than the
     threshold) and a gross leak trips it. Every "does not" is paired with the run that does (guard-2903).
  5. The verdict is the census's three-way answer with one change: a soak cannot roll a stage back, so the red one is
     TRIPWIRE and asks for the isolated census.

The synthetic weeks are a MODEL, written to be changed: lifetimes from the measured median and p95, a ramp, steps the daemon
takes by itself, served calls that vary from interval to interval. They prove how the estimator behaves, not how the box does.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import math
import random
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CENSUS_PATH = HERE.parents[1] / "core" / "scripts" / "daemon-rss-census.py"
CORE_SCRIPTS = HERE.parents[1] / "core" / "scripts"
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from mind_api.src.endpoints import hooks_eval as he  # noqa: E402

_spec = importlib.util.spec_from_file_location("daemon_rss_census_soak", CENSUS_PATH)
census = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(census)

T = census.THRESHOLD_KB_PER_1000
STEP = int(census.SOAK_INTERVAL_S)
T0 = datetime.datetime(2026, 11, 3, tzinfo=datetime.timezone.utc).timestamp()


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def rows_of(pid, start, rss, served):
    """The rows a daemon that started at `start` writes: rss[i] and the cumulative served[i] at i * STEP seconds. Every request
    is counted in `calls`; a third of the served ones were declined besides, so calls and served do not move together."""
    return [{"ts": iso(start + i * STEP), "pid": pid, "up_s": i * STEP, "rss_kb": round(r), "hwm_kb": round(r),
             "calls": s + s // 3, "served": s, "declined": s // 3, "by_hook": {}} for i, (r, s) in enumerate(zip(rss, served))]


def write(path, rows, tail=""):
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows) + tail, encoding="utf-8")
    return path


def parsed(rows):
    """The rows as the report reads them: written to a file and read back through read_soak, the one reader there is."""
    with tempfile.TemporaryDirectory() as d:
        return census.read_soak(write(Path(d) / "s.jsonl", rows))[0]


def groups_at(rows, cut=0.0):
    return [census.soak_intervals(s, cut)[0] for s in census.soak_segments(parsed(rows))]


def exact_pids(n_pids, n_steps, beta, scale=1, start=T0):
    """n_pids processes, each growing a drift of its own plus `beta` kB per served call, with 10..40 calls an interval
    (times `scale`, so that a fractional beta still grows a whole number of kB). No noise, so what the fit returns is the
    construction."""
    rows, t = [], start
    for p in range(n_pids):
        drift = 50_000 + 7_000 * p
        r, s, rss, served = 100_000, 0, [100_000], [0]
        for i in range(n_steps):
            c = scale * (10 + (7 * i + 3 * p) % 31)
            r += drift + beta * c
            s += c
            rss.append(r)
            served.append(s)
        rows += rows_of(1000 + p, t, rss, served)
        t += (n_steps + 2) * STEP
    return rows


# The model behind the synthetic weeks. Each figure is a stated assumption or a measurement, and is here to be changed.
MODEL = dict(
    median_h=1.32, p95_h=21.33,                      # measured: 418 daemon lifetimes since 2026-08-05
    base_kb=77_000, ramp_kb=1_750_000, tau_h=0.75,   # assumed: 77 MB at start, 1.3 GB at 40 min, 1.8 GB at 3.8 h
    step_p=0.30, step_mean_kb=30_000, noise_kb=2_000,   # assumed: steps the daemon takes by itself, either sign
    rate=27.0, activity_sigma=0.6,                   # served calls an interval: 325 an hour measured; their spread assumed
)


def _poisson(rng, lam):
    if lam > 60:
        return max(0, round(rng.gauss(lam, math.sqrt(lam))))
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def synthetic_rows(seed, hours, leak_kb_per_call=0.0, ramp=True, m=MODEL):
    """A run of daemons back to back for `hours`, each a ramp plus steps plus `leak_kb_per_call` per served call."""
    rng = random.Random(seed)
    sigma = math.log(m["p95_h"] / m["median_h"]) / 1.645
    rows, t0, pid = [], T0, 100_000
    while t0 < T0 + hours * 3600:
        life = min(rng.lognormvariate(math.log(m["median_h"]), sigma) * 3600, 90 * 3600)
        served, wander, leak, up = 0, 0.0, 0.0, 0
        while up <= life:
            h = up / 3600
            rss = m["base_kb"] + (m["ramp_kb"] * (1 - math.exp(-h / m["tau_h"])) if ramp else 0) + wander + leak
            rss += rng.gauss(0, m["noise_kb"])
            rows.append({"ts": iso(t0 + up), "pid": pid, "up_s": up, "rss_kb": int(max(rss, 1000)),
                         "hwm_kb": int(max(rss, 1000)), "calls": served, "served": served, "declined": 0, "by_hook": {}})
            up += STEP
            c = _poisson(rng, m["rate"] * rng.lognormvariate(-m["activity_sigma"] ** 2 / 2, m["activity_sigma"]))
            served += c
            leak += leak_kb_per_call * c
            if rng.random() < m["step_p"]:
                wander += rng.choice((-1, 1)) * rng.expovariate(1 / m["step_mean_kb"])
        t0 += up + rng.uniform(5, 60)
        pid += rng.randint(1, 5000)
    return rows


def sandwich_se(groups):
    """The cluster-robust (sandwich) error of the same fit: the reference the jackknife is held against."""
    cent = []
    for g in groups:
        gb, cb = sum(d for d, _ in g) / len(g), sum(c for _, c in g) / len(g)
        cent.append([(d - gb, c - cb) for d, c in g])
    sxx = sum(x * x for g in cent for _, x in g)
    beta = sum(x * u for g in cent for u, x in g) / sxx
    scores = [sum(x * (u - beta * x) for u, x in g) for g in cent]
    k = len(cent)
    return math.sqrt(k / (k - 1) * sum(s * s for s in scores)) / sxx


@pytest.fixture(autouse=True)
def no_daemon(monkeypatch, tmp_path):
    """Nothing in this file may reach a daemon. --soak reads a file; the census proper (census.run) posts to the daemon that
    RT_DIR or mind_api/state names, which on a box that runs one is the live one. A mutant of main() that skipped the --soak
    branch once made this file's CLI tests do that, 9,000 calls to the live daemon, so run() is a stub that fails the test and
    the runtime dir the CLI would default to holds no daemon."""
    monkeypatch.setattr(census, "run", lambda args: pytest.fail("a test of this file ran the census proper"))
    monkeypatch.setenv("RT_DIR", str(tmp_path / "no-daemon-here"))


# --- 1. the sampler's file -----------------------------------------------------------------------------------------

def test_the_report_reads_the_sampling_interval_the_sampler_writes_at():
    assert census.SOAK_INTERVAL_S == he.SOAK_EVERY_S


@pytest.fixture
def sampler(tmp_path, monkeypatch):
    """The real sampler aimed at a directory of its own, a /proc stand-in with known numbers, and a clock the test moves."""
    status = tmp_path / "status"
    status.write_text("Name:\tpython3\nVmHWM:\t 2000000 kB\nVmRSS:\t 1500000 kB\nRssAnon:\t 1400000 kB\n", encoding="ascii")
    out = tmp_path / "runtime"
    out.mkdir()
    clock = {"t": 1000.0}
    for name, value in (("_soak_dir", None), ("_soak_last", 0.0), ("_soak_t0", 0.0),
                        ("_soak_calls", {"calls": 0, "served": 0, "declined": 0}), ("_soak_by_hook", {})):
        monkeypatch.setattr(he, name, value)
    monkeypatch.setattr(he, "_soak_clock", lambda: clock["t"])
    monkeypatch.setattr(he, "_PROC_STATUS", str(status))
    return out, clock, status


def test_it_reads_the_file_the_sampler_writes(sampler):
    out, clock, status = sampler
    he.enable_soak(out)
    for k in range(6):
        for _ in range(5 + k):
            he._soak_note("calls")
            he._soak_note("served", "presence-tick")
        status.write_text(f"VmHWM:\t 2000000 kB\nVmRSS:\t {1_500_000 + 10_000 * k} kB\n", encoding="ascii")
        clock["t"] += he.SOAK_EVERY_S
        he.soak_sample()
    rc, r = census.soak_report(out / he.SOAK_FILE, cut_s=0.0)
    assert r["rows"] == 7 and r["skipped"] == 0 and r["processes"] == 1
    assert r["by_process"][0]["pid"] == he.os.getpid() and r["by_process"][0]["served"] == 5 + 6 + 7 + 8 + 9 + 10
    assert r["intervals"] == {"kept": 6, "dropped": 0, "without_a_call": 0}
    assert r["covered_h"] == pytest.approx(6 * he.SOAK_EVERY_S / 3600, abs=0.01)
    # and the row the report reads is the row the sampler's contract names
    assert set(json.loads((out / he.SOAK_FILE).read_text().splitlines()[0])) == set(he.SOAK_FIELDS)


# --- 2. reading within a process -----------------------------------------------------------------------------------

def test_rows_are_read_in_file_order_and_a_line_that_is_not_one_is_skipped_and_counted(tmp_path):
    good = rows_of(7, T0, [100, 200], [0, 5])
    tail = '{"ts": "2026-11-03T00:10:00", "pid": 7, "up_s": 600\n' + json.dumps({"pid": 7}) + "\n[1, 2]\n\n"
    p = write(tmp_path / "s.jsonl", good, tail=tail)
    rows, skipped = census.read_soak(p)
    assert [r["up"] for r in rows] == [0, 300] and skipped == 3                # a torn line, a missing field, an array
    assert rows[0]["t"] == T0 and rows[1]["t"] == T0 + 300                     # naive UTC, as the daemon writes it
    assert rows[1]["rss"] == 200.0 and rows[1]["served"] == 5 and rows[1]["hwm"] == 200.0


def test_a_row_missing_a_field_the_report_reads_is_skipped_not_guessed(tmp_path):
    rows = rows_of(7, T0, [100, 200, 300], [0, 5, 9])
    del rows[1]["hwm_kb"]
    del rows[2]["served"]
    got, skipped = census.read_soak(write(tmp_path / "s.jsonl", rows))
    assert len(got) == 1 and skipped == 2


def test_one_segment_per_process_and_a_reused_pid_hours_later_is_another(tmp_path):
    a = rows_of(5, T0, [1, 2, 3], [0, 1, 2])
    b = rows_of(5, T0 + 5 * 3600, [1, 2], [0, 1])                              # the same pid number, five hours on
    c = rows_of(8, T0 + 600, [9, 9], [0, 0])
    segs = census.soak_segments(parsed(a + b + c))
    assert [(s["pid"], len(s["rows"])) for s in segs] == [(5, 3), (5, 2), (8, 2)]


def test_rows_of_two_processes_written_alternately_are_read_as_two():
    a = rows_of(5, T0, [1, 2, 3, 4], [0, 1, 2, 3])
    b = rows_of(6, T0 + 17, [10, 20, 30, 40], [0, 2, 4, 6])
    woven = [x for pair in zip(a, b) for x in pair]
    segs = census.soak_segments(parsed(woven))
    assert {s["pid"]: [r["rss"] for r in s["rows"]] for s in segs} == {5: [1, 2, 3, 4], 6: [10, 20, 30, 40]}


def test_a_repeated_row_is_counted_and_not_used():
    rows = rows_of(5, T0, [1, 2, 3], [0, 1, 2])
    segs = census.soak_segments(parsed(rows[:2] + [rows[1]] + rows[2:]))
    assert len(segs) == 1 and segs[0]["repeats"] == 1 and [r["up"] for r in segs[0]["rows"]] == [0, 300, 600]


def test_a_step_of_the_wall_clock_inside_a_process_does_not_split_it():
    """ts is the wall clock and up_s a monotonic count: a time sync or a paused machine moves ts - up_s inside one process."""
    rows = rows_of(5, T0, [1, 2, 3, 4, 5, 6], [0, 1, 2, 3, 4, 5])
    for r in rows[3:]:
        r["ts"] = iso(census._epoch(r["ts"]) + 1800)                            # the clock jumped half an hour after the third row
    segs = census.soak_segments(parsed(rows))
    assert len(segs) == 1 and len(segs[0]["rows"]) == 6 and segs[0]["repeats"] == 0
    # the control: a reused pid, whose first row starts the count again, is another process however the clock stepped
    again = rows_of(5, T0 + 1800, [1, 2], [0, 1])
    assert len(census.soak_segments(parsed(rows + again))) == 2


def test_intervals_start_at_or_after_the_cut_and_keep_the_cadence():
    seg = census.soak_segments(parsed(rows_of(5, T0, [0, 10, 30, 60, 100, 150], [0, 1, 3, 6, 10, 15])))[0]
    kept, dropped, gone = census.soak_intervals(seg, 0.0)
    assert kept == [(10, 1), (20, 2), (30, 3), (40, 4), (50, 5)] and dropped == 0 and gone == []
    kept, _, _ = census.soak_intervals(seg, 2 * STEP)                              # the pair that STARTS at 600 s is the first kept
    assert kept == [(30, 3), (40, 4), (50, 5)]
    assert census.soak_intervals(seg, 3 * STEP)[0] == [(40, 4), (50, 5)]
    assert census.soak_intervals(seg, 100 * STEP) == ([], 0, [])


def test_a_missing_row_a_short_spacing_and_a_counter_that_went_back_drop_the_interval_and_say_so():
    base = rows_of(5, T0, [0, 10, 20, 30, 40, 50, 60], [0, 1, 2, 3, 4, 5, 6])
    gap = base[:3] + base[4:]                                                   # the 900 s row is missing: one 600 s pair
    short = [dict(r) for r in base]
    short[3]["up_s"] = short[2]["up_s"] + 100                                   # a pair 100 s apart, and the 500 s pair after it
    back = [dict(r, served=r["served"] - 4 if i >= 4 else r["served"]) for i, r in enumerate(base)]   # a counter that restarted
    for rows, dropped in ((gap, 1), (short, 2), (back, 1)):
        seg = census.soak_segments(parsed(rows))[0]
        kept, d, _ = census.soak_intervals(seg, 0.0)
        assert d == dropped and len(kept) + d == len(seg["rows"]) - 1
    # a restart costs the interval it spans and no more: the pairs after it count from the new base
    assert census.soak_intervals(census.soak_segments(parsed(back))[0], 0.0)[0] == [(10, 1)] * 5
    # the control: the same rows without any of the three lose nothing
    assert census.soak_intervals(census.soak_segments(parsed(base))[0], 0.0) == ([(10, 1)] * 6, 0, [])


# --- 3. the fit ----------------------------------------------------------------------------------------------------

def test_the_slope_per_served_call_is_recovered_exactly_whatever_the_drift_of_each_process():
    rows = exact_pids(10, 20, beta=3.0)
    beta, se, k, n = census.soak_fit(groups_at(rows))
    assert beta == pytest.approx(3.0, abs=1e-9) and se < 1e-6 and (k, n) == (10, 200)
    # the control: the same processes without the leak read zero, so the 3.0 above is the construction and not the drift
    flat, _, _, _ = census.soak_fit(groups_at(exact_pids(10, 20, beta=0.0)))
    assert flat == pytest.approx(0.0, abs=1e-9)


def test_the_fit_does_not_move_with_the_level_a_process_starts_at_and_scales_with_the_growth():
    rows = exact_pids(10, 20, beta=3.0)
    base = census.soak_fit(groups_at(rows))
    shifted = [dict(r, rss_kb=r["rss_kb"] + 1_000_000 if r["pid"] == 1003 else r["rss_kb"]) for r in rows]
    assert census.soak_fit(groups_at(shifted))[:2] == pytest.approx(base[:2])
    tenfold = [dict(r, rss_kb=100_000 + 10 * (r["rss_kb"] - 100_000)) for r in rows]
    big = census.soak_fit(groups_at(tenfold))
    assert big[0] == pytest.approx(10 * base[0]) and big[2:] == base[2:]


def test_a_process_with_too_few_intervals_is_left_out_of_the_fit():
    rows = exact_pids(5, 20, beta=2.0) + rows_of(77, T0 + 10 ** 6, [1, 9, 40], [0, 3, 30])     # two intervals
    beta, _, k, n = census.soak_fit(groups_at(rows))
    assert k == 5 and n == 100 and beta == pytest.approx(2.0, abs=1e-9)
    # the control: a process with exactly the least it needs is used
    three = [dict(r, pid=77) for r in exact_pids(1, census.SOAK_MIN_INTERVALS, beta=2.0, start=T0 + 10 ** 6)]
    beta, _, k, n = census.soak_fit(groups_at(exact_pids(5, 20, beta=2.0) + three))
    assert (k, n) == (6, 100 + census.SOAK_MIN_INTERVALS) and beta == pytest.approx(2.0, abs=1e-9)


def test_there_is_nothing_to_fit_without_variation_in_served_calls_or_when_one_process_holds_all_of_it():
    flat = [[(10 * i, 5) for i in range(6)] for _ in range(5)]
    assert census.soak_fit(flat) is None                                        # served calls never vary
    one = [[(10 * i, 5) for i in range(6)] for _ in range(4)] + [[(10 * i, 5 + i) for i in range(6)]]
    assert census.soak_fit(one) is None                                         # leave the one out and nothing varies
    assert census.soak_fit([[(1, 1), (2, 2), (3, 4)]]) is None                  # a single process is no cluster
    control = [[(10 * i, 5 + i % 3) for i in range(6)] for _ in range(4)] + one[-1:]
    assert census.soak_fit(control) is not None


def test_the_error_over_processes_is_wider_than_the_sandwich_when_a_process_carries_the_estimate():
    rng = random.Random(3)
    groups = [[(rng.gauss(0, 5000), 20 + rng.randint(-3, 3)) for _ in range(12)] for _ in range(9)]
    big = []
    for _ in range(12):
        c = 20 + rng.randint(-15, 15)
        big.append((2000 * c + rng.gauss(0, 5000), c))
    groups.append(big)
    _, se, k, _ = census.soak_fit(groups)
    assert k == 10 and se > 1.5 * sandwich_se(groups)
    # the control: with no process dominating, the two agree to within a factor of three
    even = [[(rng.gauss(0, 5000), 20 + rng.randint(-8, 8)) for _ in range(12)] for _ in range(10)]
    assert census.soak_fit(even)[1] < 3 * sandwich_se(even)


# --- 4. the verdict ------------------------------------------------------------------------------------------------

def _verdict(beta_kb_per_call, se_kb_per_call, k=12, threshold=T):
    return census.soak_judge((beta_kb_per_call, se_kb_per_call, k, 200), threshold)


def test_a_clear_excess_over_a_narrow_band_is_a_tripwire_that_asks_for_the_census_and_does_not_roll_back():
    v = _verdict(1.0, 0.01)                                                     # 1000 +- 30 kB per 1000 calls
    assert v["verdict"] == "TRIPWIRE" and v["excess_kb_per_1000"] == 1000.0 and v["band_kb_per_1000"] == 30.0
    assert "isolated census" in v["reason"] and "does not roll the stage back" in v["reason"]
    assert _verdict(0.19, 0.024)["verdict"] == "INCONCLUSIVE"                   # 190 - 72 = 118 is under 128: the band reaches below it
    assert _verdict(0.21, 0.024)["verdict"] == "TRIPWIRE"                       # 210 - 72 = 138 is over: the control


def test_no_growth_over_a_band_narrower_than_the_threshold_is_a_pass():
    v = _verdict(0.0, 0.01)
    assert v["verdict"] == "PASS" and v["resolution_x_threshold"] < 1
    assert _verdict(0.05, 0.01)["verdict"] == "PASS"                            # 50 + 30 = 80 is under 128 and 30 is narrower


def test_a_band_wider_than_the_threshold_is_never_a_pass_whatever_its_centre():
    v = _verdict(-5.0, 0.5)                                                     # -5000 +- 1500: the high end is far under
    assert v["verdict"] == "INCONCLUSIVE" and "the band is not" in v["reason"]
    assert _verdict(0.0, 0.05)["verdict"] == "INCONCLUSIVE"                     # 0 +- 150: the high end is over, the band is wider
    assert _verdict(0.0, 0.04)["verdict"] == "PASS"                             # 0 +- 120: the control, both conditions met


def test_a_band_that_straddles_the_threshold_says_what_the_soak_resolves_as_a_multiple_of_it():
    v = _verdict(0.1, 0.03)                                                     # 100 +- 90: straddles 128, narrower than it
    assert v["verdict"] == "INCONCLUSIVE" and "straddles" in v["reason"] and v["resolution_x_threshold"] == pytest.approx(0.7, abs=0.01)
    wide = _verdict(0.1, 1.0)
    assert wide["verdict"] == "INCONCLUSIVE" and "the isolated census is the instrument that can" in wide["reason"]
    assert wide["resolution_x_threshold"] == pytest.approx(3000 / T, abs=0.01)


def test_too_few_processes_or_nothing_to_fit_is_inconclusive_and_says_which():
    few = census.soak_judge((0.0, 0.001, census.SOAK_MIN_PIDS - 1, 99), T)
    assert few["verdict"] == "INCONCLUSIVE" and f"{census.SOAK_MIN_PIDS - 1} process" in few["reason"]
    assert census.soak_judge((0.0, 0.001, census.SOAK_MIN_PIDS, 99), T)["verdict"] == "PASS"     # the control: one more
    assert "nothing to fit" in census.soak_judge(None, T)["reason"]


def test_under_the_floor_the_band_it_would_have_rides_under_its_own_key_and_is_not_the_estimate():
    few = census.soak_judge((0.0, 0.001, census.SOAK_MIN_PIDS - 1, 99), T)         # 0 +- 3 kB per 1000 calls over 7 processes
    assert few["verdict"] == "INCONCLUSIVE" and "excess_kb_per_1000" not in few and "band_kb_per_1000" not in few
    bf = few["below_floor"]
    assert bf["processes"] == census.SOAK_MIN_PIDS - 1 and bf["band_kb_per_1000"] == 3.0 and bf["excess_kb_per_1000"] == 0.0
    assert bf["resolution_x_threshold"] == pytest.approx(3 / T, abs=0.01)
    assert bf["data_x_for_pass"] is None                                             # under the threshold: only processes are missing
    assert bf["settled_h"] == pytest.approx(99 * census.SOAK_INTERVAL_S / 3600, abs=0.01)
    assert "below_floor" not in census.soak_judge((0.0, 0.001, census.SOAK_MIN_PIDS, 99), T)   # the control: at the floor it IS the estimate
    wide = census.soak_judge((0.5, 0.5, 3, 99), T)                                   # 500 +- 1500, 11.7 times the threshold
    assert wide["below_floor"]["data_x_for_pass"] == pytest.approx((1500 / T) ** 2, rel=0.01)
    assert "below_floor" not in census.soak_judge(None, T)                           # nothing to fit says nothing about a band


def test_the_report_prints_the_band_under_the_floor_and_says_when_a_pass_is_unreachable(tmp_path):
    rows = exact_pids(census.SOAK_MIN_PIDS - 3, 30, 0.1, scale=10)
    rc, r = census.soak_report(write(tmp_path / "s.jsonl", rows), cut_s=0.0)
    assert rc == 2 and r["verdict"] == "INCONCLUSIVE" and "below_floor" in r and "excess_kb_per_1000" not in r
    text = "\n".join(census.soak_text(r))
    assert "below floor" in text and f"under the floor of {census.SOAK_MIN_PIDS}" in text
    assert f"a PASS waits on processes ({census.SOAK_MIN_PIDS} needed)" in text      # exact data: the band is already narrow
    far = dict(r, below_floor=dict(r["below_floor"], band_kb_per_1000=1500.0, resolution_x_threshold=11.72,
                                   data_x_for_pass=137.3, settled_h=8.25))
    assert "a PASS is unreachable inside it" in "\n".join(census.soak_text(far))     # 137.3 x 8.25 h = 1,133 h against a week's 168
    near = dict(r, below_floor=dict(r["below_floor"], band_kb_per_1000=200.0, resolution_x_threshold=1.56,
                                    data_x_for_pass=2.4, settled_h=8.25))
    held = "\n".join(census.soak_text(near))                                         # 2.4 x 8.25 h = 20 h: inside the week
    assert "unreachable" not in held and "can hold" in held


# --- the estimator on synthetic weeks ------------------------------------------------------------------------------

def test_a_ramp_alone_never_trips_the_wire_and_the_report_says_what_it_could_not_resolve(tmp_path):
    """No noise and no steps: the only growth is the ramp, whose curvature past the cut is all that is left to the estimate."""
    quiet = dict(MODEL, step_p=0.0, noise_kb=0)
    p = write(tmp_path / "s.jsonl", synthetic_rows(11, 24 * 30, m=quiet))
    rc, r = census.soak_report(p, cut_s=2 * 3600.0)
    assert r["settled"]["processes"] >= census.SOAK_MIN_PIDS
    assert rc == 2 and r["verdict"] == "INCONCLUSIVE"
    assert abs(r["excess_kb_per_1000"]) < r["band_kb_per_1000"]                 # zero to within its own band, not a leak
    assert r["resolution_x_threshold"] > 10 and "isolated census" in r["reason"]
    # the control: the same month with the ramp taken out reads PASS, so it is the ramp's curvature that fills the band
    flat = write(tmp_path / "f.jsonl", synthetic_rows(11, 24 * 30, ramp=False, m=quiet))
    rc, f = census.soak_report(flat, cut_s=2 * 3600.0)
    assert rc == 0 and f["verdict"] == "PASS" and f["excess_kb_per_1000"] == 0.0


def test_a_leak_at_the_threshold_is_not_a_pass_at_the_resolution_a_week_has(tmp_path):
    p = write(tmp_path / "s.jsonl", synthetic_rows(21, 24 * 7, leak_kb_per_call=T / 1000))
    rc, r = census.soak_report(p, cut_s=2 * 3600.0)
    assert r["settled"]["processes"] >= census.SOAK_MIN_PIDS
    assert r["verdict"] == "INCONCLUSIVE" and rc == 2 and r["resolution_x_threshold"] > 10


def test_a_gross_leak_trips_the_wire_through_a_ramp_and_the_daemons_own_steps(tmp_path):
    p = write(tmp_path / "s.jsonl", synthetic_rows(31, 24 * 30, leak_kb_per_call=2000.0))      # 2 MB kept per served call
    rc, r = census.soak_report(p, cut_s=2 * 3600.0)
    assert r["verdict"] == "TRIPWIRE" and rc == 1
    assert r["excess_kb_per_1000"] == pytest.approx(2_000_000, rel=0.5)
    # the control: the same month without the leak does not
    clean = write(tmp_path / "c.jsonl", synthetic_rows(31, 24 * 30))
    assert census.soak_report(clean, cut_s=2 * 3600.0)[1]["verdict"] != "TRIPWIRE"


def test_a_week_without_a_leak_rarely_trips_the_wire(tmp_path):
    trips, judged = 0, 0
    for seed in range(48):
        _, r = census.soak_report(write(tmp_path / f"w{seed}.jsonl", synthetic_rows(500 + seed, 24 * 7)), cut_s=2 * 3600.0)
        judged += "excess_kb_per_1000" in r
        trips += r["verdict"] == "TRIPWIRE"
    assert judged >= 40, f"only {judged} of 48 synthetic weeks had {census.SOAK_MIN_PIDS} processes past the cut"
    assert trips <= 3, f"{trips} of {judged} weeks with no leak tripped the wire"


# --- the report ----------------------------------------------------------------------------------------------------

def test_the_ramp_cut_chooses_who_is_read_and_the_table_prints_the_standard_cuts_beside_it(tmp_path):
    p = write(tmp_path / "s.jsonl", exact_pids(10, 40, beta=0.0))
    _, r = census.soak_report(p, cut_s=5 * STEP)
    assert [t["cut_s"] for t in r["sensitivity"]] == sorted(set(census.SOAK_CUTS_S) | {5 * STEP})
    assert r["cut_s"] == 5 * STEP and r["settled"]["intervals"] == 10 * 35 and r["settled"]["processes"] == 10
    assert r["intervals"] == {"kept": 10 * 40, "dropped": 0, "without_a_call": 0}      # the arrival figures do not depend on the cut
    _, late = census.soak_report(p, cut_s=38 * STEP)
    assert late["settled"]["intervals"] == 0 and late["verdict"] == "INCONCLUSIVE"
    assert [t["intervals"] for t in r["sensitivity"] if t["cut_s"] == 5 * STEP] == [350]


def test_the_report_names_what_it_covers_and_the_rate_calls_arrive_at(tmp_path):
    a = rows_of(5, T0, [100, 200, 300, 400], [0, 10, 10, 30])                   # one interval with no call
    b = rows_of(6, T0 + 3 * 3600, [100, 200, 300], [0, 5, 15])
    rc, r = census.soak_report(write(tmp_path / "s.jsonl", a + b), cut_s=0.0)
    assert r["rows"] == 7 and r["processes"] == 2
    assert r["covered_h"] == pytest.approx((3 * 300 + 2 * 300) / 3600, abs=0.01)
    assert r["span_h"] == pytest.approx((3 * 3600 + 600) / 3600, abs=0.01)
    assert r["coverage"] == pytest.approx(1500 / (3 * 3600 + 600), abs=0.001)      # 25 minutes of rows over a span of 3 h 10 min
    assert r["served"] == 30 + 15 and r["intervals"] == {"kept": 5, "dropped": 0, "without_a_call": 1}
    assert r["served_per_h"] == pytest.approx(45 / r["covered_h"], rel=0.01)


def test_no_row_is_inconclusive_and_says_so_not_zero_growth(tmp_path):
    empty = tmp_path / "s.jsonl"
    empty.write_text("")
    rc, r = census.soak_report(empty)
    assert rc == 2 and r["verdict"] == "INCONCLUSIVE" and "not a reading of zero growth" in r["reason"]
    assert r["rows"] == 0 and r["processes"] == 0


def test_the_longest_process_comes_first_and_carries_its_peak_and_its_settled_drift(tmp_path):
    rows = rows_of(5, T0, [10, 20, 30], [0, 1, 2]) + rows_of(6, T0 + 10 ** 6, [100, 350, 400, 500, 600], [0, 1, 2, 3, 4])
    for r in rows:
        if r["pid"] == 6:
            r["hwm_kb"] = r["rss_kb"] + 77
    _, r = census.soak_report(write(tmp_path / "s.jsonl", rows), cut_s=STEP)
    first = r["by_process"][0]
    assert first["pid"] == 6 and first["hours"] == pytest.approx(4 * STEP / 3600, abs=0.01)
    assert first["rss_first_kb"] == 100 and first["rss_last_kb"] == 600 and first["hwm_kb"] == 677
    # the least-squares slope through the four rows from the cut on, (300, 350) .. (1200, 600): 127500 / 450000 kB a second.
    # The row AT the cut is in it, and the first row, before it, is not (a fit through all five reads 0.4 kB a second)
    assert first["settled_kb_per_h"] == 1020 and r["by_process"][1]["settled_kb_per_h"] is None


# --- the command line ----------------------------------------------------------------------------------------------

def _run(args, capsys):
    rc = census.main(args)
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_the_text_report_opens_on_the_file_and_ends_on_the_verdict_line(tmp_path, capsys):
    p = write(tmp_path / "s.jsonl", exact_pids(10, 20, beta=0.0))
    rc, out, _ = _run(["--soak", str(p), "--ramp-cut-s", "0"], capsys)
    lines = out.splitlines()
    assert lines[0].startswith("daemon-rss-soak  file=") and str(p) in lines[0]
    assert lines[-1].startswith("VERDICT: PASS -- ") and rc == 0
    assert any(ln.startswith("resolution") for ln in lines) and any(ln.startswith("cut ") for ln in lines)
    assert sum(ln.startswith("cut ") for ln in lines) == len(set(census.SOAK_CUTS_S) | {0.0})


def test_the_exit_code_is_the_verdict_0_pass_1_tripwire_2_inconclusive_3_no_such_file(tmp_path, capsys):
    ok = write(tmp_path / "ok.jsonl", exact_pids(10, 20, beta=0.0))
    leak = write(tmp_path / "leak.jsonl", exact_pids(10, 20, beta=3.0))
    few = write(tmp_path / "few.jsonl", exact_pids(3, 20, beta=0.0))
    assert _run(["--soak", str(ok), "--ramp-cut-s", "0"], capsys)[0] == 0
    assert _run(["--soak", str(leak), "--ramp-cut-s", "0"], capsys)[0] == 1
    assert _run(["--soak", str(few), "--ramp-cut-s", "0"], capsys)[0] == 2
    rc, out, err = _run(["--soak", str(tmp_path / "gone.jsonl")], capsys)
    assert rc == 3 and out == "" and "cannot read" in json.loads(err)["error"]


def test_json_carries_the_figures_and_the_threshold_flag_is_honoured(tmp_path, capsys):
    p = write(tmp_path / "s.jsonl", exact_pids(10, 20, beta=0.1, scale=10))     # 100 kB per 1000 calls, no noise
    rc, out, _ = _run(["--soak", str(p), "--ramp-cut-s", "0", "--json"], capsys)
    r = json.loads(out)
    assert rc == 0 and r["verdict"] == "PASS" and r["threshold_kb_per_1000"] == T
    assert r["excess_kb_per_1000"] == pytest.approx(100.0, abs=0.01)
    assert {"rows", "skipped", "processes", "coverage", "served_per_h", "settled", "sensitivity", "by_process",
            "resolution_x_threshold", "band_kb_per_1000"} <= set(r)
    assert json.loads(_run(["--soak", str(p), "--json"], capsys)[1])["cut_s"] == census.SOAK_CUT_S      # the default cut
    rc, out, _ = _run(["--soak", str(p), "--ramp-cut-s", "0", "--json", "--max-kb-per-1000", "50"], capsys)
    assert rc == 1 and json.loads(out)["verdict"] == "TRIPWIRE" and json.loads(out)["threshold_kb_per_1000"] == 50


def test_a_negative_cut_is_refused_before_any_file_is_read(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        census.main(["--soak", str(tmp_path / "never-read.jsonl"), "--ramp-cut-s=-1"])
    assert e.value.code == 2


def test_a_threshold_of_zero_or_less_is_refused_for_the_soak_only(tmp_path, monkeypatch, capsys):
    """The soak reports its band as a multiple of the threshold, so a zero one has no report to give: it is refused before the
    file is read (without the guard it was a ZeroDivisionError once 8 processes reach the cut)."""
    for bad in ("0", "-5"):
        with pytest.raises(SystemExit) as e:
            census.main(["--soak", str(tmp_path / "never-read.jsonl"), f"--max-kb-per-1000={bad}"])
        assert e.value.code == 2
    seen = []
    monkeypatch.setattr(census, "run", lambda args: seen.append(args.max_kb_per_1000) or (0, {"verdict": "PASS"}))
    assert census.main(["--json", "--max-kb-per-1000=0"]) == 0 and seen == [0.0]       # the census compares and does not divide


def test_the_soak_mode_reads_no_process_and_reaches_no_daemon(tmp_path, capsys, monkeypatch):
    """(The autouse no_daemon fixture is what fails the run if main() reaches census.run.)"""
    monkeypatch.setattr(census, "read_rss_kb", lambda pid: pytest.fail("--soak read /proc"))
    p = write(tmp_path / "s.jsonl", exact_pids(10, 20, beta=0.0))
    assert _run(["--soak", str(p), "--ramp-cut-s", "0"], capsys)[0] == 0


def test_the_fixture_that_keeps_these_tests_off_the_daemon_fails_a_run_that_reaches_the_census(tmp_path):
    """The control for the fixture above: without it being armed a stray call would be silent."""
    with pytest.raises(pytest.fail.Exception, match="ran the census proper"):
        census.run(None)


# --- a window that was not production traffic ----------------------------------------------------------------------

def burst_rows(pid_index=4, at=10, extra_calls=9000, extra_kb=30_000):
    """exact_pids(10, 20) with no leak, except that one process takes `extra_calls` served calls and `extra_kb` kB in the one
    interval that ends at its row `at`: a census run pointed at the live daemon. Returns (rows, the two row times of that interval)."""
    rows = exact_pids(10, 20, beta=0.0)
    first = T0 + pid_index * (20 + 2) * STEP
    for r in rows:
        if r["pid"] == 1000 + pid_index and r["up_s"] >= at * STEP:
            for k in ("calls", "served"):
                r[k] += extra_calls
            for k in ("rss_kb", "hwm_kb"):
                r[k] += extra_kb
    return rows, first + (at - 1) * STEP, first + at * STEP


def test_an_interval_that_overlaps_a_window_is_set_aside_whole_and_one_that_only_touches_it_is_not():
    seg = census.soak_segments(parsed(rows_of(5, T0, [0, 10, 30, 60, 100, 150], [0, 1, 3, 6, 10, 15])))[0]
    kept, dropped, gone = census.soak_intervals(seg, 0.0, [(T0 + 650, T0 + 700)])     # inside the pair 600 -> 900 s
    assert kept == [(10, 1), (20, 2), (40, 4), (50, 5)] and dropped == 0 and gone == [(300, 3)]
    kept, _, gone = census.soak_intervals(seg, 0.0, [(T0 + 400, T0 + 1000)])          # across 300 -> 600, 600 -> 900, 900 -> 1200
    assert kept == [(10, 1), (50, 5)] and gone == [(300, 2), (300, 3), (300, 4)]
    # a window that starts and ends exactly on row times takes the pair it overlaps and not the two it only touches
    kept, _, gone = census.soak_intervals(seg, 0.0, [(T0 + 600, T0 + 900)])
    assert kept == [(10, 1), (20, 2), (40, 4), (50, 5)] and gone == [(300, 3)]
    # the control: a window before the first row and one after the last take nothing
    assert census.soak_intervals(seg, 0.0, [(T0 - 900, T0 - 600), (T0 + 2000, T0 + 2300)])[2] == []


def test_a_burst_that_was_not_production_traffic_moves_the_estimate_until_its_window_is_excluded(tmp_path):
    rows, lo, hi = burst_rows()
    p = write(tmp_path / "s.jsonl", rows)
    rc, r = census.soak_report(p, cut_s=0.0)
    # 9,000 calls and 30 MB in one interval of one process: a reading of about 3,000 kB per 1000 calls from a leakless daemon,
    # carried by that process alone, which the error over processes shows as a band wider than the reading
    assert r["verdict"] == "INCONCLUSIVE" and abs(r["excess_kb_per_1000"]) > 5 * T
    assert r["band_kb_per_1000"] > abs(r["excess_kb_per_1000"])
    rc, r = census.soak_report(p, cut_s=0.0, exclude=[((lo + hi) / 2 - 1, (lo + hi) / 2 + 1)])
    assert rc == 0 and r["verdict"] == "PASS" and r["excess_kb_per_1000"] == 0.0
    # the control: the file without the burst reads PASS to begin with
    assert census.soak_report(write(tmp_path / "c.jsonl", exact_pids(10, 20, beta=0.0)), cut_s=0.0)[0] == 0


def test_the_excluded_window_is_counted_and_taken_out_of_the_arrival_figures(tmp_path):
    rows, lo, hi = burst_rows()
    window = (lo + 60, hi - 60)
    _, r = census.soak_report(write(tmp_path / "s.jsonl", rows), cut_s=0.0, exclude=[window])
    _, plain = census.soak_report(write(tmp_path / "p.jsonl", exact_pids(10, 20, beta=0.0)), cut_s=0.0)
    e = r["excluded"]
    assert e["windows"] == [[iso(window[0]), iso(window[1])]] and e["intervals"] == 1
    assert e["hours"] == pytest.approx(300 / 3600, abs=0.01) and e["served"] > 9000
    ordinary = e["served"] - 9000                                                     # the interval's own calls besides the burst
    assert r["served"] == plain["served"] - ordinary
    assert r["covered_h"] == pytest.approx(plain["covered_h"] - 300 / 3600, abs=0.01)
    assert r["intervals"]["kept"] == plain["intervals"]["kept"] - 1
    # the control: with no window the entry is there and says nothing was set aside
    assert plain["excluded"] == {"windows": [], "intervals": 0, "served": 0, "hours": 0.0}


def test_exclude_on_the_command_line_names_a_window_in_the_files_own_timestamps(tmp_path, capsys):
    rows, lo, hi = burst_rows()
    p = write(tmp_path / "s.jsonl", rows)
    a, b = iso(lo + 60), iso(hi - 60)
    rc, out, _ = _run(["--soak", str(p), "--ramp-cut-s", "0", "--exclude", a, b], capsys)
    lines = out.splitlines()
    assert rc == 0 and lines[-1].startswith("VERDICT: PASS -- ")
    assert any(ln.startswith("excluded") and a in ln and b in ln and "1 intervals" in ln for ln in lines)
    far = ["2026-01-01T00:00:00", "2026-01-02T00:00:00"]
    rc, out, _ = _run(["--soak", str(p), "--ramp-cut-s", "0", "--json", "--exclude", a, b, "--exclude", *far], capsys)
    r = json.loads(out)
    assert rc == 0 and r["excluded"]["windows"] == [[a, b], far] and r["excluded"]["intervals"] == 1
    # the control: without the window the same file is not a PASS
    assert _run(["--soak", str(p), "--ramp-cut-s", "0"], capsys)[0] == 2


def test_a_window_that_is_not_two_timestamps_in_order_is_refused_before_any_file_is_read(tmp_path):
    never = str(tmp_path / "never-read.jsonl")
    for bad in (["yesterday", "2026-11-03T00:00:00"], ["2026-11-03T00:00:00", "2026-11-03T00:00:00"],
                ["2026-11-03T01:00:00", "2026-11-03T00:00:00"]):
        with pytest.raises(SystemExit) as e:
            census.main(["--soak", never, "--exclude", *bad])
        assert e.value.code == 2
    # the control: two timestamps in order are accepted, and the file is then read (and is not there)
    assert census.main(["--soak", never, "--exclude", "2026-11-03T00:00:00", "2026-11-03T01:00:00"]) == 3
