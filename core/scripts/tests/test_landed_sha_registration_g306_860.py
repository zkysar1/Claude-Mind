""": a worker close that LANDS its commits registers the LANDED sha.

WHAT THIS PINS. iteration-close.sh's worker code-landing gate (g-306-705) cherry-picks the
unit's commits onto origin/main inside the close and knows the post-landing tip (its JSON
``landed_tip``). The deliverable-sha derivation (g-378-18223) then registered the checkout's
PRE-landing HEAD via ``_delivery_gate.py unit-sha``. After a landing the two diverge: main
carries the cherry-picked sha, the local HEAD commit stays unmerged with the same patch under
a different sha. The delivery gate probes the registered sha; a pre-landing HEAD reads
STRANDED_WORKER_REF and holds the goal's dependents behind a commit that is not on main at all
(measured in the filing: registered 7fa3e525bf3a, landed f8a31494cfb2).

The fix: the gate block captures ``landed_tip`` from its JSON on a successful landing, and the
derivation prefers it. This test drives BOTH blocks — extracted verbatim from
iteration-close.sh — against a real throwaway git repository and a stub landing gate, and
asserts the registered sha is the LANDED tip and is an ancestor of origin/main. Before the fix
the derivation registers the pre-landing HEAD and every assertion here FAILS.

A NOOP landing (the target already carries the patches) keeps the old behaviour: the
derivation falls back to unit-sha and registers HEAD.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_landed_sha_registration_g306_860.py -q
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "iteration-close.sh"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(SCRIPTS))

from _bash_script import run_bash_text  # noqa: E402
from _runtime_bash import BASH, bash_cmd  # noqa: E402
from test_worker_code_landing_g306_705 import _extract_gate_block  # noqa: E402

GOAL = "g-306-860"
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")


def _git(root, *args):
    # init.defaultBranch unset: git would guess from user.email and warn/refuse.
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                           "-c", "init.defaultBranch=trunk", *args],
                          cwd=root, check=True, capture_output=True, text=True,
                          timeout=60).stdout.strip()


def _extract_sha_block() -> str:
    """Extract the deliverable-sha derivation block from iteration-close.sh.

    From the `local _close_commit_sha=""` line through the `fi` that closes its `if`.
    """
    src = SCRIPT.read_text(encoding="utf-8").splitlines()
    start = None
    for i, ln in enumerate(src):
        if 'local _close_commit_sha=""' in ln:
            start = i
            break
    assert start is not None, "sha-derivation block not found in iteration-close.sh"
    depth = 0
    end = None
    for i in range(start, len(src)):
        ln = src[i].strip()
        if ln.startswith("if ") or ln.startswith("if [["):
            depth += 1
        elif ln == "fi":
            depth -= 1
            if depth == 0:
                end = i
                break
    assert end is not None, "sha-derivation block fi not found"
    return "\n".join(src[start:end + 1])


def _make_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """A repo whose local HEAD names GOAL and whose origin/main carries the LANDED tip.

    Local branch `trunk` has HEAD = C (the unit's own commit, message names GOAL — what
    unit-sha finds). A `landed` branch holds the cherry-picked copy L of the same patch on
    top of base, and origin/main points at L: that is the post-landing state of main after
    the gate pushed. C itself is NOT an ancestor of origin/main (it stayed unmerged).
    Returns (repo, C, L).
    """
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "commit", "-q", "--allow-empty", "-m", "base")
    base = _git(root, "rev-parse", "HEAD")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    # The unit's own commit on trunk, message names the goal (unit-sha's grep finds it).
    _git(root, "commit", "-q", "--allow-empty", "-m", f"fix({GOAL}): the unit's change")
    C = _git(root, "rev-parse", "HEAD")
    # The landed copy of the same patch on a side branch off base; main carries it.
    _git(root, "checkout", "-q", "-b", "landed", base)
    _git(root, "commit", "-q", "--allow-empty", "-m", f"fix({GOAL}): the unit's change (landed)")
    L = _git(root, "rev-parse", "HEAD")
    _git(root, "update-ref", "refs/remotes/origin/main", L)
    _git(root, "checkout", "-q", "trunk")
    return root, C, L


def _run_harness(tmp_path: Path, root: Path, *, gate_json: dict, gate_rc: int = 0) -> str:
    """Run the two extracted blocks against the repo; return REGISTERED=<sha> line."""
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    core_logs = tmp_path / "core" / "logs"
    core_logs.mkdir(parents=True)
    # Stub landing gate: prints the given JSON, exits with the given rc.
    stub_gate = stub_dir / "worker-code-landing-gate.py"
    stub_gate.write_text(
        "#!/usr/bin/env python3\nimport sys\nprint(%r)\nsys.exit(%d)\n"
        % (json.dumps(gate_json), gate_rc), encoding="utf-8")
    stub_gate.chmod(0o755)
    # Stub delivery gate mirroring _delivery_gate.py unit-sha: print HEAD only when the
    # goal's commit is unmerged on origin/main (the real gate's contract), else nothing.
    # This is the pre-landing source of the registered sha; the FIX makes the landed tip
    # win over it, so this stub's answer must be the wrong (pre-landing) HEAD.
    stub_gate2 = stub_dir / "_delivery_gate.py"
    stub_gate2.write_text(
        "#!/usr/bin/env python3\n"
        "import subprocess, sys\n"
        "root = sys.argv[sys.argv.index('--repo') + 1]\n"
        "def g(*a):\n"
        "    return subprocess.run(['git', '-C', root, *a], capture_output=True, text=True).stdout.strip()\n"
        "head = g('rev-parse', 'HEAD')\n"
        "rc = subprocess.run(['git', '-C', root, 'merge-base', '--is-ancestor', head,\n"
        "                     'refs/remotes/origin/main']).returncode\n"
        "print('' if rc == 0 else head)\n",
        encoding="utf-8")
    stub_gate2.chmod(0o755)

    gate_block = _extract_gate_block()
    sha_block = _extract_sha_block()
    harness = f"""
