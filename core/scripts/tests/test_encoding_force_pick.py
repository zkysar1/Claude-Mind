"""Tests for encoding-force-pick.py (learning-gate forced-encoding pick)."""

import importlib.util
import json
from datetime import date
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "encoding-force-pick.py"
_spec = importlib.util.spec_from_file_location("encoding_force_pick", SCRIPT)
efp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(efp)


class FakeRuntime:
    """Stands in for wm-read / wm-append / tree-read / category-resolve; never touches live WM."""

    def __init__(self, buffer=None, queue=None, nodes=None, categories=None, read_rc=0, append_rc=0):
        self.slots = {"sensory_buffer": json.dumps(buffer) if buffer is not None else "null",
                      "encoding_queue": json.dumps(queue) if queue is not None else "null"}
        self.nodes, self.categories = nodes or {}, categories or {}
        self.read_rc, self.append_rc = read_rc, append_rc
        self.calls = []

    def __call__(self, cmd, stdin=None):
        j = " ".join(cmd)
        self.calls.append((j, stdin))
        if "wm-read.sh" in j:
            slot = cmd[cmd.index("--json") - 1]
            return self.read_rc, self.slots[slot] + "\n", "daemon down" if self.read_rc else ""
        if "wm-append.sh" in j:
            return self.append_rc, "", "refused" if self.append_rc else ""
        if "tree-read.sh" in j:
            key = cmd[-1]
            return (0, json.dumps({"key": key, "file": self.nodes[key]}), "") if key in self.nodes else (1, "", "no node")
        if "category-resolve.sh" in j:
            label = cmd[-1]
            if label in self.categories:
                return 0, json.dumps({"answer": "node", "tree_node": label + "-node", "file": self.categories[label]}) + "\n", ""
            return 0, json.dumps({"answer": "no-category", "reason": "no category has this id"}) + "\n", ""
        raise AssertionError(j)

    def appended(self):
        return [json.loads(v) for c, v in self.calls if "wm-append.sh" in c]


def item(obs, s, cat="infra", goal="g-1-01", target=None):
    d = {"observation": obs, "encoding_score": s, "category": cat, "source_goal": goal}
    if target:
        d["target_article"] = target
    return d


def test_gate_coordination_deferred_passes():
    rt = FakeRuntime(queue=[item("x", 0.9), {"source_goal": "g-1-01", "source_type": "coordination_deferred"}],
                     buffer=[item("y", 0.9)])
    assert efp.gate("g-1-01", "infra", run=rt) == {"verdict": "deferred"}
    assert not any("sensory_buffer" in c for c, _ in rt.calls)


def test_gate_picks_top_related_and_resolves_node_key():
    buf = [item("low", 0.3), item("other goal other cat", 0.95, cat="ui", goal="g-2-01"),
           item("mid", 0.5, cat="infra", goal="g-9-09"), item("best", 0.8, target="infra-health")]
    rt = FakeRuntime(buffer=buf, nodes={"infra-health": "world/knowledge/tree/infra/infra-health.md"})
    out = efp.gate("g-1-01", "infra", run=rt)
    assert out["verdict"] == "force" and out["count"] == 2
    assert out["top"]["observation"] == "best"
    assert out["node"] == {"key": "infra-health", "file": "world/knowledge/tree/infra/infra-health.md"}


def test_gate_none_when_nothing_related():
    rt = FakeRuntime(buffer=[item("a", 0.39), item("b", 0.9, cat="ui", goal="g-2-01")])
    assert efp.gate("g-1-01", "infra", run=rt) == {"verdict": "none", "count": 0}


def test_node_file_target_used_directly():
    rt = FakeRuntime(buffer=[item("a", 0.7, target="world/knowledge/tree/x/y.md")])
    out = efp.gate("g-1-01", "infra", run=rt)
    assert out["node"] == {"key": "y", "file": "world/knowledge/tree/x/y.md"}
    assert not any("tree-read" in c or "category-resolve" in c for c, _ in rt.calls)


