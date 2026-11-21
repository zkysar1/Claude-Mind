"""Park rejoin (): a parked worker Body rejoins when its reducer's claim
turns live again, not at its next park-orbit wakeup (up to 4h later).

`rejoin-wait` runs in the background from a reducer-gone first park. It reads the
claim with the canonical `runner-claim.sh status`, judges each read with the
Phase 0.5 poll's own decide() on the poll's own state (read, never written), and
writes `park-rejoin.json` once a LIVE claim's heartbeat is later than the park.
`park-due` answers DUE on that signal. Controls: a user-stop park and a
still-stale claim stay parked, and a takeover onto another box keeps waiting.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = SCRIPTS.parent.parent
RARE_BRANCHES = "core/config/conventions/worker-loop-rare-branches.md"
sys.path.insert(0, str(SCRIPTS))

import worker_reducer_liveness as wrl  # noqa: E402

SID = "worker-sid-0001"
AGENT = "alpha"
FMT = "%Y-%m-%dT%H:%M:%S"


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


def _session(pr: Path) -> Path:
    return bm._agent_paths(AGENT, SID, pr)[1]


def _stamp(delta_s: float = 0) -> str:
    return (dt.datetime.now() + dt.timedelta(seconds=delta_s)).strftime(FMT)


def _set(pr: Path, **fields) -> None:
    """Rewrite manifest fields through the module's own renderer; None removes one."""
    data = bm.read_manifest(SID, AGENT, project_root=pr)
    for key, value in fields.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    (_session(pr) / "body-manifest.yaml").write_text(bm._render_manifest(data), encoding="utf-8")


def _signal(pr: Path, at: str) -> None:
    (_session(pr) / bm.REJOIN_SIGNAL_FILENAME).write_text(json.dumps({"at": at}) + "\n",
                                                          encoding="utf-8")


def _signal_exists(pr: Path) -> bool:
    return (_session(pr) / bm.REJOIN_SIGNAL_FILENAME).exists()


def _poll_state(pr: Path, **state) -> Path:
    path = wrl._state_path(bm._agent_paths(AGENT, SID, pr)[0], SID)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


# runner-claim.sh's LIVE and STALE lines in its own format (guard-920: the
# production shape; test_the_heartbeat_clause_is_what_the_emitter_prints joins
# the LIVE one to the emitter's source).
def _live(machine="cc-02", age=30, fp="1f4c0a9b2e6d8035"):
    return (f"[runner-claim] status: LIVE (backend=own-cloud) — '{AGENT}' is RUNNING on "
            f"'{machine}', heartbeat {age}s old (threshold 3900s), token-fp {fp}\n")


def _stale(machine="cc-02", age=5000):
    return (f"[runner-claim] status: STALE (backend=own-cloud) — '{AGENT}' claim on "
            f"'{machine}' is RUNNING but its heartbeat is {age}s old (~{age // 60}m), past "
            f"the 3900s threshold. A /start would reclaim this as a crashed runner; treat "
            f"it as NOT live.\n")


class _Done(Exception):
    """Raised by a test sleep to end a wait that has no designed exit yet."""


def _sleeper(limit, calls):
    def sleep(seconds):
        calls.append(seconds)
        if len(calls) > limit:
            raise _Done()
    return sleep


def _prober(*reads):
    """Replay claim reads in order; the last one repeats."""
    calls = []

    def probe():
        calls.append(len(calls))
        return reads[min(len(calls), len(reads)) - 1]
    probe.calls = calls
    return probe


# ── park-due reads the signal ────────────────────────────────────────────────

