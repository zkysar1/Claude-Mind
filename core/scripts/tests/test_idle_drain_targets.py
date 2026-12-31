"""Tests for core/scripts/idle-drain-targets.py (aspirations-all-blocked B6.7 / B6.8 pickers)."""

import importlib.util
import json
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


idt = _load("idle_drain_targets", "idle-drain-targets.py")


class _FakeRt:
    def __init__(self, routes):
        self.routes = routes

    def rt_call(self, method, path, query=None, body=None, headers=None):
        for needle, resp in self.routes.items():
            if needle in path:
                return resp() if callable(resp) else resp
        return ""


def _boom():
    raise RuntimeError("daemon down")


def _gate(monkeypatch, routes, decompose="[]", agent="me", origin=frozenset()):
    qg = _load("quiescence_gate_t", "quiescence-gate.py")
    qg._rt = _FakeRt(routes)
    qg._read_decompose_candidates_raw = decompose if callable(decompose) else (lambda: decompose)
    qg._finding_ids_linked_by_goal_origin = lambda: set(origin)
    monkeypatch.setenv("MIND_AGENT", agent)
    monkeypatch.setattr(idt, "_load_gate", lambda: qg)
    return qg


def _run(capsys, *args):
    assert idt.main(list(args)) == 0
    return json.loads(capsys.readouterr().out)


def hyp(i, outcome="CONFIRMED", at="2026-12-01T00:00:00", **kw):
    r = {"id": i, "title": "claim " + i, "outcome": outcome, "resolved_at": at,
         "category": "real-cat"}
    r.update(kw)
    return r


def post(i, tags, author="other", at="2026-12-10T00:00:00", **kw):
    p = {"id": i, "title": "t" + i, "tags": tags, "author": author, "created_at": at}
    p.update(kw)
    return p


def test_hypothesis_skips_unreflectable_and_takes_freshest(monkeypatch, capsys):
    recs = [hyp("h1", at="2026-12-01T00:00:00"), hyp("h2", at="2026-12-05T00:00:00"),
            hyp("h3", outcome="UNRESOLVABLE", at="2026-12-09T00:00:00")]
    _gate(monkeypatch, {"/v1/pipeline/read": json.dumps(recs)})
    out = _run(capsys)
    assert out["hypothesis"]["id"] == "h2"
    assert out["counts"]["hypothesis"] == 2


def test_hypothesis_fixture_suspect_is_skipped(monkeypatch, capsys):
    recs = [hyp("h1", at="2026-12-01T00:00:00"), hyp("h2", at="2026-12-05T00:00:00", category="test")]
    _gate(monkeypatch, {"/v1/pipeline/read": json.dumps(recs)})
    out = _run(capsys)
    assert out["hypothesis"]["id"] == "h1"
    assert out["hypothesis_skipped_fixture"] == 1


def test_decompose_takes_largest_subtree_and_names_key(monkeypatch, capsys):
    cands = [{"key": "a", "file": "a.md", "subtree_leaves": 70, "leaf_cap": 64},
             {"key": "b", "file": "b.md", "subtree_leaves": 90, "leaf_cap": 64}]
    _gate(monkeypatch, {}, decompose=json.dumps(cands))
    out = _run(capsys)
    assert out["decompose"] == {"key": "b", "file": "b.md", "subtree_leaves": 90, "leaf_cap": 64}
    assert out["counts"]["decompose"] == 2


def test_finding_gate_filter(monkeypatch, capsys):
    posts = [post("f1", ["actionable"], at="2026-12-10T00:00:00"),
             post("f2", ["actionable", "g-115-1766"], at="2026-12-12T00:00:00"),
             post("f3", ["actionable"], author="me", at="2026-12-13T00:00:00"),
             post("f4", ["actionable"], at="2026-12-14T00:00:00"),
             post("f5", ["insight_trigger", "requires_action_by:me"], at="2026-12-15T00:00:00"),
             post("f6", ["actionable"], at="2026-12-16T00:00:00"),
             post("r6", [], author="me", at="2026-12-16T01:00:00", reply_to="f6")]
    _gate(monkeypatch, {"/v1/board/read": json.dumps(posts)}, origin={"f4"})
    out = _run(capsys)
    assert out["finding"]["id"] == "f1"
    assert out["counts"]["finding"] == 1


def test_finding_either_vocabulary_and_replied(monkeypatch, capsys):
    posts = [post("f1", ["actionable"], at="2026-12-10T00:00:00"),
             post("f5", ["insight_trigger", "requires_action_by:me"], at="2026-12-15T00:00:00"),
             post("f6", ["insight_trigger", "requires_action_by:me"], at="2026-12-16T00:00:00"),
             post("r1", [], author="me", at="2026-12-16T01:00:00", reply_to="f6"),
             post("f7", ["insight_trigger", "requires_action_by:you"], at="2026-12-17T00:00:00")]
    _gate(monkeypatch, {"/v1/board/read": json.dumps(posts)})
    out = _run(capsys, "--findings", "either")
    assert out["finding"]["id"] == "f5"
    assert out["counts"]["finding"] == 2


def test_jsonl_board_body_is_accepted(monkeypatch, capsys):
    body = "\n".join(json.dumps(p) for p in [post("f1", ["actionable"]), post("f2", ["actionable"], at="2026-12-11T00:00:00")])
    _gate(monkeypatch, {"/v1/board/read": body})
    assert _run(capsys)["finding"]["id"] == "f2"


def test_empty_stores_give_nulls(monkeypatch, capsys):
    _gate(monkeypatch, {})
    out = _run(capsys)
    assert out["decompose"] is None and out["hypothesis"] is None and out["finding"] is None
    assert out["read_failed"] == []


def test_failed_reads_are_null_and_named(monkeypatch, capsys):
    _gate(monkeypatch, {"/v1/pipeline/read": _boom, "/v1/board/read": _boom}, decompose=_boom)
    out = _run(capsys)
    assert out["read_failed"] == ["decompose", "hypothesis", "finding"]
    assert out["decompose"] is None and out["hypothesis"] is None and out["finding"] is None


def test_gate_counts_still_match_the_lists(monkeypatch):
    posts = [post("f1", ["actionable"]), post("f2", ["actionable", "goal_id:g-1-1"])]
    recs = [hyp("h1"), hyp("h2", outcome="EXPIRED")]
    qg = _gate(monkeypatch, {"/v1/board/read": json.dumps(posts),
                             "/v1/pipeline/read": json.dumps(recs)})
    assert qg._count_actionable_findings_without_goal() == 1
    assert qg._count_unreflected_hypotheses() == 1


def test_wrapper_is_executable_and_execs_the_script():
    sh = CORE_SCRIPTS / "idle-drain-targets.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/idle-drain-targets.py" "$@"' in sh.read_text()
