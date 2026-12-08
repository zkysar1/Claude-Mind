#!/usr/bin/env python3
"""Behaviour pin for stop-hook-analyze.sh --dry-run (recurring-review-20261204, Phase 2).

WHY. A box-local work-present gate (world/scripts/work-queue-gate.py, probe
loop-stalls) asks the analyzer whether the recurring sweep has anything to do
before the sweep fires. Asking must change nothing: a dry run that appended a
warning, or that reached the filer without --dry-run, would BE the run.

WHAT RUNS HERE. The LIVE script, copied into a throwaway project root next to the
live _paths.sh (the harness of test_stop_hook_analyze_gated_streaks.py), so the
real heredoc runs end to end and no real agent dir is reachable. Two stubs sit
beside it so --and-file's wiring is observable: stall_backlog_agents.py names one
backlog agent, and stall-goal-filer.sh only echoes how it was called.
"""
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

# guard-580: resolved BASH, never a hand-built ["bash", ...] argv.
from _bash_helpers import BASH  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = PROJECT_ROOT / "core" / "scripts"

AGENT = "alpha"
SID = "S1"
BASE = datetime(2026, 9, 5, 3, 45, 0)
FILER_STUB = 'echo "FILER agent=${MIND_AGENT:-} args=$*"\n'
BACKLOG_STUB = 'print("beta")\n'


def _streak(n=3):
    """A gate-tagged streak: every run reports it, and no TTD verdict can suppress it."""
    return [f"{(BASE + timedelta(seconds=i * 20)).isoformat(timespec='seconds')} "
            f"BLOCK gate=worker-net sid={SID} agent={AGENT} rail=skill" for i in range(n)]


def _env(tmp_path, log):
    return {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(tmp_path),
        "LOG_PATH": str(log),
        "STORAGE_BACKEND": "local",
        "MIND_WORLD": str(tmp_path / "world"),
        "FRESHNESS_SEC": "0",
    }


def _root(tmp_path):
    root = tmp_path / "repo"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("stop-hook-analyze.sh", "_paths.sh"):
        shutil.copy(SCRIPTS / name, scripts / name)
    shim = SCRIPTS / ".python-shim"
    if shim.is_dir():  # Windows only: _paths.sh finds python3 through it; the scrubbed PATH has none
        shutil.copytree(shim, scripts / ".python-shim")
    (scripts / "stall-goal-filer.sh").write_text(FILER_STUB, encoding="utf-8")
    (scripts / "stall_backlog_agents.py").write_text(BACKLOG_STUB, encoding="utf-8")
    (root / "agents" / AGENT / "session").mkdir(parents=True)
    (tmp_path / "world").mkdir()
    # Hermeticity precondition: the copy must resolve CORE_ROOT inside the tmp tree. If it
    # resolved the real one, --and-file would reach the REAL filer, and a run without
    # --dry-run could file a real goal.
    probe = subprocess.run(
        [BASH, "-c", 'source "$1" >/dev/null 2>&1; printf "%s" "$CORE_ROOT"', "_",
         (scripts / "_paths.sh").as_posix()],
        env=_env(tmp_path, tmp_path / "none.log"), capture_output=True, text=True, timeout=60)
    core = probe.stdout.replace("\\", "/").rstrip("/")
    assert core.endswith(f"{tmp_path.name}/repo/core"), (probe.stdout, probe.stderr[-400:])
    return root


def _run(tmp_path, root, log_lines, *flags):
    log = tmp_path / "stop-hook.log"
    log.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    # .as_posix(): bash silently strips the backslashes of a str(WindowsPath) (guard-581).
    return subprocess.run(
        [BASH, (root / "core" / "scripts" / "stop-hook-analyze.sh").as_posix(), *flags],
        env=_env(tmp_path, log), capture_output=True, text=True, timeout=120)


def _warnings(root):
    return root / "agents" / AGENT / "session" / "loop-stall-warnings.jsonl"


def test_dry_run_reports_the_would_be_warning_and_writes_nothing(tmp_path):
    root = _root(tmp_path)
    proc = _run(tmp_path, root, _streak(), "--dry-run")
    assert proc.returncode == 0, proc.stderr[-800:]
    lines = proc.stdout.splitlines()
    assert any(l.startswith(f"stop-hook-analyze: [dry-run] would write warning for {AGENT} (count=3)")
               for l in lines), proc.stdout
    assert f"WOULD_WRITE_AGENT: {AGENT}" in lines, proc.stdout
    assert not any(l.startswith("WROTE_AGENT:") for l in lines), proc.stdout
    assert "DRY_RUN_INPUT: rows=3 newest_age_sec=" in proc.stdout, proc.stdout
    assert not _warnings(root).exists()