def test_a_signal_after_the_latest_park_makes_the_park_due(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    assert bm.park_due(SID, AGENT, project_root=pr)[0] is False, "control: the orbit alone is not due"
    _signal(pr, _stamp())
    assert bm.park_due(SID, AGENT, project_root=pr) == (True, 0)


def test_a_signal_older_than_the_latest_park_does_not(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    _signal(pr, _stamp(-900))
    due, remaining = bm.park_due(SID, AGENT, project_root=pr)
    assert due is False and remaining > 0


@pytest.mark.parametrize("body", ["", "not json", "[1, 2]", '{"at": "yesterday"}',
                                  '{"at": null}', "{}"])
def test_an_unreadable_signal_falls_back_to_the_schedule(tmp_path, body):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    (_session(pr) / bm.REJOIN_SIGNAL_FILENAME).write_text(body, encoding="utf-8")
    assert bm.park_due(SID, AGENT, project_root=pr)[0] is False


def test_a_re_park_retires_the_signal(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    _signal(pr, _stamp(-5))
    assert bm.park_due(SID, AGENT, project_root=pr) == (True, 0)
    assert bm.park_body(SID, AGENT, project_root=pr) == "already-parked"
    assert bm.park_due(SID, AGENT, project_root=pr)[0] is False


def test_a_manifest_without_last_parked_at_measures_from_parked_at(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, parked_at=_stamp(-600), last_parked_at=None)
    _signal(pr, _stamp())
    assert bm.park_due(SID, AGENT, project_root=pr) == (True, 0)
    _signal(pr, _stamp(-900))
    assert bm.park_due(SID, AGENT, project_root=pr)[0] is False


# ── rejoin_verdict: one claim read ───────────────────────────────────────────

def _verdict(output, rc=0, state=None, park_offset=-600):
    return bm.rejoin_verdict(rc, output, state if state is not None else {},
                             _stamp(park_offset))


def test_verdict_fires_on_a_live_claim_renewed_after_the_park():
    fire, reason, machine = _verdict(_live(age=30), state={"expected_machine": "cc-02"})
    assert fire is True and machine == "cc-02", reason


def test_verdict_waits_on_a_live_claim_whose_heartbeat_predates_the_park():
    fire, reason, _ = _verdict(_live(age=900))
    assert fire is False and "not later than the park" in reason


def test_verdict_waits_on_a_stale_claim():
    assert _verdict(_stale(), rc=4)[0] is False


def test_verdict_waits_on_rc0_without_a_live_line():
    assert _verdict("", rc=0)[0] is False
    assert _verdict("[runner-claim] status: something new\n", rc=0)[0] is False


def test_verdict_waits_on_a_takeover_onto_another_box():
    fire, reason, machine = _verdict(_live(machine="cc-07"), state={"expected_machine": "cc-02"})
    assert fire is False and machine == "cc-07" and "takeover" in reason


def test_verdict_fires_on_a_same_box_restart_seen_while_parked():
    # : a re-minted token seen while parked is CONTINUE, not a wind-down.
    state = {"expected_machine": "cc-02", "expected_token_fp": "aaaaaaaaaaaaaaaa"}
    fire, reason, _ = _verdict(_live(fp="bbbbbbbbbbbbbbbb"), state=state)
    assert fire is True, reason


def test_verdict_waits_when_the_heartbeat_age_is_unreadable():
    fire, reason, _ = _verdict(_live().replace("heartbeat 30s old", "heartbeat recently"))
    assert fire is False and "unreadable" in reason


def test_verdict_reads_the_age_off_the_live_line_only():
    line = (_live().replace("heartbeat 30s old", "heartbeat recently")
            + "[warn] peer heartbeat 5s old\n")
    assert _verdict(line)[0] is False


def test_verdict_fires_when_the_reducer_clock_runs_ahead():
    assert _verdict(_live(age=-3))[0] is True


def test_verdict_survives_a_malformed_poll_state():
    assert bm.rejoin_verdict(0, _live(), [1, 2], _stamp(-600))[0] is True
    assert _verdict(_live(), state={"consecutive_errors": "x"})[0] is True


def test_verdict_waits_on_an_unreadable_park_stamp():
    fire, reason, _ = bm.rejoin_verdict(0, _live(), {}, "not-a-stamp")
    assert fire is False and "park stamp unreadable" in reason


# ── rejoin_wait: the loop ────────────────────────────────────────────────────

def test_the_waiter_signals_a_returned_reducer_and_park_due_answers_due(tmp_path):
    """POSITIVE CONTROL: stale, stale, then LIVE with a beat after the park."""
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    _poll_state(pr, consecutive_errors=0, expected_machine="cc-02",
                expected_token_fp="1f4c0a9b2e6d8035")
    assert bm.park_due(SID, AGENT, project_root=pr)[0] is False
    probe = _prober((4, _stale()), (4, _stale()), (0, _live(age=20)))
    sleeps = []
    action, detail = bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe,
                                    sleep=_sleeper(10, sleeps))
    assert action == "rejoin", detail
    assert len(probe.calls) == 3 and sleeps == [bm.REJOIN_POLL_SECONDS] * 3
    signal = json.loads((_session(pr) / bm.REJOIN_SIGNAL_FILENAME).read_text(encoding="utf-8"))
    assert set(signal) == {"at", "parked_at", "machine", "reason"}
    assert signal["machine"] == "cc-02"
    assert signal["parked_at"] == bm.read_manifest(SID, AGENT, project_root=pr)["parked_at"]
    assert bm.park_due(SID, AGENT, project_root=pr) == (True, 0)


def test_a_still_stale_claim_stays_parked(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    probe = _prober((4, _stale()))
    with pytest.raises(_Done):
        bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe, sleep=_sleeper(5, []))
    assert len(probe.calls) == 5
    assert not _signal_exists(pr)
    assert bm.park_due(SID, AGENT, project_root=pr)[0] is False


def test_a_user_stop_park_stays_parked_with_the_claim_live(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    (_session(pr) / "stop-requested").write_text("", encoding="utf-8")
    probe = _prober((0, _live(age=5)))
    action, _ = bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe,
                               sleep=_sleeper(10, []))
    assert action == "stop" and probe.calls == []
    assert not _signal_exists(pr)
    assert bm.park_due(SID, AGENT, project_root=pr)[0] is False


def test_a_stop_armed_mid_wait_ends_it_with_no_signal(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    calls = []

    def sleep(_seconds):
        calls.append(_seconds)
        if len(calls) == 3:
            (_session(pr) / "stop-requested").write_text("", encoding="utf-8")
    probe = _prober((4, _stale()), (4, _stale()), (0, _live(age=5)))
    action, _ = bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe, sleep=sleep)
    assert action == "stop" and len(probe.calls) == 2
    assert not _signal_exists(pr)


def test_a_takeover_onto_another_box_keeps_waiting(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    _poll_state(pr, consecutive_errors=0, expected_machine="cc-02")
    probe = _prober((0, _live(machine="cc-07", age=5)))
    with pytest.raises(_Done):
        bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe, sleep=_sleeper(3, []))
    assert len(probe.calls) == 3 and not _signal_exists(pr)


def test_a_body_not_parked_at_launch_exits_without_waiting(tmp_path):
    pr = _project(tmp_path)
    bm.write_manifest(SID, AGENT, project_root=pr, role="worker")
    sleeps = []
    probe = _prober((0, _live()))
    action, _ = bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe,
                               sleep=_sleeper(5, sleeps))
    assert action == "gone" and sleeps == [] and probe.calls == []


def _acting_sleeper(act, limit=5):
    """A sleep that changes the world, bounded so a regression fails, not hangs."""
    calls = []

    def sleep(_seconds):
        calls.append(_seconds)
        if len(calls) > limit:
            raise _Done()
        act()
    return sleep


def test_a_resume_mid_wait_ends_it(tmp_path):
    pr = _parked(tmp_path)
    probe = _prober((4, _stale()))
    action, detail = bm.rejoin_wait(
        SID, AGENT, project_root=pr, probe=probe,
        sleep=_acting_sleeper(lambda: bm.resume_body(SID, AGENT, project_root=pr)))
    assert action == "gone" and "no longer parked" in detail and probe.calls == []


def test_a_new_park_mid_wait_ends_it(tmp_path):
    pr = _parked(tmp_path)
    probe = _prober((4, _stale()))
    action, detail = bm.rejoin_wait(
        SID, AGENT, project_root=pr, probe=probe,
        sleep=_acting_sleeper(lambda: _set(pr, parked_at=_stamp(5))))
    assert action == "gone" and "new park" in detail and probe.calls == []


def test_the_park_cap_ends_it(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, parked_at=_stamp(-61 * 3600))
    probe = _prober((0, _live(age=5)))
    action, _ = bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe,
                               sleep=_sleeper(5, []))
    assert action == "expired" and probe.calls == [] and not _signal_exists(pr)


