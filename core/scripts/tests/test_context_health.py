"""Tests for context-health.py (the boot report's context-health checks)."""

import importlib.util
import json
import subprocess
from datetime import date
from pathlib import Path

import yaml

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "context-health.py"
WRAPPER = ROOT / "core" / "scripts" / "context-health.sh"
BOOT = ROOT / ".claude" / "skills" / "boot" / "SKILL.md"

spec = importlib.util.spec_from_file_location("context_health", SCRIPT)
ch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ch)

TODAY = date(2026, 12, 18)


def test_stale_nodes_and_corrected_citations():
    nodes = {
        "old": {"last_updated": "2026-11-01", "file": "world/knowledge/tree/a/old.md"},
        "older": {"last_updated": "2026-10-01", "file": "world/knowledge/tree/b/older.md"},
        "fresh": {"last_updated": "2026-12-10"},
        "undated": {"file": "x.md"},
    }
    corrected = [
        {"id": "h1", "context_manifest": {"tree_nodes_read": ["old"]}},
        {"id": "h2", "context_consulted": {"tree_nodes_read": ["knowledge/tree/b/older.md"]}},
        {"id": "h3", "context_manifest": {"tree_nodes_read": [{"key": "fresh"}]}},
        {"id": "h4"},
    ]
    out = ch.stale_knowledge(nodes, corrected, TODAY)
    assert [r["node"] for r in out["stale"]["items"]] == ["older", "old"]
    flagged = {r["node"]: r["corrected_hypotheses"] for r in out["stale_and_corrected"]["items"]}
    assert flagged == {"old": ["h1"], "older": ["h2"]}
    assert out["fields_seen"] == {"nodes": 4, "nodes_with_last_updated": 3,
                                  "corrected_hypotheses": 4,
                                  "corrected_with_tree_nodes_read": 3}


def test_fourteen_days_is_not_stale():
    out = ch.stale_knowledge({"edge": {"last_updated": "2026-12-04"}}, [], TODAY)
    assert out["stale"]["count"] == 0


def test_lists_are_capped_with_full_count():
    nodes = {"n%02d" % i: {"last_updated": "2026-01-01"} for i in range(30)}
    out = ch.stale_knowledge(nodes, [], TODAY)
    assert out["stale"]["count"] == 30 and len(out["stale"]["items"]) == ch.CAP


def test_declining_patterns():
    sigs = [
        {"id": "sig-1", "outcome_stats": {"confirmed": 1, "total": 6}},
        {"id": "sig-2", "outcome_stats": {"confirmed": 1, "total": 3}},
        {"id": "sig-3", "outcome_stats": {"confirmed": 5, "total": 6}},
        {"id": "sig-4", "outcome_stats": {"total": 8, "accuracy": 40}},
        {"id": "sig-5"},
    ]
    out = ch.declining_patterns(sigs)
    assert [r["id"] for r in out["flags"]["items"]] == ["sig-1", "sig-4"]
    assert out["fields_seen"] == {"signatures": 5, "with_outcome_stats": 4}


def test_contradictions():
    nodes = {"a": {"interference_with": ["b", "c"]}, "b": {"interference_with": []},
             "d": {"interference_with": "e"}, "f": {}}
    out = ch.contradictions(nodes)
    assert [(r["node"], r["with"]) for r in out["flags"]["items"]] == [("a", "b"), ("a", "c"), ("d", "e")]
    assert out["fields_seen"]["nodes_with_interference_with"] == 3


def test_unreliable_sources_shapes():
    keyed = {"sources": {
        "s1": {"reliability": 0.3, "total_signals": 10},
        "s2": {"reliability": 30, "total_signals": 6},
        "s3": {"reliability": 0.3, "total_signals": 5},
        "s4": {"correct_signals": 1, "total_signals": 8},
        "s5": {"reliability": 0.9, "times_used": 20},
        "s6": {"reliability": 0.2},
    }}
    out = ch.unreliable_sources(keyed)
    assert [r["source"] for r in out["flags"]["items"]] == ["s4", "s1", "s2"]
    assert out["fields_seen"] == {"sources": 6, "with_reliability_and_uses": 5}
    listed = [{"id": "x", "reliability": 0.1, "times_used": 9}]
    assert ch.unreliable_sources(listed)["flags"]["items"][0]["source"] == "x"
    assert ch.unreliable_sources(None)["fields_seen"]["sources"] == 0


def test_context_quality_rollup():
    index = {"by_context_quality": {
        "a": {"total": 3, "helpful": 2, "neutral": 0, "misleading": 1, "irrelevant": 0},
        "b": {"total": 1, "helpful": 0, "neutral": 1, "misleading": 0, "irrelevant": 0},
    }}
    out = ch.context_quality(index)
    assert out["total"] == 4 and out["helpful"] == 2 and out["helpful_pct"] == 50.0
    assert out["categories_with_misleading_context"]["items"] == [
        {"category": "a", "misleading": 1, "total": 3}]
    empty = ch.context_quality(None)
    assert empty["helpful_pct"] is None and empty["fields_seen"]["categories"] == 0


