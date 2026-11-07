""" - a worker append no longer destroys an unflagged capture of a goal
the Body completed.

THE DEFECT. A worker Body's capture lanes sit at their caps (exp_capture 20), so
every capture append evicts the oldest unflagged entry. Measured on one Body
(2026-10-19, g-115-12905): two of the evicted entries were experiences of goals that Body had
COMPLETED, and one was evicted by an exp_capture append for a goal it did NOT
complete, an entry nothing reads. The copy the append path makes of a victim goes
to capture-evictions-archive.jsonl, which nothing reads, so wm-append.sh's
"recoverable, not lost" described a replay that does not exist.

THE FIX UNDER TEST (g-115-12905). On a Body WM, an UNFLAGGED entry whose goal_id is in the
top-level `goals_completed_this_session` is not chosen as the eviction victim while
the lane is under EVICTION_ARCHIVE_CEILING x its cap; the next-oldest unprotected
peer of the same flag class goes instead, and when the whole class is protected the
append leaves the lane over cap ("deferred to the unit's close"). Past the ceiling
the bound wins. The response names the reason (`eviction_deferred_reason`).

WHAT THESE TESTS HOLD ONE LEVEL UP (guard-4236, rb-8230): the protection is a
property of the LANE, so every scenario that matters runs N>=3 CONSECUTIVE appends
under saturation and asserts survivors. A single-call test passes against a
protection that only lives for the call that happens to be running.

TWIN-COPY TRAP (guard-742/547): wm-append.sh is daemon-only, so the daemon copy in
mind_api/src/endpoints/wm_write.py is the LIVE path. Every scenario below runs
through BOTH the CLI twin (wm.py cmd_append) and the daemon, by one driver each, so
a one-sided edit fails loudly instead of changing nothing at runtime.

THE SECOND DEFECT (g-115-14325). The hand-off row is written AFTER a close, so the
list above protected a goal only once it was done: a unit's own first capture, and
every capture of a unit the Body RELEASED with progress (which never gets a hand-off
row), were the first victims, and the wrapper's KEPT line said "Nothing was lost by
this append" beside "N older entries evicted". The protection now also covers every
goal in the Body's claim ledger (`sessions/<sid>/body-claims`, appended by
body_progress.py when the Body claims a goal), and the wrapper states POPPED and KEPT
side by side. The scenario that matters is `_released_unit`: a lane at its cap, one
unit released with progress, then three further appends.
"""
from __future__ import annotations

import datetime
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

