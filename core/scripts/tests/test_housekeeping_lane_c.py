"""Lane C - the recursive census of every agent's temp/, read from folder listings alone.

The census asked the system about every file and folder a second time (an os.stat after the listing). On a Windows
box whose agents held 2.8 million temp files a tick spent 8 to 47 minutes of one core on it, for a row that decides
nothing. These tests pin that the listing counts what the careful walk counts, that no file is asked about again, and
that neither this census nor lane L goes through a folder link into files that are not in temp/ at all.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HK = _load("housekeeping_tick_lane_c", "housekeeping-tick.py")


def _folder_link(link: Path, target: Path) -> None:
    """The folder link of this system: a junction on Windows (no special right needed), a symlink elsewhere."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.fixture
def temp(tmp_path):
    """agents/agent-a/temp with files at three depths, an empty folder and an empty file."""
    temp = tmp_path / "agents" / "agent-a" / "temp"
    (temp / "scratch" / "sid" / "deep").mkdir(parents=True)
    (temp / "nothing here").mkdir()
    (temp / "loose.txt").write_bytes(b"12345")
    (temp / "scratch" / "one.bin").write_bytes(b"x" * 1000)
    (temp / "scratch" / "sid" / "empty").write_bytes(b"")
    (temp / "scratch" / "sid" / "deep" / "two.bin").write_bytes(b"y" * 70000)
    (tmp_path / "agents" / "agent-b").mkdir()  # an agent with no temp/ has no row
    return temp


def _rows(tmp_path):
    return HK.run_lane_c(agents_root_fn=lambda: tmp_path / "agents")


def test_it_counts_what_the_careful_walk_counts(tmp_path, temp):
    files, size, _newest = HK._tree_stats(temp)
    assert (files, size) == (4, 71005)
    assert _rows(tmp_path) == [{"agent": "agent-a", "files": files, "bytes": size, "depth1_files": 1, "subdirs": 2}]


def test_no_file_is_asked_about_after_the_listing(tmp_path, temp, monkeypatch):
    asked, real = [], os.stat

    def counting(path, *args, **kwargs):
        asked.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counting)
    HK._tree_stats(temp)
    assert any(str(p).endswith("two.bin") for p in asked)  # control: the careful walk does ask, and is seen asking
    del asked[:]
    assert _rows(tmp_path)[0]["files"] == 4
    assert not [p for p in asked if isinstance(p, str) and "scratch" + os.sep in p]


def test_it_stays_out_of_a_folder_link(tmp_path, temp):
    product = tmp_path / "product"
    product.mkdir()
    (product / "live.bin").write_bytes(b"z" * 999)
    _folder_link(temp / "scratch" / "linked", product)
    assert (temp / "scratch" / "linked" / "live.bin").is_file()  # control: the link leads there
    row = _rows(tmp_path)[0]
    assert (row["files"], row["bytes"]) == (4, 71005)


def test_lane_l_does_not_count_a_write_behind_a_folder_link(tmp_path, temp):
    product = tmp_path / "product"
    product.mkdir()
    (product / "live.bin").write_bytes(b"z")
    cutoff = time.time() - 3600
    assert HK._new_files(product, cutoff, time.time())[0] == 1  # control: the write is new
    _folder_link(temp / "scratch" / "linked", product)
    # The link is ONE entry, judged by its own mtime (): the 4 files and the new link. The write behind it
    # (live.bin) is still not walked.
    assert HK._new_files(temp, cutoff, time.time())[0] == 5


def test_a_file_that_goes_away_while_it_is_listed_is_left_out(tmp_path, temp, monkeypatch):
    class Gone:
        path = name = "gone"

        def is_dir(self, **_kw):
            return False

        def stat(self, **_kw):
            raise FileNotFoundError("gone")

    class Listing(list):
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    real = os.scandir
    with real(temp / "scratch") as it:
        entries = [e for e in it if e.is_file()]
    with monkeypatch.context() as patched:  # undone before the folder is cleaned up, which lists it too
        patched.setattr(os, "scandir", lambda _path: Listing([Gone(), *entries]))
        assert HK._tree_census(temp) == (1, 1000)
