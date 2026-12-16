"""Pins for ``owncloud-store-enumerate.py copy``'s same-store refusal
(g-374-1877, from g-374-1208 residual clause 5).

The defect these tests pin: ``--dest-endpoint`` became optional (commit
35db60f17c, parser default None = the incumbent store), so
``copy --bucket B --prefix P`` with neither ``--dest-endpoint`` nor
``--dest-prefix`` resolves source and destination to the SAME store and keys.
Every object then skips (the dest HEAD finds the source object itself,
d_size == size, ``same`` is True), the summary reads copied 0 / skipped N, and
the tool exits 0 — "archive complete" with nothing copied. Measured at runtime
(bravo, g-001-12 run 162, 2026-11-12) on an in-memory store as both sides:
rc 0, scanned 2, copied 0, skipped 2, no upload; the multipart branch skips
as well. ``diff --deep`` already refuses the sibling case (guard-4592); this
is the copy twin.

The fix: cmd_copy exits 2 with a FATAL when the resolved source and
destination endpoints are equal (None and "" alike — both mean the incumbent
store), src_bucket equals dst_bucket, and no --dest-prefix is given. With
--dest-prefix the keys remap, so the same-bucket archive case stays legal;
the restore leg and the DR argv (transcripts_dr_copy.py passes
--source-endpoint, --dest-endpoint and --dest-bucket) differ in endpoint or
bucket and keep working.

The fakes stand in for ``_build_backend``; which store a fake represents is
decided by the (endpoint, bucket) pair in force at construction time —
endpoint via STORAGE_S3_ENDPOINT_URL, bucket via the --bucket argument —
exactly the mechanism the tool uses to target a side.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPT_DIR / "owncloud-store-enumerate.py"
SRC_URL = "http://src.test:9000"
SRC_PREFIX = "p/"
SRC_KEY = "p/small"
SRC_BYTES = b"hello"


@pytest.fixture(scope="module")
def mod():
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    spec = importlib.util.spec_from_file_location("_ose_copy_under_test", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class _NotFound(Exception):
    """The shape _dest_state reads to treat a key as absent."""

    response = {"Error": {"Code": "404"}}


class _FakeS3:
    """One store: an object map plus the call record the tests assert on."""

    def __init__(self, objects: dict[str, bytes]):
        self.objects = dict(objects)
        self.uploads: list[tuple[str, str]] = []
        self.reads: list[tuple[str, str]] = []

    def get_paginator(self, name):  # noqa: N803 -  signature
        objects = self.objects

        class _Page:
            def paginate(self, Bucket, Prefix):
                for k in sorted(objects):
                    if k.startswith(Prefix):
                        yield {"Contents": [{
                            "Key": k,
                            "Size": len(objects[k]),
                            "ETag": '"%s"' % hashlib.md5(objects[k]).hexdigest(),
                        }]}
        return _Page()

    def head_object(self, Bucket, Key):  # noqa: N803
        if Key not in self.objects:
            raise _NotFound()
        return {"ContentLength": len(self.objects[Key]),
                "ETag": '"%s"' % hashlib.md5(self.objects[Key]).hexdigest()}

    def get_object(self, Bucket, Key):  # noqa: N803
        self.reads.append((Bucket, Key))
        return {"Body": io.BytesIO(self.objects[Key])}

    def upload_fileobj(self, body, Bucket, Key, ExtraArgs=None):  # noqa: N803
        data = body.read() if hasattr(body, "read") else bytes(body)
        self.objects[Key] = data
        self.uploads.append((Bucket, Key))


class _FakeBackend:
    def __init__(self, s3):
        self.s3 = s3
        self.env_id = "e1"

    def _customer_prefix(self):
        return "cp/"


def _wire(monkeypatch, mod, stores: dict[tuple, _FakeS3]):
    """Route _build_backend to the fake for whichever (endpoint, bucket) is
    in force; an unlisted pair is a test bug, so it raises rather than
    silently serving the wrong store."""
    built: list[tuple] = []

    def fake_build(bucket, region):
        ep = os.environ.get("STORAGE_S3_ENDPOINT_URL")
        built.append((ep, bucket))
        if (ep, bucket) not in stores:
            raise AssertionError(f"no fake store for endpoint={ep!r} bucket={bucket!r}")
        return _FakeBackend(stores[(ep, bucket)])

    monkeypatch.setattr(mod, "_build_backend", fake_build)
    return built


def _run(monkeypatch, capsys, mod, argv: list[str]) -> tuple[int, dict, str]:
    monkeypatch.setattr(sys, "argv", ["owncloud-store-enumerate.py", *argv])
    monkeypatch.delenv("STORAGE_S3_ENDPOINT_URL", raising=False)
    rc = mod.main()
    out, err = capsys.readouterr()
    return rc, (json.loads(out) if out.strip() else {}), err


def test_a_copy_whose_sides_resolves_to_the_same_store_is_refused(
        monkeypatch, capsys, mod):
    """The defect case: no dest flags at all. It must exit 2 BEFORE any
    backend is built (the old behaviour built both, skipped every object and
    exited 0)."""
    src = _FakeS3({SRC_KEY: SRC_BYTES})
    built = _wire(monkeypatch, mod, {(None, "b"): src})
    rc, rep, err = _run(monkeypatch, capsys, mod,
                        ["copy", "--bucket", "b", "--prefix", SRC_PREFIX])
    assert rc == 2
    assert "same store" in err and "no --dest-prefix" in err
    assert built == []          # refused before touching any store
    assert src.uploads == []    # and nothing moved


def test_an_empty_string_endpoint_resolves_alike_and_is_refused(
        monkeypatch, capsys, mod):
    """``--dest-endpoint ""`` always could reach the no-op (it was the
    explicit form before 35db60f17c made None the default). None and "" are
    the same store: the refusal must fire for both spellings."""
    src = _FakeS3({SRC_KEY: SRC_BYTES})
    built = _wire(monkeypatch, mod, {(None, "b"): src})
    rc, rep, err = _run(monkeypatch, capsys, mod,
                        ["copy", "--bucket", "b", "--prefix", SRC_PREFIX,
                         "--dest-endpoint", ""])
    assert rc == 2
    assert "same store" in err
    assert built == []


def test_a_same_bucket_archive_with_dest_prefix_still_copies(
        monkeypatch, capsys, mod):
    """The control the refusal must NOT break: with --dest-prefix the keys
    remap, so a same-store archive is a real move (P+rel, not the source
    key) and exits 0."""
    src = _FakeS3({SRC_KEY: SRC_BYTES})
    _wire(monkeypatch, mod, {(None, "b"): src})
    rc, rep, err = _run(monkeypatch, capsys, mod,
                        ["copy", "--bucket", "b", "--prefix", SRC_PREFIX,
                         "--dest-prefix", "A/"])
    assert rc == 0, err
    assert rep["copied"] == 1 and rep["skipped_already_present"] == 0
    assert src.uploads == [("b", "A/small")]


def test_a_differing_dest_bucket_still_copies(
        monkeypatch, capsys, mod):
    """The other control: endpoints both incumbent, but the bucket differs —
    two stores, a real copy. The DR argv's shape (--dest-bucket differs)."""
    src = _FakeS3({SRC_KEY: SRC_BYTES})
    dst = _FakeS3({})
    _wire(monkeypatch, mod, {(None, "b"): src, (None, "d"): dst})
    rc, rep, err = _run(monkeypatch, capsys, mod,
                        ["copy", "--bucket", "b", "--prefix", SRC_PREFIX,
                         "--dest-bucket", "d"])
    assert rc == 0, err
    assert rep["copied"] == 1 and rep["skipped_already_present"] == 0
    assert dst.uploads == [("d", SRC_KEY)]


