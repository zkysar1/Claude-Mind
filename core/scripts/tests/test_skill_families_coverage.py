"""test_skill_families_coverage.py — every base skill is classified in FAMILY_MAP ().

Guards core/scripts/_skill_families.py (module _skill_families), read by skill-tree-restructure.py.

skill-tree-restructure.py --apply (the plant's post-action A1) REFUSES while any base SKILL.md has no
family, and its exit=1 sits inside a passing seed-verify. Nine skills landed unclassified between
2026-06-18 and 2026-11, so A1 refused on every promotion hop. skill-tree-sync.py reads the same map and
reports the same skills as missing, so the map is consumed twice and a coverage test is warranted.

The disk-versus-map test needs the world's forged-skills registry to tell a base skill from a forged
one, so it skips when that registry cannot be read (an empty forged set would call every forged skill
unclassified). The positive control feeds build_tree a skill the map does not know.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


restructure = _load("skill_tree_restructure", "skill-tree-restructure.py")
fam = restructure.fam

NINE = [
    "character-loop", "drain-temp", "fresh-eyes-close", "generate-domain-goals", "assert-tests-actually-executed",
    "sprint-planning", "transplant", "update-framework", "worker-loop",
]


def test_each_skill_is_classified_under_exactly_one_family():
    seen: dict[str, list[str]] = {}
    families = fam.all_families()
    for fname, info in fam.FAMILY_MAP.items():
        for child in info.get("children", []):
            if child not in families:
                seen.setdefault(child, []).append(fname)
    assert {s: f for s, f in seen.items() if len(f) != 1} == {}
    for skill in NINE:
        assert fam.parent_of(skill) is not None, skill


def test_an_unmapped_skill_is_reported_unclassified():
    disk = {"zz-unmapped-skill": {"fm": {}, "rel_path": ".claude/skills/zz-unmapped-skill/SKILL.md"}}
    _tree, issues = restructure.build_tree(disk, set())
    assert any(i.startswith("UNCLASSIFIED: zz-unmapped-skill") for i in issues)


def test_no_base_skill_on_disk_lacks_a_family():
    forged = restructure.load_forged()
    if not forged:
        pytest.skip("the forged-skills registry is not readable here, so base skills cannot be told from forged ones")
    _tree, issues = restructure.build_tree(restructure.scan_disk(), forged)
    assert [i for i in issues if i.startswith("UNCLASSIFIED")] == []
