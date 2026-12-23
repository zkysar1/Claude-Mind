"""curation-candidates.py: /reflect-maintain --curate-memory Step 1's candidate gather.

Every reader is an injected runner, so no live store or daemon is touched. What is
pinned: guard-707's bar through the shared predicate (200 retrievals, 60 days,
zero helpful+cited+inferred), the hard keeps through bulk-retire-dead-entries.py's
own gate, the three signature tests, the experience/tree-node join, the scope
filter, and that an unread or unprobed store is an error with exit 2, never zero.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parents[1]
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

spec = importlib.util.spec_from_file_location("curation_candidates_t",
                                              CORE_SCRIPTS / "curation-candidates.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

TODAY = date(2026, 12, 20)
DAY60 = "2026-10-21"   # exactly 60 days before TODAY
DAY59 = "2026-10-22"


def rec(rid, rc=200, created=DAY60, cat="infra", **util):
    u = {"times_helpful": 0, "times_cited": 0, "times_inferred_helpful": 0,
         "retrieval_count": rc}
    u.update(util)
    return {"id": rid, "status": "active", "category": cat, "created": created,
            "rule": "rule of %s" % rid, "title": "title of %s" % rid, "utilization": u}


def sig(sid, acc=0.5, total=5, rc=0, created_session=None, cat=None):
    s = {"id": sid, "status": "active", "name": "sig %s" % sid,
         "outcome_stats": {"confirmed": 0, "total": total, "accuracy": acc},
         "utilization": {"retrieval_count": rc}, "created_session": created_session}
    if cat:
        s["category"] = cat
    return s


class Runner:
    def __init__(self, guards=(), rbs=(), sigs=(), meta=None, exps=(), tree=None,
                 wm=None, fail=()):
        self.answers = {
            "guardrails-read.sh": list(guards), "reasoning-bank-read.sh": list(rbs),
            "pattern-signatures-read.sh": list(sigs),
            "aspirations-read.sh": meta if meta is not None else {"session_count": 50},
            "experience-read.sh": list(exps),
            "tree-read.sh": tree if tree is not None else {"nodes": {}},
            "wm-read.sh": wm}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, name, *argv):
        self.calls.append((name,) + argv)
        if name in self.fail:
            return 1, "", "daemon down"
        return 0, json.dumps(self.answers[name]), ""


def ok_gate(keep=None):
    keep = keep or {}
    return lambda: {"ok": True, "why": "controls passed",
                    "keep": lambda r, today: keep.get(r["id"], [])}


def run(runner, *argv, gate=None, capsys=None):
    rc = cc.main(list(argv), runner=runner, gate_loader=gate or ok_gate(), today=TODAY)
    out = capsys.readouterr().out
    return rc, json.loads(out) if out.strip() else None


def ids(rows):
    return [r["id"] for r in rows]


def test_guard_707_bar_is_the_shared_predicate(capsys):
    runner = Runner(guards=[rec("guard-1"), rec("guard-2", rc=199), rec("guard-3", created=DAY59)],
                    rbs=[rec("rb-1", rc=900), rec("rb-2", rc=400, times_helpful=1)])
    rc, out = run(runner, "--kinds", "guardrails,rb", capsys=capsys)
    assert rc == 0
    assert ids(out["guardrails"]["candidates"]) == ["guard-1"]
    assert ids(out["rb"]["candidates"]) == ["rb-1"]
    assert out["guardrails"]["candidates"][0]["age_days"] == 60
    assert out["guardrails"]["active"] == 3


def test_live_inferred_helpful_counter_removes_a_candidate(capsys):
    # The reader serves the live sidecar view (); one inferred-helpful
    # attestation is enough to keep an entry off the slate ().
    runner = Runner(guards=[rec("guard-1", rc=5000, times_inferred_helpful=1)])
    rc, out = run(runner, "--kinds", "guardrails", capsys=capsys)
    assert rc == 0 and out["guardrails"]["candidates"] == []


def test_hard_keeps_come_from_bulk_retire_gate(capsys, monkeypatch):
    bre = cc.bulk_retire()
    corpus = [(".claude/rules/example.md", "The rule is stated in guard-9102 and nowhere else.")]
    monkeypatch.setattr(bre, "_build_citation_corpus",
                        lambda: (list(corpus), {"framework_files": 1, "external_files": 0}))
    window = dict(rec("guard-9103"), next_review_eligible_at="2027-01-15")
    runner = Runner(guards=[rec("guard-9101"), rec("guard-9102"), window])
    rc, out = run(runner, "--kinds", "guardrails", gate=cc.load_gate, capsys=capsys)
    assert rc == 0
    g = out["guardrails"]
    assert ids(g["candidates"]) == ["guard-9101"]
    kept = {r["id"]: r["keep_reasons"] for r in g["kept"]}
    assert set(kept) == {"guard-9102", "guard-9103"}
    assert "doc-referenced" in kept["guard-9102"][0]
    assert "review window open until 2027-01-15" in kept["guard-9103"][0]
    assert "positive control guard-9102 found" in g["citation_scan"]


def test_untrusted_citation_scan_is_an_error_not_a_slate(capsys):
    gate = lambda: {"ok": False, "why": "corpus read failed", "keep": None}  # noqa: E731
    runner = Runner(guards=[rec("guard-1")], rbs=[rec("rb-1")], sigs=[sig("sig-1")])
    rc, out = run(runner, "--kinds", "guardrails,rb,signatures", gate=gate, capsys=capsys)
    assert rc == 2
    for kind in ("guardrails", "rb"):
        assert "citation scan not trusted" in out[kind]["error"]
        assert "candidates" not in out[kind]
    assert "error" not in out["signatures"]


def test_signature_tests(capsys):
    sigs = [sig("sig-1", acc=0.29, total=10), sig("sig-2", acc=0.29, total=9),
            sig("sig-3", total=1, rc=10), sig("sig-4", total=1, rc=9),
            sig("sig-5", total=0, created_session=40), sig("sig-6", total=0, created_session=41),
            sig("sig-7", acc=None, total=0, rc=12, created_session=1)]
    runner = Runner(sigs=sigs, meta={"session_count": 50})
    rc, out = run(runner, "--kinds", "signatures", capsys=capsys)
    assert rc == 0
    got = {r["id"]: r["reasons"] for r in out["signatures"]["candidates"]}
    assert got == {"sig-1": ["contradicted"], "sig-3": ["noise"], "sig-5": ["stale"],
                   "sig-7": ["noise", "stale"]}
    assert out["signatures"]["session_count"] == 50
    assert [c for c in runner.calls if c[0] == "aspirations-read.sh"] == [("aspirations-read.sh", "--meta")]


def test_signatures_without_session_count_is_an_error(capsys):
    runner = Runner(sigs=[sig("sig-1")], fail={"aspirations-read.sh"})
    rc, out = run(runner, "--kinds", "signatures", capsys=capsys)
    assert rc == 2 and "aspirations-read.sh --meta exited 1" in out["signatures"]["error"]


def test_scope_drops_other_categories(capsys):
    runner = Runner(guards=[rec("guard-1", cat="infra"), rec("guard-2", cat="pricing")],
                    sigs=[sig("sig-1", acc=0.1, total=20, cat="pricing"),
                          sig("sig-2", acc=0.1, total=20)])
    rc, out = run(runner, "--kinds", "guardrails,signatures", "--scope", "infra", capsys=capsys)
    assert rc == 0
    assert ids(out["guardrails"]["candidates"]) == ["guard-1"]
    assert ids(out["signatures"]["candidates"]) == ["sig-2"]   # no category: not shown out of scope
    assert out["scope"] == ["infra"]


def test_unreadable_store_exits_2_and_other_kinds_stand(capsys):
    runner = Runner(rbs=[rec("rb-1")], fail={"guardrails-read.sh"})
    rc, out = run(runner, "--kinds", "guardrails,rb", capsys=capsys)
    assert rc == 2
    assert "guardrails-read.sh --active exited 1" in out["guardrails"]["error"]
    assert "candidates" not in out["guardrails"]
    assert ids(out["rb"]["candidates"]) == ["rb-1"]


def test_schema_probe_field_absent_everywhere_is_an_error(capsys):
    bare = [{"id": "guard-1", "status": "active", "created": DAY60,
             "utilization": {"times_helpful": 0, "retrieval_count": 300}}]
    runner = Runner(guards=bare)
    rc, out = run(runner, "--kinds", "guardrails", capsys=capsys)
    assert rc == 2
    g = out["guardrails"]
    assert "utilization.times_cited present in 0 of 1" in g["error"]
    assert g["fields_seen"]["utilization.retrieval_count"] == "1/1"
    assert "candidates" not in g


def test_experiences_unused_and_aging_nodes(capsys):
    exps = [{"id": "exp-1", "category": "infra", "created": "2026-10-01",
             "retrieval_stats": {"retrieval_count": 0}, "tree_nodes_related": ["a", "b"]},
            {"id": "exp-2", "category": "infra", "created": "2026-12-10",
             "retrieval_stats": {"retrieval_count": 0}, "tree_nodes_related": ["a", "c"]},
            {"id": "exp-3", "category": "infra", "created": "2026-01-01",
             "retrieval_stats": {"retrieval_count": 2}, "tree_nodes_related": []}]
    tree = {"nodes": {"a": {"last_updated": "2026-09-01"}, "b": {"last_updated": "2026-12-01"}}}
    runner = Runner(exps=exps, tree=tree)
    rc, out = run(runner, "--kinds", "experiences", capsys=capsys)
    assert rc == 0
    e = out["experiences"]
    assert e["unused"] == ["exp-1"]
    assert e["tree_node_flags"] == [{"key": "a", "last_updated": "2026-09-01", "age_days": 110,
                                     "experiences": ["exp-1", "exp-2"]}]
    assert e["tree_nodes_unread"] == ["c"]
    assert ("experience-read.sh", "--least-retrieved", "10") in runner.calls


def test_wm_scan_counts_and_advisory_failure(capsys):
    wm = {"scanned_at": "2026-12-19T10:00:00", "sample_cap": 25,
          "reasoning-bank": {"zero_hit_high_exposure_count": 7, "never_retrieved_count": 3,
                             "zero_hit_high_exposure": ["rb-1"]},
          "guardrails": {"error": "report failed"}}
    rc, out = run(Runner(wm=wm), "--kinds", "rb", capsys=capsys)
    assert rc == 0
    assert out["wm_scan"] == {"scanned_at": "2026-12-19T10:00:00",
                              "reasoning-bank": {"zero_hit_high_exposure_count": 7,
                                                 "never_retrieved_count": 3},
                              "guardrails": {"error": "report failed"}}
    rc, out = run(Runner(fail={"wm-read.sh"}), "--kinds", "rb", capsys=capsys)
    assert rc == 0 and "error" in out["wm_scan"]


def test_readers_called_as_the_step_named(capsys):
    runner = Runner()
    run(runner, capsys=capsys)
    assert ("guardrails-read.sh", "--active") in runner.calls
    assert ("reasoning-bank-read.sh", "--active") in runner.calls
    assert ("pattern-signatures-read.sh", "--active") in runner.calls
    assert ("wm-read.sh", "memory_curation_candidates", "--json") in runner.calls


@pytest.mark.parametrize("kinds", ["guardrails,bogus", ""])
def test_unknown_kinds_exit_2(kinds, capsys):
    assert cc.main(["--kinds", kinds], runner=Runner(), today=TODAY) == 2
    assert capsys.readouterr().out == ""


def test_wrapper_follows_repo_pattern():
    sh = (CORE_SCRIPTS / "curation-candidates.sh").read_text(encoding="utf-8").splitlines()
    assert sh[0] == "#!/usr/bin/env bash"
    assert sh[-5:] == [
        "set -euo pipefail",
        'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
        'cd "$PROJECT_ROOT"',
        'source "$CORE_ROOT/scripts/_platform.sh"',
        'exec python3 "$CORE_ROOT/scripts/curation-candidates.py" "$@"']


def test_curate_memory_step_1_makes_the_call():
    text = (PROJECT_ROOT / "core" / "config" / "reflect-maintain-modes" /
            "curate-memory.md").read_text(encoding="utf-8")
    step1 = text.split("## Step 1:")[1].split("## Step 2:")[0]
    assert "curation-candidates.sh" in step1
    assert "experience-archive.sh" in step1
    for gone in ("guardrails-read.sh --active", "reasoning-bank-read.sh --active",
                 "pattern-signatures-read.sh --active"):
        assert gone not in step1
