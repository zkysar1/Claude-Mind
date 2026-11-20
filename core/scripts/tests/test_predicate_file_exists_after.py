""" -- file_exists_after dates a governed file by the STORE, not by its local mtime.

On an own-cloud box a mirror file's mtime is the moment THIS box pulled it. A predicate that
compares that mtime with its anchor fires early on a box that pulled the file after the anchor
(although the file was written before it) and stays silent on a box that has not pulled a file
written after it. The first two tests are the pair the goal names; each fails on the predicate as
it stood before the change (local glob, local mtime only) and passes after it.

The REAL OwnCloudBackend (its real key mapping and root map) runs over a scripted S3 client, so
every LastModified is exact and no test sleeps. moto is not required.
"""
import os
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

pytest.importorskip("boto3")
from botocore.exceptions import ClientError  # noqa: E402

import predicate as P  # noqa: E402
import storage_backend  # noqa: E402
from gates import check_schema  # noqa: E402
from owncloud_backend import OwnCloudBackend  # noqa: E402

ENV_ID = "ayoai-mind"
ANCHOR = "2026-03-10T12:00:00"
# `iso:` anchors are naive local time, exactly as resolve_after_ref reads them.
AT = datetime.fromisoformat(ANCHOR).timestamp()
# Seconds from the anchor. The skew grace is 60 s, so both sit clear of it.
BEFORE, AFTER = -3600.0, 300.0


class _FakeS3:
    """The one S3 call the predicate makes, scripted over {key: LastModified} with real prefix
    filtering. `page_size` stands in for the 1000-key page so a test can force a second page."""

    def __init__(self):
        self.objects = {}
        self.page_size = 1000
        self.error = None
        self.calls = []

    def list_objects_v2(self, **kw):
        self.calls.append(dict(kw))
        if self.error is not None:
            raise self.error
        keys = sorted(k for k in self.objects if k.startswith(kw["Prefix"]))
        start = int(kw["ContinuationToken"]) if kw.get("ContinuationToken") else 0
        page = keys[start:start + self.page_size]
        resp = {"Contents": [{"Key": k, "LastModified": self.objects[k], "Size": 1, "ETag": '"x"'}
                             for k in page],
                "IsTruncated": start + self.page_size < len(keys)}
        if resp["IsTruncated"]:
            resp["NextContinuationToken"] = str(start + self.page_size)
        return resp


@pytest.fixture
def store(tmp_path, monkeypatch):
    world = tmp_path / "world"
    world.mkdir()
    s3 = _FakeS3()
    backend = OwnCloudBackend(env_id=ENV_ID, bucket="test-bucket", lock_table="locks",
                              sessions_table="sessions", root_map=[(world, "world")],
                              machine_id="test-machine", s3=s3, ddb=object())
    monkeypatch.setattr(storage_backend, "_ACTIVE_BACKEND", backend)
    return types.SimpleNamespace(tmp=tmp_path, world=world, s3=s3)


def _put(store, rel, delta):
    """The store holds world/<rel>, written `delta` seconds from the anchor."""
    store.s3.objects[f"{ENV_ID}/world/{rel}"] = datetime.fromtimestamp(AT + delta, tz=timezone.utc)


