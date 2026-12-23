"""Pins for reflect-bookkeeping.py convention-routing's cost gate step limit.

aspirations.yaml keeps the limit as one flat dotted key under `modifiable:`
(`convention_learning.max_steps_per_convention: {min, max, default}`). The gate
used to look it up as nested keys, never found it, and always used the literal 8.
It now reads `modifiable.convention_learning.max_steps_per_convention.default`
through config-get. Every test points the config at a temporary directory and the
world at a temporary conventions file; the gate log is stubbed, so nothing live is
read or written.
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

# universal ("always"), procedural ("run"), maps to pre ("before starting").
LESSON = "always run the linter before starting a goal"


def _import():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("reflect_bookkeeping_steps", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["reflect_bookkeeping_steps"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def env(tmp_path, monkeypatch):
    mod = _import()  # puts the scripts dir on sys.path first
    import _config_overlay
    conf = tmp_path / "config"
    world = tmp_path / "world"
    conf.mkdir()
    (world / "conventions").mkdir(parents=True)
    monkeypatch.setattr(_config_overlay, "CONFIG_DIR", conf)
    monkeypatch.setattr(_config_overlay, "META_DIR", None)
    monkeypatch.setattr(mod, "WORLD_DIR", str(world))
    monkeypatch.setattr(mod, "_gate_log", lambda *a, **k: None)
    return mod, conf, world


def _config(conf, default):
    (conf / "aspirations.yaml").write_text(
        "max_active: 100\nmodifiable:\n"
        f"  convention_learning.max_steps_per_convention: {{min: 2, max: 12, default: {default}}}\n"
        "  convention_learning.auto_apply_confidence: {min: 0.6, max: 1.0, default: 0.8}\n",
        encoding="utf-8")


def _steps(world, n):
    (world / "conventions" / "pre-execution.md").write_text(
        "# Pre-execution\n\n" + "".join(f"## Step {i}\nbody\n\n" for i in range(1, n + 1)),
        encoding="utf-8")


def _route(mod, capsys):
    ns = argparse.Namespace(lesson=LESSON, recurrence_count=2)
    with pytest.raises(SystemExit) as exc:
        mod.cmd_convention_routing(ns)
    assert exc.value.code == 0
    return json.loads(capsys.readouterr().out)


def test_configured_limit_below_8_gates(env, capsys):
    """Fails on the old lookup: with default 3 and four steps the gate holds, where
    the literal 8 let the lesson through."""
    mod, conf, world = env
    _config(conf, 3)
    _steps(world, 4)
    out = _route(mod, capsys)
    assert out["route"] == "keep_as_guardrail"
    assert out["max_steps"] == 3 and out["current_step_count"] == 4


def test_configured_limit_above_8_admits(env, capsys):
    mod, conf, world = env
    _config(conf, 10)
    _steps(world, 9)
    out = _route(mod, capsys)
    assert out["route"] == "auto_apply_promote"
    assert out["max_steps"] == 10 and out["current_step_count"] == 9


def test_default_8_gates_at_8(env, capsys):
    mod, conf, world = env
    _config(conf, 8)
    _steps(world, 8)
    out = _route(mod, capsys)
    assert out["route"] == "keep_as_guardrail" and out["max_steps"] == 8


def test_absent_key_falls_back_to_8(env, capsys):
    mod, conf, world = env
    (conf / "aspirations.yaml").write_text("max_active: 100\nmodifiable: {}\n",
                                           encoding="utf-8")
    _steps(world, 7)
    out = _route(mod, capsys)
    assert out["route"] == "auto_apply_promote" and out["max_steps"] == 8


def test_unreadable_config_falls_back_to_8(env):
    mod, _conf, _world = env  # no aspirations.yaml written
    assert mod._max_steps_per_convention() == 8


def test_injected_getter_reads_the_flat_key(env):
    mod, _conf, _world = env
    seen = []

    def get(name, keys):
        seen.append((name, keys))
        return {"values": {keys[0]: 5}, "missing": []}

    assert mod._max_steps_per_convention(get) == 5
    assert seen == [("aspirations.yaml",
                     ["modifiable.convention_learning.max_steps_per_convention.default"])]


def test_shipped_config_resolves_the_key():
    """The shipped aspirations.yaml holds the key the gate asks for."""
    import yaml
    mod = _import()
    cfg = yaml.safe_load((SCRIPTS_DIR.parent / "config" / "aspirations.yaml")
                         .read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("config_get_steps",
                                                  SCRIPTS_DIR / "config-get.py")
    cg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cg)
    out = cg.get("aspirations.yaml", [mod.MAX_STEPS_KEY], load=lambda n: (cfg, False))
    assert out["missing"] == [] and isinstance(out["values"][mod.MAX_STEPS_KEY], int)
