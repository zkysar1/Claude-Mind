""": two always-reports-clear instruments say what they did not look at."""
import importlib.util
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))


def _load(name, fname):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / fname)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pull_sweep_refuses_a_root_outside_its_scope(monkeypatch):
    oc = _load("owncloud_sync_g9927", "owncloud_sync.py")
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    stats = oc.pull_sweep(object(), only_root="agents", dry_run=True)
    assert stats["refused"] and "'agents'" in stats["refused"]
    assert stats["scanned"] == 0 and stats["pulled_roots"] == []


def test_pull_sweep_refuses_on_a_local_backend_too(monkeypatch):
    oc = _load("owncloud_sync_g9927b", "owncloud_sync.py")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    assert oc.pull_sweep(object(), only_root="agents")["refused"]


def test_pull_sweep_in_scope_root_is_not_refused(monkeypatch):
    oc = _load("owncloud_sync_g9927c", "owncloud_sync.py")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    stats = oc.pull_sweep(object(), only_root="meta")
    assert not stats.get("refused") and stats["skipped"] == "local backend (no-op)"


def test_mirror_health_healthy_names_its_blind_spot():
    mh = _load("mirror_health_g9927", "mirror_health.py")
    v = mh.classify({}, 1.0)
    assert v["verdict"] == "healthy"
    assert "peer-advanced file is not observed" in v["reason"]