TESTS_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = TESTS_DIR.parent
REPO = CORE_SCRIPTS.parent.parent
for _p in (str(CORE_SCRIPTS), str(TESTS_DIR), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import body_progress  # noqa: E402
import wm  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

WRAPPER = CORE_SCRIPTS / "wm-append.sh"
LEDGER = body_progress.CLAIMS_FILENAME
DAEMON_SRC = REPO / "mind_api" / "src" / "endpoints" / "wm_write.py"
WM_SRC = CORE_SCRIPTS / "wm.py"
ARCHIVE = "capture-evictions-archive.jsonl"
SID = "5a5a5a5a-12905-4c02-8a00-000000000001"
LANE = "exp_capture"
DAEMON_CAP = 5
PRUNING = {"working_memory_pruning": {
    "stale_threshold_minutes": 30, "evict_threshold_minutes": 120,
    "array_limits": {LANE: DAEMON_CAP}, "item_stale_minutes": {},
    "protected_slots": ["known_blockers", "knowledge_debt"]}}


def _e(goal: str, n: int, load_bearing: bool = False) -> dict:
    """A seeded entry. Old timestamps (2020) so every appended newcomer, stamped
    'now', is newer than the whole seed."""
    return {"goal_id": goal, "observation": f"capture of {goal} #{n}",
            "load_bearing": load_bearing,
            "_item_ts": f"2020-01-01T00:{n // 60:02d}:{n % 60:02d}"}


def _new(goal: str) -> dict:
    return {"goal_id": goal, "observation": f"newcomer for {goal}"}


def _rows(path: Path) -> list:
    if not path.is_file():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _seed_ledger(session_dir: Path, claimed, fault) -> None:
    """The Body's claim ledger as body_progress.py writes it: one goal id per line. `fault` makes it
    unreadable instead, in the two ways a read can fail (OSError and a decode error)."""
    path = session_dir / LEDGER
    if fault == "dir":
        path.mkdir()
    elif fault == "bytes":
        path.write_bytes(b"g-r-001\n\xff\xfe\n")
    elif claimed:
        path.write_text("".join(f"{g}\n" for g in claimed), encoding="utf-8")


class Result:
    def __init__(self, resps, lane, archived):
        self.resps = [{"evicted": 0, "eviction_deferred": 0, "eviction_deferred_reason": None, **r}
                      for r in resps]
        self.lane = lane            # goal_ids left in the lane, in lane order
        self.archived = archived    # goal_ids of the archived victims, in archive order


# ─────────────────────────── driver 1: the CLI twin ───────────────────────────

class CliDriver:
    name = "cli"

    @property
    def cap(self) -> int:
        cap = wm.get_pruning_config(wm.read_config()).get("array_limits", {}).get(LANE)
        assert isinstance(cap, int) and cap >= 5, f"{LANE} has no usable cap: {cap!r}"
        return cap

    def run(self, seed, completed, appends, *, body=True, sabotage=False, claimed=(), ledger=None,
            capsys=None):
        orig = os.environ.get("BODY_WM_PATH")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "agents" / "alpha"
            d = root / "sessions" / SID if body else root / "session"
            d.mkdir(parents=True)
            path = d / "working-memory.yaml"
            os.environ["BODY_WM_PATH"] = str(path)
            try:
                wm.cmd_init(SimpleNamespace())
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                data.setdefault("slots", {})[LANE] = seed
                data["goals_completed_this_session"] = [{"goal_id": g} for g in completed]
                path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
                _seed_ledger(d, claimed, ledger)
                if sabotage:
                    (d / ARCHIVE).mkdir()
                resps = []
                for item in appends:
                    saved = sys.stdin
                    sys.stdin = io.StringIO(json.dumps(item))
                    try:
                        capsys.readouterr()
                        wm.cmd_append(SimpleNamespace(slot=LANE))
                    finally:
                        sys.stdin = saved
                    resp = {}
                    for line in capsys.readouterr().err.splitlines():
                        if line.startswith("{") and '"evicted"' in line:
                            resp = json.loads(line)
                    resps.append(resp)
                lane = (yaml.safe_load(path.read_text(encoding="utf-8"))["slots"] or {}).get(LANE) or []
                archived = [r["entry"]["goal_id"] for r in _rows(d / ARCHIVE)]
                return Result(resps, [x["goal_id"] for x in lane], archived)
            finally:
                if orig is None:
                    os.environ.pop("BODY_WM_PATH", None)
                else:
                    os.environ["BODY_WM_PATH"] = orig


# ─────────────────────────── driver 2: the live daemon ───────────────────────────

class DaemonDriver:
    name = "daemon"
    cap = DAEMON_CAP

    def run(self, seed, completed, appends, *, body=True, sabotage=False, claimed=(), ledger=None,
            capsys=None):
        from _daemon_fixture import DaemonFixture

        with tempfile.TemporaryDirectory() as tmpd:
            world = Path(tmpd) / "world"
            world.mkdir()
            with DaemonFixture(world, agent="alpha") as df:
                cfg = df.project_root / "core" / "config"
                cfg.mkdir(parents=True, exist_ok=True)
                (cfg / "memory-pipeline.yaml").write_text(yaml.safe_dump(PRUNING), encoding="utf-8")
                agent_dir = df.project_root / "agents" / "alpha"
                d = agent_dir / "sessions" / SID if body else agent_dir / "session"
                d.mkdir(parents=True, exist_ok=True)
                now = datetime.datetime.now().isoformat()
                (d / "working-memory.yaml").write_text(yaml.safe_dump({
                    "session_start": now, "slots": {LANE: seed},
                    "goals_completed_this_session": [{"goal_id": g} for g in completed],
                    "slot_meta": {LANE: {"updated_at": now, "accessed_at": now, "update_count": 1}},
                }), encoding="utf-8")
                _seed_ledger(d, claimed, ledger)
                if sabotage:
                    (d / ARCHIVE).mkdir()
                resps = [self._post(df.port, item, SID if body else None) for item in appends]
                doc = yaml.safe_load((d / "working-memory.yaml").read_text(encoding="utf-8"))
                lane = (doc["slots"] or {}).get(LANE) or []
                archived = [r["entry"]["goal_id"] for r in _rows(d / ARCHIVE)]
                return Result(resps, [x["goal_id"] for x in lane], archived)

    @staticmethod
    def _post(port: int, item: dict, sid):
        url = f"http://127.0.0.1:{port}/v1/wm/append?" + urllib.parse.urlencode({"slot": LANE})
        req = urllib.request.Request(url, data=json.dumps(item).encode("utf-8"), method="POST")
        req.add_header("X-Mind-Agent", "alpha")
        if sid:
            req.add_header("X-Mind-Sid", sid)
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))