def test_the_waiter_never_writes_the_poll_state(tmp_path):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    state = _poll_state(pr, consecutive_errors=2, expected_machine="cc-02",
                        expected_token_fp="aaaaaaaaaaaaaaaa")
    before = state.read_bytes()
    probe = _prober((1, "daemon unreachable"), (0, _live(age=5, fp="bbbbbbbbbbbbbbbb")))
    action, detail = bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe,
                                    sleep=_sleeper(5, []))
    assert action == "rejoin", detail
    assert state.read_bytes() == before
    state.unlink()
    _set(pr, last_parked_at=_stamp(-600))
    (_session(pr) / bm.REJOIN_SIGNAL_FILENAME).unlink()
    action, _ = bm.rejoin_wait(SID, AGENT, project_root=pr, probe=_prober((0, _live(age=5))),
                               sleep=_sleeper(5, []))
    assert action == "rejoin" and not state.exists()


# ── the canonical probe ──────────────────────────────────────────────────────

def test_the_waiter_reads_the_claim_with_the_poll_argv(tmp_path, monkeypatch):
    """guard-920: the waiter's read must be the call the Phase 0.5 poll makes."""
    pr = _parked(tmp_path)
    seen = []

    def fake_run(argv, **kwargs):
        seen.append((list(argv), kwargs.get("timeout")))
        return subprocess.CompletedProcess(argv, 0, _live(), "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    rc, output = bm._claim_status(AGENT)
    wrl.poll(AGENT, bm._agent_paths(AGENT, SID, pr)[0], SID, SCRIPTS)
    (waiter_argv, timeout), (poll_argv, _) = seen
    assert waiter_argv == poll_argv
    assert waiter_argv[-4:] == [(SCRIPTS / "runner-claim.sh").as_posix(), "status", "--agent", AGENT]
    assert rc == 0 and output == _live() and timeout == bm.REJOIN_PROBE_TIMEOUT_SECONDS


def test_a_hung_claim_read_is_not_live(monkeypatch):
    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
    monkeypatch.setattr(subprocess, "run", fake_run)
    rc, output = bm._claim_status(AGENT)
    assert rc is None and "claim read failed" in output
    assert bm.rejoin_verdict(rc, output, {}, _stamp(-600))[0] is False


def test_the_heartbeat_clause_is_what_the_emitter_prints():
    """The waiter keys on runner-claim.sh's LIVE line; pin the emitter's source."""
    text = (SCRIPTS / "runner-claim.sh").read_text(encoding="utf-8")
    i = text.find("status: LIVE")
    assert i >= 0, "runner-claim.sh no longer has a 'status: LIVE' branch"
    live_stmt = text[i:text.find("sys.exit(", i)]
    assert wrl.LIVE_MARKER in live_stmt
    assert "heartbeat {age}s old" in live_stmt, (
        "runner-claim.sh's LIVE line no longer prints 'heartbeat {age}s old', so the "
        "rejoin waiter can never see a returned reducer. Re-derive _HEARTBEAT_AGE_RE "
        f"against the new format.\nLIVE statement now reads:\n{live_stmt[:240]}")
    assert bm._parse_heartbeat_age(_live(age=42)) == 42


# ── CLI and launch site ──────────────────────────────────────────────────────

def test_rejoin_wait_cli_contract(monkeypatch, capsys):
    """rc 0 = signal written; 1 = stood down. Facts only, never a skill request (rb-12040)."""
    monkeypatch.setattr(bm, "rejoin_wait", lambda sid, agent: ("rejoin", "claim LIVE on 'cc-02'"))
    assert bm.main(["rejoin-wait", "--sid", SID, "--agent", AGENT]) == 0
    out = capsys.readouterr().out
    last = out.strip().splitlines()[-1]
    assert last.startswith("rejoin: ") and "park-due now answers due" in last
    assert "/worker-loop" not in out
    for action in ("stop", "gone", "expired"):
        monkeypatch.setattr(bm, "rejoin_wait", lambda sid, agent, a=action: (a, "why"))
        assert bm.main(["rejoin-wait", "--sid", SID, "--agent", AGENT]) == 1
        assert capsys.readouterr().out.strip().splitlines()[-1] == f"{action}: why"


def test_the_waiter_launches_from_the_reducer_gone_park_only():
    """The manifest records no park reason, so the launch site is the discriminator:
    a supply-gap park sits beside a live reducer, and a stopped Body stays stopped."""
    skill = (ROOT / ".claude/skills/worker-loop/SKILL.md").read_text(encoding="utf-8")
    # THE PARK SEQUENCE moved to the rare-branches convention (): the launch sits in that
    # section, and the skill's preamble reaches the section, on the script's PARK directive (the
    # Phase 0.5 poll's rc 1), by a Read step before Phase 1's SELECT.
    rare = (ROOT / RARE_BRANCHES).read_text(encoding="utf-8")
    assert "rejoin-wait" not in skill and rare.count("rejoin-wait") == 1
    at = rare.find("rejoin-wait")
    assert -1 < rare.find("## THE PARK SEQUENCE") < at < rare.find("## Park awaiting supply")
    branch = skill.find("IF PARK: ")
    step = skill.find("Read: " + RARE_BRANCHES, branch)
    assert -1 < skill.find("# THE PREAMBLE") < branch < step < skill.find("# Phase 1 — SELECT")
    assert "THE PARK SEQUENCE" in skill[step:skill.find("\n", step)]
    for path in (".claude/skills/stop/SKILL.md", "core/scripts/loop-exhaustion-fence.sh"):
        assert "rejoin-wait" not in (ROOT / path).read_text(encoding="utf-8")


# ── : the park cause, the wake-time claim read, the waiter beat ─────
#
# 2026-11-03: the waiter is ONE background command, so under Claude Code it dies at
# the Bash timeout (30 min by default, 2 h at most) while a park runs up to 60 h, and
# a Body learned its reducer had been back for 2h35m only when the waiter was
# restarted by hand. park_due now reads the claim itself on a not-due wake, but ONLY
# for a park that recorded REDUCER_GONE_CAUSE: a supply-gap park sits beside a live
# reducer, where the same read would fire at once and loop (re-poll, no goal, re-park).

@pytest.fixture
def meta_ready(monkeypatch):
    """The park cause also tracks an unready meta tier; pin it ready so the tests
    assert the reducer-gone cause alone, whatever box they run on."""
    monkeypatch.setattr(bm, "_meta_tier_ready", lambda: True)


def _parked_gone(tmp_path: Path, **fields) -> Path:
    """Phase 0.5's park (cause reducer-gone) whose latest park is 10 minutes old."""
    pr = _project(tmp_path)
    bm.write_manifest(SID, AGENT, project_root=pr, role="worker")
    assert bm.park_body(SID, AGENT, project_root=pr, cause=bm.REDUCER_GONE_CAUSE) == "parked"
    _set(pr, last_parked_at=_stamp(-600), **fields)
    return pr


def _manifest(pr: Path) -> dict:
    return bm.read_manifest(SID, AGENT, project_root=pr)


def test_only_a_reducer_gone_park_records_its_cause(tmp_path, meta_ready):
    pr = _parked_gone(tmp_path)
    assert _manifest(pr)["park_cause"] == bm.REDUCER_GONE_CAUSE
    # Phase 0.5 re-parking while the reducer is still gone keeps it ...
    assert bm.park_body(SID, AGENT, project_root=pr, cause=bm.REDUCER_GONE_CAUSE) == "already-parked"
    assert _manifest(pr)["park_cause"] == bm.REDUCER_GONE_CAUSE
    # ... and Phase 1's re-park (no cause) drops it: the Body saw its reducer, so
    # from here the park is a supply gap and must never read the claim.
    assert bm.park_body(SID, AGENT, project_root=pr) == "already-parked"
    assert "park_cause" not in _manifest(pr)
    # a park that never passed the cause never carries one
    other = _parked(tmp_path / "other")
    assert "park_cause" not in _manifest(other)
    # and a resume clears it with the rest of the park's stamps
    assert bm.park_body(SID, AGENT, project_root=pr, cause=bm.REDUCER_GONE_CAUSE) == "already-parked"
    assert bm.resume_body(SID, AGENT, project_root=pr) == "resumed"
    assert "park_cause" not in _manifest(pr)


def test_an_unknown_park_cause_is_refused(tmp_path):
    pr = _project(tmp_path)
    bm.write_manifest(SID, AGENT, project_root=pr, role="worker")
    with pytest.raises(ValueError, match="unknown park cause"):
        bm.park_body(SID, AGENT, project_root=pr, cause="because")
    assert _manifest(pr)["body_state"] == "active"


def test_a_wake_reads_the_claim_and_a_returned_reducer_makes_the_park_due(tmp_path):
    """POSITIVE CONTROL (): the clock says not yet, no waiter ever ran, the claim is live."""
    pr = _parked_gone(tmp_path)
    probe = _prober((0, _live(age=20)))
    assert bm.park_due(SID, AGENT, project_root=pr, probe=probe) == (True, 0)
    assert probe.calls == [0]
    signal = json.loads((_session(pr) / bm.REJOIN_SIGNAL_FILENAME).read_text(encoding="utf-8"))
    assert signal["parked_at"] == _manifest(pr)["parked_at"]
    # the signal is the record: a later check stays due even if the next read is stale
    assert bm.park_due(SID, AGENT, project_root=pr, probe=_prober((4, _stale()))) == (True, 0)


def test_a_park_without_the_cause_never_reads_the_claim(tmp_path):
    """NEGATIVE CONTROL: a supply-gap park beside a LIVE reducer would otherwise fire
    on every wake and loop through re-poll, no goal, re-park."""
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    probe = _prober((0, _live(age=5)))
    due, remaining = bm.park_due(SID, AGENT, project_root=pr, probe=probe)
    assert due is False and remaining > 0
    assert probe.calls == [] and not _signal_exists(pr)


def test_a_stale_claim_leaves_the_orbit_standing(tmp_path):
    pr = _parked_gone(tmp_path)
    probe = _prober((4, _stale()))
    due, remaining = bm.park_due(SID, AGENT, project_root=pr, probe=probe)
    assert due is False and remaining > 0
    assert len(probe.calls) == 1 and not _signal_exists(pr)


def test_an_armed_stop_is_never_read_past(tmp_path):
    pr = _parked_gone(tmp_path)
    (_session(pr) / "stop-requested").write_text("", encoding="utf-8")
    probe = _prober((0, _live(age=5)))
    assert bm.park_due(SID, AGENT, project_root=pr, probe=probe)[0] is False
    assert probe.calls == [] and not _signal_exists(pr)


def test_a_takeover_onto_another_box_does_not_wake_the_park(tmp_path):
    pr = _parked_gone(tmp_path)
    _poll_state(pr, consecutive_errors=0, expected_machine="cc-02")
    probe = _prober((0, _live(machine="cc-07", age=5)))
    assert bm.park_due(SID, AGENT, project_root=pr, probe=probe)[0] is False
    assert len(probe.calls) == 1 and not _signal_exists(pr)


def test_a_live_claim_whose_last_beat_predates_the_park_does_not_wake_it(tmp_path):
    pr = _parked_gone(tmp_path)
    probe = _prober((0, _live(age=900)))      # last beat 15 min ago, park 10 min ago
    assert bm.park_due(SID, AGENT, project_root=pr, probe=probe)[0] is False
    assert not _signal_exists(pr)


def test_a_park_already_due_by_the_clock_does_not_read_the_claim(tmp_path):
    pr = _parked_gone(tmp_path, park_next_poll_at=_stamp(-5))
    probe = _prober((0, _live()))
    assert bm.park_due(SID, AGENT, project_root=pr, probe=probe) == (True, 0)
    assert probe.calls == []


def test_a_claim_read_that_raises_leaves_the_orbit_standing(tmp_path, capsys):
    pr = _parked_gone(tmp_path)

    def probe():
        raise OSError("daemon unreachable")
    due, remaining = bm.park_due(SID, AGENT, project_root=pr, probe=probe)
    assert due is False and remaining > 0
    assert "wake-time claim read failed" in capsys.readouterr().err


# ── the waiter's beat ────────────────────────────────────────────────────────

def test_the_waiter_beats_before_every_sleep_and_removes_the_beat_when_it_dies(tmp_path):
    pr = _parked(tmp_path)
    beat = _session(pr) / bm.REJOIN_BEAT_FILENAME
    parked_at = _manifest(pr)["parked_at"]
    seen = []

    def sleep(_seconds):
        seen.append(beat.read_text(encoding="utf-8").strip())
        if len(seen) == 3:
            raise _Done()
    with pytest.raises(_Done):
        bm.rejoin_wait(SID, AGENT, project_root=pr, probe=_prober((4, _stale())), sleep=sleep)
    assert seen == [parked_at] * 3, "a beat must exist, naming this park, before every sleep"
    assert not beat.exists()


@pytest.mark.parametrize("how", ["rejoin", "stop", "gone", "expired"])
def test_every_exit_removes_the_beat(tmp_path, how):
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    beat = _session(pr) / bm.REJOIN_BEAT_FILENAME
    if how == "expired":
        _set(pr, parked_at=_stamp(-61 * 3600))
    acts = {"rejoin": lambda: None, "expired": lambda: None,
            "stop": lambda: (_session(pr) / "stop-requested").write_text("", encoding="utf-8"),
            "gone": lambda: bm.resume_body(SID, AGENT, project_root=pr)}
    probe = _prober((0, _live(age=5)) if how == "rejoin" else (4, _stale()))
    action, _ = bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe,
                               sleep=_acting_sleeper(acts[how]))
    assert action == how
    assert not beat.exists()


