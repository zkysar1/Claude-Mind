"""An assistant session at work keeps the goals it holds: its claims are renewed for it.

No carrier keeps a claim for such a session, so every door that judges a claim read it as gone,
and a worker took over goals it was still working on (g-306-819 on 2026-12-22, 4 h 1 min after
the claim; earlier rb-100277, rb-101472, rb-102124; with a carrier of its own: g-353-13836).
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

import _shared_tick  # noqa: E402
from _rt import RtError  # noqa: E402

AGENT, SID, OTHER = "alpha", "sid-seat-0001", "sid-other-0002"
NOW = datetime(2026, 12, 22, 14, 0, 0)
REFUSED = RtError("daemon HTTP 409", status=409, body='{"error": "not_holder"}')


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


scr = _load("seat_claim_renew", "seat-claim-renew.py")


def _row(gid: str, minutes, *, agent=AGENT, sid=SID, source="world"):
    at = minutes if isinstance(minutes, str) else (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"id": gid, "claimed_by": agent, "claimed_by_sid": sid, "claimed_at": at, "source": source}


class Daemon:
    """rt_call's stand-in: answers the query with rows and records the claims it is sent."""

    def __init__(self, rows, errors=None):
        self.rows, self.errors, self.posts, self.queries = rows, errors or {}, [], []

    def __call__(self, method, path, query=None, **_):
        if method == "GET":
            self.queries.append((path, query))
            if isinstance(self.rows, Exception):
                raise self.rows
            return json.dumps(self.rows)
        self.posts.append((path, query))
        if query["id"] in self.errors:
            raise self.errors[query["id"]]
        return "{}"


def _run(daemon) -> int:
    return scr.main(["--agent", AGENT, "--sid", SID], call=daemon, now=NOW)


def test_only_this_sessions_old_claims_are_renewed(capsys):
    d = Daemon([_row("g-1-1", 59), _row("g-1-2", 60), _row("g-1-3", 200, source="agent"),
                _row("g-1-4", 200, sid=OTHER), _row("g-1-5", 200, agent="bravo"), _row("g-1-6", "")])
    assert _run(d) == 0
    assert d.queries == [("/v1/aspirations/query", {"goal_field_name": "claimed_by_sid",
                                                    "goal_field_value": SID, "full": "true"})]
    assert [(p, q["id"], q["source"], q["renew"], q["agent"], q["sid"]) for p, q in d.posts] == [
        ("/v1/aspirations/claim", "g-1-2", "world", "1", AGENT, SID),
        ("/v1/aspirations/claim", "g-1-3", "agent", "1", AGENT, SID),
        ("/v1/aspirations/claim", "g-1-6", "world", "1", AGENT, SID)]
    out = capsys.readouterr().out
    assert "renewed g-1-2 (claim was 60 min old)" in out and "renewed g-1-6 (claimed_at unreadable)" in out


def test_a_refused_renewal_is_said_and_does_not_stop_the_others(capsys):
    d = Daemon([_row("g-1-1", 90), _row("g-1-2", 90)], {"g-1-1": REFUSED})
    assert _run(d) == 1
    out = capsys.readouterr().out
    assert "g-1-1 NOT renewed" in out and "not_holder" in out and "renewed g-1-2" in out


@pytest.mark.parametrize("rows", [RtError("daemon not reachable"), {"error": "x"}])
def test_an_unreadable_store_is_said_and_nothing_is_sent(rows, capsys):
    d = Daemon(rows)
    assert _run(d) == 1
    assert d.posts == [] and "could not be read" in capsys.readouterr().out


