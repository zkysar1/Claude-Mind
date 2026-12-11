""": the import-closure check names a taken file whose module-level
import the target cannot satisfy after the copy."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import promotion_import_closure as pic  # noqa: E402

SCRIPT = Path(pic.__file__)
D = "core/scripts/"


def _w(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _trees(tmp_path, source_files, target_files):
    s, t = tmp_path / "src", tmp_path / "tgt"
    s.mkdir(); t.mkdir()
    for k, v in source_files.items():
        _w(s, D + k, v)
    for k, v in target_files.items():
        _w(t, D + k, v)
    return s, t


def test_missing_sibling_module_is_named_with_file_line_and_module(tmp_path):
    s, t = _trees(tmp_path,
                  {"merge.py": "import os\nfrom _board_paths import x\n", "_board_paths.py": "x = 1\n"},
                  {"merge.py": "import os\n"})
    r = pic.check_import_closure(s, t, [D + "merge.py"])
    assert not r["ok"]
    (row,) = r["unresolved_imports"]
    assert (row["file"], row["line"], row["module"]) == (D + "merge.py", 2, "_board_paths")
    assert row["provider"] == D + "_board_paths.py"


def test_existing_module_lacking_the_imported_name_and_kept_row_are_named(tmp_path):
    s, t = _trees(tmp_path,
                  {"merge.py": "from _goal_census import derive_progress\n",
                   "_goal_census.py": "def derive_progress(): pass\n"},
                  {"_goal_census.py": "def other(): pass\n"})
    r = pic.check_import_closure(s, t, [D + "merge.py", D + "_goal_census.py"], kept_paths=[D + "_goal_census.py"])
    (row,) = r["unresolved_imports"]
    assert row["name"] == "derive_progress" and row["keep_row"] is True
    assert r["keep_providers"] == [D + "_goal_census.py"]


def test_taking_the_provider_too_satisfies_the_import(tmp_path):
    s, t = _trees(tmp_path,
                  {"merge.py": "from _goal_census import derive_progress\n",
                   "_goal_census.py": "def derive_progress(): pass\n"},
                  {"_goal_census.py": "def other(): pass\n"})
    assert pic.check_import_closure(s, t, [D + "merge.py", D + "_goal_census.py"])["ok"]


def test_lazy_imports_are_advisory_and_name_what_they_disable(tmp_path):
    src = ("try:\n    from worker_stall import read_goal_meta\nexcept ImportError:\n    read_goal_meta = None\n"
           "def reap():\n    from _gone import thing\n    return thing\n")
    s, t = _trees(tmp_path, {"sweep.py": src, "worker_stall.py": "x = 1\n", "_gone.py": "thing = 1\n"},
                  {"worker_stall.py": "x = 1\n"})
    r = pic.check_import_closure(s, t, [D + "sweep.py"])
    assert r["ok"] and r["unresolved_imports"] == []
    by = {(a["module"], a["guard"]): a["disables"] for a in r["advisory_lazy_imports"]}
    assert by[("worker_stall", "try")].startswith("module-level try guard")
    assert by[("_gone", "function")] == "reap"


def test_stdlib_and_type_checking_imports_are_not_judged(tmp_path):
    s, t = _trees(tmp_path,
                  {"a.py": "import json\nfrom typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from _nowhere import q\n"},
                  {})
    assert pic.check_import_closure(s, t, [D + "a.py"])["ok"]


def test_complete_release_tree_reports_zero_misses_and_cli_exit_codes(tmp_path):
    files = {"merge.py": "from _board_paths import x\n", "_board_paths.py": "x = 1\n"}
    s, t = _trees(tmp_path, files, {})
    r = subprocess.run([sys.executable, str(SCRIPT), "--source", str(s), "--target", str(t), "--json"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and json.loads(r.stdout)["ok"]
    # negative control: the same file taken alone onto a target without the provider
    r = subprocess.run([sys.executable, str(SCRIPT), "--source", str(s), "--target", str(t),
                        "--taken", D + "merge.py"], capture_output=True, text=True)
    assert r.returncode == 1 and "_board_paths" in r.stdout


def test_a_candidate_on_another_search_path_satisfies_the_import(tmp_path):
    # a same-named module sits beside the importer without the name; the one on the
    # runtime sys.path (core/scripts) has it, so the import resolves.
    s, t = _trees(tmp_path, {"tree.py": "def get_node(): pass\n"}, {})
    _w(s, "mind_api/src/world/tree.py", "'''doc'''\n")
    _w(s, "mind_api/src/world/read.py", "from tree import get_node\n")
    r = pic.check_import_closure(s, t, [D + "tree.py", "mind_api/src/world/tree.py", "mind_api/src/world/read.py"])
    assert r["ok"], r


def test_unparseable_taken_file_is_a_finding_not_a_pass(tmp_path):
    # a taken file that does not parse used to be dropped without a row, so the
    # check read ok=True over input it never judged
    s, t = _trees(tmp_path, {"d.py": "def (:\n", "fine.py": "import os\n"}, {})
    r = pic.check_import_closure(s, t, [D + "d.py", D + "fine.py"])
    assert not r["ok"], r
    (row,) = r["unparseable_files"]
    assert (row["file"], row["line"]) == (D + "d.py", 1)
    assert "does not parse" in row["reason"]
    assert r["unresolved_imports"] == [] and r["taken_count"] == 2


def test_undecodable_and_missing_taken_files_are_findings_too(tmp_path):
    s, t = _trees(tmp_path, {}, {})
    (s / D).mkdir(parents=True)
    (s / D / "bin.py").write_bytes(b"x = '\xff'\n")  # not valid UTF-8
    r = pic.check_import_closure(s, t, [D + "bin.py", D + "gone.py"])
    got = {row["file"]: row["reason"] for row in r["unparseable_files"]}
    assert not r["ok"] and set(got) == {D + "bin.py", D + "gone.py"}, r
    assert "decode" in got[D + "bin.py"] and "unreadable" in got[D + "gone.py"]


def test_cli_fails_on_an_unparseable_taken_file_and_names_it(tmp_path):
    s, t = _trees(tmp_path, {"d.py": "def (:\n"}, {})
    base = [sys.executable, str(SCRIPT), "--source", str(s), "--target", str(t)]
    r = subprocess.run(base + ["--json"], capture_output=True, text=True)
    assert r.returncode == 1, r.stdout
    assert json.loads(r.stdout)["unparseable_files"][0]["file"] == D + "d.py"
    r = subprocess.run(base, capture_output=True, text=True)
    assert r.returncode == 1 and D + "d.py" in r.stdout and "does not parse" in r.stdout


@pytest.mark.parametrize("with_init", [False, True], ids=["no-init", "with-init"])
def test_relative_import_of_a_sibling_the_copy_lacks_is_flagged(tmp_path, with_init):
    # "from . import sib" has an empty module name, so the submodule lookup was skipped
    # and the import fell to "stdlib or third-party"; sib.py is in the source dir only
    files = {"a.py": "from . import sib\n", "sib.py": "x = 1\n"}
    if with_init:
        files["__init__.py"] = ""
    s, t = _trees(tmp_path, files, {})
    r = pic.check_import_closure(s, t, [D + "a.py"])
    assert not r["ok"], r
    (row,) = r["unresolved_imports"]
    assert (row["file"], row["line"]) == (D + "a.py", 1)
    if not with_init:
        assert row["provider"] == D + "sib.py"


@pytest.mark.parametrize("with_init", [False, True], ids=["no-init", "with-init"])
@pytest.mark.parametrize("sib_at", ["taken", "target"])
def test_relative_import_of_a_sibling_the_copy_satisfies_is_clean(tmp_path, with_init, sib_at):
    # control for the two tests above: the same import resolves when sib.py is taken
    # too, or already sits at the target, so the fix does not flag every "from . import"
    files = {"a.py": "from . import sib\n", "sib.py": "x = 1\n"}
    at_target = {}
    if with_init:
        files["__init__.py"] = ""
        at_target["__init__.py"] = ""
    if sib_at == "target":
        at_target["sib.py"] = "x = 0\n"
    s, t = _trees(tmp_path, files, at_target)
    taken = [D + "a.py"] + ([D + "sib.py"] if sib_at == "taken" else [])
    assert pic.check_import_closure(s, t, taken)["ok"]


def test_default_scope_ignores_a_tests_directory_above_the_source_root(tmp_path):
    # the repo itself sits under a directory named tests: only the repo-relative path decides scope
    root = tmp_path / "tests" / "work"
    root.mkdir(parents=True)
    s, t = _trees(root, {"a.py": "from sib import thing\n", "sib.py": "thing = 1\n"}, {"sib.py": "other = 2\n"})
    r = subprocess.run([sys.executable, str(SCRIPT), "--source", str(s), "--target", str(t),
                        "--kept", D + "sib.py", "--json"], capture_output=True, text=True)
    assert r.returncode == 1, r.stdout
    assert json.loads(r.stdout)["taken_count"] == 1
