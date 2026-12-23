"""The fresh-eyes-close skill names the switch that arms the refusal it describes.

The skill opens by saying close-review-gate.py refuses a tier-2 close without an
APPROVE verdict. That refusal is the gate's check A, and check A runs only while
close_review_gate.enabled in core/config/aspirations.yaml is true or a run exports
CLOSE_REVIEW_GATE_ENABLED=1. While the opening left that out, a closer read it as
the gate's current behaviour and said a close would wait for a review; g-306-790,
tier 2 with no verdict, closed directly on 2026-12-19 because the flag was off.

The names are read OUT OF the skill's opening paragraph and driven through the
gate's own _flags(), so the test fails when the opening stops naming the switch,
and when it names a key or a variable check A does not read.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "fresh-eyes-close" / "SKILL.md"
GATE = REPO / "core" / "scripts" / "close-review-gate.py"


def _opening() -> str:
    """The prose between the skill's title and its first section: where the refusal is stated."""
    text = SKILL.read_text(encoding="utf-8")
    m = re.search(r"^# /fresh-eyes-close[^\n]*\n(.*?)^## ", text, re.S | re.M)
    assert m, f"no opening paragraph between the title and the first section of {SKILL.name}"
    return m.group(1)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _config(root, text):
    cfg = root / "core" / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "aspirations.yaml").write_text(text, encoding="utf-8")


def test_the_opening_names_the_switch_check_a_reads(monkeypatch, tmp_path):
    opening = _opening()
    key = re.search(r"`([a-z_]+)\.([a-z_]+)` in\s+`core/config/aspirations\.yaml`", opening)
    env = re.search(r"`([A-Z_]+)=1`", opening)
    assert key, "the opening states the refusal but names no `<section>.<key>` in `core/config/aspirations.yaml`"
    assert env, "the opening states the refusal but names no `<VARIABLE>=1` override"
    section, flag, var = key.group(1), key.group(2), env.group(1)

    gate = _load("fec_switch_under_test", GATE)
    monkeypatch.delenv(var, raising=False)  # an ambient value must not decide a reading
    monkeypatch.setattr(gate, "PROJECT_ROOT", str(tmp_path))
    _config(tmp_path, f"{section}:\n  {flag}: false\n")
    assert gate._flags()["enabled"] is False
    _config(tmp_path, f"{section}:\n  {flag}: true\n")
    assert gate._flags()["enabled"] is True, f"{section}.{flag}: true does not arm check A"
    _config(tmp_path, f"{section}:\n  {flag}: false\n")
    monkeypatch.setenv(var, "1")
    assert gate._flags()["enabled"] is True, f"{var}=1 does not arm check A"
