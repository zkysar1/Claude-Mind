"""Tests for the box-level liveness probe (, guard-5821).

The load-bearing case is the one that motivated the probe: a box whose only
Body is a WORKER reads agent-state IDLE for as long as the worker loops, because
the reducer owns that file. `test_idle_agent_state_with_fresh_worker_reads_busy`
and its four-box parametrization are that case; a probe that consulted
agent-state would return NONE_SEEN there and fail them.

The second property is the negative one: NONE_SEEN is a FLOOR and never "idle",
so every path that cannot rule a Body out must say UNKNOWN, and a scan that
found nothing must still report WHAT it scanned (rb-245, guard-1922).
"""
import datetime as dt
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import box_busy as bb  # noqa: E402
import worker_stall as ws  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
NOW = dt.datetime(2026, 11, 17, 12, 0, 0)


def _doc(host="box-a", age_min=2, state="active", role="worker", **extra):
    ts = (NOW - dt.timedelta(minutes=age_min)).strftime("%Y-%m-%dT%H:%M:%S")
    d = {"sid": "s", "agent": "a", "host": host, "ts": ts, "body_state": state,
         "machine_id": "", "role": role}
    d.update(extra)
    return d


def _row(agent, sid, doc):
    return {"agent": agent, "sid": sid, "doc": doc}


def _enum(rows, complete=True, read_via="authoritative", errors=0, reason=None):
    def fn(_root):
        return rows, {"read_via": read_via, "complete": complete,
                      "carrier_read_errors": errors, "reason": reason}
    return fn


def _boom(_root):
    raise RuntimeError("store unreachable")


def _collect(tmp_path, host, rows=(), this_host="box-z", **kw):
    kw.setdefault("enumerate_fn", _enum(list(rows)))
    return bb.collect(host, agents_root=tmp_path, this_host=this_host, now=NOW, **kw)


def _write_local_carrier(root, agent, sid, doc):
    d = root / agent / "session"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"body-heartbeat-{sid}.json").write_text(json.dumps(doc), encoding="utf-8")


def _write_tick(root, agent, sid, age_min):
    d = root / agent / "sessions" / sid
    d.mkdir(parents=True, exist_ok=True)
    p = d / "body-heartbeat"
    p.write_text("", encoding="utf-8")
    t = (NOW - dt.timedelta(minutes=age_min)).timestamp()
    os.utime(p, (t, t))


# --- the incident: agent-state IDLE is blind to a worker --------------------------

@pytest.mark.parametrize("box", ["box-a", "box-b", "box-c", "box-d"])
def test_idle_agent_state_with_fresh_worker_reads_busy(tmp_path, box):
    """Four boxes mid-execution, every one with agent-state IDLE, must each read BUSY."""
    (tmp_path / "alpha" / "session").mkdir(parents=True)
    (tmp_path / "alpha" / "session" / "agent-state").write_text("IDLE\n", encoding="utf-8")
    rows = [_row("alpha", f"sid-{box}", _doc(host=box, role="worker"))]
    out = _collect(tmp_path, box, rows)
    assert (tmp_path / "alpha" / "session" / "agent-state").read_text().strip() == "IDLE"
    assert out["verdict"] == bb.V_BUSY
    assert out["bodies"][0]["role"] == "worker"
    assert out["bodies"][0]["seen_via"] == ["carrier:store"]


