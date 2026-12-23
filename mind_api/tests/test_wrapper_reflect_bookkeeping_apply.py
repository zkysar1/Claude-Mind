"""End-to-end pins for reflect-bookkeeping batch-micro --apply and micro-settle ().

core/scripts/tests/test_reflect_bookkeeping_apply.py drives the whole flow against an
in-memory model of the three stores it touches. A model proves the logic, not that the
model is right. This file is the other half: the same flow through the REAL wrappers
(pipeline-read.sh, pipeline-meta-update.sh, wm-ages.sh, wm-set.sh) and an in-process
daemon over a throwaway project root, so a change to a wrapper's output shape, to the
compare-and-set exit code, or to what the daemon stores for a whole-object write fails
here and not on the first live reflect cycle.

Only the slot READER is pointed at the tmp working-memory file: it is the existing
direct-file reader this change did not touch, and it resolves the real agent's file.
"""
from __future__ import annotations

import copy
import importlib.util
import io
import json
import sys
import types
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

pytestmark = pytest.mark.skipif(yaml is None, reason="PyYAML not installed")

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "core" / "scripts"
SCRIPT = SCRIPTS_DIR / "reflect-bookkeeping.py"

SEED_STATS = {
    "confirmed_all_time": 201,
    "corrected_all_time": 137,
    "total_all_time": 361,
    "accuracy_all_time": 0.595,
    "sessions_with_micros": 178,
    "last_session_stats": {"date": "2026-12-01", "total": 9, "confirmed": 1,
                           "corrected": 0, "accuracy_pct": 100.0,
                           "promoted_to_encoding": 0, "by_category": {}},
}


