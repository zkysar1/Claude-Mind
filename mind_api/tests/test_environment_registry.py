"""Tests for the local environment registry (, BRD environment-id-as-key).

The daemon derives its storage-backend wiring (STORAGE_BACKEND / STORAGE_S3_BUCKET
/ STORAGE_DDB_* / AWS_DEFAULT_REGION) from core/config/environments/<ENVIRONMENT_ID>.yaml
via mind_api.src.__main__._apply_environment_registry, so the operator sets ONE
value (ENVIRONMENT_ID) instead of four independently-misconfigurable env vars.

These tests exercise _apply_environment_registry directly (in-process, controlled
env). Because that function mutates os.environ via setdefault (NOT via monkeypatch),
the autouse _isolate_env fixture snapshots + restores the registry-relevant keys
around every test so no derived value leaks into the session env (conftest pins
STORAGE_BACKEND=local for the whole session — that pin is restored after each test).
"""

import os
from pathlib import Path

import pytest
import yaml

from mind_api.src.__main__ import (
    _apply_environment_registry,
    _valid_environment_ids,
)

# tests -> mind_api -> PROJECT_ROOT (same shape as __main__._project_root()).
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_DIR = PROJECT_ROOT / "core" / "config" / "environments"

_KEYS = [
    "ENVIRONMENT_ID",
    "STORAGE_BACKEND",
    "STORAGE_S3_BUCKET",
    "STORAGE_DDB_SESSIONS_TABLE",
    "STORAGE_DDB_LOCK_TABLE",
    "AWS_DEFAULT_REGION",
]


@pytest.fixture(autouse=True)
def _isolate_env():
    """Snapshot + restore the registry-relevant env vars around each test.

    _apply_environment_registry writes os.environ directly, so monkeypatch cannot
    undo it — this fixture is the isolation boundary."""
    saved = {k: os.environ.get(k) for k in _KEYS}
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _clear_derived():
    """Drop every derived storage var so setdefault starts from a clean slate."""
    for k in _KEYS[1:]:  # all except ENVIRONMENT_ID
        os.environ.pop(k, None)


_OWN_CLOUD = {
    "environment_id": "example-cloud",
    "backend": "own-cloud",
    "bucket": "example-bucket",
    "sessions_table": "example-sessions-table",
    "lock_table": "example-lock-table",
    "region": "us-east-2",
}


@pytest.fixture
def synthetic_root(tmp_path):
    """A project root whose registry holds one synthetic own-cloud entry.

    The tests below pin the key -> env-var MAPPING, so no deployment's real resource names are read:
    they hold in any checkout, including a destination whose copy of the origin's entry has had its
    resource names removed (g-115-13016)."""
    d = tmp_path / "core" / "config" / "environments"
    d.mkdir(parents=True)
    (d / "example-cloud.yaml").write_text(yaml.safe_dump(_OWN_CLOUD), encoding="utf-8")
    return tmp_path


def test_registry_derives_storage_from_env_id_when_unset(synthetic_root):
    """Outcome 3: ENVIRONMENT_ID=<id> + no STORAGE_* -> own-cloud wiring
    is derived entirely from the registry."""
    _clear_derived()
    os.environ["ENVIRONMENT_ID"] = "example-cloud"
    _apply_environment_registry(synthetic_root)
    assert os.environ["STORAGE_BACKEND"] == "own-cloud"
    assert os.environ["STORAGE_S3_BUCKET"] == _OWN_CLOUD["bucket"]
    assert os.environ["STORAGE_DDB_SESSIONS_TABLE"] == _OWN_CLOUD["sessions_table"]
    assert os.environ["STORAGE_DDB_LOCK_TABLE"] == _OWN_CLOUD["lock_table"]
    assert os.environ["AWS_DEFAULT_REGION"] == _OWN_CLOUD["region"]


def test_own_cloud_entry_without_its_resource_names_refuses_startup(synthetic_root):
    """A destination keeps the origin's entry with the resource names removed. Starting a daemon AS that
    id must refuse loudly (the daemon never runs half-wired); every other id is unaffected."""
    entry = synthetic_root / "core" / "config" / "environments" / "example-cloud.yaml"
    data = yaml.safe_load(entry.read_text(encoding="utf-8"))
    for key in ("bucket", "sessions_table", "lock_table"):
        data.pop(key)
    entry.write_text(yaml.safe_dump(data), encoding="utf-8")
    _clear_derived()
    os.environ["ENVIRONMENT_ID"] = "example-cloud"
    with pytest.raises(RuntimeError) as exc:
        _apply_environment_registry(synthetic_root)
    assert "bucket" in str(exc.value) and "lock_table" in str(exc.value)


