"""replace_with_retry on Windows: a held target is rescued ().

os.replace fails with WinError 5 while ANY handle to the target is open. After
such a failure replace_with_retry now tries a POSIX-semantics rename, which wins
whenever every holder opened the target with FILE_SHARE_DELETE. Three layers:

  A. branch logic, on every platform. The nt branch is forced with a
     module-level `os` shim and a fake syscall wrapper (rb-12761), so the Linux
     suite executes code it could otherwise never reach. Includes the native
     control: a non-Windows platform never asks for the rescue.
  B. the Win32 wrapper's call sequence against a stub kernel32, and the
     FILE_RENAME_INFO buffer layout. Pins the constants and that the handle is
     closed on every path.
  C. real handles, Windows only (skipped elsewhere). The syscall semantics
     cannot be exercised below this layer; run this file on a Windows box and
     record `hostname` and `uname -r` with the result.

Run: py -3 -m pytest core/scripts/tests/test_replace_with_retry_held_target.py -q
"""
import contextlib
import ctypes
import os
import shutil
import struct
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import storage_backend as sb  # noqa: E402
from _long_path import long_path  # noqa: E402
from storage_backend import replace_with_retry  # noqa: E402

# The real function objects, captured before any test patches `os`.
_REAL_REPLACE = os.replace
_REAL_OS = os

windows_only = pytest.mark.skipif(
    os.name != "nt", reason="needs real Windows handle semantics")


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------

class _NtOs:
    """storage_backend's view of `os` with name == 'nt' (rb-12761). Everything
    else is read from the real module at call time, so a patched os.replace is
    seen. Patching os.name itself would break pathlib (measured in rb-12761)."""
    name = "nt"

    def __getattr__(self, attr):
        return getattr(_REAL_OS, attr)


@pytest.fixture
def nt(monkeypatch):
    """storage_backend sees os.name == 'nt' and never really sleeps."""
    monkeypatch.setattr(sb, "os", _NtOs())
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)


class _Refusal(OSError):
    """What _nt_posix_rename raises when Windows says no. A class of its own, so a
    test can tell it from the PermissionError that os.replace raised."""


class _Held:
    """Stands in for os.replace against a held target: raises PermissionError
    on every call, or on the first `fail_times` calls and then really replaces."""

    def __init__(self, fail_times=None):
        self.fail_times = fail_times
        self.calls = 0

    def __call__(self, src, dst):
        self.calls += 1
        if self.fail_times is None or self.calls <= self.fail_times:
            raise PermissionError(13, "held by another handle")
        return _REAL_REPLACE(src, dst)


class _FakeRename:
    """Stands in for _nt_posix_rename. `plan` has one entry per call: None means
    the rename really happens, an exception instance means it is raised. Once
    the plan runs out every further call raises `then`."""

    def __init__(self, plan=(), then=None):
        self.plan = list(plan)
        self.then = then
        self.calls = []

    def __call__(self, src, dst):
        self.calls.append((src, dst))
        step = self.plan.pop(0) if self.plan else self.then
        if isinstance(step, BaseException):
            raise step
        _REAL_REPLACE(src, dst)  # the Windows rename, played by the host rename


def _pair(tmp_path, name="store.jsonl", old="old\n", new="new\n"):
    dst = tmp_path / name
    src = tmp_path / (name + ".tmp")
    dst.write_text(old, encoding="utf-8")
    src.write_text(new, encoding="utf-8")
    return src, dst


# ---------------------------------------------------------------------------
# A. branch logic
# ---------------------------------------------------------------------------

@pytest.mark.skipif(os.name == "nt", reason="control for the non-Windows path")
def test_native_posix_never_asks_for_the_rescue(tmp_path, monkeypatch):
    src, dst = _pair(tmp_path)
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)
    rename = _FakeRename(then=AssertionError("rescue asked on a non-Windows host"))
    monkeypatch.setattr(sb, "_nt_posix_rename", rename)
    monkeypatch.setattr(os, "replace", _Held(fail_times=2))
    out = replace_with_retry(src, dst, max_retries=4)
    assert out.ok and out.retry_count == 2
    assert type(out.last_err) is PermissionError
    assert rename.calls == []
    assert dst.read_text(encoding="utf-8") == "new\n"


