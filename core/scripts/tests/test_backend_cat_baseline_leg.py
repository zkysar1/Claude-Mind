"""`backend-cat.sh head` prints the sync baseline and names which side moved ().

guard-7421 checks three copies after every own-cloud write: the store object,
the local mirror, and the sync manifest's baseline md5. `head` compared only the
first two, so the third was a hand-rolled parse of a 5-7 MB manifest, keyed by
the repo-relative path (a lookup by absolute path finds nothing). And a store
that had merely moved AHEAD of an untouched mirror read as DRIFT with the
did-not-land remedy, which pushes the stale bytes: its fence passes on the
current ETag and the newer store version is destroyed.

The baseline tells the directions apart:
  store == local == baseline       AGREE
  store == local != baseline       BASELINE-DIFFERS  (owncloud-flush.sh re-stamps)
  local == baseline, store moved   STORE-AHEAD       (nothing of yours is lost)
  store == baseline, local moved   LOCAL-AHEAD       (your write has not landed)
  neither equals the baseline      BOTH-DIVERGED     (a wedge)
The exit code still answers store vs local only (0 / 3 / 4), so the one caller
that gates on it (mirror-integrity-check.sh) reads exactly as before.

Harness: the SHIPPED heredoc, extracted from backend-cat.sh at test time and run
the way bash runs it (rb-1787, rb-4161), with a fake `storage_backend` module
ahead of core/scripts on PYTHONPATH so the store side is whatever a test sets.
Under STORAGE_BACKEND=local the file IS the store, so no real-backend run can
reach these verdicts. The fake's `_rel` derives the manifest key from the path
under the world root, and that root sits outside BC_ROOT, as an external
WORLD_PATH does: keying by a path relative to BC_ROOT raises here
(g-115-13070).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS / "backend-cat.sh"
REL = "world/audit-reports/x.json"

FAKE_BACKEND = '''
import json, os
from types import SimpleNamespace
from pathlib import Path

_CFG = json.loads(Path(os.environ["FAKE_BACKEND_CFG"]).read_text(encoding="utf-8"))


class _Fake:
    name = "own-cloud"
    env_id = "test-env-no-codec"

    def stat(self, path):
        return SimpleNamespace(version=_CFG["etag"], size=_CFG["size"],
                               mtime_ns=0, plain_md5=_CFG["plain_md5"])

    def _rel(self, path):
        # keyed under the world root, as the real backend keys it; else it raises
        return "world/" + Path(path).relative_to(_CFG["world"]).as_posix()


def get_backend():
    return _Fake()
'''


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def _heredoc() -> str:
    src = SCRIPT.read_text(encoding="utf-8")
    blocks = re.findall(r"python3 - <<'PYEOF'\n(.*?)\nPYEOF", src, re.S)
    assert len(blocks) == 1, f"expected one PYEOF heredoc in backend-cat.sh, found {len(blocks)}"
    return blocks[0]


@pytest.fixture
def box(tmp_path):
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "storage_backend.py").write_text(FAKE_BACKEND, encoding="utf-8")
    repo = tmp_path / "repo"  # BC_ROOT
    repo.mkdir()
    world = tmp_path / "external-world"  # WORLD_PATH, outside BC_ROOT
    local = world / "audit-reports" / "x.json"
    local.parent.mkdir(parents=True)
    rt = tmp_path / "rt"
    rt.mkdir()

    def run(*, store: bytes, local_bytes: bytes, baseline, exit_on_drift=True,
            etag=None, plain_md5=None, manifest_text=None, ioencoding="utf-8"):
        local.write_bytes(local_bytes)
        cfg = tmp_path / "cfg.json"
        cfg.write_text(json.dumps({"etag": etag or f'"{_md5(store)}"',
                                   "size": len(store), "world": str(world),
                                   "plain_md5": plain_md5}), encoding="utf-8")
        manifest = rt / "owncloud-sync-manifest.json"
        if manifest_text is not None:
            manifest.write_text(manifest_text, encoding="utf-8")
        else:
            entries = {} if baseline is None else {REL: {"mtime": 1, "md5": baseline}}
            manifest.write_text(json.dumps(entries), encoding="utf-8")
        env = {**os.environ,
               "BC_SUB": "head", "BC_PATH": str(local), "BC_FRESH": "1",
               "BC_EXIT_ON_DRIFT": "1" if exit_on_drift else "0",
               "BC_ROOT": str(repo), "BC_WORLD": str(world), "BC_META": "",
               "FAKE_BACKEND_CFG": str(cfg), "RUNTIME_DIR": str(rt),
               "PYTHONPATH": os.pathsep.join([str(fake), str(SCRIPTS)]),
               "PYTHONIOENCODING": ioencoding}
        return subprocess.run([sys.executable, "-"], input=_heredoc(), cwd=str(tmp_path),
                              env=env, capture_output=True, text=True, encoding="utf-8")
    return run


A, B, C = b'{"v": 1}\n', b'{"v": 2}\n', b'{"v": 3}\n'


def _baseline_line(r) -> str:
    return next(l for l in r.stdout.splitlines() if l.startswith("baseline:"))


def test_agree(box):
    r = box(store=A, local_bytes=A, baseline=_md5(A))
    assert r.returncode == 0, r.stderr
    assert _baseline_line(r) == f"baseline: md5={_md5(A)} [AGREE — store, local and baseline agree]"
    assert r.stderr == ""


def test_a_stale_baseline_is_named_while_store_and_local_agree(box):
    """The goal's positive control: a manifest md5 deliberately different from
    an otherwise agreeing store and local file. The exit code stays 0 (the
    mirror does match the store); the line and stderr name the stale stamp."""
    r = box(store=A, local_bytes=A, baseline=_md5(B))
    assert r.returncode == 0, r.stderr
    assert "[BASELINE-DIFFERS" in _baseline_line(r)
    assert f"md5={_md5(B)}" in _baseline_line(r)
    assert "owncloud-flush.sh" in r.stderr


def test_a_store_that_moved_ahead_is_not_a_write_that_did_not_land(box):
    r = box(store=B, local_bytes=A, baseline=_md5(A))
    assert r.returncode == 3, "store and local differ: the exit code is unchanged"
    assert "[STORE-AHEAD" in _baseline_line(r)
    assert "did NOT land" not in r.stderr
    assert "STORE AHEAD" in r.stderr and "Do NOT push" in r.stderr


def test_a_local_write_that_has_not_landed(box):
    r = box(store=A, local_bytes=B, baseline=_md5(A))
    assert r.returncode == 3
    assert "[LOCAL-AHEAD" in _baseline_line(r)
    assert "did NOT land" in r.stderr


def test_both_diverged(box):
    r = box(store=C, local_bytes=B, baseline=_md5(A))
    assert r.returncode == 3
    assert "[BOTH-DIVERGED" in _baseline_line(r)
    assert "did NOT land" in r.stderr and "DESTROY the peer's content" in r.stderr


def test_no_manifest_entry_keeps_the_old_drift_message(box):
    """Without a baseline the direction is unknown, so the conservative
    did-not-land remedy (which warns before any push) stays."""
    r = box(store=B, local_bytes=A, baseline=None)
    assert r.returncode == 3
    assert _baseline_line(r) == f"baseline: (no sync-manifest entry for {REL})"
    assert "did NOT land" in r.stderr


def test_an_indeterminate_store_compare_gives_no_three_way_verdict(box):
    r = box(store=A, local_bytes=A, baseline=_md5(A), etag='"abc123-4"')
    assert r.returncode == 4
    assert "three-way n/a" in _baseline_line(r)


def test_a_match_stays_a_match_on_a_stdout_that_cannot_encode_the_line(box):
    """ F10, seen live on own-cloud: under PYTHONIOENCODING=ascii the
    em dash in this line raised inside the probe's try, so a matching file
    printed 'probe failed' and exited 4. The line now escapes what the stream
    cannot carry, and the answer stays the store compare's."""
    r = box(store=A, local_bytes=A, baseline=_md5(A), ioencoding="ascii")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "[match]" in r.stdout and "probe failed" not in r.stdout
    assert "[AGREE" in _baseline_line(r)


