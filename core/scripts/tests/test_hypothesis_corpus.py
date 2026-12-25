"""Tests for the deduped hypothesis-corpus union (gap-144, gap-208; ).

Properties pinned here are the ones that carry real risk, not the arithmetic:

1. LIVE WINS, AND THE DROP IS ACCOUNTED FOR. An archived record written again after
   archival has a stale twin in the archive. The union keeps the live copy, and the
   report states rows -> ids, how many rows the dedup dropped and how many twins differed.
2. NO RESULT PAST A FAILED CONTROL. Any FAIL exits 4 with nothing on stdout. An empty
   corpus must fail even though an independent count of zero "reconciles" with it.
3. THE INDEPENDENT COUNT CANNOT BE ABSENT. An unreadable, zero-byte or key-less
   independent count exits 2; a missing key read as 0 would bless an empty union.
4. GREP READS THE WHOLE RECORD, NOT THE KEYS. A hit in a non-claim field is found, a
   field NAME is not a hit, and the declared UNRESOLVABLE / confound arms are printed.
5. A KNOWN ID MAKES A ZERO BELIEVABLE. `--expect-id` outside the selection is INVALID.
6. NO OVERWRITE. `--out` onto an existing path (a store file passed by mistake) is refused
   and leaves the file byte-identical.
7. THE LOADER COUNTERS added to hypothesis-capitalization.load_corpus.

The independent count is a fixture computed HERE by plain loops, never by the module, so a
reconcile that always passes cannot hide behind a shared helper. What the fixtures cannot
exercise (the real daemon meta, own-cloud refresh of the archive) is listed in the skill's
dogfood record, not asserted here.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _bash_helpers import BASH

_SCRIPTS = Path(__file__).resolve().parents[1]
# Reuse a copy another test file has loaded: a second one splits its Unavailable class in two.
hcorp = sys.modules.get("hypothesis_corpus")
if hcorp is None:
    _spec = importlib.util.spec_from_file_location("hypothesis_corpus", _SCRIPTS / "hypothesis_corpus.py")
    hcorp = importlib.util.module_from_spec(_spec)
    sys.modules["hypothesis_corpus"] = hcorp
    _spec.loader.exec_module(hcorp)
hcap = hcorp.capitalization()


def _write(path: Path, rows) -> None:
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows),
                    encoding="utf-8")


def _rec(rid, stage, outcome=None, **extra):
    rec = {"id": rid, "stage": stage}
    if outcome:
        rec["outcome"] = outcome
    rec.update(extra)
    return rec


def _world(tmp_path, archive=(), live=()):
    world = tmp_path / "world"
    world.mkdir(exist_ok=True)
    _write(world / "pipeline-archive.jsonl", archive)
    _write(world / "pipeline.jsonl", live)
    return world


def _recon(tmp_path, union, **override):
    """Independent counts from plain loops over the EXPECTED union (not via the module)."""
    conf = sum(1 for r in union if r.get("outcome") == "CONFIRMED")
    corr = sum(1 for r in union if r.get("outcome") == "CORRECTED")
    acc = {"total_resolved": conf + corr, "confirmed": conf, "corrected": corr}
    counts = {s: sum(1 for r in union if r.get("stage") == s) for s in hcorp.VALID_STAGES}
    acc.update(override.get("accuracy", {}))
    counts.update(override.get("counts", {}))
    path = tmp_path / "recon.json"
    path.write_text(json.dumps({"accuracy": acc, "counts": counts}), encoding="utf-8")
    return path


# The standard fixture. Hand-computed union (9 ids): the archive twin of "tomb" says
# UNRESOLVABLE, the live copy says CONFIRMED, and the live copy must win.
_ARCHIVE = [
    _rec("a1", "archived", "CONFIRMED", confidence=0.6),
    _rec("a2", "archived", "CORRECTED"),
    _rec("a3", "archived", "EXPIRED"),
    _rec("a4", "archived"),
    _rec("tomb", "archived", "UNRESOLVABLE", title="stale twin"),
]
_LIVE = [
    _rec("l1", "active", title="Triage Inbox plateau", confidence=0.55, resolves_by="2026-10-21",
         resolution_criteria="CONFIRMED if x is low. UNRESOLVABLE if the tier is renamed.",
         premortem="A confounded read of the stock would mislead.",
         claim="The stock is flat.", replay_metadata={"replay_count": 1}),
    _rec("l2", "discovered", claim="UNRESOLVABLE appears here but only in the claim"),
    _rec("l3", "resolved", "CONFIRMED"),
    _rec("l4", "measurement-pending"),
    _rec("tomb", "archived", "CONFIRMED", title="live copy"),
]
_UNION = [r for r in _ARCHIVE if r["id"] != "tomb"] + _LIVE


@pytest.fixture
def world(tmp_path):
    return _world(tmp_path, _ARCHIVE, _LIVE)


def _run(world, tmp_path, *extra, recon=None, capsys=None):
    argv = ["--world-dir", str(world), *extra]
    if "--no-reconcile" not in extra:
        argv += ["--reconcile-json", str(recon or _recon(tmp_path, _UNION))]
    rc = hcorp.main(argv)
    out = capsys.readouterr() if capsys else None
    return rc, out


def _json(world, tmp_path, capsys, *extra, **kw):
    rc, out = _run(world, tmp_path, "--json", *extra, capsys=capsys, **kw)
    return rc, (json.loads(out.out) if out.out.strip() else None), out.err


# --------------------------------------------------------------------------
# 1. Census: live wins, accounting, cross-tab, axes
# --------------------------------------------------------------------------

def test_live_copy_wins_over_the_stale_archive_twin(world, tmp_path, capsys):
    rc, rep, _ = _json(world, tmp_path, capsys)
    assert rc == 0
    assert rep["by_outcome"]["CONFIRMED"] == 3          # a1, l3 and the LIVE copy of tomb
    assert "UNRESOLVABLE" not in rep["by_outcome"]      # the stale twin lost


def test_rows_ids_and_dropped_rows_are_reported_together(world, tmp_path, capsys):
    rc, rep, _ = _json(world, tmp_path, capsys)
    assert rep["corpus"]["rows_keyed"] == 10 and rep["corpus"]["distinct_ids"] == 9
    assert rep["corpus"]["rows_dropped"] == 1
    assert rep["diagnostics"]["overlap_ids"] == 1
    assert rep["diagnostics"]["overlap_content_differs"] == 1


def test_human_output_prints_rows_beside_ids(world, tmp_path, capsys):
    rc, out = _run(world, tmp_path, capsys=capsys)
    assert rc == 0
    assert "rows keyed 10 -> ids 9" in out.out
    assert "overlap ids whose archive twin differs from the live copy that won: 1 of 1" in out.out


def test_stage_by_outcome_cross_tab_with_none_kept_as_a_bucket(world, tmp_path, capsys):
    _, rep, _ = _json(world, tmp_path, capsys)
    assert rep["by_stage"] == {"discovered": 1, "active": 1, "measurement-pending": 1,
                               "resolved": 1, "archived": 5}
    assert rep["by_outcome"]["(none)"] == 4              # a4, l1, l2, l4
    assert rep["stage_x_outcome"]["archived"] == {"CONFIRMED": 2, "CORRECTED": 1, "EXPIRED": 1, "(none)": 1}
    assert rep["stage_x_outcome"]["resolved"] == {"CONFIRMED": 1}
    assert sum(rep["by_stage"].values()) == sum(rep["by_outcome"].values()) == 9


def test_both_axes_are_n_stated(world, tmp_path, capsys):
    _, rep, _ = _json(world, tmp_path, capsys)
    assert rep["accuracy_axis"] == {"verdicted": 4, "confirmed": 3, "corrected": 1, "accuracy_pct": 75.0}
    cap = rep["completion_axis"]["capitalization"]
    assert (cap["terminal"], cap["learned"], cap["lost"], cap["capitalization_pct"]) == (5, 4, 1, 80.0)


def test_stage_selection_narrows_the_view_but_not_the_reconcile(world, tmp_path, capsys):
    rc, rep, _ = _json(world, tmp_path, capsys, "--stage", "resolved,archived")
    assert rc == 0                                       # reconcile ran on all 9 ids and passed
    assert rep["corpus"]["selected"] == 6 and rep["corpus"]["distinct_ids"] == 9
    assert set(rep["by_stage"]) == {"resolved", "archived"}
    assert rep["accuracy_axis"]["verdicted"] == 4        # a1, a2, l3, live tomb
    names = {c["name"]: c["status"] for c in rep["controls"]}
    assert names["accuracy_reconcile"] == names["stage_reconcile"] == "PASS"


def test_stage_flag_accepts_repeats_and_commas(world, tmp_path, capsys):
    _, rep, _ = _json(world, tmp_path, capsys, "--stage", "active", "--stage", "discovered,resolved")
    assert rep["corpus"]["selected"] == 3


# --------------------------------------------------------------------------
# 2. Controls: no result past a failed control
# --------------------------------------------------------------------------

def test_accuracy_mismatch_is_an_invalid_run_with_empty_stdout(world, tmp_path, capsys):
    bad = _recon(tmp_path, _UNION, accuracy={"total_resolved": 5})
    rc, out = _run(world, tmp_path, recon=bad, capsys=capsys)
    assert rc == 4 and out.out == ""
    assert "INVALID RUN" in out.err and "accuracy_reconcile" in out.err and "independent 5 vs union 4" in out.err


def test_stage_count_mismatch_is_an_invalid_run(world, tmp_path, capsys):
    bad = _recon(tmp_path, _UNION, counts={"archived": 4})
    rc, out = _run(world, tmp_path, recon=bad, capsys=capsys)
    assert rc == 4 and out.out == ""
    assert "stage_reconcile" in out.err and "archived independent 4 vs union 5" in out.err


def test_an_empty_corpus_fails_even_though_zero_reconciles_with_zero(tmp_path, capsys):
    empty = _world(tmp_path, [], [])
    rc, out = _run(empty, tmp_path, recon=_recon(tmp_path, []), capsys=capsys)
    assert rc == 4 and out.out == ""
    assert "corpus_nonempty" in out.err


def test_a_missing_archive_is_named_and_invalid(tmp_path, capsys):
    world = tmp_path / "world"
    world.mkdir()
    _write(world / "pipeline.jsonl", _LIVE)
    rc, out = _run(world, tmp_path, recon=_recon(tmp_path, _LIVE), capsys=capsys)
    assert rc == 4 and "stores_present" in out.err and "pipeline-archive.jsonl" in out.err


def test_no_reconcile_runs_but_says_it_skipped(world, tmp_path, capsys):
    rc, out = _run(world, tmp_path, "--no-reconcile", capsys=capsys)
    assert rc == 0
    assert out.out.count("SKIPPED") == 2 and "not independently counted" in out.out


def test_dedup_accounting_fails_when_the_loader_counters_disagree():
    records = {"a": {"id": "a"}}
    diag = {"files": [{"name": "x", "rows": 3}], "missing": [], "overlap_ids": 1,
            "duplicate_rows_within_file": 0}
    ctl = {c["name"]: c for c in hcorp.whole_union_controls(hcap, records, diag, None)}
    assert ctl["dedup_accounting"]["status"] == "FAIL"     # 3 keyed - 1 id = 2 dropped, only 1 accounted


def test_conservation_fails_when_the_cross_tab_loses_a_record(monkeypatch):
    real = hcorp.tally

    def lossy(records):
        by_stage, by_outcome, cross = real(records)
        by_outcome[next(iter(by_outcome))] -= 1
        return by_stage, by_outcome, cross

    monkeypatch.setattr(hcorp, "tally", lossy)
    ctl = {c["name"]: c for c in hcorp.whole_union_controls(
        hcap, {"a": {"id": "a", "stage": "active"}},
        {"files": [{"name": "x", "rows": 1}], "missing": []}, None)}
    assert ctl["conservation"]["status"] == "FAIL"


def test_an_empty_selection_is_invalid(tmp_path, capsys):
    only_archive = _world(tmp_path, _ARCHIVE[:2], [])
    union = _ARCHIVE[:2]
    rc, out = _run(only_archive, tmp_path, "--stage", "active", recon=_recon(tmp_path, union), capsys=capsys)
    assert rc == 4 and "selection_nonempty" in out.err


# --------------------------------------------------------------------------
# 3. The independent count cannot be absent
# --------------------------------------------------------------------------

def test_unreadable_reconcile_file_exits_2(world, tmp_path, capsys):
    rc = hcorp.main(["--world-dir", str(world), "--reconcile-json", str(tmp_path / "nope.json")])
    assert rc == 2 and "unreadable" in capsys.readouterr().err


def test_a_reconcile_file_without_the_totals_exits_2_not_zero(world, tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"accuracy": {}, "counts": {}}), encoding="utf-8")
    rc = hcorp.main(["--world-dir", str(world), "--reconcile-json", str(bad)])
    assert rc == 2 and "lacks" in capsys.readouterr().err


class _Proc:
    def __init__(self, rc, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_a_failing_pipeline_read_exits_2(world, monkeypatch, capsys):
    monkeypatch.setattr(hcorp.subprocess, "run", lambda *a, **k: _Proc(1, "", "daemon down"))
    rc = hcorp.main(["--world-dir", str(world)])
    assert rc == 2 and "failed rc=1" in capsys.readouterr().err


def test_zero_bytes_at_rc_0_is_unavailable_not_an_empty_answer(world, monkeypatch, capsys):
    monkeypatch.setattr(hcorp.subprocess, "run", lambda *a, **k: _Proc(0, "", ""))
    rc = hcorp.main(["--world-dir", str(world)])
    err = capsys.readouterr().err
    assert rc == 2 and "bytes=0" in err


# --------------------------------------------------------------------------
# 4. Grep
# --------------------------------------------------------------------------

def test_grep_finds_a_literal_that_only_a_non_claim_field_holds(world, tmp_path, capsys):
    rc, rep, _ = _json(world, tmp_path, capsys, "--grep", "tier is renamed")
    assert rc == 3 and [h["id"] for h in rep["hits"]] == ["l1"]


def test_grep_is_case_insensitive_and_any_literal_matches(world, tmp_path, capsys):
    rc, rep, _ = _json(world, tmp_path, capsys, "--grep", "TRIAGE INBOX", "--grep", "live copy")
    assert rc == 3
    assert [h["id"] for h in rep["hits"]] == ["l1", "tomb"]
    assert rep["hits"][0]["matched"] == ["TRIAGE INBOX"] and rep["hits"][1]["matched"] == ["live copy"]


def test_a_field_name_is_not_a_hit(world, tmp_path, capsys):
    rc, rep, _ = _json(world, tmp_path, capsys, "--grep", "replay_metadata")
    assert rc == 0 and rep["hits"] == []


def test_zero_hits_with_passing_controls_exits_0(world, tmp_path, capsys):
    rc, out = _run(world, tmp_path, "--grep", "zzz-absent", capsys=capsys)
    assert rc == 0 and "0 hit(s) in 9 selected records" in out.out
    assert "control matcher_self_test: PASS" in out.out


def test_a_hit_carries_stage_outcome_confidence_and_resolves_by(world, tmp_path, capsys):
    _, rep, _ = _json(world, tmp_path, capsys, "--grep", "plateau")
    hit = rep["hits"][0]
    assert (hit["stage"], hit["outcome"], hit["confidence"], hit["resolves_by"]) == \
        ("active", "(none)", 0.55, "2026-10-21")


def test_declared_arms_are_printed_from_the_arm_fields_only(world, tmp_path, capsys):
    _, rep, _ = _json(world, tmp_path, capsys, "--grep", "plateau", "--grep", "only in the claim")
    by_id = {h["id"]: h for h in rep["hits"]}
    arms = {(a["field"], a["token"]) for a in by_id["l1"]["arms"]}
    assert arms == {("resolution_criteria", "UNRESOLVABLE"), ("premortem", "confound")}
    assert "tier is renamed" in next(a["text"] for a in by_id["l1"]["arms"] if a["token"] == "UNRESOLVABLE")
    assert by_id["l2"]["arms"] == []                     # UNRESOLVABLE sits in `claim`, not an arm field


def test_grep_respects_the_stage_selection(world, tmp_path, capsys):
    rc, rep, _ = _json(world, tmp_path, capsys, "--grep", "stale twin")      # the stale twin lost: not in union
    assert rc == 0 and rep["hits"] == []
    rc, rep, _ = _json(world, tmp_path, capsys, "--grep", "live copy", "--stage", "active")
    assert rc == 0 and rep["hits"] == []                 # the hit is archived; only active is selected


def test_max_hits_truncates_the_print_and_not_the_out_file(world, tmp_path, capsys):
    target = tmp_path / "hits.json"
    rc, out = _run(world, tmp_path, "--grep", "a", "--max-hits", "1", "--out", str(target), capsys=capsys)
    assert rc == 3
    hits_total = len(json.loads(target.read_text(encoding="utf-8")))
    assert hits_total > 1
    assert f"... {hits_total - 1} more hit(s) not shown (--max-hits 1)" in out.out


def test_expect_id_present_passes_and_absent_is_invalid(world, tmp_path, capsys):
    rc, out = _run(world, tmp_path, "--grep", "zzz-absent", "--expect-id", "l3", capsys=capsys)
    assert rc == 0 and "control expect_id: PASS" in out.out
    rc, out = _run(world, tmp_path, "--grep", "zzz-absent", "--expect-id", "not-an-id", capsys=capsys)
    assert rc == 4 and out.out == "" and "expect_id" in out.err


def test_expect_id_is_checked_against_the_selection_not_the_corpus(world, tmp_path, capsys):
    rc, out = _run(world, tmp_path, "--stage", "active", "--grep", "zzz", "--expect-id", "l3", capsys=capsys)
    assert rc == 4 and "NOT in the selection" in out.err


# --------------------------------------------------------------------------
# 5. --out
# --------------------------------------------------------------------------

def test_out_writes_the_selected_records_as_a_json_array(world, tmp_path, capsys):
    target = tmp_path / "corpus.json"
    rc, out = _run(world, tmp_path, "--stage", "resolved,archived", "--out", str(target), capsys=capsys)
    data = json.loads(target.read_text(encoding="utf-8"))
    assert rc == 0 and isinstance(data, list)
    assert [r["id"] for r in data] == ["a1", "a2", "a3", "a4", "l3", "tomb"]
    assert next(r for r in data if r["id"] == "tomb")["title"] == "live copy"
    assert f"({len(data)} records, {target.stat().st_size} bytes)" in out.out


def test_out_refuses_to_overwrite_and_leaves_the_file_intact(world, tmp_path, capsys):
    target = tmp_path / "existing.json"
    target.write_text("KEEP ME", encoding="utf-8")
    rc, out = _run(world, tmp_path, "--out", str(target), capsys=capsys)
    assert rc == 2 and out.out == "" and "never overwrites" in out.err
    assert target.read_text(encoding="utf-8") == "KEEP ME"


def test_out_refuses_a_store_file_path(world, tmp_path, capsys):
    store = world / "pipeline.jsonl"
    before = store.read_bytes()
    rc, _ = _run(world, tmp_path, "--out", str(store), capsys=capsys)
    assert rc == 2 and store.read_bytes() == before


def test_out_into_a_missing_directory_exits_2(world, tmp_path, capsys):
    rc, out = _run(world, tmp_path, "--out", str(tmp_path / "no" / "such" / "dir.json"), capsys=capsys)
    assert rc == 2 and "does not exist" in out.err


# --------------------------------------------------------------------------
# 6. Usage
# --------------------------------------------------------------------------

@pytest.mark.parametrize("argv,needle", [
    (["--stage", "nonsense"], "unknown --stage nonsense"),
    (["--grep", "  "], "non-empty literal"),
    (["--max-hits", "-1"], "--max-hits"),
])
def test_usage_errors_exit_2_with_a_reason(world, tmp_path, capsys, argv, needle):
    rc, out = _run(world, tmp_path, *argv, capsys=capsys)
    assert rc == 2 and out.out == "" and needle in out.err


# --------------------------------------------------------------------------
# 7. The counters added to the shared loader
# --------------------------------------------------------------------------

def test_loader_counts_overlap_differences_within_file_duplicates_and_unkeyed_rows(tmp_path):
    world = _world(tmp_path,
                   [_rec("A1", "archived", "CONFIRMED"), _rec("A2", "archived", "CORRECTED"),
                    _rec("A3", "archived"), _rec("A3", "archived", "EXPIRED"), {"foo": 1}, "[1, 2]"],
                   [_rec("A1", "archived", "CONFIRMED"), _rec("A2", "archived", "CONFIRMED")])
    records, diag = hcap.load_corpus(world)
    assert set(records) == {"A1", "A2", "A3"}
    assert diag["overlap_ids"] == 2
    assert diag["overlap_content_differs"] == 1          # only A2 differs
    assert diag["duplicate_rows_within_file"] == 1       # the second A3 row
    assert diag["rows_without_id"] == 2                  # the dict with no id and the bare list
    keyed = sum(f["rows"] for f in diag["files"])
    assert keyed - len(records) == diag["overlap_ids"] + diag["duplicate_rows_within_file"]
    assert records["A2"]["outcome"] == "CONFIRMED"       # live won


# --------------------------------------------------------------------------
# 8. The wrapper
# --------------------------------------------------------------------------

def test_wrapper_runs_end_to_end(world, tmp_path):
    env = {**os.environ, "STORAGE_BACKEND": "local"}
    proc = subprocess.run(
        [BASH, (_SCRIPTS / "hypothesis-corpus.sh").as_posix(), "--world-dir", str(world),
         "--reconcile-json", str(_recon(tmp_path, _UNION)), "--grep", "tier is renamed"],
        capture_output=True, text=True, env=env, timeout=120)
    assert proc.returncode == 3, proc.stderr
    assert "rows keyed 10 -> ids 9" in proc.stdout and "l1 | stage=active" in proc.stdout
