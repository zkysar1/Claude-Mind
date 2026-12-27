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


# --- Several keys in one call: `has A B` (notify-user Step 1) ----------------
# One line per key, "<KEY>: true|false|unknown (<reason>)"; exit 0 only when
# every key is true, 1 when any is false, else 2 when any is unknown. The
# single-key cases above go through the same cmd_has with no `more`.

def _run_many(monkeypatch, capsys, local, registry=None, keys=("A", "B")):
    registry = registry or {}
    monkeypatch.setattr(env, "parse_local", local if callable(local) else (lambda: dict(local)))
    monkeypatch.setattr(env, "_registry_lookup", lambda key: registry.get(key, ("", None)))
    with pytest.raises(SystemExit) as exc:
        env.cmd_has(argparse.Namespace(key=keys[0], more=list(keys[1:])))
    return exc.value.code, capsys.readouterr().out.splitlines()


def test_two_keys_present_exit_0(monkeypatch, capsys):
    assert _run_many(monkeypatch, capsys, {"A": "x", "B": "y"}) == (0, ["A: true", "B: true"])


def test_two_keys_one_missing_exit_1(monkeypatch, capsys):
    assert _run_many(monkeypatch, capsys, {"A": "x", "B": ""}) == (1, ["A: true", "B: false"])


def test_two_keys_registry_supplies_one_exit_0(monkeypatch, capsys):
    code, out = _run_many(monkeypatch, capsys, {"A": "x"}, registry={"B": ("v", None)})
    assert (code, out) == (0, ["A: true", "B: true"])


def test_unreadable_registry_is_unknown_not_false_exit_2(monkeypatch, capsys):
    code, out = _run_many(monkeypatch, capsys, {"A": "x"},
                          registry={"B": ("", "registry e.yaml unreadable: OSError")})
    assert (code, out) == (2, ["A: true", "B: unknown (registry e.yaml unreadable: OSError)"])


def test_false_outranks_unknown_exit_1(monkeypatch, capsys):
    code, out = _run_many(monkeypatch, capsys, {}, registry={"A": ("", "boom")})
    assert (code, out) == (1, ["A: unknown (boom)", "B: false"])


def test_unreadable_env_local_is_unknown_unless_registry_has_it(monkeypatch, capsys):
    def broken():
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")
    code, out = _run_many(monkeypatch, capsys, broken, registry={"A": ("v", None)})
    assert code == 2
    assert out == ["A: true", "B: unknown (.env.local unreadable: UnicodeDecodeError)"]


def test_several_keys_never_print_a_value(monkeypatch, capsys):
    secret = "s3cr3t-value-xyz"
    _, out = _run_many(monkeypatch, capsys, {"A": secret}, registry={"B": (secret, None)})
    assert secret not in "\n".join(out)


def test_one_key_unreadable_registry_still_prints_false_exit_1(monkeypatch, capsys):
    # Single-key output is unchanged: no "unknown" line, a failed registry read
    # is still "false" with exit 1, as before this change.
    monkeypatch.setattr(env, "parse_local", lambda: {})
    monkeypatch.setattr(env, "_registry_lookup", lambda key: ("", "boom"))
    with pytest.raises(SystemExit) as exc:
        env.cmd_has(argparse.Namespace(key="SOME_KEY", more=[]))
    assert (exc.value.code, capsys.readouterr().out) == (1, "false\n")


def test_parser_takes_several_keys_and_one_key_has_no_more(monkeypatch):
    seen = []
    monkeypatch.setattr(env, "cmd_has", lambda a: seen.append((a.key, a.more)))
    for argv in (["env.py", "has", "K"], ["env.py", "has", "A", "B"]):
        monkeypatch.setattr(sys, "argv", argv)
        env.main()
    assert seen == [("K", []), ("A", ["B"])]


# --- _registry_lookup: unknown only when the registry COULD supply the key ----

def _lookup(monkeypatch, tmp_path, env_id, reg_text=None, key="STORAGE_S3_BUCKET"):
    root = tmp_path / "root"
    regdir = root / "core" / "config" / "environments"
    regdir.mkdir(parents=True)
    if reg_text is not None:
        (regdir / f"{env_id}.yaml").write_text(reg_text, encoding="utf-8")
    monkeypatch.setattr(env, "PROJECT_ROOT", root)
    monkeypatch.setenv("ENVIRONMENT_ID", env_id)
    return env._registry_lookup(key), env._registry_env_value(key)


def test_lookup_value_and_clean_absence(monkeypatch, tmp_path):
    assert _lookup(monkeypatch, tmp_path, "e1", "bucket: b1\n") == (("b1", None), "b1")


def test_lookup_registry_omits_key_is_clean(monkeypatch, tmp_path):
    assert _lookup(monkeypatch, tmp_path, "e2", "backend: local\n") == (("", None), "")


def test_lookup_missing_registry_file_has_reason(monkeypatch, tmp_path):
    (val, reason), single = _lookup(monkeypatch, tmp_path, "e3", None)
    assert (val, single) == ("", "") and "e3.yaml not found" in reason


def test_lookup_non_mapping_registry_has_reason(monkeypatch, tmp_path):
    (val, reason), single = _lookup(monkeypatch, tmp_path, "e4", "- a\n- b\n")
    assert (val, single) == ("", "") and "not a mapping" in reason


def test_lookup_key_the_registry_never_maps_is_clean(monkeypatch, tmp_path):
    # USER_EMAIL is not a registry key, so a missing registry file says nothing
    # about it: false, not unknown.
    assert _lookup(monkeypatch, tmp_path, "e5", None, key="USER_EMAIL") == (("", None), "")


def test_lookup_no_environment_id_is_clean(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    assert env._registry_lookup("STORAGE_S3_BUCKET") == ("", None)


def test_notify_user_step1_makes_one_call():
    skill = (Path(__file__).resolve().parents[3] / ".claude/skills/notify-user/SKILL.md").read_text(encoding="utf-8")
    step1 = skill.split("## Step 1: Pre-flight", 1)[1].split("## Step 1.5", 1)[0]
    assert "env-read.sh has AGENTS_GROUP_EMAIL USER_EMAIL" in step1
    assert step1.count("env-read.sh has") == 1
    assert "non-zero" in step1 and "Step 4" in step1
