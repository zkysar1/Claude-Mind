"""Tests for the measurement-based tree calibration surface ().

The hypothesis-resolution surface (g-306-553) writes a tree calibration row only
when a pipeline record with a `tests_node` link resolves. This surface is the
independent path: a MEASUREMENT of a tree node's claim — a census count, a
re-measured baseline, a verification run — writes one row naming the node, the
verdict, and the evidence.

WHAT IS PINNED HERE, against the goal's three verdict outcomes:

  1. A confirmed claim (verdict survived), a corrected claim (verdict revised)
     and a contradicted claim (verdict refuted) EACH produce a ledger event
     naming node (entry_id), verdict and evidence (evidence_ref).
  2. The row carries the node's declared confidence read from the tree INDEX at
     capture time, and `node_in_index` keeps a null confidence's two causes
     apart (node absent vs node present with no declared value).
  3. The source is "measurement" — distinct from "hypothesis-resolution" — so
     the recurring calibration sweep g-115-400 can separate the two lanes and
     never double count the same judgement.
  4. Degenerate inputs never raise and never fabricate: a bad verdict degrades
     to "unknown", an empty or missing node key writes nothing.
"""
import importlib.util
import json
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[1]

_SPEC = importlib.util.spec_from_file_location(
    "_confidence_ledger_meas_for_test", _SCRIPTS / "_confidence_ledger.py")
L = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(L)

# Minimal index in the real layout: node keys directly under `nodes:`, fields
# one level deeper. Same posture as the hypothesis test: `domain_confidence`
# precedes `confidence` and must never be read as the declared value.
_INDEX = """\
last_updated: '2026-12-15'
nodes:
  measured-node:
    children: []
    domain_confidence: 0.9
    confidence: 0.7
    file: world/knowledge/tree/x/measured-node.md
  bare-node:
    file: world/knowledge/tree/x/bare-node.md
    parent: measured-node
"""


def _world(tmp_path):
    tree = tmp_path / "knowledge" / "tree"
    tree.mkdir(parents=True)
    (tree / "_tree.yaml").write_text(_INDEX, encoding="utf-8")
    return tmp_path


def _rows(world):
    led = world / L.LEDGER_NAME
    if not led.exists():
        return []
    return [json.loads(x) for x in led.read_text(encoding="utf-8").splitlines()
            if x.strip()]


# --------------------------------------------------------------------------
# 1. the three verdicts each land, naming node, verdict and evidence
# --------------------------------------------------------------------------


def test_confirmed_claim_writes_survived_event(tmp_path):
    world = _world(tmp_path)
    L.capture_measurement("measured-node", "survived",
                          evidence_ref="census-2026-12-15",
                          measurement={"count": 42}, world_dir=world)
    rows = _rows(world)
    assert len(rows) == 1
    row = rows[0]
    assert row["entry_id"] == "measured-node"
    assert row["verdict"] == "survived"
    assert row["evidence_ref"] == "census-2026-12-15"
    assert row["store"] == "tree"


def test_corrected_claim_writes_revised_event(tmp_path):
    world = _world(tmp_path)
    L.capture_measurement("measured-node", "revised",
                          evidence_ref="baseline-remeasure", world_dir=world)
    rows = _rows(world)
    assert len(rows) == 1
    assert rows[0]["verdict"] == "revised"
    assert rows[0]["entry_id"] == "measured-node"
    assert rows[0]["evidence_ref"] == "baseline-remeasure"


def test_contradicted_claim_writes_refuted_event(tmp_path):
    world = _world(tmp_path)
    L.capture_measurement("measured-node", "refuted",
                          evidence_ref="falsification-run", world_dir=world)
    rows = _rows(world)
    assert len(rows) == 1
    assert rows[0]["verdict"] == "refuted"
    assert rows[0]["entry_id"] == "measured-node"


