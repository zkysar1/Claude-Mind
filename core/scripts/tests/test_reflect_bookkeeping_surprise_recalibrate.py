"""reflect-bookkeeping surprise-recalibrate: review-hypotheses Step 4.3 (E10).

The step used to be a hand loop the model ran per cited tree node: a
tree-read.sh, arithmetic on the confidence, and a tree-update.sh --batch per
node. The subcommand does the reads, the arithmetic and ONE batch write. These
tests pin the gate (surprise >= 7 and CORRECTED), the arithmetic, the single
batch, the per-node retry, and the skill text that calls it.
"""

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


@pytest.fixture(scope="module")
def rbk():
    spec = importlib.util.spec_from_file_location(
        "rbk_recal_under_test", SCRIPTS / "reflect-bookkeeping.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeTree:
    """Stands in for the daemon wrappers: node confidences and recorded batches."""

    def __init__(self, nodes, refuse_batches_over=None, refuse_keys=()):
        self.nodes = dict(nodes)
        self.batches = []
        self.refuse_over = refuse_batches_over
        self.refuse_keys = set(refuse_keys)

    def __call__(self, name, *argv, stdin=None):
        if name == "tree-read.sh":
            key = argv[1]
            if key not in self.nodes:
                return 1, "", "node not found"
            return 0, json.dumps({"key": key, "confidence": self.nodes[key]}), ""
        assert name == "tree-update.sh" and argv == ("--batch",)
        ops = json.loads(stdin)["operations"]
        keys = {op["key"] for op in ops}
        if (self.refuse_over and len(ops) > self.refuse_over) or keys & self.refuse_keys:
            return 1, "", "refused"
        self.batches.append(ops)
        for op in ops:
            if op["field"] == "confidence":
                self.nodes[op["key"]] = op["value"]
        return 0, "{}", ""


def _run(rbk, monkeypatch, capsys, fake, keys, surprise=8.0, outcome="CORRECTED"):
    monkeypatch.setattr(rbk, "_run_wrapper", fake)
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        keys if isinstance(keys, str) else json.dumps(keys)))
    args = type("A", (), {"surprise": surprise, "outcome": outcome})()
    with pytest.raises(SystemExit) as ex:
        rbk.cmd_surprise_recalibrate(args)
    return ex.value.code, json.loads(capsys.readouterr().out)


def test_every_change_goes_out_in_one_batch(rbk, monkeypatch, capsys):
    fake = FakeTree({"a": 0.8, "b": 0.33, "c": 0.0})
    code, out = _run(rbk, monkeypatch, capsys, fake, ["a", "b", "c", "a"])
    assert code == 0 and out["applies"] is True
    assert len(fake.batches) == 1 and len(fake.batches[0]) == 4
    assert fake.nodes == {"a": 0.75, "b": 0.28, "c": 0.0}
    assert out["at_floor"] == ["c"]
    stamps = [op for op in fake.batches[0] if op["field"] == "last_update_trigger"]
    assert {op["value"] for op in stamps} == {"surprise-recalibration"}


@pytest.mark.parametrize("surprise,outcome", [(6.9, "CORRECTED"), (9, "CONFIRMED")])
def test_outside_the_gate_nothing_is_read_or_written(rbk, monkeypatch, capsys,
                                                    surprise, outcome):
    fake = FakeTree({"a": 0.8})
    code, out = _run(rbk, monkeypatch, capsys, fake, ["a"], surprise, outcome)
    assert code == 0 and out["applies"] is False and fake.batches == []
    assert fake.nodes["a"] == 0.8


def test_an_unreadable_node_is_skipped_and_reported(rbk, monkeypatch, capsys):
    fake = FakeTree({"a": 0.5})
    code, out = _run(rbk, monkeypatch, capsys, fake, ["a", "gone"])
    assert code == 1 and out["unreadable"] == ["gone"]
    assert fake.nodes["a"] == 0.45


def test_a_refused_batch_is_retried_node_by_node(rbk, monkeypatch, capsys):
    fake = FakeTree({"a": 0.5, "b": 0.6}, refuse_keys={"b"})
    code, out = _run(rbk, monkeypatch, capsys, fake, ["a", "b"])
    assert code == 1 and out["failed"] == ["b"]
    assert [c["key"] for c in out["recalibrated"]] == ["a"]
    assert fake.nodes == {"a": 0.45, "b": 0.6}


def test_a_missing_confidence_counts_as_zero(rbk, monkeypatch, capsys):
    fake = FakeTree({"a": None})
    code, out = _run(rbk, monkeypatch, capsys, fake, ["a"])
    assert code == 0 and out["at_floor"] == ["a"] and fake.batches == []


def test_bad_input_exits_2(rbk, monkeypatch, capsys):
    assert _run(rbk, monkeypatch, capsys, FakeTree({}), "nope")[0] == 2
    assert _run(rbk, monkeypatch, capsys, FakeTree({}), "[1, 2]")[0] == 2


def test_skill_step_4_3_calls_the_subcommand():
    # Step 4.3 lives in the Mode 1 file since the review-hypotheses split (PR 104).
    text = (REPO / "core/config/review-hypotheses-modes/resolve.md").read_text(
        encoding="utf-8")
    step = text[text.index("4.3  E10 RECALIBRATION"):text.index("### Step 4.5")]
    assert "reflect-bookkeeping.sh surprise-recalibrate" in step
    assert "tree-read.sh --node" not in step
    assert "old_confidence - 0.05" not in step
