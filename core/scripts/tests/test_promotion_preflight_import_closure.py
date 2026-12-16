""": promotion-preflight --import-closure, the  check wired in.

Every test drives the wrapper consumers run (promotion-preflight.sh) on tree pairs
built from files, so the flag, the relay and the verdict are measured together.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
WRAPPER = SCRIPTS / "promotion-preflight.sh"
D = "core/scripts/"
SIB = D + "sib.py"
# a.py imports a name from sib.py: the source's sib.py defines it, the target's older one does not
KEPT_PAIR = ({"a.py": "from sib import thing\n", "sib.py": "thing = 1\n"}, {"sib.py": "other = 2\n"})


def _pair(tmp_path, source, target):
    """Two trees (file names relative to core/scripts). Both carry the two directories
    the wrapper's bare-store-id check refuses to run without."""
    s, t = tmp_path / "src", tmp_path / "tgt"
    for root, files in ((s, source), (t, target)):
        base = {".claude/rules/a.md": "clean\n", "core/config/conventions/b.md": "clean\n"}
        for rel, text in {**base, **{D + k: v for k, v in files.items()}}.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    return s, t


def _run(s, t, *extra):
    # --allow-non-git: these pairs are plain directories, which the gate otherwise refuses ().
    return subprocess.run([BASH, WRAPPER.as_posix(), "--source", str(s), "--target", str(t), "--allow-non-git", *extra],
                          capture_output=True, text=True)


def test_without_the_flag_the_pair_is_clean_and_the_report_says_the_check_did_not_run(tmp_path):
    s, t = _pair(tmp_path, *KEPT_PAIR)
    r = _run(s, t, "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(r.stdout)
    assert data["verdict"] == "CLEAN" and data["import_closure"] is None


def test_the_flag_passes_a_pair_whose_copy_takes_the_provider(tmp_path):
    s, t = _pair(tmp_path, *KEPT_PAIR)
    r = _run(s, t, "--import-closure", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    ic = json.loads(r.stdout)["import_closure"]
    assert ic["ok"] and ic["taken_count"] == 2 and ic["unresolved_imports"] == []
    assert "0 unresolved" in _run(s, t, "--import-closure").stdout


def test_a_kept_provider_lacking_the_name_fails_the_preflight_naming_file_line_and_provider(tmp_path):
    s, t = _pair(tmp_path, *KEPT_PAIR)
    r = _run(s, t, "--import-closure", "--kept", SIB, "--json")
    assert r.returncode == 2, r.stdout + r.stderr
    data = json.loads(r.stdout)
    assert data["verdict"] == "DRIFT" and data["exit"] == 2
    (row,) = data["import_closure"]["unresolved_imports"]
    assert (row["file"], row["line"], row["provider"], row["keep_row"]) == (D + "a.py", 1, SIB, True)
    assert data["import_closure"]["keep_providers"] == [SIB]
    h = _run(s, t, "--import-closure", "--kept", SIB)
    assert h.returncode == 2, h.stdout + h.stderr
    assert "IMPORT CLOSURE" in h.stdout and D + "a.py:1" in h.stdout and SIB in h.stdout
    assert "unresolved import" in h.stdout.split("VERDICT:")[1]


def test_a_provider_the_copy_does_not_carry_fails_with_no_kept_row(tmp_path):
    # _tmp_ names are pruned from the walk, so the copy never takes this provider
    s, t = _pair(tmp_path, {"a.py": "from _tmp_stash import thing\n", "_tmp_stash.py": "thing = 1\n"}, {})
    assert _run(s, t).returncode == 0
    r = _run(s, t, "--import-closure", "--json")
    assert r.returncode == 2, r.stdout + r.stderr
    (row,) = json.loads(r.stdout)["import_closure"]["unresolved_imports"]
    assert (row["file"], row["provider"], row["keep_row"]) == (D + "a.py", D + "_tmp_stash.py", False)


def test_kept_without_the_flag_is_refused_rather_than_ignored(tmp_path):
    s, t = _pair(tmp_path, *KEPT_PAIR)
    r = _run(s, t, "--kept", SIB)
    assert r.returncode == 1 and "--import-closure" in r.stderr


def test_an_unparseable_copied_file_fails_only_with_the_flag(tmp_path):
    s, t = _pair(tmp_path, {"d.py": "def (:\n"}, {})
    assert _run(s, t).returncode == 0
    r = _run(s, t, "--import-closure", "--json")
    assert r.returncode == 2, r.stdout + r.stderr
    (row,) = json.loads(r.stdout)["import_closure"]["unparseable_files"]
    assert row["file"] == D + "d.py"
    h = _run(s, t, "--import-closure")
    assert D + "d.py" in h.stdout and "does not parse" in h.stdout and h.returncode == 2


def test_test_files_are_not_judged(tmp_path):
    # the same unresolved import as the _tmp_ test above, but in a test file: out of scope
    s, t = _pair(tmp_path, {"tests/test_x.py": "from _tmp_stash import thing\n", "_tmp_stash.py": "thing = 1\n"}, {})
    r = _run(s, t, "--import-closure", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    ic = json.loads(r.stdout)["import_closure"]
    assert ic["ok"] and ic["taken_count"] == 0


def test_the_wrapper_refuses_an_unknown_flag(tmp_path):
    s, t = _pair(tmp_path, *KEPT_PAIR)
    r = _run(s, t, "--import-closer")
    assert r.returncode != 0 and "unrecognized arguments" in r.stderr


def test_the_flag_fails_loud_when_the_check_module_is_absent(tmp_path):
    # an older release's script dir has no promotion_import_closure.py: the flag must stop the
    # run, never pass because the check could not be imported
    s, t = _pair(tmp_path, *KEPT_PAIR)
    code = ("import runpy, sys; sys.modules['promotion_import_closure'] = None; "
            f"runpy.run_path({str(SCRIPTS / 'promotion-preflight.py')!r}, run_name='__main__')")
    r = subprocess.run([sys.executable, "-c", code, "--source", str(s), "--target", str(t), "--import-closure", "--allow-non-git"],
                       capture_output=True, text=True)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "--import-closure needs promotion_import_closure.py" in r.stderr
