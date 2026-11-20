"""vocab-sync-guard.sh splits --mirror at the LAST colon ().

A drive-letter repo root (C:/...) holds a colon of its own. The first-colon split read it as the root "C", took the
sibling-absent branch, and the run printed checked=0 skipped=N drifted=0 and exited 0: the guard passed while comparing
nothing. A directory whose own name holds a colon reproduces the same parse on POSIX, so no Windows box is needed.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from _bash_helpers import BASH  # noqa: E402  (rb-1472: bin-first, clean-PATH-safe)

SCRIPT = Path(__file__).resolve().parent.parent / "vocab-sync-guard.sh"
CANON = "alpha\nbeta\n"


def _run(canon: Path, *mirrors: str):
    argv = [BASH, str(SCRIPT).replace("\\", "/"), "--canonical", str(canon).replace("\\", "/")]
    for m in mirrors:
        argv += ["--mirror", m]
    return subprocess.run(argv, capture_output=True, text=True, timeout=60)


def _colon_repo(tmp: Path, body: str) -> str:
    """A sibling repo whose ROOT path holds a colon ('<tmp>/C:/sib'); returns that root with forward slashes."""
    root = tmp / "C:" / "sib"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "vocab.txt").write_text(body)
    return str(root).replace("\\", "/")


def test_colon_in_repo_root_is_checked_not_skipped(tmp_path):
    canon = tmp_path / "canon.txt"
    canon.write_text(CANON)
    root = _colon_repo(tmp_path, CANON)
    r = _run(canon, f"{root}:pkg/vocab.txt")
    assert r.returncode == 0, r.stderr
    assert "checked=1 skipped=0 drifted=0" in r.stdout, r.stdout + r.stderr


def test_colon_in_repo_root_with_one_changed_byte_reads_drift(tmp_path):
    canon = tmp_path / "canon.txt"
    canon.write_text(CANON)
    root = _colon_repo(tmp_path, "alpha\nbetA\n")
    r = _run(canon, f"{root}:pkg/vocab.txt")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "DRIFT" in r.stderr and "checked=1 skipped=0 drifted=1" in r.stdout


def test_plain_root_and_absent_sibling_behave_as_before(tmp_path):
    canon = tmp_path / "canon.txt"
    canon.write_text(CANON)
    plain = tmp_path / "plain"
    (plain / "pkg").mkdir(parents=True)
    (plain / "pkg" / "vocab.txt").write_text(CANON)
    r = _run(canon, f"{str(plain).replace(chr(92), '/')}:pkg/vocab.txt", f"{tmp_path.as_posix()}/absent:pkg/vocab.txt")
    assert r.returncode == 0, r.stderr
    assert "SKIP" in r.stderr and "checked=1 skipped=1 drifted=0" in r.stdout, r.stdout + r.stderr


def test_a_spec_with_no_relpath_is_refused_not_misread(tmp_path):
    canon = tmp_path / "canon.txt"
    canon.write_text(CANON)
    for bad in ("C:/some/dir", "nocolon", "C:/dir:", ":pkg/vocab.txt", "C:/dir:/abs"):
        r = _run(canon, bad)
        assert r.returncode == 2, (bad, r.returncode, r.stdout, r.stderr)
        assert "malformed --mirror" in r.stderr, (bad, r.stderr)
