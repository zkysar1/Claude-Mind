"""Tests for source-reliability-record.py. The pipeline read is faked and the
world directory is a tmp_path; no live store is touched."""
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "source-reliability-record.py"
_spec = importlib.util.spec_from_file_location("source_reliability_record", SCRIPT)
srr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(srr)

TODAY = "2026-12-20"


def fake_run(rec):
    def run(script, *args):
        assert script == "pipeline-read.sh" and args[0] == "--id"
        return 0, json.dumps(rec), ""
    return run


def rec(outcome="CONFIRMED", sv=None, category="infra"):
    r = {"id": "2026-12-01_x", "outcome": outcome, "category": category}
    if sv is not None:
        r["source_validation"] = sv
    return r


def sv(agreement, *verdicts):
    return {"agreement": agreement, "sources": [{"source_id": s, "verdict": v} for s, v in verdicts]}


def world(tmp_path, data):
    (tmp_path / "sources.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return tmp_path


def load(w):
    return yaml.safe_load((w / "sources.yaml").read_text(encoding="utf-8"))


def go(w, r, **kw):
    return srr.record("2026-12-01_x", run=fake_run(r), world=w, today=TODAY, **kw)


def test_list_shape_stays_a_list_and_a_new_source_is_created(tmp_path):
    w = world(tmp_path, {"last_updated": None, "total_sources": 1,
                         "sources": [{"id": "a", "total_signals": 3, "correct_signals": 1}]})
    rc, out = go(w, rec(sv=sv("unanimous", ("a", "YES"), ("b", "YES"))))
    data = load(w)
    assert rc == 0 and isinstance(data["sources"], list) and data["total_sources"] == 2
    a, b = data["sources"]
    assert (a["total_signals"], a["correct_signals"], a["reliability"]) == (4, 2, 0.5)
    assert b == {"id": "b", "total_signals": 1, "correct_signals": 1, "reliability": 1.0,
                 "last_seen": TODAY, "times_in_unanimous": 1, "categories": ["infra"]}
    assert [r["created"] for r in out["sources"]] == [False, True] and data["last_updated"] == TODAY


def test_dict_shape_stays_a_dict(tmp_path):
    w = world(tmp_path, {"sources": {"a": {"total_signals": 1, "correct_signals": 1, "categories": ["infra"]}}})
    go(w, rec(sv=sv("single_source", ("a", "YES"))))
    data = load(w)
    assert isinstance(data["sources"], dict) and data["sources"]["a"]["total_signals"] == 2
    assert data["sources"]["a"]["categories"] == ["infra"]


def test_flat_file_stays_flat(tmp_path):
    w = world(tmp_path, {"a": {"total_signals": 1, "correct_signals": 0}})
    go(w, rec(sv=sv("single_source", ("a", "YES"))))
    data = load(w)
    assert set(data) == {"a"} and data["a"]["total_signals"] == 2


def test_contested_counts_the_minority_and_unclear_is_no_signal(tmp_path):
    w = world(tmp_path, {"sources": []})
    rc, out = go(w, rec(outcome="CORRECTED", sv=sv("contested", ("a", "YES"), ("b", "NO"), ("c", "UNCLEAR"))))
    by = {e["id"]: e for e in load(w)["sources"]}
    assert by["a"]["times_was_minority"] == 1 and by["a"]["correct_signals"] == 0
    assert by["b"]["correct_signals"] == 1 and "times_was_minority" not in by["b"]
    assert by["c"]["total_signals"] == 0 and by["c"]["reliability"] is None
    assert all(e["times_in_contested"] == 1 for e in by.values())
    assert "minority=1" in srr.summary(out)


def test_legacy_pairs_when_no_source_validation(tmp_path):
    w = world(tmp_path, {"sources": []})
    rc, out = go(w, rec(), pairs=srr.parse_pairs(["x.com:right", "y.org:wrong"]))
    by = {e["id"]: e for e in load(w)["sources"]}
    assert out["path"] == "legacy" and by["x.com"]["reliability"] == 1.0 and by["y.org"]["reliability"] == 0.0
    assert "times_in_unanimous" not in by["x.com"]
    with pytest.raises(ValueError):
        srr.parse_pairs(["nocolon"])


def test_violation_count_reads_only_the_named_cause(tmp_path):
    w = world(tmp_path, {"sources": []})
    (w / "knowledge" / "patterns").mkdir(parents=True)
    (w / "knowledge" / "patterns" / "violations.md").write_text(
        "- **Root cause category**: overconfidence\n- **Root cause category**: `overconfidence`\n"
        "- **Root cause category**: model-error\n", encoding="utf-8")
    rc, out = go(w, rec(outcome="CORRECTED"), cause="overconfidence")
    assert out["violation"] == {"cause": "overconfidence", "earlier": 2, "occurrence": 3}
    empty = tmp_path / "empty"
    empty.mkdir()
    assert go(world(empty, {}), rec(outcome="CORRECTED"), cause="black-swan")[1]["violation"]["occurrence"] == 1


def test_dry_run_and_unscored_outcomes_write_nothing(tmp_path):
    w = world(tmp_path, {"sources": []})
    before = (w / "sources.yaml").read_text(encoding="utf-8")
    rc, out = go(w, rec(sv=sv("unanimous", ("a", "YES"))), dry_run=True)
    assert rc == 0 and out["dry_run"] and (w / "sources.yaml").read_text(encoding="utf-8") == before
    rc, out = go(w, rec(outcome="INCONCLUSIVE", sv=sv("unanimous", ("a", "YES"))))
    assert rc == 2 and "not scored" in out["error"] and (w / "sources.yaml").read_text(encoding="utf-8") == before


def test_unreadable_record_is_refused(tmp_path):
    rc, out = srr.record("x", run=lambda *a: (0, json.dumps({"error": "not_found"}), ""), world=tmp_path)
    assert rc == 2 and "not_found" in out["error"]
