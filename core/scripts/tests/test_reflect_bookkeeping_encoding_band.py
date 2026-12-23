"""Pins for reflect-bookkeeping.py encoding-score's band and dual-classification.

reflect-on-outcome Steps 2.7 and 7.6c now take their arithmetic and route from these
two subcommands instead of restating it in prose. encoding-score names the route
("encode" -> encoding_queue, "review" -> sensory_buffer, "skip" -> logged routine)
from the config's two thresholds; the precision bonus lands after the domain
multiplier and before the threshold check, so it can lift a finding into "encode".
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS_DIR / "reflect-bookkeeping.py"
SKILL = SCRIPTS_DIR.parent.parent / ".claude" / "skills" / "reflect-on-outcome" / "SKILL.md"

GATE = {"encoding_gate": {"encode_threshold": 0.40, "skip_threshold": 0.15,
                          "category_class_multiplier": {"framework-meta": 0.60}}}


def _import():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("reflect_bookkeeping_band", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["reflect_bookkeeping_band"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def rb(monkeypatch):
    mod = _import()
    monkeypatch.setattr(mod, "_load_memory_pipeline", lambda: (GATE, {}))
    return mod


def _score(rb, capsys, *, novelty=0.0, impact=0.0, surprise=0.0, relevance=0.0,
           repetition=0, precision=0, domain=""):
    ns = argparse.Namespace(novelty=novelty, outcome_impact=impact, surprise=surprise,
                            goal_relevance=relevance, repetition_count=repetition,
                            precision_items=precision, domain_class=domain)
    with pytest.raises(SystemExit) as exc:
        rb.cmd_encoding_score(ns)
    assert exc.value.code == 0
    return json.loads(capsys.readouterr().out)


def test_high_score_encodes(rb, capsys):
    out = _score(rb, capsys, novelty=1.0, impact=1.0, surprise=10, relevance=1.0)
    assert out["band"] == "encode" and out["encode_decision"] is True
    assert "ENCODE" in out["summary"]


def test_low_score_skips(rb, capsys):
    out = _score(rb, capsys, novelty=0.1, impact=0.1, relevance=0.5)  # 0.03+0.025+0.075
    assert out["final_score"] < 0.15
    assert out["band"] == "skip" and out["encode_decision"] is False


def test_middle_score_goes_to_review(rb, capsys):
    out = _score(rb, capsys, novelty=0.5, impact=0.5, relevance=0.5)  # 0.15+0.125+0.075
    assert 0.15 <= out["final_score"] < 0.40
    assert out["band"] == "review"


def test_precision_bonus_can_lift_into_encode(rb, capsys):
    base = dict(novelty=0.6, impact=0.5, relevance=0.5)  # 0.18+0.125+0.075 = 0.38
    assert _score(rb, capsys, **base)["band"] == "review"
    out = _score(rb, capsys, precision=3, **base)
    assert out["precision_bonus"] == 0.10 and out["band"] == "encode"


def test_multiplier_applies_before_bonus(rb, capsys):
    out = _score(rb, capsys, novelty=1.0, impact=1.0, surprise=10, relevance=1.0,
                 repetition=10, precision=1, domain="framework-meta")
    assert out["base_score"] == 1.0
    assert out["final_score"] == pytest.approx(1.0 * 0.60 + 0.05)


@pytest.mark.parametrize(
    "outcome,conf,cls,quality",
    [
        ("CONFIRMED", 0.80, "earned_confirmed", 0.80),
        ("CONFIRMED", 0.60, "earned_confirmed", 0.60),
        ("confirmed", 0.40, "lucky_confirmed", 0.40),
        ("CORRECTED", 0.90, "unlucky_corrected", 0.10),
        ("CORRECTED", 0.30, "deserved_corrected", 0.70),
    ],
)
def test_dual_classification(rb, capsys, outcome, conf, cls, quality):
    with pytest.raises(SystemExit) as exc:
        rb.cmd_dual_classification(argparse.Namespace(outcome=outcome, confidence=conf))
    assert exc.value.code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dual_classification"] == cls
    assert out["process_quality"] == pytest.approx(quality)


def test_skill_routes_both_steps_through_the_script():
    # Step 2.7 and Step 7.6c live in the two hypothesis mode files the skill routes to.
    modes = SCRIPTS_DIR.parent / "config" / "reflect-modes"
    skill = SKILL.read_text(encoding="utf-8")
    assert "core/config/reflect-modes/outcome-hypothesis-1.md" in skill
    assert "core/config/reflect-modes/outcome-hypothesis-2.md" in skill
    one = (modes / "outcome-hypothesis-1.md").read_text(encoding="utf-8")
    two = (modes / "outcome-hypothesis-2.md").read_text(encoding="utf-8")
    step27 = one[one.index("## Step 2.7:"):one.index("## Step 2.8:")]
    step76c = two[two.index("## Step 7.6c:"):two.index("## Step 7.7:")]
    assert "reflect-bookkeeping.sh encoding-score" in step27
    assert 'result.band == "encode"' in step27
    assert "* 0.30" not in step27  # the weights live in the script only
    assert "reflect-bookkeeping.sh dual-classification" in step76c
    assert "confidence >= 0.60" not in step76c
