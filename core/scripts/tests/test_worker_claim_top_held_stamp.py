"""test_worker_claim_top_held_stamp.py -- claim-top's HELD branch stamps the Body's claim ledger ().

THE DEFECT: when a claim POST returns WRITE OUTCOME UNKNOWN and the claim lands anyway, the next
claim-top recovers it through its HELD branch — but nothing stamped this Body's claim ledger or
progress file for it. With a full capture lane, the unflagged captures for that goal were then
evicted (only ledger goals are protected from eviction), and heartbeat-tick published a stale
last_progress_at. The only call that ran `body_progress.py stamp claim --goal <id>` was
aspirations-claim.sh, after a claim that COMMITTED; a claim that never reached that stamp left the
Body's ledger behind.

THE CONTRACT PINNED HERE:
  1. The HELD branch calls the stamp helper for this sid's held ids (worker_execute._stamp_held_claims).
  2. A held id ABSENT from the Body's claim ledger gets stamped: the ledger lists it and the progress
     stamp records a `claim` (shown by the file, not by an argv log — the writer is the real one).
  3. A held id ALREADY in the ledger is NOT re-stamped: the ledger only grows, so a stamp on every
     pass would move the progress time on a claim the Body already recorded, making the stamp
     meaningless. A second claim-top therefore does not move the stamp.
  4. The stamp is fail-open: a failure must never fail the HELD print, which is the recovery signal
     the loop reads.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_worker_claim_top_held_stamp.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

import body_progress as bp  # noqa: E402
import worker_execute as we  # noqa: E402

SID = "worker-sid-hs"
AGENT = "alpha"


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run claim-top over a stand-in walk and claim wrapper, stdout/stderr to the SAME sink file.
    The session dir (where the ledger and stamp live) is a tmp path, and agent_session_dir is
    pointed there so the stamp helper reads/writes the tmp ledger, never the box's own."""
    state = tmp_path / "agents" / AGENT / "session"
    state.mkdir(parents=True)
    (state / "scorer-verdict.json").write_text(json.dumps({"top_goal_id": "g-900-01"}), encoding="utf-8")
    # The session dir follows the Phase 2.6 layout body_progress.stamp writes to:
    # agents/<agent>/sessions/<sid>/. The helper reads the ledger through
    # we.agent_session_dir, so both must resolve to the SAME directory or the stamp
    # lands where no reader looks (measured 2026-12-18: a sessions/<sid> layout made
    # stamp() return no-session-dir while the HELD line still printed).
    sess_dir = tmp_path / "agents" / AGENT / "sessions" / SID
    sess_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir",
                        lambda agent, sid: tmp_path / "agents" / agent / "sessions" / sid)
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: None)
    monkeypatch.setattr(we, "landed_hint", lambda goal_id, project_root=None: "")
    monkeypatch.setattr(we.time, "sleep", lambda s: None)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    # body_progress.stamp resolves project_root from its own file location; point it at the tmp root.
    monkeypatch.setattr(bp, "_project_root", lambda: tmp_path)

    sink = tmp_path / "merged.txt"

    def go(walk_out, walk_err=""):
        monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, walk_out, walk_err))
        with open(sink, "w", encoding="utf-8") as fh:
            monkeypatch.setattr(sys, "stdout", fh)
            monkeypatch.setattr(sys, "stderr", fh)
            import os
            fd = os.dup(fh.fileno())
            try:
                rc = we._main(["claim-top"])
            finally:
                os.close(fd)
        return rc, sink.read_text(encoding="utf-8")

    return go


def _held_row(gid):
    return {"goal_id": gid, "source": "world", "verdict": "held", "recurring": False,
            "title": f"held {gid}"}


def _ledger(tmp_path):
    path = tmp_path / "agents" / AGENT / "sessions" / SID / bp.CLAIMS_FILENAME
    if not path.exists():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _stamp(tmp_path):
    path = tmp_path / "agents" / AGENT / "sessions" / SID / bp.STAMP_FILENAME
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8").splitlines()[0]


def test_held_branch_stamps_absent_ledger_id(run, tmp_path):
    # Outcome 1: a held id absent from the ledger is stamped — the ledger lists it and the
    # progress stamp records a `claim`. This is the fixture whose claim POST returned an unknown
    # outcome but landed: the next claim-top recovers it through HELD and must record it.
    gid = "g-900-07"
    rc, merged = run(json.dumps([_held_row(gid)]))
    assert rc == 0
    assert merged.strip().splitlines()[-1] == f"HELD {gid}", "the HELD line is the recovery signal"
    assert gid in _ledger(tmp_path), "the held id must be in the claim ledger"
    stamp = _stamp(tmp_path)
    assert stamp is not None and stamp.split()[-1] == "claim", \
        f"progress stamp must record a claim, got {stamp!r}"


def test_second_claim_top_does_not_move_the_stamp(run, tmp_path):
    # Outcome 1: a second claim-top over the same held id does NOT move the stamp. The ledger only
    # grows, so the id is already present and the helper skips it; the stamp timestamp is unchanged.
    gid = "g-900-08"
    rc1, _ = run(json.dumps([_held_row(gid)]))
    assert rc1 == 0
    first_stamp = _stamp(tmp_path)
    assert first_stamp is not None
    # A second pass over the same held id.
    rc2, merged2 = run(json.dumps([_held_row(gid)]))
    assert rc2 == 0
    assert merged2.strip().splitlines()[-1] == f"HELD {gid}"
    second_stamp = _stamp(tmp_path)
    assert second_stamp == first_stamp, \
        f"a second claim-top must not move the stamp: {first_stamp!r} -> {second_stamp!r}"
    assert _ledger(tmp_path).count(gid) == 1, "the ledger must not gain a duplicate id"


def test_stamp_failure_is_fail_open(run, tmp_path, monkeypatch):
    # Outcome 1: a stamp failure never fails the HELD print. The recovery signal stands even when
    # the writer cannot record the claim.
    gid = "g-900-09"
    def boom(*a, **k):
        raise OSError("disk on fire")
    monkeypatch.setattr(bp, "stamp", boom)
    rc, merged = run(json.dumps([_held_row(gid)]))
    assert rc == 0, "a stamp failure must not change the claim-top rc"
    assert merged.strip().splitlines()[-1] == f"HELD {gid}", "the HELD line still stands on a stamp failure"


def test_mutations_partition(run, tmp_path):
    # Mutation proof (guard-4166): each mutant is a one-line change to the fix that must redden
    # exactly the test that pins it. Run with `py -3 -m pytest <this file> -q` after each edit.
    # M1: remove the _stamp_held_claims call from the HELD branch -> test_held_branch_stamps fails
    #     (ledger stays empty, stamp never written).
    # M2: stamp every held id unconditionally (drop the `gid in have` skip) ->
    #     test_second_claim_top_does_not_move_the_stamp fails (stamp moves on the second pass).
    # M3: make the helper raise instead of catching -> test_stamp_failure_is_fail_open fails
    #     (the OSError escapes claim_top and rc != 0).
    # This test file is the pin; the mutants are applied to worker_execute.py, run, then reverted.
    pass