@pytest.fixture(params=["cli", "daemon"])
def drv(request):
    return CliDriver() if request.param == "cli" else DaemonDriver()


def _completed_seed(cap: int, n: int | None = None):
    n = cap if n is None else n
    ids = [f"g-c-{i:03d}" for i in range(n)]
    return ids, [_e(g, i) for i, g in enumerate(ids)]


# ─────────────────────────── the scenarios, on both paths ───────────────────────────

def test_three_consecutive_appends_at_the_cap_destroy_no_completed_goals_entry(drv, capsys):
    """THE MEASURED SHAPE, N=3 (guard-4236): a lane full of unflagged entries of
    COMPLETED goals, then three appends for goals this Body has not completed."""
    done, seed = _completed_seed(drv.cap)
    res = drv.run(seed, done, [_new("g-x-001"), _new("g-x-002"), _new("g-x-003")], capsys=capsys)
    assert set(done) <= set(res.lane), f"a completed goal's entry was destroyed: {res.lane}"
    assert not set(done) & set(res.archived), f"a completed goal's entry reached the archive: {res.archived}"
    # Append 1 has no unprotected victim and defers. Appends 2 and 3 each evict the
    # PREVIOUS newcomer, a goal nothing completed, which is the entry nothing reads.
    r1, r2, r3 = res.resps
    assert (r1["evicted"], r1["eviction_deferred"], r1["eviction_deferred_reason"]) == (
        0, 1, "readable_protected"), r1
    assert (r2["evicted"], r2["eviction_deferred"]) == (1, 1), r2
    assert (r3["evicted"], r3["eviction_deferred"]) == (1, 1), r3
    assert res.archived == ["g-x-001", "g-x-002"], res.archived
    assert len(res.lane) == drv.cap + 1 and res.lane.count("g-x-003") == 1, res.lane


def test_an_entry_nothing_reads_is_evicted_before_a_completed_goals_entry(drv, capsys):
    """The oldest entry is a completed goal's; a younger peer is not. The younger one
    goes: the choice the old policy made by age alone."""
    cap = drv.cap
    seed = [_e("g-c-000", 0)] + [_e(f"g-u-{i:03d}", i) for i in range(1, cap)]
    res = drv.run(seed, ["g-c-000"], [_new("g-x-001")], capsys=capsys)
    assert "g-c-000" in res.lane, res.lane
    assert res.archived == ["g-u-001"], f"the oldest UNPROTECTED entry should go: {res.archived}"
    assert res.resps[0]["evicted"] == 1 and res.resps[0]["eviction_deferred"] == 0, res.resps[0]
    assert len(res.lane) == cap


def test_the_ceiling_bounds_the_deferral_and_the_bound_wins(drv, capsys):
    """rb-11110: an exemption at saturation IS the bypass of the cap it sits on. At
    twice the cap the protection ends and the oldest entry is evicted, and archived."""
    ceiling = drv.cap * wm.EVICTION_ARCHIVE_CEILING
    done, seed = _completed_seed(drv.cap, ceiling)
    res = drv.run(seed, done, [_new("g-x-001")], capsys=capsys)
    assert len(res.lane) == ceiling, f"the lane must stop growing at the ceiling: {len(res.lane)}"
    assert res.archived == [done[0]], res.archived
    r = res.resps[0]
    assert r["evicted"] == 1 and r["eviction_deferred"] == ceiling - drv.cap, r
    assert done[0] not in res.lane and set(done[1:]) <= set(res.lane)


def test_protection_needs_the_goal_to_be_completed(drv, capsys):
    """Positive control for the scenarios above: the same lane with NO completed
    goals evicts the oldest entry exactly as before, and defers nothing."""
    ids, seed = _completed_seed(drv.cap)
    res = drv.run(seed, [], [_new("g-x-001")], capsys=capsys)
    assert res.archived == [ids[0]], res.archived
    assert res.resps[0]["evicted"] == 1 and res.resps[0]["eviction_deferred"] == 0, res.resps[0]
    assert len(res.lane) == drv.cap