def test_uncontended_nt_replace_never_asks_for_the_rescue(tmp_path, nt,
                                                          monkeypatch):
    """The common path pays nothing: the rescue runs only after a failure."""
    src, dst = _pair(tmp_path)
    rename = _FakeRename(then=AssertionError("rescue asked with no holder"))
    monkeypatch.setattr(sb, "_nt_posix_rename", rename)
    out = replace_with_retry(src, dst)
    assert out.ok and out.retry_count == 0 and out.last_err is None
    assert rename.calls == []
    assert dst.read_text(encoding="utf-8") == "new\n"


@pytest.mark.parametrize("retry_on", [(OSError,), (PermissionError,)])
def test_held_target_is_rescued_on_the_first_attempt(tmp_path, nt, monkeypatch,
                                                     retry_on):
    src, dst = _pair(tmp_path)
    replace = _Held()
    rename = _FakeRename(plan=[None])
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(sb, "_nt_posix_rename", rename)
    out = replace_with_retry(src, dst, retry_on=retry_on)
    assert out.ok is True
    assert out.retry_count == 0
    assert out.last_err is None
    assert replace.calls == 1
    assert rename.calls == [(str(src), str(dst))]
    assert dst.read_text(encoding="utf-8") == "new\n"
    assert not src.exists()


def test_refused_rescue_keeps_os_replaces_error_and_the_retry_schedule(
        tmp_path, nt, monkeypatch, capsys):
    src, dst = _pair(tmp_path)
    replace = _Held()
    rename = _FakeRename(then=_Refusal(32, "sharing violation"))
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(sb, "_nt_posix_rename", rename)
    out = replace_with_retry(src, dst, max_retries=3)
    assert out.ok is False
    assert out.retry_count == 3
    assert type(out.last_err) is PermissionError   # os.replace's, not the rescue's
    assert replace.calls == 3
    assert len(rename.calls) == 3                  # one rescue per failed attempt
    assert capsys.readouterr().err.count("_atomic_write retry") == 2
    assert dst.read_text(encoding="utf-8") == "old\n"
    assert src.exists()


def test_rescue_can_win_on_a_later_attempt(tmp_path, nt, monkeypatch):
    src, dst = _pair(tmp_path)
    monkeypatch.setattr(os, "replace", _Held())
    rename = _FakeRename(plan=[_Refusal(32, "sharing violation"), None])
    monkeypatch.setattr(sb, "_nt_posix_rename", rename)
    out = replace_with_retry(src, dst, max_retries=5)
    assert out.ok is True
    assert out.retry_count == 1
    assert type(out.last_err) is PermissionError
    assert len(rename.calls) == 2
    assert dst.read_text(encoding="utf-8") == "new\n"


def test_only_a_permission_error_asks_for_the_rescue(tmp_path, nt, monkeypatch):
    src, dst = _pair(tmp_path)

    def gone(s, d):
        raise FileNotFoundError(2, "no such file")

    rename = _FakeRename(then=AssertionError("rescue asked for a missing file"))
    monkeypatch.setattr(os, "replace", gone)
    monkeypatch.setattr(sb, "_nt_posix_rename", rename)
    out = replace_with_retry(src, dst, max_retries=2)
    assert out.ok is False and out.retry_count == 2
    assert type(out.last_err) is FileNotFoundError
    assert rename.calls == []


def test_error_outside_retry_on_still_propagates_at_once(tmp_path, nt,
                                                         monkeypatch):
    src, dst = _pair(tmp_path)
    rename = _FakeRename(then=_Refusal(32, "sharing violation"))
    monkeypatch.setattr(os, "replace", _Held())
    monkeypatch.setattr(sb, "_nt_posix_rename", rename)
    with pytest.raises(PermissionError):
        replace_with_retry(src, dst, retry_on=(FileNotFoundError,))
    assert len(rename.calls) == 1


def test_a_defect_in_the_rescue_is_loud_and_never_worse_than_no_rescue(
        tmp_path, nt, monkeypatch, capsys):
    src, dst = _pair(tmp_path)
    monkeypatch.setattr(os, "replace", _Held())
    monkeypatch.setattr(sb, "_nt_posix_rename",
                        _FakeRename(then=RuntimeError("boom")))
    out = replace_with_retry(src, dst, max_retries=2)
    assert out.ok is False and out.retry_count == 2
    assert type(out.last_err) is PermissionError   # not the rescue's RuntimeError
    assert "posix-rename defect: RuntimeError: boom" in capsys.readouterr().err


class _DeadStream:
    """A stderr whose write fails, as a closed pipe or a torn-down console does."""

    def write(self, *_a, **_k):
        raise ValueError("I/O operation on closed file.")

    def flush(self):
        pass


