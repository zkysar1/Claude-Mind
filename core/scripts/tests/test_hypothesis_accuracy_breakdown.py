"""Tests for hypothesis-accuracy-breakdown.py, the /review-hypotheses Step 2 block.

Properties pinned here:

1. BUCKETS AND n. Every bucket's confirmed/total is right on a hand-counted fixture, and
   the population split says which stage each scoreable record's winning copy sits in.
2. DEDUP IS INHERITED. The union comes from hypothesis_corpus (live wins): an archived
   record written again live is counted once, with the live outcome.
3. AN ABSENT FIELD SHOWS ITSELF. A field no record carries (evaluation_method) prints
   `present 0/N` and no buckets, never a row of zeros.
4. NO BREAKDOWN PAST A FAILED READ. A missing or unreadable store exits 2 with nothing on
   stdout; a failed corpus control exits 4 with nothing on stdout.
5. THE MODE FILE CALLS THE SCRIPT and still names both stage reads (vlc row
   review-hypotheses-accuracy-population).

The independent count is a fixture computed here by plain loops, never by the module.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[1]
_REPO = _SCRIPTS.parents[1]
_spec = importlib.util.spec_from_file_location(
    "hypothesis_accuracy_breakdown", _SCRIPTS / "hypothesis-accuracy-breakdown.py")
hab = importlib.util.module_from_spec(_spec)
sys.modules["hypothesis_accuracy_breakdown"] = hab
_spec.loader.exec_module(hab)
hcorp = hab.corpus_module()

_STAGES = ("discovered", "active", "measurement-pending", "resolved", "archived")


def _rec(rid, stage, outcome=None, **extra):
    rec = {"id": rid, "stage": stage}
    if outcome:
        rec["outcome"] = outcome
    rec.update(extra)
    return rec


def _write(path: Path, rows) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


# Hand-counted union (8 ids). "tomb" is UNRESOLVABLE in the archive but CONFIRMED in the
# live copy (stage=archived tombstone), and the live copy must win.
_ARCHIVE = [
    _rec("a1", "archived", "CONFIRMED", category="alpha", type="calibration", confidence=0.55,
         outcome_date="2026-01-01",
         source_validation={"sources": [{"source_id": "s1"}, {"source_id": "s2"}]}),
    _rec("a2", "archived", "CORRECTED", category="alpha", type="calibration", confidence=0.90,
         outcome_date="2026-01-02", source_validation={"sources": [{"source_id": "s1"}]}),
    _rec("a3", "archived", "CORRECTED", category="beta", confidence=0.59, outcome_date="2026-01-03"),
    _rec("a4", "archived", "EXPIRED", category="beta"),
    _rec("tomb", "archived", "UNRESOLVABLE", category="beta"),
]
_LIVE = [
    _rec("r1", "resolved", "CONFIRMED", category="alpha", type="exploration", confidence=0.72,
         outcome_date="2026-01-04"),
    _rec("r2", "resolved", "CONFIRMED", category="beta", confidence=1.0),
    _rec("tomb", "archived", "CONFIRMED", category="beta", outcome_date="2026-01-05"),
    _rec("d1", "discovered"),
]


def _union():
    by_id = {}
    for r in _ARCHIVE + _LIVE:   # live last: live wins
        by_id[r["id"]] = r
    return list(by_id.values())


def _recon_data(union, **acc_override):
    conf = sum(1 for r in union if r.get("outcome") == "CONFIRMED")
    corr = sum(1 for r in union if r.get("outcome") == "CORRECTED")
    acc = {"total_resolved": conf + corr, "confirmed": conf, "corrected": corr,
           "accuracy_pct": round(100.0 * conf / (conf + corr), 1)}
    acc.update(acc_override)
    return {"accuracy": acc, "counts": {s: sum(1 for r in union if r.get("stage") == s) for s in _STAGES}}


def _world(tmp_path, archive=_ARCHIVE, live=_LIVE):
    world = tmp_path / "world"
    world.mkdir(exist_ok=True)
    _write(world / "pipeline-archive.jsonl", archive)
    _write(world / "pipeline.jsonl", live)
    recon = tmp_path / "recon.json"
    recon.write_text(json.dumps(_recon_data(_union())), encoding="utf-8")
    return world, recon


def _run_json(capsys, world, recon, *extra, counter=None, loader=None):
    argv = ["--json", "--world-dir", str(world)] + (["--reconcile-json", str(recon)] if recon else []) + list(extra)
    rc = hab.main(argv, loader=loader, counter=counter)
    out = capsys.readouterr()
    return rc, (json.loads(out.out)["accuracy"] if rc == 0 else out.out), out.err


def test_buckets_and_n_on_fixture(tmp_path, capsys):
    world, recon = _world(tmp_path)
    rc, rep, _ = _run_json(capsys, world, recon)
    assert rc == 0
    pop = rep["population"]
    # scoreable: a1 a2 a3 r1 r2 tomb = 6 (4 confirmed, 2 corrected)
    assert pop["scoreable_total"] == 6
    assert (pop["from_resolved"], pop["from_archived"], pop["from_other_stages"]) == (2, 4, 0)
    assert pop["archived_share_pct"] == 66.7
    assert pop["excluded_non_scoreable"] == 1 and pop["excluded_by_outcome"] == {"EXPIRED": 1}
    assert pop["meta_cross_check_pct"] == 66.7
    assert (rep["overall"]["total"], rep["overall"]["confirmed"], rep["overall"]["corrected"]) == (6, 4, 2)
    cat = rep["by_category"]
    assert cat["present"] == 6 and cat["of"] == 6
    assert {k: (b["confirmed"], b["total"]) for k, b in cat["buckets"].items()} == {
        "alpha": (2, 3), "beta": (2, 3)}
    assert cat["buckets"]["alpha"]["confidence_n"] == 3
    typ = rep["by_hypothesis_type"]
    assert typ["present"] == 3
    assert {k: (b["confirmed"], b["total"]) for k, b in typ["buckets"].items()} == {
        "calibration": (1, 2), "exploration": (1, 1)}
    # bins hold their edges: 0.55 and 0.59 -> 50-59; 0.72 -> 70-79; 0.90 and 1.0 -> 90-100
    bins = rep["confidence_calibration"]["bins"]
    assert {k: (b["confirmed"], b["total"]) for k, b in bins.items()} == {
        "50-59%": (1, 2), "60-69%": (0, 0), "70-79%": (1, 1), "80-89%": (0, 0), "90-100%": (1, 2)}
    assert rep["confidence_calibration"]["present"] == 5
    src = {s["source"]: (s["times_used"], s["led_to_confirmed"]) for s in rep["source_reliability"]["sources"]}
    assert src == {"s1": (2, 1), "s2": (1, 1)}
    # outcome_date order: a1 C, a2 X, a3 X, r1 C, tomb C; r2 undated
    tr = rep["overall"]["trend"]
    assert tr["dated"] == 5 and tr["undated_excluded"] == 1
    st = rep["streaks"]
    assert st["current"] == {"outcome": "CONFIRMED", "length": 2}
    assert (st["longest_confirmed"], st["longest_corrected"]) == (2, 2)


def test_trend_windows_are_counted(tmp_path, capsys):
    world, recon = _world(tmp_path)
    rc, rep, _ = _run_json(capsys, world, recon, "--last", "2")
    assert rc == 0
    tr = rep["overall"]["trend"]
    assert (tr["last"]["confirmed"], tr["last"]["total"]) == (2, 2)          # r1, tomb
    assert (tr["previous"]["confirmed"], tr["previous"]["total"]) == (0, 2)  # a2, a3
    assert tr["direction"] == "up"


def test_dedup_is_inherited_from_corpus(tmp_path, capsys):
    world, recon = _world(tmp_path)
    rc, rep, _ = _run_json(capsys, world, recon)
    assert rc == 0
    # tomb counted once, CONFIRMED (live) -- a line-union would give 7 scoreable or count UNRESOLVABLE
    assert rep["population"]["scoreable_total"] == 6
    assert rep["by_category"]["buckets"]["beta"]["confirmed"] == 2
    assert "UNRESOLVABLE" not in rep["population"]["excluded_by_outcome"]
    # and the loader used is the corpus module's own
    seen = []

    def spy(world_dir):
        seen.append(world_dir)
        return hcorp.capitalization().load_corpus(world_dir)

    rc, _, _ = _run_json(capsys, world, recon, loader=spy)
    assert rc == 0 and seen == [str(world)]


def test_absent_field_is_reported_absent(tmp_path, capsys):
    world, recon = _world(tmp_path)
    rc, rep, _ = _run_json(capsys, world, recon)
    assert rc == 0
    ev = rep["by_evaluation_method"]
    assert (ev["present"], ev["of"], ev["buckets"]) == (0, 6, {})
    hab.main(["--world-dir", str(world), "--reconcile-json", str(recon)])
    text = capsys.readouterr().out
    assert "field evaluation_method present 0/6 -- absent from every scoreable record; no breakdown" in text
    assert "system-1" not in text


def test_missing_store_exits_2_and_prints_nothing(tmp_path, capsys):
    world, recon = _world(tmp_path)
    (world / "pipeline-archive.jsonl").unlink()
    rc = hab.main(["--world-dir", str(world), "--reconcile-json", str(recon)])
    out = capsys.readouterr()
    assert rc == 2 and out.out == ""
    assert "pipeline-archive.jsonl" in out.err


def test_unreadable_store_exits_2_and_prints_nothing(tmp_path, capsys):
    world, recon = _world(tmp_path)

    def broken(world_dir):
        raise PermissionError("pipeline-archive.jsonl: permission denied")

    rc = hab.main(["--world-dir", str(world), "--reconcile-json", str(recon)], loader=broken)
    out = capsys.readouterr()
    assert rc == 2 and out.out == "" and "could not be read" in out.err


def test_unreadable_independent_count_exits_2(tmp_path, capsys):
    world, _ = _world(tmp_path)

    def no_count(_seam):
        raise hcorp.Unavailable("pipeline-read.sh --accuracy failed rc=1")

    rc = hab.main(["--world-dir", str(world)], counter=no_count)
    out = capsys.readouterr()
    assert rc == 2 and out.out == ""


def test_failed_control_exits_4_and_prints_nothing(tmp_path, capsys):
    world, _ = _world(tmp_path)
    bad = _recon_data(_union(), confirmed=99)
    rc = hab.main(["--world-dir", str(world)], counter=lambda _seam: bad)
    out = capsys.readouterr()
    assert rc == 4 and out.out == "" and "accuracy_reconcile" in out.err


def test_mode_file_calls_the_script():
    text = (_REPO / "core/config/review-hypotheses-modes/accuracy-report.md").read_text(encoding="utf-8")
    sec = text[text.index("## Mode 3: Accuracy Report"):]
    assert "Bash: hypothesis-accuracy-breakdown.sh" in sec
    # vlc review-hypotheses-accuracy-population greps both literals in this section
    assert "pipeline-read.sh --stage resolved" in sec and "pipeline-read.sh --stage archived" in sec
    # the hand-built template is gone; the judgement steps stay
    assert "system-1: {total, confirmed, accuracy}" not in sec
    for step in ("### Step 3: Hypothesis Testing", "### Step 4: Update Meta-Memory",
                 "### Step 5: Strategy Recommendations"):
        assert step in sec
