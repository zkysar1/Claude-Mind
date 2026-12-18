"""bulk-retire-dead-entries: --apply is held to guard-707's bar and hard keeps ().

The tool nominates on the shared predicate's census numbers (100 retrievals, 30
days) and, until g-115-8553, retired the whole nominated slate. It never looked for
a citation or a curator's review window, and 4 of 4 entries on the 2026-09-01 slate
were ones guard-707 says to KEEP. These tests pin what the change added:

  * --apply below guard-707's bar refuses (exit 2) and writes nothing;
  * at the bar it retires only an entry that no live file cites and no review
    window covers;
  * the citation scan that decides that proves itself first and fails CLOSED;
  * the census defaults stay the numbers memevo_bench.py is held to.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load(alias, filename):
    path = CORE_SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bre = _load("bulk_retire_dead_entries_guard707_t", "bulk-retire-dead-entries.py")

TODAY = date.today()
OLD = "2020-01-01T00:00:00"  # far past guard-707's 60-day floor
YESTERDAY = (TODAY - timedelta(days=1)).isoformat()
TOMORROW = (TODAY + timedelta(days=1)).isoformat()
NEXT_MONTH = (TODAY + timedelta(days=30)).isoformat()

# The corpus the fixtures hand the tool. rb-9002 and guard-9102 are the ids it cites;
# rb-9002 comes first, so it is also the citation the positive control picks.
CORPUS = [(".claude/rules/example.md",
           "The rule is stated in rb-9002 and guard-9102 and nowhere else.")]
SUMMARY = {"framework_files": 1, "external_files": 0}
BAR = ["--min-retrievals", "200", "--min-age-days", "60"]


def _rec(rid, rc=250, **extra):
    rec = {
        "id": rid, "status": "active", "created": OLD, "title": f"title of {rid}",
        "utilization": {"retrieval_count": rc, "times_helpful": 0,
                        "times_cited": 0, "times_inferred_helpful": 0},
    }
    rec.update(extra)
    return rec


def _write_store(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _read_store(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


@pytest.fixture
def stores(tmp_path, monkeypatch):
    """Tmp stores holding one record per outcome, wired into the tool."""
    rb = tmp_path / "reasoning-bank.jsonl"
    guard = tmp_path / "guardrails.jsonl"
    _write_store(rb, [
        _rec("rb-9001"),                                      # at the bar, uncited, no window
        _rec("rb-9002"),                                      # at the bar, CITED
        _rec("rb-9003", next_review_eligible_at=NEXT_MONTH),  # at the bar, window OPEN
        _rec("rb-9004", rc=150),                              # nominated at 100/30, BELOW the bar
    ])
    _write_store(guard, [_rec("guard-9101"), _rec("guard-9102")])
    monkeypatch.setattr(bre, "RB_PATH", rb)
    monkeypatch.setattr(bre, "GUARD_PATH", guard)
    monkeypatch.setattr(bre, "_load_counters", lambda kind, world_dir=None: {})
    monkeypatch.setattr(bre, "_build_citation_corpus",
                        lambda: (list(CORPUS), dict(SUMMARY)))
    return rb, guard


def _run(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["bulk-retire-dead-entries.py", *argv])
    rc = bre.main()
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


@pytest.mark.parametrize("argv", [
    ["--apply"],                                                      # the defaults: 100 / 30
    ["--min-retrievals", "200", "--apply"],                           # age floor missed
    ["--min-age-days", "60", "--apply"],                              # retrieval floor missed
    ["--min-retrievals", "199", "--min-age-days", "60", "--apply"],   # one under
])
def test_apply_below_the_bar_refuses_and_writes_nothing(stores, monkeypatch, capsys, argv):
    rb, guard = stores
    before = (rb.read_bytes(), guard.read_bytes())
    rc, _out, err = _run(monkeypatch, capsys, *argv)
    assert rc == 2
    assert "REFUSED" in err and "guard-707" in err
    assert (rb.read_bytes(), guard.read_bytes()) == before


def test_apply_at_the_bar_retires_only_what_nothing_blocks(stores, monkeypatch, capsys):
    rb, guard = stores
    # The tool stamps the date it runs on, so read the clock around the run, not at import:
    # TODAY is read at collection, and a suite that crossed midnight before reaching this test
    # read '<today>' == '<yesterday>' (measured 2026-12-16 with the import clock shifted back).
    run_dates = {date.today().isoformat()}
    rc, out, _err = _run(monkeypatch, capsys, *BAR, "--apply", "--reason", "g8553-test")
    run_dates.add(date.today().isoformat())
    assert rc == 0
    rb_by_id = {r["id"]: r for r in _read_store(rb)}
    assert rb_by_id["rb-9001"]["status"] == "retired"
    assert rb_by_id["rb-9001"]["retirement_reason"] == "g8553-test"
    assert rb_by_id["rb-9001"]["retirement_date"] in run_dates
    assert rb_by_id["rb-9002"]["status"] == "active"   # a live file cites it
    assert rb_by_id["rb-9003"]["status"] == "active"   # a curator kept it, window open
    assert rb_by_id["rb-9004"]["status"] == "active"   # below the bar
    guard_by_id = {r["id"]: r for r in _read_store(guard)}
    assert guard_by_id["guard-9101"]["status"] == "retired"
    assert guard_by_id["guard-9102"]["status"] == "active"   # cited
    assert "KEEP    rb-9002" in out and "doc-referenced in 1 live file(s)" in out
    assert "KEEP    rb-9003" in out and f"review window open until {NEXT_MONTH}" in out


def test_dry_run_reports_the_split_and_writes_nothing(stores, monkeypatch, capsys):
    rb, _guard = stores
    before = rb.read_bytes()
    rc, out, err = _run(monkeypatch, capsys, "--store", "rb")
    assert rc == 0
    assert rb.read_bytes() == before
    # the census keeps the shared predicate's numbers (memevo_bench.py matches them)
    assert "retrieval_count >= 100" in err and "age >= 30 days" in err
    assert "DRY-RUN" in err
    assert "4 nominated, 1 below the bar" in out and "3 at it" in out
    assert "RETIRE  rb-9001" in out
    assert "at the bar 3: kept 2, retirable 1" in out


def test_scan_is_not_read_when_nothing_is_at_the_bar(stores, monkeypatch, capsys):
    # The corpus read is the expensive step: a slate wholly below the bar never pays it.
    def boom():
        raise AssertionError("corpus read for a slate with nothing at the bar")
    monkeypatch.setattr(bre, "_build_citation_corpus", boom)
    rb, _guard = stores
    _write_store(rb, [_rec("rb-9004", rc=150)])
    rc, out, _err = _run(monkeypatch, capsys, "--store", "rb")
    assert rc == 0
    assert "1 nominated, 1 below the bar" in out and "0 at it" in out
    assert "citation scan:" not in out


def test_window_is_strictly_after_today():
    # utilization-stats.py exempts while the date is STRICTLY after today ().
    def cites_nothing(_rid, corpus=None):
        return (False, [])

    def keep(**extra):
        return bre._keep_reasons(_rec("rb-1", **extra), TODAY, [], cites_nothing)

    assert keep(next_review_eligible_at=TOMORROW)
    assert not keep(next_review_eligible_at=TODAY.isoformat())
    assert not keep(next_review_eligible_at=YESTERDAY)
    assert not keep(next_review_eligible_at="not a date")
    assert not keep()
    # a full timestamp reads as its date
    assert keep(next_review_eligible_at=NEXT_MONTH + "T08:00:00Z")


def test_keep_reason_names_the_citing_files_and_counts_the_rest():
    from guardrail_retire import doc_referenced
    corpus = [(f"world/conventions/c{i}.md", "see rb-77") for i in range(5)]
    reasons = bre._keep_reasons(_rec("rb-77"), TODAY, corpus, doc_referenced)
    assert len(reasons) == 1
    assert "doc-referenced in 5 live file(s)" in reasons[0] and "(+2 more)" in reasons[0]
    # rb-7 is not cited by rb-77: the digit boundary guard-707's matcher relies on
    assert not bre._keep_reasons(_rec("rb-7"), TODAY, corpus, doc_referenced)


def test_external_corpus_reads_documents_not_ledgers_or_history(tmp_path):
    world, meta = tmp_path / "world", tmp_path / "meta"
    for d in ("conventions/.history", "knowledge/tree/a", "knowledge/archive"):
        (world / d).mkdir(parents=True)
    meta.mkdir()
    (world / "conventions" / "c.md").write_text("cites rb-5", encoding="utf-8")
    (world / "knowledge" / "tree" / "a" / "n.md").write_text("cites rb-6", encoding="utf-8")
    (world / "knowledge" / "archive" / "old.md").write_text("cites rb-7", encoding="utf-8")
    (meta / "strategy.yaml").write_text("cites: rb-8", encoding="utf-8")
    (meta / "ledger.jsonl").write_text('{"note": "rb-9"}\n', encoding="utf-8")
    (world / "conventions" / ".history" / "c.md").write_text("cites rb-10", encoding="utf-8")
    (world / "elsewhere.md").write_text("cites rb-11", encoding="utf-8")  # no citing surface
    labels = {label for label, _text in bre._external_corpus(world, meta)}
    assert labels == {"world/conventions/c.md", "world/knowledge/tree/a/n.md",
                      "world/knowledge/archive/old.md", "meta/strategy.yaml"}


def test_build_citation_corpus_adds_the_external_surfaces(tmp_path, monkeypatch):
    import guardrail_retire
    world, meta = tmp_path / "world", tmp_path / "meta"
    (world / "conventions").mkdir(parents=True)
    meta.mkdir()
    (world / "conventions" / "c.md").write_text("cites rb-5", encoding="utf-8")
    monkeypatch.setattr(guardrail_retire, "_doc_corpus",
                        lambda *a, **k: ([("CLAUDE.md", "cites rb-1")], None))
    monkeypatch.setattr(bre, "WORLD_DIR", world)
    monkeypatch.setattr(bre, "META_DIR", meta)
    corpus, summary = bre._build_citation_corpus()
    assert [label for label, _text in corpus] == ["CLAUDE.md", "world/conventions/c.md"]
    assert summary == {"framework_files": 1, "framework_scope": "full",
                       "external_files": 1}


def test_controls_pass_on_a_corpus_that_cites_something():
    from guardrail_retire import doc_referenced
    ok, why = bre._citation_controls(CORPUS, doc_referenced)
    assert ok, why


def test_controls_fail_on_an_empty_or_citation_free_corpus():
    from guardrail_retire import doc_referenced
    assert bre._citation_controls([], doc_referenced)[0] is False
    ok, why = bre._citation_controls([("a.md", "no ids in here")], doc_referenced)
    assert ok is False and "read nothing real" in why


def test_controls_fail_on_a_matcher_that_matches_everything():
    ok, why = bre._citation_controls(CORPUS, lambda _rid, corpus=None: (True, ["x"]))
    assert ok is False and "negative control failed" in why


def test_controls_fail_on_a_matcher_that_finds_nothing():
    ok, why = bre._citation_controls(CORPUS, lambda _rid, corpus=None: (False, []))
    assert ok is False and "positive control failed" in why


def test_apply_refuses_when_the_scan_cannot_be_trusted(stores, monkeypatch, capsys):
    rb, guard = stores
    before = (rb.read_bytes(), guard.read_bytes())
    monkeypatch.setattr(bre, "_build_citation_corpus",
                        lambda: ([], {"framework_files": 0, "external_files": 0}))
    rc, out, err = _run(monkeypatch, capsys, *BAR, "--apply")
    assert rc == 2
    assert "NOT TRUSTED" in out and "REFUSED" in err
    assert (rb.read_bytes(), guard.read_bytes()) == before


def test_apply_refuses_when_the_corpus_read_raises(stores, monkeypatch, capsys):
    def boom():
        raise OSError("unreadable")
    monkeypatch.setattr(bre, "_build_citation_corpus", boom)
    rb, guard = stores
    before = (rb.read_bytes(), guard.read_bytes())
    rc, _out, err = _run(monkeypatch, capsys, *BAR, "--apply")
    assert rc == 2 and "corpus read failed (OSError)" in err
    assert (rb.read_bytes(), guard.read_bytes()) == before