def test_a_dead_stderr_cannot_turn_a_rescue_defect_into_a_raise(tmp_path, nt,
                                                                monkeypatch):
    """The report of a defect is the only write the dead stream sees here (one
    attempt, so no retry line follows), and without the guard its ValueError
    would replace os.replace's own error: worse than no rescue at all."""
    monkeypatch.setattr(os, "replace", _Held())
    monkeypatch.setattr(sb, "_nt_posix_rename",
                        _FakeRename(then=RuntimeError("boom")))
    monkeypatch.setattr(sys, "stderr", _DeadStream())
    src, dst = _pair(tmp_path)
    out = replace_with_retry(src, dst, max_retries=1)
    assert out.ok is False and out.retry_count == 1
    assert type(out.last_err) is PermissionError
    with pytest.raises(PermissionError):    # outside retry_on: os.replace's error
        replace_with_retry(src, dst, max_retries=1, retry_on=(FileNotFoundError,))


def test_local_backend_write_under_a_held_target_stays_atomic(tmp_path, nt,
                                                              monkeypatch):
    """The incident's consequence: before the rescue this write burned ~17 s of
    retries and then fell back to the in-place rewrite."""
    p = tmp_path / "data.txt"
    p.write_text("old\n", encoding="utf-8")
    monkeypatch.setattr(os, "replace", _Held())
    monkeypatch.setattr(sb, "_nt_posix_rename", _FakeRename(plan=[None]))
    res = sb.LocalBackend().write_text(p, "new\n")
    assert res.fallback_used is False
    assert res.retry_count == 0
    assert p.read_text(encoding="utf-8") == "new\n"
    assert list(tmp_path.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# B. the Win32 wrapper, against a stub kernel32
# ---------------------------------------------------------------------------

def _unpack(buf):
    """(flags, root, name_length, name_offset, name) read back from a buffer the
    way the C struct lays it out: Flags, RootDirectory (pointer-aligned),
    FileNameLength, then the name."""
    psize = struct.calcsize("P")
    off_root = psize                # Flags is 4 bytes, padded to pointer size
    off_len = off_root + psize
    off_name = off_len + 4
    flags = struct.unpack_from("@I", buf, 0)[0]
    root = int.from_bytes(buf[off_root:off_root + psize], sys.byteorder)
    length = struct.unpack_from("@I", buf, off_len)[0]
    name = buf[off_name:off_name + length].decode("utf-16-le", "surrogatepass")
    return flags, root, length, off_name, name


def test_rename_info_buffer_layout():
    name = "C:\\data\\store.jsonl"
    buf = sb._rename_info_ex(name)
    flags, root, length, off_name, got = _unpack(buf)
    assert flags == 3                       # replace-if-exists | POSIX semantics
    assert root == 0                        # NULL: the name must be absolute
    assert length == 2 * len(name)          # BYTES, no terminator
    assert got == name
    # The C struct puts the name at byte 20 in a 64-bit process, 12 in a 32-bit.
    assert off_name == (20 if struct.calcsize("P") == 8 else 12)
    # Exactly sizeof(FILE_RENAME_INFO) + FileNameLength, the size a C caller
    # passes: the fields through the one-unit FileName[1], rounded up to pointer
    # alignment (24 / 16 bytes), plus the name. What follows the name is the
    # terminator and that padding, all NUL.
    psize = struct.calcsize("P")
    assert len(buf) == -(-(off_name + 2) // psize) * psize + length
    assert buf[off_name + length:] == b"\0" * 4


def test_rename_info_buffer_counts_utf16_units_not_characters():
    name = "C:\\d\\caf\u00e9-\U0001F600.jsonl"      # one astral char = 2 units
    buf = sb._rename_info_ex(name)
    _, _, length, _, got = _unpack(buf)
    assert length == len(name.encode("utf-16-le")) == 2 * (len(name) + 1)
    assert got == name
    lone = "C:\\d\\x\ud800.jsonl"                    # a lone surrogate must not raise
    assert _unpack(sb._rename_info_ex(lone))[4] == lone


class _StubK32:
    """kernel32 stand-in: records each call, returns what the test configured."""

    def __init__(self, handle=0x1234, set_info_result=1):
        self.handle = handle
        self.set_info_result = set_info_result
        self.calls = []

    def CreateFileW(self, *args):
        self.calls.append(("CreateFileW", args))
        return self.handle

    def SetFileInformationByHandle(self, *args):
        self.calls.append(("SetFileInformationByHandle", args))
        return self.set_info_result

    def CloseHandle(self, *args):
        self.calls.append(("CloseHandle", args))
        return 1

    def names(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def stub_k32(monkeypatch):
    stub = _StubK32()
    monkeypatch.setattr(sb, "_win32", lambda: stub)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 32, raising=False)
    monkeypatch.setattr(ctypes, "WinError",
                        lambda code=None, descr=None: OSError(code, "stub"),
                        raising=False)
    return stub


def test_wrapper_call_sequence_and_arguments(tmp_path, stub_k32):
    src, dst = tmp_path / "a.tmp", tmp_path / "a"
    assert sb._nt_posix_rename(str(src), str(dst)) is None
    assert stub_k32.names() == ["CreateFileW", "SetFileInformationByHandle",
                                "CloseHandle"]
    # path, access (DELETE | FILE_READ_ATTRIBUTES), share (read|write|delete),
    # security attributes, OPEN_EXISTING, (BACKUP_SEMANTICS | OPEN_REPARSE_POINT),
    # template
    assert stub_k32.calls[0][1] == (str(src), 0x10000 | 0x80, 7, None, 3,
                                    0x02000000 | 0x00200000, None)
    expected = sb._rename_info_ex(os.path.abspath(str(dst)))
    assert stub_k32.calls[1][1] == (stub_k32.handle, 22, expected, len(expected))
    assert stub_k32.calls[2][1] == (stub_k32.handle,)


def test_wrapper_closes_the_handle_when_windows_refuses(tmp_path, stub_k32):
    stub_k32.set_info_result = 0
    with pytest.raises(OSError):
        sb._nt_posix_rename(str(tmp_path / "a.tmp"), str(tmp_path / "a"))
    assert stub_k32.names() == ["CreateFileW", "SetFileInformationByHandle",
                                "CloseHandle"]


def test_wrapper_hands_windows_an_absolute_name(tmp_path, stub_k32, monkeypatch):
    """RootDirectory is NULL, so a relative destination must be made absolute."""
    monkeypatch.chdir(tmp_path)
    rel = os.path.join("sub", "a")
    sb._nt_posix_rename("a.tmp", rel)
    name = _unpack(stub_k32.calls[1][1][2])[4]
    assert os.path.isabs(name)
    assert name == os.path.abspath(rel)


@pytest.mark.parametrize("bad_handle", [sb._INVALID_HANDLE_VALUE, None, 0])
def test_wrapper_stops_when_the_source_cannot_be_opened(tmp_path, stub_k32,
                                                        bad_handle):
    stub_k32.handle = bad_handle
    with pytest.raises(OSError):
        sb._nt_posix_rename(str(tmp_path / "a.tmp"), str(tmp_path / "a"))
    assert stub_k32.names() == ["CreateFileW"]     # nothing to rename, nothing to close


# ---------------------------------------------------------------------------
# C. real handles (Windows only)
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _share_all_holder(path):
    """Hold `path` open with GENERIC_READ and share read|write|delete, the shape
    of an orphaned grep or a `tail -f`. The holder lives in this thread, so there
    is no helper thread or process that could die and turn a test vacuous."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ptr, dword = ctypes.c_void_p, ctypes.c_uint32
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, dword, dword, ptr, dword,
                                dword, ptr]
    k32.CreateFileW.restype = ptr
    k32.CloseHandle.argtypes = [ptr]
    invalid = (1 << (8 * struct.calcsize("P"))) - 1
    handle = k32.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x80, None)
    assert handle not in (None, 0, invalid), ctypes.get_last_error()
    try:
        yield
    finally:
        k32.CloseHandle(handle)


class _SpyRename:
    """Wraps the real _nt_posix_rename and records how each call ended: None when
    it renamed, the exception when it raised. A replace that succeeds looks the
    same whichever path did it, so the Windows tests below install this to prove
    WHICH one did, and that a refusal was Windows's and not a defect's."""

    def __init__(self):
        self.real = sb._nt_posix_rename
        self.ended = []

    def __call__(self, src, dst):
        try:
            self.real(src, dst)
        except BaseException as e:
            self.ended.append(e)
            raise
        self.ended.append(None)


@windows_only
@pytest.mark.parametrize("name", ["store.jsonl", "st\u00f6re \u20ac.jsonl"])
def test_share_all_holder_no_longer_blocks_the_replace(tmp_path, monkeypatch,
                                                       name):
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)
    spy = _SpyRename()
    monkeypatch.setattr(sb, "_nt_posix_rename", spy)
    src, dst = _pair(tmp_path, name=name)
    probe = tmp_path / "probe.tmp"
    probe.write_text("probe\n", encoding="utf-8")
    with _share_all_holder(dst):
        # Precondition: the holder really blocks the plain call. Without it
        # nothing below proves the rescue did anything.
        with pytest.raises(PermissionError):
            _REAL_REPLACE(str(probe), str(dst))
        out = replace_with_retry(src, dst, max_retries=3)
    assert out.ok is True and out.retry_count == 0 and out.last_err is None
    assert spy.ended == [None]      # the rescue renamed it, once, after os.replace failed
    assert dst.read_text(encoding="utf-8") == "new\n"
    assert not src.exists()


@windows_only
def test_relative_paths_are_made_absolute_for_the_rename(tmp_path, monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)
    spy = _SpyRename()
    monkeypatch.setattr(sb, "_nt_posix_rename", spy)
    src, dst = _pair(tmp_path)
    monkeypatch.chdir(tmp_path)
    with _share_all_holder(dst):
        with pytest.raises(PermissionError):   # the holder blocks the plain call
            _REAL_REPLACE(src.name, dst.name)
        out = replace_with_retry(src.name, dst.name, max_retries=3)
    assert out.ok is True and out.retry_count == 0
    assert spy.ended == [None]
    assert dst.read_text(encoding="utf-8") == "new\n"


@windows_only
def test_share_all_holder_with_a_long_path_destination(tmp_path, monkeypatch):
    """The own-cloud mirror writers hand replace_with_retry long_path() names, a
    `\\\\?\\`-prefixed path from 240 characters up, and a tmp sibling 13 characters
    longer than the target. The rename must accept that spelling too."""
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)
    spy = _SpyRename()
    monkeypatch.setattr(sb, "_nt_posix_rename", spy)
    first = tmp_path / ("d" * 40)
    deep = first
    while len(str(deep / "store.jsonl.XXXXXXXX.tmp")) < 262:    # past MAX_PATH
        deep = deep / ("d" * 40)
    try:
        long_path(deep).mkdir(parents=True)
        dst = long_path(deep / "store.jsonl")
        src = long_path(deep / "store.jsonl.XXXXXXXX.tmp")
        assert str(dst).startswith("\\\\?\\")      # long_path really prefixed it
        dst.write_text("old\n", encoding="utf-8")
        src.write_text("new\n", encoding="utf-8")
        with _share_all_holder(dst):
            with pytest.raises(PermissionError):   # the holder blocks the plain call
                _REAL_REPLACE(str(src), str(dst))
            out = replace_with_retry(src, dst, max_retries=3)
        assert out.ok is True and out.retry_count == 0
        assert spy.ended == [None]
        assert dst.read_text(encoding="utf-8") == "new\n"
    finally:
        # Too deep for a plain rmtree (and for pytest's own cleanup) on a box
        # without long-path support, so remove it through the prefixed spelling.
        shutil.rmtree("\\\\?\\" + os.path.abspath(first), ignore_errors=True)


@windows_only
def test_python_open_holder_is_the_documented_boundary(tmp_path, monkeypatch):
    """A holder opened by Python's plain open() shares no delete access, so it
    blocks the rescue too; the retries run and the call fails as it always did."""
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)
    spy = _SpyRename()
    monkeypatch.setattr(sb, "_nt_posix_rename", spy)
    src, dst = _pair(tmp_path)
    with open(dst, "rb"):
        out = replace_with_retry(src, dst, max_retries=2)
    assert out.ok is False and out.retry_count == 2
    assert isinstance(out.last_err, PermissionError)
    # The rescue ran on both attempts and Windows refused it with a sharing
    # violation. That is the boundary, not a defect: a defect is not an OSError.
    assert len(spy.ended) == 2
    assert all(isinstance(e, OSError) and e.winerror == 32 for e in spy.ended), \
        spy.ended
    assert dst.read_text(encoding="utf-8") == "old\n"


@windows_only
def test_unsupported_api_leaves_os_replace_as_the_only_path(tmp_path,
                                                            monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(sb, "_nt_posix_rename",
                        _FakeRename(then=_Refusal(87, "not supported here")))
    src, dst = _pair(tmp_path)
    with _share_all_holder(dst):
        held = replace_with_retry(src, dst, max_retries=2)
    assert held.ok is False and held.retry_count == 2
    assert isinstance(held.last_err, PermissionError)
    free = replace_with_retry(src, dst, max_retries=2)     # holder gone
    assert free.ok is True and free.retry_count == 0
    assert dst.read_text(encoding="utf-8") == "new\n"
