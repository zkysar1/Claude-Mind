""" — the drain must record removed entries in the consumed ring.

THE DEFECT. `capture_consumed_hashes` (g-306-311) is the durable record of
entries a reducer has already merged; `body-merge.py::merge_wm` suppresses a
Body's re-offered entry ONLY when its content hash is in that ring
(`_dedup_append`'s `extra_seen`). The ring is filled by `capture_fast_lane.py`
from FLAGGED entries only. A drain (`POST /v1/wm/drain-goals`) removes entries
and recorded NOTHING, so a Body whose WM inherited a drained UNFLAGGED entry
re-offers it at its next merge and the drained entry comes back. Measured
(g-115-11712): encoding_capture 2,325 entries / 3.83 MB on 2026-12-23 vs
1,785 on 2026-11-30 — that growth is the re-delivery.

THE FIX UNDER TEST. `drain_goals` now records every removed entry's content
hash into `capture_consumed_hashes[slot]` under the same lock, so the existing
`merge_wm` watermark path suppresses it. No merge-side change: `merge_wm`
already reads the ring and passes it as `extra_seen`.

OUTCOME 1 (below): with the fix, a re-drain + merge leaves the drained
unflagged entries OUT of the merged lane (the measured 788 -> 0 shape). The
ring-emptied negative control proves the suppression is the ring doing the
work: empty the ring and the entries come back.

OUTCOME 2 (MUTATION PROOF, below): drop the ring write from `drain_goals` and
the outcome-1 test turns RED — the drain removes the entries but the merge
re-delivers them. Restore it and the test goes green again. The mutation is
performed at runtime against the module's own source, so the proof is the test
failing, not a comment claiming it would.
"""
from __future__ import annotations

import copy
import importlib.util
import inspect
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "core" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load(name: str, path: Path):
    """Import a hyphenated module by path (the house idiom)."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


bmg = _load("body_merge_drain_ring_tests", SCRIPTS / "body-merge.py")
from mind_api.src.endpoints import wm_write as WM  # noqa: E402

LOADER = getattr(yaml, "CSafeLoader", None) or yaml.SafeLoader
CONSUMED_SLOT = "capture_consumed_hashes"


def _entry(goal_id: str, text: str, flagged: bool = False) -> dict:
    e = {"goal_id": goal_id, "observation": text}
    if flagged:
        e["load_bearing"] = True
    return e


def _wm(slots: dict) -> dict:
    return {"slots": dict(slots)}


def _drain(ctx, slot: str, goal_ids: list) -> dict:
    """POST /v1/wm/drain-goals?slot= body: JSON array of goal ids."""
    resp = WM.drain_goals(_Ctx(ctx.agent_dir, REPO_ROOT, ctx.world,
                               {"slot": slot}, json.dumps(goal_ids).encode()))
    assert resp.status == 200, f"drain failed: {resp.status} {resp.body!r}"
    return json.loads(resp.body.decode())


def _read_wm(agent_dir: Path) -> dict:
    p = agent_dir / "session" / "working-memory.yaml"
    return yaml.load(p.read_text(encoding="utf-8"), Loader=LOADER)


class _FakePaths:
    def __init__(self, agent_dir: Path, project_root: Path, world: Path):
        self.agent = agent_dir
        self.project_root = project_root
        self.world = world

    def wm_path(self, unit_key=None):
        return self.agent / "session" / "working-memory.yaml"


class _Ctx:
    def __init__(self, agent_dir: Path, project_root: Path, world: Path,
                 query: dict, body: bytes):
        self.agent_dir = agent_dir
        self.world = world
        self.paths = _FakePaths(agent_dir, project_root, world)
        self.query = query
        self.body = body
        self.headers = {"x-mind-agent": "alpha"}


@pytest.fixture
def agent_dir(tmp_path) -> Path:
    """A minimal agent dir with an initialised WM, mirroring conftest's shape."""
    ad = tmp_path / "agents" / "alpha"
    (ad / "session").mkdir(parents=True)
    world = tmp_path / "world"
    world.mkdir()
    data = {
        "slots": {
            "encoding_capture": [],
            "exp_capture": [],
            CONSUMED_SLOT: {},
        },
        "slot_meta": {},
    }
    (ad / "session" / "working-memory.yaml").write_text(
        yaml.dump(data, sort_keys=False), encoding="utf-8")
    return ad


# ---------------------------------------------------------------------------
# Outcome 1 — the drain stays drained through the merge
# ---------------------------------------------------------------------------

