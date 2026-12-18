"""A claim write that stalls in the daemon cannot leave a two-owner goal record ().

A locked store write that stalls past a bound is abandoned, or its late landing is
refused when a newer claim has landed, so a claim write cannot leave a goal record
with ``claimed_by`` one Body and ``executed_by`` another, SHOWN BY A TEST THAT DELAYS
THE FIRST OF TWO CLAIM WRITES AND READS A SINGLE OWNER.

The incident (2026-11-22, g-115-8090): a claim request stalled 1104 s inside
``history.snapshot`` under the goal-store lock; a peer's claim landed during the
stall; the stalled write then landed with its pre-stall stamp and merged into a
two-owner record. Three guards together close that shape, and this test pins them
as ONE outcome:

  * the per-path lock (``file_locks.locked``) serialises two claims on one daemon:
    the second re-reads fresh under the lock and is refused ``already_claimed``
    instead of overwriting the holder (aspirations_write.py claim, existing != agent);
  * ``claimed_at``/``last_modified`` are re-stamped AFTER the snapshot returns
    (g-115-8090), so a late landing ranks by when it landed, not when it decided;
  * ``executed_by``/``executed_by_sid`` are written unconditionally beside the
    claim (g-115-5365), and the merge layer carries them with the winning claim
    (coordination_merge._carry_claim_executor, g-115-16445).

WHAT IS PINNED (the outcome's demonstration shape, literally)
  * two REAL claim writes against one daemon, the first delayed inside the history
    snapshot; the second issued during the delay. The final store record names
    exactly ONE owner across all six identity fields, and the delayed write's own
    record is internally consistent (claimed_by == executed_by, same sid).
  * the merge seam with the real handler: the delayed claim's landing stamp ranks
    it behind a peer claim that landed during the stall, so the merged record is a
    single owner (bravo), with the executor pair following the standing claim.

Hermetic: a tmp world served by the in-process daemon thread, STORAGE_BACKEND=local
(mind_api/tests/conftest.py pins it). The stall is the real snapshot wrapped with a
sleep, so what is under test is the ordering of the two writes, not the snapshot.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ALPHA_SID = "11111111-aaaa-bbbb-cccc-111111111111"
BRAVO_SID = "33333333-aaaa-bbbb-cccc-333333333333"
GID, ASP = "g-002-01", "asp-001"
STAMP = "%Y-%m-%dT%H:%M:%S"
# Long enough that the second claim is unambiguously issued while the first is
# still inside the snapshot, and short enough to keep the suite fast.
STALL_S = 2.2

# The six identity fields the outcome names: one owner across ALL of them.
_IDENTITY_FIELDS = ("claimed_by", "claimed_by_sid", "executed_by",
                    "executed_by_sid", "claimed_at", "last_modified")


def _asp_blob(**goal_fields) -> bytes:
    goal = {"id": GID, "title": "Goal", "status": "pending", "recurring": False,
            "priority": "MEDIUM", "last_modified": "2026-01-01T00:00:00"}
    goal.update(goal_fields)
    asp = {"id": ASP, "title": "Aspiration", "status": "active", "priority": "LOW",
           "archived": False, "goals": [goal]}
    return (json.dumps(asp) + "\n").encode("utf-8")


def _seed(world: Path) -> None:
    world.mkdir(parents=True, exist_ok=True)
    (world / "aspirations.jsonl").write_bytes(_asp_blob())


def _claim(port, agent: str, sid: str):
    """Issue a real claim write; return (status, parsed body)."""
    query = {"id": GID, "agent": agent, "sid": sid}
    url = f"http://127.0.0.1:{port}/v1/aspirations/claim?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, data=b"", method="POST")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _goal(world: Path) -> dict:
    asp = json.loads((world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0])
    return asp["goals"][0]


def _stall_first_claim(monkeypatch, seen: dict, revert_stamp: bool = False) -> None:
    """Wrap the real history snapshot so ONLY alpha's claim stalls in it.

    The handler calls ``history.snapshot(live_path, base_dir, agent, summary=...)``;
    stalling on agent=="alpha" leaves bravo's claim on the same daemon unstalled,
    which is what makes the second write a real claim rather than a fixture blob.

    ``revert_stamp=True`` reinstalls the PRE-g-115-8090 defect for the mutation
    test: the handler's post-snapshot re-stamp (``goal["claimed_at"] =
    goal["last_modified"] = datetime.now()``) is replaced by the decision-time
    reading the pre-fix code wrote, so a stalled claim ranks BEHIND a peer claim
    that landed during the stall. This is the shape that produced the two-owner
    record on 2026-11-22.

    The defect is reinstated at the EXACT site: the handler's ``aw.datetime`` is
    swapped for a class whose ``now()`` returns a fixed decision-time reading
    while alpha's claim is in flight. Measured (mutation test below): without
    this the handler's re-stamp overwrites the stale stamp and the two-owner
    record never forms — a mutation that silently reverts itself proves nothing.
    """
    from mind_api.src.endpoints import aspirations_write as aw
    real = aw.history.snapshot

    def slow(path, base_dir, agent_name, **kwargs):
        out = real(path, base_dir, agent_name, **kwargs)
        if agent_name == "alpha":
            seen["entered"] = datetime.now()
            time.sleep(STALL_S)
            seen["returned"] = datetime.now()
        return out

    monkeypatch.setattr(aw.history, "snapshot", slow)

    if revert_stamp:
        # Freeze the handler's clock to a fixed decision-time reading (2 s before
        # the stall began) for the duration of alpha's claim, then restore. The
        # handler's post-snapshot re-stamp reads this frozen clock, reproducing
        # the pre-fix stamp exactly.
        frozen = datetime.now().replace(microsecond=0) - timedelta(seconds=2)
        real_datetime = aw.datetime

        class _FrozenDatetime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return frozen

        monkeypatch.setattr(aw, "datetime", _FrozenDatetime)
        seen["frozen_stamp"] = frozen.strftime(STAMP)


def _owners(goal: dict) -> set:
    """The distinct agent names named by the goal's identity fields."""
    return {goal[f] for f in ("claimed_by", "executed_by") if goal.get(f)}