set -uo pipefail
BODY_ROLE="worker"
GOAL_STATUS="completed"
OUTCOME="deep"
DRAIN=""
GOAL_ID="{GOAL}"
SOURCE="world"
PROJECT_ROOT="{root.as_posix()}"
SCRIPT_DIR="{stub_dir.as_posix()}"
CORE_ROOT="{(tmp_path / 'core').as_posix()}"
MIND_SID="test-sid"
AGENT="alpha"
_GATE_REFUSED=""
_winpath() {{ echo "$1"; }}

run_it() {{
{gate_block}
{sha_block}
  echo "REGISTERED=$_close_commit_sha"
}}
run_it
"""
    harness_file = tmp_path / "harness.sh"
    harness_file.write_text(harness, encoding="utf-8")
    env = dict(os.environ, MIND_SID="test-sid", STORAGE_BACKEND="local")
    p = subprocess.run(bash_cmd(harness_file), capture_output=True, text=True,
                       timeout=120, env=env)
    assert p.returncode == 0, f"harness failed: {p.stdout}\n{p.stderr}"
    registered = ""
    for ln in p.stdout.splitlines():
        if ln.startswith("REGISTERED="):
            registered = ln[len("REGISTERED="):].strip()
    return registered


def test_a_landed_close_registers_the_landed_tip(tmp_path):
    """The gate landed (landed_tip set): the registration is the tip main carries."""
    root, C, L = _make_repo(tmp_path)
    registered = _run_harness(tmp_path, root, gate_json={"verdict": "LANDED", "landed_tip": L})
    assert registered == L, (
        f"registered {registered!r}, expected the landed tip {L!r}; "
        f"pre-landing HEAD is {C!r}")


def test_the_registered_sha_is_an_ancestor_of_origin_main(tmp_path):
    """Outcome 1: the registered sha is reachable from origin/main, so the delivery gate
    reads it DELIVERED, never STRANDED."""
    root, C, L = _make_repo(tmp_path)
    registered = _run_harness(tmp_path, root, gate_json={"verdict": "LANDED", "landed_tip": L})
    assert _SHA_RE.match(registered), f"registered value is not a sha: {registered!r}"
    rc = subprocess.run(
        ["git", "-C", str(root), "merge-base", "--is-ancestor", registered,
         "refs/remotes/origin/main"],
        capture_output=True, text=True, timeout=30).returncode
    assert rc == 0, (
        f"registered sha {registered} is NOT an ancestor of origin/main "
        f"(merge-base rc={rc}); the delivery gate would hold dependents on it")


def test_a_noop_landing_keeps_the_head_registration(tmp_path):
    """NOOP (target already carries the patches, landed_tip null): the old unit-sha
    behaviour survives — HEAD is registered."""
    root, C, L = _make_repo(tmp_path)
    registered = _run_harness(tmp_path, root, gate_json={"verdict": "NOOP", "landed_tip": None})
    assert registered == C, (
        f"noop landing registered {registered!r}, expected HEAD {C!r}")


def test_a_malformed_landed_tip_falls_back_to_head(tmp_path):
    """A landed_tip that is not a git object name is ignored; the fallback registers HEAD."""
    root, C, L = _make_repo(tmp_path)
    registered = _run_harness(
        tmp_path, root, gate_json={"verdict": "LANDED", "landed_tip": "not-a-sha"})
    assert registered == C, (
        f"malformed landed_tip registered {registered!r}, expected HEAD {C!r}")