"""stranded-claim-sweep: a worker Body's progress is read from its OWN diary carrier
(g-115-16300), and a split agent-wide diary is reported.

From a box without the runner claim, a worker Body's diary rows never reach the
store's agent-wide diary (the fence refuses that box's push), so the diary rungs
could miss the Body whose progress they judged. Before a release the sweep now
reads world/body-diaries/<agent>/<claimed_by_sid>.jsonl: a row newer than both
claimed_at and the foreign-session grace keeps the claim. Each behaviour has a
positive and a negative control.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from test_stranded_claim_sweep import (  # noqa: E402,F401  (the harness is shared)
    tmp_agent, _import_and_patch_rt, _patch_agent_dir, _patch_no_bg, _run_main,
    _stub_subprocess, _claimed_goal_fixture,
)

GOAL = "g-test-diary-carrier"
PEER = "2222-peer-session"
OTHER = "3333-other-session"
ME = "1111-this-session"
APPLY = ["--apply", "--stale-minutes", "5", "--foreign-sid-grace-minutes", "120",
         "--carrier-fresh-minutes", "15"]
DRY = APPLY[1:]


def _ago(minutes: float) -> str:
    return (dt.datetime.now() - dt.timedelta(minutes=minutes)).replace(
        microsecond=0).isoformat()


def _row(minutes_ago: float, *, goal: str = GOAL, content: str = "milestone") -> str:
    return json.dumps({"entry_type": "observation", "timestamp": _ago(minutes_ago),
                       "goal_id": goal, "content": content, "body_sid": PEER})


def _carrier(agent_dir: Path, sid: str, rows: list) -> Path:
    """The tmp world the tmp_agent fixture points _paths.WORLD_DIR at."""
    path = (agent_dir.parent.parent / "world" / "body-diaries" / agent_dir.name
            / f"{sid}.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(r + "\n" for r in rows), encoding="utf-8")
    return path


def _setup(monkeypatch, tmp_agent, *, claim_age=200.0, claim_sid=PEER):
    _, agent_dir, _ = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    _stub_subprocess(monkeypatch, mod)
    monkeypatch.setenv("MIND_SID", ME)
    claimed_at = (dt.datetime.now() - dt.timedelta(minutes=claim_age)).replace(
        microsecond=0)
    _claimed_goal_fixture(fake, GOAL, claimed_at, sid=claim_sid)
    fake.set_team_in_flight(None)
    return mod, fake


def _releases(fake):
    return [c for c in fake.calls if c["path"] == "/v1/aspirations/release"]


def test_a_holder_carrier_row_within_the_grace_keeps_the_claim(
        tmp_agent, monkeypatch, capsys):
    """The 2026-11-27 shape: the holder's heartbeat is stale and the agent-wide
    diary holds nothing for the goal, but its own carrier has a 100-minute-old
    milestone row. Before g-115-16300 this claim was released."""
    _, agent_dir, _ = tmp_agent
    mod, fake = _setup(monkeypatch, tmp_agent)
    row = _row(100)
    _carrier(agent_dir, PEER, [_row(150), row])

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 0 and _releases(fake) == []
    assert (summary["holder_carrier_diary_checks"],
            summary["kept_holder_diary_carrier"]) == (1, 1)
    rec = summary["stranded"][0]
    assert rec["verdict"] == "kept"
    assert f"world/body-diaries/{agent_dir.name}/{PEER}.jsonl" in rec["reason"]
    assert json.loads(row)["timestamp"] in rec["reason"]
    assert rec["holder_diary_carrier"]["provenance"] == "authoritative"


@pytest.mark.parametrize("case", [
    "no-carrier", "row-older-than-the-grace", "only-the-claim-breadcrumb",
    "another-sids-carrier", "a-row-for-another-goal",
])
def test_a_carrier_with_no_row_that_counts_still_releases(
        tmp_agent, monkeypatch, capsys, case):
    """NEGATIVE CONTROLS. Carriers are never trimmed, so only a row inside the
    grace, from the claim's own sid, about this goal, other than the claim's
    breadcrumb, may keep."""
    _, agent_dir, _ = tmp_agent
    mod, fake = _setup(monkeypatch, tmp_agent)
    if case == "row-older-than-the-grace":
        _carrier(agent_dir, PEER, [_row(150)])
    elif case == "only-the-claim-breadcrumb":
        _carrier(agent_dir, PEER,
                 [_row(10, content=f"{mod.CLAIM_BREADCRUMB_MARKER} (breadcrumb)")])
    elif case == "another-sids-carrier":
        _carrier(agent_dir, OTHER, [_row(10)])
    elif case == "a-row-for-another-goal":
        _carrier(agent_dir, PEER, [_row(10, goal="g-test-other")])

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 1 and len(_releases(fake)) == 1, case
    assert summary["holder_carrier_diary_checks"] == 1
    assert summary["kept_holder_diary_carrier"] == 0
    assert summary["stranded"][0]["holder_diary_carrier"]["hit"] is False


@pytest.mark.parametrize("row_age, released", [(40, 1), (20, 0)],
                         ids=["row-before-the-claim", "row-after-the-claim"])
def test_the_claim_time_bounds_the_carrier_too(
        tmp_agent, monkeypatch, capsys, row_age, released):
    """A row older than the claim belongs to an earlier hold of the same goal.
    Own-session claim, 30m old: past the stale threshold, so it reaches the rung."""
    _, agent_dir, _ = tmp_agent
    mod, fake = _setup(monkeypatch, tmp_agent, claim_age=30, claim_sid=ME)
    _carrier(agent_dir, ME, [_row(row_age)])

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == released and len(_releases(fake)) == released
    assert summary["kept_holder_diary_carrier"] == 1 - released


def test_a_claim_with_no_sid_reads_no_carrier(tmp_agent, monkeypatch, capsys):
    _, agent_dir, _ = tmp_agent
    mod, fake = _setup(monkeypatch, tmp_agent, claim_sid=None)
    _carrier(agent_dir, PEER, [_row(10)])

    summary = _run_main(mod, APPLY, capsys)

    assert summary["released"] == 1
    assert summary["holder_carrier_diary_checks"] == 0


def test_the_carrier_is_read_from_the_store_of_record(tmp_agent, monkeypatch, capsys):
    """The cross-box property: the row exists ONLY in the store. A local-mirror
    read would find no file here and release the claim."""
    import storage_backend

    _, agent_dir, _ = tmp_agent
    mod, fake = _setup(monkeypatch, tmp_agent)
    key = (agent_dir.parent.parent / "world" / "body-diaries" / agent_dir.name
           / f"{PEER}.jsonl").resolve()
    seen = []

    class _StoreOnly:
        def read_authoritative_bytes(self, path):
            seen.append(Path(path))
            if Path(path) == key:
                return (_row(30) + "\n").encode()
            raise FileNotFoundError(path)

    monkeypatch.setattr(storage_backend, "get_backend", lambda: _StoreOnly())

    summary = _run_main(mod, APPLY, capsys)

    assert not key.exists(), "precondition: no local copy of the carrier"
    assert key in seen and key.is_absolute()
    assert summary["released"] == 0 and summary["kept_holder_diary_carrier"] == 1


# --- the split agent-wide diary --------------------------------------------------


def _run_capturing(mod, argv, capsys):
    old = sys.argv
    sys.argv = ["stranded-claim-sweep.py", *argv]
    try:
        rc = mod.main()
    finally:
        sys.argv = old
    assert rc == 0
    cap = capsys.readouterr()
    return json.loads(cap.out), cap.err


def _diary_pair(monkeypatch, tmp_agent, *, local, store, provenance="authoritative"):
    import _fleet_diary

    _, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    diary.write_text("".join(r + "\n" for r in local), encoding="utf-8")
    monkeypatch.setattr(
        _fleet_diary, "read_agent_diary",
        lambda agent, base=None, backend="unset":
            ("".join(r + "\n" for r in store), provenance))
    return mod, fake


def test_a_split_agent_wide_diary_prints_a_warning(tmp_agent, monkeypatch, capsys):
    """FORCED DIVERGENCE: each copy holds a row the other lacks, both older than
    the sync lag and inside the horizon."""
    shared = _row(200, content="shared")
    mod, _ = _diary_pair(monkeypatch, tmp_agent,
                         local=[shared, _row(120, content="this box only")],
                         store=[shared, _row(90, content="store only")])

    summary, err = _run_capturing(mod, DRY, capsys)

    split = summary["diary_divergence"]
    assert split["verdict"] == "both-diverged"
    assert (split["local_only"], split["store_only"]) == (1, 1)
    assert "[stranded-claim-sweep] DIARY BOTH-DIVERGED" in err


@pytest.mark.parametrize("local_rows, store_rows", [
    ([200], [200]),
    ([200, 90], [200]),
    ([200, 10], [200, 5]),
    ([200, 120], [200, 7 * 60]),
], ids=["copies-agree", "only-this-box-ahead", "difference-inside-the-sync-lag",
        "store-row-older-than-the-local-trim-horizon"])
def test_an_unsplit_diary_prints_nothing(
        tmp_agent, monkeypatch, capsys, local_rows, store_rows):
    """NEGATIVE CONTROLS: none of these is a split. Rows are told apart by age."""
    rows = {m: _row(m, content=f"row {m}") for m in {*local_rows, *store_rows}}
    mod, _ = _diary_pair(monkeypatch, tmp_agent,
                         local=[rows[m] for m in local_rows],
                         store=[rows[m] for m in store_rows])

    summary, err = _run_capturing(mod, DRY, capsys)

    assert summary["diary_divergence"]["verdict"] == "not-split"
    assert "DIARY BOTH-DIVERGED" not in err


@pytest.mark.parametrize("provenance", ["local-mirror", "error", "absent"])
def test_a_store_that_did_not_answer_reads_unmeasured(
        tmp_agent, monkeypatch, capsys, provenance):
    mod, _ = _diary_pair(monkeypatch, tmp_agent,
                         local=[_row(120, content="this box only")],
                         store=[_row(90, content="store only")],
                         provenance=provenance)

    summary, err = _run_capturing(mod, DRY, capsys)

    assert summary["diary_divergence"] == {"verdict": "unmeasured",
                                           "provenance": provenance}
    assert "DIARY BOTH-DIVERGED" not in err