def test_an_unreadable_manifest_never_masks_the_store_compare(box):
    r = box(store=A, local_bytes=A, baseline=None, manifest_text="{not json")
    assert r.returncode == 0, r.stderr
    assert "[match]" in r.stdout
    assert "sync manifest unreadable" in _baseline_line(r)


# A transport-encoded store: its ETag digests the stored (compressed) bytes, so
# the compare reads the plaintext md5 the writer recorded in object metadata.
ENCODED_ETAG = '"0123456789abcdef0123456789abcdef"'


@pytest.mark.parametrize("store,local_bytes,rc,local_says,verdict", [
    (A, A, 0, "[match (plaintext md5", "[AGREE"),
    (B, A, 3, "(plaintext md5)]", "[STORE-AHEAD"),
    (A, B, 3, "(plaintext md5)]", "[LOCAL-AHEAD"),
], ids=["match", "store-ahead", "local-ahead"])
def test_an_encoded_store_is_compared_by_its_plaintext_md5(
        box, store, local_bytes, rc, local_says, verdict):
    r = box(store=store, local_bytes=local_bytes, baseline=_md5(A),
            etag=ENCODED_ETAG, plain_md5=_md5(store))
    assert r.returncode == rc, r.stdout + r.stderr
    local_line = next(l for l in r.stdout.splitlines() if l.startswith("local:"))
    assert local_says in local_line, local_line
    assert verdict in _baseline_line(r)


def test_without_the_flag_the_line_prints_and_the_exit_is_zero(box):
    r = box(store=B, local_bytes=A, baseline=_md5(A), exit_on_drift=False)
    assert r.returncode == 0
    assert "[STORE-AHEAD" in _baseline_line(r)
    assert r.stderr == ""
