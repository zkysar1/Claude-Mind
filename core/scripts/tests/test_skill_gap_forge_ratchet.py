""" — the forge-claim ratchet reports the detector's count and never raises its floor.

What each case pins, so a later tidy does not turn the ratchet into a vacuous reader:

* `_measure` runs the REAL detector over fixture stores: a phantom forge (a gap marked forged with
  no forged_into) and a dangling gap_ref each count once, and a consistent fixture counts zero. The
  zero is the positive control that the counts above are not a constant.
* An empty scan exits 2 and writes nothing: a store that lost its rows must not read as "no drift".
* The verdict walks seeded -> stable -> regressed -> ratcheted, and a regression keeps the old floor.
* A write that fails AFTER the modifier ran reports `error` and exits 2. A shim that fails before the
  modifier would pass on broken code (test_ratchet_persist_failure_family documents why).
* The exit code is 0 on a regression unless VERIFY_LEARNING_DRIFT_HARD_GATE=1.
"""
import importlib.util
import json
import pathlib
import sys

import pytest
import yaml

_SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

_spec = importlib.util.spec_from_file_location("skill_gap_forge_ratchet", _SCRIPTS / "skill-gap-forge-ratchet.py")
ratchet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ratchet)

COUNTS = {"gaps": 3, "forged_claims": 1, "skills": 2, "gap_refs": 1}


def _fixed(monkeypatch, tmp_path, total, counts=COUNTS):
    path = tmp_path / "audit-baselines.yaml"
    monkeypatch.setattr(ratchet, "BASELINES_PATH", path)
    monkeypatch.setattr(ratchet, "_measure", lambda: {
        "total": total, "breakdown": {"phantom_forge": total, "dangling_ref": 0}, "counts": dict(counts)})
    monkeypatch.delenv("VERIFY_LEARNING_DRIFT_HARD_GATE", raising=False)
    return path


def _run(capsys, *argv):
    rc = ratchet.main(list(argv) + ["--json"])
    return rc, json.loads(capsys.readouterr().out)


def _stores(tmp_path, gaps, skills, skill_dirs):
    meta, world, root = tmp_path / "meta", tmp_path / "world", tmp_path / "root"
    meta.mkdir()
    world.mkdir()
    for name in skill_dirs:
        (root / ".claude" / "skills" / name).mkdir(parents=True)
        (root / ".claude" / "skills" / name / "SKILL.md").write_text("x", encoding="utf-8")
    (meta / "skill-gaps.yaml").write_text(yaml.safe_dump({"gaps": gaps}), encoding="utf-8")
    (world / "forged-skills.yaml").write_text(yaml.safe_dump({"skills": skills}), encoding="utf-8")
    return meta, world, root


def test_measure_counts_a_phantom_and_a_dangling_ref_and_zero_when_consistent(monkeypatch, tmp_path):
    meta, world, root = _stores(
        tmp_path,
        gaps=[{"id": "gap-001", "status": "forged"},                      # phantom: no forged_into
              {"id": "gap-002", "status": "forged", "forged_into": "real"}],
        skills={"real": {"gap_ref": "gap-002"}, "orphan": {"gap_ref": "gap-99"}},  # gap-99 is no gap
        skill_dirs=["real", "orphan"])
    monkeypatch.setattr(ratchet, "META_DIR", meta)
    monkeypatch.setattr(ratchet, "WORLD_DIR", world)
    monkeypatch.setattr(ratchet, "PROJECT_ROOT", root)
    got = ratchet._measure()
    assert got["breakdown"] == {"phantom_forge": 1, "dangling_ref": 1} and got["total"] == 2

    (tmp_path / "clean").mkdir()
    meta2, world2, root2 = _stores(
        tmp_path / "clean", gaps=[{"id": "gap-002", "status": "forged", "forged_into": "real"}],
        skills={"real": {"gap_ref": "gap-002"}}, skill_dirs=["real"])
    monkeypatch.setattr(ratchet, "META_DIR", meta2)
    monkeypatch.setattr(ratchet, "WORLD_DIR", world2)
    monkeypatch.setattr(ratchet, "PROJECT_ROOT", root2)
    assert ratchet._measure()["total"] == 0


def test_empty_scan_exits_2_and_writes_nothing(monkeypatch, tmp_path, capsys):
    path = _fixed(monkeypatch, tmp_path, 0, counts={"gaps": 0, "forged_claims": 0, "skills": 0, "gap_refs": 0})
    assert ratchet.main(["--json"]) == 2
    assert not path.exists()


def test_verdict_walk_never_raises_the_floor(monkeypatch, tmp_path, capsys):
    path = _fixed(monkeypatch, tmp_path, 30)
    rc, out = _run(capsys)
    assert (rc, out["verdict"], out["baseline"]) == (0, "seeded", 30)
    rc, out = _run(capsys)
    assert (rc, out["verdict"], out["baseline"]) == (0, "stable", 30)
    _fixed(monkeypatch, tmp_path, 31)
    rc, out = _run(capsys)
    assert (rc, out["verdict"], out["baseline"]) == (0, "regressed", 30)
    _fixed(monkeypatch, tmp_path, 27)
    rc, out = _run(capsys)
    assert (rc, out["verdict"], out["baseline"]) == (0, "ratcheted", 27)
    stored = yaml.safe_load(path.read_text(encoding="utf-8"))[ratchet.KEY]
    assert stored["baseline"] == 27 and stored["last_verdict"] == "ratcheted"
    assert [h["verdict"] for h in stored["history"]] == ["seeded", "stable", "regressed", "ratcheted"]


def test_hard_gate_env_turns_a_regression_into_exit_1(monkeypatch, tmp_path, capsys):
    _fixed(monkeypatch, tmp_path, 5)
    assert _run(capsys)[0] == 0
    _fixed(monkeypatch, tmp_path, 6)
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    rc, out = _run(capsys)
    assert (rc, out["verdict"]) == (1, "regressed")


def test_a_write_that_fails_after_the_modifier_reports_error(monkeypatch, tmp_path, capsys):
    _fixed(monkeypatch, tmp_path, 4)

    def _fails_after_modifier(path, modifier_fn, initial=None):
        modifier_fn(dict(initial or {}))
        raise OSError("simulated write failure AFTER the modifier ran")

    monkeypatch.setattr(ratchet, "locked_modify_yaml", _fails_after_modifier)
    rc, out = _run(capsys)
    assert rc == 2 and out["verdict"] == "error" and out["baseline"] is None
    assert "did NOT take effect" in out["message"]
