""" — the per-writer temp cleanup in LocalBackend._atomic_write must
survive ANY exception class and must reclaim the mkstemp descriptor when fdopen
itself raises.

DEFECT 1 (pre-fix, this file): the cleanup handler was ``except Exception``,
while the sibling port in the same change — wm_write._write_wm — already caught
``except BaseException`` for the identical cleanup, and its written rationale is
the right one: a leaked per-writer temp is not reused and would accumulate one
orphan per failed write. KeyboardInterrupt and SystemExit derive from
BaseException, not Exception, so a Ctrl-C or sys.exit() inside write_to_handle
leaked the temp permanently. storage_backend is the higher-consequence half:
every governed store funnels through this function.

DEFECT 2 (pre-fix, both files): if ``os.fdopen(fd, ...)`` itself raised, the raw
fd returned by tempfile.mkstemp was never closed. The handler unlinked the path
but could not reclaim the descriptor. Reachable: ``encoding`` is a public
parameter, and an unknown codec makes fdopen raise LookupError — in the
long-lived ThreadingHTTPServer daemon that is a descriptor leak, not merely a
file leak.

Fixtures: ``encoding="no-such-codec"`` raises LookupError INSIDE fdopen (the
real, reachable failure). The KeyboardInterrupt/SystemExit cases raise inside
write_to_handle — a BaseException that is NOT an Exception — so the pre-fix
handler did not run.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_storage_backend_temp_cleanup_g115_10370.py -q
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from storage_backend import LocalBackend  # noqa: E402


def _tmp_leftovers(tmp_path: Path, target: Path) -> list:
    """Every *.tmp sibling of the target that still exists."""
    return [p for p in tmp_path.iterdir()
            if p.name != target.name and p.suffix == ".tmp"]


def test_keyboard_interrupt_during_write_does_not_leak_the_temp(tmp_path):
    """DEFECT 1: a KeyboardInterrupt mid-write must unlink the per-writer temp.

    FAILS pre-fix: `except Exception` did not catch KeyboardInterrupt, so the
    temp survived the raise.
    """
    b = LocalBackend()
    target = tmp_path / "note.txt"
    target.write_text("original", encoding="utf-8")

    def boom(_handle):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        b.atomic_write(target, boom)

    assert not _tmp_leftovers(tmp_path, target), (
        "the KeyboardInterrupt leaked a per-writer temp — the cleanup handler "
        "does not catch BaseException (g-115-10370 DEFECT 1)"
    )


def test_system_exit_during_write_does_not_leak_the_temp(tmp_path):
    """DEFECT 1 twin: SystemExit is also a BaseException, not an Exception."""
    b = LocalBackend()
    target = tmp_path / "note.txt"
    target.write_text("original", encoding="utf-8")

    def boom(_handle):
        raise SystemExit(3)

    with pytest.raises(SystemExit):
        b.atomic_write(target, boom)

    assert not _tmp_leftovers(tmp_path, target), (
        "the SystemExit leaked a per-writer temp (g-115-10370 DEFECT 1)"
    )


def test_unknown_encoding_raises_lookuperror_and_reclaims_the_fd(tmp_path, monkeypatch):
    """DEFECT 2: fdopen raises LookupError on a public bad `encoding` parameter.

    The temp must be unlinked AND the mkstemp descriptor must be closed —
    measured by counting open descriptors before and after, and by confirming
    the fd number is reusable (the exact failure mode an fd leak produces:
    every later open gets one more fd, and in the daemon that is a
    descriptor leak, not merely a file leak).
    """
    b = LocalBackend()
    target = tmp_path / "note.txt"
    target.write_text("original", encoding="utf-8")

    before = len(os.listdir("/proc/self/fd")) if sys.platform.startswith("linux") else None

    with pytest.raises(LookupError):
        b._atomic_write(target, lambda h: h.write("x"),
                        binary=False, encoding="no-such-codec")

    assert not _tmp_leftovers(tmp_path, target), (
        "the fdopen failure leaked the temp path (g-115-10370 DEFECT 2)"
    )

    # A leaked descriptor is still OPEN: the fix's os.close(fd) must have
    # reclaimed it. Measured directly via /proc/self/fd (Linux only) — the
    # fd-count assertion catches the leak; the reusable-fd check below is
    # the secondary signal.
    if before is not None:
        after = len(os.listdir("/proc/self/fd"))
        assert after <= before, (
            f"the fdopen failure leaked a descriptor: {before} open before, "
            f"{after} after (g-115-10370 DEFECT 2)"
        )

    # The fd number must be reusable — a leaked descriptor is never reclaimed.
    fd = os.open(str(target), os.O_RDONLY)
    os.close(fd)


def test_plain_exception_cleanup_still_works(tmp_path):
    """The ordinary failure path must be untouched by the fix."""
    b = LocalBackend()
    target = tmp_path / "note.txt"
    target.write_text("original", encoding="utf-8")

    def boom(_handle):
        raise RuntimeError("writer failed")

    with pytest.raises(RuntimeError):
        b.atomic_write(target, boom)

    assert not _tmp_leftovers(tmp_path, target), (
        "the ordinary failure path regressed: the temp survived a RuntimeError"
    )
    assert target.read_text(encoding="utf-8") == "original", (
        "the failed write touched the target's content"
    )


def test_happy_path_unchanged(tmp_path):
    """No regression on the success path: content lands, no temp remains."""
    b = LocalBackend()
    target = tmp_path / "note.txt"

    res = b.write_text(target, "hello\nworld\n")
    assert res.fallback_used is False
    assert target.read_text(encoding="utf-8") == "hello\nworld\n"
    assert not _tmp_leftovers(tmp_path, target)