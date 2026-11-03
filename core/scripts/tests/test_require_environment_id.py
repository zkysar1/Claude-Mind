"""ENVIRONMENT_ID has no default where it names a world's key space ().

``OwnCloudBackend._s3_key`` derives every object key from customer_prefix + env_id
+ filename, so an env_id default does not fail and does not run degraded: it
addresses the key space of whichever world the default names. The default used to
be a REAL world id, so a deployment that merely OMITTED the variable read and wrote
that world's keys. These tests pin the absent case at the shared helper and at the
object-store tools, asserting the SPECIFIC failure ("ENVIRONMENT_ID is not set") so
that another guard raising first cannot pass them for the wrong reason. The
``from_env`` pin lives beside its MACHINE_ID sibling in test_owncloud_backend.py and
the claim-store pin in mind_api/tests/test_runner_claim_local_arm.py.

File basename starts with ``test_`` so domain-leak-check.sh skips it (the world id
below is the PATTERN under test, not a domain leak).
"""
import importlib.util
import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from storage_backend import require_environment_id  # noqa: E402

SPECIFIC = "ENVIRONMENT_ID is not set"
TOOLS = ["object-store-conformance.py", "owncloud-store-enumerate.py"]


# --- the shared helper --------------------------------------------------------

@pytest.mark.parametrize("env", [
    {},
    {"ENVIRONMENT_ID": None},
    {"ENVIRONMENT_ID": ""},
    {"ENVIRONMENT_ID": "   "},
], ids=["absent", "none", "empty", "whitespace"])
def test_helper_refuses_an_unset_or_blank_value(env):
    with pytest.raises(RuntimeError, match=SPECIFIC):
        require_environment_id(env)


def test_helper_returns_the_stripped_value_and_nothing_else():
    assert require_environment_id({"ENVIRONMENT_ID": " example-env "}) == "example-env"


def test_helper_reads_the_process_env_when_no_mapping_is_passed(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT_ID", "example-env")
    assert require_environment_id() == "example-env"
    monkeypatch.delenv("ENVIRONMENT_ID")
    with pytest.raises(RuntimeError, match=SPECIFIC):
        require_environment_id()


# --- the object-store tools build a backend, so they must refuse too ----------

def _load_tool(filename):
    spec = importlib.util.spec_from_file_location(
        filename[:-3].replace("-", "_"), SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("tool", TOOLS)
def test_tool_refuses_to_build_a_backend_without_an_environment_id(tool, monkeypatch):
    pytest.importorskip("boto3")
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    # No MIND_AWS_* is set either, and the env_id argument is evaluated first, so
    # the ENVIRONMENT_ID failure is the one that must surface.
    monkeypatch.delenv("MIND_AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("MIND_AWS_SECRET_ACCESS_KEY", raising=False)
    with pytest.raises(RuntimeError, match=SPECIFIC):
        _load_tool(tool)._build_backend("example-bucket", "us-east-2")


@pytest.mark.parametrize("tool", TOOLS)
def test_tool_still_builds_with_an_environment_id(tool, monkeypatch):
    # Positive control: the same call, variable set, resolves exactly that id.
    pytest.importorskip("boto3")
    monkeypatch.setenv("ENVIRONMENT_ID", "example-env")
    monkeypatch.setenv("MIND_AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("MIND_AWS_SECRET_ACCESS_KEY", "testing")
    assert _load_tool(tool)._build_backend("example-bucket", "us-east-2").env_id == "example-env"


def test_conformance_main_names_the_missing_variable_and_exits_2(monkeypatch, capsys):
    pytest.importorskip("boto3")
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)
    monkeypatch.setattr(sys, "argv", ["object-store-conformance.py", "--bucket", "example-bucket"])
    assert _load_tool("object-store-conformance.py").main() == 2
    assert SPECIFIC in capsys.readouterr().err


# --- the key-building site: OwnCloudBackend.from_env --------------------------
# Lives HERE rather than beside its MACHINE_ID sibling in test_owncloud_backend.py
# because that file is moto-gated and skips wholesale where moto is absent, and the
# absent-variable pin must run exactly there.

def test_from_env_fails_closed_when_environment_id_unset(monkeypatch, tmp_path):
    pytest.importorskip("boto3")
    from owncloud_backend import OwnCloudBackend
    # Every OTHER requirement is satisfied, so no other guard can raise first and
    # pass this test for the wrong reason: the error must be the ENVIRONMENT_ID one.
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("MIND_AWS_ALLOW_DEFAULT_CHAIN", "1")
    monkeypatch.setenv("STORAGE_S3_BUCKET", "example-bucket")
    monkeypatch.setenv("STORAGE_DDB_LOCK_TABLE", "example-lock-table")
    monkeypatch.setenv("STORAGE_DDB_SESSIONS_TABLE", "example-sessions-table")
    monkeypatch.setenv("MIND_WORLD", str(tmp_path / "w"))
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")
    monkeypatch.delenv("ENVIRONMENT_ID", raising=False)    # the condition under test
    with pytest.raises(RuntimeError, match=SPECIFIC):
        OwnCloudBackend.from_env()
    # blank is absence, not a value (a whitespace-only line in .env.local)
    for blank in ("", "   "):
        monkeypatch.setenv("ENVIRONMENT_ID", blank)
        with pytest.raises(RuntimeError, match=SPECIFIC):
            OwnCloudBackend.from_env()
    # POSITIVE CONTROL: a real id satisfies the guard and is the one addressed
    monkeypatch.setenv("ENVIRONMENT_ID", "example-env")
    assert OwnCloudBackend.from_env().env_id == "example-env"


# --- no source gives the variable a real-world default again ------------------

# A NON-EMPTY literal default in a read call: .get("ENVIRONMENT_ID", "<id>"),
# getenv / setdefault likewise, either quote style. The call shape is required so
# a tuple of NAMES ("ENVIRONMENT_ID", "MACHINE_ID") is not mistaken for a default.
# An empty default (``""``) means "unset" and is legitimate.
_PY_DEFAULT = re.compile(
    r"""(?:get|getenv|setdefault)\(\s*["']ENVIRONMENT_ID["']\s*,\s*["'][^"']+["']""")


def _non_test_python_sources():
    for base in (SCRIPTS, ROOT / "mind_api" / "src"):
        for path in sorted(base.rglob("*.py")):
            if "tests" in path.parts or "__pycache__" in path.parts:
                continue
            yield path


def test_no_python_source_defaults_the_variable_to_a_world_id():
    hits = []
    for path in _non_test_python_sources():
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if _PY_DEFAULT.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
    assert not hits, "ENVIRONMENT_ID given a literal default (use require_environment_id):\n" + "\n".join(hits)