def test_all_three_verdicts_in_one_ledger(tmp_path):
    world = _world(tmp_path)
    for verdict, ref in (("survived", "m1"), ("revised", "m2"),
                         ("refuted", "m3")):
        L.capture_measurement("measured-node", verdict,
                               evidence_ref=ref, world_dir=world)
    rows = _rows(world)
    assert len(rows) == 3
    assert {r["verdict"] for r in rows} == {"survived", "revised", "refuted"}
    assert all(r["source"] == L.MEASUREMENT_SOURCE for r in rows)


# --------------------------------------------------------------------------
# 2. declared confidence and node_in_index
# --------------------------------------------------------------------------


def test_row_carries_declared_confidence_from_index(tmp_path):
    world = _world(tmp_path)
    L.capture_measurement("measured-node", "survived",
                          evidence_ref="ref", world_dir=world)
    row = _rows(world)[0]
    assert row["declared_confidence"] == 0.7


def test_bare_node_keeps_null_confidence_and_node_in_index_true(tmp_path):
    world = _world(tmp_path)
    L.capture_measurement("bare-node", "survived",
                          evidence_ref="ref", world_dir=world)
    row = _rows(world)[0]
    assert row["declared_confidence"] is None
    assert row["extra"]["node_in_index"] is True


def test_absent_node_keeps_null_confidence_and_node_in_index_false(tmp_path):
    world = _world(tmp_path)
    L.capture_measurement("no-such-node", "survived",
                          evidence_ref="ref", world_dir=world)
    row = _rows(world)[0]
    assert row["declared_confidence"] is None
    assert row["extra"]["node_in_index"] is False


def test_measurement_detail_is_carried(tmp_path):
    world = _world(tmp_path)
    detail = {"command": "knowledge-model-census.sh --sections ledger",
              "tree_events": 98}
    L.capture_measurement("measured-node", "revised",
                          evidence_ref="census", measurement=detail,
                          world_dir=world)
    row = _rows(world)[0]
    assert row["extra"]["measurement"] == detail


# --------------------------------------------------------------------------
# 3. source distinct from the hypothesis lane ( anti-double-count)
# --------------------------------------------------------------------------


def test_source_is_measurement_not_hypothesis_resolution(tmp_path):
    world = _world(tmp_path)
    assert L.MEASUREMENT_SOURCE == "measurement"
    L.capture_measurement("measured-node", "survived",
                          evidence_ref="ref", world_dir=world)
    row = _rows(world)[0]
    assert row["source"] == "measurement"
    assert row["source"] != L.HYPOTHESIS_SOURCE


# --------------------------------------------------------------------------
# 4. degenerate inputs never raise and never fabricate
# --------------------------------------------------------------------------


def test_bad_verdict_degrades_to_unknown(tmp_path):
    world = _world(tmp_path)
    L.capture_measurement("measured-node", "definitely-not-a-verdict",
                          evidence_ref="ref", world_dir=world)
    rows = _rows(world)
    assert len(rows) == 1
    assert rows[0]["verdict"] == "unknown"


def test_empty_or_missing_node_key_writes_nothing(tmp_path):
    world = _world(tmp_path)
    L.capture_measurement("", "survived", evidence_ref="ref", world_dir=world)
    L.capture_measurement("   ", "survived", evidence_ref="ref", world_dir=world)
    L.capture_measurement(None, "survived", evidence_ref="ref", world_dir=world)
    assert _rows(world) == []


def test_survives_unwritable_ledger(tmp_path, capsys):
    # Same never-raise contract as record_truth_event: a failed audit write
    # must not break the caller. Force the failure by putting a DIRECTORY at
    # the ledger path, so locked_append_jsonl cannot open it for append.
    world = _world(tmp_path)
    led = world / L.LEDGER_NAME
    led.mkdir()
    L.capture_measurement("measured-node", "survived",
                          evidence_ref="ref", world_dir=world)
    captured = capsys.readouterr()
    assert "WARN" in captured.err