def test_temporal_validity():
    arts = [
        ("a", {"temporal_validity": {"last_confirmed": "2026-12-01"}}, None),
        ("b", {"temporal_validity": {"last_confirmed": "2026-12-01", "staleness_days": 30}}, None),
        ("c", {"temporal_validity": {"last_confirmed": "2026-12-15"}}, None),
        ("d", {"topic": "x"}, None),
        ("e", None, "read_error: OSError"),
        ("f", {"temporal_validity": {"last_confirmed": "2026-11-01", "staleness_days": 0}}, None),
    ]
    out = ch.temporal_validity(arts, TODAY)
    assert [r["node"] for r in out["stale"]["items"]] == ["f", "a"]
    assert out["fields_seen"] == {"articles_read": 5, "read_errors": 1,
                                  "with_temporal_validity": 4}


def test_read_front_matter(tmp_path):
    p = tmp_path / "n.md"
    p.write_text("---\ntopic: t\ntemporal_validity:\n  last_confirmed: 2026-12-01\n---\nbody\n")
    fm, err = ch.read_front_matter(p)
    assert err is None and fm["topic"] == "t"
    q = tmp_path / "plain.md"
    q.write_text("no front matter")
    assert ch.read_front_matter(q) == ({}, None)
    bad = tmp_path / "bad.md"
    bad.write_text("---\n: [\n---\n")
    assert ch.read_front_matter(bad) == (None, "fm_parse_error")
    assert ch.read_front_matter(tmp_path / "missing.md")[1].startswith("read_error")


def _world(tmp_path):
    w = tmp_path / "world"
    (w / "knowledge" / "tree" / "a").mkdir(parents=True)
    (w / "knowledge" / "tree" / "a" / "n.md").write_text(
        "---\ntemporal_validity:\n  last_confirmed: 2026-11-01\n---\n")
    tree = {"nodes": {
        "n": {"file": "world/knowledge/tree/a/n.md", "last_updated": "2026-10-01",
              "interference_with": ["m"]},
        "m": {"file": "world/knowledge/tree/a/m.md", "last_updated": "2026-12-17"},
    }}
    (w / "knowledge" / "tree" / "_tree.yaml").write_text(yaml.safe_dump(tree))
    (w / "sources.yaml").write_text(yaml.safe_dump(
        {"sources": {"s": {"reliability": 0.2, "total_signals": 9}}}))
    idx = tmp_path / "experiential-index.yaml"
    idx.write_text(yaml.safe_dump({"by_context_quality": {
        "a": {"total": 1, "helpful": 1, "neutral": 0, "misleading": 0, "irrelevant": 0}}}))
    return w, idx


def _run(cmd):
    if "pipeline-read.sh" in cmd[-3] or any("pipeline-read.sh" in c for c in cmd):
        stage = cmd[-1]
        recs = {"resolved": [{"id": "h1", "outcome": "CONFIRMED",
                              "context_manifest": {"tree_nodes_read": ["n"]}}],
                "archived": [{"id": "h1", "outcome": "CORRECTED",
                              "context_manifest": {"tree_nodes_read": ["n"]}}]}[stage]
        return 0, json.dumps(recs), ""
    return 0, json.dumps([{"id": "sig-1", "outcome_stats": {"confirmed": 0, "total": 5}}]), ""


def test_health_end_to_end(tmp_path):
    w, idx = _world(tmp_path)
    out = ch.health(run=_run, world_dir=w, agent_index=idx, today=TODAY)
    assert out["errors"] == []
    assert out["stale_knowledge"]["stale_and_corrected"]["items"][0]["corrected_hypotheses"] == ["h1"]
    assert out["declining_patterns"]["flags"]["count"] == 1
    assert out["contradictions"]["flags"]["count"] == 1
    assert out["unreliable_sources"]["flags"]["items"][0]["source"] == "s"
    assert out["context_quality"]["helpful_pct"] == 100.0
    tv = out["temporal_validity"]
    assert tv["stale"]["items"][0]["node"] == "n"
    assert tv["fields_seen"]["read_errors"] == 1   # m.md is not on disk


def test_health_reports_unreadable_sources(tmp_path):
    def run(cmd):
        return 2, "", "daemon down"
    out = ch.health(run=run, world_dir=tmp_path / "nowhere", agent_index=tmp_path / "x.yaml",
                    today=TODAY)
    joined = " | ".join(out["errors"])
    for part in ("tree index", "sources.yaml", "pattern signatures", "pipeline resolved",
                 "pipeline archived", "experiential index"):
        assert part in joined
    assert out["stale_knowledge"]["fields_seen"]["nodes"] == 0


def test_main_fails_open(monkeypatch, capsys):
    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(ch, "health", boom)
    assert ch.main([]) == 0
    assert "context-health failed" in json.loads(capsys.readouterr().out)["errors"][0]


def test_wrapper_shape_and_run():
    text = WRAPPER.read_text()
    assert "_paths.sh" in text and 'exec python3 "$CORE_ROOT/scripts/context-health.py"' in text
    assert WRAPPER.stat().st_mode & 0o111
    p = subprocess.run([BASH, WRAPPER.as_posix()], capture_output=True, text=True, cwd=str(ROOT),
                       timeout=120)
    assert p.returncode == 0
    assert "errors" in json.loads(p.stdout.strip().splitlines()[-1])


def test_boot_step5b_reads_the_script():
    text = BOOT.read_text()
    assert "context-health.sh" in text
    assert "Bash: world-cat.sh knowledge/patterns/_index.yaml" not in text