def test_a_waiter_that_cannot_beat_still_waits_and_signals(tmp_path, monkeypatch):
    """The beat is bookkeeping: a full disk must not turn a working waiter into a crash."""
    pr = _parked(tmp_path)
    _set(pr, last_parked_at=_stamp(-600))
    real = bm._write_atomic

    def flaky(path, text):
        if Path(path).name == bm.REJOIN_BEAT_FILENAME:
            raise OSError("no space left on device")
        return real(path, text)
    monkeypatch.setattr(bm, "_write_atomic", flaky)
    probe = _prober((4, _stale()), (0, _live(age=5)))
    action, _ = bm.rejoin_wait(SID, AGENT, project_root=pr, probe=probe, sleep=_sleeper(10, []))
    assert action == "rejoin" and _signal_exists(pr)
    assert len(probe.calls) == 2, "the waiter kept polling after the failed beat"


def test_a_beating_waiter_is_never_judged_dead_between_two_beats():
    """One loop of the waiter is a sleep plus a claim read that may run to its timeout.
    A staleness bound at or under that would show a live waiter as dead and start
    another at every hourly wake."""
    assert bm.REJOIN_BEAT_STALE_SECONDS > bm.REJOIN_POLL_SECONDS + bm.REJOIN_PROBE_TIMEOUT_SECONDS