def test_a_differing_dest_endpoint_still_copies(
        monkeypatch, capsys, mod):
    """The restore leg's shape: source through its own endpoint, destination
    through another (or none). The refusal keys on EQUAL resolved endpoints,
    so this proceeds."""
    src = _FakeS3({SRC_KEY: SRC_BYTES})
    dst = _FakeS3({})
    _wire(monkeypatch, mod, {(SRC_URL, "b"): src, (None, "b"): dst})
    rc, rep, err = _run(monkeypatch, capsys, mod,
                        ["copy", "--bucket", "b", "--prefix", SRC_PREFIX,
                         "--source-endpoint", SRC_URL])
    assert rc == 0, err
    assert rep["copied"] == 1 and rep["skipped_already_present"] == 0
    assert dst.uploads == [("b", SRC_KEY)]

@pytest.mark.parametrize("dest_url", [SRC_URL, SRC_URL + "/"])
def test_two_equal_explicit_endpoints_are_refused(
        monkeypatch, capsys, mod, dest_url):
    """``--source-endpoint U --dest-endpoint U`` with one bucket is the same
    store, exactly as passing neither is: every object would skip and the copy
    would exit 0 having moved nothing. The refusal compared only the absence
    of both flags, so this shape got past it (research finding 2026-12-09
    evening #3). Endpoints compare normalized, as ``diff --deep`` does: a
    trailing slash names the same store."""
    src = _FakeS3({SRC_KEY: SRC_BYTES})
    built = _wire(monkeypatch, mod, {(SRC_URL, "b"): src,
                                     (SRC_URL + "/", "b"): src})
    rc, rep, err = _run(monkeypatch, capsys, mod,
                        ["copy", "--bucket", "b", "--prefix", SRC_PREFIX,
                         "--source-endpoint", SRC_URL,
                         "--dest-endpoint", dest_url])
    assert rc == 2, (rc, rep, err)
    assert "same store" in err and SRC_URL in err
    assert built == []
    assert src.uploads == []


@pytest.mark.parametrize("source_url,dest_url", [
    (SRC_URL, "HTTP://SRC.TEST:9000"),
    ("https://s3.example.com", "https://S3.EXAMPLE.COM"),
    ("https://s3.example.com", "https://s3.example.com:443"),
    ("http://s3.example.com/", "http://s3.example.com:80"),
])
def test_equal_endpoints_in_other_spellings_are_refused(
        monkeypatch, capsys, mod, source_url, dest_url):
    """Scheme and host case and the scheme's default port do not change the
    store, so these pairs are the same store too and the copy must refuse
    before building a backend (research desk review, 2026-12-11)."""
    built = _wire(monkeypatch, mod, {})
    rc, rep, err = _run(monkeypatch, capsys, mod,
                        ["copy", "--bucket", "b", "--prefix", SRC_PREFIX,
                         "--source-endpoint", source_url,
                         "--dest-endpoint", dest_url])
    assert rc == 2, (rc, rep, err)
    assert "same store" in err
    assert built == []


def test_norm_endpoint_keeps_what_names_a_different_store(mod):
    n = mod._norm_endpoint
    assert n(None) == n("") == ""
    assert n("https://s3.example.com:8443") != n("https://s3.example.com")
    assert n("http://s3.example.com") != n("https://s3.example.com")
    assert n("https://s3.example.com/Bucket") != n("https://s3.example.com/bucket")