def test_a_claim_is_renewed_before_any_door_frees_it():
    """The oldest claim a session at work can hold stays under every window that frees one."""
    oldest = scr.RENEW_AFTER_MIN + _shared_tick.SEAT_CLAIM_CHECK_S / 60
    grace = _load("stranded_claim_sweep_w", "stranded-claim-sweep.py").DEFAULT_FOREIGN_SID_GRACE_MINUTES
    assert oldest < grace
    store_away = 15   # minutes without an answer, and then the longest wait for the next pass
    assert oldest + store_away + _shared_tick.SEAT_CLAIM_RETRY_S / 60 < grace
    import yaml
    cfg = yaml.safe_load((CORE_SCRIPTS.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
    assert oldest < cfg["multi_agent"]["claim_timeout_hours"] * 60


# -- when the next pass is due ----------------------------------------------------------------

def _one(error=None, minutes=90):
    return Daemon([_row("g-1-1", minutes)], {"g-1-1": error} if error else None)


@pytest.mark.parametrize("daemon, minutes", [
    pytest.param(_one(), 30, id="renewed"),
    pytest.param(_one(minutes=59), 30, id="none due"),
    pytest.param(_one(REFUSED), 30, id="refused: it would only be refused again"),
    pytest.param(Daemon(RtError("daemon not reachable")), 5, id="claims not read"),
    pytest.param(Daemon({"error": "x"}), 5, id="claims not readable"),
    pytest.param(_one(RtError("timed out")), 5, id="renewal not answered"),
    pytest.param(_one(RtError("busy", status=429, body='{"error": "write_queue_backpressure"}')), 5, id="store busy"),
    pytest.param(_one(RtError("fault", status=500, body='{"error": "internal_error"}')), 5, id="store at fault"),
    pytest.param(_one(RtError("raced", status=409, body='{"error": "write_conflict"}')), 5, id="another write won"),
    pytest.param(Daemon([_row("g-1-1", 90), _row("g-1-2", 90)], {"g-1-1": RtError("timed out"), "g-1-2": REFUSED}),
                 5, id="one not answered, the next refused"),
])
def test_only_a_pass_without_an_answer_is_due_again_after_five_minutes(daemon, minutes, tmp_path):
    stamp = tmp_path / "stamp"
    stamp.touch()
    scr.main(["--agent", AGENT, "--sid", SID, "--stamp", str(stamp)], call=daemon, now=NOW)
    assert round((stamp.stat().st_mtime + _shared_tick.SEAT_CLAIM_CHECK_S - time.time()) / 60) == minutes


# -- who gets a renewal started --------------------------------------------------------------

def _seat(tmp_path: Path, monkeypatch, mode, *, carrier=False, forked=False):
    """A staged project with one session of the given binding mode; returns its spawns."""
    root = tmp_path / "repo"
    state, sess = root / "agents" / AGENT / "session", root / "agents" / AGENT / "sessions" / SID
    state.mkdir(parents=True)
    sess.mkdir(parents=True)
    if mode:
        (sess / "binding.yaml").write_text(f"agent: {AGENT}\nmode: {mode}\n", encoding="utf-8")
    if carrier:
        (state / f"body-heartbeat-{SID}.json").write_text(
            json.dumps({"sid": SID, "body_state": "active" if carrier is True else carrier}), encoding="utf-8")
    if forked:
        (sess / "working-memory.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("MIND_DIARY_SHARED_TICK_TEST", "1")
    calls: list = []
    monkeypatch.setattr(_shared_tick, "spawn_script", lambda argv, *a, **k: calls.append((argv, k["label"])))

    def tick(full_allowed=False):
        _shared_tick.maybe_tick(AGENT, SID, state, root, CORE_SCRIPTS, full_allowed=full_allowed, via="post-tool")
        return [label for _argv, label in calls]
    return tick, calls, root


def _age(stamp: Path, seconds: float) -> None:
    at = stamp.stat().st_mtime - seconds
    os.utime(stamp, (at, at))


def test_an_assistant_session_starts_one_renewal_per_interval(tmp_path, monkeypatch):
    tick, calls, root = _seat(tmp_path, monkeypatch, "assistant")
    assert tick() == ["seat-claims"] and tick() == ["seat-claims"]
    argv, stamp = calls[0][0], root / "core" / "logs" / "heartbeat-hook" / f"seat-{SID}"
    assert argv[0] == sys.executable and Path(argv[1]).is_file()
    assert argv[2:] == ["--agent", AGENT, "--sid", SID, "--stamp", str(stamp)]
    _age(stamp, _shared_tick.SEAT_CLAIM_CHECK_S + 1)
    assert tick() == ["seat-claims", "seat-claims"]


def test_after_a_pass_without_an_answer_the_hook_starts_the_next_one_sooner(tmp_path, monkeypatch):
    tick, calls, root = _seat(tmp_path, monkeypatch, "assistant")
    tick()
    assert scr.main(calls[0][0][2:], call=Daemon(RtError("daemon not reachable")), now=NOW) == 1
    assert tick() == ["seat-claims"]   # not at once
    _age(root / "core" / "logs" / "heartbeat-hook" / f"seat-{SID}", _shared_tick.SEAT_CLAIM_RETRY_S + 1)
    assert tick() == ["seat-claims", "seat-claims"]


@pytest.mark.parametrize("carrier", [True, "closed-graceful"])
def test_an_assistant_session_with_a_carrier_renews_too(carrier, tmp_path, monkeypatch):
    """An observer's live carrier keeps no claim, nor does the closed one of a worker life."""
    tick, _, _ = _seat(tmp_path, monkeypatch, "assistant", carrier=carrier)
    assert tick() == ["seat-claims", "body-only"]


@pytest.mark.parametrize("carrier, ticks", [(False, []), (True, ["body-only"])])
@pytest.mark.parametrize("mode", ["reader", "autonomous", None])
def test_no_other_session_starts_one(mode, carrier, ticks, tmp_path, monkeypatch):
    tick, _, _ = _seat(tmp_path, monkeypatch, mode, carrier=carrier)
    assert tick() == ticks


@pytest.mark.parametrize("carrier, ticks", [(False, []), (True, ["body-only"])])
def test_the_bash_hook_leaves_it_to_the_hook_after_every_tool_call(carrier, ticks, tmp_path, monkeypatch):
    """_bash_inject_fast.py mirrors the Bash hook's decision by hand and knows no renewal."""
    tick, _, _ = _seat(tmp_path, monkeypatch, "assistant", carrier=carrier)
    assert tick(full_allowed=True) == ticks


def test_a_renewal_that_fails_does_not_cost_a_body_its_tick(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise OSError("no space left on device")
    tick, _, _ = _seat(tmp_path, monkeypatch, "autonomous", carrier=True, forked=True)
    monkeypatch.setattr(_shared_tick, "_maybe_renew_seat_claims", boom)
    assert tick() == ["body-only"]


def test_a_worker_its_stop_landed_as_assistant_renews_and_does_not_tick(tmp_path, monkeypatch):
    tick, _, _ = _seat(tmp_path, monkeypatch, "assistant", carrier=True, forked=True)
    assert tick() == ["seat-claims"]


def test_a_live_worker_body_ticks_and_does_not_renew(tmp_path, monkeypatch):
    tick, _, _ = _seat(tmp_path, monkeypatch, "autonomous", carrier=True, forked=True)
    assert tick() == ["body-only"]


def test_pytest_without_the_opt_in_starts_nothing(tmp_path, monkeypatch):
    tick, _, _ = _seat(tmp_path, monkeypatch, "assistant")
    monkeypatch.delenv("MIND_DIARY_SHARED_TICK_TEST")
    assert tick() == []