def test_a_flagged_victim_is_not_protected(drv, capsys):
    """Scope: only UNFLAGGED entries are protected. A flagged entry is carrier-backed
    (guard-6181), so a lane of flagged entries evicts its oldest as it always did."""
    ids = [f"g-c-{i:03d}" for i in range(drv.cap)]
    seed = [_e(g, i, load_bearing=True) for i, g in enumerate(ids)]
    res = drv.run(seed, ids, [_new("g-x-001")], capsys=capsys)
    assert res.archived == [ids[0]], res.archived
    assert res.resps[0]["evicted"] == 1 and res.resps[0]["eviction_deferred"] == 0, res.resps[0]


def test_a_fully_protected_unflagged_class_does_not_spend_a_flagged_entry(drv, capsys):
    """Every unflagged candidate is a completed goal's and an unprotected FLAGGED
    entry exists. The append defers; it does not reach across the flag class and
    evict the flagged one (the lane's reserved unflagged share is not for sale)."""
    done, seed = _completed_seed(drv.cap, drv.cap - 1)
    seed = seed + [_e("g-f-001", drv.cap, load_bearing=True)]
    res = drv.run(seed, done, [_new("g-x-001")], capsys=capsys)
    assert "g-f-001" in res.lane and set(done) <= set(res.lane), res.lane
    assert res.archived == [], res.archived
    r = res.resps[0]
    assert (r["evicted"], r["eviction_deferred"], r["eviction_deferred_reason"]) == (
        0, 1, "readable_protected"), r


def test_the_agent_wide_wm_is_unchanged(drv, capsys):
    """The reducer's own WM keeps today's behaviour: the oldest entry goes and no
    archive applies (null, never 0). `goals_completed_this_session` there is the
    reducer's, not a Body's hand-off."""
    done, seed = _completed_seed(drv.cap)
    res = drv.run(seed, done, [_new("g-x-001")], body=False, capsys=capsys)
    assert done[0] not in res.lane and res.archived == []
    r = res.resps[0]
    assert r["evicted"] == 1 and r["eviction_deferred"] == 0 and r.get("evicted_archived") is None, r


def test_a_failed_archive_still_defers_and_says_why(drv, capsys):
    """The two deferral reasons stay distinguishable: an unprotected victim whose
    copy cannot be written is KEPT with reason archive_failed."""
    ids = [f"g-u-{i:03d}" for i in range(drv.cap)]
    res = drv.run([_e(g, i) for i, g in enumerate(ids)], [], [_new("g-x-001")],
                  sabotage=True, capsys=capsys)
    r = res.resps[0]
    assert (r["evicted"], r["eviction_deferred"], r["eviction_deferred_reason"]) == (
        0, 1, "archive_failed"), r
    assert len(res.lane) == drv.cap + 1


def test_a_lane_under_its_cap_reports_no_reason(drv, capsys):
    done, seed = _completed_seed(drv.cap, drv.cap - 2)
    res = drv.run(seed, done, [_new("g-x-001")], capsys=capsys)
    assert res.resps[0]["eviction_deferred_reason"] is None and res.resps[0]["eviction_deferred"] == 0


# ───────────── : a goal the Body CLAIMED is protected, done or not ─────────────

def _released_unit(drv, capsys, *, claimed, ledger=None):
    """A lane at its cap of completed goals' entries. Then the capture of a unit this Body released
    with progress (g-r-001: claimed, never completed, so it has no hand-off row), then three
    captures of goals it never claimed. Returns (completed goal ids, Result)."""
    done, seed = _completed_seed(drv.cap)
    appends = [_new("g-r-001"), _new("g-x-002"), _new("g-x-003"), _new("g-x-004")]
    return done, drv.run(seed, done, appends, claimed=claimed, ledger=ledger, capsys=capsys)


