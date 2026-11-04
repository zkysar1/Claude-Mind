"""Tests for the store-shrink tripwire in OwnCloudBackend._put ().

On 2026-11-01T19:20:38Z the core team-state object went from 86,303 B to a 185 B empty
seed, and the strategic focus, the shared cadences and the recent completions were gone
for every Body for about 45 minutes. The 185 B version is byte-identical to the seed the
pre-fix test_team_state_race.py wrote over the live mirror, and the sync sweep pushed it
through mirror_put -> _put as a plain fenced PUT, which passes because the fence is
current. _put is where every writer meets the store, so it refuses a collapse of a
guarded object.

These tests replay that transition (86,303 B to the 185 B seed) and pin the edges: what
is refused, what is NOT refused (a guard that blocks everything proves nothing), and
that a refusal leaves the stored object untouched.

Hermetic and dependency-free on purpose: the backend takes injected clients, and a small
in-memory fake stands in for S3. The sibling owncloud tests use moto, which is absent
from some boxes and then skips; this file must run wherever the suite runs.
"""
import hashlib
import io
import logging
import sys
from pathlib import Path

import pytest

# core/scripts on sys.path so `import owncloud_backend` resolves (the convention of the
# sibling owncloud test modules).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

yaml = pytest.importorskip("yaml")
botocore_exc = pytest.importorskip("botocore.exceptions")
ClientError = botocore_exc.ClientError

BUCKET = "zds-data"
ENV_ID = "ayoai-mind"

# The seed the pre-fix core/scripts/tests/test_team_state_race.py wrote over the live file:
# a five-key skeleton with none of last_updated, last_updated_by, inbox_alert_backlog.
EMPTY_SEED = yaml.dump(
    {
        "strategic_focus": {"primary": None, "rationale": None, "set_by": None,
                            "set_at": None, "acknowledged_by": []},
        "active_blockers": [],
        "recent_completions": [],
        "agent_status": {},
        "critical_blockers": [],
    },
    default_flow_style=False, allow_unicode=True, sort_keys=False,
).encode("utf-8")


class FakeS3:
    """The few S3 calls _put makes on a whole-object write, with If-Match / If-None-Match
    semantics. Records every head_object call so a test can count them."""

    def __init__(self):
        self.objects = {}        # key -> (body, etag)
        self.head_calls = []
        self.put_calls = []

    @staticmethod
    def _etag(body):
        return '"' + hashlib.md5(body).hexdigest() + '"'

    @staticmethod
    def _err(code, op):
        return ClientError({"Error": {"Code": code, "Message": code}}, op)

    def seed(self, key, body):
        self.objects[key] = (body, self._etag(body))
        return self.objects[key][1]

    def head_object(self, **kw):
        self.head_calls.append(kw["Key"])
        if kw["Key"] not in self.objects:
            raise self._err("404", "HeadObject")
        body, etag = self.objects[kw["Key"]]
        return {"ETag": etag, "ContentLength": len(body)}

    def get_object(self, **kw):
        if kw["Key"] not in self.objects:
            raise self._err("NoSuchKey", "GetObject")
        body, etag = self.objects[kw["Key"]]
        return {"Body": io.BytesIO(body), "ETag": etag, "ContentLength": len(body)}

    def put_object(self, **kw):
        key, body = kw["Key"], kw["Body"]
        self.put_calls.append(key)
        if "IfNoneMatch" in kw and key in self.objects:
            raise self._err("PreconditionFailed", "PutObject")
        if "IfMatch" in kw and (key not in self.objects
                                or self.objects[key][1] != kw["IfMatch"]):
            raise self._err("PreconditionFailed", "PutObject")
        etag = self._etag(body)
        self.objects[key] = (body, etag)
        return {"ETag": etag}


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch, tmp_path):
    # _put stamps the persistent sync-manifest baseline (located via RUNTIME_DIR).
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    # The tempdir tripwire would refuse every PUT from a tmp path; the sibling tests get
    # this from the suite conftest, set here so the file also runs on its own.
    monkeypatch.setenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", "1")
    # The override must come only from the test that sets it.
    monkeypatch.delenv("MIND_ALLOW_STORE_SHRINK", raising=False)


