"""mem-capped.sh: pass-through always; hard kill at the cap where a systemd scope exists."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SH = Path(__file__).resolve().parents[1] / "mem-capped.sh"
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")


def run(args, env_extra=None):
    env = dict(os.environ, **(env_extra or {}))
    return subprocess.run([BASH, str(SH), *args], capture_output=True, text=True, env=env, timeout=120)


def test_exit_code_and_output_pass_through_uncapped():
    r = run(["--", "bash", "-c", "echo hi; exit 3"], {"MEM_CAP_DISABLE": "1"})
    assert (r.returncode, r.stdout.strip()) == (3, "hi")


def test_no_command_is_a_usage_error():
    assert run([]).returncode == 2


_scope = sys.platform.startswith("linux") and Path("/run/systemd/system").is_dir() and shutil.which("systemd-run")


def _scope_can_be_created():
    """Ask systemd itself, not the script: a box can have systemd-run and still refuse a scope (a namespaced or
    sessionless run), and there the script runs uncapped by design."""
    mode = [] if os.geteuid() == 0 else ["--user"]
    probe = ["systemd-run", *mode, "--scope", "--quiet", "--collect", "-p", "MemoryMax=1G", "-p", "MemorySwapMax=0"]
    return subprocess.run([*probe, "true"], capture_output=True, timeout=60).returncode == 0


@pytest.mark.skipif(not _scope, reason="needs Linux systemd")
def test_a_command_over_the_cap_is_killed_and_one_under_it_is_not():
    if not _scope_can_be_created():
        pytest.skip("systemd cannot create a memory scope here, so mem-capped.sh runs uncapped by design")
    hog = [sys.executable, "-c", "b = bytearray(400*1024*1024); b[::4096] = b'x'*len(b[::4096]); print('survived')"]
    over = run(["--cap", "150M", "--", *hog])
    assert over.returncode == 137 and "survived" not in over.stdout
    assert "[mem-capped] killed at the 150M cap" in over.stderr
    under = run(["--cap", "1G", "--", *hog])
    assert under.returncode == 0 and "survived" in under.stdout