def test_a_unit_released_with_progress_keeps_its_first_capture_through_three_more_appends(drv, capsys):
    """THE OUTCOME (, guard-4236 N>=3): the first capture of a claimed-but-never-completed
    goal is still in the lane after three more appends past the cap, and never reaches the archive.
    MUTATION (protect only `goals_completed_this_session`): g-r-001 is the first unprotected peer and
    is archived by append 2."""
    done, res = _released_unit(drv, capsys, claimed=["g-r-001"])
    assert res.lane.count("g-r-001") == 1, f"the claimed goal's capture was destroyed: {res.lane}"
    assert "g-r-001" not in res.archived, res.archived
    assert set(done) <= set(res.lane), res.lane
    # The entry nothing reads (a goal this Body never claimed) is still what goes: append 3 evicts
    # the previous newcomer, append 4 the one before it.
    assert res.archived == ["g-x-002", "g-x-003"], res.archived
    shape = [(r["evicted"], r["eviction_deferred"], r["eviction_deferred_reason"]) for r in res.resps]
    assert shape == [(0, 1, "readable_protected"), (0, 2, "readable_protected"),
                     (1, 2, "readable_protected"), (1, 2, "readable_protected")], shape


@pytest.fixture
def spark_lane(monkeypatch):
    """Point the drivers at spark_capture instead of exp_capture. They read the module's LANE and
    PRUNING at call time, so patching the two names moves the CLI and the daemon together."""
    mod = sys.modules[__name__]
    limits = {**PRUNING["working_memory_pruning"], "array_limits": {"spark_capture": DAEMON_CAP}}
    monkeypatch.setattr(mod, "LANE", "spark_capture")
    monkeypatch.setattr(mod, "PRUNING", {"working_memory_pruning": limits})


def test_the_spark_lane_keeps_a_released_units_first_capture_the_same_way(drv, capsys, spark_lane):
    """The goal names exp AND spark captures. The policy is one code path for every capture lane, and
    this pins that by running the released-unit scenario against spark_capture on both drivers."""
    done, res = _released_unit(drv, capsys, claimed=["g-r-001"])
    assert res.lane.count("g-r-001") == 1 and "g-r-001" not in res.archived, (res.lane, res.archived)
    assert res.archived == ["g-x-002", "g-x-003"], res.archived
    assert set(done) <= set(res.lane), res.lane


def test_without_the_ledger_the_same_unit_is_evicted_at_the_next_append(drv, capsys):
    """Positive control for the test above: the same four appends with no ledger. The released unit's
    capture is the first unprotected peer, so append 2 archives it. This is the defect, kept as a
    fixture so the protection above is shown to be what changes the outcome."""
    _, res = _released_unit(drv, capsys, claimed=())
    assert "g-r-001" not in res.lane, res.lane
    assert res.archived[0] == "g-r-001", res.archived
    assert res.resps[1]["evicted"] == 1, res.resps[1]


def test_a_unit_in_flight_keeps_every_one_of_its_captures_not_only_the_last(drv, capsys):
    """A unit appends several captures before its hand-off row exists. Under the old policy each one
    evicted the one before it (the first of N survived as the last of N); with the goal claimed, all
    N stay. N=3, and the lane stays under the ceiling."""
    done, seed = _completed_seed(drv.cap)
    res = drv.run(seed, done, [_new("g-f-001")] * 3, claimed=["g-f-001"], capsys=capsys)
    assert res.lane.count("g-f-001") == 3, res.lane
    assert res.archived == [], res.archived
    assert [r["eviction_deferred"] for r in res.resps] == [1, 2, 3], res.resps
    assert all(r["evicted"] == 0 for r in res.resps), res.resps
    control = drv.run(seed, done, [_new("g-f-001")] * 3, capsys=capsys)
    assert control.lane.count("g-f-001") == 1 and control.archived == ["g-f-001", "g-f-001"], control.lane


def test_the_ceiling_still_bounds_a_lane_of_claimed_goals(drv, capsys):
    """rb-11110 again, for the new exemption: claiming a goal buys protection up to the ceiling and
    no further. A lane already at twice its cap of claimed goals' entries evicts its oldest, and
    archives it."""
    ceiling = drv.cap * wm.EVICTION_ARCHIVE_CEILING
    ids, seed = _completed_seed(drv.cap, ceiling)
    res = drv.run(seed, [], [_new("g-x-001")], claimed=ids, capsys=capsys)
    assert len(res.lane) == ceiling, f"the lane must stop growing at the ceiling: {len(res.lane)}"
    assert res.archived == [ids[0]], res.archived
    r = res.resps[0]
    assert r["evicted"] == 1 and r["eviction_deferred"] == ceiling - drv.cap, r


