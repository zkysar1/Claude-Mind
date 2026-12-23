"""Tests for tree-lint.py (/reflect --full-cycle Step 7 tree health lint)."""

import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]
_spec = importlib.util.spec_from_file_location("tree_lint", SCRIPTS / "tree-lint.py")
tl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tl)

TODAY = date(2026, 12, 22)


def _node(rc=None, updated="2026-11-01", children=(), depth=1):
    n = {"depth": depth, "children": list(children), "last_updated": updated}
    if rc is not None:
        n["retrieval_count"] = rc
    return n


def _tree(tmp_path, nodes, entity_index=None):
    data = {"nodes": nodes}
    if entity_index is not None:
        data["entity_index"] = entity_index
    p = tmp_path / "_tree.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def _pipeline(tmp_path, cap=15):
    p = tmp_path / "memory-pipeline.yaml"
    p.write_text(yaml.safe_dump({"working_memory_pruning": {"array_limits": {"knowledge_debt": cap}}}),
                 encoding="utf-8")
    return p


class FakeWM:
    """Answers wm-read / wm-append / tree-update; records every call."""

    def __init__(self, slot=(), fail=None):
        self.slot = list(slot)
        self.fail = fail or {}
        self.calls = []

    def __call__(self, cmd, stdin=None):
        self.calls.append((cmd, stdin))
        joined = " ".join(str(c) for c in cmd)
        for key, result in self.fail.items():
            if key in joined:
                if isinstance(result, Exception):
                    raise result
                return result
        if "wm-read.sh" in joined:
            return 0, json.dumps(self.slot) + "\n", ""
        if "wm-append.sh" in joined or "tree-update.sh" in joined:
            return 0, "", ""
        raise AssertionError("unexpected call " + joined)

    def by(self, script):
        return [(c, s) for c, s in self.calls if script in " ".join(str(x) for x in c)]


def _many(n_stale=8):
    nodes = {"root": _node(rc=3, children=["s%d" % i for i in range(n_stale)] + ["fresh", "cold", "bare"], depth=0)}
    for i in range(n_stale):
        nodes["s%d" % i] = _node(rc=100 + i, updated="2026-11-01" if i % 2 else date(2026, 11, 1))  # 51 days
    nodes["fresh"] = _node(rc=500, updated="2026-12-20")             # rc high, 2 days old
    nodes["cold"] = _node(rc=4, updated="2026-01-01")                # old but rc low
    nodes["bare"] = _node(updated="2026-01-01")                       # no retrieval_count
    return nodes


def _lint(tmp_path, nodes, apply=False, run=None, k_max=40, cap=15, ei=None):
    return tl.run_lint(apply=apply, run=run or FakeWM(), tree_path=_tree(tmp_path, nodes, ei),
                       k_max_reader=(k_max if callable(k_max) else (lambda: k_max)),
                       pipeline_path=_pipeline(tmp_path, cap), today=TODAY)


def test_counts_iterate_the_nodes_dict_and_list_top_five_by_rc(tmp_path):
    out, rc = _lint(tmp_path, _many())
    assert rc == 0 and out["errors"] == []
    assert out["nodes"] == 12 and out["interior"] == 1 and out["leaves"] == 11
    assert out["by_depth"] == {"0": 1, "1": 11}
    assert out["rc_present"] == 11          # the probe  asks for
    assert out["hi"] == 9 and out["stale"] == 8
    assert [r["key"] for r in out["top"]] == ["s7", "s6", "s5", "s4", "s3"]
    assert out["top"][0] == {"key": "s7", "retrieval_count": 107, "days_since_update": 51}


def test_without_apply_it_only_reads(tmp_path):
    run = FakeWM()
    out, rc = _lint(tmp_path, _many(), run=run, k_max=1)
    assert rc == 0 and out["applied"] is False and out["wide"] == [{"key": "root", "children": 11}]
    assert run.calls == [] and "flagged" not in out and "set" not in out


