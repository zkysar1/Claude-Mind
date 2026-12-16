"""The provider-refusal record on a Body's liveness carrier ().

A Body whose provider refuses its requests ticks nothing for the whole wait, so every door that
judges its carrier reads it as dead once the window passes. body_block_stamp.py reads the
refusal out of the transcript when stop-failure-hook.sh fires and writes the reset onto the
Body's own carrier; gates/body_hold.py honors it. This file covers the recorder: what it reads,
what it refuses to record, how it writes, how it publishes, and that the hook runs it. The
verdict's side of the contract is in test_body_hold.py, test_carrier_doors_agree.py and
test_stranded_claim_sweep.py.

A refusal row is built from the keys the recorder reads out of a measured one: a synthetic
assistant row flagged as an API error whose ``quotaLimits`` holds ``status``, ``resetsAt`` (an
epoch, in seconds) and ``rateLimitType``. The rows carry a canary where a message would be, and
no test lets it reach a carrier or an output line.

Nothing here reaches a live daemon: ``publish`` is stubbed at ``_rt.rt_call``, and the hook runs
against a tmp tree with its port file pointed at a path that does not exist.
"""
from __future__ import annotations

import calendar
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
for _p in (SCRIPTS, TESTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import _rt  # noqa: E402
import body_block_stamp as stamp  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from gates import body_hold  # noqa: E402
from test_stop_hook_in_flight_integration import _copy_core  # noqa: E402

AGENT = "alpha"
SID = "7659f585-0000-4000-8000-000000000001"
CANARY = "canary-text-that-must-not-travel"
# The fleet's clock is naive and UTC by TZ enforcement; every instant below is an epoch, and
# the naive value a record holds is what ``fromtimestamp`` makes of it on the box under test.
EPOCH_NOW = calendar.timegm((2026, 11, 3, 3, 0, 0))
NOW = datetime.fromtimestamp(EPOCH_NOW)
HOUR = 3600


def _z(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _fmt(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


def _row(said: float, quota=None) -> dict:
    row = {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit",
           "apiErrorStatus": 429, "timestamp": _z(said),
           "message": {"content": [{"type": "text", "text": CANARY}]}}
    if quota is not None:
        row["quotaLimits"] = quota
    return row


def _refused(said: float = EPOCH_NOW - 5, reset=EPOCH_NOW + 2 * HOUR, kind="five_hour",
             status="rejected") -> dict:
    return _row(said, {"status": status, "resetsAt": reset, "rateLimitType": kind})


def _ordinary(at: float) -> dict:
    """A row that says nothing about the quota."""
    return {"type": "user", "timestamp": _z(at)}


def _write(path: Path, rows: list) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _find(tmp_path: Path, rows: list, now: datetime = NOW):
    return stamp.find_rejection(_write(tmp_path / "transcript.jsonl", rows), now)


def _reset_at(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch)


# ------------------------------------------------------------------ find_rejection

def test_a_fresh_rejection_names_its_reset_and_window(tmp_path):
    rows = [_ordinary(EPOCH_NOW - 60), _refused()]
    assert _find(tmp_path, rows) == (_reset_at(EPOCH_NOW + 2 * HOUR), "five_hour")


def test_the_weekly_window_is_carried(tmp_path):
    rows = [_refused(reset=EPOCH_NOW + 3 * 24 * HOUR, kind="seven_day")]
    assert _find(tmp_path, rows) == (_reset_at(EPOCH_NOW + 3 * 24 * HOUR), "seven_day")


@pytest.mark.parametrize("kind", ["Five Hour; x", "FIVE_HOUR", "a" * 33, "", None, 5, ["five_hour"]])
def test_a_window_name_that_is_not_a_short_token_is_recorded_as_unknown(tmp_path, kind):
    found = _find(tmp_path, [_refused(kind=kind)])
    assert found == (_reset_at(EPOCH_NOW + 2 * HOUR), "unknown")


def test_a_window_name_at_the_length_cap_is_kept(tmp_path):
    assert _find(tmp_path, [_refused(kind="a" * 32)])[1] == "a" * 32


def test_a_quota_without_a_window_name_is_recorded_as_unknown(tmp_path):
    row = _row(EPOCH_NOW - 5, {"status": "rejected", "resetsAt": EPOCH_NOW + HOUR})
    assert _find(tmp_path, [row]) == (_reset_at(EPOCH_NOW + HOUR), "unknown")


def test_the_newest_quota_row_decides(tmp_path):
    got_through = _row(EPOCH_NOW - 100, {"status": "allowed"})
    assert _find(tmp_path, [_refused(EPOCH_NOW - 200), got_through]) is None
    # The same two rows the other way round: the refusal is the latest word.
    assert _find(tmp_path, [_row(EPOCH_NOW - 200, {"status": "allowed"}), _refused()]) == (
        _reset_at(EPOCH_NOW + 2 * HOUR), "five_hour")


def test_rows_that_say_nothing_about_the_quota_are_stepped_over(tmp_path):
    rows = [_refused(EPOCH_NOW - 30), _ordinary(EPOCH_NOW - 20), _ordinary(EPOCH_NOW - 10)]
    assert _find(tmp_path, rows) == (_reset_at(EPOCH_NOW + 2 * HOUR), "five_hour")


@pytest.mark.parametrize("status", ["allowed", "warning", "", None, "REJECTED"])
def test_only_a_rejection_imposes_a_wait(tmp_path, status):
    assert _find(tmp_path, [_refused(status=status)]) is None


def test_a_refusal_is_history_after_the_recency_window(tmp_path):
    assert stamp.RECENT_SECONDS == 600
    assert _find(tmp_path, [_refused(said=EPOCH_NOW - 600)]) is not None
    assert _find(tmp_path, [_refused(said=EPOCH_NOW - 601)]) is None


def test_a_row_dated_ahead_of_this_clock_is_taken_within_the_skew_only(tmp_path):
    assert stamp.SKEW_SECONDS == 60
    assert _find(tmp_path, [_refused(said=EPOCH_NOW + 60)]) is not None
    assert _find(tmp_path, [_refused(said=EPOCH_NOW + 61)]) is None


@pytest.mark.parametrize("reset,found", [
    (EPOCH_NOW - 1, False), (EPOCH_NOW, False), (EPOCH_NOW + 1, True),
    (EPOCH_NOW + stamp.MAX_BLOCK_HOURS * HOUR, True),
    (EPOCH_NOW + stamp.MAX_BLOCK_HOURS * HOUR + 1, False)])
def test_the_reset_must_be_ahead_and_within_the_cap(tmp_path, reset, found):
    assert (_find(tmp_path, [_refused(reset=reset)]) is not None) is found


@pytest.mark.parametrize("reset", [
    None, True, False, "soon", str(EPOCH_NOW + HOUR), [EPOCH_NOW + HOUR], {"at": 1},
    1e30, -1e30, float("nan"), float("inf")])
def test_a_reset_that_is_not_a_usable_epoch_records_nothing(tmp_path, reset):
    assert _find(tmp_path, [_refused(reset=reset)]) is None


def test_a_quota_without_a_reset_records_nothing(tmp_path):
    row = _row(EPOCH_NOW - 5, {"status": "rejected", "rateLimitType": "five_hour"})
    assert _find(tmp_path, [row]) is None


@pytest.mark.parametrize("said", [None, "yesterday", "", 12, ["2026-11-03T02:59:55Z"]])
def test_a_row_without_a_usable_timestamp_records_nothing(tmp_path, said):
    row = _refused()
    row["timestamp"] = said
    assert _find(tmp_path, [row]) is None


def test_a_row_with_no_timestamp_key_records_nothing(tmp_path):
    row = _refused()
    del row["timestamp"]
    assert _find(tmp_path, [row]) is None


def test_a_quota_value_that_is_not_an_object_is_not_a_statement_about_the_quota(tmp_path):
    odd = {"type": "assistant", "timestamp": _z(EPOCH_NOW - 1), "quotaLimits": "n/a"}
    assert _find(tmp_path, [_refused(EPOCH_NOW - 30), odd]) == (
        _reset_at(EPOCH_NOW + 2 * HOUR), "five_hour")


def test_unreadable_rows_are_stepped_over(tmp_path):
    path = _write(tmp_path / "transcript.jsonl", [_refused()])
    with open(path, "ab") as f:
        f.write(b'{"quotaLimits": \xff}\n')           # not UTF-8
        f.write(b'{"quotaLimits": {"status": "rej')   # cut off mid-row, as a live write can leave it
    assert stamp.find_rejection(path, NOW) == (_reset_at(EPOCH_NOW + 2 * HOUR), "five_hour")


def test_an_empty_transcript_holds_nothing(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_bytes(b"")
    assert stamp.find_rejection(path, NOW) is None


def test_only_the_tail_is_read_and_a_refusal_inside_it_is_found(tmp_path, monkeypatch):
    monkeypatch.setattr(stamp, "TAIL_BYTES", 2000)
    ordinary = [_ordinary(EPOCH_NOW - 90 + i) for i in range(30)]
    inside = ordinary + [_refused()] + [_ordinary(EPOCH_NOW - 3 + i % 3) for i in range(5)]
    path = _write(tmp_path / "inside.jsonl", inside)
    assert path.stat().st_size > stamp.TAIL_BYTES            # the seek path ran
    assert stamp.find_rejection(path, NOW) == (_reset_at(EPOCH_NOW + 2 * HOUR), "five_hour")
    # The same refusal buried under more than the tail holds: a Body that has written that much
    # since is not waiting on its provider.
    buried = [_refused()] + [_ordinary(EPOCH_NOW - 3 + i % 3) for i in range(40)]
    path = _write(tmp_path / "buried.jsonl", buried)
    assert path.stat().st_size > stamp.TAIL_BYTES
    assert stamp.find_rejection(path, NOW) is None


@contextlib.contextmanager
def _zone(name: str):
    old = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
def test_the_reset_and_the_recency_are_read_in_the_clock_the_fleet_uses(tmp_path):
    """The carrier's own stamps come from the box clock, so a record in any other clock would
    sit hours from them. Row times arrive in UTC; the reset is an epoch; the answer is the box's
    naive time either way, and a two-hour wait stays two hours."""
    with _zone("Asia/Tokyo"):
        now = datetime.fromtimestamp(EPOCH_NOW)
        reset, kind = _find(tmp_path, [_refused()], now)
        assert (reset, kind) == (datetime.fromtimestamp(EPOCH_NOW + 2 * HOUR), "five_hour")
        assert reset - now == timedelta(hours=2)


# ------------------------------------------------------------------ stamp_carrier

def _carrier(directory: Path, **over) -> tuple[Path, dict]:
    directory.mkdir(parents=True, exist_ok=True)
    doc = {"sid": SID, "agent": AGENT, "host": "box-1", "ts": "2026-11-03T00:30:00",
           "body_state": "active"}
    doc.update(over)
    path = directory / f"body-heartbeat-{SID}.json"
    path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    return path, doc


def test_stamping_adds_the_three_fields_and_changes_nothing_else(tmp_path):
    path, original = _carrier(tmp_path / "session")
    reset = _reset_at(EPOCH_NOW + 2 * HOUR)
    assert stamp.stamp_carrier(path, SID, reset, "five_hour", NOW) is True
    after = json.loads(path.read_text(encoding="utf-8"))
    assert after == {**original, "blocked_until": _fmt(reset), "blocked_at": _fmt(NOW),
                     "blocked_kind": "five_hour"}
    assert after["ts"] == original["ts"]          # a refreshed ts would claim a tick that never ran
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_the_field_names_are_the_ones_the_verdict_reads():
    assert (stamp.BLOCKED_UNTIL, stamp.BLOCKED_AT, stamp.BLOCKED_KIND) == (
        "blocked_until", "blocked_at", "blocked_kind")
    assert stamp.BLOCKED_UNTIL is body_hold.BLOCKED_UNTIL
    assert stamp.MAX_BLOCK_HOURS == body_hold.MAX_BLOCK_HOURS


def test_a_carrier_that_is_not_this_bodys_is_left_alone(tmp_path):
    path, _ = _carrier(tmp_path / "session", sid="0ther-sid")
    before = path.read_bytes()
    assert stamp.stamp_carrier(path, SID, _reset_at(EPOCH_NOW + HOUR), "five_hour", NOW) is False
    assert path.read_bytes() == before


def test_a_carrier_that_is_not_an_object_is_left_alone(tmp_path):
    directory = tmp_path / "session"
    directory.mkdir()
    path = directory / f"body-heartbeat-{SID}.json"
    path.write_text("[1, 2]\n", encoding="utf-8")
    assert stamp.stamp_carrier(path, SID, _reset_at(EPOCH_NOW + HOUR), "five_hour", NOW) is False
    assert path.read_text(encoding="utf-8") == "[1, 2]\n"


def test_a_failed_write_leaves_the_carrier_whole_and_no_pending_file(tmp_path, monkeypatch):
    path, _ = _carrier(tmp_path / "session")
    before = path.read_bytes()

    def refuse(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(stamp.os, "replace", refuse)
    with pytest.raises(OSError):
        stamp.stamp_carrier(path, SID, _reset_at(EPOCH_NOW + HOUR), "five_hour", NOW)
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_the_pending_file_is_named_for_this_process(tmp_path, monkeypatch):
    """Two writers never share a pending file (heartbeat-tick.sh does the same)."""
    path, _ = _carrier(tmp_path / "session")
    seen = []
    real = os.replace

    def watch(src, dst):
        seen.append(Path(src).name)
        return real(src, dst)
    monkeypatch.setattr(stamp.os, "replace", watch)
    stamp.stamp_carrier(path, SID, _reset_at(EPOCH_NOW + HOUR), "five_hour", NOW)
    assert seen == [f"{path.name}.tmp.{os.getpid()}"]


# ------------------------------------------------------------------ publish

class _Daemon:
    """Stands in for _rt.rt_call and keeps what it was asked."""

    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def __call__(self, method, path, query=None, body=None, headers=None):
        self.calls.append((method, path, query, body, headers))
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


def test_the_carrier_goes_through_the_daemon_as_its_own_caller(tmp_path, monkeypatch):
    daemon = _Daemon('{"ok": true, "pushed": 1}')
    monkeypatch.setattr(_rt, "rt_call", daemon)
    path, _ = _carrier(tmp_path / "session")
    assert stamp.publish(path, AGENT, SID) == "published"
    assert daemon.calls == [("POST", "/v1/admin/owncloud-sync-file", {"path": str(path)}, None,
                             {"X-Mind-Agent": AGENT, "X-Mind-Sid": SID})]


@pytest.mark.parametrize("reply,said", [
    ('{"ok": true, "pushed": 0, "reason": "no_claim"}', "not pushed (no_claim)"),
    ('{"ok": false, "pushed": 0, "error": "boom"}', "not pushed (boom)"),
    ('{"ok": true, "pushed": 0}', "not pushed (no reason given)"),
    (_rt.RtError("daemon not reachable"), "not published (RtError)"),
    (TimeoutError(), "not published (TimeoutError)"),
    ("<html>gateway</html>", "not published (JSONDecodeError)"),
    ("[]", "not published (unexpected reply)"),
    ("null", "not published (unexpected reply)"),
    ('"ok"', "not published (unexpected reply)"),
])
def test_delivery_never_raises_and_says_what_happened(tmp_path, monkeypatch, reply, said):
    monkeypatch.setattr(_rt, "rt_call", _Daemon(reply))
    path, _ = _carrier(tmp_path / "session")
    assert stamp.publish(path, AGENT, SID) == said


def test_the_call_is_bounded_below_the_hooks_grant(tmp_path, monkeypatch):
    """The hook has 5 s in all; the client's default is 30."""
    monkeypatch.setenv("RT_CURL_TIMEOUT", "placeholder")
    monkeypatch.delenv("RT_CURL_TIMEOUT")             # recorded, so the test's teardown restores it
    monkeypatch.setattr(_rt, "rt_call", _Daemon('{"pushed": 1}'))
    path, _ = _carrier(tmp_path / "session")
    stamp.publish(path, AGENT, SID)
    assert float(os.environ["RT_CURL_TIMEOUT"]) < 5


# ------------------------------------------------------------------ record

@pytest.fixture
def bodydir(tmp_path, monkeypatch):
    """A Body's session dir the recorder resolves to, with delivery recorded and not sent."""
    directory = tmp_path / "agents" / AGENT / "session"
    directory.mkdir(parents=True)
    delivered = []
    monkeypatch.setattr(stamp, "agent_state_dir", lambda name: directory)
    monkeypatch.setattr(stamp, "publish",
                        lambda carrier, agent, sid: delivered.append((carrier, agent, sid))
                        or "published")
    return types.SimpleNamespace(dir=directory, delivered=delivered,
                                 transcript=tmp_path / "transcript.jsonl")


def test_no_carrier_means_nothing_to_stamp(bodydir):
    _write(bodydir.transcript, [_refused()])
    assert stamp.record(AGENT, SID, bodydir.transcript, NOW) == ("no-carrier", "", None)
    assert bodydir.delivered == []


def test_no_transcript_means_nothing_to_read(bodydir):
    _carrier(bodydir.dir)
    assert stamp.record(AGENT, SID, bodydir.transcript, NOW) == ("no-transcript", "", None)


def test_a_turn_that_was_not_refused_leaves_the_carrier_alone(bodydir):
    path, _ = _carrier(bodydir.dir)
    before = path.read_bytes()
    _write(bodydir.transcript, [_ordinary(EPOCH_NOW - 10), _ordinary(EPOCH_NOW - 5)])
    assert stamp.record(AGENT, SID, bodydir.transcript, NOW) == ("no-rejection", "", None)
    assert path.read_bytes() == before and bodydir.delivered == []


def test_another_sessions_carrier_is_never_stamped_or_published(bodydir):
    path, _ = _carrier(bodydir.dir, sid="0ther-sid")
    before = path.read_bytes()
    _write(bodydir.transcript, [_refused()])
    assert stamp.record(AGENT, SID, bodydir.transcript, NOW) == ("carrier-not-its-own", "", None)
    assert path.read_bytes() == before and bodydir.delivered == []


def test_a_refusal_is_stamped_and_published_once(bodydir):
    path, original = _carrier(bodydir.dir)
    _write(bodydir.transcript, [_ordinary(EPOCH_NOW - 40), _refused()])
    reset = _reset_at(EPOCH_NOW + 2 * HOUR)
    assert stamp.record(AGENT, SID, bodydir.transcript, NOW) == (
        "stamped", f"until={_fmt(reset)} kind=five_hour published",
        int(reset.timestamp()))
    assert json.loads(path.read_text(encoding="utf-8")) == {
        **original, "blocked_until": _fmt(reset), "blocked_at": _fmt(NOW),
        "blocked_kind": "five_hour"}
    assert bodydir.delivered == [(path, AGENT, SID)]
    assert CANARY not in path.read_text(encoding="utf-8")


def test_without_a_payload_path_the_sessions_own_transcript_is_read(bodydir, monkeypatch):
    path, _ = _carrier(bodydir.dir)
    _write(bodydir.transcript, [_refused()])
    monkeypatch.setattr(stamp, "_default_transcript", lambda sid: bodydir.transcript)
    assert stamp.record(AGENT, SID, None, NOW)[0] == "stamped"
    assert "blocked_until" in json.loads(path.read_text(encoding="utf-8"))


def test_the_default_transcript_is_the_harnesss_per_project_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Path.home() reads this on Windows, not HOME
    monkeypatch.setattr(stamp, "PROJECT_ROOT", Path("/srv/work/proj"))
    assert stamp._default_transcript(SID) == (
        tmp_path / ".claude" / "projects" / "-srv-work-proj" / f"{SID}.jsonl")
    monkeypatch.setattr(stamp, "PROJECT_ROOT", Path("C:\\work\\proj"))
    assert stamp._default_transcript(SID).parent.name == "C--work-proj"


def test_what_the_recorder_writes_is_what_the_verdict_honors(bodydir):
    """A Body 150 minutes silent is dead to every door; stamped from a refusal that names a reset
    two hours ahead, the shared verdict reads the same carrier as live and says why."""
    ticked = NOW - timedelta(minutes=150)
    path, _ = _carrier(bodydir.dir, ts=_fmt(ticked))
    before = body_hold.evaluate_carrier(json.loads(path.read_text(encoding="utf-8")),
                                        sid=SID, now=NOW)
    _write(bodydir.transcript, [_refused()])
    assert stamp.record(AGENT, SID, bodydir.transcript, NOW)[0] == "stamped"
    after = body_hold.evaluate_carrier(json.loads(path.read_text(encoding="utf-8")),
                                       sid=SID, now=NOW)
    assert (before["live"], after["live"]) == (False, True)
    assert after["blocked_until"] == _fmt(_reset_at(EPOCH_NOW + 2 * HOUR))
    assert after["age_minutes"] == before["age_minutes"]        # ts is where it was


# ------------------------------------------------------------------ main

def _main(monkeypatch, capsys, stdin, *extra):
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin if isinstance(stdin, str)
                                                  else json.dumps(stdin)))
    rc = stamp.main(["--agent", AGENT, "--sid", SID, *extra])
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_main_reads_the_payload_path_and_reports_what_it_stamped(bodydir, monkeypatch, capsys):
    path, _ = _carrier(bodydir.dir)
    _write(bodydir.transcript, [_refused()])
    rc, out, err = _main(monkeypatch, capsys, {"session_id": SID,
                                               "transcript_path": str(bodydir.transcript)},
                         "--now", _fmt(NOW))
    reset = _reset_at(EPOCH_NOW + 2 * HOUR)
    assert rc == 0
    # Machine line for the hook (): the stamped reset it gates the standing release on.
    assert err == f"body-block-stamp: reset-epoch={int(reset.timestamp())} kind=five_hour\n"
    assert out == f"body-block-stamp: stamped sid={SID[:8]} until={_fmt(reset)} kind=five_hour published\n"
    assert CANARY not in out and CANARY not in path.read_text(encoding="utf-8")


def test_main_exits_1_when_there_is_nothing_to_record(bodydir, monkeypatch, capsys):
    _carrier(bodydir.dir)
    _write(bodydir.transcript, [_ordinary(EPOCH_NOW - 5)])
    rc, out, _ = _main(monkeypatch, capsys, {"transcript_path": str(bodydir.transcript)},
                       "--now", _fmt(NOW))
    assert (rc, out) == (1, f"body-block-stamp: no-rejection sid={SID[:8]}\n")


@pytest.mark.parametrize("stdin", ["", "not json", "[]", '"text"', "null"])
def test_main_falls_back_to_the_sessions_transcript_on_a_payload_without_a_path(
        bodydir, monkeypatch, capsys, stdin):
    _carrier(bodydir.dir)
    monkeypatch.setattr(stamp, "_default_transcript", lambda sid: bodydir.transcript)  # absent
    rc, out, _ = _main(monkeypatch, capsys, stdin, "--now", _fmt(NOW))
    assert (rc, out) == (1, f"body-block-stamp: no-transcript sid={SID[:8]}\n")


def test_main_exits_2_on_a_carrier_it_cannot_read_and_leaves_it(bodydir, monkeypatch, capsys):
    path = bodydir.dir / f"body-heartbeat-{SID}.json"
    path.write_text("{broken", encoding="utf-8")
    _write(bodydir.transcript, [_refused()])
    rc, out, err = _main(monkeypatch, capsys, {"transcript_path": str(bodydir.transcript)},
                         "--now", _fmt(NOW))
    assert (rc, out) == (2, "")
    assert err.startswith("body-block-stamp: error JSONDecodeError")
    assert path.read_text(encoding="utf-8") == "{broken"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
def test_main_stamps_in_the_box_clock_when_given_none(bodydir, monkeypatch, capsys):
    """No ``--now``: the real clock, and the same naive clock the carrier's ts comes from."""
    with _zone("Asia/Tokyo"):
        path, _ = _carrier(bodydir.dir)
        epoch = int(time.time())
        _write(bodydir.transcript, [_refused(said=epoch - 5, reset=epoch + 2 * HOUR)])
        before = datetime.now().replace(microsecond=0)
        rc, _, _ = _main(monkeypatch, capsys, {"transcript_path": str(bodydir.transcript)})
        after = datetime.now()
        doc = json.loads(path.read_text(encoding="utf-8"))
        want_until = _fmt(datetime.fromtimestamp(epoch + 2 * HOUR))     # read in the same zone
    assert rc == 0
    assert doc["blocked_until"] == want_until
    assert _fmt(before) <= doc["blocked_at"] <= _fmt(after)


# ------------------------------------------------------------------ the hook runs it

def _hook_root(tmp_path: Path):
    """A tmp tree the StopFailure hook can resolve a bound Body in, with that Body's carrier
    last ticked 150 minutes ago."""
    root = tmp_path / "hookroot"
    root.mkdir()
    _copy_core(root)
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    adir = root / "agents" / AGENT
    (adir / "session").mkdir(parents=True)
    (adir / "sessions" / SID).mkdir(parents=True)
    (adir / "local-paths.conf").write_text(
        f"WORLD_PATH={world.as_posix()}\nMETA_PATH={meta.as_posix()}\n", encoding="utf-8")
    (adir / "sessions" / SID / "binding.yaml").write_text(
        f"agent: {AGENT}\nmode: autonomous\n", encoding="utf-8")
    carrier, original = _carrier(adir / "session", ts=_fmt(datetime.now() - timedelta(minutes=150)))
    return root, carrier, original


def _hook_env(tmp_path: Path) -> dict:
    env = os.environ.copy()
    for name in ("MIND_SID", "MIND_AGENT", "RT_DIR", "RUNTIME_DIR", "MIND_API_TOKEN",
                 "MIND_API_PORT"):
        env.pop(name, None)
    env["STORAGE_BACKEND"] = "local"
    env["RT_PORT_FILE"] = str(tmp_path / "no-daemon.port")     # never created: no daemon answers
    return env


def _fire(root: Path, tmp_path: Path, payload: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [BASH, str(root / "core" / "scripts" / "stop-failure-hook.sh")],
        input=json.dumps(payload), capture_output=True, text=True, timeout=120,
        env=_hook_env(tmp_path))


def _live_rows(reset_in: int = 2 * HOUR) -> tuple[list, int]:
    epoch = int(time.time())
    return [_ordinary(epoch - 30), _refused(said=epoch - 5, reset=epoch + reset_in)], epoch + reset_in


def test_the_hook_records_the_reset_on_the_bodys_carrier(tmp_path):
    root, carrier, original = _hook_root(tmp_path)
    rows, reset_epoch = _live_rows()
    transcript = _write(tmp_path / "transcript.jsonl", rows)
    before = datetime.now().replace(microsecond=0)
    proc = _fire(root, tmp_path, {"session_id": SID, "hook_event_name": "StopFailure",
                                  "transcript_path": str(transcript)})
    after = datetime.now()
    assert proc.returncode == 0, proc.stderr
    doc = json.loads(carrier.read_text(encoding="utf-8"))
    assert doc["blocked_until"] == _fmt(datetime.fromtimestamp(reset_epoch))
    assert doc["blocked_kind"] == "five_hour"
    assert _fmt(before) <= doc["blocked_at"] <= _fmt(after)
    assert {k: v for k, v in doc.items() if not k.startswith("blocked_")} == original
    assert "body-block-stamp: stamped" in proc.stderr
    assert "not published (RtError)" in proc.stderr            # no daemon answered, and it said so
    assert CANARY not in carrier.read_text(encoding="utf-8")
    assert [p.name for p in carrier.parent.glob("*.tmp.*")] == []
    marker = (carrier.parent / "crash-marker").read_text(encoding="utf-8").strip()
    assert marker.endswith(f"sid={SID}")                       # the breadcrumb is still written


def test_the_hook_leaves_the_carrier_alone_when_the_turn_was_not_a_refusal(tmp_path):
    root, carrier, _ = _hook_root(tmp_path)
    before = carrier.read_bytes()
    transcript = _write(tmp_path / "transcript.jsonl",
                        [_ordinary(int(time.time()) - 20), _ordinary(int(time.time()) - 10)])
    proc = _fire(root, tmp_path, {"session_id": SID, "transcript_path": str(transcript)})
    assert proc.returncode == 0, proc.stderr
    assert carrier.read_bytes() == before
    assert (carrier.parent / "crash-marker").is_file()


def test_the_hook_survives_a_payload_that_names_no_transcript(tmp_path):
    root, carrier, _ = _hook_root(tmp_path)
    before = carrier.read_bytes()
    proc = _fire(root, tmp_path, {"session_id": SID})
    assert proc.returncode == 0, proc.stderr
    assert carrier.read_bytes() == before
    assert (carrier.parent / "crash-marker").is_file()


def test_the_hook_survives_a_carrier_it_cannot_read(tmp_path):
    """The recorder exits 2 on it; the hook must still finish and keep its other work."""
    root, carrier, _ = _hook_root(tmp_path)
    carrier.write_text("{broken", encoding="utf-8")
    transcript = _write(tmp_path / "transcript.jsonl", _live_rows()[0])
    proc = _fire(root, tmp_path, {"session_id": SID, "transcript_path": str(transcript)})
    assert proc.returncode == 0, proc.stderr
    assert "body-block-stamp: error" in proc.stderr
    assert carrier.read_text(encoding="utf-8") == "{broken"
    assert (carrier.parent / "crash-marker").is_file()


def test_mutation_unwiring_the_recorder_leaves_the_carrier_unstamped(tmp_path):
    """The positive test above would pass for any reason that stamps the carrier; this one shows it
    depends on the hook's own call (rb-5146: the source line is not the proof, the run is)."""
    root, carrier, _ = _hook_root(tmp_path)
    hook = root / "core" / "scripts" / "stop-failure-hook.sh"
    text = hook.read_text(encoding="utf-8")
    call = 'python3 "$CORE_ROOT/scripts/body_block_stamp.py"'
    assert text.count(call) == 1            # the header comment names the script too; the call is one
    hook.write_text(text.replace(call, call.replace("body_block_stamp", "body_block_stamp_absent")),
                    encoding="utf-8")
    transcript = _write(tmp_path / "transcript.jsonl", _live_rows()[0])
    proc = _fire(root, tmp_path, {"session_id": SID, "transcript_path": str(transcript)})
    assert proc.returncode == 0, proc.stderr
    assert "blocked_until" not in json.loads(carrier.read_text(encoding="utf-8"))


# ------------------------------------------------- standing-release gate ()

def _standing_slot(tmp_path: Path, world: Path) -> Path:
    """A world slot that records one call per invocation. Real release posts to the board;
    here the gate's question is only WHETHER the hook spawns it, so the marker is the proof."""
    scripts = world / "scripts"
    scripts.mkdir(exist_ok=True)
    slot = scripts / "body-standing-release.py"
    slot.write_text(
        "import sys, json, os\n"
        "open(os.environ.get('STAND_MARKER', '/tmp/standing-ran'), 'a').write('ran\\n')\n"
        "print(json.dumps({'verdict': 'released', 'standing': 'slot'}))\n"
        "sys.exit(0)\n",
        encoding="utf-8")
    return slot


def _fire_standing(root: Path, tmp_path: Path, reset_in: int, env_extra: dict) -> subprocess.CompletedProcess:
    rows, _ = _live_rows(reset_in=reset_in)
    transcript = _write(tmp_path / "transcript.jsonl", rows)
    env = _hook_env(tmp_path)
    env.update(env_extra)
    return subprocess.run(
        [BASH, str(root / "core" / "scripts" / "stop-failure-hook.sh")],
        input=json.dumps({"session_id": SID, "transcript_path": str(transcript)}),
        capture_output=True, text=True, timeout=120, env=env)


def test_a_far_reset_releases_the_standing_commitments_detached(tmp_path):
    """Reset > PLACE_MINUTES (35) away ends the session for good enough: the hook spawns the
    standing release detached and does not wait for it (the release outlives the hook)."""
    root, carrier, _ = _hook_root(tmp_path)
    world = tmp_path / "world"
    marker = tmp_path / "standing-ran"
    _standing_slot(tmp_path, world)
    proc = _fire_standing(root, tmp_path, reset_in=2 * HOUR,
                          env_extra={"WORLD_DIR": world.as_posix(),
                                     "STAND_MARKER": marker.as_posix()})
    assert proc.returncode == 0, proc.stderr
    assert "reset-epoch=" in proc.stderr                # the machine line the gate greps
    assert json.loads(carrier.read_text(encoding="utf-8"))["blocked_kind"] == "five_hour"
    deadline = datetime.now() + timedelta(seconds=30)
    while datetime.now() < deadline and not marker.exists():
        time.sleep(0.2)
    assert marker.exists(), "the detached standing release never ran"
    assert (root / "agents" / AGENT / "logs" / "standing-release.log").is_file()


def test_a_near_reset_keeps_the_commitments_standing(tmp_path):
    """A short rate limit inside the place window: the Body may answer a billed place after it,
    so the kit stays standing and the release is never spawned."""
    root, carrier, _ = _hook_root(tmp_path)
    world = tmp_path / "world"
    marker = tmp_path / "standing-ran"
    _standing_slot(tmp_path, world)
    proc = _fire_standing(root, tmp_path, reset_in=10 * 60,
                          env_extra={"WORLD_DIR": world.as_posix(),
                                     "STAND_MARKER": marker.as_posix()})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(carrier.read_text(encoding="utf-8"))["blocked_until"]  # stamped as usual
    time.sleep(2)
    assert not marker.exists(), "a 10-minute rate limit must not give the kit back"
    assert not (root / "agents" / AGENT / "logs" / "standing-release.log").exists()


def test_a_rate_limit_row_is_stamped_but_never_releases(tmp_path):
    """The same gate on a rate_limit kind: near reset, standing stays."""
    root, carrier, _ = _hook_root(tmp_path)
    world = tmp_path / "world"
    marker = tmp_path / "standing-ran"
    _standing_slot(tmp_path, world)
    epoch = int(time.time())
    transcript = _write(tmp_path / "transcript.jsonl",
                        [_ordinary(epoch - 30), _refused(said=epoch - 5, reset=epoch + 15 * 60,
                                                          kind="rate_limit")])
    env = _hook_env(tmp_path)
    env.update({"WORLD_DIR": world.as_posix(), "STAND_MARKER": marker.as_posix()})
    proc = subprocess.run(
        [BASH, str(root / "core" / "scripts" / "stop-failure-hook.sh")],
        input=json.dumps({"session_id": SID, "transcript_path": str(transcript)}),
        capture_output=True, text=True, timeout=120, env=env)
    assert proc.returncode == 0, proc.stderr
    time.sleep(2)
    assert not marker.exists(), "a rate-limit block must not give the kit back"


def test_no_slot_world_still_stamps_and_releases_nothing(tmp_path):
    """A world with no standing-release slot: the release leg answers nothing-held and the
    hook's gate is irrelevant — the carrier is still stamped, the hook exits 0, and any
    detached release answers the real answer (nothing-held), not a crash."""
    root, carrier, _ = _hook_root(tmp_path)
    proc = _fire(root, tmp_path, {"session_id": SID,
                                  "transcript_path": str(_write(
                                      tmp_path / "transcript.jsonl", _live_rows()[0]))})
    assert proc.returncode == 0, proc.stderr
    assert "reset-epoch=" in proc.stderr
    assert json.loads(carrier.read_text(encoding="utf-8"))["blocked_until"]
    # The gate may spawn even without a slot (the reset IS far away); the release answers
    # nothing-held/no-slot and exits 0. What must NOT happen is a crash in the log.
    deadline = datetime.now() + timedelta(seconds=30)
    log = root / "agents" / AGENT / "logs" / "standing-release.log"
    text = ""
    while datetime.now() < deadline:
        if log.exists():
            text = log.read_text(encoding="utf-8").strip()
            if text:
                break
        time.sleep(0.2)
    if text:
        assert "no-slot" in text and "nothing-held" in text, text
        assert "error" not in text
