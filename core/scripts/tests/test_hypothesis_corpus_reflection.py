"""Tests for `hypothesis-corpus.sh --reflection` (LLM-reduction item 316).

/reflect --full-cycle Phase A step 2 used to have the model run `pipeline-read.sh
--unreflected`, `--stage archived` and `--stage resolved` by hand, compute the
reflectable-unreflected predicate on each and keep them as three calls because one pipe
truncated. The flag moves that census into the reader. Properties pinned here:

1. THE COUNT IS PER STAGE, over the live-wins union: a live copy marked reflected beats an
   unreflected archive twin, and a record missing `reflected` counts as unreflected while
   lowering the `reflected` present n (the rb-245 schema probe).
2. THE INDEPENDENT COUNT DECIDES. `unreflected_reconcile` compares the union's total with
   `_reflectable.count_reflectable` over the `--unreflected` array; a mismatch exits 4 with
   empty stdout, and a seam without the array exits 2, never 0.
3. `--out` WRITES WHAT THE OWNER SPLIT READS: the reflectable-unreflected records as a JSON
   array that reflection-ownership-split.py's stdin reader accepts; an existing path is refused.
4. THE MODE FILE CALLS THE FLAG in Phase A, beside the ownership door.

The independent `--unreflected` array is built HERE by a plain loop that mirrors the daemon's
branch, never by the module, so a reconcile that always passes cannot hide behind a helper.
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_ROOT = _SCRIPTS.parents[1]


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


hcorp = sys.modules.get("hypothesis_corpus") or _load("hypothesis_corpus", "hypothesis_corpus.py")
split = _load("reflection_ownership_split", "reflection-ownership-split.py")

STAGES = ("discovered", "active", "measurement-pending", "resolved", "archived")


def _write(path: Path, rows) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _rec(rid, stage, outcome=None, **extra):
    rec = {"id": rid, "stage": stage}
    if outcome:
        rec["outcome"] = outcome
    rec.update(extra)
    return rec


# Hand-computed union (8 ids). "twin": the archive copy is unreflected, the LIVE copy is
# reflected, so it is NOT backlog. "nokey" has no `reflected` key at all, so it IS backlog and
# the resolved stage reads `reflected` present 1/2.
_ARCHIVE = [
    _rec("a-done", "archived", "CONFIRMED", reflected=True),
    _rec("a-open", "archived", "CORRECTED", reflected=False),
    _rec("a-exp", "archived", "EXPIRED", reflected=False),
    _rec("twin", "archived", "CONFIRMED", reflected=False),
]
_LIVE = [
    _rec("twin", "archived", "CONFIRMED", reflected=True),
    _rec("r-open", "resolved", "CONFIRMED", reflected=False, resolved_by="someone"),
    _rec("nokey", "resolved", "CORRECTED"),
    _rec("act", "active"),
    _rec("disc", "discovered", "CONFIRMED"),     # an outcome outside the reflection stages
]
_UNION = [r for r in _ARCHIVE if r["id"] != "twin"] + _LIVE


def _world(tmp_path, archive=_ARCHIVE, live=_LIVE):
    world = tmp_path / "world"
    world.mkdir(exist_ok=True)
    _write(world / "pipeline-archive.jsonl", archive)
    _write(world / "pipeline.jsonl", live)
    return world


def _recon(tmp_path, union=_UNION, unreflected=None):
    """Independent counts by plain loops; the --unreflected array mirrors the daemon branch."""
    conf = sum(1 for r in union if r.get("outcome") == "CONFIRMED")
    corr = sum(1 for r in union if r.get("outcome") == "CORRECTED")
    data = {"accuracy": {"total_resolved": conf + corr, "confirmed": conf, "corrected": corr},
            "counts": {s: sum(1 for r in union if r.get("stage") == s) for s in STAGES}}
    if unreflected is None:
        unreflected = [r for r in union
                       if r.get("stage") in ("resolved", "archived") and not r.get("reflected", False)]
    if unreflected is not False:
        data["unreflected"] = unreflected
    path = tmp_path / "recon-reflection.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _run(tmp_path, capsys, *extra, world=None, recon=None):
    argv = ["--world-dir", str(world or _world(tmp_path)), "--reflection",
            "--reconcile-json", str(recon or _recon(tmp_path)), *extra]
    rc = hcorp.main(argv)
    return rc, capsys.readouterr()


def _json(tmp_path, capsys, *extra, **kw):
    rc, out = _run(tmp_path, capsys, "--json", *extra, **kw)
    return rc, (json.loads(out.out) if out.out.strip() else None), out


# --------------------------------------------------------------------------
# 1. The per-stage census
# --------------------------------------------------------------------------

def test_reflectable_unreflected_is_counted_per_stage(tmp_path, capsys):
    rc, rep, _ = _json(tmp_path, capsys, "--stage", "resolved,archived")
    assert rc == 0
    refl = rep["reflection"]
    assert refl["by_stage"]["resolved"] == {"records": 2, "reflected_present": 1, "scoreable": 2,
                                            "reflectable_unreflected": 2}
    assert refl["by_stage"]["archived"] == {"records": 4, "reflected_present": 4, "scoreable": 3,
                                            "reflectable_unreflected": 1}
    assert refl["total"] == 3 and refl["ids"] == ["a-open", "nokey", "r-open"]


def test_a_live_copy_marked_reflected_beats_an_unreflected_archive_twin(tmp_path, capsys):
    _, rep, _ = _json(tmp_path, capsys, "--stage", "resolved,archived")
    assert "twin" not in rep["reflection"]["ids"]
    # Control: with the live copy removed, the archive twin's unreflected state wins and counts.
    rc, rep, _ = _json(tmp_path, capsys, "--stage", "archived",
                       world=_world(tmp_path, _ARCHIVE, [r for r in _LIVE if r["id"] != "twin"]),
                       recon=_recon(tmp_path, _ARCHIVE + [r for r in _LIVE if r["id"] != "twin"]))
    assert rc == 0 and "twin" in rep["reflection"]["ids"]


def test_a_record_missing_reflected_counts_as_unreflected_and_lowers_present(tmp_path, capsys):
    _, rep, _ = _json(tmp_path, capsys, "--stage", "resolved")
    row = rep["reflection"]["by_stage"]["resolved"]
    assert row["reflected_present"] == 1 and row["records"] == 2      # nokey lacks the key
    assert "nokey" in rep["reflection"]["ids"]


def test_an_outcome_outside_the_reflection_stages_is_not_backlog(tmp_path, capsys):
    _, rep, _ = _json(tmp_path, capsys)                               # whole corpus selected
    assert rep["reflection"]["by_stage"]["discovered"]["reflectable_unreflected"] == 0
    assert rep["reflection"]["total"] == 3


def test_human_output_names_the_counts_and_caps_the_ids_at_ten(tmp_path, capsys):
    many = [_rec(f"m{i:02d}", "resolved", "CONFIRMED", reflected=False) for i in range(12)]
    world = _world(tmp_path, _ARCHIVE, _LIVE + many)
    rc, out = _run(tmp_path, capsys, "--stage", "resolved,archived", world=world,
                   recon=_recon(tmp_path, _UNION + many))
    assert rc == 0
    assert "reflection resolved: records 14 | `reflected` present 13/14 | scoreable 14 | " \
           "reflectable-unreflected 14" in out.out
    assert "control unreflected_reconcile: PASS" in out.out
    total_line = next(l for l in out.out.splitlines() if l.startswith("reflectable-unreflected total"))
    assert total_line.startswith("reflectable-unreflected total: 15 -- a-open, m00,")
    assert total_line.endswith(", +5 more")


def test_a_clean_backlog_still_reports_a_zero_after_passing_controls(tmp_path, capsys):
    clean = [_rec("c1", "archived", "CONFIRMED", reflected=True)]
    rc, out = _run(tmp_path, capsys, world=_world(tmp_path, clean, []), recon=_recon(tmp_path, clean))
    assert rc == 0 and "reflectable-unreflected total: 0" in out.out
    assert "reflected` present 1/1" in out.out


def test_a_world_with_nothing_resolved_yet_answers_zero(tmp_path, capsys):
    """A young world: hypotheses are open, none has come due. That is no failed read."""
    young = [_rec("h1", "active"), _rec("h2", "discovered")]
    world, recon = _world(tmp_path, [], young), _recon(tmp_path, young)
    out_file = tmp_path / "queue.json"
    rc, out = _run(tmp_path, capsys, "--stage", "resolved,archived", "--out", str(out_file),
                   world=world, recon=recon)
    assert rc == 0 and "reflectable-unreflected total: 0" in out.out
    assert json.loads(out_file.read_text(encoding="utf-8")) == []
    # the census of the same empty selection is refused as before
    argv = ["--world-dir", str(world), "--reconcile-json", str(recon), "--stage", "resolved,archived"]
    assert hcorp.main(argv) == 4 and "selection_nonempty" in capsys.readouterr().err


def test_a_world_with_no_hypothesis_yet_answers_zero_to_reflection_alone(tmp_path, capsys):
    """A fresh world: both files are there and blank, and the stored counts say none as well."""
    fresh, none = _world(tmp_path, [], []), _recon(tmp_path, [])
    out_file = tmp_path / "queue.json"
    rc, out = _run(tmp_path, capsys, "--stage", "resolved,archived", "--out", str(out_file),
                   world=fresh, recon=none)
    assert rc == 0 and "reflectable-unreflected total: 0" in out.out
    assert json.loads(out_file.read_text(encoding="utf-8")) == []
    # a rate over no record is refused as before, and so is a blank file the counts deny
    assert hcorp.main(["--world-dir", str(fresh), "--reconcile-json", str(none)]) == 4
    assert "corpus_nonempty" in capsys.readouterr().err
    for more in (_recon(tmp_path, [_rec("h1", "active")]), None):
        argv = ["--reconcile-json", str(more)] if more else ["--no-reconcile"]
        assert hcorp.main(["--world-dir", str(fresh), "--reflection", *argv]) == 4
        assert "corpus_nonempty: 0 records loaded" in capsys.readouterr().err


def test_an_empty_selection_that_the_counts_deny_is_invalid(tmp_path, capsys):
    """Without the reconcile, or against counts that hold one, an empty selection stays a FAIL."""
    young = [_rec("h1", "active")]
    world = _world(tmp_path, [], young)
    rc = hcorp.main(["--world-dir", str(world), "--reflection", "--no-reconcile", "--stage", "resolved"])
    assert rc == 4 and "selection_nonempty" in capsys.readouterr().err
    more = _recon(tmp_path, young + [_rec("r1", "resolved", "CONFIRMED")])
    rc, out = _run(tmp_path, capsys, "--stage", "resolved", world=world, recon=more)
    assert rc == 4 and "selection_nonempty" in out.err and "stage_reconcile" in out.err


# --------------------------------------------------------------------------
# 2. The independent count
# --------------------------------------------------------------------------

def test_an_unreflected_mismatch_is_an_invalid_run_with_empty_stdout(tmp_path, capsys):
    short = [r for r in _UNION if r["id"] == "r-open"]                # the daemon sees 1, union 3
    rc, out = _run(tmp_path, capsys, recon=_recon(tmp_path, unreflected=short))
    assert rc == 4 and out.out == ""
    assert "INVALID RUN" in out.err and "unreflected_reconcile" in out.err
    assert "independent 1 (of 1 --unreflected rows) vs union 3" in out.err


def test_the_reconcile_counts_reflectable_rows_only(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys)
    assert rc == 0 and "agrees: 3 reflectable of 4 rows" in out.out   # a-exp is unreflected, not reflectable


def test_a_seam_without_the_unreflected_array_exits_2_not_zero(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys, recon=_recon(tmp_path, unreflected=False))
    assert rc == 2 and out.out == "" and "--unreflected array" in out.err


def test_without_reflection_the_array_is_not_required(tmp_path, capsys):
    rc = hcorp.main(["--world-dir", str(_world(tmp_path)),
                     "--reconcile-json", str(_recon(tmp_path, unreflected=False))])
    out = capsys.readouterr()
    assert rc == 0 and "unreflected_reconcile" not in out.out and "reflection " not in out.out


def test_no_reconcile_skips_all_three_controls(tmp_path, capsys):
    rc = hcorp.main(["--world-dir", str(_world(tmp_path)), "--reflection", "--no-reconcile"])
    out = capsys.readouterr()
    assert rc == 0 and out.out.count("SKIPPED") == 3


def test_the_daemon_path_reads_unreflected_in_process(tmp_path, monkeypatch, capsys):
    recon = json.loads(_recon(tmp_path).read_text(encoding="utf-8"))
    payload = {"--accuracy": recon["accuracy"], "--counts": recon["counts"],
               "--unreflected": recon["unreflected"]}
    seen = []

    class _Proc:
        returncode, stderr = 0, ""

        def __init__(self, flag):
            self.stdout = json.dumps(payload[flag])

    def fake_run(cmd, **kw):
        seen.append(cmd[-1])
        return _Proc(cmd[-1])

    monkeypatch.setattr(hcorp.subprocess, "run", fake_run)
    rc = hcorp.main(["--world-dir", str(_world(tmp_path)), "--reflection"])
    assert rc == 0 and seen == ["--accuracy", "--counts", "--unreflected"]
    assert "unreflected_reconcile: PASS" in capsys.readouterr().out


def test_reflection_and_grep_are_separate_modes(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys, "--grep", "x")
    assert rc == 2 and out.out == "" and "separate modes" in out.err


# --------------------------------------------------------------------------
# 3. --out feeds the ownership split
# --------------------------------------------------------------------------

def test_out_writes_records_the_ownership_split_stdin_reader_accepts(tmp_path, capsys, monkeypatch):
    target = tmp_path / "queue.json"
    rc, out = _run(tmp_path, capsys, "--stage", "resolved,archived", "--out", str(target))
    assert rc == 0 and "(3 records," in out.out
    monkeypatch.setattr(sys, "stdin", io.StringIO(target.read_text(encoding="utf-8")))
    records, err = split._read_queue(True)
    assert err is None and [r["id"] for r in records] == ["a-open", "nokey", "r-open"]
    buckets = split.R.split_by_owner(records, "me", {"someone": "alive"})
    assert buckets["reflectable_total"] == 3
    assert sorted(buckets["unowned"]) == ["a-open", "nokey"] and buckets["held"] == ["r-open"]


def test_an_empty_backlog_writes_an_array_the_reader_accepts(tmp_path, capsys, monkeypatch):
    clean = [_rec("c1", "archived", "CONFIRMED", reflected=True)]
    target = tmp_path / "empty.json"
    rc, _ = _run(tmp_path, capsys, "--out", str(target), world=_world(tmp_path, clean, []),
                 recon=_recon(tmp_path, clean))
    assert rc == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO(target.read_text(encoding="utf-8")))
    assert split._read_queue(True) == ([], None)


def test_out_refuses_an_existing_path(tmp_path, capsys):
    target = tmp_path / "taken.json"
    target.write_text("KEEP ME", encoding="utf-8")
    rc, out = _run(tmp_path, capsys, "--out", str(target))
    assert rc == 2 and out.out == "" and "never overwrites" in out.err
    assert target.read_text(encoding="utf-8") == "KEEP ME"


def test_out_is_not_written_past_a_failed_control(tmp_path, capsys):
    target = tmp_path / "never.json"
    rc, _ = _run(tmp_path, capsys, "--out", str(target), recon=_recon(tmp_path, unreflected=[]))
    assert rc == 4 and not target.exists()


# --------------------------------------------------------------------------
# 4. The mode file calls the flag
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def phase_a():
    text = (_ROOT / "core" / "config" / "reflect-modes" / "full-cycle.md").read_text(encoding="utf-8")
    start = text.index("# Phase A: Outcome Reflection")
    return text[start:text.index("# Phase B: Self-Model Reflection", start)]


def test_phase_a_calls_the_reflection_flag_and_feeds_its_out_file_to_the_split(phase_a):
    assert "bash core/scripts/hypothesis-corpus.sh --stage resolved,archived --reflection --out" in phase_a
    assert "py -3 core/scripts/reflection-ownership-split.py --stdin" in phase_a


def test_phase_a_no_longer_hand_reads_the_three_surfaces(phase_a):
    assert "pipeline-read.sh --stage archived" not in phase_a
    assert "Bash: pipeline-read.sh --unreflected" not in phase_a


def test_the_rationale_the_step_points_to_exists(phase_a):
    rel = "core/config/rationale/full-cycle-reflection-census.md"
    assert rel in phase_a and (_ROOT / rel).is_file()
