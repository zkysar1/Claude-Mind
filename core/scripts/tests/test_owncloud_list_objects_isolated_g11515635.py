"""list_objects_isolated (): the pull sweep's per-child listing.

The pull sweep used to walk its world root as ONE flat paginated listing. One page that
exhausted its boto retries raised out of the walk and the whole root was dropped, including
the children that sort after the slow page. list_objects_isolated splits the root with one
Delimiter listing and walks each top-level child on its own, so a failing page costs its
child.

moto-free on purpose: FakeS3 below answers ListObjectsV2 the way the method relies on it
(lexicographic order, Delimiter rollup into CommonPrefixes, MaxKeys paging over Contents plus
CommonPrefixes, continuation tokens), so these run on a box without moto. A fake proves the
isolation LOGIC. Whether the real store answers a Delimiter listing the same way is a separate
claim (guard-919), measured live against the store and recorded on g-115-15635.
"""
import hashlib
import sys
from pathlib import Path

import pytest

# core/scripts on sys.path so owncloud_backend resolves (the sibling owncloud tests do the same).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

botocore_exc = pytest.importorskip("botocore.exceptions")
ClientError = botocore_exc.ClientError
ReadTimeoutError = botocore_exc.ReadTimeoutError

BUCKET = "zds-data"
ENV_ID = "ayoai-mind"

# Two root-level objects and four children. audit-reports holds three keys (two pages at
# page_size=2); .composite is the backend-private child the sweep prunes.
TREE = {
    "aspirations.jsonl": b"a",
    "zeta.yaml": b"z",
    "board/general.jsonl": b"bb",
    "board/sub/deep.md": b"ccc",
    "audit-reports/g-1/x.md": b"dddd",
    "audit-reports/g-1/y.md": b"eeeee",
    "audit-reports/g-2/z.md": b"f",
    ".composite/aspirations.jsonl/asp-1/0.abc.jsonl": b"seg0",
    ".composite/aspirations.jsonl/asp-1/1.def.jsonl": b"seg1",
    "knowledge/n1.md": b"n1",
}


class FakeS3:
    """ListObjectsV2 over an in-memory key set. fail(kw, page_keys) runs once a page is
    computed and may return an exception to raise: it sees the page's Contents keys, so a test
    can say "the page that holds THIS key never answers" and the same physical fault hits a flat
    walk and a per-child walk alike."""

    def __init__(self, page_size=2):
        self.keys = {}
        self.page_size = page_size
        self.calls = []
        self.fail = None

    def list_objects_v2(self, **kw):
        self.calls.append(dict(kw))
        prefix, delim = kw.get("Prefix", ""), kw.get("Delimiter")
        entries, seen = [], set()
        for k in sorted(self.keys):
            if not k.startswith(prefix):
                continue
            rest = k[len(prefix):]
            if delim and delim in rest:
                p = prefix + rest.split(delim)[0] + delim
                if p not in seen:
                    seen.add(p)
                    entries.append(("prefix", p))
            else:
                entries.append(("key", k))
        start = int(kw["ContinuationToken"]) if kw.get("ContinuationToken") else 0
        page = entries[start:start + self.page_size]
        page_keys = [k for kind, k in page if kind == "key"]
        if self.fail is not None:
            exc = self.fail(kw, page_keys)
            if exc is not None:
                raise exc
        resp = {"Contents": [{"Key": k, "Size": len(self.keys[k]),
                              "ETag": '"' + hashlib.md5(self.keys[k]).hexdigest() + '"'}
                             for k in page_keys],
                "CommonPrefixes": [{"Prefix": p} for kind, p in page if kind == "prefix"],
                "IsTruncated": start + self.page_size < len(entries)}
        if resp["IsTruncated"]:
            resp["NextContinuationToken"] = str(start + self.page_size)
        return resp


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch, tmp_path):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))


@pytest.fixture
def store(tmp_path):
    """(backend, s3, world): an OwnCloudBackend over a FakeS3 holding TREE, page_size=2."""
    from owncloud_backend import OwnCloudBackend
    s3 = FakeS3(page_size=2)
    world = tmp_path / "world"
    world.mkdir()
    be = OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table="locks", sessions_table="sessions",
        root_map=[(world, "world")], machine_id="m1", region="us-east-2",
        s3=s3, ddb=object())
    for rel, body in TREE.items():
        s3.keys[be._s3_key(world / rel)] = body
    return be, s3, world


def _timeout():
    return ReadTimeoutError(endpoint_url="http://store.invalid/bucket")


def _page_holding(*fragments):
    """A fail hook: the page that holds a key containing any fragment never answers."""
    def fail(_kw, page_keys):
        if any(f in k for f in fragments for k in page_keys):
            return _timeout()
        return None
    return fail


