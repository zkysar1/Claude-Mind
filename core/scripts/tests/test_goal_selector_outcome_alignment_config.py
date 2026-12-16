"""test_goal_selector_outcome_alignment_config.py --  regression.

load_outcome_alignment_config kept its defaults with NO output when the
outcome_alignment block in aspirations.yaml was present but mistyped
(enabled: "false" stayed True, a negative or string prove_weight / gate_penalty
kept 5.0 / 1.5, outcome_alignment: false was swallowed by "or {}") or when
reading the config raised. The parse is now the pure
parse_outcome_alignment_block(block) -> (cfg, rejected), and the loader prints
ONE [goal-selector] WARN line on stderr naming what it refused: degrade AND
log, so the defaults still run and the operator is told.

Layers pinned here:
  - the pure parse, on every refused shape and on the accepted ones;
  - the loader END TO END from disk (guard-4318): a tmp aspirations.yaml (and a
    tmp meta override) read through the real overlay module, stderr captured;
  - the shipped outcome_alignment block passes its own schema and carries no
    key the parse would discard (guard-1900), so a clean box is silent;
  - a source pin (rb-8228): the module-level config is built by the loader and
    the loader goes through the parse, so deleting a call site fails a test.

Pattern mirrors test_goal_selector_critical_blocker_surface.py: import the
module, call the helpers directly. No subprocess.
"""
from __future__ import annotations

import importlib
import inspect
import os
import re
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector.py requires MIND_AGENT to load (paths derive AGENT_DIR).
# Capture-restore around the module-level mutation so collection-time env
# pollution cannot leak to other tests (rb-1096, guard-588). Tests don't
# depend on which agent is bound.
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "bravo")

import _paths  # noqa: E402  (the module the overlay's "from _paths import" reads)

gs = importlib.import_module("goal-selector")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

DEFAULTS = {"enabled": True, "prove_weight": 5.0, "gate_penalty": 1.5}

# id, block, expected rejected keys. Every one keeps the defaults.
REFUSED = [
    ("enabled-string-false", {"enabled": "false"}, ["enabled"]),
    ("enabled-string-true", {"enabled": "true"}, ["enabled"]),
    ("enabled-int-0", {"enabled": 0}, ["enabled"]),
    ("enabled-int-1", {"enabled": 1}, ["enabled"]),
    ("enabled-null", {"enabled": None}, ["enabled"]),
    ("prove-negative-int", {"prove_weight": -1}, ["prove_weight"]),
    ("prove-string", {"prove_weight": "5"}, ["prove_weight"]),
    ("prove-bool", {"prove_weight": True}, ["prove_weight"]),
    ("prove-null", {"prove_weight": None}, ["prove_weight"]),
    ("gate-negative-float", {"gate_penalty": -0.5}, ["gate_penalty"]),
    ("gate-nan", {"gate_penalty": float("nan")}, ["gate_penalty"]),
    ("gate-list", {"gate_penalty": [1]}, ["gate_penalty"]),
    ("all-three", {"enabled": "no", "prove_weight": -2, "gate_penalty": "x"},
     ["enabled", "prove_weight", "gate_penalty"]),
]

# id, block, expected cfg. Nothing is named.
ACCEPTED = [
    ("empty-mapping", {}, DEFAULTS),
    ("enabled-true", {"enabled": True}, DEFAULTS),
    ("enabled-false", {"enabled": False}, {**DEFAULTS, "enabled": False}),
    ("ints-become-floats", {"prove_weight": 7, "gate_penalty": 2},
     {**DEFAULTS, "prove_weight": 7.0, "gate_penalty": 2.0}),
    ("zero-is-allowed", {"prove_weight": 0, "gate_penalty": 0.0},
     {**DEFAULTS, "prove_weight": 0.0, "gate_penalty": 0.0}),
    ("all-three", {"enabled": False, "prove_weight": 7.5, "gate_penalty": 0.25},
     {"enabled": False, "prove_weight": 7.5, "gate_penalty": 0.25}),
]


# --- the pure parse -----------------------------------------------------------

@pytest.mark.parametrize("case,block,expected", REFUSED, ids=[c[0] for c in REFUSED])
def test_a_refused_value_keeps_its_default_and_is_named(case, block, expected):
    cfg, rejected = gs.parse_outcome_alignment_block(block)
    assert cfg == DEFAULTS
    assert rejected == expected


@pytest.mark.parametrize("case,block,expected", ACCEPTED, ids=[c[0] for c in ACCEPTED])
def test_an_accepted_block_is_applied_and_nothing_is_named(case, block, expected):
    cfg, rejected = gs.parse_outcome_alignment_block(block)
    assert cfg == expected
    assert rejected == []
    assert all(isinstance(cfg[k], float) for k in ("prove_weight", "gate_penalty"))


def test_no_block_is_the_defaults_with_nothing_named():
    assert gs.parse_outcome_alignment_block(None) == (DEFAULTS, [])


@pytest.mark.parametrize("block", [False, 0, "", "off", [], [1], 3.5, True], ids=repr)
def test_a_block_that_is_not_a_mapping_is_refused_whole(block):
    # A falsy non-mapping (false, 0, "", []) is the case the old "or {}" swallowed.
    cfg, rejected = gs.parse_outcome_alignment_block(block)
    assert cfg == DEFAULTS
    assert rejected == ["<block>"]


def test_one_refused_key_does_not_discard_the_valid_ones():
    cfg, rejected = gs.parse_outcome_alignment_block(
        {"enabled": False, "prove_weight": -1, "gate_penalty": 2})
    assert cfg == {"enabled": False, "prove_weight": 5.0, "gate_penalty": 2.0}
    assert rejected == ["prove_weight"]


