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
# field no reader acts on; LLM-reduction item 347 deleted the step. State-update
# c.5 read curator_gate although curator-gate.py reads it itself; item 538
# deleted the read. Their entries stay above as the text the negative pins below
# must not find.
RETIRED_SITES = {"tree", "aspirations-state-update"}


@pytest.mark.parametrize("skill,line", sorted(
    (k, v) for k, v in SKILL_SITES.items() if k not in RETIRED_SITES))
def test_skill_reads_key_through_config_get(skill, line):
    text = (REPO / ".claude" / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    assert line in text


def test_tree_edit_sets_no_unread_growth_flag():
    text = (REPO / ".claude" / "skills" / "tree" / "SKILL.md").read_text(encoding="utf-8")
    assert SKILL_SITES["tree"] not in text
    assert "growth_state ready_to_decompose" not in text


def test_state_update_leaves_curator_config_to_the_gate():
    text = (REPO / ".claude" / "skills" / "aspirations-state-update" / "SKILL.md").read_text(encoding="utf-8")
    assert SKILL_SITES["aspirations-state-update"] not in text
    assert "config-get.sh memory-pipeline curator_gate" not in text
    assert "Bash: curator-gate.sh --coverage C --specificity S --actionability A" in text
    gate = (SCRIPTS / "curator-gate.py").read_text(encoding="utf-8")
    assert '.get("curator_gate")' in gate


# --- --modifiable: every tunable with its bounds and the value in effect -------

MOD_YAML = """\
config:
  K_max: 40
  max_ops: 30
pruning:
  max_ops_b: 5
stop_caps:
  max_ops: 5
recurring:
  urgency_max: 4.0
initial_state:
  ghost: 1
modifiable:
  K_max: {min: 3, max: 40, default: 40}
  recurring.urgency_max: {min: 2.0, max: 8.0, default: 4.0, step: 0.5}
  max_ops: {min: 1, max: 50, default: 30}
  ghost: {min: 0, max: 9, default: 1}
  scope: {values: [a, b], default: a}
  bare: 7
"""


def run_mod(capsys, *files):
    rc = cg.main(["--modifiable", *files])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return rc, rows


def by_name(rows):
    return {r["name"]: r for r in rows if "name" in r}


def test_modifiable_labels_each_row(dirs, capsys):
    conf, _ = dirs
    (conf / "mod.yaml").write_text(MOD_YAML, encoding="utf-8")
    rc, rows = run_mod(capsys, "mod")
    assert rc == 0
    assert rows[0] == {"file": "mod.yaml", "modifiable": 6, "overrides_applied": True}
    r = by_name(rows)
    assert (r["K_max"]["resolution"], r["K_max"]["path"], r["K_max"]["current"]) == (
        "suffix", "config.K_max", 40)
    assert r["K_max"]["min"] == 3 and r["K_max"]["max"] == 40 and r["K_max"]["default"] == 40
    assert r["recurring.urgency_max"]["resolution"] == "direct"
    assert r["recurring.urgency_max"]["step"] == 0.5
    # Two paths end in max_ops: label it, list both, never pick one.
    amb = r["max_ops"]
    assert amb["resolution"] == "ambiguous" and amb["path"] is None and amb["current"] is None
    assert amb["candidates"] == ["config.max_ops", "stop_caps.max_ops"]
    # initial_state is a seed, not a setting: ghost has no in-file key.
    assert r["ghost"]["resolution"] == "none" and r["ghost"]["current"] is None
    assert r["scope"]["values"] == ["a", "b"] and r["scope"]["min"] is None
    assert r["bare"]["raw"] == 7 and r["bare"]["min"] is None


def test_modifiable_override_reflected_in_current(dirs, capsys):
    conf, meta = dirs
    (conf / "mod.yaml").write_text(MOD_YAML, encoding="utf-8")
    (meta / "config-overrides.yaml").write_text(
        "overrides:\n  mod.config.K_max:\n    value: 12\n  mod.ghost: 3\n"
        "  mod.stop_caps.max_ops: 2\n", encoding="utf-8")
    rc, rows = run_mod(capsys, "mod.yaml")
    r = by_name(rows)
    assert rc == 0
    assert r["K_max"]["current"] == 12 and r["K_max"]["override_key"] == "mod.config.K_max"
    # A key on a none row's name is reported, though it changes nothing.
    assert r["ghost"]["override_key"] == "mod.ghost" and r["ghost"]["current"] is None
    assert r["max_ops"]["override_key"] == "mod.stop_caps.max_ops"
    assert r["recurring.urgency_max"]["override_key"] is None


def test_modifiable_no_meta_dir_reads_base(dirs, capsys, monkeypatch):
    import _config_overlay
    conf, _ = dirs
    (conf / "mod.yaml").write_text(MOD_YAML, encoding="utf-8")
    monkeypatch.setattr(_config_overlay, "META_DIR", None)
    rc, rows = run_mod(capsys, "mod")
    assert rc == 0 and rows[0]["overrides_applied"] is False
    assert by_name(rows)["K_max"]["current"] == 40
    assert by_name(rows)["K_max"]["override_key"] is None


def test_modifiable_file_without_block(dirs, capsys):
    rc, rows = run_mod(capsys, "demo")
    assert rc == 0 and rows == [
        {"file": "demo.yaml", "modifiable": 0, "overrides_applied": True}]


def test_modifiable_unreadable_file_is_unknown_not_empty(dirs, capsys):
    conf, _ = dirs
    (conf / "broken.yaml").write_text("a: [1,\n", encoding="utf-8")
    rc, rows = run_mod(capsys, "absent", "broken", "demo", "../x")
    assert rc == 2
    errs = [r for r in rows if "error" in r]
    assert [r["file"] for r in errs] == ["absent.yaml", "broken.yaml", "../x"]
    assert all(r["resolution"] == "unknown" for r in errs)
    assert errs[0]["error"].startswith("absent.yaml: not read (FileNotFoundError")
    assert errs[1]["error"].startswith("broken.yaml: not read (")
    # A readable file in the same call is still listed.
    assert {"file": "demo.yaml", "modifiable": 0, "overrides_applied": True} in rows


def test_modifiable_unreadable_overrides_marks_rows_unknown(dirs, capsys):
    conf, meta = dirs
    (conf / "mod.yaml").write_text(MOD_YAML, encoding="utf-8")
    (meta / "config-overrides.yaml").write_text("overrides: [1,\n", encoding="utf-8")
    rc, rows = run_mod(capsys, "mod")
    assert rc == 2
    assert rows[0]["error"].startswith("config-overrides.yaml: not read (")
    named = by_name(rows)
    assert len(named) == 6
    assert all(r["resolution"] == "unknown" and r["current"] is None for r in named.values())


def test_modifiable_real_configs_all_labelled():
    """Every row of the five evolve files carries one of the four labels, and a
    labelled match never lands on a section (a map) instead of a setting."""
    import _config_overlay
    import yaml
    seen = set()
    for stem in ("tree", "memory-pipeline", "aspirations", "skill-gaps",
                 "evolution-triggers"):
        with open(_config_overlay.CONFIG_DIR / f"{stem}.yaml", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        paths = cg._key_paths(cfg)
        for name in cfg["modifiable"]:
            res, path, cands = cg.resolve(name, paths)
            seen.add(res)
            if path:
                assert not isinstance(cg._at(cfg, path), dict), (stem, name)
            if res == "ambiguous":
                assert len(cands) > 1
    assert seen <= {"direct", "suffix", "ambiguous", "none"}


def test_evolve_tuning_calls_modifiable_and_keeps_fallback():
    text = (REPO / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md").read_text(
        encoding="utf-8")
    step = text[text.index("0.5. **Config Parameter Tuning**"):text.index("0.5b. **Structural")]
    assert ("Bash: config-get.sh --modifiable tree memory-pipeline aspirations "
            "skill-gaps evolution-triggers") in step
    assert "meta-read.sh config-overrides.yaml" in step
    assert "Bash: config-set.sh {file} {path} {new_value}" in step


# --- evolve 0.5b: one key, not the whole tree.yaml (LLM-reduction item 583) ----

def _evolve_0_5b():
    text = (REPO / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md").read_text(
        encoding="utf-8")
    return text[text.index("0.5b. **Structural"):text.index("0.7. **Meta-Strategy Evaluation**")]


def test_evolve_structural_gate_reads_the_one_key():
    step = _evolve_0_5b()
    assert ("Bash: config-get.sh tree structural_modifiable.l1_domains.requires_user_approval"
            in step)
    assert "IF exit 2 OR value is not true: SKIP — feature disabled or misconfigured" in step
    assert "Read core/config/tree.yaml" not in step
    # The gate still comes before the fleet pending-question guard.
    assert step.index("config-get.sh tree ") < step.index("pending-questions-read.sh --all-agents")


def test_shipped_tree_yaml_answers_the_evolve_key_true():
    import _config_overlay
    import yaml
    with open(_config_overlay.CONFIG_DIR / "tree.yaml", encoding="utf-8") as f:
        tree = yaml.safe_load(f)
    key = "structural_modifiable.l1_domains.requires_user_approval"
    out = cg.get("tree.yaml", [key], load=lambda n: (tree, False))
    assert out["values"][key] is True and out["missing"] == []


def test_evolve_key_missing_or_unreadable_never_reads_true(dirs, capsys):
    """A block that is gone reads null (the SKIP); a file that can't be parsed exits 2."""
    conf, _ = dirs
    key = "structural_modifiable.l1_domains.requires_user_approval"
    (conf / "tree.yaml").write_text("config:\n  K_max: 4\n", encoding="utf-8")
    assert cg.main(["tree", key]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["values"][key] is None and out["missing"] == [key]
    (conf / "tree.yaml").write_text("structural_modifiable: [unclosed\n", encoding="utf-8")
    assert cg.main(["tree", key]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