def _rels(rows):
    return sorted(r[0] for r in rows)


def test_isolated_rows_equal_the_flat_walk(store):
    """Same (rel, etag, size) rows as list_objects, whatever the order: the sweep must see
    exactly the objects it saw before, only walked differently."""
    be, _s3, world = store
    objs, failures = be.list_objects_isolated(world)
    assert failures == []
    assert sorted(objs) == sorted(be.list_objects(world))
    assert _rels(objs) == sorted(TREE)


def test_isolated_never_walks_the_root_flat(store):
    """One Delimiter listing splits the root; every other request is scoped to ONE child, so a
    slow page can only ever sit inside one child's walk."""
    be, s3, world = store
    be.list_objects_isolated(world)
    assert s3.calls[0].get("Delimiter") == "/"
    root_prefix = s3.calls[0]["Prefix"]
    walks = [c for c in s3.calls if not c.get("Delimiter")]
    assert walks, "no child was walked"
    for c in walks:
        assert c["Prefix"].startswith(root_prefix) and c["Prefix"] != root_prefix
        assert c["Prefix"].endswith("/")
    assert {c["Prefix"][len(root_prefix):] for c in walks} == {
        ".composite/", "audit-reports/", "board/", "knowledge/"}


def test_isolated_skip_dir_never_requests_the_pruned_child(store):
    """skip_dir prunes a child BEFORE it is listed: the pull sweep passes its walk-exclusion
    predicate so .composite/ (about a quarter of the world listing) is never requested."""
    be, s3, world = store
    objs, failures = be.list_objects_isolated(world, skip_dir=lambda n: n == ".composite")
    assert failures == []
    assert _rels(objs) == sorted(k for k in TREE if not k.startswith(".composite/"))
    assert not [c for c in s3.calls if ".composite" in c["Prefix"]]


def test_isolated_failed_child_costs_only_that_child(store):
    """THE DEFECT: the page holding audit-reports/g-2/z.md never answers. The flat walk raises
    and loses every child; the isolated walk names audit-reports, keeps the rows that child
    listed before its failing page, and returns every other child whole."""
    be, s3, world = store
    s3.fail = _page_holding("audit-reports/g-2/z.md")
    with pytest.raises(ReadTimeoutError):
        be.list_objects(world)
    objs, failures = be.list_objects_isolated(world)
    assert [name for name, _exc in failures] == ["audit-reports"]
    assert isinstance(failures[0][1], ReadTimeoutError)
    assert _rels(objs) == sorted(k for k in TREE if k != "audit-reports/g-2/z.md")


def test_isolated_child_failing_on_its_first_page_keeps_nothing_of_it(store):
    be, s3, world = store
    s3.fail = _page_holding("audit-reports/g-1/x.md")
    objs, failures = be.list_objects_isolated(world)
    assert [name for name, _exc in failures] == ["audit-reports"]
    assert _rels(objs) == sorted(k for k in TREE if not k.startswith("audit-reports/"))


def test_isolated_every_failing_child_is_named(store):
    """Two children fail; both are named, in listing order, and the rest still list."""
    be, s3, world = store
    s3.fail = _page_holding("audit-reports/g-2/z.md", "board/sub/deep.md")
    objs, failures = be.list_objects_isolated(world)
    assert [name for name, _exc in failures] == ["audit-reports", "board"]
    assert _rels(objs) == sorted(k for k in TREE
                                 if k != "audit-reports/g-2/z.md" and not k.startswith("board/"))


def test_isolated_split_failure_raises(store):
    """Nothing is known without the split listing: its failure raises, as list_objects'
    would, and the sweep records the root."""
    be, s3, world = store
    s3.fail = lambda kw, _keys: _timeout() if kw.get("Delimiter") else None
    with pytest.raises(ReadTimeoutError):
        be.list_objects_isolated(world)


@pytest.mark.parametrize("where", ["split", "child"])
def test_isolated_permission_gap_raises_and_is_not_isolated(store, where):
    """A permission gap is a loud, distinct failure everywhere (, rb-2775): isolating it
    as one child's error would let a caller that ignores the failures list swallow it."""
    from owncloud_backend import OwnCloudPermissionError
    be, s3, world = store
    denied = ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "ListObjectsV2")
    if where == "split":
        s3.fail = lambda kw, _keys: denied if kw.get("Delimiter") else None
    else:
        s3.fail = lambda _kw, keys: denied if any(k.startswith(be._s3_key(world / "knowledge"))
                                                  for k in keys) else None
    with pytest.raises(OwnCloudPermissionError):
        be.list_objects_isolated(world)
