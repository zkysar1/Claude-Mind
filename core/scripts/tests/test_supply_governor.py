"""Unit tests for supply-governor.py — Phase 1 of /generate-domain-goals.

`_run` is replaced with a FakeStore so no live store is read. The
load-bearing properties: the boosted set comes from strategic_focus.primary
only, failing open to the lane table; terminal lanes leave the floor and
unreadable ones stay in it; the available predicate follows the skill;
the verdict and batch target follow the skill's two formulas; and a lane
missing from the active dump is read by id.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


def _load():
    spec = importlib.util.spec_from_file_location("supply_governor", str(SCRIPT_DIR / "supply-governor.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mod():
    return _load()


def pend(n, **kw):
    return [dict({"id": f"g-{i}", "status": "pending"}, **kw) for i in range(n)]


def asp(aid, goals, status="active"):
    return {"id": aid, "status": status, "goals": goals}


class FakeStore:
    def __init__(self, active, focus=None, gate=None, by_id=None, fail=()):
        self.active, self.focus, self.gate = active, focus, gate
        self.by_id, self.fail = by_id or {}, set(fail)
        self.calls = []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append((name, argv))
        if name in self.fail:
            return 1, "", "boom"
        if name == "team-state-read.sh":
            return (0, json.dumps(self.focus), "") if self.focus is not None else (1, "", "absent")
        if name == "lane_terminal_check.py":
            lanes = argv[argv.index("--lanes") + 1].split(",")
            g = self.gate or {}
            term = [l for l in lanes if l in g.get("terminal", ())]
            deg = [l for l in lanes if l in g.get("degraded", ())]
            return 0, json.dumps({"in_floor": [l for l in lanes if l not in term],
                                  "excluded_terminal": term, "degraded": deg}), ""
        if name == "aspirations-read.sh":
            if "--active" in argv:
                return 0, json.dumps(self.active), ""
            aid = argv[argv.index("--id") + 1]
            if aid in self.by_id:
                return 0, json.dumps(self.by_id[aid]), ""
            return 1, json.dumps({"error": "not_found"}), ""
        return 2, "", "unexpected"


def test_available_predicate(mod):
    assert mod.available({"status": "pending"})
    assert not mod.available({"status": "blocked"})
    assert not mod.available({"status": "pending", "defer_reason": "x"})
    assert not mod.available({"status": "pending", "blocker_ref": "b-1"})
    assert not mod.available({"status": "pending", "participants": ["agent", "user"]})
    assert not mod.available({"status": "pending", "participants": "user"})
    assert mod.available({"status": "pending", "work_class": "product"}, "product")
    assert not mod.available({"status": "pending", "work_class": "framework"}, "product")
    assert mod.available({"status": "pending"}, "product")      # no work_class counts


def test_healthy(mod, monkeypatch):
    store = FakeStore([asp("asp-1", pend(8)), asp("asp-2", pend(7))], focus={"primary": "asp-1 first"})
    monkeypatch.setattr(mod, "_run", store)
    res = mod.govern(["asp-1", "asp-2"], 6, 15, 25)
    assert res["verdict"] == "healthy" and res["batch_target"] == 0
    assert res["boosted"] == ["asp-1"] and res["boosted_from"] == "strategic_focus.primary"
    assert res["tick"] == "supply healthy: 15 available >= 15; per-lane asp-1=8, asp-2=7; no lane under floor 6"


def test_starved_boosted_lane_sets_target_even_when_total_is_high(mod, monkeypatch):
    store = FakeStore([asp("asp-1", pend(2)), asp("asp-2", pend(40))],
                      focus={"primary": "asp-1 and asp-2", "secondary": "asp-9"})
    monkeypatch.setattr(mod, "_run", store)
    res = mod.govern(["asp-1", "asp-2"], 6, 30, 25)
    assert res["verdict"] == "generate" and res["starved"] == ["asp-1"]
    assert res["batch_target"] == 4 and res["aim"] == ["asp-1", "asp-2"]
    assert "asp-9" not in res["per_lane"]            # secondary is never read


def test_thin_total_with_nothing_starved(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore([asp("asp-1", pend(7)), asp("asp-2", pend(7))],
                                               focus={"primary": "asp-1"}))
    res = mod.govern(["asp-1", "asp-2"], 6, 40, 25)
    assert res["verdict"] == "generate" and res["starved"] == [] and res["batch_target"] == 25
    res = mod.govern(["asp-1", "asp-2"], 6, 20, 25)
    assert res["batch_target"] == 6


def test_batch_cap_bounds_the_deficit(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore([asp("asp-1", []), asp("asp-2", [])],
                                               focus={"primary": "asp-1 asp-2"}))
    res = mod.govern(["asp-1", "asp-2"], 20, 10, 25)
    assert res["starved"] == ["asp-1", "asp-2"] and res["batch_target"] == 25


def test_terminal_lane_leaves_floor_degraded_stays(mod, monkeypatch):
    store = FakeStore([asp("asp-1", []), asp("asp-2", pend(1))], focus={"primary": "asp-1 asp-2"},
                      gate={"terminal": ["asp-1"], "degraded": ["asp-2"]})
    monkeypatch.setattr(mod, "_run", store)
    res = mod.govern(["asp-1", "asp-2"], 6, 1, 25)
    assert res["excluded_terminal"] == ["asp-1"] and res["degraded"] == ["asp-2"]
    assert res["starved"] == ["asp-2"] and res["batch_target"] == 5
    assert "asp-1" not in res["aim"]


def test_exempt_lane_is_not_held_to_floor(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore([asp("asp-1", []), asp("asp-2", pend(9))],
                                               focus={"primary": "asp-1 asp-2"}))
    res = mod.govern(["asp-1", "asp-2"], 6, 9, 25, exempt=["asp-1"])
    assert res["verdict"] == "healthy" and res["exempt"] == ["asp-1"]


def test_focus_absent_fails_open_to_lane_table(mod, monkeypatch):
    store = FakeStore([asp("asp-1", pend(1)), asp("asp-2", pend(9))])
    monkeypatch.setattr(mod, "_run", store)
    res = mod.govern(["asp-1", "asp-2"], 6, 5, 25)
    assert res["boosted_from"] == "fail_open_lane_table" and res["boosted"] == ["asp-1", "asp-2"]
    assert res["starved"] == ["asp-1"]
    monkeypatch.setattr(mod, "_run", FakeStore([asp("asp-1", pend(9))], focus="asp-1 plain string"))
    assert mod.govern(["asp-1"], 6, 5, 25)["boosted"] == ["asp-1"]


def test_paused_lane_read_by_id(mod, monkeypatch):
    store = FakeStore([asp("asp-1", pend(9))], focus={"primary": "asp-1"},
                      by_id={"asp-2": asp("asp-2", pend(3), status="paused")})
    monkeypatch.setattr(mod, "_run", store)
    res = mod.govern(["asp-1", "asp-2"], 6, 5, 25)
    assert res["per_lane"] == {"asp-1": 9, "asp-2": 3}
    assert ("aspirations-read.sh", ("--source", "world", "--id", "asp-2")) in store.calls


def test_unreadable_lane_counts_zero_with_note(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore([asp("asp-1", pend(9))], focus={"primary": "asp-1"}))
    res = mod.govern(["asp-1", "asp-7"], 6, 5, 25)
    assert res["per_lane"]["asp-7"] == 0 and any("asp-7" in n for n in res["notes"])


def test_gate_unreadable_keeps_every_boosted_lane(mod, monkeypatch):
    store = FakeStore([asp("asp-1", pend(1))], focus={"primary": "asp-1"}, fail={"lane_terminal_check.py"})
    monkeypatch.setattr(mod, "_run", store)
    res = mod.govern(["asp-1"], 6, 1, 25)
    assert res["degraded"] == ["asp-1"] and res["starved"] == ["asp-1"]


def test_active_read_failure_is_no_verdict(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore([], focus={"primary": "asp-1"}, fail={"aspirations-read.sh"}))
    res = mod.govern(["asp-1"], 6, 1, 25)
    assert res["failures"] and "verdict" not in res


def test_cli_rejects_bad_lane(mod):
    with pytest.raises(SystemExit) as e:
        mod.main(["--lanes", "asp-1,bogus", "--lane-floor", "6", "--high-water", "9", "--batch-cap", "5"])
    assert e.value.code == 2


def test_wrapper_and_skill_wiring():
    sh = SCRIPT_DIR / "supply-governor.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/supply-governor.py" "$@"' in sh.read_text()
    skill = (PROJECT_ROOT / ".claude" / "skills" / "generate-domain-goals" / "SKILL.md").read_text(encoding="utf-8")
    assert "supply-governor.sh" in skill