def test_a_beat_vouches_only_for_its_own_park_and_only_while_fresh(tmp_path):
    pr = _parked(tmp_path)
    session, data = _session(pr), _manifest(pr)
    beat = session / bm.REJOIN_BEAT_FILENAME
    assert bm.rejoin_waiter_alive(session, data) is False, "no beat"
    beat.write_text(data["parked_at"] + "\n", encoding="utf-8")
    now = time.time()
    assert bm.rejoin_waiter_alive(session, data) is True
    assert bm.rejoin_waiter_alive(session, data, now=now + bm.REJOIN_BEAT_STALE_SECONDS - 5) is True
    assert bm.rejoin_waiter_alive(session, data, now=now + bm.REJOIN_BEAT_STALE_SECONDS + 60) is False, (
        "a waiter the harness killed removes nothing; its beat must age out")
    beat.write_text("2026-01-01T00:00:00\n", encoding="utf-8")
    assert bm.rejoin_waiter_alive(session, data) is False, "an earlier park's beat"


# ── the line park-due prints, and the CLI wiring ─────────────────────────────

def _run_park_due(pr, monkeypatch, capsys, claim):
    monkeypatch.setattr(bm, "_project_root", lambda: pr)
    monkeypatch.setattr(bm, "_claim_status", lambda agent: claim)
    # : a DUE answer asks the goal store whether this Body holds a goal. These tests
    # are about the line park-due prints, so the store holds nothing and none is read.
    monkeypatch.setattr(bm, "_held_goal_ids", lambda sid: [])
    rc = bm.main(["park-due", "--sid", SID, "--agent", AGENT])
    return rc, capsys.readouterr().out.strip().splitlines()


def test_park_due_names_the_command_when_a_reducer_gone_park_has_no_waiter(tmp_path, monkeypatch, capsys):
    pr = _parked_gone(tmp_path)
    rc, lines = _run_park_due(pr, monkeypatch, capsys, (4, _stale()))
    assert rc == 1 and lines[0] == "not-due" and lines[-1].isdigit(), lines
    waiter = [ln for ln in lines if ln.startswith(bm.WAITER_LINE_PREFIX)]
    assert len(waiter) == 1, lines
    assert 'rejoin-wait --sid "$MIND_SID" --agent "$MIND_AGENT"' in waiter[0]
    assert f"timeout {bm.REJOIN_WAITER_TIMEOUT_MS}" in waiter[0]
    assert "run_in_background" in waiter[0], "a foreground start would hold the turn for the whole park"
    assert "/worker-loop" not in "\n".join(lines), "facts and a command, never a skill request (rb-12040)"


def test_park_due_prints_no_line_for_a_live_waiter_a_supply_gap_park_a_stop_or_a_due_park(
        tmp_path, monkeypatch, capsys):
    stale = (4, _stale())
    # a waiter that is beating
    pr = _parked_gone(tmp_path / "beating")
    (_session(pr) / bm.REJOIN_BEAT_FILENAME).write_text(_manifest(pr)["parked_at"] + "\n", encoding="utf-8")
    rc, lines = _run_park_due(pr, monkeypatch, capsys, stale)
    assert rc == 1 and not [ln for ln in lines if ln.startswith(bm.WAITER_LINE_PREFIX)], lines
    # a supply-gap park: no cause, so a waiter would fire at once and loop
    pr = _parked(tmp_path / "supply")
    rc, lines = _run_park_due(pr, monkeypatch, capsys, stale)
    assert rc == 1 and lines == ["not-due", lines[-1]] and lines[-1].isdigit(), lines
    # an armed stop
    pr = _parked_gone(tmp_path / "stopped")
    (_session(pr) / "stop-requested").write_text("", encoding="utf-8")
    rc, lines = _run_park_due(pr, monkeypatch, capsys, stale)
    assert rc == 1 and len(lines) == 2, lines
    # a park the wake-time read just made due: the Body is about to resume
    pr = _parked_gone(tmp_path / "returned")
    rc, lines = _run_park_due(pr, monkeypatch, capsys, (0, _live(age=5)))
    assert rc == 0 and lines == ["due", "0"], lines


