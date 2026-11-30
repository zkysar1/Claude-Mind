"""A stale reducer-gone park is refused (measured 2026-11-29).

The park step acts on the verdict of a Phase 0.5 poll taken earlier. That night two of
three first parks ran 16.5 and 30.5 min after their polls, after the reducer's claim was
LIVE again, so each Body sat parked beside a live reducer. `park --cause reducer-gone` on
an ACTIVE Body now reads the claim once more and refuses (exit 6, nothing parked) when the
poll saw no live claim and the poll's own decide() would continue now. Controls: a claim
still not live, a zero with no LIVE line, a failed read, a takeover, a re-minted token, a
poll that read a live claim, a state from before last_rc, a re-park, other causes, a fresh
refusal and a check that raises all park exactly as before.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import worker_reducer_liveness as wrl  # noqa: E402

SID = "worker-sid-0001"
AGENT = "alpha"
FP = "1f4c0a9b2e6d8035"
FP_NEW = "9a3e7c15d0b84621"


def _load():
    spec = importlib.util.spec_from_file_location("body_manifest_park_live",
                                                  SCRIPTS / "body-manifest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bm = _load()


# runner-claim.sh's LIVE and STALE lines in its own format, as test_body_manifest_rejoin.py
# writes them (that file joins the LIVE one to the emitter's source).
def _live(machine="box-a", age=30, fp=FP):
    return (f"[runner-claim] status: LIVE (backend=own-cloud) — '{AGENT}' is RUNNING on "
            f"'{machine}', heartbeat {age}s old (threshold 3900s), token-fp {fp}\n")


def _stale(machine="box-a", age=5000):
    return (f"[runner-claim] status: STALE (backend=own-cloud) — '{AGENT}' claim on "
            f"'{machine}' is RUNNING but its heartbeat is {age}s old (~{age // 60}m), past "
            f"the 3900s threshold. A /start would reclaim this as a crashed runner; treat "
            f"it as NOT live.\n")


# What the Phase 0.5 poll leaves when it read no live claim from a reducer it had seen live.
NOT_LIVE_POLL = {"last_rc": 4, "consecutive_errors": 0, "expected_machine": "box-a",
                 "expected_token_fp": FP}


def _body(tmp_path, monkeypatch, **state):
    """An ACTIVE worker Body whose Phase 0.5 poll left `state`; the CLI resolves to tmp_path."""
    adir = tmp_path / "agents" / AGENT
    (adir / "session").mkdir(parents=True)
    (adir / "session" / "running-session-id").write_text("reducer-sid-9\n", encoding="utf-8")
    (adir / "session" / "working-memory.yaml").write_bytes(b"slot: x\n")
    bm.write_manifest(SID, AGENT, project_root=tmp_path, role="worker")
    monkeypatch.setattr(bm, "_project_root", lambda: tmp_path)
    if state:
        path = wrl._state_path(adir, SID)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")
    return tmp_path


def _claim(monkeypatch, *reads):
    """Stub the park-time claim read (runner-claim.sh status): replay reads, count them."""
    calls = []

    def status(agent):
        calls.append(agent)
        return reads[min(len(calls), len(reads)) - 1]
    monkeypatch.setattr(bm, "_claim_status", status)
    return calls


def _park(capsys, *extra):
    rc = bm.main(["park", "--sid", SID, "--agent", AGENT, *extra])
    cap = capsys.readouterr()
    return rc, cap.out.splitlines(), cap.err


def _manifest(pr):
    return bm.read_manifest(SID, AGENT, project_root=pr)


def _marker(pr):
    return bm._agent_paths(AGENT, SID, pr)[1] / bm.PARK_LIVE_REFUSAL_FILENAME


def test_a_live_claim_after_a_not_live_poll_refuses_the_park_and_parks_nothing(
        tmp_path, monkeypatch, capsys):
    pr = _body(tmp_path, monkeypatch, **NOT_LIVE_POLL)
    calls = _claim(monkeypatch, (0, _live()))
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert rc == bm.PARK_LIVE_EXIT == 6 and out[0] == "reducer-live", out
    assert "reducer LIVE on box-a" in out[1] and "worker-cycle-preamble.sh" in out[1], out
    data = _manifest(pr)
    assert data["body_state"] == "active" and "parked_at" not in data, data
    assert len(calls) == 1 and _marker(pr).is_file()


@pytest.mark.parametrize("read", [
    pytest.param((4, _stale()), id="claim-still-stale"),
    pytest.param((0, "[runner-claim] status: ok\n"), id="rc0-without-a-LIVE-line"),
    pytest.param((None, "claim read failed: timed out"), id="read-failed"),
    pytest.param((0, _live(machine="box-b")), id="takeover-onto-another-box"),
    pytest.param((0, _live(fp=FP_NEW)), id="re-minted-token"),
])
def test_a_claim_that_is_not_plainly_back_parks_as_before(tmp_path, monkeypatch, capsys, read):
    pr = _body(tmp_path, monkeypatch, **NOT_LIVE_POLL)
    calls = _claim(monkeypatch, read)
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out[0], len(calls)) == (0, "parked", 1), out
    assert _manifest(pr)["body_state"] == "parked" and not _marker(pr).exists()


@pytest.mark.parametrize("state", [
    pytest.param(dict(NOT_LIVE_POLL, last_rc=0), id="poll-read-a-live-claim"),
    pytest.param({k: v for k, v in NOT_LIVE_POLL.items() if k != "last_rc"},
                 id="state-from-before-last_rc"),
    pytest.param(dict(NOT_LIVE_POLL, last_rc="4"), id="last_rc-not-an-int"),
    pytest.param({}, id="no-poll-state"),
])
def test_a_park_whose_poll_saw_no_dead_claim_never_reads_the_claim(
        tmp_path, monkeypatch, capsys, state):
    pr = _body(tmp_path, monkeypatch, **state)
    calls = _claim(monkeypatch, (0, _live()))
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out[0], len(calls)) == (0, "parked", 0), out
    assert _manifest(pr)["body_state"] == "parked"


def test_a_re_park_keeps_its_orbit_and_never_reads_the_claim(tmp_path, monkeypatch, capsys):
    pr = _body(tmp_path, monkeypatch, **NOT_LIVE_POLL)
    assert bm.park_body(SID, AGENT, project_root=pr, cause=bm.REDUCER_GONE_CAUSE) == "parked"
    calls = _claim(monkeypatch, (0, _live()))
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out[0], len(calls)) == (0, "already-parked", 0), out


@pytest.mark.parametrize("extra", [
    pytest.param(("--cause", bm.STALL_CAUSE), id="fence-stall"),
    pytest.param((), id="no-cause"),
])
def test_other_parks_never_read_the_claim(tmp_path, monkeypatch, capsys, extra):
    _body(tmp_path, monkeypatch, **NOT_LIVE_POLL)
    calls = _claim(monkeypatch, (0, _live()))
    rc, out, _ = _park(capsys, *extra)
    assert (rc, out[0], len(calls)) == (0, "parked", 0), out


def test_one_refusal_per_cooldown_so_disagreeing_reads_cannot_bounce_a_body(
        tmp_path, monkeypatch, capsys):
    pr = _body(tmp_path, monkeypatch, **NOT_LIVE_POLL)
    calls = _claim(monkeypatch, (0, _live()))
    assert _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)[0] == bm.PARK_LIVE_EXIT
    # The preamble re-polls, reads no live claim again, and sends the Body back here.
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out[0], len(calls)) == (0, "parked", 1), out
    assert _manifest(pr)["body_state"] == "parked"


def test_a_refusal_older_than_the_cooldown_no_longer_holds_the_check_off(
        tmp_path, monkeypatch, capsys):
    pr = _body(tmp_path, monkeypatch, **NOT_LIVE_POLL)
    marker = _marker(pr)
    marker.write_text("{}\n", encoding="utf-8")
    old = time.time() - 11 * 60          # past the 10-minute cooldown
    os.utime(marker, (old, old))
    _claim(monkeypatch, (0, _live()))
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out[0]) == (bm.PARK_LIVE_EXIT, "reducer-live"), out


def test_a_check_that_raises_parks_as_before(tmp_path, monkeypatch, capsys):
    pr = _body(tmp_path, monkeypatch, **NOT_LIVE_POLL)

    def boom(agent):
        raise RuntimeError("claim read exploded")
    monkeypatch.setattr(bm, "_claim_status", boom)
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out[0]) == (0, "parked"), out
    assert _manifest(pr)["body_state"] == "parked"


# ── the writer and the reader joined: the poll's own state file, then the park ──

def _claim_script(tmp_path, body):
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    (scripts / "runner-claim.sh").write_text(body, encoding="utf-8")
    return scripts


@pytest.mark.parametrize("body,rc", [
    pytest.param("echo \"%s\"\nexit 0\n" % _live().strip(), 0, id="live"),
    pytest.param("echo 'STALE' >&2\nexit 4\n", 4, id="not-live"),
])
def test_the_poll_records_the_rc_of_the_claim_read_its_verdict_rests_on(tmp_path, body, rc):
    scripts = _claim_script(tmp_path, body)
    agent_dir = tmp_path / "alpha"
    wrl.poll("alpha", agent_dir, "SID1", scripts)
    state = json.loads(wrl._state_path(agent_dir, "SID1").read_text(encoding="utf-8"))
    assert state["last_rc"] == rc


# ── a first reducer-gone park names its waiter (measured 2026-11-29) ──
# None of three first parks that night started a waiter in the park turn, so each Body's
# rejoin waited on an operator note or the hourly re-poll. The park now prints
# rejoin_waiter_line's start line under `parked`, the line park-due prints on a not-due wake.

def test_a_first_reducer_gone_park_prints_the_waiter_start_line(tmp_path, monkeypatch, capsys):
    _body(tmp_path, monkeypatch)
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out[0], len(out)) == (0, "parked", 2), out
    assert out[1] == bm.rejoin_waiter_line(SID, AGENT), out
    assert out[1].startswith(bm.WAITER_LINE_PREFIX), out
    assert 'rejoin-wait --sid "$MIND_SID" --agent "$MIND_AGENT"' in out[1], out


def test_a_re_park_prints_no_waiter_line(tmp_path, monkeypatch, capsys):
    pr = _body(tmp_path, monkeypatch)
    assert bm.park_body(SID, AGENT, project_root=pr, cause=bm.REDUCER_GONE_CAUSE) == "parked"
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out) == (0, ["already-parked"]), out


@pytest.mark.parametrize("extra", [
    pytest.param(("--cause", bm.STALL_CAUSE), id="fence-stall"),
    pytest.param((), id="no-cause"),
])
def test_a_park_with_another_cause_prints_no_waiter_line(tmp_path, monkeypatch, capsys, extra):
    _body(tmp_path, monkeypatch)
    rc, out, _ = _park(capsys, *extra)
    assert (rc, out) == (0, ["parked"]), out


def test_a_first_park_under_a_stop_prints_no_waiter_line(tmp_path, monkeypatch, capsys):
    pr = _body(tmp_path, monkeypatch)
    (bm._agent_paths(AGENT, SID, pr)[1] / "stop-requested").write_text("x\n", encoding="utf-8")
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out[0]) == (0, "parked"), out
    assert not any(line.startswith(bm.WAITER_LINE_PREFIX) for line in out), out


def test_a_waiter_line_that_raises_leaves_the_park_as_it_was(tmp_path, monkeypatch, capsys):
    pr = _body(tmp_path, monkeypatch)

    def boom(*args, **kwargs):
        raise RuntimeError("waiter line exploded")
    monkeypatch.setattr(bm, "rejoin_waiter_line", boom)
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out) == (0, ["parked"]), out
    assert _manifest(pr)["body_state"] == "parked"


def test_a_real_not_live_poll_then_a_live_claim_refuses_the_park(tmp_path, monkeypatch, capsys):
    pr = _body(tmp_path, monkeypatch)
    scripts = _claim_script(tmp_path, "echo 'STALE' >&2\nexit 4\n")
    adir = bm._agent_paths(AGENT, SID, pr)[0]
    assert wrl.poll(AGENT, adir, SID, scripts)["verdict"] == wrl.VERDICT_WIND_DOWN
    _claim(monkeypatch, (0, _live()))
    rc, out, _ = _park(capsys, "--cause", bm.REDUCER_GONE_CAUSE)
    assert (rc, out[0]) == (bm.PARK_LIVE_EXIT, "reducer-live"), out
    assert _manifest(pr)["body_state"] == "active"
