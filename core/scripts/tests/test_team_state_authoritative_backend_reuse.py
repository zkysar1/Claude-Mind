"""test_team_state_authoritative_backend_reuse.py — regression for .

``_team_state.load_rows_authoritative_with_provenance`` is the shard read behind the
partner_in_flight double-claim guard, so every add-goal runs it. It used to build a NEW
own-cloud backend on every call. A new instance starts with an empty in-process ETag
fence, so each shard read missed ``_refresh``'s "unchanged since our last download"
early return, took the byte-identical branch and re-stamped the persistent sync manifest
(a load and a save of a ~6 MB file, ~150 ms). Measured on the live box: 18 shards cost
2.8 s of the 3.1-3.6 s a warm partner_in_flight check took.

The fix reuses one backend per process (rb-8291: warm the skip path that exists). Reads
must return exactly what they returned, so the contracts pinned here are:
  1. ``from_env`` runs once across repeated calls.
  2. A test that replaces ``from_env`` gets a FRESH backend (the memo keys on the
     function), so hermetic stubbing elsewhere keeps working.
  3. Over a real backend on a mocked bucket, the second call re-stamps the manifest zero
     times and returns the same rows; the first call stamps. Skips without moto.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml  # noqa: E402

import _team_state as ts  # noqa: E402


class _FakeBackend:
    """Roster plus shard content by agent; the same shape the sibling tests stub."""

    def __init__(self, rows: dict):
        self._rows = rows

    def list_dir(self, path):  # noqa: ARG002 — the roster is the fixture
        return [f"{a}.yaml" for a in self._rows]

    def read_text(self, path, *, force_fresh=False):  # noqa: ARG002
        return yaml.dump(self._rows[Path(path).stem], sort_keys=False)


@pytest.fixture
def owncloud_world(monkeypatch):
    """Own-cloud selected, the overlay reader (a different consumer) stubbed out, and no
    backend memo carried in from another test."""
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setattr(ts, "_backend_rows", lambda world_dir: {})
    monkeypatch.setattr(ts, "_authoritative_be_memo", {})
    import owncloud_backend
    return owncloud_backend.OwnCloudBackend


def _in_flight_id(rows, agent):
    return (rows.get(agent) or {}).get("in_flight", {}).get("goal_id")


def test_from_env_runs_once_across_calls(owncloud_world, monkeypatch, tmp_path):
    built = []
    fake = _FakeBackend({"bravo": {"last_active": "2026-11-02T10:00:00",
                                   "in_flight": {"goal_id": "g-1", "title": "t"}}})
    monkeypatch.setattr(owncloud_world, "from_env",
                        classmethod(lambda cls: built.append(1) or fake))
    for _ in range(3):
        rows, prov = ts.load_rows_authoritative_with_provenance(tmp_path)
    assert len(built) == 1, "a backend was built per call: %d" % len(built)
    assert _in_flight_id(rows, "bravo") == "g-1"
    assert prov["by_agent"] == {"bravo": ts.PROV_AUTHORITATIVE}


def test_replacing_from_env_gets_a_fresh_backend(owncloud_world, monkeypatch, tmp_path):
    first = _FakeBackend({"bravo": {"in_flight": {"goal_id": "g-1", "title": "t"}}})
    second = _FakeBackend({"bravo": {"in_flight": {"goal_id": "g-2", "title": "t"}}})
    monkeypatch.setattr(owncloud_world, "from_env", classmethod(lambda cls: first))
    assert _in_flight_id(ts.load_rows_authoritative_with_provenance(tmp_path)[0], "bravo") == "g-1"
    monkeypatch.setattr(owncloud_world, "from_env", classmethod(lambda cls: second))
    assert _in_flight_id(ts.load_rows_authoritative_with_provenance(tmp_path)[0], "bravo") == "g-2"


def test_second_call_restamps_no_manifest(owncloud_world, monkeypatch, tmp_path):
    boto3 = pytest.importorskip("boto3")
    moto = pytest.importorskip("moto")
    region = "us-east-2"
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
              "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", region)
    # the sync manifest is located through RUNTIME_DIR; keep it off the real one
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_rt"))
    world = tmp_path / "world"
    agents = ("bravo", "echo", "zeta")

    with moto.mock_aws():
        s3 = boto3.client("s3", region_name=region)
        ddb = boto3.client("dynamodb", region_name=region)
        s3.create_bucket(Bucket="zds-data",
                         CreateBucketConfiguration={"LocationConstraint": region})
        for table, key in (("example-lock-table", "lock_key"),
                           ("example-sessions-table", "session_key")):
            ddb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST")

        def make():
            return owncloud_world(
                env_id="ayoai-mind", bucket="zds-data", lock_table="example-lock-table",
                sessions_table="example-sessions-table", cache_root=tmp_path,
                machine_id="m1", region=region, s3=s3, ddb=ddb)

        seed = make()
        for a in agents:
            seed.write_text(ts.rows_dir(world) / f"{a}.yaml", yaml.dump(
                {"last_active": "2026-11-02T10:00:00",
                 "in_flight": {"goal_id": "g-" + a, "title": "work"}}, sort_keys=False))

        # : a baseline that is already current is no longer re-stamped, and
        # the seed writes above stamped them, so the cold pass would measure zero. Start
        # it from a box with no manifest, where the stamp is needed and the counter sees it.
        (tmp_path / "_rt" / "owncloud-sync-manifest.json").unlink(missing_ok=True)
        (tmp_path / "_rt" / "owncloud-sync-manifest.journal").unlink(missing_ok=True)

        stamps = []
        real_stamp = owncloud_world._stamp_manifest_baseline

        def counting_stamp(self, *a, **k):
            stamps.append(1)
            return real_stamp(self, *a, **k)

        monkeypatch.setattr(owncloud_world, "_stamp_manifest_baseline", counting_stamp)
        # every from_env() is a brand-new instance with an empty fence, as in production
        monkeypatch.setattr(owncloud_world, "from_env", classmethod(lambda cls: make()))

        rows1, prov1 = ts.load_rows_authoritative_with_provenance(world)
        cold = len(stamps)
        rows2, prov2 = ts.load_rows_authoritative_with_provenance(world)

    assert cold >= 1, "the cold pass is expected to stamp; the measurement saw none"
    assert len(stamps) == cold, (
        "the second call re-stamped the manifest %d more time(s): the fence was cold again"
        % (len(stamps) - cold))
    assert rows1 == rows2 and prov1 == prov2
    assert {a: _in_flight_id(rows2, a) for a in agents} == {a: "g-" + a for a in agents}
    assert set(prov2["by_agent"].values()) == {ts.PROV_AUTHORITATIVE}