def test_apply_appends_the_step_row_into_free_slots_only(tmp_path):
    run = FakeWM(slot=[{"node_key": "other.%d" % i} for i in range(13)])   # 13 of 15
    out, _ = _lint(tmp_path, _many(), apply=True, run=run)
    assert out["free"] == 2 and out["flagged"] == ["s7", "s6"]
    assert out["skipped_full"] == ["s5", "s4", "s3"] and out["refreshed"] == []
    rows = [json.loads(s) for c, s in run.by("wm-append.sh")]
    assert rows[0] == {"node_key": "s7", "reason": "stale-high-retrieval", "retrieval_count": 107,
                       "days_since_update": 51, "total_stale_at_scan": 8, "priority": "MEDIUM"}
    (cmd, _), _ = run.by("wm-append.sh")
    assert [str(c) for c in cmd[-2:]] == ["core/scripts/wm-append.sh", "knowledge_debt"]
    (rcmd, _), = run.by("wm-read.sh")
    assert [str(c) for c in rcmd[-3:]] == ["core/scripts/wm-read.sh", "knowledge_debt", "--json"]


def test_a_node_already_in_the_slot_is_upserted_without_using_a_free_slot(tmp_path):
    run = FakeWM(slot=[{"node_key": "s7", "reason": "stale-high-retrieval"}]
                 + [{"node_key": "o%d" % i} for i in range(13)])   # 14 of 15
    out, _ = _lint(tmp_path, _many(), apply=True, run=run)
    assert out["free"] == 1 and out["refreshed"] == ["s7"] and out["flagged"] == ["s6"]
    assert out["skipped_full"] == ["s5", "s4", "s3"]
    assert [json.loads(s)["node_key"] for c, s in run.by("wm-append.sh")] == ["s7", "s6"]


def test_another_writers_debt_on_a_top_node_is_left_as_it_is(tmp_path):
    # An append replaces the node's row, whatever it says and however urgent it is.
    run = FakeWM(slot=[{"node_key": "s7", "reason": "contradiction: section 2 says 30 s, measured 120 s",
                        "priority": "HIGH"}, {"node_key": "s6"}])
    out, _ = _lint(tmp_path, _many(), apply=True, run=run)
    assert out["already_owed"] == ["s7", "s6"] and out["refreshed"] == []
    assert out["flagged"] == ["s5", "s4", "s3"] and out["errors"] == []
    assert [json.loads(s)["node_key"] for c, s in run.by("wm-append.sh")] == ["s5", "s4", "s3"]


def test_stale_means_more_than_ten_retrievals_and_more_than_fourteen_days(tmp_path):
    nodes = {"rc10": _node(rc=10, updated="2026-01-01"), "rc11": _node(rc=11, updated="2026-01-01"),
             "d14": _node(rc=50, updated=str(TODAY - timedelta(days=14))),
             "d15": _node(rc=50, updated=str(TODAY - timedelta(days=15)))}
    out, _ = _lint(tmp_path, nodes)
    assert out["hi"] == 3 and [r["key"] for r in out["top"]] == ["d15", "rc11"]


def test_a_full_slot_appends_nothing(tmp_path):
    run = FakeWM(slot=[{"node_key": "s7"}] + [{"node_key": "o%d" % i} for i in range(14)])
    out, _ = _lint(tmp_path, _many(), apply=True, run=run)
    assert out["free"] == 0 and run.by("wm-append.sh") == []
    assert out["flagged"] == out["refreshed"] == []


def test_missing_slot_key_reads_as_an_empty_slot(tmp_path):
    run = FakeWM()
    run.slot = None
    out, _ = _lint(tmp_path, _many(), apply=True, run=run)
    assert out["slot_len"] == 0 and out["free"] == 15 and len(out["flagged"]) == 5


def test_unreadable_slot_or_cap_appends_nothing(tmp_path):
    for run, cap in ((FakeWM(fail={"wm-read.sh": (1, "", "no daemon")}), 15),
                     (FakeWM(fail={"wm-read.sh": (0, "{}", "")}), 15),
                     (FakeWM(), "fifteen")):
        out, rc = _lint(tmp_path, _many(), apply=True, run=run, cap=cap)
        assert rc == 0 and out["free"] is None and out["errors"]
        assert run.by("wm-append.sh") == []


