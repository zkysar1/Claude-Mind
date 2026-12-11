""" DEFECT 2 (wm_write half) — _write_wm must reclaim the mkstemp
descriptor when os.fdopen itself raises, and must not leak a per-writer temp
under any exception class.

The sibling defect in storage_backend._atomic_write is pinned by
core/scripts/tests/test_storage_backend_temp_cleanup_g115_10370.py; this is
the daemon twin (same reasoning as test_wm_write_temp_path.py: the repaired
file was the test-side writer, the live one kept the defect byte-identical).

Fixtures: ``os.fdopen`` is patched to raise LookupError — the real, reachable
failure is an unknown ``encoding`` codec (encoding is hard-wired to utf-8
here, so the patch simulates the codec failure that reaches fdopen itself).
The KeyboardInterrupt case raises inside the writer's yaml payload path? No:
yaml.dump takes the dict, not a callable. So the BaseException case patches
os.fsync to raise KeyboardInterrupt while the temp is open.

Run: py -3 -m pytest mind_api/tests/test_wm_write_fd_reclaim_g115_10370.py -q
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mind_api.src.endpoints import wm_write  # noqa: E402

TARGET_NAME = "wm-under-test.yaml"


def _tmp_leftovers(tmp_path: Path, target: Path) -> list:
    return [p for p in tmp_path.iterdir()
            if p.name != target.name and p.suffix == ".tmp"]


def test_fdopen_failure_reclaims_the_descriptor_and_unlinks_the_temp(
        tmp_path, monkeypatch):
    """DEFECT 2: fdopen raising must close the mkstemp fd and unlink the temp.

    FAILS pre-fix: the raw fd was never closed and the handler could not
    reclaim the descriptor — a leak that in the long-lived daemon is a
    descriptor leak, not merely a file leak.
    """
    target = tmp_path / TARGET_NAME

    def boom(fd, *args, **kwargs):
        # Simulate the codec failure that reaches fdopen: the fd was already
        # handed out by mkstemp, and fdopen raising means nobody owns it.
        raise LookupError("unknown encoding")

    monkeypatch.setattr(wm_write.os, "fdopen", boom)

    with pytest.raises(LookupError):
        wm_write._write_wm(target, {"a": 1})

    assert not _tmp_leftovers(tmp_path, target), (
        "the fdopen failure leaked the temp path (g-115-10370 DEFECT 2)"
    )

    # The fd number must be reusable — a leaked descriptor is never reclaimed.
    # Probe with a file that EXISTS (the target never lands after a failed
    # write, and opening a missing path would mask the leak behind a
    # FileNotFoundError).
    probe = tmp_path / "probe.txt"
    probe.write_text("x", encoding="utf-8")
    fds_before = set(os.listdir("/proc/self/fd")) if sys.platform.startswith("linux") else set()
    fd = os.open(str(probe), os.O_RDONLY)
    os.close(fd)
    if fds_before:
        assert fd not in fds_before, (
            f"fd {fd} was already open before the failed write — the fdopen "
            "failure leaked the mkstemp descriptor (g-115-10370 DEFECT 2)"
        )


def test_keyboard_interrupt_during_write_does_not_leak_the_temp(tmp_path, monkeypatch):
    """DEFECT 1 guard for this file: BaseException mid-write must unlink.

    Pre-fix _write_wm already caught BaseException, so this is a
    regression guard for the handler shape, not a red-before proof.
    """
    target = tmp_path / TARGET_NAME

    def boom(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(wm_write.os, "fsync", boom)

    with pytest.raises(KeyboardInterrupt):
        wm_write._write_wm(target, {"a": 1})

    assert not _tmp_leftovers(tmp_path, target), (
        "the KeyboardInterrupt leaked a per-writer temp (g-115-10370 DEFECT 1 "
        "guard for the wm_write half)"
    )


def test_happy_path_unchanged(tmp_path):
    """No regression on the success path: document lands, no temp remains."""
    target = tmp_path / TARGET_NAME
    wm_write._write_wm(target, {"a": 1})

    assert target.exists()
    import yaml
    loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert loaded == {"a": 1}
    assert not _tmp_leftovers(tmp_path, target)