def test_a_failing_waiter_line_never_changes_the_verdict(tmp_path, monkeypatch, capsys):
    pr = _parked_gone(tmp_path)
    monkeypatch.setattr(bm, "rejoin_waiter_line", lambda sid, agent: 1 / 0)
    rc, lines = _run_park_due(pr, monkeypatch, capsys, (4, _stale()))
    assert rc == 1 and lines[0] == "not-due" and lines[-1].isdigit(), lines


def test_the_park_cli_passes_the_cause_and_refuses_it_on_a_supply_gap_park(monkeypatch, capsys):
    seen = {}

    def fake_park(sid, agent, project_root=None, supply_seen=False, cause=None):
        seen.update(sid=sid, agent=agent, supply_seen=supply_seen, cause=cause)
        return "parked"
    monkeypatch.setattr(bm, "park_body", fake_park)
    assert bm.main(["park", "--sid", SID, "--agent", AGENT, "--cause", "reducer-gone"]) == 0
    assert seen["cause"] == bm.REDUCER_GONE_CAUSE
    assert bm.main(["park", "--sid", SID, "--agent", AGENT]) == 0 and seen["cause"] is None
    capsys.readouterr()
    assert bm.main(["park", "--sid", SID, "--agent", AGENT, "--supply-gap",
                    "--cause", "reducer-gone"]) == 2
    assert "never a --supply-gap one" in capsys.readouterr().err
    with pytest.raises(SystemExit):        # argparse refuses a cause nobody defined
        bm.main(["park", "--sid", SID, "--agent", AGENT, "--cause", "because"])


# ── the join between the script and the skill that acts on it ────────────────

def test_the_skill_passes_the_cause_arms_the_waiter_for_the_harness_and_acts_on_the_line():
    skill = (ROOT / ".claude/skills/worker-loop/SKILL.md").read_text(encoding="utf-8")
    # The park call and the waiter launch moved with THE PARK SEQUENCE to the rare-branches
    # convention (). Count across BOTH files, so a copy left behind in either one fails.
    rare = (ROOT / RARE_BRANCHES).read_text(encoding="utf-8")
    both = skill + "\n" + rare
    park_calls = [ln for ln in both.splitlines() if "body-manifest.py park " in ln]
    assert len(park_calls) == 1 and f"--cause {bm.REDUCER_GONE_CAUSE}" in park_calls[0], park_calls
    assert both.count(f"--cause {bm.REDUCER_GONE_CAUSE}") == 1, "only Phase 0.5's park passes the cause"
    launch_at = rare.find("rejoin-wait")
    assert launch_at > 0 and f"timeout {bm.REJOIN_WAITER_TIMEOUT_MS}" in rare[max(0, launch_at - 500):launch_at], (
        "the launch line must pass the Bash maximum, or Claude Code kills the waiter at 30 minutes")
    # Phase -0's park-due branch runs in worker-cycle-preamble.sh, the skill's one preamble step,
    # and, as its MANUAL fallback, in the convention's "The preamble by hand" section: BOTH act on it.
    script = (SCRIPTS / "worker-cycle-preamble.sh").read_text(encoding="utf-8")
    by_hand = rare[rare.index("## The preamble by hand"):rare.index("## Merge escalation")]
    for where, text, anchor in (("worker-cycle-preamble.sh", script, "    parked)"),
                                ("the by-hand preamble", by_hand, "body-manifest.py park-due")):
        branch_at = text.index(anchor)
        branch = text[branch_at:branch_at + 1500]
        assert bm.WAITER_LINE_PREFIX.strip() in branch and str(bm.REJOIN_WAITER_TIMEOUT_MS) in branch, (
            f"Phase -0's not-due branch in {where} must act on the line park-due prints")
    # the launch line and the line park-due prints carry the same command; the CLI
    # test above asserts this same substring on the printed side
    assert 'rejoin-wait --sid "$MIND_SID" --agent "$MIND_AGENT"' in rare


# ── a parked Body that holds a goal returns to active once its reducer is back () ──
#
# The resume lives at the claim (guard-4184), and a Body that already holds a goal claims
# nothing: it parked mid-unit, park-due opened the park gate, the gate let its work through, and
# whether it ever ran select-walk's held branch (the resume) was left to the model. Measured
# 2026-11-10: a Body stayed parked about 4 h past its reducer's return. park-due now runs the
# resume itself for a reducer-gone park that holds a goal, after the Body's own Phase 0.5 poll
# has said the reducer is LIVE. Every stub below answers by what it was asked (guard-2220).

def _live_verdict(**over):
    """What the Phase 0.5 poll answers on a genuine LIVE read (worker_reducer_liveness.decide)."""
    verdict = {"verdict": wrl.VERDICT_CONTINUE, "rc": 0, "consecutive_errors": 0,
               "reason": "reducer LIVE on cc-04", "expected_machine": "cc-04",
               "expected_token_fp": "1f4c0a9b2e6d8035"}
    verdict.update(over)
    return verdict


def _seams(monkeypatch, pr, held=("g-1-1",), verdict=None):
    """Stub the goal store, the Phase 0.5 poll and the resume pair; count what each was asked."""
    calls = {"held": 0, "poll": 0, "resume": 0}

    def held_ids(sid):
        calls["held"] += 1
        return None if held is None else list(held)

    def poll(agent, sid, project_root=None):
        calls["poll"] += 1
        return _live_verdict() if verdict is None else verdict

    def pair(agent, sid):
        calls["resume"] += 1
        return bm.resume_body(sid, agent, project_root=pr)
    monkeypatch.setattr(bm, "_held_goal_ids", held_ids)
    monkeypatch.setattr(bm, "_reducer_poll", poll)
    monkeypatch.setattr(bm, "_resume_pair", pair)
    return calls


