"""Tests for `hypothesis-corpus.sh --brief` (LLM-reduction item 520).

The sq-009 handler's Step 0 and respond Sub-step 7.5b checked a new prediction for overlap
against two whole `pipeline-read.sh --stage active|discovered` dumps, about 188 KB on one
checked-in snapshot, which a tool result shows only in part. `--brief` prints one compact row
per selected record instead. Properties pinned here:

1. THE ROWS ARE THE SELECTION over the live-wins union, sorted by stage then category, with
   the overlap fields only; a cut claim says it was cut and keeps its full length.
2. AN EMPTY LIST IS AN ANSWER ONLY WHERE THE INDEPENDENT COUNT AGREES: zero `--counts` at the
   selected stages exits 0, also in a store that holds no hypothesis at all; non-zero counts, or no independent count at all, exit 4 with
   nothing on stdout. An unreadable input exits 2 with nothing on stdout.
3. THE HANDLER AND THE DIGEST CALL IT and keep the old stage reads as their fallback; Step 0.1
   is unchanged.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[1]
_ROOT = _SCRIPTS.parents[1]


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


hcorp = sys.modules.get("hypothesis_corpus") or _load("hypothesis_corpus", "hypothesis_corpus.py")

STAGES = ("discovered", "active", "measurement-pending", "resolved", "archived")
LONG = "word " * 80  # 400 characters before the whitespace is collapsed


def _write(path: Path, rows) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _rec(rid, stage, category, outcome=None, **extra):
    rec = {"id": rid, "stage": stage, "category": category, "title": f"title {rid}",
           "claim": f"claim {rid}", "confidence": 0.6, "resolves_by": "2027-01-01",
           "rationale": "x" * 500}
    if outcome:
        rec["outcome"] = outcome
    rec.update(extra)
    return rec


_ARCHIVE = [
    _rec("old", "archived", "code", "CONFIRMED"),
    _rec("twin", "active", "code"),            # the live copy below wins: archived
]
_LIVE = [
    _rec("twin", "archived", "code", "CORRECTED"),
    _rec("a-infra", "active", "infrastructure"),
    _rec("a-code", "active", "code", claim=LONG),
    _rec("d-ux", "discovered", "user-experience", title="two\n  lines"),
    _rec("d-noclaim", "discovered", "code", claim=None),
    _rec("res", "resolved", "code", "CONFIRMED"),
]


def _union(archive, live):
    ids = {r["id"]: r for r in archive}
    ids.update({r["id"]: r for r in live})
    return list(ids.values())


def _world(tmp_path, archive=_ARCHIVE, live=_LIVE):
    world = tmp_path / "world"
    world.mkdir(exist_ok=True)
    _write(world / "pipeline-archive.jsonl", archive)
    _write(world / "pipeline.jsonl", live)
    return world


def _recon(tmp_path, union, counts=None):
    conf = sum(1 for r in union if r.get("outcome") == "CONFIRMED")
    corr = sum(1 for r in union if r.get("outcome") == "CORRECTED")
    data = {"accuracy": {"total_resolved": conf + corr, "confirmed": conf, "corrected": corr},
            "counts": counts or {s: sum(1 for r in union if r.get("stage") == s) for s in STAGES}}
    path = tmp_path / "recon-brief.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _run(tmp_path, capsys, *extra, archive=_ARCHIVE, live=_LIVE, counts=None, recon=True):
    argv = ["--world-dir", str(_world(tmp_path, archive, live)), "--stage", "active,discovered",
            "--brief", *extra]
    if recon:
        argv += ["--reconcile-json", str(_recon(tmp_path, _union(archive, live), counts))]
    rc = hcorp.main(argv)
    return rc, capsys.readouterr()


def test_rows_are_the_selection_sorted_by_stage_then_category(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys, "--json")
    assert rc == 0, out.err
    report = json.loads(out.out)
    assert [(r["stage"], r["category"], r["id"]) for r in report["rows"]] == [
        ("discovered", "code", "d-noclaim"), ("discovered", "user-experience", "d-ux"),
        ("active", "code", "a-code"), ("active", "infrastructure", "a-infra")]
    assert report["by_category"] == {"code": 2, "infrastructure": 1, "user-experience": 1}
    row = next(r for r in report["rows"] if r["id"] == "a-infra")
    assert row == {"id": "a-infra", "stage": "active", "category": "infrastructure",
                   "title": "title a-infra", "claim": "claim a-infra", "claim_chars": 13,
                   "confidence": 0.6, "resolves_by": "2027-01-01"}
    assert "twin" not in {r["id"] for r in report["rows"]}, "the live archived copy wins"


def test_a_cut_claim_keeps_its_length_and_a_title_stays_one_line(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys, "--json")
    rows = {r["id"]: r for r in json.loads(out.out)["rows"]}
    cut = rows["a-code"]
    assert cut["claim_chars"] == len(" ".join(LONG.split())) == 399
    assert cut["claim"].endswith("...") and len(cut["claim"]) == hcorp.CLAIM_CHARS + 3
    assert rows["d-ux"]["title"] == "two lines"
    assert rows["d-noclaim"]["claim"] is None and "claim_chars" not in rows["d-noclaim"]


def test_the_text_form_prints_one_json_row_per_record(tmp_path, capsys):
    rc, out = _run(tmp_path, capsys)
    assert rc == 0, out.err
    rows = [json.loads(x) for x in out.out.splitlines() if x.startswith("{")]
    assert [r["id"] for r in rows] == ["d-noclaim", "d-ux", "a-code", "a-infra"]
    assert out.out.splitlines()[-2] == "by_category: code 2 | infrastructure 1 | user-experience 1"
    assert out.out.splitlines()[-1] == ("1 claim(s) cut at 240 characters: read one whole with "
                                        "pipeline-read.sh --id <id>")


def test_an_empty_selection_is_an_answer_when_the_counts_agree(tmp_path, capsys):
    live = [r for r in _LIVE if r["stage"] not in ("active", "discovered")]
    rc, out = _run(tmp_path, capsys, "--json", live=live)
    assert rc == 0, out.err
    report = json.loads(out.out)
    assert report["rows"] == [] and report["by_category"] == {}
    assert "--counts holds none at these stages" in json.dumps(report["controls"])


def test_a_store_with_no_hypothesis_yet_is_an_answer(tmp_path, capsys):
    """A new home: exit 4 here sent the Mind to the two old stage reads as well, three calls for two."""
    rc, out = _run(tmp_path, capsys, "--json", archive=[], live=[])
    assert rc == 0, out.err
    report = json.loads(out.out)
    assert report["rows"] == [] and report["by_category"] == {}
    assert "--counts holds none at any stage" in json.dumps(report["controls"])


def test_a_store_that_reads_empty_against_its_counts_is_invalid(tmp_path, capsys):
    counts = {**{s: 0 for s in STAGES}, "archived": 1}
    rc, out = _run(tmp_path, capsys, archive=[], live=[], counts=counts)
    assert rc == 4 and out.out == "" and "corpus_nonempty" in out.err
    rc, out = _run(tmp_path, capsys, "--no-reconcile", archive=[], live=[], recon=False)
    assert rc == 4 and out.out == "" and "corpus_nonempty" in out.err


def test_an_empty_selection_with_nonzero_counts_is_invalid(tmp_path, capsys):
    live = [r for r in _LIVE if r["stage"] not in ("active", "discovered")]
    counts = {s: 0 for s in STAGES}
    counts.update({"active": 2, "archived": 2, "resolved": 1})
    rc, out = _run(tmp_path, capsys, live=live, counts=counts)
    assert rc == 4 and out.out == ""
    assert "selection_nonempty" in out.err


def test_an_empty_selection_with_no_independent_count_is_invalid(tmp_path, capsys):
    live = [r for r in _LIVE if r["stage"] not in ("active", "discovered")]
    rc, out = _run(tmp_path, capsys, "--no-reconcile", live=live, recon=False)
    assert rc == 4 and out.out == ""


def test_a_missing_store_is_invalid_not_empty(tmp_path, capsys):
    world = _world(tmp_path)
    (world / "pipeline-archive.jsonl").unlink()
    rc = hcorp.main(["--world-dir", str(world), "--stage", "active,discovered", "--brief",
                     "--reconcile-json", str(_recon(tmp_path, _LIVE))])
    out = capsys.readouterr()
    assert rc == 4 and out.out == "" and "stores_present" in out.err


def test_an_unreadable_independent_count_exits_2(tmp_path, capsys):
    rc = hcorp.main(["--world-dir", str(_world(tmp_path)), "--stage", "active,discovered",
                     "--brief", "--reconcile-json", str(tmp_path / "absent.json")])
    out = capsys.readouterr()
    assert rc == 2 and out.out == ""


def test_brief_is_its_own_mode(tmp_path, capsys):
    for extra in (["--grep", "claim"], ["--reflection"]):
        rc, out = _run(tmp_path, capsys, *extra)
        assert rc == 2 and out.out == "" and "separate modes" in out.err


def test_the_handler_and_the_digest_call_it_with_the_old_reads_as_fallback():
    sq009 = (_ROOT / "core" / "config" / "spark-handlers" / "sq-009.md").read_text(encoding="utf-8")
    step0 = sq009[sq009.index("0. Load domain context"):sq009.index("0.1. Category steering")]
    assert "Bash: hypothesis-corpus.sh --stage active,discovered --brief" in step0
    assert "pipeline-read.sh --stage active, then discovered" in step0
    assert "Review the categories of existing active+discovered hypotheses from Step 0." in sq009
    digest = (_ROOT / "core" / "config" / "respond-interaction-learning-digest.md").read_text(
        encoding="utf-8")
    section = digest[digest.index("### Sub-step 7.5b"):digest.index("### Sub-step 7.5c")]
    line = next(x for x in section.splitlines() if x.startswith("1. Dedup:"))
    assert "hypothesis-corpus.sh --stage active,discovered --brief" in line
    assert "pipeline-read.sh --stage" in line
