"""The conftest's `_paths` identity pin (_pin_paths_identity in conftest.py).

Some test files drop `_paths` from sys.modules and leave a fresh copy behind. A file that
runs later and patches the `_paths` it imported at collection then patches a stale object,
while the code under test reads the fresh one through a deferred import and sees the real
paths (guard-1415). The file is green alone and red in a longer run.

The child run below loads the real conftest as a plugin over small files in that order: one
drops the module, two have the shape (one binds the module under another name), and the last
checks that the copy the first one left is back. Without the pin the two files with the
shape are red.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent

_FILES = {
    "test_a_drops_the_module.py": '''import sys


def test_drops_it_and_leaves_a_fresh_copy():
    old = sys.modules.pop("_paths")
    import _paths
    assert _paths is not old
    sys.left_by_a = _paths
''',
    "test_b_binds_at_import.py": '''import _paths


def _reads_late():
    from _paths import WORLD_DIR
    return WORLD_DIR


def test_the_patch_reaches_a_deferred_read(monkeypatch, tmp_path):
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path)
    assert _reads_late() == tmp_path
''',
    "test_c_binds_under_another_name.py": '''import _paths as _paths_for_sink


def _reads_late():
    from _paths import WORLD_DIR
    return WORLD_DIR


def test_the_patch_reaches_a_deferred_read(monkeypatch, tmp_path):
    monkeypatch.setattr(_paths_for_sink, "WORLD_DIR", tmp_path)
    assert _reads_late() == tmp_path
''',
    "test_d_finds_the_copy_again.py": '''import sys


def test_the_pin_put_back_what_it_found():
    assert sys.modules["_paths"] is sys.left_by_a
''',
}


def test_a_file_that_patches_its_own_paths_import_is_not_cut_off_by_an_earlier_file(tmp_path):
    for name, body in _FILES.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS")}
    env["PYTHONPATH"] = os.pathsep.join([str(TESTS), str(TESTS.parent)])
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "conftest", "-p", "no:cacheprovider", "-q", "-rA",
         "--rootdir", str(tmp_path), *sorted(_FILES)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-1000:]
    assert run.stdout.count("PASSED ") == len(_FILES), run.stdout[-3000:]
