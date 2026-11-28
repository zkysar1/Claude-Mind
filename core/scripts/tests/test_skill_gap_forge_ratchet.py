""" — the forge-claim ratchet reports the detector's count and never raises its floor.

What each case pins, so a later tidy does not turn the ratchet into a vacuous reader:

* `_measure` runs the REAL detector over fixture stores: a phantom forge (a gap marked forged that no
  registry row names) and a dangling gap_ref each count once, and a consistent fixture counts zero. The
  zero is the positive control that the counts above are not a constant.
* Only the findings the two stores decide move the floor. A body the tree lacks (pending on a worker ref,
  or on none) and a body git does not track are reported under reported_only and counted as zero, and the
  same fixture carries a store-level phantom that DOES count, so the zero is not a blind reader.
* An empty scan exits 2 and writes nothing: a store that lost its rows must not read as "no drift".
* The verdict walks seeded -> stable -> regressed -> ratcheted, and a regression keeps the old floor.
* While a measuring file differs from origin/main the verdict is unlanded: the reading is printed, the
  baseline file is byte-identical afterwards, and even the hard gate exits 0.
* A write that fails AFTER the modifier ran reports `error` and exits 2. A shim that fails before the
  modifier would pass on broken code (test_ratchet_persist_failure_family documents why).
* The exit code is 0 on a regression unless VERIFY_LEARNING_DRIFT_HARD_GATE=1.
"""
import importlib.util
import json
import pathlib
import subprocess
import sys
from datetime import date, timedelta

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
        "total": total, "breakdown": {"phantom_forge": total, "dangling_ref": 0},
        "reported_only": {"body_missing": 0, "pending_delivery": 0, "untracked_body": 0}, "counts": dict(counts)})
    monkeypatch.setattr(ratchet, "_unlanded", lambda: [])  # landed: the gate has its own cases below
    monkeypatch.delenv("VERIFY_LEARNING_DRIFT_HARD_GATE", raising=False)
    return path


def _run(capsys, *argv):
    rc = ratchet.main(list(argv) + ["--json"])
    return rc, json.loads(capsys.readouterr().out)


def _stores(tmp_path, gaps, skills, skill_dirs):
    meta, world, root = tmp_path / "meta", tmp_path / "world", tmp_path / "root"
    meta.mkdir()
    world.mkdir()
    root.mkdir()
    for name in skill_dirs:
        (root / ".claude" / "skills" / name).mkdir(parents=True)
        (root / ".claude" / "skills" / name / "SKILL.md").write_text("x", encoding="utf-8")
    (meta / "skill-gaps.yaml").write_text(yaml.safe_dump({"gaps": gaps}), encoding="utf-8")
    (world / "forged-skills.yaml").write_text(yaml.safe_dump({"skills": skills}), encoding="utf-8")
    return meta, world, root


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def _init_repo(root):
    """A throwaway repo with one commit; returns that commit."""
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    (root / "base.txt").write_text("base", encoding="utf-8")
    _git(root, "add", "base.txt")
    _git(root, "commit", "-q", "-m", "base")
    return _git(root, "rev-parse", "HEAD")


def _point_at(monkeypatch, meta, world, root):
    monkeypatch.setattr(ratchet, "META_DIR", meta)
    monkeypatch.setattr(ratchet, "WORLD_DIR", world)
    monkeypatch.setattr(ratchet, "PROJECT_ROOT", root)


def test_measure_counts_a_phantom_and_a_dangling_ref_and_zero_when_consistent(monkeypatch, tmp_path):
    meta, world, root = _stores(
        tmp_path,
        gaps=[{"id": "gap-001", "status": "forged"},                      # phantom: no registry row names it
              {"id": "gap-002", "status": "forged", "forged_into": "real"}],
        skills={"real": {"gap_ref": "gap-002"}, "orphan": {"gap_ref": "gap-99"}},  # gap-99 is no gap
        skill_dirs=["real", "orphan"])
    _point_at(monkeypatch, meta, world, root)
    got = ratchet._measure()
    assert got["breakdown"] == {"phantom_forge": 1, "dangling_ref": 1} and got["total"] == 2
    assert got["reported_only"] == {"body_missing": 0, "pending_delivery": 0, "untracked_body": 0}

    (tmp_path / "clean").mkdir()
    meta2, world2, root2 = _stores(
        tmp_path / "clean", gaps=[{"id": "gap-002", "status": "forged", "forged_into": "real"}],
        skills={"real": {"gap_ref": "gap-002"}}, skill_dirs=["real"])
    _point_at(monkeypatch, meta2, world2, root2)
    assert ratchet._measure()["total"] == 0


