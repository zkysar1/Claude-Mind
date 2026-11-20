""" — `owncloud_sync.py --file <non-absolute>` is refused, never a silent rc=0 no-op.

A relative or virtual-prefix path (`world/conventions/x.md`, `conventions/x.md`) resolved
against the CWD, matched no governed root, and exited 0 having pushed nothing (guard-5478).
Both directions are pinned: a non-absolute path exits non-zero naming the `$WORLD_PATH` form,
and an absolute path still reaches sync_file.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_sync():
    spec = importlib.util.spec_from_file_location(
        "owncloud_sync_nonabs_under_test",
        REPO_ROOT / "core" / "scripts" / "owncloud_sync.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


SYNC = _load_sync()


class _Be:
    _roots: list = []


def _run(monkeypatch, argv, calls):
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setattr(sys, "argv", ["owncloud_sync.py", *argv])
    monkeypatch.setattr(SYNC, "_require_owncloud_backend", lambda: _Be())
    monkeypatch.setattr(SYNC, "sync_file",
                        lambda be, target, **kw: calls.append(target) or 0)
    return SYNC.main()


@pytest.mark.parametrize("bad", [
    "world/conventions/x.md",
    "conventions/x.md",
    "./x.md",
    "x.md",
])
def test_non_absolute_file_is_refused_and_names_the_absolute_form(
        monkeypatch, capsys, bad):
    calls: list = []
    rc = _run(monkeypatch, ["--file", bad], calls)
    err = capsys.readouterr().err
    assert rc != 0, "a non-absolute --file must never exit 0"
    assert calls == [], "the refusal must come before any push attempt"
    assert "REFUSING --file" in err
    assert '$WORLD_PATH' in err and "_paths.sh" in err


def test_absolute_file_still_reaches_sync_file(monkeypatch, tmp_path):
    calls: list = []
    target = tmp_path / "x.md"
    rc = _run(monkeypatch, ["--file", str(target)], calls)
    assert rc == 0
    assert calls == [target]