def test_falls_back_to_category_registry():
    rt = FakeRuntime(buffer=[item("a", 0.7, target="gone-node")], categories={"infra": "w/t/infra.md"})
    out = efp.gate("g-1-01", "infra", run=rt)
    assert out["node"] == {"key": "infra-node", "file": "w/t/infra.md"} and "node_reason" not in out


def test_no_node_is_null_with_reason():
    rt = FakeRuntime(buffer=[item("a", 0.7, cat="mystery", goal="g-1-01")])
    out = efp.gate("g-1-01", "mystery", run=rt)
    assert out["verdict"] == "force" and out["node"] is None
    assert "no node for category mystery" in out["node_reason"]


def test_drift_reads_both_slots_and_picks_top():
    rt = FakeRuntime(buffer=[item("b1", 0.45, cat="infra")], queue=[item("q1", 0.6, cat="infra")],
                     categories={"infra": "w/t/infra.md"})
    out = efp.drift(run=rt)
    assert out["verdict"] == "force" and out["count"] == 2 and out["top"]["observation"] == "q1"
    assert rt.appended() == []


def test_drift_without_encodable_items_logs_high_debt():
    rt = FakeRuntime(buffer=[item("a", 0.2)], queue=[])
    out = efp.drift(run=rt, today=date(2026, 12, 18))
    assert out == {"verdict": "debt_logged", "count": 0}
    assert rt.appended() == [{"node_key": "general", "reason": "encoding_drift_checkpoint",
                              "source_goal": "periodic-5-goal", "priority": "HIGH", "created": "2026-12-18"}]


def test_drift_dry_run_and_append_failure():
    rt = FakeRuntime()
    assert efp.drift(dry_run=True, run=rt)["would_append"]["reason"] == "encoding_drift_checkpoint"
    assert rt.appended() == []
    rt2 = FakeRuntime(append_rc=1)
    out = efp.drift(run=rt2)
    assert out["verdict"] == "debt_error" and "refused" in out["error"]


def test_unreadable_slot_is_an_error_and_writes_nothing():
    rt = FakeRuntime(read_rc=1)
    assert efp.gate("g", "c", run=rt)["verdict"] == "error"
    assert efp.drift(run=rt)["verdict"] == "error" and rt.appended() == []


def test_scores_tolerate_junk_and_ties_keep_first():
    assert efp.score({"encoding_score": "x"}) == 0.0 and efp.score({}) == 0.0
    assert efp.top_of([item("first", 0.5), item("second", 0.5)])["observation"] == "first"


def test_main_cli(capsys):
    rt = FakeRuntime(buffer=[item("a", 0.9)], categories={"infra": "f.md"})
    efp.main(["gate", "--goal", "g-1-01", "--category", "infra"], run=rt)
    assert json.loads(capsys.readouterr().out)["node"]["file"] == "f.md"


def test_close_digest_item_2_makes_the_learning_gate_call():
    """The hot-path close digest runs the same gate call as the learning-gate skill and reads its real fields."""
    repo = SCRIPT.parents[2]
    digest = (repo / "core/config/iteration-close-digest.md").read_text(encoding="utf-8")
    gate_sec = digest[digest.index("## § LEARNING-GATE"):digest.index("## After learning-gate")]
    item2 = gate_sec[gate_sec.index("\n2. **"):gate_sec.index("\n3. **")]
    call = 'encoding-force-pick.sh gate --goal {goal.id} --category "{goal.category}"'
    skill = (repo / ".claude/skills/aspirations-learning-gate/SKILL.md").read_text(encoding="utf-8")
    assert call in skill and "`%s`" % call in item2
    for verdict in ("force", "deferred", "none", "error"):
        assert "`%s`" % verdict in item2
    assert "nothing was read" in item2 and "no write" in item2
    for field in ("top.observation", "node.file", "node_reason"):
        assert "`%s`" % field in item2
    assert "observation" in efp.TOP_FIELDS
    assert "sensory_buffer" not in item2 and ">= 0.40" not in item2
