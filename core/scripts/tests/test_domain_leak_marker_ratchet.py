"""Pins the verdict transitions of core/scripts/domain-leak-marker-ratchet.py
plus its persist-failure contract (g-115-10050 outcome 1).

The census is STUBBED rather than run: its own behaviour is pinned in
test_domain_leak_marker_census.py, and this file is about what the ratchet does
with a number.

THE `skipped` TEST IS THE LOAD-BEARING ONE. A census that cannot read its
population raises CensusVoid. A ratchet only shrinks, so a blind run that seeded
a low value would pin the floor under every honest reading afterwards; the void
run must leave the baseline file exactly as it was, and the assertion is on the
FILE, not just the verdict string.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))


def _load():
    spec = importlib.util.spec_from_file_location(
        "domain_leak_marker_ratchet", CORE_SCRIPTS / "domain-leak-marker-ratchet.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def dlmr():
    return _load()


def _measured(files=114, head="abc1234", dirty=0):
    """A (census, provenance) pair shaped exactly like _measure() returns."""
    census = {"marked_files": files, "marker_lines": files, "empty_rationale": 0,
              "mention_only_files": 15, "scope_files": 3957,
              "by_dir": {"core/scripts": files - 2, "core/config": 2}}
    return census, {"head": head, "dirty": dirty}


def _run(dlmr, monkeypatch, capsys, tmp_path, measure, prior=None, argv=("--json",)):
    """Run main() against a temp baselines file; return (result, on_disk)."""
    baselines = tmp_path / "audit-baselines.yaml"
    if prior is not None:
        baselines.write_text(yaml.safe_dump({dlmr.KEY: {"baseline": prior}}), encoding="utf-8")
    monkeypatch.setattr(dlmr, "BASELINES_PATH", baselines)
    monkeypatch.setattr(dlmr, "_measure", measure)
    monkeypatch.setattr(sys, "argv", ["domain-leak-marker-ratchet.py", *argv])
    rc = dlmr.main()
    assert rc == 0, "advisory ratchet must exit 0 without the hard gate"
    result = json.loads(capsys.readouterr().out)
    on_disk = yaml.safe_load(baselines.read_text(encoding="utf-8")) if baselines.exists() else None
    return result, on_disk


def test_seeded_when_no_prior_baseline_and_the_row_names_the_tree(dlmr, monkeypatch, capsys, tmp_path):
    result, on_disk = _run(dlmr, monkeypatch, capsys, tmp_path, lambda: _measured(head="deadbee", dirty=2))
    assert result["verdict"] == "seeded"
    assert result["baseline"] == 114
    entry = on_disk[dlmr.KEY]
    assert entry["baseline"] == 114 and entry["last_verdict"] == "seeded"
    assert entry["scope"] == dlmr.SCOPE
    row = entry["history"][-1]
    assert row["drift_total"] == 114 and row["hostname"]
    assert row["breakdown"]["head"] == "deadbee" and row["breakdown"]["dirty"] == 2
    assert row["breakdown"]["by_dir"] == {"core/scripts": 112, "core/config": 2}


def test_stable_when_unchanged(dlmr, monkeypatch, capsys, tmp_path):
    result, _ = _run(dlmr, monkeypatch, capsys, tmp_path, lambda: _measured(), prior=114)
    assert result["verdict"] == "stable"
    assert result["baseline"] == 114


def test_regressed_never_raises_the_baseline(dlmr, monkeypatch, capsys, tmp_path):
    """A new opt-out must WARN without moving the floor (guard-7161: the MIN merge
    reverts a raised baseline and every peer then reads a false REGRESSED)."""
    result, on_disk = _run(dlmr, monkeypatch, capsys, tmp_path, lambda: _measured(files=117), prior=114)
    assert result["verdict"] == "regressed"
    assert result["current"]["files"] == 117
    assert result["baseline"] == 114, "baseline must NOT be raised on regression"
    assert on_disk[dlmr.KEY]["baseline"] == 114
    assert "+3" in result["message"] and "domain-leak-marker-census.sh --list" in result["message"]


def test_ratcheted_lowers_the_baseline(dlmr, monkeypatch, capsys, tmp_path):
    result, on_disk = _run(dlmr, monkeypatch, capsys, tmp_path, lambda: _measured(files=110), prior=114)
    assert result["verdict"] == "ratcheted"
    assert result["baseline"] == 110
    assert on_disk[dlmr.KEY]["baseline"] == 110


def test_a_void_census_is_skipped_and_leaves_the_baseline_file_untouched(dlmr, monkeypatch, capsys, tmp_path):
    def _void():
        raise dlmr.marker_census.CensusVoid("simulated: git is not available")

    baselines = tmp_path / "audit-baselines.yaml"
    baselines.write_text(yaml.safe_dump({dlmr.KEY: {"baseline": 114}}), encoding="utf-8")
    before = baselines.read_bytes()
    result, on_disk = _run(dlmr, monkeypatch, capsys, tmp_path, _void, prior=None)
    assert result["verdict"] == "skipped" and result["baseline"] == 114
    assert baselines.read_bytes() == before, "a void run modified the baseline file"
    assert on_disk[dlmr.KEY]["baseline"] == 114

    # POSITIVE CONTROL: the same run shape with a readable population does NOT
    # skip. Without it the test passes against a main() that skips unconditionally,
    # the failure direction a lone negative cannot see.
    result2, _ = _run(dlmr, monkeypatch, capsys, tmp_path, lambda: _measured(), prior=114)
    assert result2["verdict"] == "stable"


def test_a_void_census_does_not_seed_when_there_is_no_baseline_yet(dlmr, monkeypatch, capsys, tmp_path):
    def _void():
        raise dlmr.marker_census.CensusVoid("simulated")

    result, on_disk = _run(dlmr, monkeypatch, capsys, tmp_path, _void, prior=None)
    assert result["verdict"] == "skipped" and result["baseline"] is None
    assert on_disk is None, "a blind first run must not create the baseline file"


def test_failed_persist_reports_error_not_the_computed_verdict(dlmr, monkeypatch, capsys, tmp_path):
    """ family contract: never claim a write that did not land."""
    def _boom(path, modifier_fn, initial=None, **kw):
        modifier_fn(dict(initial or {}))      # populate `captured` first
        raise OSError("simulated write failure AFTER the modifier ran")

    monkeypatch.setattr(dlmr, "BASELINES_PATH", tmp_path / "audit-baselines.yaml")
    monkeypatch.setattr(dlmr, "_measure", lambda: _measured())
    monkeypatch.setattr(dlmr, "locked_modify_yaml", _boom)
    monkeypatch.setattr(sys, "argv", ["domain-leak-marker-ratchet.py", "--json"])
    assert dlmr.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] == "error"
    assert result["baseline"] is None
    assert "did NOT take effect" in result["message"]


def test_the_hard_gate_fails_only_a_regression(dlmr, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    baselines = tmp_path / "audit-baselines.yaml"
    baselines.write_text(yaml.safe_dump({dlmr.KEY: {"baseline": 114}}), encoding="utf-8")
    monkeypatch.setattr(dlmr, "BASELINES_PATH", baselines)
    monkeypatch.setattr(sys, "argv", ["domain-leak-marker-ratchet.py", "--json"])
    monkeypatch.setattr(dlmr, "_measure", lambda: _measured(files=115))
    assert dlmr.main() == 1
    capsys.readouterr()
    monkeypatch.setattr(dlmr, "_measure", lambda: _measured(files=114))
    assert dlmr.main() == 0
