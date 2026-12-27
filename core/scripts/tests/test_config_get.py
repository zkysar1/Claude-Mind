"""Tests for config-get.py (named keys from one core/config/*.yaml).

The unit tests inject a loader; the end-to-end tests point _config_overlay at a
temporary config dir and meta dir, so no live config or override is touched."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
_spec = importlib.util.spec_from_file_location("config_get", SCRIPTS / "config-get.py")
cg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cg)

CFG = {
    "max_active": 100,
    "default_scope": "project",
    "flag": False,
    "nested": {"inner": {"leaf": 3}},
    "modifiable": {
        "max_active": {"min": 3, "max": 100, "default": 100},
        "convention_learning.promotion_top_n": {"min": 3, "max": 30, "default": 10},
        "convention_learning": {"other": 1},
    },
}


def fake(cfg=CFG, applied=True):
    return lambda name: (cfg, applied)


def test_top_level_and_nested():
    out = cg.get("a.yaml", ["max_active", "nested.inner.leaf"], load=fake())
    assert out["values"] == {"max_active": 100, "nested.inner.leaf": 3}
    assert out["missing"] == []
    assert out["overrides_applied"] is True


def test_false_value_is_not_missing():
    out = cg.get("a.yaml", ["flag"], load=fake())
    assert out["values"]["flag"] is False and out["missing"] == []


def test_literal_dotted_key_under_modifiable():
    out = cg.get("a.yaml", ["modifiable.convention_learning.promotion_top_n.default"],
                 load=fake())
    assert out["values"]["modifiable.convention_learning.promotion_top_n.default"] == 10


def test_nested_map_still_reached_beside_dotted_key():
    out = cg.get("a.yaml", ["modifiable.convention_learning.other"], load=fake())
    assert out["values"]["modifiable.convention_learning.other"] == 1


def test_missing_key_is_null_and_listed():
    out = cg.get("a.yaml", ["nested.nope", "max_active"], load=fake())
    assert out["values"]["nested.nope"] is None
    assert out["missing"] == ["nested.nope"]


def test_walk_through_a_scalar_is_missing():
    out = cg.get("a.yaml", ["max_active.x"], load=fake())
    assert out["missing"] == ["max_active.x"]


def test_whole_section_comes_back():
    out = cg.get("a.yaml", ["nested"], load=fake())
    assert out["values"]["nested"] == {"inner": {"leaf": 3}}


def test_empty_config():
    out = cg.get("a.yaml", ["x"], load=fake(cfg=None, applied=False))
    assert out["missing"] == ["x"] and out["overrides_applied"] is False


@pytest.mark.parametrize("name", ["../x.yaml", "a/b.yaml", "x.json", ".hidden.yaml"])
def test_bad_file_names_refused(name, capsys):
    assert cg.main([name, "k"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)


def test_usage_without_keys(capsys):
    assert cg.main(["aspirations.yaml"]) == 2


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    import _config_overlay
    conf = tmp_path / "config"
    meta = tmp_path / "meta"
    conf.mkdir()
    meta.mkdir()
    (conf / "demo.yaml").write_text(
        "max_active: 100\nplateau:\n  window: 5\n", encoding="utf-8")
    monkeypatch.setattr(_config_overlay, "CONFIG_DIR", conf)
    monkeypatch.setattr(_config_overlay, "META_DIR", meta)
    return conf, meta


def test_meta_override_applies(dirs):
    _, meta = dirs
    (meta / "config-overrides.yaml").write_text(
        "overrides:\n  demo.plateau.window:\n    value: 9\n    reason: test\n",
        encoding="utf-8")
    out = cg.get("demo.yaml", ["plateau.window", "max_active"])
    assert out["values"] == {"plateau.window": 9, "max_active": 100}
    assert out["overrides_applied"] is True


def test_no_override_file_reads_base(dirs):
    out = cg.get("demo.yaml", ["plateau.window"])
    assert out["values"]["plateau.window"] == 5


def test_no_meta_dir_reads_base(dirs, monkeypatch):
    import _config_overlay
    monkeypatch.setattr(_config_overlay, "META_DIR", None)
    out = cg.get("demo.yaml", ["max_active"])
    assert out["values"]["max_active"] == 100 and out["overrides_applied"] is False


def test_missing_file_exits_2(dirs, capsys):
    assert cg.main(["absent.yaml", "k"]) == 2
    assert "FileNotFoundError" in json.loads(capsys.readouterr().out)["error"]


def test_real_aspirations_keys_resolve():
    """The keys the skills ask for are present in the shipped config."""
    import _config_overlay
    with open(_config_overlay.CONFIG_DIR / "aspirations.yaml", encoding="utf-8") as f:
        import yaml
        cfg = yaml.safe_load(f)
    out = cg.get("aspirations.yaml", [
        "max_active", "aspiration_scopes", "default_scope",
        "anticipatory_reflection.enabled",
        "modifiable.convention_learning.promotion_top_n.default",
        "modifiable.convention_learning.auto_apply_confidence.default",
    ], load=lambda n: (cfg, False))
    assert out["missing"] == []


def test_real_tree_and_memory_keys_resolve():
    import _config_overlay
    import yaml
    with open(_config_overlay.CONFIG_DIR / "tree.yaml", encoding="utf-8") as f:
        tree = yaml.safe_load(f)
    with open(_config_overlay.CONFIG_DIR / "memory-pipeline.yaml", encoding="utf-8") as f:
        mem = yaml.safe_load(f)
    assert cg.get("tree.yaml", ["config.K_max"], load=lambda n: (tree, False))["missing"] == []
    assert cg.get("memory-pipeline.yaml", [
        "consolidation.replay_priority_order", "consolidation.max_replay_items",
        "curator_gate", "encoding_weight_adaptation",
    ], load=lambda n: (mem, False))["missing"] == []


def test_wrapper_is_executable_and_runs():
    sh = SCRIPTS / "config-get.sh"
    assert sh.stat().st_mode & 0o111
    r = subprocess.run([BASH, sh.as_posix(), "../x.yaml", "k"], capture_output=True,
                       text=True, timeout=60, cwd=str(REPO))
    assert r.returncode == 2 and "error" in json.loads(r.stdout)


def test_bare_stem_names_a_yaml(dirs, capsys):
    assert cg.main(["demo", "plateau.window"]) == 0
    assert json.loads(capsys.readouterr().out)["values"]["plateau.window"] == 5


SKILL_SITES = {
    "create-aspiration": "Bash: config-get.sh aspirations max_active aspiration_scopes default_scope",
    "aspirations-evolve": "config-get.sh aspirations modifiable.convention_learning.promotion_top_n.default",
    "tree": "Bash: config-get.sh tree config.K_max",
    # Step 2.6's encoding_weight_adaptation read went with the retired adjustment.
    "aspirations-consolidate": "Bash: config-get.sh memory-pipeline consolidation.replay_priority_order",
    "aspirations-state-update": "Bash: config-get.sh memory-pipeline curator_gate",
}


# /tree edit step 5 read K_max only to set growth_state ready_to_decompose, a
# field no reader acts on; LLM-reduction item 347 deleted the step. Its entry
# stays above as the text the negative pin below must not find.
RETIRED_SITES = {"tree"}


@pytest.mark.parametrize("skill,line", sorted(
    (k, v) for k, v in SKILL_SITES.items() if k not in RETIRED_SITES))
def test_skill_reads_key_through_config_get(skill, line):
    text = (REPO / ".claude" / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    assert line in text


def test_tree_edit_sets_no_unread_growth_flag():
    text = (REPO / ".claude" / "skills" / "tree" / "SKILL.md").read_text(encoding="utf-8")
    assert SKILL_SITES["tree"] not in text
    assert "growth_state ready_to_decompose" not in text
