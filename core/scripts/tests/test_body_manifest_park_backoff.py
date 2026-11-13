"""Park-orbit backoff ( part 4): a parked worker Body must not wake
hourly into a full ~25-iteration liveness cycle forever. `park` advances
`park_count` + `park_next_poll_at` on every consecutive park; `park-due` tells
Phase -0 whether the FULL re-poll is due or a cheap re-arm suffices.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
PY = sys.executable
SID = "worker-sid-0001"
AGENT = "alpha"


def _load():
    spec = importlib.util.spec_from_file_location("body_manifest", SCRIPTS / "body-manifest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bm = _load()


def _project(tmp_path: Path) -> Path:
    adir = tmp_path / "agents" / AGENT
    (adir / "session").mkdir(parents=True)
    (adir / "session" / "running-session-id").write_text("reducer-sid-9\n", encoding="utf-8")
    (adir / "session" / "working-memory.yaml").write_bytes(b"slot: x\n")
    return tmp_path


def _parked(tmp_path: Path) -> Path:
    pr = _project(tmp_path)
    bm.write_manifest(SID, AGENT, project_root=pr, role="worker")
    assert bm.park_body(SID, AGENT, project_root=pr) == "parked"
    return pr


def test_backoff_schedule_doubles_and_caps(monkeypatch):
    monkeypatch.delenv("PARK_BACKOFF_BASE_SECONDS", raising=False)
    monkeypatch.delenv("PARK_BACKOFF_MAX_SECONDS", raising=False)
    assert bm.park_backoff_seconds(0) == 3600
    assert bm.park_backoff_seconds(1) == 3600
    assert bm.park_backoff_seconds(2) == 7200
    assert bm.park_backoff_seconds(3) == 14400
    assert bm.park_backoff_seconds(9) == 14400  # capped at 4h
    monkeypatch.setenv("PARK_BACKOFF_BASE_SECONDS", "10")
    monkeypatch.setenv("PARK_BACKOFF_MAX_SECONDS", "25")
    assert [bm.park_backoff_seconds(n) for n in (1, 2, 3, 4)] == [10, 20, 25, 25]


def test_first_park_starts_the_orbit_and_is_not_due(tmp_path):
    pr = _parked(tmp_path)
    d = bm.read_manifest(SID, AGENT, project_root=pr)
    assert d["body_state"] == "parked" and int(d["park_count"]) == 1
    due, remaining = bm.park_due(SID, AGENT, project_root=pr)
    assert due is False and 3500 < remaining <= 3600


def test_consecutive_parks_advance_the_orbit_and_keep_parked_at(tmp_path):
    pr = _parked(tmp_path)
    first = bm.read_manifest(SID, AGENT, project_root=pr)
    assert bm.park_body(SID, AGENT, project_root=pr) == "already-parked"
    assert bm.park_body(SID, AGENT, project_root=pr) == "already-parked"
    d = bm.read_manifest(SID, AGENT, project_root=pr)
    assert int(d["park_count"]) == 3
    assert d["parked_at"] == first["parked_at"], "the 60h cap still measures the WHOLE park"
    _, remaining = bm.park_due(SID, AGENT, project_root=pr)
    assert 14000 < remaining <= 14400


def test_resume_clears_the_orbit_so_a_re_park_restarts_at_base(tmp_path):
    pr = _parked(tmp_path)
    bm.park_body(SID, AGENT, project_root=pr)
    assert bm.resume_body(SID, AGENT, project_root=pr) == "resumed"
    d = bm.read_manifest(SID, AGENT, project_root=pr)
    assert "park_count" not in d and "park_next_poll_at" not in d and "parked_at" not in d
    assert bm.park_due(SID, AGENT, project_root=pr) == (True, 0)
    assert bm.park_body(SID, AGENT, project_root=pr) == "parked"
    assert int(bm.read_manifest(SID, AGENT, project_root=pr)["park_count"]) == 1


def test_park_due_fails_toward_polling(tmp_path):
    pr = _parked(tmp_path)
    path = bm._agent_paths(AGENT, SID, pr)[1] / "body-manifest.yaml"
    text = path.read_text(encoding="utf-8")
    broken = "\n".join(
        ("park_next_poll_at: 'not-a-timestamp'" if line.startswith("park_next_poll_at:") else line)
        for line in text.splitlines()) + "\n"
    path.write_text(broken, encoding="utf-8")
    assert bm.park_due(SID, AGENT, project_root=pr) == (True, 0)
    past = (dt.datetime.now() - dt.timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S")
    path.write_text(broken.replace("'not-a-timestamp'", f"'{past}'"), encoding="utf-8")
    assert bm.park_due(SID, AGENT, project_root=pr) == (True, 0)


def test_a_park_on_an_unready_meta_tier_is_due_once_the_tier_is_ready(tmp_path, monkeypatch):
    """: on 2026-10-29 a worker parked on selector rc 10 and, with the
    tier fixed minutes later, waited ~50 more minutes on the clock. The park
    records its cause, and park_due ends it on the cause."""
    ready = {"now": False}
    monkeypatch.setattr(bm, "_meta_tier_ready", lambda: ready["now"])
    pr = _parked(tmp_path)
    assert bm.read_manifest(SID, AGENT, project_root=pr)["park_cause"] == bm.META_NOT_READY_CAUSE
    due, remaining = bm.park_due(SID, AGENT, project_root=pr)
    assert due is False and 3500 < remaining <= 3600, "still unready: the clock decides"
    ready["now"] = True
    assert bm.park_due(SID, AGENT, project_root=pr) == (True, 0)
    assert bm.resume_body(SID, AGENT, project_root=pr) == "resumed"
    assert "park_cause" not in bm.read_manifest(SID, AGENT, project_root=pr)


def test_a_park_on_a_ready_tier_records_no_cause_and_keeps_its_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(bm, "_meta_tier_ready", lambda: True)
    pr = _parked(tmp_path)
    assert "park_cause" not in bm.read_manifest(SID, AGENT, project_root=pr)
    assert bm.park_due(SID, AGENT, project_root=pr)[0] is False


def test_a_re_park_after_the_tier_is_ready_drops_the_cause(tmp_path, monkeypatch):
    ready = {"now": False}
    monkeypatch.setattr(bm, "_meta_tier_ready", lambda: ready["now"])
    pr = _parked(tmp_path)
    ready["now"] = True
    assert bm.park_body(SID, AGENT, project_root=pr) == "already-parked"
    assert "park_cause" not in bm.read_manifest(SID, AGENT, project_root=pr)


def test_park_due_cli_contract(monkeypatch, capsys):
    """rc is the verdict; the LAST stdout line is the integer seconds remaining."""
    monkeypatch.setattr(bm, "park_due", lambda sid, agent: (False, 1234))
    assert bm.main(["park-due", "--sid", SID, "--agent", AGENT]) == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert out[0] == "not-due" and out[-1] == "1234"
    monkeypatch.setattr(bm, "park_due", lambda sid, agent: (True, 0))
    assert bm.main(["park-due", "--sid", SID, "--agent", AGENT]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out[0] == "due" and out[-1] == "0"


# --- the stall-park cause () ---------------------------------------
# The loop-exhaustion fence parks a Body that holds NO claim while supply exists. On the
# generic orbit (1h, 2h, 4h; built for an absent reducer or absent supply) 15 such parks
# measured 0.94 to 4.30 h on the board (median 2.50 h). A park that records the stall
# cause re-polls at the worker net's own wake cadence instead.

def _stall_parked(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(bm, "_meta_tier_ready", lambda: True)
    pr = _project(tmp_path)
    bm.write_manifest(SID, AGENT, project_root=pr, role="worker")
    assert bm.park_body(SID, AGENT, project_root=pr, cause=bm.STALL_CAUSE) == "parked"
    return pr


def test_stall_cause_starts_the_orbit_at_ten_minutes_and_doubles_to_the_cap(monkeypatch):
    for var in ("PARK_BACKOFF_BASE_SECONDS", "PARK_BACKOFF_MAX_SECONDS",
                "PARK_STALL_REPOLL_SECONDS"):
        monkeypatch.delenv(var, raising=False)
    assert [bm.park_backoff_seconds(n, bm.STALL_CAUSE) for n in (0, 1, 2, 3, 4, 5, 6, 9)] == [
        600, 600, 1200, 2400, 4800, 9600, 14400, 14400]
    # no cause, and every other cause, keep the base schedule
    for cause in (None, bm.REDUCER_GONE_CAUSE, bm.META_NOT_READY_CAUSE):
        assert [bm.park_backoff_seconds(n, cause) for n in (1, 2, 3, 9)] == [
            3600, 7200, 14400, 14400], cause
    monkeypatch.setenv("PARK_STALL_REPOLL_SECONDS", "30")
    assert bm.park_backoff_seconds(1, bm.STALL_CAUSE) == 30
    assert bm.park_backoff_seconds(1) == 3600, "the stall override moves only the stall schedule"
    monkeypatch.setenv("PARK_STALL_REPOLL_SECONDS", "junk")
    assert bm.park_backoff_seconds(1, bm.STALL_CAUSE) == bm.STALL_REPOLL_SECONDS


def test_a_stall_park_is_due_in_ten_minutes_where_a_plain_park_waits_an_hour(tmp_path, monkeypatch):
    pr = _stall_parked(tmp_path, monkeypatch)
    d = bm.read_manifest(SID, AGENT, project_root=pr)
    assert d["park_cause"] == bm.STALL_CAUSE and int(d["park_count"]) == 1
    due, remaining = bm.park_due(SID, AGENT, project_root=pr)
    assert due is False and 540 < remaining <= 600, remaining
    plain = _parked(tmp_path / "plain")
    assert 3500 < bm.park_due(SID, AGENT, project_root=plain)[1] <= 3600


def test_a_re_park_replaces_the_stall_cause_and_the_orbit_follows_the_cause(tmp_path, monkeypatch):
    """The park command on an ALREADY-parked manifest rewrites the cause (the 2026-11-07
    zc-12 Body ran `park --cause reducer-gone` on its fence park and the next park-due
    called it a reducer-gone park). Pinned here as the design: the stall ends when the
    Body re-polls and finds no reducer or no work, and the orbit is read from the cause
    stamped LAST, with park_count carrying across."""
    pr = _stall_parked(tmp_path, monkeypatch)

    def state():
        d = bm.read_manifest(SID, AGENT, project_root=pr)
        return d.get("park_cause"), int(d["park_count"]), bm.park_due(SID, AGENT, project_root=pr)[1]

    # the fence parking the same Body again keeps the cause and doubles the interval
    assert bm.park_body(SID, AGENT, project_root=pr, cause=bm.STALL_CAUSE) == "already-parked"
    cause, count, remaining = state()
    assert (cause, count) == (bm.STALL_CAUSE, 2) and 1100 < remaining <= 1200, remaining
    # Phase 0.5's park (the reducer is gone) replaces it, and the base orbit applies
    assert bm.park_body(SID, AGENT, project_root=pr, cause=bm.REDUCER_GONE_CAUSE) == "already-parked"
    cause, count, remaining = state()
    assert (cause, count) == (bm.REDUCER_GONE_CAUSE, 3) and 14000 < remaining <= 14400, remaining
    # Phase 1's park (no work) drops it
    assert bm.park_body(SID, AGENT, project_root=pr) == "already-parked"
    cause, count, remaining = state()
    assert (cause, count) == (None, 4) and 14000 < remaining <= 14400, remaining
    # and a resume clears it with the rest of the park's stamps
    assert bm.resume_body(SID, AGENT, project_root=pr) == "resumed"
    assert "park_cause" not in bm.read_manifest(SID, AGENT, project_root=pr)


def test_a_stall_park_never_reads_the_reducer_claim_on_a_not_due_wake(tmp_path, monkeypatch):
    """Only the reducer-gone cause reads the claim (): a stall-park sits beside a
    live reducer, where the same read would fire at once and loop."""
    pr = _stall_parked(tmp_path, monkeypatch)
    # RECORD the call, never raise from the stub: park_due swallows an exception from the
    # probe (the schedule must stand), so a raising stub passes against the broken code.
    calls = []
    monkeypatch.setattr(bm, "_probe_rejoin", lambda *a, **k: calls.append(a) or (False, None))
    due, remaining = bm.park_due(SID, AGENT, project_root=pr)
    assert due is False and 0 < remaining <= 600
    assert calls == [], "a stall-park must not probe the reducer claim"


def test_the_stall_repoll_is_the_worker_nets_own_wake_cadence():
    """The 600 s is not a free number: it is the cadence deadman-directive.sh arms for every
    live worker Body, so a stall-parked Body wakes no oftener than a live one."""
    src = (SCRIPTS / "deadman-directive.sh").read_text(encoding="utf-8")
    m = re.search(r"^DELAY=(\d+)", src, re.MULTILINE)
    assert m, "deadman-directive.sh no longer declares DELAY=<seconds>"
    assert int(m.group(1)) == bm.STALL_REPOLL_SECONDS


def test_the_park_cli_passes_the_stall_cause(monkeypatch):
    seen = {}

    def fake_park(sid, agent, project_root=None, supply_seen=False, cause=None):
        seen["cause"] = cause
        return "parked"
    monkeypatch.setattr(bm, "park_body", fake_park)
    assert bm.main(["park", "--sid", SID, "--agent", AGENT, "--cause", bm.STALL_CAUSE]) == 0
    assert seen["cause"] == bm.STALL_CAUSE