def test_an_untracked_body_is_reported_and_never_moves_the_floor(monkeypatch, tmp_path):
    meta, world, root = _stores(
        tmp_path, gaps=[{"id": "gap-002", "status": "forged", "forged_into": "real"}],
        skills={"real": {"gap_ref": "gap-002"}}, skill_dirs=["real"])
    _point_at(monkeypatch, meta, world, root)
    _git(root, "init", "-q")
    got = ratchet._measure()
    assert got["reported_only"]["untracked_body"] == 1 and got["total"] == 0
    _git(root, "add", "--", ".claude/skills")
    got = ratchet._measure()
    assert got["reported_only"]["untracked_body"] == 0 and got["total"] == 0


def test_only_the_stores_own_findings_move_the_floor(monkeypatch, tmp_path):
    # One store-level phantom (counts) beside one forged skill with no body anywhere (reported, not counted).
    meta, world, root = _stores(
        tmp_path,
        gaps=[{"id": "gap-001", "status": "forged"},
              {"id": "gap-030", "status": "forged", "forged_into": "fresh"}],
        skills={"fresh": {"gap_ref": "gap-030", "forged_date": date.today().isoformat()}}, skill_dirs=[])
    _point_at(monkeypatch, meta, world, root)
    got = ratchet._measure()
    assert got["total"] == 1 and got["breakdown"] == {"phantom_forge": 1, "dangling_ref": 0}
    assert got["reported_only"] == {"body_missing": 1, "pending_delivery": 0, "untracked_body": 0}


def test_a_missing_body_reads_pending_on_a_worker_ref_and_missing_on_none_and_never_counts(monkeypatch, tmp_path):
    today = date.today()
    meta, world, root = _stores(
        tmp_path, gaps=[{"id": "gap-030", "status": "forged", "forged_into": "fresh"}],
        skills={"fresh": {"gap_ref": "gap-030", "forged_date": today.isoformat()}}, skill_dirs=[])
    base = _init_repo(root)
    body = root / ".claude" / "skills" / "fresh" / "SKILL.md"
    body.parent.mkdir(parents=True)
    body.write_text("x", encoding="utf-8")
    _git(root, "add", "--", ".claude/skills/fresh/SKILL.md")
    _git(root, "commit", "-q", "-m", "forge fresh")
    forged = _git(root, "rev-parse", "HEAD")
    _git(root, "update-ref", "refs/workers/alpha/s1", forged)
    _git(root, "reset", "-q", "--hard", base)  # the tree lacks the body; the worker ref carries it
    _point_at(monkeypatch, meta, world, root)
    got = ratchet._measure()
    assert got["total"] == 0 and got["reported_only"] == {"body_missing": 0, "pending_delivery": 1, "untracked_body": 0}
    _git(root, "update-ref", "-d", "refs/workers/alpha/s1")  # the same skill on no worker ref
    got = ratchet._measure()
    assert got["total"] == 0 and got["reported_only"] == {"body_missing": 1, "pending_delivery": 0, "untracked_body": 0}
    _git(root, "update-ref", "refs/workers/alpha/s1", forged)  # the ref is back, but the forge is past the age-out
    old = (today - timedelta(days=ratchet._detector.PENDING_DAYS + 1)).isoformat()
    (world / "forged-skills.yaml").write_text(
        yaml.safe_dump({"skills": {"fresh": {"gap_ref": "gap-030", "forged_date": old}}}), encoding="utf-8")
    got = ratchet._measure()
    assert got["total"] == 0 and got["reported_only"] == {"body_missing": 1, "pending_delivery": 0, "untracked_body": 0}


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