def test_a_flagged_entry_of_a_claimed_goal_is_not_protected(drv, capsys):
    """Scope: the ledger widens WHICH GOALS are protected, not WHICH ENTRIES. A flagged entry is
    carrier-backed (guard-6181), so a lane of flagged entries evicts its oldest as it always did."""
    ids = [f"g-c-{i:03d}" for i in range(drv.cap)]
    seed = [_e(g, i, load_bearing=True) for i, g in enumerate(ids)]
    res = drv.run(seed, [], [_new("g-x-001")], claimed=ids, capsys=capsys)
    assert res.archived == [ids[0]], res.archived
    assert res.resps[0]["evicted"] == 1 and res.resps[0]["eviction_deferred"] == 0, res.resps[0]


@pytest.mark.parametrize("fault", ["dir", "bytes"])
def test_an_unreadable_ledger_adds_no_protection_and_fails_no_append(drv, capsys, fault):
    """FAIL-OPEN: a ledger that cannot be read (a directory in its place, or bytes that do not decode)
    must not fail a capture append. The policy falls back to the hand-off rows alone, so the released
    unit is evicted as it was before the ledger existed. MUTATION (catch OSError only): the `bytes`
    row raises out of the append."""
    _, res = _released_unit(drv, capsys, claimed=["g-r-001"], ledger=fault)
    assert len(res.resps) == 4, res.resps
    assert res.archived[0] == "g-r-001", res.archived


# ─────────────────────────── the policy helper's contract ───────────────────────────

def _lane(spec):
    """spec: [(goal, flagged)] oldest first."""
    return [_e(g, i, load_bearing=f) for i, (g, f) in enumerate(spec)]


def test_enforce_slot_limit_skips_a_protected_victim_for_the_next_oldest_peer():
    arr = _lane([("p0", False), ("p1", False), ("u2", False), ("u3", False)])
    assert wm.enforce_slot_limit(arr, 3, protect=lambda x: x["goal_id"].startswith("p")) == 1
    assert [x["goal_id"] for x in arr] == ["p0", "p1", "u3"]


def test_enforce_slot_limit_stops_without_spinning_when_every_candidate_is_protected():
    arr = _lane([("p0", False), ("p1", False), ("p2", False), ("p3", False)])
    calls = []

    def protect(x):
        calls.append(x["goal_id"])
        return True

    assert wm.enforce_slot_limit(arr, 2, protect=protect) == 0
    assert len(arr) == 4, "a lane whose candidates are all protected is left over cap"
    assert len(calls) <= 2 * len(arr), f"the loop must stop, not retry: {calls}"


def test_enforce_slot_limit_never_crosses_into_the_other_flag_class():
    """: every UNFLAGGED peer is protected and an unprotected FLAGGED one exists: the
    lane stays over cap rather than hand the reserved unflagged share to flagged
    peers (the inversion the floor exists to prevent)."""
    arr = _lane([("p0", False), ("p1", False), ("p2", False), ("f3", True)])
    assert wm.enforce_slot_limit(arr, 3, protect=lambda x: x["goal_id"].startswith("p")) == 0
    assert len(arr) == 4


def test_enforce_slot_limit_never_picks_the_newcomer_as_the_alternative():
    arr = _lane([("p0", False), ("p1", False), ("p2", False)])
    newcomer = arr[2]
    assert wm.enforce_slot_limit(arr, 2, item=newcomer, protect=lambda x: x["goal_id"] in ("p0", "p1")) == 0
    assert newcomer in arr and len(arr) == 3


def test_enforce_slot_limit_without_protect_is_unchanged():
    spec = [("a", True)] * 7 + [("b", False)] * 5
    plain = _lane(spec)
    again = _lane(spec)
    assert wm.enforce_slot_limit(plain, 10) == wm.enforce_slot_limit(again, 10, protect=None) == 2
    assert [x["goal_id"] for x in plain] == [x["goal_id"] for x in again]


# ─────────────────────────── the two copies agree ───────────────────────────

def _protect_body(path: Path) -> list:
    """The stripped lines of the nested `_protect` predicate: from its first body
    line to the first non-blank line indented less than that body."""
    lines = path.read_text(encoding="utf-8").splitlines()
    at = [n for n, l in enumerate(lines) if l.strip() == "def _protect(entry):"]
    assert len(at) == 1, f"{path.name}: expected exactly one `_protect` predicate, found {len(at)}"
    first = lines[at[0] + 1]
    indent = len(first) - len(first.lstrip())
    body = []
    for l in lines[at[0] + 1:]:
        if l.strip() and (len(l) - len(l.lstrip())) < indent:
            break
        if l.strip():
            body.append(l.strip())
    return body


