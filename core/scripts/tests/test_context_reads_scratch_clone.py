""": whole Reads of a product-repo clone under agents/<agent>/temp/
are RECORDED, so Q4 can adjudicate honest path:line cites of reviewed code.

A worker clones a product repo into its OWN scratch tree (agents/<agent>/temp/)
to review a PR. That tree is NOT under an AGENT_WRITE_PATH root, so it fell
through the product tier of is_in_scope_record (g-115-9674) and a WHOLE Read of
it was never recorded — leaving Q4 to grade an accurate cite `decorative-
citation`, the same verdict as a file never opened (the g-115-9674 defect, one
tier wider). The disposition widens the RECORDER only, mirroring the product
tier: whole-vs-partial carried by run_record, and the blocking dedup gate +
pre-edit advisory both stay narrow.

Every test drives the REAL hook scripts with the production hook-JSON shape
(guard-920), against a throwaway agent whose scratch clone lives under the
agent's own temp/ tree.

Run: py -3 -m pytest core/scripts/tests/test_context_reads_scratch_clone.py -v
"""
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SCRIPT_DIR = TESTS_DIR.parent            # core/scripts
PROJECT_ROOT = SCRIPT_DIR.parent.parent  # repo root

if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
from _bash_helpers import BASH  # noqa: E402
from _context_reads_helper import norm_path as _norm  # noqa: E402

THROWAWAY_AGENT = "_scratch_clone_test_throwaway_agent_"
SID = "scratch-clone-sid-001"

# In-scope control: core/scripts is advisory scope, so today's recorder keeps it.
IN_SCOPE_FILE = SCRIPT_DIR / "context-reads-record.sh"


@contextmanager
def _throwaway_agent():
    """agents/<throwaway>/ with a per-session tracker dir. Yields the env for
    the hook subprocesses. Always cleans up."""
    agent_dir = PROJECT_ROOT / "agents" / THROWAWAY_AGENT
    try:
        (agent_dir / "session").mkdir(parents=True, exist_ok=True)
        (agent_dir / "sessions" / SID).mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["MIND_AGENT"] = THROWAWAY_AGENT
        env["STORAGE_BACKEND"] = "local"   # guard-955
        yield env
    finally:
        if agent_dir.name == THROWAWAY_AGENT and agent_dir.is_dir():
            shutil.rmtree(agent_dir, ignore_errors=True)


def _scratch_file(agent_dir, rel, text="x = 1\n"):
    p = agent_dir / "temp" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _hook(script, env, file_path, **tool_input):
    payload = json.dumps({
        "tool_name": "Read",
        "tool_input": dict(file_path=str(file_path), **tool_input),
        "session_id": SID,
    })
    r = subprocess.run([BASH, f"core/scripts/{script}"], input=payload,
                       capture_output=True, text=True, env=env, timeout=30,
                       cwd=str(PROJECT_ROOT))
    return r.returncode, r.stdout, r.stderr


def _manifest(agent_dir):
    mf = agent_dir / "sessions" / SID / "body-context-reads.txt"
    if not mf.exists():
        return []
    return [l.strip() for l in mf.read_text(encoding="utf-8").splitlines() if l.strip()]


# ── The new recording (each of these FAILS on the pre-change recorder) ───────

def test_a_whole_scratch_clone_read_is_recorded(tmp_path):
    """The headline: a whole Read of a product file inside the agent's own
    temp/ tree is recorded FULL, so provenance-check answers it RETRIEVED."""
    with _throwaway_agent() as env:
        agent_dir = PROJECT_ROOT / "agents" / THROWAWAY_AGENT
        f = _scratch_file(agent_dir, "scratch/repo-clone/lib/widget-core.py")
        rc, _o, err = _hook("context-reads-record.sh", env, f)
        lines = _manifest(agent_dir)
    assert rc == 0, err
    assert _norm(f) in lines, f"scratch-clone read must be recorded. manifest={lines!r}"
    assert "#partial:" + _norm(f) not in lines, lines


