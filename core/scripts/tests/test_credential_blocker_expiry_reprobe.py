#!/usr/bin/env python3
""" - an expired credentials-required blocker_ref must trigger a live
re-probe, not a silent lapse.

THE GAP. A credentials-required blocker_ref asserts a probe result ("every
credential source I could resolve was denied") and carries a 120h expires_at.
The expiry was the only thing that ever reopened the claim, and every reader of
an expired ref took the lapse itself as the verdict: a clock, not a measurement
(guard-2620). credential-defer-recheck.py now re-probes the env key the ref
names when the clock runs out.

WHAT IS PINNED, one group per verification outcome the goal names:
  1. an expired credentials-required ref triggers the probe, and one the probe
     cannot test is REPORTED (unprobeable), never silently lapsed;
  2. a probe that now PASSES clears the ref, restores the goal to pending with
     the status written BEFORE the ref, and posts a correction carrying the
     probe evidence;
  3. a probe that still FAILS re-stamps created_at/expires_at, keeps the first
     assertion in first_created_at and the evidence in why, and leaves the goal
     blocked;
  4. a probe fault, an unregistered key or a refused write changes nothing the
     next sweep cannot retry, and raises nothing;
  5. every other blocker type, an unexpired ref and a goal outside the live
     statuses are untouched.

STUBBING SEAM, and what it EXCLUDES (guard-1462). main() runs for real. The
daemon write (_rt.aspirations_update_goal), the board post and the probe's
subprocess calls are stubbed, so these tests prove the SWEEP's decisions and
write ORDER. They cannot prove that the daemon accepts the write, nor that
board-post.sh posts. The first is narrowed by test_restamp_payload_passes_the_
real_validator, which feeds the payload to the REAL validator the daemon runs.

ANTI-VACUITY (guard-1220). test_the_four_outcomes_do_not_collapse drives one
goal through all four probe verdicts and asserts four DISTINCT dispositions: a
path that answered identically for all of them would pass every single case
above while being useless.

CONSUMER SEAM (guard-6374). A key the sweep emits is not wired until the consumer's own
predicate reads it. The battery that applies this lane classifies its output by an
allowlist (_FINDS), so test_the_deferrable_battery_reads_the_keys_the_sweep_writes
feeds the lane's real output for each outcome through the battery's real _judge and
asserts the finding it prints, and asserts silence for an unprobeable ref and for a
sweep with nothing expired. test_the_new_result_keys_are_exactly_the_documented_set
pins the contract on the quiet path, where a consumer reading a key unconditionally
would otherwise meet its absence first (guard-3948).

Run: py -3 -m pytest core/scripts/tests/test_credential_blocker_expiry_reprobe.py -v
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from gates.blocker_ref import BLOCKER_REF_TTL_HOURS, BLOCKER_REF_TYPES, validate  # noqa: E402


def _load():
    spec = importlib.util.spec_from_file_location(
        "credential_blocker_expiry_reprobe_module",
        SCRIPT_DIR / "credential-defer-recheck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load()
KEY = "SERVICE_API_KEY"
NOW = dt.datetime.now()


def _iso(hours: float) -> str:
    return (NOW + dt.timedelta(hours=hours)).isoformat(timespec="seconds")


def _ref(type_="credentials-required", expires_h=-5, **extra):
    ref = {"type": type_, "external_id": f"credential {KEY}", "state_hash": None,
           "created_at": _iso(-125), "expires_at": _iso(expires_h)}
    ref.update(extra)
    return ref


def _goal(gid="g-900-1", status="blocked", ref="__default__", **extra):
    goal = {"id": gid, "status": status, "_source": "world",
            "blocker_ref": _ref() if ref == "__default__" else ref}
    goal.update(extra)
    return goal


class Rig:
    """Everything main() touches outside its own logic, recorded."""

    def __init__(self, monkeypatch, capsys, goals, *, probe=("absent", "probe detail"),
                 board=(True, "posted"), fail_on=()):
        self.writes, self.posts, self.probes = [], [], []
        self.capsys, self.monkeypatch = capsys, monkeypatch

        def update(goal_id, field, value, source="world"):
            self.writes.append((goal_id, field, value, source))
            if field in fail_on:
                raise M._rt.RtError("refused", status=409, body='{"error":"refused"}')
            return {"ok": True}

        def probe_fn(key):
            self.probes.append(key)
            return probe(key) if callable(probe) else probe

        def post(body, tags):
            self.posts.append((body, tags))
            return board

        monkeypatch.setattr(M._rt, "aspirations_update_goal", update)
        monkeypatch.setattr(M, "_probe_env_key_state", probe_fn)
        monkeypatch.setattr(M, "_post_board", post)
        monkeypatch.setattr(M, "_read_goals",
                            lambda source: list(goals) if source == "world" else [])

    def run(self, *flags, metrics=""):
        argv = ["credential-defer-recheck.py", "--metrics-log", metrics, *flags]
        self.monkeypatch.setattr(sys, "argv", argv)
        self.capsys.readouterr()
        M.main()
        return json.loads(self.capsys.readouterr().out)


# -- outcome 2: probe passes -> clear, restore, correct ----------------------

def test_present_key_clears_the_ref_restores_pending_and_posts_the_evidence(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal()], probe=("present", "env-read has returned true"))
    out = rig.run("--apply")
    assert rig.writes == [("g-900-1", "status", "pending", "world"),
                          ("g-900-1", "blocker_ref", None, "world")]
    assert (out["blockers_expired"], out["blockers_cleared"], out["blockers_write_failed"]) == (1, 1, 0)
    assert len(rig.posts) == 1
    body, tags = rig.posts[0]
    assert "g-900-1" in tags and M.BOARD_TAG in tags
    assert KEY in body and "env-read has returned true" in body
    assert "presence only" in body, "the correction must say it re-tests presence, not validity"


def test_clear_writes_status_before_the_ref(monkeypatch, capsys):
    """The reverse order can strand a goal blocked with no ref and no blocked_by."""
    rig = Rig(monkeypatch, capsys, [_goal()], probe=("present", "d"))
    rig.run("--apply")
    assert [w[1] for w in rig.writes] == ["status", "blocker_ref"]


def test_goal_still_blocked_by_a_dependency_keeps_its_status(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal(blocked_by=["g-1-1"])], probe=("present", "d"))
    rig.run("--apply")
    assert rig.writes == [("g-900-1", "blocker_ref", None, "world")]


@pytest.mark.parametrize("status", ["pending", "in-progress"])
def test_a_goal_that_is_not_blocked_only_loses_its_ref(monkeypatch, capsys, status):
    rig = Rig(monkeypatch, capsys, [_goal(status=status)], probe=("present", "d"))
    rig.run("--apply")
    assert rig.writes == [("g-900-1", "blocker_ref", None, "world")]


def test_board_failure_is_counted_and_does_not_undo_the_clear(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal()], probe=("present", "d"), board=(False, "board-post rc=1"))
    out = rig.run("--apply")
    assert (out["blockers_cleared"], out["blockers_board_failed"]) == (1, 1)
    assert out["blocker_details"][0]["board_error"] == "board-post rc=1"


# -- outcome 3: probe still denied -> re-stamp ------------------------------

def test_still_denied_restamps_with_a_fresh_clock_and_keeps_the_goal_blocked(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal(ref=_ref(why="credential sources denied"))],
              probe=("absent", "env-read has returned false for a registered key"))
    out = rig.run("--apply")
    assert len(rig.writes) == 1, "a still-denied ref must not touch status"
    gid, field, payload, _ = rig.writes[0]
    assert (gid, field) == ("g-900-1", "blocker_ref")
    assert "created_at" not in payload and "expires_at" not in payload, \
        "the daemon's validator stamps the fresh clock; the payload must not carry the old one"
    assert payload["first_created_at"] == _iso(-125)
    assert payload["type"] == "credentials-required" and payload["external_id"] == f"credential {KEY}"
    assert payload["why"].startswith("credential sources denied [re-verified ")
    assert KEY in payload["why"] and "still denied" in payload["why"]
    assert rig.posts == [], "a re-stamp posts nothing: one post per blocker per TTL would be spam"
    assert (out["blockers_restamped"], out["blockers_cleared"]) == (1, 0)


def test_repeated_restamps_keep_the_first_assertion_and_one_note(monkeypatch, capsys):
    """Blocker age means last-verified, but first-asserted must survive."""
    rig = Rig(monkeypatch, capsys, [_goal()], probe=("absent", "d"))
    rig.run("--apply")
    first_payload = rig.writes[0][2]
    second = dict(first_payload, created_at=_iso(-125), expires_at=_iso(-1))
    rig2 = Rig(monkeypatch, capsys, [_goal(ref=second)], probe=("absent", "d"))
    rig2.run("--apply")
    again = rig2.writes[0][2]
    assert again["first_created_at"] == _iso(-125)
    assert again["why"].count("[re-verified") == 1, "the note is replaced, never stacked"


def test_restamp_payload_passes_the_real_validator_and_is_no_longer_expired(monkeypatch, capsys):
    """The seam the stubs exclude: the daemon runs gates.blocker_ref.validate()."""
    rig = Rig(monkeypatch, capsys, [_goal(ref=_ref(why="denied", state_hash="h1"))],
              probe=("absent", "d"))
    rig.run("--apply")
    ok, stored = validate(rig.writes[0][2])
    assert ok, stored
    assert stored["type"] == "credentials-required" and stored["state_hash"] == "h1"
    assert stored["first_created_at"] == _iso(-125)
    ttl = BLOCKER_REF_TTL_HOURS["credentials-required"]
    expires = dt.datetime.fromisoformat(stored["expires_at"])
    assert abs((expires - dt.datetime.now()).total_seconds() / 3600 - ttl) < 0.1
    assert M._expired_credential_ref({"status": "blocked", "blocker_ref": stored},
                                     dt.datetime.now()) is None, \
        "a re-stamped ref must not be picked up again on the next sweep"


# -- outcome 4: nothing is wedged ---------------------------------------------

def test_probe_error_changes_nothing(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal()], probe=("error", "env-read probe raised TimeoutExpired"))
    out = rig.run("--apply")
    assert rig.writes == [] and rig.posts == []
    assert (out["blockers_probe_error"], out["blockers_restamped"], out["blockers_cleared"]) == (1, 0, 0)


def test_unregistered_key_is_unprobeable_and_changes_nothing(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal()], probe=("unregistered", "key is not in the env registry"))
    out = rig.run("--apply")
    assert rig.writes == [] and rig.posts == []
    assert out["blockers_unprobeable"] == 1


def test_a_ref_that_names_no_key_is_reported_and_never_probed(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal(ref=_ref(external_id="svc:g-900-1"))])
    out = rig.run("--apply")
    assert rig.probes == [] and rig.writes == [] and rig.posts == []
    assert out["blockers_unprobeable"] == 1 and out["blockers_expired"] == 1
    assert out["blocker_details"][0]["outcome"] == "unprobeable"


def test_the_key_comes_from_the_ref_or_defer_reason_never_the_description(monkeypatch, capsys):
    goal = _goal(ref=_ref(external_id="svc:g-900-1"),
                 description=f"credential {KEY} is needed", title=f"needs credential {KEY}")
    rig = Rig(monkeypatch, capsys, [goal])
    rig.run("--apply")
    assert rig.probes == []


def test_status_write_refused_leaves_the_ref_in_place_and_reports(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal()], probe=("present", "d"), fail_on=("status",))
    out = rig.run("--apply")
    assert [w[1] for w in rig.writes] == ["status"], "the ref must not be cleared after a refused status"
    assert (out["blockers_write_failed"], out["blockers_cleared"]) == (1, 0)
    assert rig.posts == [], "no correction for a clear that did not happen"
    assert "refused" in out["blocker_details"][0]["write_error"]


def test_ref_clear_refused_after_the_restore_is_reported_and_retried_next_sweep(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal()], probe=("present", "d"), fail_on=("blocker_ref",))
    out = rig.run("--apply")
    assert [w[1] for w in rig.writes] == ["status", "blocker_ref"]
    assert (out["blockers_write_failed"], out["blockers_cleared"]) == (1, 0)
    assert "status->pending" in out["blocker_details"][0]["write_error"]
    # What the store holds now: pending, still carrying the expired ref.
    retry = Rig(monkeypatch, capsys, [_goal(status="pending")], probe=("present", "d"))
    assert retry.run("--apply")["blockers_cleared"] == 1
    assert retry.writes == [("g-900-1", "blocker_ref", None, "world")]


def test_restamp_write_refused_is_reported_and_the_sweep_continues(monkeypatch, capsys):
    goals = [_goal("g-900-1"), _goal("g-900-2")]
    rig = Rig(monkeypatch, capsys, goals, probe=("absent", "d"), fail_on=("blocker_ref",))
    out = rig.run("--apply")
    assert [w[0] for w in rig.writes] == ["g-900-1", "g-900-2"]
    assert (out["blockers_write_failed"], out["blockers_restamped"]) == (2, 0)


def test_the_four_outcomes_do_not_collapse(monkeypatch, capsys):
    """One goal, four probe verdicts, four distinct dispositions (guard-1220)."""
    seen = {}
    for verdict in ("present", "absent", "unregistered", "error"):
        rig = Rig(monkeypatch, capsys, [_goal()], probe=(verdict, "d"))
        out = rig.run("--apply")
        seen[verdict] = (tuple(w[1] for w in rig.writes), len(rig.posts),
                         out["blockers_cleared"], out["blockers_restamped"],
                         out["blockers_unprobeable"], out["blockers_probe_error"])
    assert len(set(seen.values())) == 4, seen


# -- outcome 5: nothing else is touched ---------------------------------------

@pytest.mark.parametrize("type_", [t for t in BLOCKER_REF_TYPES if t != "credentials-required"])
def test_every_other_blocker_type_keeps_its_expiry_semantics(monkeypatch, capsys, type_):
    rig = Rig(monkeypatch, capsys, [_goal(ref=_ref(type_=type_))], probe=("present", "d"))
    out = rig.run("--apply")
    assert rig.probes == [] and rig.writes == [] and rig.posts == []
    assert out["blockers_expired"] == 0


def test_an_unexpired_credentials_ref_is_untouched(monkeypatch, capsys):
    rig = Rig(monkeypatch, capsys, [_goal(ref=_ref(expires_h=+40))], probe=("present", "d"))
    out = rig.run("--apply")
    assert rig.probes == [] and rig.writes == [] and out["blockers_expired"] == 0


@pytest.mark.parametrize("status", ["completed", "skipped", "expired", "superseded", "decomposed"])
def test_a_goal_outside_the_live_statuses_is_untouched(monkeypatch, capsys, status):
    rig = Rig(monkeypatch, capsys, [_goal(status=status)], probe=("present", "d"))
    out = rig.run("--apply")
    assert rig.probes == [] and rig.writes == [] and out["blockers_expired"] == 0


@pytest.mark.parametrize("ref", [
    f"credential {KEY}",                                    # bare-string ref
    {"external_id": f"credential {KEY}", "expires_at": _iso(-5)},   # no type
    _ref(expires_at="not-a-date"),                          # unparseable expiry
    {k: v for k, v in _ref().items() if k != "expires_at"},  # no expiry
    None,
])
def test_malformed_or_absent_refs_are_ignored_not_raised(monkeypatch, capsys, ref):
    rig = Rig(monkeypatch, capsys, [_goal(ref=ref)], probe=("present", "d"))
    out = rig.run("--apply")
    assert rig.probes == [] and rig.writes == [] and out["blockers_expired"] == 0


def test_dry_run_probes_but_writes_and_posts_nothing(monkeypatch, capsys):
    goals = [_goal("g-900-1"), _goal("g-900-2")]
    rig = Rig(monkeypatch, capsys, goals,
              probe=lambda key: ("present", "d") if not rig.probes[1:] else ("absent", "d"))
    out = rig.run()
    assert rig.writes == [] and rig.posts == []
    assert len(rig.probes) == 2
    assert out["would_clear_blockers"] == ["g-900-1"] and out["would_restamp_blockers"] == ["g-900-2"]
    assert (out["blockers_cleared"], out["blockers_restamped"]) == (0, 0)


def test_the_defer_lane_is_unchanged(monkeypatch, capsys):
    """A human_blocked: defer whose key is present still clears, via its own path."""
    goal = {"id": "g-900-9", "status": "pending", "_source": "world",
            "defer_reason": f"human_blocked: credential {KEY} missing",
            "defer_reason_set_at": _iso(-30)}
    rig = Rig(monkeypatch, capsys, [goal])
    cleared = []
    monkeypatch.setattr(M, "_probe_env_key", lambda key: True)
    monkeypatch.setattr(M, "_clear_defer", lambda source, gid: cleared.append(gid) or True)
    out = rig.run("--apply")
    assert cleared == ["g-900-9"] and out["cleared"] == 1
    assert out["blockers_expired"] == 0 and rig.writes == []


def test_metrics_record_the_enumeration_and_the_run_summary_counts(monkeypatch, capsys, tmp_path):
    log = tmp_path / "metrics.jsonl"
    rig = Rig(monkeypatch, capsys, [_goal("g-900-1"), _goal("g-900-2")],
              probe=lambda key: ("present", "d") if not rig.probes[1:] else ("absent", "d"))
    rig.run("--apply", metrics=str(log))
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    reprobes = {r["goal_id"]: r for r in rows if r["type"] == "blocker_expiry_reprobe"}
    assert reprobes["g-900-1"]["outcome"] == "cleared"
    assert reprobes["g-900-2"]["outcome"] == "restamped"
    assert reprobes["g-900-2"]["credential_source_enumeration"] == [
        {"source": "env-read", "identity": KEY, "probed": True, "denied": True}]
    assert all("ts" in r for r in rows), "store-hygiene rotates this log on ts"
    summary = [r for r in rows if r["type"] == "run_summary"][0]
    assert (summary["blockers_expired"], summary["blockers_cleared"],
            summary["blockers_restamped"]) == (2, 1, 1)


# -- the probe itself: absent needs three readings ----------------------------

def _fake_run(has=(0, "true\n"), status=(0, None), raises=None):
    """Stand in for subprocess.run over env-read.sh has/status."""
    rows = [{"key": KEY, "present": False}, {"key": "OTHER_TOKEN", "present": True}]
    status = (status[0], json.dumps(rows) if status[1] is None else status[1])

    def run(argv, **kwargs):
        if raises:
            raise raises
        code, out = has if argv[-2] == "has" else status
        return types.SimpleNamespace(returncode=code, stdout=out, stderr="")
    return run


def _probe(monkeypatch, **kw):
    monkeypatch.setattr(M.subprocess, "run", _fake_run(**kw))
    return M._probe_env_key_state(KEY)[0]


def test_probe_present(monkeypatch):
    assert _probe(monkeypatch, has=(0, "true\n")) == "present"


def test_probe_present_reads_the_last_line_not_the_first(monkeypatch):
    assert _probe(monkeypatch, has=(0, "profile loaded\ntrue\n")) == "present"


def test_probe_absent_needs_the_false_verdict_and_both_controls(monkeypatch):
    assert _probe(monkeypatch, has=(1, "false\n")) == "absent"


def test_a_dead_interpreter_reads_as_error_not_absent(monkeypatch):
    for has in ((127, ""), (49, ""), (1, ""), (1, "Traceback ...\n"), (0, "false\n")):
        assert _probe(monkeypatch, has=has) == "error", has


def test_an_unread_env_file_reads_as_error_not_absent(monkeypatch):
    """Every key false means the file was not found, which says nothing about this key."""
    all_false = json.dumps([{"key": KEY, "present": False}, {"key": "B_TOKEN", "present": False}])
    assert _probe(monkeypatch, has=(1, "false\n"), status=(0, all_false)) == "error"


def test_a_failed_or_garbled_status_control_reads_as_error(monkeypatch):
    assert _probe(monkeypatch, has=(1, "false\n"), status=(1, "")) == "error"
    assert _probe(monkeypatch, has=(1, "false\n"), status=(0, "not json")) == "error"


def test_a_token_that_is_not_a_registered_key_is_unregistered_not_absent(monkeypatch):
    other = json.dumps([{"key": "OTHER_TOKEN", "present": True}])
    assert _probe(monkeypatch, has=(1, "false\n"), status=(0, other)) == "unregistered"


def test_a_probe_timeout_reads_as_error(monkeypatch):
    assert _probe(monkeypatch, raises=subprocess.TimeoutExpired("env-read.sh", 10)) == "error"


# -- the CONSUMER seam: the deferrable battery must READ the keys the sweep writes ------

def _load_battery():
    spec = importlib.util.spec_from_file_location(
        "credential_blocker_expiry_battery_module",
        SCRIPT_DIR / "precheck-deferrable-battery.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DB = _load_battery()
LANE = {lane["name"]: lane for lane in DB.LANES}["credential-defer-recheck"]

# (id, goals, Rig kwargs, flags, the finding the battery must print; None = it must stay silent)
_BATTERY_CASES = [
    ("cleared", [_goal()], {"probe": ("present", "d")}, ("--apply",), "blockers_cleared=1"),
    ("restamped", [_goal()], {"probe": ("absent", "d")}, ("--apply",), "blockers_restamped=1"),
    ("would-clear", [_goal()], {"probe": ("present", "d")}, (), "would_clear_blockers=1"),
    ("would-restamp", [_goal()], {"probe": ("absent", "d")}, (), "would_restamp_blockers=1"),
    ("probe-error", [_goal()], {"probe": ("error", "d")}, ("--apply",), "blockers_probe_error=1"),
    ("write-failed", [_goal()], {"probe": ("present", "d"), "fail_on": ("status",)},
     ("--apply",), "blockers_write_failed=1"),
    ("board-failed", [_goal()], {"probe": ("present", "d"), "board": (False, "down")},
     ("--apply",), "blockers_board_failed=1"),
    ("unprobeable-is-not-a-find", [_goal(ref=_ref(external_id="svc:opaque"))], {}, ("--apply",), None),
    ("nothing-expired", [_goal(ref=_ref(expires_h=50))], {}, ("--apply",), None),
]


@pytest.mark.parametrize("goals,rig_kw,flags,finding", [c[1:] for c in _BATTERY_CASES],
                         ids=[c[0] for c in _BATTERY_CASES])
def test_the_deferrable_battery_reads_the_keys_the_sweep_writes(
        monkeypatch, capsys, goals, rig_kw, flags, finding):
    """The lane's REAL output goes through the battery's REAL _judge. Silence is asserted as
    hard as a find, so an allowlist that flagged everything would fail here too."""
    out = Rig(monkeypatch, capsys, goals, **rig_kw).run(*flags)
    verdict = DB._judge(LANE, {"rc": 0, "out": json.dumps(out), "err": None, "stderr": ""})
    assert verdict["kind"] == "ok", verdict
    if finding is None:
        assert verdict["detail"] == [] and verdict["fp"] is None, verdict
    else:
        assert finding in verdict["detail"], verdict


def test_the_new_result_keys_are_exactly_the_documented_set(monkeypatch, capsys):
    """An empty store is the quiet path every consumer meets first; the keys must exist there."""
    out = Rig(monkeypatch, capsys, []).run()
    new = {k for k in out if k.startswith("blockers_") or k.endswith("_blockers") or k == "blocker_details"}
    assert new == {"blockers_expired", "blockers_cleared", "blockers_restamped", "blockers_unprobeable",
                   "blockers_probe_error", "blockers_write_failed", "blockers_board_failed",
                   "would_clear_blockers", "would_restamp_blockers", "blocker_details"}