def _run_held(pr, monkeypatch, capsys, claim=(4, _stale())):
    monkeypatch.setattr(bm, "_project_root", lambda: pr)
    monkeypatch.setattr(bm, "_claim_status", lambda agent: claim)
    rc = bm.main(["park-due", "--sid", SID, "--agent", AGENT])
    out = capsys.readouterr()
    return rc, out.out.strip().splitlines(), out.err


def test_a_parked_body_that_holds_a_goal_returns_to_active_when_its_reducer_is_back(
        tmp_path, monkeypatch, meta_ready):
    """POSITIVE CONTROL: the two Phase 2 resume lines run with no new claim."""
    pr = _parked_gone(tmp_path)
    calls = _seams(monkeypatch, pr)
    outcome, detail = bm.resume_held_claim_on_return(SID, AGENT, project_root=pr)
    assert outcome == "resumed", (outcome, detail)
    assert "g-1-1" in detail and "no new claim" in detail
    data = _manifest(pr)
    assert data["body_state"] == "active"
    assert not {"park_cause", "last_parked_at", "repoll_opened_at", "parked_at"} & set(data), data
    assert calls == {"held": 1, "poll": 1, "resume": 1}


@pytest.mark.parametrize("name, fields, stop, held, verdict, outcome, asked", [
    # a supply-gap park carries no cause and holds no claim: its resume is the claim at SELECT
    ("no-cause", {"park_cause": None}, False, ["g-1-1"], None, "other-park", (0, 0)),
    ("stall-park", {"park_cause": bm.STALL_CAUSE}, False, ["g-1-1"], None, "other-park", (0, 0)),
    ("user-stop", {}, True, ["g-1-1"], None, "stop-requested", (0, 0)),
    ("goal-store-silent", {}, False, None, None, "claim-read-unknown", (1, 0)),
    ("holds-nothing", {}, False, [], None, "no-held-claim", (1, 0)),
    ("reducer-still-gone", {}, False, ["g-1-1"],
     _live_verdict(verdict=wrl.VERDICT_WIND_DOWN, rc=4, reason="reducer not live (rc=4)"),
     "reducer-not-live", (1, 1)),
    ("takeover-onto-another-box", {}, False, ["g-1-1"],
     _live_verdict(verdict=wrl.VERDICT_WIND_DOWN, reason="reducer takeover"),
     "reducer-not-live", (1, 1)),
    ("failed-read-not-yet-decisive", {}, False, ["g-1-1"],
     _live_verdict(rc=2, consecutive_errors=1, reason="transient poll failure"),
     "reducer-not-live", (1, 1)),
    ("rc0-without-a-live-line", {}, False, ["g-1-1"],
     _live_verdict(consecutive_errors=1, reason="rc=0 but no LIVE marker parsed"),
     "reducer-not-live", (1, 1)),
    ("poll-state-not-persisted", {}, False, ["g-1-1"],
     _live_verdict(state_write_error="disk full"), "reducer-not-live", (1, 1)),
])
def test_every_other_park_stays_parked(tmp_path, monkeypatch, meta_ready, name, fields, stop,
                                       held, verdict, outcome, asked):
    """NEGATIVE CONTROLS: each condition of the rule, alone, keeps the Body where it was."""
    pr = _parked_gone(tmp_path, **fields)
    if stop:
        (_session(pr) / "stop-requested").write_text("", encoding="utf-8")
    calls = _seams(monkeypatch, pr, held=held, verdict=verdict)
    assert bm.resume_held_claim_on_return(SID, AGENT, project_root=pr)[0] == outcome, name
    assert _manifest(pr)["body_state"] == "parked"
    assert (calls["held"], calls["poll"], calls["resume"]) == (*asked, 0), calls


@pytest.mark.parametrize("answer", ["not-parked", "no-forked-wm", None])
def test_a_resume_that_did_not_happen_is_reported_not_claimed(tmp_path, monkeypatch, meta_ready, answer):
    pr = _parked_gone(tmp_path)
    _seams(monkeypatch, pr)
    monkeypatch.setattr(bm, "_resume_pair", lambda agent, sid: answer)
    outcome, detail = bm.resume_held_claim_on_return(SID, AGENT, project_root=pr)
    assert outcome == "resume-refused" and repr(answer) in detail
    assert _manifest(pr)["body_state"] == "parked"


def test_a_body_that_is_not_parked_is_left_alone(tmp_path, monkeypatch):
    pr = _project(tmp_path)
    bm.write_manifest(SID, AGENT, project_root=pr, role="worker")
    calls = _seams(monkeypatch, pr)
    assert bm.resume_held_claim_on_return(SID, AGENT, project_root=pr)[0] == "not-parked"
    assert calls == {"held": 0, "poll": 0, "resume": 0}


def test_park_due_resumes_a_body_that_holds_a_goal_once_the_rejoin_signal_is_in(
        tmp_path, monkeypatch, capsys, meta_ready):
    pr = _parked_gone(tmp_path)
    _signal(pr, _stamp(-30))
    calls = _seams(monkeypatch, pr)
    rc, lines, err = _run_held(pr, monkeypatch, capsys)
    assert rc == 0 and len(lines) == 3, (lines, err)
    assert lines[0] == "due" and lines[-1] == "0", "the verdict first and the seconds last stay the contract"
    assert lines[1].startswith("resumed: ") and "g-1-1" in lines[1], lines
    assert _manifest(pr)["body_state"] == "active"
    assert calls == {"held": 1, "poll": 1, "resume": 1}


def test_park_due_resumes_on_a_clock_due_re_poll_too_with_no_signal_and_no_waiter(
        tmp_path, monkeypatch, capsys, meta_ready):
    """The first re-poll after the reducer is back is not always signal-driven: the waiter may
    be dead, and the clock alone can be what comes due."""
    pr = _parked_gone(tmp_path, park_next_poll_at=_stamp(-5))
    assert not _signal_exists(pr)
    calls = _seams(monkeypatch, pr)
    rc, lines, err = _run_held(pr, monkeypatch, capsys, claim=(0, _live()))
    assert rc == 0 and lines[0] == "due" and lines[1].startswith("resumed: ") and lines[-1] == "0", lines
    assert _manifest(pr)["body_state"] == "active" and calls["resume"] == 1