def test_a_RANGED_scratch_clone_read_is_recorded_as_partial_only(tmp_path):
    """The full/partial split carries over unchanged: Q4 still refuses a ranged
    peek, so the new tier must not turn one into a full record."""
    with _throwaway_agent() as env:
        agent_dir = PROJECT_ROOT / "agents" / THROWAWAY_AGENT
        f = _scratch_file(agent_dir, "scratch/repo-clone/lib/widget-core.py")
        _hook("context-reads-record.sh", env, f, offset=1, limit=5)
        lines = _manifest(agent_dir)
    assert "#partial:" + _norm(f) in lines, lines
    assert _norm(f) not in lines, lines


def test_a_recorded_scratch_clone_read_is_never_dedup_blocked(tmp_path):
    """Recorder-only disposition: a scratch re-read must never be blocked by the
    dedup gate. The in-scope control (core/scripts) proves the hook ran."""
    with _throwaway_agent() as env:
        agent_dir = PROJECT_ROOT / "agents" / THROWAWAY_AGENT
        f = _scratch_file(agent_dir, "scratch/repo-clone/lib/widget-core.py")
        _hook("context-reads-record.sh", env, f)
        rc, _o, err = _hook("context-reads-gate.sh", env, f)
    assert rc == 0, f"a scratch re-read must never be blocked, got {rc}: {err!r}"


def test_the_pre_edit_advisory_stays_silent_on_scratch_clone_code(tmp_path):
    """check-file prints a path only when it is in ADVISORY scope and unread.
    The scratch tree stays out of that scope, as the product tier documents."""
    with _throwaway_agent() as env:
        agent_dir = PROJECT_ROOT / "agents" / THROWAWAY_AGENT
        f = _scratch_file(agent_dir, "scratch/repo-clone/lib/widget-core.py")
        r = subprocess.run(
            [sys.executable, str(SCRIPT_DIR / "context-reads.py"), "check-file",
             "--partial-aware", "--session-id", SID, str(f)],
            capture_output=True, text=True, env=env, timeout=30,
            cwd=str(PROJECT_ROOT))
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "", r.stdout


# ── End to end: provenance-check credits the read and still bites ────────────

def test_provenance_check_credits_a_READ_scratch_clone_and_fails_an_UNREAD_one(tmp_path):
    """The positive control the goal asked for, at the verdict level: a whole
    scratch-clone read is credited RETRIEVED, while a never-read control file in
    the SAME clone stays NOT RETRIEVED — so the check still bites."""
    with _throwaway_agent() as env:
        agent_dir = PROJECT_ROOT / "agents" / THROWAWAY_AGENT
        read_f = _scratch_file(agent_dir, "scratch/repo-clone/lib/widget-core.py")
        unread_f = _scratch_file(agent_dir, "scratch/repo-clone/lib/widget-keys.py")
        _hook("context-reads-record.sh", env, IN_SCOPE_FILE)
        _hook("context-reads-record.sh", env, read_f)

        r_read = subprocess.run(
            [BASH, "core/scripts/provenance-check.sh", "--session-id", SID, str(read_f)],
            capture_output=True, text=True, env=env, timeout=30,
            cwd=str(PROJECT_ROOT))
        r_unread = subprocess.run(
            [BASH, "core/scripts/provenance-check.sh", "--session-id", SID, str(unread_f)],
            capture_output=True, text=True, env=env, timeout=30,
            cwd=str(PROJECT_ROOT))

    assert r_read.returncode == 0, f"read scratch clone must be RETRIEVED: {r_read.stdout!r}{r_read.stderr!r}"
    assert "RETRIEVED" in r_read.stdout, r_read.stdout
    assert r_unread.returncode == 1, f"never-read control must stay NOT RETRIEVED: {r_unread.stdout!r}"
    assert "NOT RETRIEVED" in r_unread.stdout, r_unread.stdout