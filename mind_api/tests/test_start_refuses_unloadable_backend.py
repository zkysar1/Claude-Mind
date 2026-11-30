"""A daemon whose python cannot load the own-cloud backend refuses to start (2026-11-29).

Measured on a Windows box: a Python helper's bare `bash` ran mind-api-start.sh under WSL, whose
python lacked the store client. The sweep-owner start check failed open on that ImportError
("start check unavailable, starting") and the daemon started though it could not reach the store.

Pinned here:
  * off own-cloud the check is a no-op, even when the backend cannot load;
  * on own-cloud an unloadable backend is a refusal and a loadable one is not;
  * main() refuses with rc 2 BEFORE it clears or publishes a runtime file, and daemon.log says
    why, so a healthy daemon's published pair is never touched.

Nothing here imports the real backend or reaches a store: the import is blocked or stubbed through
sys.modules, and main() runs against a throwaway project root and runtime dir.
"""
from __future__ import annotations

import sys
import types

from mind_api.src import __main__ as dmain
from mind_api.src import lifecycle


def test_off_own_cloud_the_check_is_a_no_op_even_when_the_backend_cannot_load(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setitem(sys.modules, "owncloud_backend", None)  # an import of it now raises
    assert dmain._own_cloud_backend_refusal(tmp_path) is None


def test_on_own_cloud_an_unloadable_backend_refuses_and_a_loadable_one_does_not(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setitem(sys.modules, "owncloud_backend", None)
    why = dmain._own_cloud_backend_refusal(tmp_path)
    assert why and "owncloud_backend" in why
    monkeypatch.setitem(sys.modules, "owncloud_backend", types.ModuleType("owncloud_backend"))
    assert dmain._own_cloud_backend_refusal(tmp_path) is None


def test_main_refuses_before_it_touches_a_runtime_file(tmp_path, monkeypatch):
    root, rt = tmp_path / "root", tmp_path / "rt"
    root.mkdir()
    rt.mkdir()
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setenv("RUNTIME_DIR", str(rt))
    monkeypatch.delenv("MIND_API_PORT", raising=False)
    monkeypatch.setitem(sys.modules, "owncloud_backend", None)
    monkeypatch.setattr(dmain, "_project_root", lambda: root)
    for name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
        monkeypatch.setattr(dmain, name, lambda *a, **k: None)
    monkeypatch.setattr(dmain, "_unreferenced_outcome", lambda *a, **k: None)
    monkeypatch.setattr(lifecycle, "is_daemon_alive", lambda *a, **k: False)
    touched = []
    monkeypatch.setattr(lifecycle, "clear_runtime_files", lambda *a, **k: touched.append("clear"))

    def _no_server(*a, **k):
        touched.append("server")
        raise AssertionError("main() went past the refusal and built a Server")

    monkeypatch.setattr(dmain, "Server", _no_server)
    assert dmain.main([]) == 2
    assert touched == []
    assert "own-cloud-backend-unloadable" in (rt / "daemon.log").read_text(encoding="utf-8")