def test_probe_never_writes_agent_state_or_anything_else(tmp_path):
    """A worker must never WRITE agent-state; the probe is a pure read of the tree."""
    (tmp_path / "alpha" / "session").mkdir(parents=True)
    (tmp_path / "alpha" / "session" / "agent-state").write_text("IDLE\n", encoding="utf-8")
    _write_tick(tmp_path, "alpha", "sid-1", age_min=1)
    before = sorted((p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*"))
    _collect(tmp_path, "box-z")
    after = sorted((p.relative_to(tmp_path), p.stat().st_mtime_ns) for p in tmp_path.rglob("*"))
    assert before == after


# --- what counts as a live Body ---------------------------------------------------

def test_carrier_of_another_host_is_not_counted(tmp_path):
    out = _collect(tmp_path, "box-a", [_row("alpha", "s1", _doc(host="box-b"))])
    assert out["verdict"] == bb.V_NONE_SEEN
    assert out["bodies_live"] == 0


def test_fresh_carrier_of_a_finished_body_is_not_running(tmp_path):
    out = _collect(tmp_path, "box-a", [_row("alpha", "s1", _doc(state="closed-graceful", age_min=1))])
    assert out["verdict"] == bb.V_NONE_SEEN
    assert out["carriers_on_host"]["closed"] == 1


def test_parked_body_counts_as_running(tmp_path):
    out = _collect(tmp_path, "box-a", [_row("alpha", "s1", _doc(state="parked", age_min=30))])
    assert out["verdict"] == bb.V_BUSY
    assert out["bodies"][0]["status"] == bb.S_PARKED


def test_freshness_window_boundary_is_workers_own_constant(tmp_path):
    w = int(ws.DEFAULT_STALE_MINUTES)
    at = _collect(tmp_path, "box-a", [_row("alpha", "s1", _doc(age_min=w))])
    over = _collect(tmp_path, "box-a", [_row("alpha", "s1", _doc(age_min=w + 1))])
    assert at["verdict"] == bb.V_BUSY
    assert over["verdict"] == bb.V_NONE_SEEN
    assert over["carriers_on_host"]["stale"] == 1


def test_single_predicate_inherits_worker_stall_states():
    """One predicate per question: every state worker_stall treats as closed is closed here."""
    assert bb.WINDOW_MINUTES == ws.DEFAULT_STALE_MINUTES
    for state in ws.CLOSED_BODY_STATES:
        assert bb.classify_carrier(_doc(state=state, age_min=1), NOW)[0] == bb.S_CLOSED
    assert bb.classify_carrier(_doc(state=ws.PARKED_BODY_STATE, age_min=1), NOW)[0] == bb.S_PARKED
    assert bb.classify_carrier(_doc(state="a-future-live-state", age_min=1), NOW)[0] == bb.S_LIVE


@pytest.mark.parametrize("query,doc", [
    ("box-a", {"host": "BOX-A", "ts": "2026-11-17T11:58:00", "body_state": "active"}),
    ("box-a", {"host": "elsewhere", "machine_id": "box-a", "ts": "2026-11-17T11:58:00", "body_state": "active"}),
    ("BOX-A", {"host": "box-a", "ts": "2026-11-17T11:58:00", "body_state": "active"}),  # the query's own case
])
def test_host_match_is_case_insensitive_and_accepts_machine_id(tmp_path, query, doc):
    out = _collect(tmp_path, query, [_row("alpha", "s1", doc)])
    assert out["verdict"] == bb.V_BUSY


def test_empty_query_never_matches_an_empty_field():
    assert bb.same_host({"host": "", "machine_id": ""}, "") is False
    assert bb.same_host({"host": ""}, "box-a") is False


# --- UNKNOWN: a read that cannot rule a Body out is never NONE_SEEN ---------------

def test_degraded_store_read_for_another_box_is_unknown(tmp_path):
    out = _collect(tmp_path, "box-a", [], enumerate_fn=_enum([], complete=False, read_via="local-mirror",
                                                              reason="authoritative unavailable"))
    assert out["verdict"] == bb.V_UNKNOWN
    assert any("store of record unread" in g for g in out["gaps"])


def test_store_exception_for_another_box_is_unknown(tmp_path):
    out = _collect(tmp_path, "box-a", enumerate_fn=_boom)
    assert out["verdict"] == bb.V_UNKNOWN
    assert "RuntimeError" in out["gaps"][0]


def test_positive_evidence_outranks_a_degraded_read(tmp_path):
    rows = [_row("alpha", "s1", _doc())]
    out = _collect(tmp_path, "box-a", rows, enumerate_fn=_enum(rows, complete=False, read_via="local-mirror"))
    assert out["verdict"] == bb.V_BUSY
    assert out["gaps"] == []


def test_unreadable_ts_on_this_host_is_unknown_without_a_positive(tmp_path):
    bad = _doc()
    del bad["ts"]
    out = _collect(tmp_path, "box-a", [_row("alpha", "s1", bad)])
    assert out["verdict"] == bb.V_UNKNOWN
    live = _collect(tmp_path, "box-a", [_row("alpha", "s1", bad), _row("alpha", "s2", _doc())])
    assert live["verdict"] == bb.V_BUSY


def test_store_carrier_read_errors_make_an_empty_scan_unknown(tmp_path):
    out = _collect(tmp_path, "box-a", [], enumerate_fn=_enum([], errors=2))
    assert out["verdict"] == bb.V_UNKNOWN
    assert "2 store carrier(s) unreadable" in out["gaps"][0]


# --- this box: the local checkout answers without the store -----------------------

def test_this_box_local_carrier_busy_skips_the_store(tmp_path):
    calls = []

    def counting(root):
        calls.append(root)
        return _enum([])(root)

    _write_local_carrier(tmp_path, "zeta", "sid-1", _doc(host="box-z", role="reducer"))
    out = _collect(tmp_path, "box-z", enumerate_fn=counting)
    assert out["verdict"] == bb.V_BUSY
    assert calls == []  # skipped, not read-and-failed: a failed read also leaves read False
    assert out["sources"]["store"]["read"] is False
    assert out["sources"]["store"]["why"].startswith("skipped")
    assert out["caveats"] == []
    assert out["bodies"][0]["seen_via"] == ["carrier:local"]


def test_this_box_with_unreadable_store_is_none_seen_with_a_caveat_not_a_gap(tmp_path):
    out = _collect(tmp_path, "box-z", enumerate_fn=_boom)
    assert out["verdict"] == bb.V_NONE_SEEN
    assert out["gaps"] == []
    assert out["caveats"] and "scanned locally" in out["caveats"][0]


def test_this_box_name_match_is_case_insensitive(tmp_path):
    out = _collect(tmp_path, "BOX-Z", this_host="box-z", enumerate_fn=_boom)
    assert out["this_box"] is True


def test_unreadable_local_carrier_file_is_a_gap(tmp_path):
    d = tmp_path / "zeta" / "session"
    d.mkdir(parents=True)
    (d / "body-heartbeat-bad.json").write_text("{not json", encoding="utf-8")
    out = _collect(tmp_path, "box-z", enumerate_fn=_enum([]))
    assert out["verdict"] == bb.V_UNKNOWN
    assert out["sources"]["local_carriers"]["read_errors"] == 1


def test_fresh_local_tick_alone_is_busy(tmp_path):
    _write_tick(tmp_path, "alpha", "sid-w", age_min=3)
    out = _collect(tmp_path, "box-z", enumerate_fn=_boom)
    assert out["verdict"] == bb.V_BUSY
    assert out["bodies"][0]["seen_via"] == ["tick:local"]
    assert out["bodies"][0]["status"] == "tick"


def test_stale_local_tick_is_not_counted(tmp_path):
    _write_tick(tmp_path, "alpha", "sid-w", age_min=int(ws.DEFAULT_STALE_MINUTES) + 1)
    assert _collect(tmp_path, "box-z", enumerate_fn=_enum([]))["verdict"] == bb.V_NONE_SEEN


def test_tick_of_a_body_whose_carrier_says_finished_is_its_close_stamp(tmp_path):
    _write_local_carrier(tmp_path, "alpha", "sid-w", _doc(host="box-z", state="closed-graceful", age_min=1))
    _write_tick(tmp_path, "alpha", "sid-w", age_min=1)
    out = _collect(tmp_path, "box-z", enumerate_fn=_enum([]))
    assert out["verdict"] == bb.V_NONE_SEEN
    assert out["bodies"] == []


def test_a_body_seen_by_carrier_and_tick_is_one_row(tmp_path):
    _write_local_carrier(tmp_path, "alpha", "sid-w", _doc(host="box-z", age_min=9))
    _write_tick(tmp_path, "alpha", "sid-w", age_min=1)
    out = _collect(tmp_path, "box-z", enumerate_fn=_boom)
    assert out["bodies_live"] == 1
    assert sorted(out["bodies"][0]["seen_via"]) == ["carrier:local", "tick:local"]
    assert out["bodies"][0]["age_s"] == 60  # the freshest of the two sightings


def test_self_row_is_marked_and_counted_apart(tmp_path):
    _write_local_carrier(tmp_path, "zeta", "sid-me", _doc(host="box-z", role="reducer"))
    _write_local_carrier(tmp_path, "alpha", "sid-w", _doc(host="box-z", role="worker"))
    out = _collect(tmp_path, "box-z", enumerate_fn=_boom, my_sid="sid-me")
    assert out["bodies_live"] == 2
    assert out["bodies_other_than_me"] == 1
    assert [r["self"] for r in out["bodies"]] == [False, True]  # sorted by (agent, sid)


# --- reporting --------------------------------------------------------------------

def test_none_seen_reports_what_it_scanned_and_never_says_idle(tmp_path):
    rows = [_row("alpha", f"s{i}", _doc(host="box-b")) for i in range(5)]
    out = _collect(tmp_path, "box-a", rows)
    text = bb.render_text(out)
    assert "IDLE" not in text.splitlines()[0]
    assert "NONE_SEEN" in text.splitlines()[0]
    assert "store 5 carrier(s) [authoritative]" in text
    assert "not 'idle'" in text


def test_a_host_no_carrier_ever_named_lists_the_hosts_the_store_knows(tmp_path):
    """A typo or FQDN reads exactly like an empty box; the report must say what IS known."""
    rows = [_row("alpha", "s1", _doc(host="box-b")), _row("alpha", "s2", _doc(host="box-c"))]
    out = _collect(tmp_path, "box-a.example", rows)
    assert out["verdict"] == bb.V_NONE_SEEN
    assert out["sources"]["store"]["known_hosts"] == ["box-b", "box-c"]
    assert "no carrier of any age names host 'box-a.example'" in out["caveats"][0]


def test_a_host_with_only_a_stale_carrier_is_known_and_draws_no_such_caveat(tmp_path):
    stale = _doc(host="box-a", age_min=int(ws.DEFAULT_STALE_MINUTES) + 5)
    out = _collect(tmp_path, "box-a", [_row("alpha", "s1", stale)])
    assert out["verdict"] == bb.V_NONE_SEEN
    assert out["caveats"] == []
    assert "known_hosts" not in out["sources"]["store"]


@pytest.mark.parametrize("verdict_rows,expect_rc", [
    ([_row("alpha", "s1", _doc())], 0),
    ([], 1),
])
def test_main_maps_verdicts_to_exit_codes(tmp_path, monkeypatch, capsys, verdict_rows, expect_rc):
    monkeypatch.setattr(bb, "_agents_root", lambda: tmp_path)
    monkeypatch.setattr(bb.socket, "gethostname", lambda: "box-z")
    monkeypatch.setattr(bb.ws, "enumerate_carriers", _enum(verdict_rows))
    # collect() takes its own clock, so pin it by wrapping rather than editing production code.
    real = bb.collect
    monkeypatch.setattr(bb, "collect", lambda host, **kw: real(host, **{**kw, "now": NOW}))
    assert bb.main(["--host", "box-a", "--json"]) == expect_rc
    assert json.loads(capsys.readouterr().out)["host"] == "box-a"


def test_main_returns_2_on_unknown(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bb, "_agents_root", lambda: tmp_path)
    monkeypatch.setattr(bb.socket, "gethostname", lambda: "box-z")
    monkeypatch.setattr(bb.ws, "enumerate_carriers", _boom)
    assert bb.main(["--host", "box-a"]) == 2
    assert "UNKNOWN" in capsys.readouterr().out


# --- the shell wrapper, black box (hermetic: STORAGE_BACKEND=local, read-only) ----

def _run_wrapper(*args):
    env = {**os.environ, "STORAGE_BACKEND": "local"}
    return subprocess.run([BASH, str(CORE_SCRIPTS / "box-busy.sh"), *args],
                          capture_output=True, text=True, env=env)


def test_wrapper_help_exits_zero_and_names_the_exit_codes():
    r = _run_wrapper("--help")
    assert r.returncode == 0
    assert "BUSY" in r.stdout and "NONE_SEEN" in r.stdout


def test_wrapper_for_a_box_nobody_published_without_a_store_is_unknown_not_idle():
    """With no authoritative store, another box cannot be ruled out: rc 2, never rc 1."""
    r = _run_wrapper("--host", "box-that-no-carrier-names", "--json")
    assert r.returncode == 2, r.stderr
    out = json.loads(r.stdout)
    assert out["verdict"] == bb.V_UNKNOWN
    assert out["sources"]["store"]["read_via"] != "authoritative"


# --- a crash must never read as NONE_SEEN (independent review of ) -------
# Python exits 1 on an uncaught exception, and 1 is this probe's NONE_SEEN code, so a
# crash would read as "nothing seen": the dangerous direction. Any failure to produce a
# verdict has to come out as UNKNOWN (2), at all three layers: the data, main(), the wrapper.

@pytest.mark.parametrize("bad", [[1, 2, 3], "text", 5, None], ids=["list", "str", "int", "null"])
def test_store_carrier_that_is_not_a_json_object_is_unreadable_not_a_crash(tmp_path, bad):
    """worker_stall.enumerate_carriers hands a parsed non-object through as `doc`, uncounted."""
    out = _collect(tmp_path, "box-a", [_row("alpha", "s1", bad)])
    assert out["verdict"] == bb.V_UNKNOWN  # it names no host, so it could be a Body here
    assert "1 store carrier(s) unreadable" in out["gaps"][0]
    live = _collect(tmp_path, "box-a", [_row("alpha", "s1", bad), _row("alpha", "s2", _doc())])
    assert live["verdict"] == bb.V_BUSY  # positive evidence outranks the gap


def test_non_object_store_carrier_does_not_break_the_known_hosts_caveat(tmp_path):
    """The second site that reads a store doc: the hosts-the-store-knows caveat."""
    rows = [_row("alpha", "s1", [1, 2, 3]), _row("alpha", "s2", _doc(host="box-b", age_min=200))]
    out = _collect(tmp_path, "box-a", rows)
    assert out["verdict"] == bb.V_UNKNOWN
    assert any("box-b" in c for c in out["caveats"])


def test_main_turns_an_unexpected_exception_into_unknown_never_the_none_seen_code(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bb, "_agents_root", lambda: tmp_path)

    def boom(host, **kw):
        raise RuntimeError("simulated crash inside collect")

    monkeypatch.setattr(bb, "collect", boom)
    assert bb.main(["--host", "box-a"]) == bb.EXIT_CODES[bb.V_UNKNOWN] == 2
    cap = capsys.readouterr()
    assert "UNKNOWN" in cap.out  # the verdict is printed, so stdout and the exit code agree
    assert "RuntimeError" in cap.err and "simulated crash" in cap.err
    assert bb.main(["--host", "box-a", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["verdict"] == bb.V_UNKNOWN


def _run_wrapper_over_engine(tmp_path, engine_src):
    """The real wrapper text next to a stub engine, so a crash BEFORE main() can be simulated."""
    for name in ("box-busy.sh", "_python_launcher.sh"):
        (tmp_path / name).write_bytes((CORE_SCRIPTS / name).read_bytes())
    (tmp_path / "box_busy.py").write_bytes(engine_src.encode("utf-8"))
    env = {**os.environ, "STORAGE_BACKEND": "local"}
    return subprocess.run([BASH, str(tmp_path / "box-busy.sh")], capture_output=True, text=True, env=env)


@pytest.mark.parametrize("engine,expect_rc", [
    ("import sys\nprint('BOX x (other box): BUSY')\nsys.exit(0)\n", 0),
    ("import sys\nprint('BOX x (other box): NONE_SEEN')\nsys.exit(1)\n", 1),
    ("import sys\nprint('BOX x (other box): UNKNOWN')\nsys.exit(2)\n", 2),
], ids=["busy", "none-seen", "unknown"])
def test_wrapper_passes_a_printed_verdict_through_unchanged(tmp_path, engine, expect_rc):
    r = _run_wrapper_over_engine(tmp_path, engine)
    assert r.returncode == expect_rc, (r.stdout, r.stderr)
    assert "BOX x (other box)" in r.stdout


@pytest.mark.parametrize("engine", [
    "raise ImportError('simulated: a sibling module failed to import')\n",
    "import module_that_box_busy_tests_never_ship\n",
], ids=["import-error", "missing-module"])
def test_wrapper_reports_unknown_when_the_engine_dies_before_printing_a_verdict(tmp_path, engine):
    """An import-time crash exits 1 before main() can catch it; 1 must not reach the caller."""
    r = _run_wrapper_over_engine(tmp_path, engine)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "without printing a NONE_SEEN verdict" in r.stderr


# --- a gate asks about one tree, and asks locally () --------------------
# The consumers (an update gate, a restart gate, a quiesce gate, a seed plant, the store-write
# guard) ask about ONE checkout. They must not wait seconds on the store, must not depend on it
# being up, and the seed plant must be able to name a tree that is not this checkout. Each test
# pins one thing a consumer will rely on. There is NO environment variable for the root
# (guard-3925), so the seam under test is the flag, and the black-box tests at the end drive it
# through the real wrapper, which is the call shape a consumer uses.

def _counting_enum():
    """An enumerate_fn that records its calls: `calls == []` is only a claim if one call shows up."""
    calls = []

    def fn(root):
        calls.append(root)
        return _enum([])(root)

    return calls, fn


def test_local_only_never_reads_the_store_and_names_the_tree_it_read(tmp_path):
    calls, fn = _counting_enum()
    out = _collect(tmp_path, "box-z", enumerate_fn=fn, local_only=True)
    assert out["verdict"] == bb.V_NONE_SEEN
    assert calls == []
    assert out["local_only"] is True and out["agents_root"] == str(tmp_path)
    assert out["sources"]["store"] == {"read": False, "why": "not read: local-only scan requested"}
    assert out["gaps"] == []
    assert out["caveats"] and f"only {tmp_path} was scanned" in out["caveats"][0]
    assert f"under {tmp_path}" in bb.render_text(out)


def test_the_store_recorder_sees_a_read_when_local_only_is_off(tmp_path):
    """Positive control for the test above: the same recorder DOES fire on the default path."""
    calls, fn = _counting_enum()
    out = _collect(tmp_path, "box-z", enumerate_fn=fn)
    assert calls == [tmp_path]
    assert out["local_only"] is False and out["sources"]["store"]["read"] is True


@pytest.mark.parametrize("seen", ["carrier", "tick"])
def test_local_only_reads_busy_from_the_local_tree_alone(tmp_path, seen):
    calls, fn = _counting_enum()
    if seen == "carrier":
        _write_local_carrier(tmp_path, "alpha", "sid-w", _doc(host="box-z", role="worker"))
    else:
        _write_tick(tmp_path, "alpha", "sid-w", age_min=3)
    out = _collect(tmp_path, "box-z", enumerate_fn=fn, local_only=True)
    assert out["verdict"] == bb.V_BUSY
    assert calls == []


def test_local_only_cannot_answer_for_another_box_even_if_the_tree_holds_its_carrier(tmp_path):
    """The local tree answers for this box only: a mirrored carrier naming another host is not
    evidence about that host (rb-8759), so the answer is UNKNOWN and never a read of the mirror."""
    calls, fn = _counting_enum()
    _write_local_carrier(tmp_path, "alpha", "sid-w", _doc(host="box-a"))
    out = _collect(tmp_path, "box-a", enumerate_fn=fn, local_only=True)  # this_host stays box-z
    assert out["verdict"] == bb.V_UNKNOWN
    assert calls == []
    assert "cannot answer for another box" in out["gaps"][0]


def test_local_only_with_an_unreadable_local_carrier_is_unknown_not_none_seen(tmp_path):
    calls, fn = _counting_enum()
    d = tmp_path / "zeta" / "session"
    d.mkdir(parents=True)
    (d / "body-heartbeat-bad.json").write_text("{not json", encoding="utf-8")
    out = _collect(tmp_path, "box-z", enumerate_fn=fn, local_only=True)
    assert out["verdict"] == bb.V_UNKNOWN
    assert calls == []


@pytest.mark.parametrize("local_only", [True, False])
def test_an_agents_root_that_is_not_a_directory_is_unknown_never_none_seen(tmp_path, local_only):
    """A typo reads exactly like an empty tree: a glob over a missing directory raises nothing."""
    out = _collect(tmp_path / "no-such-tree", "box-z", enumerate_fn=_enum([]), local_only=local_only)
    assert out["verdict"] == bb.V_UNKNOWN
    assert "is not a directory" in out["gaps"][0]


def _stage_main(monkeypatch, default_root, hostname="box-z"):
    """main() with the store and the default root RECORDED, and the clock pinned to NOW."""
    reads, defaults = [], []

    def store(root):
        reads.append(root)
        return _enum([])(root)

    def default():
        defaults.append(True)
        return default_root

    monkeypatch.setattr(bb, "_agents_root", default)
    monkeypatch.setattr(bb.socket, "gethostname", lambda: hostname)
    monkeypatch.setattr(bb.ws, "enumerate_carriers", store)
    real = bb.collect
    monkeypatch.setattr(bb, "collect", lambda host, **kw: real(host, **{**kw, "now": NOW}))
    return reads, defaults


def test_main_local_only_flag_skips_the_store(tmp_path, monkeypatch, capsys):
    reads, _ = _stage_main(monkeypatch, tmp_path)
    assert bb.main(["--local-only", "--json"]) == 1
    assert reads == []
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == bb.V_NONE_SEEN and out["local_only"] is True


def test_main_without_the_flag_still_reads_the_store(tmp_path, monkeypatch, capsys):
    """Positive control for the test above, and the production shape (guard-3925): no flag."""
    reads, _ = _stage_main(monkeypatch, tmp_path)
    assert bb.main(["--json"]) == 1
    assert reads == [tmp_path]
    assert json.loads(capsys.readouterr().out)["local_only"] is False


def test_main_agents_root_flag_scans_that_tree_not_this_checkout_and_not_the_store(
        tmp_path, monkeypatch, capsys):
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    _write_local_carrier(here, "alpha", "sid-here", _doc(host="box-z"))  # BUSY here, on purpose
    _write_local_carrier(there, "beta", "sid-done", _doc(host="box-z", state="closed-graceful"))
    reads, defaults = _stage_main(monkeypatch, here)

    assert bb.main(["--agents-root", str(there), "--json"]) == 1  # the named tree holds a finished Body
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == bb.V_NONE_SEEN  # sid-here is live, but not in the tree asked about
    assert out["agents_root"] == str(there) and out["local_only"] is True
    assert reads == [] and defaults == []  # neither the store nor the default root was touched

    _write_local_carrier(there, "gamma", "sid-live", _doc(host="box-z"))  # positive control
    assert bb.main(["--agents-root", str(there), "--json"]) == 0
    assert [b["sid"] for b in json.loads(capsys.readouterr().out)["bodies"]] == ["sid-live"]


@pytest.mark.parametrize("bad", ["", "   "])
def test_main_rejects_an_empty_agents_root_with_the_unknown_exit_code(tmp_path, monkeypatch, capsys, bad):
    """'' is the current directory to Path() and 'absent' to a falsy test; both answer a question
    nobody asked. Exit 2 is this probe's UNKNOWN, so a gate that tests `-ne 1` refuses."""
    reads, defaults = _stage_main(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as exc:
        bb.main(["--agents-root", bad])
    assert exc.value.code == bb.EXIT_CODES[bb.V_UNKNOWN] == 2
    assert reads == [] and defaults == []
    assert "needs a directory" in capsys.readouterr().err


# --- the flag through the real wrapper: the call shape a consumer uses -------------

def _live_carrier_doc(sid):
    """A carrier this probe must read as a live Body on THIS machine, whatever the clock says."""
    ts = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    return {"sid": sid, "agent": "alpha", "host": socket.gethostname(), "ts": ts,
            "body_state": "active", "machine_id": "", "role": "worker"}


def _staged_tree(tmp_path, case):
    root = tmp_path / "tree"
    if case == "missing":
        return root
    root.mkdir()
    if case == "busy":
        _write_local_carrier(root, "alpha", "sid-seam-probe", _live_carrier_doc("sid-seam-probe"))
    elif case == "unreadable":
        d = root / "alpha" / "session"
        d.mkdir(parents=True)
        (d / "body-heartbeat-bad.json").write_text("{not json", encoding="utf-8")
    return root


@pytest.mark.parametrize("case,rc,verdict", [
    ("busy", 0, bb.V_BUSY),
    ("none", 1, bb.V_NONE_SEEN),
    ("unreadable", 2, bb.V_UNKNOWN),
    ("missing", 2, bb.V_UNKNOWN),
])
def test_wrapper_agents_root_gives_a_gate_all_three_answers_without_this_boxs_state(
        tmp_path, case, rc, verdict):
    """BUSY, UNKNOWN and 'proceed' (NONE_SEEN), each reached from a staged tree, so a consumer's
    test can stage the box instead of inheriting the live one. The BUSY row is the seam proof:
    only a probe that honours the flag can put `sid-seam-probe` in its answer (a probe that
    ignored it would scan the live checkout and never list that sid)."""
    root = _staged_tree(tmp_path, case)
    r = _run_wrapper("--agents-root", str(root), "--json")
    assert r.returncode == rc, (r.stdout, r.stderr)
    out = json.loads(r.stdout)
    assert out["verdict"] == verdict
    assert out["agents_root"] == str(root)
    assert out["local_only"] is True and out["sources"]["store"]["read"] is False
    if case == "busy":
        assert [b["sid"] for b in out["bodies"]] == ["sid-seam-probe"]


def test_wrapper_without_flags_scans_this_checkout_and_reads_the_store():
    """guard-3925, run at the DEFAULTS: no flag is the production shape, and it must still take
    the default root and the store path (a suite that always passes the flag never runs it)."""
    from _paths import agents_root

    r = _run_wrapper("--host", "box-that-no-carrier-names", "--json")
    assert r.returncode == 2, r.stderr
    out = json.loads(r.stdout)
    assert out["agents_root"] == str(agents_root())
    assert out["local_only"] is False
    assert "why" not in out["sources"]["store"]  # only a skipped or declined store read carries one


def test_wrapper_rejects_an_empty_agents_root_with_exit_two():
    r = _run_wrapper("--agents-root", "")
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "needs a directory" in r.stderr
