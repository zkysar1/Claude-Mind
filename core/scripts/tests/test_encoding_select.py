"""encoding-select.py: consolidation's budget, overflow queue and top-K.

Drives the production module against a fake working-memory read and a tmp
overflow-queue.yaml, so no store or daemon is touched.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = SCRIPTS.parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("encoding_select", SCRIPTS / "encoding-select.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def es(tmp_path, monkeypatch):
    mod = _load()
    state = {"wm": {"encoding_queue": [], "slots": {}}, "rc": 0}

    def fake_run(name, *argv, stdin=None):
        assert name == "wm-read.sh" and argv == ("--json",)
        return state["rc"], json.dumps(state["wm"]), "boom" if state["rc"] else ""

    monkeypatch.setattr(mod, "_run", fake_run)
    qpath = tmp_path / "session" / "overflow-queue.yaml"
    monkeypatch.setattr(mod, "_overflow_path", lambda: qpath)
    mod._state, mod._qpath = state, qpath
    return mod


def _q(obs, score, prio="routine_observations", surprise=0.1):
    return {"observation": obs, "encoding_score": score, "replay_priority": prio,
            "scores": {"surprise": surprise}, "source_goal": "g-1-1"}


def _run(es, capsys, *argv):
    rc = es.main(["select", *argv])
    return rc, json.loads(capsys.readouterr().out)


def test_budget_formula_reads_config(es):
    cfg = es.load_config()
    assert (cfg["base"], cfg["violation_weight"], cfg["domain_weight"], cfg["min"], cfg["max"]) == (10, 2, 3, 5, 15)
    assert es.compute_budget(cfg, 0, 0, 0) == 10
    assert es.compute_budget(cfg, 1, 1, 1) == 16 - 1  # 10+2+3+1 = 16, capped at 15
    assert es.compute_budget(cfg, 0, 0, 0) >= cfg["min"]


def test_budget_inputs_default_from_wm(es, capsys):
    es._state["wm"] = {"encoding_queue": [_q("a", 0.5, surprise=0.8), _q("b", 0.5, surprise=0.7)],
                       "slots": {"recent_violations": [{"x": 1}]}}
    rc, out = _run(es, capsys)
    assert rc == 0
    assert out["budget_inputs"]["violations"] == 1
    assert out["budget_inputs"]["surprise_gt7"] == 1  # 0.7 is not over 0.7
    assert out["budget"] == 10 + 2 + 1


def test_explicit_inputs_override(es, capsys):
    rc, out = _run(es, capsys, "--violations", "0", "--new-domains", "2", "--surprise-gt7", "0")
    assert out["budget"] == 15 and out["budget_inputs"]["new_domains"] == 2


def test_rank_by_priority_then_score(es, capsys):
    es._state["wm"]["encoding_queue"] = [
        _q("routine-high", 0.9), _q("violation-low", 0.41, "violations"),
        _q("surprise", 0.6, "high_surprise"), _q("unknown", 0.95, "something-else")]
    rc, out = _run(es, capsys)
    assert [s["observation"] for s in out["selected"]] == ["violation-low", "surprise", "routine-high", "unknown"]


def test_top_k_and_new_deferrals_go_to_overflow(es, capsys):
    es._state["wm"]["encoding_queue"] = [_q(f"o{i}", 0.30 + i * 0.01) for i in range(13)]
    rc, out = _run(es, capsys, "--violations", "0", "--surprise-gt7", "0", "--write-overflow")
    assert out["budget"] == 10 and len(out["selected"]) == 10 and len(out["deferred"]) == 3
    stored = yaml.safe_load(es._qpath.read_text())
    assert [s["observation"] for s in stored] == ["o2", "o1", "o0"]
    assert all(s["deferred_count"] == 1 and s["origin"] == "consolidation_deferred" for s in stored)
    assert out["overflow_written"] is True


def test_deferred_below_keep_floor_is_not_kept(es, capsys):
    es._state["wm"]["encoding_queue"] = [_q(f"o{i}", 0.9) for i in range(10)] + [_q("weak", 0.2)]
    rc, out = _run(es, capsys, "--violations", "0", "--surprise-gt7", "0", "--write-overflow")
    assert yaml.safe_load(es._qpath.read_text()) == []


def test_overflow_reencounter_boosts_and_merges(es, capsys):
    es._qpath.parent.mkdir(parents=True)
    es._qpath.write_text(yaml.safe_dump([{"observation": "Same  Thing", "current_score": 0.5,
                                          "deferred_count": 2, "first_seen": "2026-12-01T00:00:00"}]))
    es._state["wm"]["encoding_queue"] = [_q("same thing", 0.3)]
    rc, out = _run(es, capsys)
    assert len(out["selected"]) == 1
    sel = out["selected"][0]
    assert sel["_source"] == "queue" and sel["_merged_overflow"] is True
    assert sel["_score"] == pytest.approx(0.65)


def test_overflow_decay_drop_and_floor(es, capsys):
    es._qpath.parent.mkdir(parents=True)
    es._qpath.write_text(yaml.safe_dump([
        {"observation": "old", "current_score": 0.5, "deferred_count": 3},      # 0.40: competes
        {"observation": "older", "current_score": 0.3, "deferred_count": 4},    # 0.24: dropped
        {"observation": "fresh-low", "current_score": 0.3, "deferred_count": 1},  # carried, below encode floor
    ]))
    rc, out = _run(es, capsys, "--write-overflow")
    assert [s["observation"] for s in out["selected"]] == ["old"]
    assert [d["observation"] for d in out["dropped"]] == ["older"]
    stored = yaml.safe_load(es._qpath.read_text())
    assert [(s["observation"], s["deferred_count"]) for s in stored] == [("fresh-low", 2)]


def test_cap_twenty(es, capsys):
    es._state["wm"]["encoding_queue"] = [_q(f"o{i:02d}", 0.3 + i * 0.001) for i in range(40)]
    rc, out = _run(es, capsys, "--violations", "0", "--surprise-gt7", "0", "--write-overflow")
    stored = yaml.safe_load(es._qpath.read_text())
    assert len(stored) == 20 and len(out["dropped"]) == 10
    assert stored[0]["observation"] == "o29"


def test_missing_overflow_file_is_empty(es, capsys):
    rc, out = _run(es, capsys)
    assert rc == 0 and out["budget_inputs"]["overflow"] == 0 and out["failures"] == []


def test_unreadable_overflow_fails_and_does_not_write(es, capsys):
    es._qpath.parent.mkdir(parents=True)
    es._qpath.write_text("just a string\n")
    rc, out = _run(es, capsys, "--write-overflow")
    assert rc == 1 and out["overflow_written"] is False
    assert es._qpath.read_text() == "just a string\n"


def test_wm_failure_reported(es, capsys):
    es._state["rc"] = 3
    rc, out = _run(es, capsys, "--write-overflow")
    assert rc == 1 and any("wm-read.sh" in f for f in out["failures"])
    assert not es._qpath.exists()


def test_mapping_overflow_shape_is_read(es, capsys):
    es._qpath.parent.mkdir(parents=True)
    es._qpath.write_text(yaml.safe_dump({"items": [{"observation": "m", "current_score": 0.6}]}))
    rc, out = _run(es, capsys)
    assert [s["observation"] for s in out["selected"]] == ["m"]


def test_wrapper_and_skill_wiring():
    sh = (SCRIPTS / "encoding-select.sh").read_text()
    assert 'exec python3 "$CORE_ROOT/scripts/encoding-select.py" "$@"' in sh
    skill = (ROOT / ".claude" / "skills" / "aspirations-consolidate" / "SKILL.md").read_text()
    assert "encoding-select.sh select" in skill
    assert "core/scripts/encoding-select.sh" in skill