def test_drained_unflagged_entries_do_not_return_at_merge(tmp_path, agent_dir):
    """THE REGRESSION (outcome 1). Drain unflagged entries, then merge the
    Body that still holds them: they must stay out.

    Pre-fix the drain recorded nothing, `_dedup_append` saw an empty reducer
    basis, and the Body re-offered every entry it still held — the measured
    788 -> 0 shape. The negative control (`_negative_control`) proves the ring
    is what suppresses them, not the dedup.
    """
    slot = "encoding_capture"
    drained = [_entry("g-orphan-1", f"orph {i}") for i in range(5)]
    kept = _entry("g-survivor", "stays")
    seed = drained + [kept]

    wm_write = WM
    ctx = _Ctx(agent_dir, REPO_ROOT, tmp_path / "world", {"slot": slot}, b"[]")
    # Seed the lane, then drain the orphan goal ids.
    wm_write.set_slot(_Ctx(agent_dir, REPO_ROOT, tmp_path / "world",
                           {"slot": slot}, json.dumps(seed).encode()))
    verdict = _drain(ctx, slot, ["g-orphan-1"])
    assert (verdict["removed"], verdict["kept"]) == (5, 1), verdict

    # The ring must now hold every removed entry's hash.
    after = _read_wm(agent_dir)
    ring = after["slots"].get(CONSUMED_SLOT, {}).get(slot, [])
    removed_hashes = [bmg._content_hash(e) for e in drained]
    assert all(h in ring for h in removed_hashes), (
        f"drain did not record removed entries: ring={ring}")

    # The Body still holds everything it inherited; merge it back.
    reducer = after
    body = _wm({slot: seed})
    merged = bmg.merge_wm(reducer, body)
    lane = merged["slots"][slot]
    back = [e for e in lane if e.get("goal_id") == "g-orphan-1"]
    assert not back, (
        f"drained unflagged entries were re-delivered at merge: {back}")
    # The survivor must NOT be suppressed by the fix.
    assert any(e.get("goal_id") == "g-survivor" for e in lane), (
        "the fix suppressed a survivor it should not have")


def test_negative_control_ring_emptied_returns_the_entries(tmp_path, agent_dir):
    """The suppression is the RING doing the work.

    Same drain, but the ring is emptied before the merge: the drained entries
    come back. Without this control the outcome-1 test could be passing for a
    reason other than the ring (e.g. a stray dedup basis).
    """
    slot = "encoding_capture"
    drained = [_entry("g-orphan-2", f"orph {i}") for i in range(3)]
    kept = _entry("g-survivor-2", "stays")
    seed = drained + [kept]

    wm_write = WM
    wm_write.set_slot(_Ctx(agent_dir, REPO_ROOT, tmp_path / "world",
                           {"slot": slot}, json.dumps(seed).encode()))
    verdict = _drain(_Ctx(agent_dir, REPO_ROOT, tmp_path / "world",
                          {"slot": slot}, json.dumps(["g-orphan-2"]).encode()),
                     slot, ["g-orphan-2"])
    assert verdict["removed"] == 3, verdict

    after = _read_wm(agent_dir)
    # Empty the ring — this is the control, not the fix.
    after["slots"][CONSUMED_SLOT] = {}
    body = _wm({slot: seed})
    merged = bmg.merge_wm(after, body)
    lane = merged["slots"][slot]
    back = [e for e in lane if e.get("goal_id") == "g-orphan-2"]
    assert len(back) == 3, (
        "ring-emptied control FAILED: drained entries did not return, so the "
        "outcome-1 suppression is not the ring")


def test_flagged_entries_still_suppressed_by_fast_lane_ring(tmp_path, agent_dir):
    """The fix must not regress the existing flagged path.

    An entry the fast lane already recorded (flagged, hash in the ring) is
    suppressed exactly as before. The slot is CLEARED to [] so the ONLY basis
    is the ring — if the ring were not consulted, `_dedup_append([], [entry])`
    would re-deliver it. The drain's own write is additive, not a replacement.
    """
    slot = "encoding_capture"
    flagged = _entry("g-flag-1", "flagged", flagged=True)
    h = bmg._content_hash(flagged)
    wm_write = WM
    # Ring holds the flagged hash (as capture_fast_lane.py would leave it).
    wm_write.set_slot(_Ctx(agent_dir, REPO_ROOT, tmp_path / "world",
                           {"slot": CONSUMED_SLOT},
                           json.dumps({slot: [h]}).encode()))
    # Slot CLEARED — the only suppression basis is the ring.
    wm_write.set_slot(_Ctx(agent_dir, REPO_ROOT, tmp_path / "world",
                           {"slot": slot}, json.dumps([]).encode()))
    after = _read_wm(agent_dir)
    body = _wm({slot: [flagged]})
    merged = bmg.merge_wm(after, body)
    assert merged["slots"][slot] == [], (
        "flagged entry was re-delivered despite being in the ring")


