"""A completed or skipped close refuses a stale --narrative-file during arg resolution, naming the cause.

THE DEFECT (2026-11-23, a worker Body: 43 min and 10 close-source reads to recover). do_verify
hands --narrative-file to closure-evidence-write.sh, which declines a file older than the claim
with a warning and rc 0. On a completed close nothing is then staged, the closure-evidence gate
refuses for a MISSING table, and the RECOVERY block repeats the same --narrative-file, so the
refusal the closer reads names the wrong cause and its retry line cannot pass. iteration-close.sh
now runs the stale-source gate on the narrative file itself, during arg resolution, for completed
and skipped closes, and ends both stale-source refusals with the two remedies, so a caller that
reads only the tail of the output still sees what to do.

HOW THESE RUN. The REAL iteration-close.sh, from a temp tree whose core/scripts is a COPY of the
real scripts (never symlinks, guard-2534) with ONE stub: stale-summary-source-gate.py, which
refuses (rc 3, the real gate's refusal) unless --override-stale-source reaches it, and logs every
call. MIND_AGENT is unset, so a run the check lets through stops at the script's own
'MIND_AGENT unset' exit, BEFORE any phase runs: nothing reaches a store, a diary or a shard.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _runtime_bash import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
GOAL = "g-9902-01"

_SSS_STUB = r'''import os, sys
args = sys.argv[1:]
with open(os.environ["T_SSS_LOG"], "a", encoding="utf-8") as fh:
    fh.write(" ".join(args) + "\n")
if "--override-stale-source" in args:
    sys.exit(0)
sys.stderr.write("BLOCKED: stub stale narrative\n")
sys.exit(3)
'''


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    root = tmp_path_factory.mktemp("stale-narrative-tree")
    skip = shutil.ignore_patterns("__pycache__", "tests")
    shutil.copytree(SCRIPTS, root / "core" / "scripts", ignore=skip)
    shutil.copytree(REPO / "core" / "config", root / "core" / "config", ignore=skip)
    (root / "core" / "logs").mkdir()
    (root / "core" / "scripts" / "stale-summary-source-gate.py").write_text(_SSS_STUB, encoding="utf-8")
    return root


def _run(tree, tmp_path, *args):
    log = tmp_path / "sss.log"
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MIND_", "AGENT_", "WORLD_", "META_", "BODY_"))}
    env.update({"STORAGE_BACKEND": "local", "T_SSS_LOG": str(log)})
    p = subprocess.run([BASH, (tree / "core" / "scripts" / "iteration-close.sh").as_posix(), *args],
                       cwd=str(tree), capture_output=True, text=True, timeout=120, env=env)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return p, calls


def _narrative(tmp_path):
    f = tmp_path / "narrative.md"
    f.write_text("prose from an earlier unit\n", encoding="utf-8")
    return f


def _last_line(stderr):
    lines = [ln for ln in stderr.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _verify(status, narrative, *extra):
    return ("--phase", "verify", "--goal", GOAL, "--status", status, "--source", "world",
            "--outcome", "deep", "--narrative-file", str(narrative), *extra)


@pytest.mark.parametrize("status", ["completed", "skipped"])
def test_a_stale_narrative_is_refused_before_any_phase_runs(tree, tmp_path, status):
    narrative = _narrative(tmp_path)
    p, calls = _run(tree, tmp_path, *_verify(status, narrative))
    assert p.returncode == 2, p.stdout + p.stderr
    assert "BLOCKED: stub stale narrative" in p.stderr and "would stage no note" in p.stderr, p.stderr
    # Refused during arg resolution: the run never reached the agent check that sits below it.
    assert "MIND_AGENT unset" not in p.stderr and "RECOVERY (rc=" not in p.stderr, p.stderr
    assert len(calls) == 1 and "--caller iteration-close.sh:narrative-file-resolve" in calls[0], calls
    assert f"--path {narrative}" in calls[0], calls


def test_the_refusal_ends_with_the_remedy_a_tail_reader_can_act_on(tree, tmp_path):
    p, _ = _run(tree, tmp_path, *_verify("completed", _narrative(tmp_path)))
    assert "write THIS unit's narrative to a NEW file and pass --narrative-file" in _last_line(p.stderr), p.stderr
    assert "--override-stale-source" in p.stderr, p.stderr


def test_a_released_close_keeps_the_decline(tree, tmp_path):
    """The release path is unchanged: the check never runs, and the run goes on (to the agent check)."""
    p, calls = _run(tree, tmp_path, *_verify("released", _narrative(tmp_path)))
    assert calls == [], calls
    assert "BLOCKED" not in p.stderr and "MIND_AGENT unset" in p.stderr, p.stderr


def test_the_override_reaches_the_gate_and_the_run_goes_on(tree, tmp_path):
    p, calls = _run(tree, tmp_path, *_verify("completed", _narrative(tmp_path),
                                             "--override-stale-source", "pytest: still current"))
    assert len(calls) == 1 and "--override-stale-source pytest: still current" in calls[0], calls
    assert "BLOCKED" not in p.stderr and "MIND_AGENT unset" in p.stderr, p.stderr


def test_the_summary_file_refusal_ends_with_the_remedy_too(tree, tmp_path):
    summary = _narrative(tmp_path)
    p, calls = _run(tree, tmp_path, "--phase", "verify", "--goal", GOAL, "--status", "completed",
                    "--source", "world", "--outcome", "deep", "--summary-file", str(summary))
    assert p.returncode == 2, p.stdout + p.stderr
    assert len(calls) == 1 and "--caller iteration-close.sh:summary-file-resolve" in calls[0], calls
    assert "write THIS unit's narrative to a NEW file and pass --summary-file" in _last_line(p.stderr), p.stderr
