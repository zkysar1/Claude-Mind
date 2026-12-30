"""Tests for core/scripts/null-device-guard.sh (): the check reads a planted wrong device, repair
re-creates it, the install writes a unit that runs repair. Every case works on a scratch path, never on the
real null device. File basename starts with test_ so domain-leak-check skips it."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPT = Path(__file__).resolve().parents[1] / "null-device-guard.sh"
REAL_NULL = Path("/dev/null")  # a real 1:3 device the check can read without creating one: a container may lack CAP_MKNOD


def _can_mknod() -> bool:
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        return subprocess.run(["mknod", "-m", "666", os.path.join(d, "n"), "c", "1", "3"], capture_output=True).returncode == 0


needs_mknod = pytest.mark.skipif(not _can_mknod(), reason="this box cannot create a device node")


def _run(*args, mountinfo=None):
    env = dict(os.environ)
    if mountinfo is not None:
        env["NULL_GUARD_MOUNTINFO"] = str(mountinfo)
    return subprocess.run([BASH, SCRIPT.as_posix(), *args], capture_output=True, text=True, env=env)


def _mountinfo(tmp_path, dev, mounted):
    f = tmp_path / "mountinfo"
    line = "100 1 0:5 /null %s rw - devtmpfs udev rw\n" % dev
    f.write_text(line if mounted else "100 1 0:5 / /other rw - devtmpfs udev rw\n")
    return f


def _mknod(dev, major, minor, mode="666"):
    subprocess.run(["mknod", "-m", mode, str(dev), "c", str(major), str(minor)], check=True)


def test_a_correct_device_that_is_mounted_reads_ok(tmp_path):
    r = _run("check", "--dev", str(REAL_NULL), mountinfo=_mountinfo(tmp_path, REAL_NULL, True))
    assert r.returncode == 0 and "verdict=OK" in r.stdout


def test_a_planted_plain_file_is_reported(tmp_path):
    dev = tmp_path / "null"
    dev.write_text("not a device")
    r = _run("check", "--dev", str(dev), mountinfo=_mountinfo(tmp_path, dev, True))
    assert r.returncode == 1 and "not-a-character-device" in r.stdout


def test_a_link_to_the_real_device_and_a_wrong_device_are_each_named(tmp_path):
    link = tmp_path / "link"
    link.symlink_to(REAL_NULL)
    assert "symlink" in _run("check", "--dev", str(link), mountinfo=_mountinfo(tmp_path, link, True)).stdout
    zero = Path("/dev/zero")  # a real character device, but 1:5
    assert "wrong-device-1:5" in _run("check", "--dev", str(zero), mountinfo=_mountinfo(tmp_path, zero, True)).stdout


@needs_mknod
def test_a_wrong_mode_is_named(tmp_path):
    odd = tmp_path / "odd"
    _mknod(odd, 1, 3, "600")
    assert "mode-600" in _run("check", "--dev", str(odd), mountinfo=_mountinfo(tmp_path, odd, True)).stdout


def test_a_device_that_is_not_a_mount_point_reads_not_mounted(tmp_path):
    r = _run("check", "--dev", str(REAL_NULL), mountinfo=_mountinfo(tmp_path, REAL_NULL, False))
    assert r.returncode == 1 and "not-mounted" in r.stdout


def test_a_missing_device_is_reported(tmp_path):
    dev = tmp_path / "null"
    r = _run("check", "--dev", str(dev), mountinfo=_mountinfo(tmp_path, dev, True))
    assert r.returncode == 1 and "missing" in r.stdout


@needs_mknod
def test_repair_re_creates_a_planted_plain_file_as_the_null_device(tmp_path):
    dev = tmp_path / "null"
    dev.write_text("not a device")
    r = _run("repair", "--dev", str(dev), mountinfo=_mountinfo(tmp_path, dev, True))
    assert r.returncode == 0, r.stdout + r.stderr
    st = os.stat(dev)
    assert (os.major(st.st_rdev), os.minor(st.st_rdev)) == (1, 3) and oct(st.st_mode & 0o777) == "0o666"


def test_install_writes_a_unit_whose_start_line_runs_repair_for_the_device(tmp_path):
    r = _run("install", "--dev", "/dev/null", "--unit-dir", str(tmp_path), "--no-enable")
    assert r.returncode == 0, r.stderr
    unit = (tmp_path / "null-device-guard.service").read_text()
    assert "Type=oneshot" in unit and "null-device-guard.sh repair --dev /dev/null" in unit
    assert str(SCRIPT) in unit


def test_an_unknown_command_is_a_usage_error():
    assert _run("bogus").returncode == 2


@pytest.mark.parametrize("flag", ["--dev", "--unit-dir"])
def test_a_flag_without_its_path_is_a_usage_error(flag):
    # a bare `shift 2` here never ended the loop (guard-1224)
    r = subprocess.run([BASH, SCRIPT.as_posix(), "install", "--no-enable", flag],
                       capture_output=True, text=True, timeout=20)
    assert r.returncode == 2 and flag in r.stderr