def _import():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("reflect_bookkeeping_e2e", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["reflect_bookkeeping_e2e"] = mod
    spec.loader.exec_module(mod)
    return mod


def _micro(claim, outcome=None, conf=0.6, ts="2026-12-10T10:00:00", **extra):
    m = {"claim": claim, "confidence": conf, "outcome": outcome, "_item_ts": ts,
         "category": "cat-a", "surprise": 0}
    m.update(extra)
    return m


def _seed_slot():
    return [
        _micro("settled yes", "confirmed", 0.8, "2026-12-10T10:00:01"),
        _micro("settled no", "corrected", 0.6, "2026-12-10T10:00:02"),
        _micro("pending alpha", None, 0.5, "2026-12-10T10:00:03", resolves_when="this test settles it"),
        _micro("pending beta", None, 0.6, "2026-12-10T10:00:04", resolves_when="never, in this test"),
    ]


def _post(port, path, query, body):
    url = f"http://127.0.0.1:{port}{path}?" + urllib.parse.urlencode(query)
    req = urllib.request.Request(url, data=body.encode("utf-8"), method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, resp.read().decode("utf-8")


class Env:
    """The throwaway world: file locations plus reads of what the daemon stored."""

    def __init__(self, root, port, mod):
        self.root, self.port, self.mod = root, port, mod
        self.meta_file = root / "world" / "pipeline-meta.json"
        self.wm_file = root / "agents" / "alpha" / "session" / "working-memory.yaml"

    def slot(self):
        data = yaml.safe_load(self.wm_file.read_text(encoding="utf-8")) or {}
        return (data.get("slots") or {}).get("micro_hypotheses") or []

    def update_count(self):
        data = yaml.safe_load(self.wm_file.read_text(encoding="utf-8")) or {}
        return data["slot_meta"]["micro_hypotheses"]["update_count"]

    def stats(self):
        return json.loads(self.meta_file.read_text(encoding="utf-8")).get("micro_hypothesis_stats")

    def claims(self):
        return [m["claim"] for m in self.slot()]

    def run(self, monkeypatch, fn, *args, stdin=None):
        """Run a cmd_* function; return what it emitted, with its exit code under _rc."""
        out = {}

        def fake_emit(payload, rc=0):
            out.update(payload)
            out["_rc"] = rc
            raise SystemExit(rc)

        monkeypatch.setattr(self.mod, "_emit", fake_emit)
        if stdin is not None:
            monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        with pytest.raises(SystemExit):
            fn(*args)
        return out

    def apply(self, monkeypatch, cycle_id, init_stats=False):
        ns = types.SimpleNamespace(apply=True, cycle_id=cycle_id, init_stats=init_stats)
        return self.run(monkeypatch, self.mod.cmd_batch_micro, ns)

    def settle(self, monkeypatch, decisions):
        return self.run(monkeypatch, self.mod.cmd_micro_settle, None, stdin=json.dumps(decisions))


@pytest.fixture
def world(running_daemon, monkeypatch):
    root, port = running_daemon
    mod = _import()
    env = Env(root, port, mod)
    env.meta_file.write_text(json.dumps({
        "last_updated": "2026-12-01T00:00:00",
        "micro_hypothesis_stats": copy.deepcopy(SEED_STATS),
    }), encoding="utf-8")
    status, body = _post(port, "/v1/wm/set", {"slot": "micro_hypotheses"}, json.dumps(_seed_slot()))
    assert status == 200, body
    # The wrappers reach the in-process daemon through RT_DIR, as in test_wrapper_pipeline_meta_update.py.
    monkeypatch.setenv("RT_DIR", str(root / "mind_api" / "state"))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_RUNTIME_DISABLE_SPAWN", "1")
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    monkeypatch.setattr(mod, "_read_micro_hypotheses", env.slot)
    return env


def test_settle_then_apply_through_the_real_wrappers(world, monkeypatch):
    before = world.update_count()
    out = world.settle(monkeypatch, [{"claim_prefix": "pending alpha", "outcome": "confirmed",
                                      "evidence": "the signal this test planted"}])
    assert out["_rc"] == 0, out
    settled = [m for m in world.slot() if m["claim"] == "pending alpha"][0]
    assert settled["outcome"] == "confirmed"
    assert settled["resolved_via"] == world.mod.SETTLE_VIA
    assert settled["resolution_evidence"] == "the signal this test planted"
    assert settled["_item_ts"] == "2026-12-10T10:00:03"
    assert world.update_count() == before + 1                       # one write for the settle
    assert world.claims() == ["settled yes", "settled no", "pending alpha", "pending beta"]

    out = world.apply(monkeypatch, "e2e-1")
    assert out["_rc"] in (0, 1), out                                  # 1 only means calibration flags
    assert out["applied"]["stats"] == "written"
    assert out["applied"]["slot"]["pruned"] == 3 and out["applied"]["slot"]["verified"] is True
    stats = world.stats()
    assert (stats["confirmed_all_time"], stats["corrected_all_time"]) == (203, 138)
    assert stats["total_all_time"] == 203 + 138 + 1                   # derived: one micro still pending
    assert stats["accuracy_all_time"] == round(203 / 341, 3)
    assert stats["sessions_with_micros"] == 179
    assert stats["last_session_stats"]["date"] == world.mod._today()
    assert len(stats["last_apply_by_agent"]["alpha"]["counted"]) == 3
    assert world.claims() == ["pending beta"]

    again = world.apply(monkeypatch, "e2e-1")                         # the same cycle, nothing left to count
    assert again["_rc"] in (0, 1), again
    after = world.stats()
    assert (after["confirmed_all_time"], after["corrected_all_time"]) == (203, 138)
    assert after["sessions_with_micros"] == 179
    assert world.claims() == ["pending beta"]


def test_a_stale_slot_write_is_refused_by_the_real_daemon(world):
    token = world.mod._micro_slot_update_count()
    assert token == world.update_count()
    items = world.slot()
    assert world.mod._write_micro_slot(items, token) == "ok"
    assert world.mod._micro_slot_update_count() == token + 1
    changed = copy.deepcopy(items)
    changed.append(_micro("late arrival"))
    assert world.mod._write_micro_slot(changed, token) == "stale"     # the old token: refused, nothing written
    assert world.slot() == items


def test_a_whole_object_stats_write_reads_back_equal(world):
    stats = copy.deepcopy(SEED_STATS)
    stats["last_apply_by_agent"] = {"alpha": {"cycle_id": "c", "counted": ["0123456789ab", "ba9876543210"]}}
    stats["accuracy_all_time"] = round(203 / 341, 3)
    world.mod._write_micro_stats(stats)
    assert world.mod._read_pipeline_meta()["micro_hypothesis_stats"] == stats
    assert world.stats() == stats


def test_a_world_with_no_stats_object_is_refused_and_nothing_is_written(world, monkeypatch):
    meta = json.loads(world.meta_file.read_text(encoding="utf-8"))
    del meta["micro_hypothesis_stats"]
    world.meta_file.write_text(json.dumps(meta), encoding="utf-8")
    before = (world.update_count(), world.slot())
    out = world.apply(monkeypatch, "e2e-2")
    assert out["_rc"] == 3 and out["error"] == "stats_key_absent", out
    assert (world.update_count(), world.slot()) == before
    assert "micro_hypothesis_stats" not in json.loads(world.meta_file.read_text(encoding="utf-8"))
