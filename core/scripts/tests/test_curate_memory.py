"""Unit tests for curate-memory.py — the mechanical half of /aspirations-curate-memory.

`_run` is replaced with a FakeStore so no live store is read or written. The
load-bearing properties: triage pre-decides only the two cases the skill fixes
(live doc reference, auto-flagged with evidence), apply refuses ids that are
not active records and decisions missing their reason, and the exemption
window follows the live evidence (90 reviewed-valid zero, 14 zero, 30 positive).
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


def _load():
    spec = importlib.util.spec_from_file_location("curate_memory", str(SCRIPT_DIR / "curate-memory.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mod():
    return _load()


def cand(cid, evidence=0, rc=300, age=90, flagged=False):
    return {"id": cid, "evidence": evidence, "attested_evidence": 0, "retrieval_count": rc,
            "age_days": age, "auto_flagged_for_review": flagged, "times_cited": 0}


class FakeStore:
    def __init__(self, guards=None, rbs=None, report=None, fail=()):
        self.cands = {"guardrails": guards or [], "rb": rbs or []}
        self.report = report if report is not None else {
            "guardrails": [cand("guard-1"), cand("guard-2", evidence=0.5, flagged=True)],
            "rb": [cand("rb-1"), cand("rb-2", evidence=0.4)]}
        self.fail = set(fail)
        self.calls = []

    def run(self, name, *argv, stdin=None):
        self.calls.append((name, argv, stdin))
        if name in self.fail:
            return 1, "", "down"
        if name == "utilization-stats.sh":
            kind, sub = argv[0], argv[1]
            items = self.cands[kind] if sub == "candidates" else self.report[kind]
            return 0, json.dumps({"kind": kind, "items": items}), ""
        if name in ("guardrails-read.sh", "reasoning-bank-read.sh"):
            rid = argv[1]
            field = "rule" if name.startswith("guard") else "title"
            return 0, json.dumps({"id": rid, field: f"full text of {rid}", "trigger_condition": "when x"}), ""
        if name in ("guardrails-update-field.sh", "reasoning-bank-update-field.sh",
                    "aspirations-add-goal.sh", "journal-append.sh"):
            return 0, "{}", ""
        raise AssertionError(name)

    def writes(self, updater):
        return [c[1] for c in self.calls if c[0] == updater]


def use(mod, store, monkeypatch):
    monkeypatch.setattr(mod, "_run", store.run)
    return mod


CORPUS = [(".claude/rules/x.md", "see guard-707 and rb-9@ayoai-mind")]


def test_doc_refs_match_whole_ids_only(mod):
    assert mod.doc_refs("guard-707", CORPUS) == [".claude/rules/x.md"]
    assert mod.doc_refs("guard-70", CORPUS) == []
    assert mod.doc_refs("rb-9", CORPUS) == [".claude/rules/x.md"]


def test_doc_corpus_skips_history(mod, tmp_path):
    (tmp_path / "core/config/.history").mkdir(parents=True)
    (tmp_path / "core/config/a.md").write_text("guard-3")
    (tmp_path / "core/config/.history/a.md").write_text("guard-4")
    texts = dict(mod.doc_corpus(tmp_path))
    assert list(texts) == ["core/config/a.md"]


def test_triage_presets_and_defaults(mod, monkeypatch):
    s = FakeStore(guards=[cand("guard-707"), cand("guard-5"), cand("guard-6", evidence=0.3, flagged=True),
                          cand("guard-7", rc=50)],
                  rbs=[cand("rb-3", age=10)])
    r = use(mod, s, monkeypatch).triage(corpus=CORPUS)
    by = {i["id"]: i for i in r["items"]}
    assert by["guard-707"]["decision"] == "KEEP" and by["guard-707"]["reviewed_valid"] is True
    assert by["guard-707"]["default_retire"] is False
    assert by["guard-5"]["decision"] is None and by["guard-5"]["default_retire"] is True
    assert by["guard-5"]["rule"] == "full text of guard-5" and by["guard-5"]["trigger_condition"] == "when x"
    assert by["guard-6"]["decision"] == "KEEP" and by["guard-6"]["reviewed_valid"] is False
    assert by["guard-7"]["default_retire"] is False          # too few exposures
    assert by["rb-3"]["default_retire"] is False and by["rb-3"]["title"] == "full text of rb-3"
    assert r["undecided"] == 3 and r["counts"] == {"guardrails": 4, "rb": 1}
    assert not r["failures"]


def test_triage_reports_failed_reads(mod, monkeypatch):
    s = FakeStore(guards=[cand("guard-5")], fail={"guardrails-read.sh"})
    r = use(mod, s, monkeypatch).triage(corpus=[])
    assert r["failures"] and r["items"][0]["decision"] is None


@pytest.mark.parametrize("ev,rv,days", [(0, True, 90), (0, False, 14), (0.5, True, 30), (0.5, False, 30)])
def test_window_days(mod, ev, rv, days):
    assert mod.window_days(ev, rv) == days


TODAY = dt.date(2026, 12, 18)


def test_apply_writes_every_decision(mod, monkeypatch, tmp_path):
    s = FakeStore()
    decisions = [
        {"kind": "guardrails", "id": "guard-1", "decision": "RETIRE", "reason": "never used"},
        {"kind": "guardrails", "id": "guard-2", "decision": "KEEP"},
        {"kind": "rb", "id": "rb-1", "decision": "KEEP", "reviewed_valid": True},
        {"kind": "rb", "id": "rb-2", "decision": "REVISE", "reason": "trigger names a retired skill",
         "new_trigger": "when y"},
    ]
    res, code = use(mod, s, monkeypatch).apply(decisions, today=TODAY, world_dir=tmp_path)
    assert code == 0, res
    g = s.writes("guardrails-update-field.sh")
    assert ("guard-1", "status", "retired") in g and ("guard-1", "retirement_date", "2026-12-18") in g
    assert ("guard-1", "retirement_reason", "never used") in g
    assert ("guard-2", "next_review_eligible_at", "2027-01-17") in g          # positive evidence: 30d
    assert ("guard-2", "auto_flagged_for_review", "false") in g
    rb = s.writes("reasoning-bank-update-field.sh")
    assert ("rb-1", "next_review_eligible_at", "2027-03-18") in rb             # reviewed-valid zero: 90d
    assert ("rb-2", "next_review_eligible_at", "2027-01-17") in rb             # REVISE keeps 30d
    goal = next(c for c in s.calls if c[0] == "aspirations-add-goal.sh")
    assert goal[1] == ("asp-115",)
    body = json.loads(goal[2])
    assert body["title"] == "Maintain: revise rb-2 trigger_condition" and "when y" in body["description"]
    log = [json.loads(x) for x in (tmp_path / "curation-log.jsonl").read_text().splitlines()]
    assert log[0]["kind_breakdown"]["guardrails"] == {"retired": ["guard-1"], "kept": ["guard-2"],
                                                       "revised": [], "skipped": []}
    j = next(c for c in s.calls if c[0] == "journal-append.sh")
    assert j[1][:4] == ("--goal", "g-115-348", "--outcome-class", "routine")
    assert "guard(retired 1, kept 1, revised 0, skipped 0)" in res["summary"]
    assert "Auto-flagged cleared: 1." in res["summary"]


def test_apply_provisional_keep_is_14_days(mod, monkeypatch, tmp_path):
    s = FakeStore()
    use(mod, s, monkeypatch).apply([{"kind": "rb", "id": "rb-1", "decision": "KEEP"}],
                                   today=TODAY, world_dir=tmp_path)
    assert ("rb-1", "next_review_eligible_at", "2027-01-01") in s.writes("reasoning-bank-update-field.sh")


def test_skip_writes_nothing_but_is_logged(mod, monkeypatch, tmp_path):
    s = FakeStore()
    res, code = use(mod, s, monkeypatch).apply([{"kind": "rb", "id": "rb-1", "decision": "SKIP"}],
                                               today=TODAY, world_dir=tmp_path)
    assert code == 0 and not s.writes("reasoning-bank-update-field.sh")
    assert res["batch"]["kind_breakdown"]["rb"]["skipped"] == ["rb-1"]


@pytest.mark.parametrize("bad", [
    {"kind": "guardrails", "id": "guard-1", "decision": "RETIRE"},                       # no reason
    {"kind": "rb", "id": "rb-1", "decision": "REVISE", "reason": "x"},                   # no new_trigger
    {"kind": "rb", "id": "rb-1", "decision": None},                                      # undecided
    {"kind": "skills", "id": "rb-1", "decision": "KEEP"},
])
def test_invalid_decisions_write_nothing(mod, monkeypatch, tmp_path, bad):
    s = FakeStore()
    res, code = use(mod, s, monkeypatch).apply([bad], today=TODAY, world_dir=tmp_path)
    assert code == 2 and res["invalid"] and s.calls == []
    assert not (tmp_path / "curation-log.jsonl").exists()


def test_inactive_id_is_refused(mod, monkeypatch, tmp_path):
    s = FakeStore()
    res, code = use(mod, s, monkeypatch).apply(
        [{"kind": "guardrails", "id": "guard-99", "decision": "RETIRE", "reason": "x"}],
        today=TODAY, world_dir=tmp_path)
    assert code == 2 and "not an active record" in res["invalid"][0]
    assert not s.writes("guardrails-update-field.sh")


def test_duplicate_decision_refused(mod):
    d = {"kind": "rb", "id": "rb-1", "decision": "SKIP"}
    assert any("twice" in p for p in mod.validate([d, dict(d)]))


def test_report_failure_writes_nothing(mod, monkeypatch, tmp_path):
    s = FakeStore(fail={"utilization-stats.sh"})
    res, code = use(mod, s, monkeypatch).apply([{"kind": "rb", "id": "rb-1", "decision": "SKIP"}],
                                               today=TODAY, world_dir=tmp_path)
    assert code == 1 and not (tmp_path / "curation-log.jsonl").exists()


def test_write_failure_is_reported(mod, monkeypatch, tmp_path):
    s = FakeStore(fail={"reasoning-bank-update-field.sh"})
    res, code = use(mod, s, monkeypatch).apply([{"kind": "rb", "id": "rb-1", "decision": "KEEP"}],
                                               today=TODAY, world_dir=tmp_path)
    assert code == 1 and any("reasoning-bank-update-field.sh" in f for f in res["failures"])


def test_empty_sweep_still_logs_and_journals(mod, monkeypatch, tmp_path):
    s = FakeStore()
    res, code = use(mod, s, monkeypatch).apply([], today=TODAY, world_dir=tmp_path)
    assert code == 0 and "caught up" in res["summary"]
    assert (tmp_path / "curation-log.jsonl").exists()
    assert any(c[0] == "journal-append.sh" for c in s.calls)


def test_dry_run_writes_nothing(mod, monkeypatch, tmp_path):
    s = FakeStore()
    res, code = use(mod, s, monkeypatch).apply(
        [{"kind": "guardrails", "id": "guard-1", "decision": "RETIRE", "reason": "x"}],
        today=TODAY, dry_run=True, world_dir=tmp_path)
    assert code == 0 and res["applied"][0]["writes"][0] == ("status", "retired")
    assert [c[0] for c in s.calls] == ["utilization-stats.sh", "utilization-stats.sh"]
    assert not (tmp_path / "curation-log.jsonl").exists()


def test_main_apply_accepts_triage_output(mod, monkeypatch, capsys):
    s = FakeStore()
    use(mod, s, monkeypatch)
    payload = {"items": [{"kind": "rb", "id": "rb-1", "decision": "SKIP", "evidence": 0}]}
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(json.dumps(payload)))
    assert mod.main(["apply", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["batch"]["kind_breakdown"]["rb"]["skipped"] == ["rb-1"]
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("not json"))
    assert mod.main(["apply"]) == 2