@pytest.fixture
def s3():
    return FakeS3()


@pytest.fixture
def backend(s3, tmp_path):
    from owncloud_backend import OwnCloudBackend
    world = tmp_path / "world"
    world.mkdir()
    return OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table="locks", sessions_table="sessions",
        root_map=[(world, "world")], machine_id="m1", region="us-east-2",
        s3=s3, ddb=object())


def _yaml_of_size(n):
    """A valid YAML mapping of exactly n bytes (a key, then a comment line as padding)."""
    head = b"a: 1\n"
    assert n > len(head) + 1
    return head + b"#" * (n - len(head) - 1) + b"\n"


def _stored(s3, backend, path):
    body, etag = s3.objects[backend._s3_key(path)]
    return len(body), etag


def _core(backend, tmp_path):
    return tmp_path / "world" / "team-state.yaml"


# --- the replay of the 2026-11-01 incident ----------------------------------
def test_the_wipe_is_refused_and_the_store_is_left_untouched(backend, s3, tmp_path):
    from owncloud_backend import StoreShrinkRefused
    core = _core(backend, tmp_path)
    assert backend._rel(core) == "world/team-state.yaml"   # the name the guard is keyed on
    assert len(EMPTY_SEED) == 185                          # the incident's size
    etag = s3.seed(backend._s3_key(core), _yaml_of_size(86303))
    core.write_bytes(EMPTY_SEED)                           # the raw local write the old test made
    with pytest.raises(StoreShrinkRefused) as ei:
        backend.mirror_put(core, core.read_bytes(), expected_version=etag,
                           local_is_source=True)
    msg = str(ei.value)
    assert "world/team-state.yaml" in msg
    assert "86303 B" in msg and "185 B" in msg and "99.8% smaller" in msg
    assert "MIND_ALLOW_STORE_SHRINK" in msg               # the way out is named in the refusal
    assert _stored(s3, backend, core) == (86303, etag)     # same length AND same version
    assert s3.put_calls == []                              # nothing was sent


def test_the_refusal_is_a_runtime_error_so_an_unaware_caller_still_fails_loud():
    from owncloud_backend import StoreShrinkRefused
    assert issubclass(StoreShrinkRefused, RuntimeError)


# --- what must NOT be refused ------------------------------------------------
def test_a_modest_shrink_of_the_same_object_is_allowed(backend, s3, tmp_path):
    core = _core(backend, tmp_path)
    etag = s3.seed(backend._s3_key(core), _yaml_of_size(86303))
    backend.mirror_put(core, _yaml_of_size(40000), expected_version=etag,
                       local_is_source=True)
    assert _stored(s3, backend, core)[0] == 40000


@pytest.mark.parametrize("old,new,refused", [
    (10000, 1000, False),    # exactly 10 percent kept: allowed
    (10000, 999, True),      # one byte under: refused
    (86303, 8631, False),
    (86303, 8630, True),
    (4096, 100, True),       # at the floor: refused
    (4095, 100, False),      # under the floor: a small reset is legitimate
])
def test_the_threshold_edges(backend, s3, tmp_path, old, new, refused):
    from owncloud_backend import StoreShrinkRefused
    core = _core(backend, tmp_path)
    etag = s3.seed(backend._s3_key(core), _yaml_of_size(old))
    body = _yaml_of_size(new)
    if refused:
        with pytest.raises(StoreShrinkRefused):
            backend.mirror_put(core, body, expected_version=etag, local_is_source=True)
        assert _stored(s3, backend, core) == (old, etag)
    else:
        backend.mirror_put(core, body, expected_version=etag, local_is_source=True)
        assert _stored(s3, backend, core)[0] == new


def test_an_unguarded_object_may_shrink_and_pays_no_head(backend, s3, tmp_path):
    other = tmp_path / "world" / "other.yaml"
    etag = s3.seed(backend._s3_key(other), _yaml_of_size(86303))
    backend.mirror_put(other, EMPTY_SEED, expected_version=etag, local_is_source=True)
    assert _stored(s3, backend, other)[0] == 185
    assert s3.head_calls == []     # the guard costs an unguarded key nothing


