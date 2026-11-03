"""The vault provisioners give ENVIRONMENT_ID no default ().

provision-from-vault.sh and provision-github-from-vault.sh use ENVIRONMENT_ID for one
thing: to derive the vault key prefix. The prefix decides WHICH environment's vault
entries are read, so a default that named a real environment made a deployment that
merely OMITTED both ENVIRONMENT_ID and VAULT_KEY_PREFIX read that environment's
credentials. These tests run the REAL scripts with both variables absent from the child
env and assert the SPECIFIC refusal, so that another guard exiting first (the missing
--agent, the missing bootstrap key) cannot pass them for the wrong reason. A positive
control per script shows the same invocation moves on to the NEXT guard once either
variable is set, and a source scan fails on any shell script that gives the variable a
non-empty default again (the shell sibling of the scan in test_require_environment_id.py).

Hermeticity (guard-6283): the child env is built by POPPING every override either script
reads, never by inheriting whatever the dev box exports, so each case measures the
script's own resolution and not the ambient environment.

File basename starts with ``test_`` so domain-leak-check.sh skips it.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# guard-580: resolve bash explicitly - a bare 'bash' argv[0] hits System32 WSL on win32.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent

SPECIFIC = "ENVIRONMENT_ID and VAULT_KEY_PREFIX are both unset"
NEXT_GUARD = "bootstrap key not found"

# (script, the args that satisfy every guard sitting AHEAD of the environment check)
PROVISIONERS = [
    ("provision-from-vault.sh", []),
    ("provision-github-from-vault.sh", ["--agent", "example-agent"]),
]

# Every OTHER override either script reads that could change which guard answers first.
_OTHER_OVERRIDES = (
    "BOOTSTRAP_KEY_PATH", "VAULT_SSH_HOST", "VAULT_REMOTE_PATH", "VAULT_SSH_USER",
    "VAULT_SSH_BIN", "PROVISION_GH_VAULT_FILE", "PROVISION_GH_MOCK_STATE", "GH_REPO",
    "GH_DEPLOYKEY_VAULT_KEY", "MIND_AGENT", "OUT",
)

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")


def _run(script, args, tmp_path, environment_id=None, vault_key_prefix=None):
    """Run the real script; None leaves a variable ABSENT, "" sets it empty."""
    env = dict(os.environ)
    # The two inputs under test start ABSENT whatever the box exports; the caller sets them.
    env.pop("ENVIRONMENT_ID", None)
    env.pop("VAULT_KEY_PREFIX", None)
    for name in _OTHER_OVERRIDES:
        env.pop(name, None)
    # The bootstrap key is absent on purpose: a run that gets PAST the environment check
    # stops at the next guard (rc 1, NEXT_GUARD) before any network or file write.
    env["BOOTSTRAP_KEY_PATH"] = str(tmp_path / "absent-bootstrap-key.pem")
    if environment_id is not None:
        env["ENVIRONMENT_ID"] = environment_id
    if vault_key_prefix is not None:
        env["VAULT_KEY_PREFIX"] = vault_key_prefix
    return subprocess.run([BASH, str(SCRIPTS / script), *args], capture_output=True,
                          text=True, env=env, cwd=str(tmp_path))


@pytest.mark.parametrize("script,args", PROVISIONERS)
@pytest.mark.parametrize("environment_id,vault_key_prefix", [
    (None, None), ("", ""), ("", None), (None, ""),
], ids=["both-absent", "both-empty", "id-empty", "prefix-empty"])
def test_refuses_when_neither_variable_is_set(script, args, environment_id, vault_key_prefix, tmp_path):
    proc = _run(script, args, tmp_path, environment_id, vault_key_prefix)
    assert proc.returncode == 2, (proc.returncode, proc.stderr[-600:])
    # SPECIFIC names both variables, so the operator sees either way out; another exit-2
    # guard (an unknown arg, a missing --agent) cannot satisfy it.
    assert SPECIFIC in proc.stderr, proc.stderr[-600:]


@pytest.mark.parametrize("script,args", PROVISIONERS)
def test_environment_id_alone_moves_on_to_the_next_guard(script, args, tmp_path):
    # Positive control: the same invocation with the variable set is NOT refused here.
    proc = _run(script, args, tmp_path, environment_id="example-env")
    assert SPECIFIC not in proc.stderr, proc.stderr[-600:]
    assert proc.returncode == 1 and NEXT_GUARD in proc.stderr, (proc.returncode, proc.stderr[-600:])


@pytest.mark.parametrize("script,args", PROVISIONERS)
def test_vault_key_prefix_alone_moves_on_to_the_next_guard(script, args, tmp_path):
    # The prefix names the environment directly, so ENVIRONMENT_ID is not needed too.
    proc = _run(script, args, tmp_path, vault_key_prefix="EXAMPLE")
    assert SPECIFIC not in proc.stderr, proc.stderr[-600:]
    assert proc.returncode == 1 and NEXT_GUARD in proc.stderr, (proc.returncode, proc.stderr[-600:])


# --- no shell source gives the variable a real-world default again ------------

# A NON-EMPTY default in a parameter expansion: ${ENVIRONMENT_ID:=x}, ${ENVIRONMENT_ID:-x},
# ${ENVIRONMENT_ID=x}, ${ENVIRONMENT_ID-x}. The empty form ${ENVIRONMENT_ID:-} means "unset"
# and is legitimate (it is how a script reads the variable safely under set -u).
_SH_DEFAULT = re.compile(r"\$\{ENVIRONMENT_ID:?[-=+][^}]+\}")


def test_scan_pattern_fires_on_a_default_and_not_on_a_safe_read():
    # Positive and negative control for the scan below.
    assert _SH_DEFAULT.search(': "${ENVIRONMENT_ID:=example-env}"')
    assert _SH_DEFAULT.search('x="${ENVIRONMENT_ID:-example-env}"')
    assert not _SH_DEFAULT.search('[ -z "${ENVIRONMENT_ID:-}" ]')


def test_no_shell_source_defaults_the_variable_to_a_world_id():
    scanned, hits = 0, []
    for path in sorted(SCRIPTS.glob("*.sh")):
        scanned += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        for n, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            if _SH_DEFAULT.search(line):
                hits.append(f"{path.name}:{n}: {line.strip()}")
    assert scanned > 50, f"the scan read only {scanned} shell scripts - the glob is wrong"
    assert not hits, "ENVIRONMENT_ID given a literal default:\n" + "\n".join(hits)
