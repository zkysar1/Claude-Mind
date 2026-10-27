"""test_seed_deployment_ledgers_excluded.py -- the readings/baselines ledgers never ship, and a destination keeps its own ().

Background (2026-10-21, g-115-13016):
  Six dated ledgers sit under core/config (felt-sense, strategic-scan, fresh-eyes-shard,
  replay-instrument, completion-report-coverage readings, and run-full-suite baselines). Every
  cadence ritual appends per-box rows to them -- hostnames, kernel strings, fleet provenance --
  and the `core/` include entry carried the whole directory, so each plant published the newest
  rows downstream. They LEFT core/ on 2026-10-22 (g-115-10047): their home is the deployment's
  world/ storage root (world/readings/, gitignored), so a plant can no longer ship them from
  the source tree. The three exclusion lists that used to be the stopgap are now the
  LEGACY-DESTINATION preservation: a destination that still carries a pre-move copy at the
  old core/config path keeps it (neither overwritten nor swept), and a difference there is
  deployment-local, never drift.

The properties pinned here:
  * the `core/` entry's exclude_patterns in the REAL manifest omit exactly the engine's ledger list;
  * the engine preserves each one at a destination (neither overwritten nor swept as an orphan),
    while a genuine orphan beside them is still swept;
  * promotion-preflight's DEPLOYMENT_LOCAL repeats the list (it does not import the engine);
  * a ledger-shaped file in core/config that is on none of the lists fails here, so a seventh
    ledger cannot ride a plant by being forgotten.

Hermetic: tmp source/dest roots, no network, no daemon. Each assertion has a control from the real
vocabulary (a sibling config file that MUST still ship / be swept), so a list that matched nothing
could not read as clean (guard-6233).
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_engine = _load("_seed_engine", CORE_SCRIPTS / "_seed_engine.py")
_preflight = _load("promotion_preflight_ledgers", CORE_SCRIPTS / "promotion-preflight.py")

LEDGERS = sorted(_engine._DEPLOYMENT_LEDGER_FILES)
SIBLING = "core/config/tree.yaml"            # a real framework config file: must still ship
STALE = "core/config/stale-framework-file.md"  # absent from the source: a genuine orphan
LEDGER_SUFFIXES = ("-readings.md", "-baselines.md")


def _real_manifest() -> dict:
    return yaml.safe_load((PROJECT_ROOT / "core/config/seed-manifest.yaml").read_text(encoding="utf-8"))


def _core_entry() -> dict:
    return next(e for e in _real_manifest()["include"] if e["path"] == "core/")


def _core_only_manifest() -> dict:
    """The REAL `core/` entry on its own, so a synthetic source needs none of the other required includes."""
    return {"version": 1, "min_skill_version": 1, "max_skill_version": 1, "include": [_core_entry()]}


def _write(root: Path, rel: str, text: str = "x: 1\n") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _unlisted_ledgers(config_dir: Path, listed) -> list:
    """Ledger-shaped files directly under config_dir that no list covers (the drift guard's finder)."""
    return sorted(
        f"core/config/{p.name}" for p in config_dir.glob("*.md")
        if p.name.endswith(LEDGER_SUFFIXES) and f"core/config/{p.name}" not in listed
    )


# ── the three lists agree ───────────────────────────────────────────────────
def test_manifest_excludes_exactly_the_engine_ledger_list():
    patterns = [p for p in _core_entry()["exclude_patterns"] if p.endswith(LEDGER_SUFFIXES)]
    assert sorted("core/" + p for p in patterns) == LEDGERS


def test_preflight_deployment_local_repeats_every_ledger():
    assert _engine._DEPLOYMENT_LEDGER_FILES <= set(_preflight.DEPLOYMENT_LOCAL)
    assert "CLAUDE.md" in _preflight.DEPLOYMENT_LOCAL, "control: the set is the real one, not an empty stand-in"


# ── what a plant does with them ─────────────────────────────────────────────
@pytest.mark.parametrize("rel", LEDGERS)
def test_the_engine_preserves_each_ledger_at_a_destination(rel):
    assert _engine._is_preserved_at_dest(rel)


def test_a_sibling_config_file_is_not_preserved():
    assert not _engine._is_preserved_at_dest(SIBLING)


def test_the_include_set_omits_the_ledgers_and_keeps_a_sibling_and_an_unlisted_lookalike(tmp_path):
    src = tmp_path / "src"
    for rel in LEDGERS:
        _write(src, rel)
    _write(src, SIBLING)
    lookalike = "core/config/unlisted-new-readings.md"
    _write(src, lookalike)

    resolved = set(_engine.resolve_include_set(_core_only_manifest(), src))

    for rel in LEDGERS:
        assert rel not in resolved, f"{rel} would ship in the next plant"
    assert SIBLING in resolved, "control: the exclusion is name-exact, not a blanket on core/config"
    assert lookalike in resolved, "control: an unlisted ledger-shaped name still ships (the drift guard exists for it)"


def test_the_orphan_sweep_keeps_destination_ledgers_and_still_removes_a_real_orphan(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest"
    _write(src, SIBLING)
    for root in (dest,):
        _write(root, SIBLING)
        for rel in LEDGERS:
            _write(root, rel, "# destination rows\n")
        _write(root, STALE)

    out = _engine.do_remove_orphans(dest, _core_only_manifest(), src, dry_run=True)

    assert out["removed"] == [STALE], "only the genuine orphan goes; no ledger is swept"


# ── a seventh ledger cannot ride a plant by being forgotten ─────────────────
def test_every_ledger_shaped_file_in_core_config_is_on_the_lists():
    assert _unlisted_ledgers(PROJECT_ROOT / "core/config", _engine._DEPLOYMENT_LEDGER_FILES) == []


def test_the_drift_guard_can_fail(tmp_path):
    config = tmp_path / "core" / "config"
    for rel in LEDGERS:
        _write(tmp_path, rel)
    _write(tmp_path, "core/config/seventh-new-readings.md")
    _write(tmp_path, SIBLING)
    assert _unlisted_ledgers(config, _engine._DEPLOYMENT_LEDGER_FILES) == ["core/config/seventh-new-readings.md"]
