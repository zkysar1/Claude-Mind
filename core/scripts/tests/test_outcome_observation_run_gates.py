"""outcome-observation-run.sh --if-stale-hours / --skip-if-audited (LLM-reduction item 466).

aspirations-state-update Step 4.5 and state-update-audit-digest Step 8.12 used
to type a shell test around this wrapper by hand: an mtime-age test over the
box-local invocation log, and a `tail -1 | grep` for the goal id over the same
log. The two flags move those tests into the wrapper. Each must make the same
run/skip decision the typed test made, including on an unreadable input, so
each case below runs the OLD typed snippet and the new flag over the same log
and asserts the two agree. A skip appends nothing and never starts the
collector; without a flag the wrapper behaves as before.

Hermetic: a throwaway repo with copies of the wrapper and the two helpers it
sources, a stub collector that counts its runs, and (for the unreadable cases)
a `stat` or `tail` stub that fails only for the log.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]
LOG_REL = "core/logs/outcome-observation-runs.jsonl"

# The two typed gates as they read before this change, with a stand-in wrapper
# call that only says RUN. {goal} is filled per case.
OLD_STALE = (
    'OBS_LOG="core/logs/outcome-observation-runs.jsonl"; '
    'if [ ! -f "$OBS_LOG" ] || '
    '[ $(( ( $(date +%s) - $(stat -c %Y "$OBS_LOG") ) / 3600 )) -ge 24 ]; then '
    'echo RUN; fi'
)
OLD_AUDITED = (
    'OBS_LOG="core/logs/outcome-observation-runs.jsonl"; '
    'if [ -f "$OBS_LOG" ] && tail -1 "$OBS_LOG" | grep -q \'"goal_id": *"{goal}"\'; then '
    'echo SKIP; else echo RUN; fi'
)

_FRAMEWORK_ENV_PREFIXES = (
    "MIND_", "WORLD_", "META_", "STORAGE_", "FILEOPS_", "RT_",
    "RUNTIME_", "AGENTS_", "MACHINE_", "OWNERSHIP_", "ENVIRONMENT_", "MIND_",
    "BODY_",
)


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("outcome-observation-run.sh", "_paths.sh", "_platform.sh"):
        (scripts / name).write_bytes((SCRIPTS / name).read_bytes())
    # Pre-seeded so _paths.sh skips its python3 probe ().
    shim = scripts / ".python-shim"
    shim.mkdir()
    for name in ("python3", "python"):
        (shim / name).write_bytes(
            f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" "$@"\n'.encode("utf-8"))
    agent = repo / "agents" / "alpha"
    (agent / "session").mkdir(parents=True)
    (agent / "self.md").write_bytes(b"# alpha\n")
    (agent / "local-paths.conf").write_bytes(b"WORLD_PATH=\nMETA_PATH=\n")
    world, meta = tmp_path / "world", tmp_path / "meta"
    (world / "scripts").mkdir(parents=True)
    meta.mkdir()
    runs = tmp_path / "collector-runs"
    (world / "scripts" / "outcome-metrics-collect.sh").write_bytes(
        f'#!/usr/bin/env bash\necho run >> "{runs.as_posix()}"\n'.encode("utf-8"))
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_FRAMEWORK_ENV_PREFIXES) and k != "PROJECT_ROOT"}
    env.update(MIND_AGENT="alpha", MIND_WORLD=world.as_posix(), MIND_META=meta.as_posix(),
               STORAGE_BACKEND="local")
    env["PATH"] = stubs.as_posix() + os.pathsep + env.get("PATH", "")
    return {"repo": repo, "runs": runs, "stubs": stubs, "env": env,
            "log": repo / "core" / "logs" / "outcome-observation-runs.jsonl"}


def _wrapper(r, *args):
    p = subprocess.run(
        [BASH, (r["repo"] / "core" / "scripts" / "outcome-observation-run.sh").as_posix(), *args],
        cwd=str(r["repo"]), capture_output=True, text=True, timeout=120, env=r["env"])
    return p


def _old(r, snippet):
    p = subprocess.run([BASH, "-c", snippet], cwd=str(r["repo"]), capture_output=True,
                       text=True, timeout=60, env=r["env"])
    return p.stdout.strip().splitlines()[-1:] or ["SKIP"]


def _collector_runs(r):
    return len(r["runs"].read_text().splitlines()) if r["runs"].exists() else 0


def _seed_log(r, lines, age_s=None):
    r["log"].parent.mkdir(parents=True, exist_ok=True)
    r["log"].write_text("".join(l + "\n" for l in lines), encoding="utf-8")
    if age_s is not None:
        t = time.time() - age_s
        os.utime(r["log"], (t, t))


def _fail_for_log(r, cmd):
    real = shutil.which(cmd)
    assert real, cmd
    (r["stubs"] / cmd).write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in *outcome-observation-runs.jsonl*) '
        f'echo "{cmd}: stub refused the log" >&2; exit 1 ;; esac\n'
        f'exec "{real}" "$@"\n', encoding="utf-8")
    (r["stubs"] / cmd).chmod(0o755)


def _entry(line):
    return json.dumps({"ts": "2026-12-22T00:00:00", "agent": "alpha", "goal_id": line,
                       "outcome_class": "deep", "exit": 0,
                       "metrics_mtime_after": "absent", "stderr_head": None})


def _assert_ran(r, p, before_lines):
    assert p.returncode == 0, p.stdout + p.stderr
    assert _collector_runs(r) == 1, p.stdout + p.stderr
    lines = r["log"].read_text(encoding="utf-8").splitlines()
    assert len(lines) == before_lines + 1
    assert json.loads(lines[-1])["goal_id"] == "g-test-01"
    assert p.stdout.startswith("[outcome-observation-run] running: "), p.stdout


def _assert_skipped(r, p, before_text):
    assert p.returncode == 0, p.stdout + p.stderr
    assert _collector_runs(r) == 0, p.stdout + p.stderr
    after = r["log"].read_text(encoding="utf-8") if r["log"].exists() else None
    assert after == before_text, "a skip must append nothing"
    assert p.stdout.count("\n") == 1 and p.stdout.startswith("[outcome-observation-run] skipped: "), p.stdout


# ── --if-stale-hours ────────────────────────────────────────────────────────

def test_stale_absent_log_runs_like_the_typed_test(repo):
    assert _old(repo, OLD_STALE) == ["RUN"]
    p = _wrapper(repo, "--if-stale-hours", "24", "g-test-01", "routine")
    _assert_ran(repo, p, 0)
    assert "no log file" in p.stdout


@pytest.mark.parametrize("age_s,decision", [
    (0, "SKIP"),
    (23 * 3600 + 59 * 60, "SKIP"),
    (24 * 3600, "RUN"),
    (25 * 3600, "RUN"),
    (-2 * 3600, "SKIP"),  # a future mtime: the integer division gives <= 0
])
def test_stale_age_decision_matches_the_typed_test(repo, age_s, decision):
    _seed_log(repo, [_entry("g-old")], age_s=age_s)
    assert _old(repo, OLD_STALE) == [decision]
    before = repo["log"].read_text(encoding="utf-8")
    p = _wrapper(repo, "--if-stale-hours", "24", "g-test-01", "routine")
    if decision == "RUN":
        _assert_ran(repo, p, 1)
        assert re.search(r"last run \d+h ago \(>= 24h\)", p.stdout), p.stdout
    else:
        _assert_skipped(repo, p, before)
        assert re.search(r"last run -?\d+h ago \(< 24h\)", p.stdout), p.stdout


def test_stale_unreadable_mtime_skips_like_the_typed_test_and_says_why(repo):
    _seed_log(repo, [_entry("g-old")], age_s=30 * 3600)
    _fail_for_log(repo, "stat")
    # The typed test's $(( )) breaks on the empty stat output and its `if` skips.
    assert _old(repo, OLD_STALE) == ["SKIP"]
    before = repo["log"].read_text(encoding="utf-8")
    p = _wrapper(repo, "--if-stale-hours", "24", "g-test-01", "routine")
    _assert_skipped(repo, p, before)
    assert "log age unreadable (stat rc=1" in p.stdout, p.stdout
    assert "fresh" not in p.stdout and "ago" not in p.stdout


@pytest.mark.parametrize("bad", [[], ["x"], ["-1"], ["2.5"], [""]])
def test_stale_bad_hours_exits_2_and_runs_nothing(repo, bad):
    p = _wrapper(repo, "--if-stale-hours", *bad)
    assert p.returncode == 2, p.stdout + p.stderr
    assert "usage:" in p.stderr and p.stdout == ""
    assert _collector_runs(repo) == 0 and not repo["log"].exists()


def test_two_gates_in_one_call_exit_2(repo):
    p = _wrapper(repo, "--if-stale-hours", "24", "--skip-if-audited", "g-test-01", "deep")
    assert p.returncode == 2 and "one gate per call" in p.stderr
    assert _collector_runs(repo) == 0 and not repo["log"].exists()


# ── --skip-if-audited ───────────────────────────────────────────────────────

def test_audited_absent_log_runs_like_the_typed_test(repo):
    assert _old(repo, OLD_AUDITED.replace("{goal}", "g-test-01")) == ["RUN"]
    p = _wrapper(repo, "--skip-if-audited", "g-test-01", "deep")
    _assert_ran(repo, p, 0)
    assert "no log file" in p.stdout


@pytest.mark.parametrize("last_line,decision", [
    (_entry("g-test-01"), "SKIP"),
    ('{"goal_id":"g-test-01"}', "SKIP"),          # the regex's ` *` allows no space
    (_entry("g-test-012"), "RUN"),                # the closing quote stops a prefix match
    (_entry("g-other"), "RUN"),
    ("not json at all", "RUN"),
    ('{"ts": "x", "goal_id": "g-test-01", "outc', "SKIP"),  # a torn line that names it
    ("", "RUN"),                                  # trailing blank line: tail -1 is empty
])
def test_audited_decision_matches_the_typed_test(repo, last_line, decision):
    _seed_log(repo, [_entry("g-test-01"), last_line])
    assert _old(repo, OLD_AUDITED.replace("{goal}", "g-test-01")) == [decision]
    before = repo["log"].read_text(encoding="utf-8")
    p = _wrapper(repo, "--skip-if-audited", "g-test-01", "deep")
    if decision == "RUN":
        _assert_ran(repo, p, 2)
        assert "does not name g-test-01" in p.stdout, p.stdout
    else:
        _assert_skipped(repo, p, before)
        assert "already audited for g-test-01" in p.stdout, p.stdout


def test_audited_unreadable_log_runs_like_the_typed_test_and_says_why(repo):
    _seed_log(repo, [_entry("g-test-01")])
    _fail_for_log(repo, "tail")
    # tail fails, grep sees nothing, and the typed test took its else branch.
    assert _old(repo, OLD_AUDITED.replace("{goal}", "g-test-01")) == ["RUN"]
    p = _wrapper(repo, "--skip-if-audited", "g-test-01", "deep")
    _assert_ran(repo, p, 1)
    assert "could not read the log's last line (tail rc=1)" in p.stdout, p.stdout


# ── no flag, and the callers ────────────────────────────────────────────────

def test_without_a_flag_nothing_is_printed_and_the_entry_lands(repo):
    _seed_log(repo, [_entry("g-test-01")], age_s=0)  # a gate would have skipped both ways
    p = _wrapper(repo, "g-test-01", "deep")
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")
    assert _collector_runs(repo) == 1
    lines = repo["log"].read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[-1])["goal_id"] == "g-test-01"


def test_callers_use_the_flags_not_typed_gates():
    skill = (ROOT / ".claude/skills/aspirations-state-update/SKILL.md").read_text(encoding="utf-8")
    digest = (ROOT / "core/config/state-update-audit-digest.md").read_text(encoding="utf-8")
    assert 'outcome-observation-run.sh --if-stale-hours 24 "{goal.id}" routine' in skill
    assert 'outcome-observation-run.sh --skip-if-audited "{goal.id}" "{outcome_class}"' in digest
    for text in (skill, digest):
        assert 'OBS_LOG="core/logs/outcome-observation-runs.jsonl"' not in text