def test_the_two_protect_predicates_are_the_same_text():
    body = _protect_body(WM_SRC)
    assert len(body) >= 4, f"the predicate should have been captured whole: {body}"
    assert body == _protect_body(DAEMON_SRC)


def _worked_block(path: Path) -> list:
    """The stripped lines that build the protected-goal set: from `_worked = set()` up to the nested
    `_protect` predicate. The two copies differ in ONE token, how each names the Body WM path."""
    lines = path.read_text(encoding="utf-8").splitlines()
    at = [n for n, l in enumerate(lines) if l.strip() == "_worked = set()"]
    assert len(at) == 1, f"{path.name}: expected exactly one `_worked = set()`, found {len(at)}"
    block = []
    for l in lines[at[0]:]:
        if l.strip() == "def _protect(entry):":
            break
        if l.strip():
            block.append(l.strip().replace("_wm_path(ctx)", "wm_path()"))
    return block


def test_the_two_protected_goal_sets_are_built_from_the_same_text():
    block = _worked_block(WM_SRC)
    assert len(block) >= 9 and any("BODY_CLAIMS_LEDGER" in l for l in block), block
    assert block == _worked_block(DAEMON_SRC)


def test_the_ledger_has_one_name_in_the_writer_and_both_readers():
    """MUTATION (rename it in one place): a reader looks for a file the writer never makes, every
    claim goes unprotected, and no scenario above notices because each seeds the ledger by the
    writer's name."""
    found = re.search(r'^BODY_CLAIMS_LEDGER\s*=\s*"([^"]+)"', DAEMON_SRC.read_text(encoding="utf-8"), re.M)
    assert found, "the daemon copy defines no BODY_CLAIMS_LEDGER"
    assert wm.BODY_CLAIMS_LEDGER == body_progress.CLAIMS_FILENAME == found.group(1)


# ─────────────────────────── what the operator is told ───────────────────────────

def _stub(response: str) -> str:
    return (
        "rt_url_encode() { printf '%s' \"$1\"; }\n"
        "rt_call() {\n"
        "    while [ $# -gt 0 ]; do shift; done\n"
        "    printf '%s' " + json.dumps(response) + "\n"
        "    return 0\n"
        "}\n"
        "rt_try_autospawn() { return 1; }\n"
        "rt_no_daemon_error() { echo 'stub: no daemon' >&2; exit 1; }\n"
    )


def _wrapper_stderr(tmp_path: Path, response: dict) -> str:
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "wm-append.sh").write_text(WRAPPER.read_text(encoding="utf-8"), encoding="utf-8")
    (scripts / "_stdin_body.sh").write_bytes(WRAPPER.with_name("_stdin_body.sh").read_bytes())
    (scripts / "_runtime.sh").write_text(_stub(json.dumps(response)), encoding="utf-8")
    proc = subprocess.run(
        [BASH, (scripts / "wm-append.sh").as_posix(), LANE],
        input='{"observation": "x"}', text=True, capture_output=True, timeout=60,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path)})
    assert proc.returncode == 0, proc.stderr
    return proc.stderr


def test_the_archive_line_no_longer_promises_a_replay(tmp_path):
    shown = _wrapper_stderr(tmp_path, {"ok": True, "slot": LANE, "evicted": 1, "evicted_archived": 1,
                                       "eviction_deferred": 0, "eviction_deferred_reason": None})
    line = next(l for l in shown.splitlines() if l.startswith("[wm-append] archived:"))
    assert "recoverable, not lost" not in shown
    assert "RECORD, not a delivery" in line and "no process reads it" in line, line
    assert "load_bearing set to true" in line and "experience-add.sh" in line, line


def test_the_wrapper_names_the_protected_entries_when_the_reason_says_so(tmp_path):
    base = {"ok": True, "slot": LANE, "evicted": 0, "evicted_archived": 0, "eviction_deferred": 2}
    kept = _wrapper_stderr(tmp_path / "a", {**base, "eviction_deferred_reason": "readable_protected"})
    assert "KEPT:" in kept and "goal this Body completed" in kept, kept
    assert "ARCHIVE WRITE FAILED" not in kept, kept
    # The control that lets the assertion above fail: the same response with the
    # archive-failure reason (and the pre-field shape with none) prints the old line.
    for i, reason in enumerate(("archive_failed", None)):
        resp = {**base, "eviction_deferred_reason": reason} if reason else dict(base)
        shown = _wrapper_stderr(tmp_path / f"b{i}", resp)
        assert "ARCHIVE WRITE FAILED" in shown and "KEPT:" not in shown, (reason, shown)