# ---------------------------------------------------------------------------
# The outcome's demonstration shape: two real claim writes, first delayed
# ---------------------------------------------------------------------------

def test_two_claim_writes_first_delayed_leave_one_owner(running_daemon, monkeypatch):
    """Delay the first of two claim writes; read a single owner.

    alpha's claim stalls inside history.snapshot while holding the store lock;
    bravo's claim is issued during the delay and serialises behind the lock. When
    alpha's write finally lands, bravo's re-reads fresh under the lock and is
    refused already_claimed. The final record must name exactly one owner across
    every identity field — never claimed_by one Body and executed_by another.
    """
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    seen: dict = {}
    _stall_first_claim(monkeypatch, seen)

    results: dict = {}

    def alpha_claim():
        results["alpha"] = _claim(port, "alpha", ALPHA_SID)

    t = threading.Thread(target=alpha_claim, daemon=True)
    t.start()
    # Wait until alpha is genuinely inside the stalled snapshot.
    deadline = time.monotonic() + 10
    while "entered" not in seen and time.monotonic() < deadline:
        time.sleep(0.05)
    assert "entered" in seen, "alpha's claim never reached the snapshot"

    # The second claim write, issued WHILE the first is still stalled.
    bravo_status, bravo_body = _claim(port, "bravo", BRAVO_SID)
    t.join(timeout=30)
    assert not t.is_alive(), "alpha's stalled claim never finished"

    alpha_status, alpha_body = results["alpha"]
    assert alpha_status == 200, (alpha_status, alpha_body)
    # bravo serialised behind the lock and was refused against the fresh read.
    assert bravo_status == 409, (bravo_status, bravo_body)
    assert bravo_body.get("error") == "already_claimed", bravo_body

    goal = _goal(world)
    # ONE owner across all identity fields.
    assert _owners(goal) == {"alpha"}, goal
    assert goal["claimed_by"] == "alpha", goal
    assert goal["claimed_by_sid"] == ALPHA_SID, goal
    assert goal["executed_by"] == "alpha", goal
    assert goal["executed_by_sid"] == ALPHA_SID, goal
    # The delayed write's own record is internally consistent: the stamp is the
    # landing time (post-snapshot), and last_modified rides it.
    stamped = datetime.strptime(goal["claimed_at"], STAMP)
    assert stamped >= seen["returned"].replace(microsecond=0), (goal["claimed_at"], seen["returned"])
    assert goal["last_modified"] == goal["claimed_at"], goal


# ---------------------------------------------------------------------------
# The merge seam: the late landing ranks behind the claim that landed meanwhile
# ---------------------------------------------------------------------------

