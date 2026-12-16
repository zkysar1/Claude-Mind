"""test_worker_claim_top_lease_retry.py -- claim-top and a world-store lock timeout ().

A claim the daemon refuses with write_failed because the world store's write lock was not acquired
in time wrote nothing: the claim endpoint takes that lock before it reads or writes the store
(mind_api/src/endpoints/aspirations_write.py claim), and a re-claim by the same agent and session is
idempotent. Measured 2026-11-22 23:26-23:34Z: one worker Body's three claim-top calls in a row ended
'NO-CLAIM <id> was refused (write_failed); its reason is above', and the Body then spent more than
25 minutes reading the lock code instead of working. claim-top now retries that one refusal on the
same row (_CLAIM_LOCK_RETRIES, _CLAIM_LOCK_RETRY_WAIT_S apart) and, when every try fails, ends on a
NO-CLAIM line that names it as fleet load.

Pinned: a lock timeout then a success claims the same row with the same deviation code, waits
before the retry and says so on stderr; a lock timeout on every try stops after
1 + _CLAIM_LOCK_RETRIES tries on that row, claims no other row and ends on the fleet-load line; a
write_failed without the lock message is not retried and keeps the old line. A sleep outside
worker_execute (a child's reap poll) is not counted as a wait.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

import worker_execute as we  # noqa: E402

SID = "worker-sid-lease"
AGENT = "alpha"
LOCK_TIMEOUT = (1, "", json.dumps({"error": "write_failed",
                                   "detail": "Could not acquire lock: tenant/env/world/aspirations.lock"}))
OTHER_WRITE_FAILED = (1, "", json.dumps({"error": "write_failed", "detail": "remote store put failed"}))
CLAIMED = (0, json.dumps({"id": "g-900-01", "status": "in-progress"}), "")


def _kept(*ids):
    return [{"goal_id": f"g-900-{i:02d}", "source": "world", "verdict": "undetermined"} for i in ids]


class _OwnSleep:
    """worker_execute's `time` name with only sleep replaced; every other attribute is the real module's."""

    def __init__(self, sleep):
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run claim-top over a stand-in walk and a claim wrapper that answers from a per-goal queue."""
    state = tmp_path / "agents" / AGENT / "session"
    state.mkdir(parents=True)
    (state / "scorer-verdict.json").write_text(json.dumps({"top_goal_id": "g-900-01"}), encoding="utf-8")
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    assert str(we.agent_state_dir(AGENT)).startswith(str(tmp_path))  # guard-7706
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: None)
    monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, json.dumps(_kept(1, 2)), ""))
    # A claim's landed_hint runs a real `git log` on this checkout; the hint is not what these
    # tests pin.
    monkeypatch.setattr(we, "landed_hint", lambda goal_id, project_root=None: "")
    # Replace worker_execute's own `time` name, never time.sleep itself: that patch reaches the
    # whole process, and subprocess's reap poll sleeps through it whenever a child outlives its
    # pipes, so a slow reap filled `waits` (5 of 16 parallel runs red, 2026-11-26, from
    # landed_hint; again in a scoped run under load on 2026-12-14, with landed_hint stubbed).
    waits = []
    monkeypatch.setattr(we, "time", _OwnSleep(waits.append))
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)

    def go(queue):
        claims = []

        def claim(goal_id, agent, source, deviation):
            claims.append((goal_id, deviation))
            return queue[goal_id].pop(0) if queue.get(goal_id) else CLAIMED

        monkeypatch.setattr(we, "_claim_once", claim)
        rc = we._main(["claim-top"])
        cap = capsys.readouterr()
        return rc, cap.out.strip().splitlines(), cap.err, claims, waits

    return go


def test_a_lock_timeout_then_a_success_claims_the_same_row(run):
    rc, out, err, claims, waits = run({"g-900-01": [LOCK_TIMEOUT, CLAIMED]})
    assert rc == 0
    assert out[-1] == "CLAIMED g-900-01"
    assert claims == [("g-900-01", ""), ("g-900-01", "")], "the same row, the same code, no other row"
    assert waits == [we._CLAIM_LOCK_RETRY_WAIT_S], "one wait, before the one retry"
    assert "retrying" in err


def test_a_lock_timeout_on_every_try_ends_on_the_fleet_load_line(run):
    tries = 1 + we._CLAIM_LOCK_RETRIES
    rc, out, err, claims, waits = run({"g-900-01": [LOCK_TIMEOUT] * tries})
    assert rc == 1
    assert claims == [("g-900-01", "")] * tries, "every try on the top row; the next row would hit the same lock"
    assert waits == [we._CLAIM_LOCK_RETRY_WAIT_S] * we._CLAIM_LOCK_RETRIES
    assert out[-1].startswith("NO-CLAIM g-900-01 was refused (write_failed")
    assert "fleet load" in out[-1] and "run claim-top again" in out[-1]
    assert "its reason is above" not in out[-1], "the line must not send a Body to read the lock code"


def test_a_write_failed_without_the_lock_message_is_not_retried(run):
    rc, out, err, claims, waits = run({"g-900-01": [OTHER_WRITE_FAILED]})
    assert rc == 1
    assert claims == [("g-900-01", "")]
    assert waits == []
    assert out[-1] == "NO-CLAIM g-900-01 was refused (write_failed); its reason is above"


def test_a_sleep_outside_worker_execute_is_not_a_wait(run, monkeypatch):
    # A child's reap poll sleeps through the time module, not through worker_execute: it must not
    # read as claim-top's retry wait.
    def walk(top, agent):
        time.sleep(0)
        return 0, json.dumps(_kept(1, 2)), ""

    monkeypatch.setattr(we, "_walk_once", walk)
    rc, out, err, claims, waits = run({"g-900-01": [CLAIMED]})
    assert rc == 0
    assert out[-1] == "CLAIMED g-900-01"
    assert waits == [], "only worker_execute's own sleeps are waits"


def test_the_retry_budget_fits_the_worker_loop_call_timeout():
    # worker-loop Phase 1 runs claim-top in the foreground with a 600 s timeout, and the walk
    # alone has taken 300 s. Each retry adds its wait plus the daemon's 30 s lock wait.
    assert we._CLAIM_LOCK_RETRIES * (we._CLAIM_LOCK_RETRY_WAIT_S + 30) <= 120