def _origin_and_clone(tmp_path):
    """A bare origin and a clone whose measuring files are committed and pushed: landed."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    _git(work, "config", "user.email", "t@example.invalid")
    _git(work, "config", "user.name", "t")
    _git(work, "symbolic-ref", "HEAD", "refs/heads/main")
    for rel in ratchet.MEASURING_FILES:
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text("measuring code", encoding="utf-8")
    _git(work, "add", "--", "core")
    _git(work, "commit", "-q", "-m", "measuring code")
    _git(work, "push", "-q", "origin", "main")
    return work


def test_unlanded_names_each_measuring_file_that_is_not_the_bytes_at_origin_main(monkeypatch, tmp_path):
    work = _origin_and_clone(tmp_path)
    monkeypatch.setattr(ratchet, "PROJECT_ROOT", work)
    first, second = ratchet.MEASURING_FILES
    assert ratchet._unlanded() == []                                   # landed: both are the bytes at origin/main
    (work / first).write_text("edited", encoding="utf-8")              # edited, not committed
    got = ratchet._unlanded()
    assert len(got) == 1 and first in got[0] and "differs from origin/main" in got[0]
    _git(work, "commit", "-q", "-am", "edit")                          # committed, not pushed: peers do not carry it
    assert len(ratchet._unlanded()) == 1
    _git(work, "push", "-q", "origin", "main")
    assert ratchet._unlanded() == []                                   # pushed: landed again
    (work / second).unlink()
    got = ratchet._unlanded()
    assert len(got) == 1 and second in got[0] and "unreadable here" in got[0]


def test_unlanded_refuses_a_file_origin_main_lacks_and_a_box_with_no_origin(monkeypatch, tmp_path):
    work = _origin_and_clone(tmp_path)
    monkeypatch.setattr(ratchet, "PROJECT_ROOT", work)
    monkeypatch.setattr(ratchet, "MEASURING_FILES", ratchet.MEASURING_FILES + ("core/scripts/new-file.py",))
    (work / "core/scripts/new-file.py").write_text("x", encoding="utf-8")  # untracked here, absent at origin/main
    got = ratchet._unlanded()
    assert len(got) == 1 and "new-file.py" in got[0] and "not readable at origin/main" in got[0]
    monkeypatch.setattr(ratchet, "MEASURING_FILES", ratchet.MEASURING_FILES[:2])
    for name in ("no-origin", "no-repo"):
        box = tmp_path / name
        box.mkdir()
        if name == "no-origin":
            _git(box, "init", "-q")
        for rel in ratchet.MEASURING_FILES:
            (box / rel).parent.mkdir(parents=True, exist_ok=True)
            (box / rel).write_text("measuring code", encoding="utf-8")
        monkeypatch.setattr(ratchet, "PROJECT_ROOT", box)
        assert len(ratchet._unlanded()) == 2, name  # cannot show it landed, so it is not landed


def test_unlanded_prints_the_reading_and_writes_nothing(monkeypatch, tmp_path, capsys):
    path = _fixed(monkeypatch, tmp_path, 3)
    assert _run(capsys)[1]["verdict"] == "seeded"                      # landed: the same call records
    before = path.read_bytes()
    _fixed(monkeypatch, tmp_path, 9)
    monkeypatch.setattr(ratchet, "_unlanded", lambda: ["core/scripts/x.py differs from origin/main"])
    monkeypatch.setenv("VERIFY_LEARNING_DRIFT_HARD_GATE", "1")
    rc, out = _run(capsys)
    assert (rc, out["verdict"], out["baseline"]) == (0, "unlanded", 3)  # a reading that WOULD regress is no failure
    assert "core/scripts/x.py differs from origin/main" in out["message"] and "current=9" in out["message"]
    assert path.read_bytes() == before                                  # nothing recorded


def test_unlanded_on_a_box_with_no_baseline_creates_none_and_says_so_in_plain_output(monkeypatch, tmp_path, capsys):
    path = _fixed(monkeypatch, tmp_path, 3)
    monkeypatch.setattr(ratchet, "_unlanded", lambda: ["a differs from origin/main"])
    assert ratchet.main([]) == 0
    text = capsys.readouterr().out
    assert text.startswith("[skill-gap-forge-ratchet] UNLANDED:") and "not ratcheted" in text
    assert not path.exists()
