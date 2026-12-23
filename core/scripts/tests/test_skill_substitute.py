"""skill-substitute: /decompose's similar-skill quality swap, decided by a script.
The two store reads are fakes."""

import importlib.util
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location(
    "skill_substitute", ROOT / "core/scripts/skill-substitute.py")
ss = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ss)


def _rel(a, b, t="similar_to"):
    return {"source": a, "target": b, "type": t}


def _q(skill, overall, n=3):
    return {"skill": skill, "overall": overall, "total_evaluations": n}


def test_name_normalizes_slash_and_args():
    assert ss.skill_name("/research-topic some topic") == "research-topic"
    assert ss.skill_name("  tree ") == "tree"
    assert ss.skill_name(None) == ""


def test_similar_from_either_side_and_only_similar_to():
    rels = [_rel("a", "b"), _rel("c", "a"), _rel("a", "d", "compose_with"), _rel("a", "a"), "junk"]
    assert ss.similar_skills("a", rels) == ["b", "c"]


def test_substitutes_the_best_candidate_past_the_margin():
    out = ss.decide("/a x", [_rel("a", "b"), _rel("a", "c"), _rel("a", "e")],
                    [_q("a", 0.5), _q("b", 0.7), _q("c", 0.8), _q("e", 0.6)])
    assert out["substitute"] == "c" and out["delta"] == 0.3 and out["skill_overall"] == 0.5


def test_margin_is_strict():
    out = ss.decide("a", [_rel("a", "b")], [_q("a", 0.5), _q("b", 0.65)])
    assert out["substitute"] is None and "more than 0.15" in out["reason"]


def test_unevaluated_pick_is_never_replaced():
    out = ss.decide("a", [_rel("a", "b")], [_q("a", 0.0, 0), _q("b", 0.9)])
    assert out["substitute"] is None and "no evaluations" in out["reason"]
    out = ss.decide("a", [_rel("a", "b")], [_q("b", 0.9)])   # no summary row at all
    assert out["substitute"] is None and out["skill_overall"] is None


def test_unevaluated_candidate_is_never_chosen():
    out = ss.decide("a", [_rel("a", "b"), _rel("a", "c")],
                    [_q("a", 0.2), _q("b", 0.95, 0), _q("c", 0.3)])
    assert out["substitute"] is None
    assert {c["skill"]: c["overall"] for c in out["candidates"]} == {"b": None, "c": 0.3}


def test_no_relation_and_tie_break():
    assert ss.decide("a", [], [_q("a", 0.5)])["reason"] == "no similar_to relation"
    out = ss.decide("a", [_rel("a", "z"), _rel("a", "m")], [_q("a", 0.1), _q("z", 0.6), _q("m", 0.6)])
    assert out["substitute"] == "m"


def test_main_reads_both_stores(monkeypatch, capsys):
    calls = []

    def fake(script, *args):
        calls.append((script,) + args)
        return [_rel("a", "b")] if script == "skill-relations.sh" else [_q("a", 0.1), _q("b", 0.9)]
    monkeypatch.setattr(ss, "_read_json", fake)
    assert ss.main(["--skill", "/a arg"]) == 0
    assert json.loads(capsys.readouterr().out)["substitute"] == "b"
    assert calls == [("skill-relations.sh", "read", "--similar", "a"),
                     ("skill-evaluate.sh", "read", "--all", "--summary")]


def test_main_reports_a_failed_read(monkeypatch, capsys):
    def boom(script, *args):
        raise ss.ReadError("skill-evaluate.sh read --all --summary exit 1")
    monkeypatch.setattr(ss, "_read_json", boom)
    assert ss.main(["--skill", "a"]) == 2
    assert "exit 1" in json.loads(capsys.readouterr().out)["reason"]


def test_read_json_wraps_subprocess(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "[1]", ""))
    assert ss._read_json("skill-relations.sh", "read") == [1]
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "nope", ""))
    try:
        ss._read_json("skill-relations.sh", "read")
        raise AssertionError("expected ReadError")
    except ss.ReadError:
        pass


def test_decompose_calls_the_script():
    body = (ROOT / ".claude/skills/decompose/SKILL.md").read_text(encoding="utf-8")
    assert "skill-substitute.sh --skill {sg.skill}" in body
    assert "similar_skill.quality.overall > sg_skill.quality.overall + 0.15" not in body