def test_the_same_fixture_without_the_flag_writes_the_warning(tmp_path):
    """Positive control: the fixture is a stall a real run records, so the test above is not vacuous."""
    root = _root(tmp_path)
    proc = _run(tmp_path, root, _streak())
    assert proc.returncode == 0, proc.stderr[-800:]
    assert f"WROTE_AGENT: {AGENT}" in proc.stdout.splitlines(), proc.stdout
    assert "WOULD_WRITE_AGENT" not in proc.stdout and "[dry-run]" not in proc.stdout, proc.stdout
    assert "DRY_RUN_INPUT" not in proc.stdout, "the real path must print what it printed before --dry-run"
    rows = [json.loads(r) for r in _warnings(root).read_text(encoding="utf-8").splitlines() if r]
    assert [(r["sid"], r["consecutive_blocks"]) for r in rows] == [(SID, 3)]


def test_dry_run_keeps_the_dedupe_verdict_and_leaves_the_file_byte_identical(tmp_path):
    root = _root(tmp_path)
    assert _run(tmp_path, root, _streak()).returncode == 0
    before = _warnings(root).read_bytes()
    proc = _run(tmp_path, root, _streak(), "--dry-run")
    assert proc.returncode == 0, proc.stderr[-800:]
    assert f"stop-hook-analyze: warning for {AGENT} already recorded, skipping" in proc.stdout.splitlines(), proc.stdout
    assert "WOULD_WRITE_AGENT" not in proc.stdout, proc.stdout
    assert _warnings(root).read_bytes() == before


def test_dry_run_with_no_stall_prints_the_clean_verdict(tmp_path):
    root = _root(tmp_path)
    allow = f"{BASE.isoformat(timespec='seconds')} ALLOW sid={SID} agent={AGENT}"
    proc = _run(tmp_path, root, [allow], "--dry-run")
    assert proc.returncode == 0, proc.stderr[-800:]
    assert "stop-hook-analyze: no loop stalls detected" in proc.stdout.splitlines(), proc.stdout


def test_and_file_under_dry_run_hands_dry_run_to_the_filer_for_every_agent(tmp_path):
    root = _root(tmp_path)
    proc = _run(tmp_path, root, _streak(), "--dry-run", "--and-file")
    assert proc.returncode == 0, proc.stderr[-800:]
    lines = proc.stdout.splitlines()
    assert f"FILER agent={AGENT} args=--dry-run" in lines, proc.stdout  # the would-write agent
    assert "FILER agent=beta args=--dry-run" in lines, proc.stdout       # the backlog-reach agent
    assert not _warnings(root).exists()


def test_and_file_without_dry_run_calls_the_filer_bare(tmp_path):
    """Positive control for the flag plumbing: the real path still hands the filer nothing."""
    root = _root(tmp_path)
    proc = _run(tmp_path, root, _streak(), "--and-file")
    assert proc.returncode == 0, proc.stderr[-800:]
    lines = proc.stdout.splitlines()
    assert f"FILER agent={AGENT} args=" in lines and "FILER agent=beta args=" in lines, proc.stdout
    assert _warnings(root).exists()


def test_a_misspelled_flag_is_still_refused(tmp_path):
    root = _root(tmp_path)
    proc = _run(tmp_path, root, _streak(), "--dry")
    assert proc.returncode == 2 and "unknown flag: --dry" in proc.stderr, (proc.returncode, proc.stderr)
    assert not _warnings(root).exists()

def test_dry_run_counts_every_timestamped_line_as_input(tmp_path):
    """The input line 's gate reads to tell a clean pass from a dead producer.

    An unbound session's ALLOW (no agent= field, which no streak pattern reads) still counts: it
    proves the stop hook writes on this box. A line without a timestamp does not.
    """
    root = _root(tmp_path)
    unbound = f"{(BASE + timedelta(seconds=90)).isoformat(timespec='seconds')} ALLOW gate=no-agent sid=X"
    proc = _run(tmp_path, root, _streak(2) + [unbound, "not a log row"], "--dry-run")
    assert proc.returncode == 0, proc.stderr[-800:]
    line = next(l for l in proc.stdout.splitlines() if l.startswith("DRY_RUN_INPUT: "))
    fields = dict(kv.split("=") for kv in line.split(": ", 1)[1].split())
    assert fields["rows"] == "3" and fields["freshness_sec"] == "0", line
    assert int(fields["newest_age_sec"]) > 0, line


def test_dry_run_over_a_log_with_no_timestamped_line_reports_no_input(tmp_path):
    root = _root(tmp_path)
    proc = _run(tmp_path, root, ["garbage", "more garbage"], "--dry-run")
    assert proc.returncode == 0, proc.stderr[-800:]
    assert "DRY_RUN_INPUT: rows=0 newest_age_sec=-1 freshness_sec=0" in proc.stdout.splitlines(), proc.stdout