# --- the loader, end to end from disk -----------------------------------------

def _run_loader(monkeypatch, tmp_path, capsys, aspirations=None, overrides=None):
    """Point the overlay's config and meta dirs at tmp, run the loader, return
    (cfg, stdout, stderr). The loader execs a fresh overlay module per call, and
    that module reads _paths.CONFIG_DIR / META_DIR at exec time."""
    config_dir, meta_dir = tmp_path / "config", tmp_path / "meta"
    config_dir.mkdir()
    meta_dir.mkdir()
    if aspirations is not None:
        (config_dir / "aspirations.yaml").write_text(aspirations, encoding="utf-8")
    if overrides is not None:
        (meta_dir / "config-overrides.yaml").write_text(overrides, encoding="utf-8")
    monkeypatch.setattr(_paths, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(_paths, "META_DIR", meta_dir)
    capsys.readouterr()  # drop anything printed before the call
    cfg = gs.load_outcome_alignment_config()
    captured = capsys.readouterr()
    return cfg, captured.out, captured.err


def _named(err):
    m = re.search(r"refused: (.*?) -- each keeps", err)
    assert m, f"no refusal line in stderr: {err!r}"
    return [k.strip() for k in m.group(1).split(",")]


def test_loader_names_every_refused_key_once_on_stderr(monkeypatch, tmp_path, capsys):
    cfg, out, err = _run_loader(monkeypatch, tmp_path, capsys, aspirations=(
        "outcome_alignment:\n"
        "  enabled: \"false\"\n"
        "  prove_weight: -1\n"
        "  gate_penalty: abc\n"))
    assert cfg == DEFAULTS
    assert out == ""
    assert err.count("[goal-selector] WARN: outcome_alignment") == 1
    assert _named(err) == ["enabled", "prove_weight", "gate_penalty"]


def test_loader_keeps_the_valid_keys_beside_a_refused_one(monkeypatch, tmp_path, capsys):
    cfg, out, err = _run_loader(monkeypatch, tmp_path, capsys, aspirations=(
        "outcome_alignment:\n"
        "  enabled: false\n"
        "  prove_weight: -1\n"
        "  gate_penalty: 2\n"))
    assert cfg == {"enabled": False, "prove_weight": 5.0, "gate_penalty": 2.0}
    assert _named(err) == ["prove_weight"]


def test_loader_is_silent_for_a_valid_block(monkeypatch, tmp_path, capsys):
    cfg, out, err = _run_loader(monkeypatch, tmp_path, capsys, aspirations=(
        "outcome_alignment:\n"
        "  enabled: false\n"
        "  prove_weight: 7.5\n"
        "  gate_penalty: 0.5\n"))
    assert cfg == {"enabled": False, "prove_weight": 7.5, "gate_penalty": 0.5}
    assert (out, err) == ("", "")


def test_loader_is_silent_when_the_block_is_absent(monkeypatch, tmp_path, capsys):
    cfg, out, err = _run_loader(monkeypatch, tmp_path, capsys, aspirations="something_else: 1\n")
    assert cfg == DEFAULTS
    assert (out, err) == ("", "")


def test_loader_refuses_a_block_set_to_false(monkeypatch, tmp_path, capsys):
    cfg, out, err = _run_loader(monkeypatch, tmp_path, capsys, aspirations="outcome_alignment: false\n")
    assert cfg == DEFAULTS
    assert _named(err) == ["<block>"]


def test_loader_names_a_config_it_cannot_read(monkeypatch, tmp_path, capsys):
    # No aspirations.yaml in the tmp config dir: merged_config raises FileNotFoundError.
    cfg, out, err = _run_loader(monkeypatch, tmp_path, capsys)
    assert cfg == DEFAULTS
    assert out == ""
    assert err.count("[goal-selector] WARN: outcome_alignment config unreadable") == 1
    assert "FileNotFoundError" in err


def test_loader_names_a_malformed_yaml(monkeypatch, tmp_path, capsys):
    cfg, out, err = _run_loader(monkeypatch, tmp_path, capsys, aspirations="outcome_alignment: [unclosed\n")
    assert cfg == DEFAULTS
    assert err.count("[goal-selector] WARN: outcome_alignment config unreadable") == 1


def test_a_mistyped_meta_override_is_named(monkeypatch, tmp_path, capsys):
    cfg, out, err = _run_loader(
        monkeypatch, tmp_path, capsys,
        aspirations=("outcome_alignment:\n"
                     "  enabled: true\n"
                     "  prove_weight: 5.0\n"
                     "  gate_penalty: 1.5\n"),
        overrides=("overrides:\n"
                   "  aspirations.outcome_alignment.enabled:\n"
                   "    value: \"false\"\n"))
    assert cfg == DEFAULTS
    assert _named(err) == ["enabled"]


# --- the shipped block and the call sites -------------------------------------

def test_the_shipped_block_passes_its_own_schema():
    shipped = yaml.safe_load(
        (CORE_SCRIPTS.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
    block = shipped["outcome_alignment"]
    cfg, rejected = gs.parse_outcome_alignment_block(block)
    assert rejected == []
    # guard-1900: a shipped key the parse does not carry would be discarded without a word.
    assert set(block) == set(cfg)


def test_the_module_config_is_built_by_the_loader_and_the_loader_by_the_parse():
    module_src = Path(gs.__file__).read_text(encoding="utf-8")
    assert module_src.count("OUTCOME_ALIGNMENT_CONFIG = load_outcome_alignment_config()") == 1
    assert "parse_outcome_alignment_block(" in inspect.getsource(gs.load_outcome_alignment_config)
