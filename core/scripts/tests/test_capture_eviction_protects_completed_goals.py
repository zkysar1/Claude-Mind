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
"""
from __future__ import annotations

import datetime
import io
import json
import os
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

import wm  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

WRAPPER = CORE_SCRIPTS / "wm-append.sh"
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

    def run(self, seed, completed, appends, *, body=True, sabotage=False, capsys=None):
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

    def run(self, seed, completed, appends, *, body=True, sabotage=False, capsys=None):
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
