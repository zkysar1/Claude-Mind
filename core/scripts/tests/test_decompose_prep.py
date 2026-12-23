"""Unit tests for decompose-prep.py — the lookup half of /decompose.

`_run` is replaced with a FakeStore so no live store is read. The
load-bearing properties: the goal is found in the active dump or, failing
that, in a per-id read of its aspiration; children follow the
parent_goal / exact origin_signal rule; a decomposed goal with a live child
routes to the Step 1.5 no-op and one whose children are all terminal routes
to re-decomposition; dependents exclude children and terminal goals; and the
Step 4 keyword table and the Step 2/3 signals read off the goal.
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
    spec = importlib.util.spec_from_file_location("decompose_prep", str(SCRIPT_DIR / "decompose-prep.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mod():
    return _load()


def g(gid, status="pending", **kw):
    d = {"id": gid, "title": f"title {gid}", "status": status}
    d.update(kw)
    return d


def asp(aid, goals, status="active"):
    return {"id": aid, "title": f"asp {aid}", "status": status, "goals": goals}


class FakeStore:
    def __init__(self, active, by_id=None, fail=()):
        self.active, self.by_id, self.fail = active, by_id or {}, set(fail)
        self.calls = []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append((name, argv))
        if name != "aspirations-read.sh":
            return 2, "", "unexpected"
        if "--active" in argv:
            return (1, "", "down") if "active" in self.fail else (0, json.dumps(self.active), "")
        if "--id" in argv:
            aid = argv[argv.index("--id") + 1]
            if aid in self.by_id:
                return 0, json.dumps(self.by_id[aid]), ""
            return 1, "", "not found"
        return 2, "", "unexpected"


def test_not_found(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore([asp("asp-1", [g("g-001-01")])]))
    res = mod.prep("g-009-01")
    assert res["route"] == "not_found" and res["failures"] == []


def test_evaluate_with_signals_and_context(mod, monkeypatch):
    goal = g("g-001-02", title="Build and document the review dashboard",
             description="evaluate the scores", verification={"outcomes": ["x"]},
             blocked_by=["g-001-01", "g-001-03"], participants=["agent"],
             context_needed=["core/config/profile.yaml"])
    store = FakeStore([asp("asp-1", [g("g-001-01", "completed"), goal, g("g-001-03")])])
    monkeypatch.setattr(mod, "_run", store)
    res = mod.prep("g-001-02", "world")
    assert res["route"] == "evaluate"
    assert res["aspiration"] == {"id": "asp-1", "title": "asp asp-1", "status": "active"}
    sig = res["signals"]
    assert sig["has_verification"] and sig["title_has_and"] and sig["vague_verbs"] == ["build"]
    assert sig["blocked_by_open"] == ["g-001-03"]
    keys = [r["keywords"] for r in res["context_reads"]]
    assert ["evaluate", "score"] in keys and ["document"] in keys and ["review"] in keys
    assert res["context_needed"] == ["core/config/profile.yaml"]
    assert store.calls[0] == ("aspirations-read.sh", ("--source", "world", "--active"))
    assert len(store.calls) == 1          # the aspiration is active: no per-id read


def test_noop_when_a_child_is_live(mod, monkeypatch):
    goals = [g("g-001-01", "decomposed"),
             g("g-001-01-a", "completed", parent_goal="g-001-01"),
             g("g-001-01-b", "blocked", parent_goal="g-001-01"),
             g("g-001-01-c", "pending", origin_signal="decomposition:g-001-01"),
             g("g-001-05", "pending", origin_signal="decomposition: surfaced during g-001-01")]
    monkeypatch.setattr(mod, "_run", FakeStore([asp("asp-1", goals)]))
    res = mod.prep("g-001-01")
    assert res["route"] == "noop_live_children"
    assert [c["id"] for c in res["children"]] == ["g-001-01-a", "g-001-01-b", "g-001-01-c"]
    assert res["live_children"] == ["g-001-01-b", "g-001-01-c"]
    assert res["noop_line"] == ("decompose no-op — g-001-01 already decomposed into 2 live "
                                "children: g-001-01-b, g-001-01-c")


def test_redecompose_when_every_child_is_terminal(mod, monkeypatch):
    goals = [g("g-001-01", "decomposed"), g("g-001-01-a", "completed", parent_goal="g-001-01"),
             g("g-001-01-b", "skipped", parent_goal="g-001-01")]
    monkeypatch.setattr(mod, "_run", FakeStore([asp("asp-1", goals)]))
    res = mod.prep("g-001-01")
    assert res["route"] == "redecompose" and res["live_children"] == []
    assert "noop_line" not in res


def test_child_in_paused_parent_aspiration_is_found(mod, monkeypatch):
    # The goal is in an active aspiration, but its id prefix names a paused one
    # holding no goals here; children parked in the paused aspiration count.
    paused = asp("asp-336", [g("g-336-04", "decomposed"),
                             g("g-336-04-a", "pending", parent_goal="g-336-04")], status="paused")
    store = FakeStore([asp("asp-1", [g("g-001-01")])], by_id={"asp-336": paused})
    monkeypatch.setattr(mod, "_run", store)
    res = mod.prep("g-336-04")
    assert res["route"] == "noop_live_children" and res["live_children"] == ["g-336-04-a"]
    assert res["aspiration"]["status"] == "paused"
    assert ("aspirations-read.sh", ("--id", "asp-336")) in store.calls


def test_dependents_exclude_children_and_terminal(mod, monkeypatch):
    goals = [g("g-001-01"), g("g-001-01-a", parent_goal="g-001-01", blocked_by=["g-001-01"]),
             g("g-001-02", blocked_by=["g-001-01", "g-001-09"]),
             g("g-001-03", "completed", blocked_by=["g-001-01"]),
             g("g-001-04", blocked_by="g-001-01")]
    monkeypatch.setattr(mod, "_run", FakeStore([asp("asp-1", goals)]))
    assert mod.prep("g-001-01")["dependents"] == ["g-001-02", "g-001-04"]


def test_legacy_completion_fields_count_as_verification(mod):
    assert mod.signals(g("x", completion_check="ls"), {})["has_verification"]
    assert not mod.signals(g("x", verification={"outcomes": []}), {})["has_verification"]


def test_context_reads_match_word_starts_only(mod):
    rows = mod.context_reads(g("x", title="Underscore handling", description="documentation of findings"))
    assert [r["keywords"] for r in rows] == [["find"], ["document"]]
    review = mod.context_reads(g("x", title="Review accuracy"))[0]
    assert "pipeline-read.sh --stage resolved" in review["reads"]
    assert "pipeline-read.sh --stage archived" in review["reads"]


def test_read_failure(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore([], fail={"active"}))
    res = mod.prep("g-001-01")
    assert res["failures"] and "route" not in res
    assert mod.main(["g-001-01"]) == 1


def test_asp_id_for(mod):
    assert mod._asp_id_for("g-336-04") == "asp-336"
    assert mod._asp_id_for("g-115-2688-a") == "asp-115"
    assert mod._asp_id_for("weird") is None


def test_wrapper_is_executable_and_execs_script():
    sh = SCRIPT_DIR / "decompose-prep.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/decompose-prep.py" "$@"' in sh.read_text()