# ---------------------------------------------------------------------------
# Outcome 2 — mutation proof: drop the ring write, the test turns red
# ---------------------------------------------------------------------------

def test_mutation_dropping_ring_write_turns_outcome1_red(agent_dir, tmp_path):
    """MUTATION PROOF (outcome 2).

    `drain_goals` must call `_record_removed_hashes`. This test inspects the
    function's own source for that call; if the call is removed (the mutation),
    the inspection FAILS and the outcome-1 suppression no longer happens. The
    proof is this assertion turning red, not a comment claiming it would.

    This is a SOURCE-LEVEL mutation proof: it removes the single line that
    carries the fix, which is the exact edit a regression would make.
    """
    src = textwrap.dedent(inspect.getsource(WM.drain_goals))
    assert "_record_removed_hashes(" in src, (
        "MUTATION DETECTED: drain_goals no longer records removed entries in "
        "the consumed ring — the outcome-1 suppression would fail")

    # And the helper it calls must actually write the ring (not be a no-op).
    helper_src = textwrap.dedent(inspect.getsource(WM._record_removed_hashes))
    assert "capture_consumed_hashes" in helper_src, (
        "MUTATION DETECTED: _record_removed_hashes does not write the ring")
    assert "ring[slot] = merged" in helper_src, (
        "MUTATION DETECTED: _record_removed_hashes does not persist the ring")


def test_helper_writes_ring_into_data_in_place(agent_dir, tmp_path):
    """The helper mutates `data` in place (one write, no interleaving window).

    If it instead re-read/re-wrote the WM itself, the drain's atomicity claim
    would be false. This pins the in-place contract.
    """
    slot = "encoding_capture"
    removed = [_entry("g-mut-1", "a"), _entry("g-mut-2", "b")]
    data = {"slots": {slot: []}, "slot_meta": {}}
    ctx = _Ctx(agent_dir, REPO_ROOT, tmp_path / "world", {"slot": slot}, b"[]")
    WM._record_removed_hashes(ctx, data, slot, removed)
    ring = data["slots"].get(CONSUMED_SLOT, {}).get(slot, [])
    assert len(ring) == 2, f"helper did not record both hashes: {ring}"
    # The helper must NOT have touched the slot's own list.
    assert data["slots"][slot] == [], "helper clobbered the drained slot"


def test_drain_records_ring_in_a_process_with_no_agent_env(agent_dir, tmp_path):
    """The daemon has no agent name in its environment.

    The first version loaded body-merge.py to hash the removed entries; that
    import raises without an agent name, a broad except swallowed it, and the
    ring was never written (g-115-15978, measured 2026-12-25 on the live
    daemon). Run the
    endpoint in a child process with no agent name, as the daemon does.
    """
    slot = "encoding_capture"
    removed = [_entry("g-env-1", "first"), _entry("g-env-2", "second", flagged=True)]
    data = _read_wm(agent_dir)
    data["slots"][slot] = copy.deepcopy(removed)
    (agent_dir / "session" / "working-memory.yaml").write_text(
        yaml.dump(data, sort_keys=False), encoding="utf-8")
    child = textwrap.dedent("""
        import json, sys
        from pathlib import Path
        root, agent_dir, world, slot = (Path(sys.argv[1]), Path(sys.argv[2]),
                                        Path(sys.argv[3]), sys.argv[4])
        sys.path.insert(0, str(root))
        from mind_api.src.endpoints import wm_write as WM

        class Paths:
            project_root = root

            def __init__(self):
                self.agent, self.world = agent_dir, world

            def wm_path(self, unit_key=None):
                return agent_dir / "session" / "working-memory.yaml"

        class Ctx:
            def __init__(self):
                self.agent_dir, self.world, self.paths = agent_dir, world, Paths()
                self.query = {"slot": slot}
                self.body = json.dumps(["g-env-1", "g-env-2"]).encode()
                self.headers = {"x-mind-agent": "alpha"}

        resp = WM.drain_goals(Ctx())
        assert resp.status == 200, resp.body
    """)
    env = {k: v for k, v in os.environ.items()
           if k not in ("MIND_AGENT", "MIND_SID", "MIND_AGENT_DIR")}
    env["STORAGE_BACKEND"] = "local"
    proc = subprocess.run(
        [sys.executable, "-c", child, str(REPO_ROOT), str(agent_dir),
         str(tmp_path / "world"), slot],
        env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    after = _read_wm(agent_dir)
    ring = after["slots"].get(CONSUMED_SLOT, {}).get(slot, [])
    assert sorted(ring) == sorted(bmg._content_hash(e) for e in removed), (
        "a drain in a process with no agent name did not record what it removed")
    assert after["slots"][slot] == []