def _local(path, delta):
    """A mirror file whose LOCAL mtime is `delta` seconds from the anchor."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    os.utime(path, (AT + delta, AT + delta))
    return path


def _check(pattern, **kw):
    return P.evaluate({"type": "file_exists_after", "id": "pc", "path": str(pattern),
                       "after_ref": f"iso:{ANCHOR}", **kw})


# --- the pair the goal names --------------------------------------------------------------

def test_written_before_the_anchor_but_pulled_after_it_is_not_fresh(store):
    _put(store, "runs/out.md", BEFORE)
    _local(store.world / "runs" / "out.md", AFTER)  # pulled after the anchor: the mirror reads newer
    r = _check(store.world / "runs" / "*.md")
    assert r.passed is False
    assert r.observed_value["fresh"] == 0 and r.observed_value["mtime_source"] == "store"


def test_written_after_the_anchor_but_not_yet_pulled_is_fresh(store):
    _put(store, "runs/out.md", AFTER)  # no local copy at all, so glob cannot see it
    r = _check(store.world / "runs" / "*.md")
    assert r.passed is True
    assert r.observed_value["matches"] == 1


# --- which clock wins ---------------------------------------------------------------------

def test_the_store_time_wins_over_an_older_local_mtime(store):
    _put(store, "runs/out.md", AFTER)
    _local(store.world / "runs" / "out.md", BEFORE)
    assert _check(store.world / "runs" / "*.md").passed is True


@pytest.mark.parametrize("delta, expected", [(AFTER, True), (BEFORE, False)])
def test_a_file_the_store_does_not_hold_keeps_its_local_mtime(store, delta, expected):
    # Written here and never pushed (or sync-excluded): it was never pulled, so its mtime is honest.
    _local(store.world / "runs" / "mine.md", delta)
    assert _check(store.world / "runs" / "*.md").passed is expected


def test_a_pattern_under_no_governed_root_never_asks_the_store(store):
    _local(store.tmp / "repo" / "gates" / "g.py", AFTER)  # no root maps it: the store never holds it
    r = _check(store.tmp / "repo" / "gates" / "*.py")
    assert r.passed is True and r.observed_value["mtime_source"] == "local"
    assert store.s3.calls == []


def test_the_local_backend_never_asks_the_store(store, monkeypatch):
    monkeypatch.setattr(storage_backend, "_ACTIVE_BACKEND", storage_backend.LocalBackend())
    _local(store.world / "runs" / "out.md", AFTER)
    r = _check(store.world / "runs" / "*.md")
    assert r.passed is True and r.observed_value["mtime_source"] == "local"
    assert store.s3.calls == []


# --- the store cannot be read -------------------------------------------------------------

def test_an_unreadable_store_fails_closed_and_stays_evaluable(store):
    store.s3.error = ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}},
                                 "ListObjectsV2")
    _local(store.world / "runs" / "out.md", AFTER)  # a fresh-looking mirror file must not rescue it
    r = _check(store.world / "runs" / "*.md")
    assert r.passed is False
    assert r.evaluable is True, "an outage is transient: evaluable=False marks a PERMANENT gate (g-115-9093)"
    assert r.reason == "store unreadable, not judged from the local mirror"
    assert "AccessDenied" in r.observed_value["error"]  # the detail rides the structured field


@pytest.mark.parametrize("message", [
    "the bucket policy is missing",
    "operation unsupported by this endpoint",
    "host is unresolvable",
    "must specify a region",
    "command not in allowlist",
])
def test_a_store_error_text_never_reaches_the_reason(store, message):
    # gates/check_schema.py substring-matches reasons for words like "missing" and
    # "unsupported" to tell a MALFORMED check from one whose work is not done. An error
    # message carrying one must not make a well-formed check read as malformed at filing
    # time (guard-3296): the detail rides observed_value.error and nothing else.
    store.s3.error = RuntimeError(message)
    check = {"type": "file_exists_after", "id": "pc", "path": str(store.world / "runs" / "*.md"),
             "after_ref": f"iso:{ANCHOR}"}
    r = P.evaluate(check)
    assert message not in r.reason and r.observed_value["error"] == f"RuntimeError: {message}"
    assert check_schema.classify(check)["verdict"] == "ok"


# --- glob parity over the store -----------------------------------------------------------

def test_a_directory_match_is_dated_by_the_newest_object_beneath_it(store):
    _put(store, "runs/fire1/a.md", BEFORE)
    _put(store, "runs/fire1/b.md", AFTER)  # the newest object under fire1
    _put(store, "runs/fire2/a.md", BEFORE)
    r = _check(store.world / "runs" / "fire*")
    assert (r.observed_value["matches"], r.observed_value["fresh"], r.passed) == (2, 1, True)


def test_every_listing_page_is_read(store):
    store.s3.page_size = 2
    for n in range(5):
        _put(store, f"runs/f{n}.md", BEFORE)
    _put(store, "runs/f9.md", AFTER)  # sorts last, so it sits on the third page
    r = _check(store.world / "runs" / "*.md")
    assert r.passed is True and r.observed_value["matches"] == 6
    assert len(store.s3.calls) == 3


def test_an_exact_path_with_no_wildcard_is_found_in_the_store(store):
    _put(store, "runs/out.md", AFTER)
    _put(store, "runs/out.md.bak", BEFORE)  # shares the prefix and is not the file
    r = _check(store.world / "runs" / "out.md")
    assert r.passed is True and r.observed_value["matches"] == 1


def test_a_leading_dot_matches_only_a_pattern_that_spells_it(store):
    _put(store, "runs/.hidden.md", AFTER)
    assert _check(store.world / "runs" / "*.md").passed is False  # glob's own rule
    assert _check(store.world / "runs" / ".*.md").passed is True


def test_min_count_counts_store_matches(store):
    _put(store, "runs/a.md", AFTER)
    _put(store, "runs/b.md", BEFORE)
    assert _check(store.world / "runs" / "*.md", min_count=1).passed is True
    assert _check(store.world / "runs" / "*.md", min_count=2).passed is False


def test_a_wildcard_in_a_middle_component_matches_only_that_depth(store):
    _put(store, "runs/fire1/cause.md", AFTER)
    _put(store, "runs/fire1/sub/cause.md", AFTER)  # one level too deep
    _put(store, "runs/other/cause.md", AFTER)  # wrong folder name
    _put(store, "runs/fire1x", AFTER)  # a FILE where the pattern wants a folder: one level too shallow
    assert _check(store.world / "runs" / "fire*" / "cause.md").observed_value["matches"] == 1


def test_a_pattern_directly_under_the_governed_root(store):
    _put(store, "top.md", AFTER)
    assert _check(store.world / "*.md").passed is True
    # The root maps to '<prefix>/.', which is no key: the listing must ask for the folder.
    assert store.s3.calls[0]["Prefix"] == f"{ENV_ID}/world/"


def test_the_listing_is_narrowed_to_the_literal_head_of_the_first_component(store):
    _put(store, "runs/fire15a/x.md", AFTER)
    _put(store, "runs/fire20/x.md", AFTER)
    r = _check(store.world / "runs" / "fire15*" / "x.md")
    assert r.observed_value["matches"] == 1
    assert store.s3.calls[0]["Prefix"] == f"{ENV_ID}/world/runs/fire15"


def test_a_folder_marker_key_is_not_a_match(store):
    _put(store, "runs/", AFTER)  # a zero-byte 'folder/' key, as the console makes one
    assert _check(store.world / "runs" / "*").passed is False