def test_a_real_daemon_response_drives_the_wrapper_end_to_end(tmp_path):
    done, seed = _completed_seed(DAEMON_CAP)
    res = DaemonDriver().run(seed, done, [_new("g-x-001")])
    assert res.resps[0]["eviction_deferred_reason"] == "readable_protected", res.resps[0]
    shown = _wrapper_stderr(tmp_path, res.resps[0])
    assert "KEPT:" in shown and "goal this Body completed" in shown, shown


def _line(shown: str, marker: str) -> str:
    return next(l for l in shown.splitlines() if marker in l)


def test_the_wrapper_states_popped_and_kept_side_by_side_and_makes_no_false_all_clear(tmp_path):
    """ (iv): one call can POP an unprotected victim and KEEP the protected rest, and the
    KEPT line used to say "Nothing was lost by this append" beside "N older entries evicted".
    MUTATION (restore the unconditional sentence): the first assertion fails on the mixed response."""
    mixed = {"ok": True, "slot": LANE, "evicted": 2, "evicted_archived": 2, "eviction_deferred": 3,
             "eviction_deferred_reason": "readable_protected"}
    shown = _wrapper_stderr(tmp_path / "a", mixed)
    kept = _line(shown, "KEPT:")
    assert "POPPED by this append: 2" in kept and "KEPT over the cap: 3" in kept, kept
    assert "DID remove 2 other entries" in kept, kept
    assert "Nothing was lost by this append" not in shown, shown
    assert "older entries evicted" in shown, "the line this one must not contradict is still printed"
    # The singular reads as a number, not as a plural.
    one = _line(_wrapper_stderr(tmp_path / "b", {**mixed, "evicted": 1, "evicted_archived": 1}), "KEPT:")
    assert "POPPED by this append: 1" in one and "DID remove 1 other entry" in one, one
    # Control: with nothing popped the all-clear is TRUE, and it is still said, beside the zero.
    quiet = _line(_wrapper_stderr(tmp_path / "c", {**mixed, "evicted": 0, "evicted_archived": 0}), "KEPT:")
    assert "POPPED by this append: 0" in quiet and "KEPT over the cap: 3" in quiet, quiet
    assert "Nothing was lost by this append." in quiet and "DID remove" not in quiet, quiet


def test_the_archive_failure_line_states_the_same_two_counts(tmp_path):
    """The other branch that prints a kept count had the same all-clear ("Nothing was lost")."""
    resp = {"ok": True, "slot": LANE, "evicted": 1, "evicted_archived": 1, "eviction_deferred": 3,
            "eviction_deferred_reason": "archive_failed"}
    shown = _wrapper_stderr(tmp_path / "a", resp)
    failed = _line(shown, "ARCHIVE WRITE FAILED")
    assert "POPPED by this append: 1" in failed and "KEPT over the cap: 3" in failed, failed
    assert "DID remove 1 other entry" in failed and "Nothing was lost by this append" not in shown, shown
    quiet = _line(_wrapper_stderr(tmp_path / "b", {**resp, "evicted": 0, "evicted_archived": 0}),
                  "ARCHIVE WRITE FAILED")
    assert "Nothing was lost by this append." in quiet, quiet


def test_a_real_daemon_response_that_both_popped_and_kept_drives_the_wrapper(tmp_path):
    """The mixed case end to end, from a real daemon: a unit released with progress, then append 3
    pops the previous newcomer and keeps the protected rest."""
    _, res = _released_unit(DaemonDriver(), None, claimed=["g-r-001"])
    mixed = res.resps[2]
    assert (mixed["evicted"], mixed["eviction_deferred"]) == (1, 2), mixed
    shown = _wrapper_stderr(tmp_path, mixed)
    kept = _line(shown, "KEPT:")
    assert "POPPED by this append: 1" in kept and "KEPT over the cap: 2" in kept, kept
    assert "Nothing was lost by this append" not in shown, shown
