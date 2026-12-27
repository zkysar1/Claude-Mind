"""`env-read.sh has <KEY>` exits 1 when the key is missing or empty.

Callers read the exit code, not the printed word: `credential-defer-recheck.py`
clears a credential defer on exit 0, boot's user goals use
`command: "bash core/scripts/env-read.sh has {KEY}"` as their command_check, and
`core/config/conventions/secrets.md` documents "exit 0 = present". Commit
2c6ed230f1 (g-115-16295, 2026-12-18) added the registry fallback to `cmd_has`
and dropped its `sys.exit(1)`, so a missing key printed "false" and still
exited 0. These tests pin both exits through `cmd_has` itself, with
`.env.local` and the registry patched, so nothing real is read.
"""
import argparse
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import env  # noqa: E402


def _run(monkeypatch, capsys, local, registry=""):
    monkeypatch.setattr(env, "parse_local", lambda: dict(local))
    monkeypatch.setattr(env, "_registry_env_value", lambda key: registry)
    with pytest.raises(SystemExit) as exc:
        env.cmd_has(argparse.Namespace(key="SOME_KEY"))
    return exc.value.code, capsys.readouterr().out.strip()


def test_missing_key_exits_1(monkeypatch, capsys):
    assert _run(monkeypatch, capsys, {}) == (1, "false")


def test_empty_value_exits_1(monkeypatch, capsys):
    assert _run(monkeypatch, capsys, {"SOME_KEY": ""}) == (1, "false")


def test_present_in_env_local_exits_0(monkeypatch, capsys):
    assert _run(monkeypatch, capsys, {"SOME_KEY": "x"}) == (0, "true")


def test_present_in_registry_only_exits_0(monkeypatch, capsys):
    assert _run(monkeypatch, capsys, {}, registry="y") == (0, "true")
