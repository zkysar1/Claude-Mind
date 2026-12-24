"""stranded-claim-sweep: a host record that a holder's run ENDED releases its claims ().

A killed Start keeps its goal claims. The per-agent execution diary carries no
session id, so the next Start's own rows read as activity on them and the sweep
answered possible-displacement, releasing nothing. The host writes one record per
run: `.run-stop-reason` (first line: the id of the run that ended) and, after
the next Start, `.run-stop-reason.prev-<stamp>`; `.current-session` names the
newest Start. Each behaviour below has a positive and a negative control.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from test_stranded_claim_sweep import (  # noqa: E402,F401  (the harness is shared)
    tmp_agent, _import_and_patch_rt, _patch_agent_dir, _patch_no_bg, _run_main,
    _stub_subprocess, _claimed_goal_fixture, _write_diary_entry,
)

GOAL = "g-test-run-end"
DEAD = "2222-killed-session"
LIVE = "3333-running-session"
ME = "1111-this-session"
APPLY = ["--apply", "--stale-minutes", "5", "--foreign-sid-grace-minutes", "120",
         "--carrier-fresh-minutes", "15"]


def _stamp(root: Path, name: str, lines, minutes_ago: float) -> Path:
    p = root / name
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    t = (dt.datetime.now() - dt.timedelta(minutes=minutes_ago)).timestamp()
    os.utime(p, (t, t))
    return p


def _setup(monkeypatch, tmp_agent, tmp_path, *, claim_age=30.0, claim_sid=DEAD):
    _, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    _stub_subprocess(monkeypatch, mod)
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(mod, "PROJECT_ROOT", root)
    monkeypatch.setenv("MIND_SID", ME)
    claimed_at = (dt.datetime.now() - dt.timedelta(minutes=claim_age)).replace(microsecond=0)
    _claimed_goal_fixture(fake, GOAL, claimed_at, sid=claim_sid)
    fake.set_team_in_flight(None)
    # the NEXT Start's own diary rows after the claim: what hid the dead claim
    _write_diary_entry(diary, GOAL, (claimed_at + dt.timedelta(minutes=5)).isoformat())
    return mod, fake, root, claimed_at


def _releases(fake):
    return [c for c in fake.calls if c["path"] == "/v1/aspirations/release"]


def test_a_killed_start_is_released_though_the_next_start_wrote_diary_rows(
        tmp_agent, monkeypatch, capsys, tmp_path):
    mod, fake, root, _ = _setup(monkeypatch, tmp_agent, tmp_path)
    _stamp(root, ".run-stop-reason", [DEAD, "duration_cap", "env"], 10)
    _stamp(root, ".current-session", [ME], 1)
    summary = _run_main(mod, APPLY, capsys)
    assert summary["possible_displacement"] == 0
    assert summary["holder_run_ended"] == 1
    assert summary["released"] == 1
    assert len(_releases(fake)) == 1
    rec = summary["stranded"][0]
    assert rec["holder_run_ended"]["verdict"] == "ended"
    assert rec["holder_run_ended"]["reason"] == "duration_cap"


def test_the_record_moved_aside_by_the_next_start_still_proves_the_end(
        tmp_agent, monkeypatch, capsys, tmp_path):
    """After the next Start the record is `.run-stop-reason.prev-<stamp>` and the
    live name holds the newer run's id."""
    mod, fake, root, _ = _setup(monkeypatch, tmp_agent, tmp_path)
    _stamp(root, ".run-stop-reason.prev-20261224T085209Z", [DEAD, "mind_stopped", "env"], 10)
    _stamp(root, ".run-stop-reason", ["9999-some-older-run", "mind_stopped", "env"], 40)
    summary = _run_main(mod, APPLY, capsys)
    assert summary["released"] == 1 and len(_releases(fake)) == 1


def test_a_live_holder_with_no_stop_record_is_left_alone(
        tmp_agent, monkeypatch, capsys, tmp_path):
    """Control: the same claim and the same diary rows, but the host names the
    holder as the current session and no record says it ended."""
    mod, fake, root, _ = _setup(monkeypatch, tmp_agent, tmp_path, claim_sid=LIVE)
    _stamp(root, ".current-session", [LIVE], 1)
    _stamp(root, ".run-stop-reason", [DEAD, "mind_stopped", "env"], 10)
    summary = _run_main(mod, APPLY, capsys)
    assert summary["holder_run_ended"] == 0
    assert summary["possible_displacement"] == 1
    assert _releases(fake) == []


def test_a_stop_record_older_than_the_claim_proves_nothing(
        tmp_agent, monkeypatch, capsys, tmp_path):
    mod, fake, root, _ = _setup(monkeypatch, tmp_agent, tmp_path, claim_age=30.0)
    _stamp(root, ".run-stop-reason", [DEAD, "mind_stopped", "env"], 90)  # before the claim
    summary = _run_main(mod, APPLY, capsys)
    assert summary["holder_run_ended"] == 0
    assert _releases(fake) == []


def test_no_workspace_records_changes_nothing(tmp_agent, monkeypatch, capsys, tmp_path):
    mod, fake, root, _ = _setup(monkeypatch, tmp_agent, tmp_path)
    summary = _run_main(mod, APPLY, capsys)
    assert summary["holder_run_ended"] == 0
    assert _releases(fake) == []


def test_a_stop_finished_by_a_new_session_gives_the_old_claims_back(
        tmp_agent, monkeypatch, capsys, tmp_path):
    """The interrupted-stop case: a new session finishes the stop (resume) while the
    session that began it is over; its record names the old session."""
    mod, fake, root, _ = _setup(monkeypatch, tmp_agent, tmp_path)
    _stamp(root, ".run-stop-reason", [DEAD, "mind_stopped", "env"], 3)
    _stamp(root, ".current-session", [ME], 2)
    summary = _run_main(mod, APPLY, capsys)
    assert summary["released"] == 1


def test_verdicts_directly(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "sweep_run_end_ut", Path(__file__).resolve().parents[1] / "stranded-claim-sweep.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    claimed = dt.datetime.now() - dt.timedelta(minutes=30)
    assert m._holder_run_end_verdict("", claimed, tmp_path)["verdict"] == "no-record"
    _stamp(tmp_path, ".current-session", [LIVE], 1)
    assert m._holder_run_end_verdict(LIVE, claimed, tmp_path)["verdict"] == "alive"
    _stamp(tmp_path, ".run-stop-reason", [DEAD, "Bad Reason!", "env"], 5)
    v = m._holder_run_end_verdict(DEAD, claimed, tmp_path)
    assert v["verdict"] == "ended" and v["reason"] == ""
    assert m._holder_run_end_verdict(LIVE, claimed, tmp_path)["verdict"] == "alive"