def test_a_failed_append_is_listed_never_counted(tmp_path):
    run = FakeWM(fail={"wm-append.sh": (1, "", "refused")})
    out, _ = _lint(tmp_path, _many(), apply=True, run=run)
    assert out["flagged"] == [] and len(out["append_failed"]) == 5
    assert "refused" in out["append_failed"][0]["error"]
    # The skill reads errors[]: a run whose every write was refused must not read as clean.
    assert len(out["errors"]) == 5 and out["errors"][0].startswith("s7: wm-append.sh ")
    out, _ = _lint(tmp_path, _many(), apply=True, run=FakeWM(fail={"tree-update.sh": (1, "", "no")}), k_max=5)
    assert out["set"] == [] and out["errors"] == ["root: tree-update.sh rc=1: no"]


def test_wide_nodes_are_set_only_with_apply(tmp_path):
    run = FakeWM()
    out, _ = _lint(tmp_path, _many(), apply=True, run=run, k_max=5)      # 11 > 10
    assert out["k_max"] == 5 and out["set"] == ["root"]
    (cmd, _), = run.by("tree-update.sh")
    assert [str(c) for c in cmd[-5:]] == [
        "core/scripts/tree-update.sh", "--set", "root", "growth_state", "ready_to_decompose"]
    out, _ = _lint(tmp_path, _many(), apply=True, run=FakeWM(), k_max=6)  # 11 <= 12
    assert out["wide"] == [] and out["set"] == []


def test_unreadable_k_max_sets_nothing(tmp_path):
    def boom():
        raise KeyError("K_max")
    run = FakeWM()
    out, rc = _lint(tmp_path, _many(), apply=True, run=run, k_max=boom)
    assert rc == 0 and out["k_max"] is None and out["wide"] is None
    assert any("K_max" in e for e in out["errors"]) and run.by("tree-update.sh") == []


def test_unreadable_tree_exits_2_with_no_counts(tmp_path):
    bad = tmp_path / "list.yaml"
    bad.write_text(yaml.safe_dump({"nodes": [{"retrieval_count": 50}]}), encoding="utf-8")
    for path in (tmp_path / "missing.yaml", bad):
        out, rc = tl.run_lint(apply=True, run=FakeWM(), tree_path=path, k_max_reader=lambda: 40,
                              today=TODAY)
        assert rc == 2 and list(out) == ["error"]


def test_undated_hi_node_is_not_stale_and_is_counted(tmp_path):
    nodes = {"a": _node(rc=50, updated=None), "b": _node(rc=50, updated="PENDING")}
    out, _ = _lint(tmp_path, nodes)
    assert out["hi"] == 2 and out["hi_undated"] == 2 and out["stale"] == 0


def test_entity_index_candidates(tmp_path):
    out, _ = _lint(tmp_path, _many())
    assert out["entity_index"] == 0 and out["xref_candidates"] == []
    out, _ = _lint(tmp_path, _many(), ei={"x": ["s1", "s2"], "y": ["s3"], "z": ["s4", "s4"]})
    assert out["entity_index"] == 3 and out["xref_candidate_count"] == 1
    assert out["xref_candidates"] == [{"entity": "x", "nodes": ["s1", "s2"]}]


def test_main_refuses_negative_top(capsys):
    assert tl.main(["--top", "-1"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)


def test_real_pipeline_cap_is_read_from_the_nested_key():
    cap, err = tl.read_cap(tl.PIPELINE_CONFIG)
    cfg = yaml.safe_load((ROOT / "core/config/memory-pipeline.yaml").read_text(encoding="utf-8"))
    assert err is None and cap == cfg["working_memory_pruning"]["array_limits"]["knowledge_debt"]


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "tree-lint.sh"
    text = sh.read_text(encoding="utf-8")
    assert sh.stat().st_mode & 0o111
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/tree-lint.py" "$@"'):
        assert line in text


def test_full_cycle_step_7_makes_the_call():
    text = (ROOT / "core/config/reflect-modes/full-cycle.md").read_text(encoding="utf-8")
    step = text[text.index("7. **Tree Health Lint"):]
    assert "Bash: tree-lint.sh --apply" in step
    assert "world-cat.sh knowledge/tree/_tree.yaml" not in step
    assert "wm-append.sh knowledge_debt" not in step