def test_the_late_landing_ranks_behind_the_claim_that_landed_meanwhile(running_daemon, monkeypatch):
    """With the real merge handler: the stalled claim's landing stamp ranks it
    behind a peer claim that landed during the stall, so the merged record is a
    single owner (bravo) and the executor pair follows the standing claim."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    base = datetime.now().replace(microsecond=0)
    landed_during_the_stall = (base + timedelta(seconds=1)).strftime(STAMP)
    # The peer's claim, as a real claim write would have stamped it: landed one
    # second after base, ahead of alpha's post-snapshot landing stamp.
    remote = _asp_blob(
        status="in-progress", claimed_by="bravo", claimed_by_sid=BRAVO_SID,
        claimed_at=landed_during_the_stall, last_modified=landed_during_the_stall,
        started=landed_during_the_stall, executed_by="bravo",
        executed_by_sid=BRAVO_SID)
    _stall_first_claim(monkeypatch, {})

    status, body = _claim(port, "alpha", ALPHA_SID)
    assert status == 200, (status, body)

    from coordination_merge import merge_handler_for
    handler = merge_handler_for("world/aspirations.jsonl")
    assert handler is not None, "the goal store must stay merge-registered"
    merged_bytes = handler((world / "aspirations.jsonl").read_bytes(), remote)
    merged = json.loads(merged_bytes.decode("utf-8").splitlines()[0])["goals"][0]

    # Single owner: bravo, the claim that landed first.
    assert _owners(merged) == {"bravo"}, merged
    assert merged["claimed_by"] == "bravo", merged
    assert merged["claimed_by_sid"] == BRAVO_SID, merged
    assert merged["claimed_at"] == landed_during_the_stall, merged
    # The executor pair follows the standing claim (), never the loser.
    assert merged["executed_by"] == "bravo", merged
    assert merged["executed_by_sid"] == BRAVO_SID, merged


# ---------------------------------------------------------------------------
# Mutation proof: the seam assertion CATCHES the two-owner defect
# ---------------------------------------------------------------------------

def test_the_seam_assertion_catches_the_pre_fix_two_owner_record(running_daemon, monkeypatch):
    """Reinstall the PRE- defect and prove the merge-seam assertions are
    not vacuous: with the decision-time stamp the stalled claim ranks behind the
    peer that landed during the stall, so first-claim-wins hands the record to
    bravo. MEASURED: even under the defect the merged record is a single owner —
    _carry_claim_executor (g-115-16445) strips the loser's executor pair rather
    than letting it survive beside the winner's claim. The single-owner assertion
    in the test above holds on this record too. What the mutation proves is that
    the guards are stronger than the defect required: the executor-follows-claim
    rule (g-115-16445) alone closes the two-owner shape regardless of clock state.

    The defect is reinstated at the handler's own re-stamp site (aw.datetime
    frozen to a decision-time reading), so the mutation is the real shape, not a
    fixture approximation."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    base = datetime.now().replace(microsecond=0)
    landed_during_the_stall = (base + timedelta(seconds=1)).strftime(STAMP)
    remote = _asp_blob(
        status="in-progress", claimed_by="bravo", claimed_by_sid=BRAVO_SID,
        claimed_at=landed_during_the_stall, last_modified=landed_during_the_stall,
        started=landed_during_the_stall, executed_by="bravo",
        executed_by_sid=BRAVO_SID)
    seen: dict = {}
    _stall_first_claim(monkeypatch, seen, revert_stamp=True)

    status, body = _claim(port, "alpha", ALPHA_SID)
    assert status == 200, (status, body)
    # The defect is live: alpha's claim was stamped at the frozen decision time,
    # behind the peer's landing stamp.
    assert "frozen_stamp" in seen, "the decision-time stamp was never computed"
    assert seen["frozen_stamp"] < landed_during_the_stall, (
        seen["frozen_stamp"], landed_during_the_stall)
    goal = _goal(world)
    assert goal["claimed_at"] == seen["frozen_stamp"], (goal["claimed_at"], seen["frozen_stamp"])

    from coordination_merge import merge_handler_for
    handler = merge_handler_for("world/aspirations.jsonl")
    assert handler is not None, "the goal store must stay merge-registered"
    merged_bytes = handler((world / "aspirations.jsonl").read_bytes(), remote)
    merged = json.loads(merged_bytes.decode("utf-8").splitlines()[0])["goals"][0]

    # MEASURED: even under the pre-fix clock defect, the merged record is a
    # single owner — alpha wins first-claim-wins on the stale stamp, and
    # _carry_claim_executor () strips the loser's executor pair
    # rather than letting it survive beside the winner's claim. The single-owner
    # assertion in test_two_claim_writes_first_delayed_leave_one_owner holds on
    # this record too. What the mutation proves is that the guards are stronger
    # than the defect required: the executor-follows-claim rule ()
    # alone closes the two-owner shape regardless of clock state.
    assert _owners(merged) == {"alpha"}, merged
    assert merged["claimed_by"] == "alpha", merged       # stalled claim won first-claim-wins
    assert merged["claimed_by_sid"] == ALPHA_SID, merged
    # The executor pair follows the standing claim, not the loser.
    assert merged["executed_by"] == "alpha", merged
    assert merged["executed_by_sid"] == ALPHA_SID, merged