def test_a_not_due_wake_never_reads_the_goal_store(tmp_path, monkeypatch, capsys, meta_ready):
    pr = _parked_gone(tmp_path)
    calls = _seams(monkeypatch, pr)
    rc, lines, err = _run_held(pr, monkeypatch, capsys, claim=(4, _stale()))
    assert rc == 1 and lines[0] == "not-due" and lines[-1].isdigit(), lines
    assert calls == {"held": 0, "poll": 0, "resume": 0}
    assert _manifest(pr)["body_state"] == "parked"


def test_a_due_answer_with_the_reducer_still_gone_opens_the_re_poll_and_resumes_nothing(
        tmp_path, monkeypatch, capsys, meta_ready):
    """The re-poll stamp is written BEFORE the resume is tried, so a resume that does not
    happen costs the Body nothing it had without this change."""
    pr = _parked_gone(tmp_path, park_next_poll_at=_stamp(-5))
    calls = _seams(monkeypatch, pr, verdict=_live_verdict(
        verdict=wrl.VERDICT_WIND_DOWN, rc=4, reason="reducer not live (rc=4)"))
    rc, lines, err = _run_held(pr, monkeypatch, capsys)
    assert rc == 0 and lines == ["due", "0"], lines
    assert "held-claim resume skipped (reducer-not-live" in err
    data = _manifest(pr)
    assert data["body_state"] == "parked" and data.get("repoll_opened_at"), data
    assert calls["resume"] == 0


def test_a_resume_that_raises_never_changes_the_verdict(tmp_path, monkeypatch, capsys, meta_ready):
    pr = _parked_gone(tmp_path, park_next_poll_at=_stamp(-5))
    monkeypatch.setattr(bm, "_held_goal_ids", lambda sid: 1 / 0)
    rc, lines, err = _run_held(pr, monkeypatch, capsys)
    assert rc == 0 and lines == ["due", "0"], lines
    assert "held-claim resume skipped (error: ZeroDivisionError" in err
    assert _manifest(pr)["body_state"] == "parked"


def _claim_reader(stdout, rc=0):
    """A `subprocess` for worker_reducer_liveness.poll alone: it answers the runner-claim read
    and refuses any other argv by name, so a second kind of call cannot silently shift answers."""
    def run(argv, *args, **kwargs):
        if not any("runner-claim.sh" in str(part) for part in argv):
            raise AssertionError(f"unexpected subprocess: {argv}")
        return subprocess.CompletedProcess(argv, rc, stdout=stdout, stderr="")
    return types.SimpleNamespace(run=run)


def test_the_poll_adopts_a_restarted_reducer_before_the_resume_so_the_body_is_not_wound_down_again(
        tmp_path, monkeypatch, meta_ready):
    """FLIP-FLOP CONTROL, through the real poll. decide() adopts a same-box reducer restart (a
    re-minted token fingerprint) only for a Body that is still PARKED; for an ACTIVE one the
    same read is a WIND_DOWN, which Phase 0.5 turns into a re-park. Resuming first and polling
    second would send the returned Body straight back into the park it just left."""
    old_fp, new_fp = "aaaa000011112222", "bbbb333344445555"
    monkeypatch.setattr(wrl, "subprocess", _claim_reader(_live(machine="cc-02", fp=new_fp)))
    pr = _parked_gone(tmp_path / "parked")
    state = _poll_state(pr, consecutive_errors=0, expected_machine="cc-02", expected_token_fp=old_fp)
    monkeypatch.setattr(bm, "_held_goal_ids", lambda sid: ["g-1-1"])
    monkeypatch.setattr(bm, "_resume_pair",
                        lambda agent, sid: bm.resume_body(sid, agent, project_root=pr))
    outcome, detail = bm.resume_held_claim_on_return(SID, AGENT, project_root=pr)
    assert outcome == "resumed", (outcome, detail)
    assert _manifest(pr)["body_state"] == "active"
    assert json.loads(state.read_text(encoding="utf-8"))["expected_token_fp"] == new_fp
    # the Body's own next Phase 0.5 poll, now ACTIVE, agrees with what the resume adopted
    adir = bm._agent_paths(AGENT, SID, pr)[0]
    assert wrl.poll(AGENT, adir, SID, SCRIPTS)["verdict"] == wrl.VERDICT_CONTINUE
    # CONTROL: the same restart, read by an ACTIVE Body that never adopted it, winds it down
    ctl = _project(tmp_path / "active")
    bm.write_manifest(SID, AGENT, project_root=ctl, role="worker")
    _poll_state(ctl, consecutive_errors=0, expected_machine="cc-02", expected_token_fp=old_fp)
    wound = wrl.poll(AGENT, bm._agent_paths(AGENT, SID, ctl)[0], SID, SCRIPTS)
    assert wound["verdict"] == wrl.VERDICT_WIND_DOWN and "re-minted" in wound["reason"], wound


def test_the_resume_pair_returns_what_resume_answered_and_clears_the_reason_only_after_a_real_resume(
        monkeypatch):
    """worker_execute._resume_if_parked is the pair every claim path runs; park-due reads its word."""
    import worker_execute as we
    seen = []

    def runner(answer):
        def run(argv, *args, **kwargs):
            tool = Path(str(argv[1])).name
            seen.append(tool)
            return subprocess.CompletedProcess(
                argv, 0, stdout=(answer + "\n") if tool == "body-manifest.py" else "", stderr="")
        return types.SimpleNamespace(run=run, SubprocessError=subprocess.SubprocessError)
    monkeypatch.setattr(we, "subprocess", runner("resumed"))
    assert we._resume_if_parked(AGENT, SID) == "resumed"
    assert seen == ["body-manifest.py", "stop-reason-record.py"]
    seen.clear()
    monkeypatch.setattr(we, "subprocess", runner("not-parked"))
    assert we._resume_if_parked(AGENT, SID) == "not-parked"
    assert seen == ["body-manifest.py"], "the reason file is cleared only after a real resume"
    assert we._resume_if_parked(AGENT, "") is None