def test_unknown_environment_id_refuses_startup():
    """Outcome 4: an ENVIRONMENT_ID with no registry file fails loud and names
    the valid ids (no silent state-mixing)."""
    _clear_derived()
    os.environ["ENVIRONMENT_ID"] = "does-not-exist-zzz"
    with pytest.raises(RuntimeError) as exc:
        _apply_environment_registry(PROJECT_ROOT)
    msg = str(exc.value)
    assert "does-not-exist-zzz" in msg
    for vid in ("ayoai-mind", "claude-mind", "local", "zds-mind"):
        assert vid in msg, f"valid id {vid} not listed in refusal message"


def test_unregistered_id_with_explicit_local_backend_warns_and_continues(capsys):
    """A deployment that pins STORAGE_BACKEND=local explicitly (a hosted
    per-customer workspace whose ENVIRONMENT_ID is its own product id) must not
    be refused: local storage cannot mix state across environments, so the
    fail-loud rule has nothing to protect. One WARNING on stderr, no raise, and
    no cloud keys invented."""
    _clear_derived()
    os.environ["ENVIRONMENT_ID"] = "does-not-exist-zzz"
    os.environ["STORAGE_BACKEND"] = "local"
    _apply_environment_registry(PROJECT_ROOT)  # must not raise
    assert os.environ["STORAGE_BACKEND"] == "local"
    assert os.environ.get("STORAGE_S3_BUCKET") is None
    assert os.environ.get("STORAGE_DDB_LOCK_TABLE") is None
    err = capsys.readouterr().err
    assert "WARNING" in err
    assert "does-not-exist-zzz" in err


def test_unregistered_id_with_own_cloud_backend_still_refuses():
    """The fail-open above is scoped to an EXPLICIT local backend. With
    own-cloud set (or unset, covered by test_unknown_environment_id_refuses_startup)
    an unknown id still refuses startup -- that is the state-mixing case."""
    _clear_derived()
    os.environ["ENVIRONMENT_ID"] = "does-not-exist-zzz"
    os.environ["STORAGE_BACKEND"] = "own-cloud"
    with pytest.raises(RuntimeError) as exc:
        _apply_environment_registry(PROJECT_ROOT)
    assert "does-not-exist-zzz" in str(exc.value)


def test_deprecation_warning_and_legacy_precedence(capsys, synthetic_root):
    """Outcome 5: a legacy STORAGE_* set alongside the registry emits a
    DEPRECATION warning; setdefault keeps the explicit legacy value winning so
    promotion never changes a downstream env's running behavior."""
    _clear_derived()
    os.environ["ENVIRONMENT_ID"] = "example-cloud"
    os.environ["STORAGE_S3_BUCKET"] = "operator-override-bucket"
    _apply_environment_registry(synthetic_root)
    # setdefault: the explicit legacy value wins over the registry value.
    assert os.environ["STORAGE_S3_BUCKET"] == "operator-override-bucket"
    # keys NOT explicitly set are still derived from the registry.
    assert os.environ["STORAGE_BACKEND"] == "own-cloud"
    err = capsys.readouterr().err
    assert "DEPRECATION" in err
    assert "STORAGE_S3_BUCKET" in err


def test_no_environment_id_is_noop():
    """Backward-compat: ENVIRONMENT_ID unset -> no-op. Legacy N-var mode (and the
    hermetic test suite, which sets no ENVIRONMENT_ID) is fully preserved."""
    _clear_derived()
    os.environ.pop("ENVIRONMENT_ID", None)
    _apply_environment_registry(PROJECT_ROOT)  # must not raise
    assert os.environ.get("STORAGE_BACKEND") is None
    assert os.environ.get("STORAGE_S3_BUCKET") is None


def test_all_registry_files_present_and_parse():
    """Outcome 1: registry files committed for the 4 named environments, each a
    well-formed mapping whose environment_id matches its filename stem."""
    ids = _valid_environment_ids(PROJECT_ROOT)
    for expected in ("ayoai-mind", "claude-mind", "local", "zds-mind"):
        assert expected in ids, f"{expected}.yaml registry file missing"
    for stem in ids:
        data = yaml.safe_load((ENV_DIR / f"{stem}.yaml").read_text(encoding="utf-8"))
        assert isinstance(data, dict), f"{stem}.yaml is not a mapping"
        assert data.get("environment_id") == stem
        assert "backend" in data, f"{stem}.yaml missing backend"


def test_local_env_id_derives_local_backend():
    """ENVIRONMENT_ID=local -> STORAGE_BACKEND=local, and no cloud keys are
    invented (a local-files env needs no bucket / DDB tables / region)."""
    _clear_derived()
    os.environ["ENVIRONMENT_ID"] = "local"
    _apply_environment_registry(PROJECT_ROOT)
    assert os.environ["STORAGE_BACKEND"] == "local"
    assert os.environ.get("STORAGE_S3_BUCKET") is None
    assert os.environ.get("STORAGE_DDB_SESSIONS_TABLE") is None
