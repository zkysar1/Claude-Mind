""" — _atomic_write_local must not publish 0600 files.

``tempfile.mkstemp`` creates files with mode 0600. The own-cloud backend's
``_atomic_write_local`` published those 0600 files over the local mirror,
making them unreadable to Windows (Access denied on kit .ps1 helpers,
world audit-reports/g-387-82/run-20261207/README.md lines 51-54).

Fix: keep an existing target's mode, else the umask default (0o666 & ~umask),
before the replace — the same pattern storage_backend._atomic_write uses
(rb-4790, core/scripts/storage_backend.py lines 670-709).

Three assertions:
1. A new file gets the umask default, not 0600.
2. A rewrite of an existing file keeps that file's mode.
3. The only_over mirror-sig path still works (no regression on that gate).
"""
import os
import stat
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

boto3 = pytest.importorskip("boto3")

import owncloud_backend  # noqa: E402
from owncloud_backend import _atomic_write_local  # noqa: E402


def _umask_default():
    """Compute 0o666 & ~umask without permanently changing the process umask."""
    current = os.umask(0)
    os.umask(current)
    return 0o666 & ~current


def test_new_file_gets_umask_default_not_0600(tmp_path):
    target = tmp_path / "sub" / "new-file.yaml"
    _atomic_write_local(target, b"hello: world\n")
    actual = stat.S_IMODE(os.stat(target).st_mode)
    expected = _umask_default()
    assert actual == expected, (
        f"new file mode {actual:#o} != umask default {expected:#o} "
        f"(mkstemp 0600 would be {0o600:#o})")
    assert actual != 0o600, "new file published with 0600 — g-378-17622 regression"


def test_rewrite_of_existing_file_keeps_its_mode(tmp_path):
    target = tmp_path / "existing.yaml"
    target.write_bytes(b"original\n")
    target.chmod(0o644)
    _atomic_write_local(target, b"replaced\n")
    actual = stat.S_IMODE(os.stat(target).st_mode)
    assert actual == 0o644, (
        f"rewrite changed mode to {actual:#o}; expected 0o644 preserved")


def test_only_over_mirror_sig_path_still_works(tmp_path):
    """The  only_over gate must not regress.

    When only_over is a _mirror_sig value, _atomic_write_local publishes only
    while the file at target still carries that signature. After a prior write,
    the signature changed, so a second call with the old sig must return False
    and leave the file alone.
    """
    target = tmp_path / "gated.yaml"
    # First write: no target, so only_over=None (absent) matches.
    sig_none = None  # _mirror_sig returns None for absent file
    assert _atomic_write_local(target, b"first\n", only_over=sig_none) is True
    assert target.read_bytes() == b"first\n"
    # Second write with only_over=None (absent) must fail — file now exists.
    assert _atomic_write_local(target, b"second\n", only_over=sig_none) is False
    assert target.read_bytes() == b"first\n", "only_over gate did not protect the file"
    # Mode of the surviving file is the umask default (first write created it).
    actual = stat.S_IMODE(os.stat(target).st_mode)
    expected = _umask_default()
    assert actual == expected, (
        f"only_over path published wrong mode {actual:#o} != {expected:#o}")


def test_no_tmp_residue_after_mode_fix(tmp_path):
    """The chmod must not leave the tmp file around on success."""
    target = tmp_path / "clean.yaml"
    _atomic_write_local(target, b"data\n")
    leftovers = [p for p in target.parent.iterdir() if p.name != target.name]
    assert leftovers == [], f"tmp residue left behind: {leftovers}"