def test_the_override_env_allows_a_deliberate_reset(backend, s3, tmp_path, monkeypatch):
    core = _core(backend, tmp_path)
    etag = s3.seed(backend._s3_key(core), _yaml_of_size(86303))
    monkeypatch.setenv("MIND_ALLOW_STORE_SHRINK", "1")
    backend.mirror_put(core, EMPTY_SEED, expected_version=etag, local_is_source=True)
    assert _stored(s3, backend, core)[0] == 185


def test_creating_the_object_is_allowed(backend, s3, tmp_path):
    core = _core(backend, tmp_path)
    backend.mirror_put(core, EMPTY_SEED, expected_version=None, local_is_source=True)
    assert _stored(s3, backend, core)[0] == 185


def test_a_stale_fence_is_not_refused_by_the_guard(backend, s3, tmp_path):
    """The remote moved since the writer's fence: the PUT 412s and takes the merge path
    (a union keeps the remote's content), so the guard has nothing to protect."""
    from owncloud_backend import ConflictError, StoreShrinkRefused
    core = _core(backend, tmp_path)
    key = backend._s3_key(core)
    stale = s3.seed(key, _yaml_of_size(86303))
    s3.seed(key, _yaml_of_size(86304))             # the remote moves on
    try:
        backend.mirror_put(core, EMPTY_SEED, expected_version=stale, local_is_source=True)
    except StoreShrinkRefused:
        pytest.fail("the guard refused a write whose fence was stale")
    except ConflictError:
        pass    # an unmerged outcome is fine here; the point is the guard stayed out


# --- the guard is a net, not a second outage ---------------------------------
def test_an_unreadable_head_fails_open_and_loud(backend, s3, tmp_path, monkeypatch, caplog):
    core = _core(backend, tmp_path)
    etag = s3.seed(backend._s3_key(core), _yaml_of_size(86303))

    def boom(**kw):
        raise ClientError({"Error": {"Code": "500", "Message": "boom"}}, "HeadObject")

    monkeypatch.setattr(s3, "head_object", boom)
    with caplog.at_level(logging.WARNING, logger="owncloud_backend"):
        backend.mirror_put(core, EMPTY_SEED, expected_version=etag, local_is_source=True)
    assert _stored(s3, backend, core)[0] == 185
    assert any("store-shrink-guard] skipped" in r.getMessage() for r in caplog.records)


def test_the_head_made_for_a_missing_fence_is_reused_not_repeated(
        backend, s3, tmp_path, monkeypatch):
    """With no fence _put already HEADs the key; the guard must read that HEAD, not make
    a second one. Uses an unregistered name so _put adopts the head ETag as the fence."""
    import owncloud_backend
    from owncloud_backend import StoreShrinkRefused
    monkeypatch.setattr(owncloud_backend, "_SHRINK_GUARDED_RELS",
                        frozenset({"world/guarded-demo.yaml"}))
    demo = tmp_path / "world" / "guarded-demo.yaml"
    s3.seed(backend._s3_key(demo), _yaml_of_size(86303))
    with pytest.raises(StoreShrinkRefused):
        backend.write_bytes(demo, EMPTY_SEED)       # fresh backend: no fence cached
    assert len(s3.head_calls) == 1
    assert _stored(s3, backend, demo)[0] == 86303


# --- the one assumption the size comparison rests on --------------------------
def test_a_guarded_object_is_stored_plain_so_its_length_compares_like_for_like():
    """The guard sets the stored ContentLength against len(body). That is a
    like-for-like comparison only while the stored bytes ARE the body: a gzip-encoded
    or composite object reports a different length (the 86,303 B and 185 B versions of
    the incident were plain). A key added to either allowlist needs a codec-aware guard,
    so this fails first. The two controls prove both predicates answer True for a store
    they do cover, so a rename that made them always False cannot pass this vacuously."""
    import _owncloud_codec as codec
    import _owncloud_composite as composite
    import owncloud_backend
    assert codec.rel_allowlisted("world/aspirations.jsonl")
    assert composite.reads_composite("world/aspirations.jsonl")
    assert owncloud_backend._SHRINK_GUARDED_RELS
    for rel in owncloud_backend._SHRINK_GUARDED_RELS:
        assert not codec.rel_allowlisted(rel), rel
        assert not composite.reads_composite(rel), rel
