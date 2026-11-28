"""forged_skill_ghosts: ghost registrations graded on the files, not the list ().

Two-way fixtures (guard-1220): the same dir-less registration is SOFT when its companion script
exists and HARD when it does not; identical grades would mean the test is vacuous.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import forged_skill_ghosts as fg  # noqa: E402


def _tree(tmp_path):
    root, world = tmp_path / "repo", tmp_path / "world"
    (root / ".claude" / "skills" / "has-dir").mkdir(parents=True)
    (world / "scripts").mkdir(parents=True)
    (world / "scripts" / "here.py").write_text("x")
    return root, world


def test_same_dirless_row_is_soft_when_its_script_exists_and_hard_when_it_does_not(tmp_path):
    root, world = _tree(tmp_path)
    hard, soft = fg.grade({"a": {"companion_scripts": ["world/scripts/here.py"]},
                           "b": {"companion_scripts": ["world/scripts/gone.py"]}}, root, world)
    assert soft == ["a"] and hard == ["b"]


def test_no_companion_list_or_an_empty_one_is_hard_and_a_skill_dir_is_not_graded(tmp_path):
    root, world = _tree(tmp_path)
    hard, soft = fg.grade({"c": {}, "d": {"companion_scripts": []}, "has-dir": {}}, root, world)
    assert sorted(hard) == ["c", "d"] and soft == []


def test_one_present_script_among_missing_ones_keeps_the_row_soft(tmp_path):
    root, world = _tree(tmp_path)
    hard, soft = fg.grade({"e": {"companion_scripts": ["world/scripts/gone.py", "world/scripts/here.py"]}}, root, world)
    assert soft == ["e"] and hard == []


def test_product_relative_path_resolves_against_the_product_roots_and_never_reads_absent_without_them(tmp_path):
    root, world = _tree(tmp_path)
    product = tmp_path / "workspace"
    (product / "widget-repo" / "scripts").mkdir(parents=True)
    (product / "widget-repo" / "scripts" / "driver.py").write_text("x")
    row = {"f": {"companion_scripts": ["widget-repo/scripts/driver.py"]}}
    assert fg.grade(row, root, world, [str(product)]) == ([], ["f"])             # found in a product root
    assert fg.grade(row, root, world, [str(tmp_path / "elsewhere")]) == (["f"], [])  # roots known, not found
    assert fg.grade(row, root, world, []) == ([], ["f"])                          # unmeasurable is soft, never a false hard


def test_project_prefixed_path_is_absent_without_product_roots(tmp_path):
    root, world = _tree(tmp_path)
    assert fg.grade({"g": {"companion_scripts": ["core/scripts/gone.sh"]}}, root, world) == (["g"], [])
