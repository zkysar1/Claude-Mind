"""Controls for core/scripts/strategic-scan-audits.py (aspirations-strategic-scan
Phases S4.5 and S4.6 in one call).

The runner replaces two fixed Bash calls the strategic-scan skill had the model
make one by one. What it must keep: each audit's own command line (both
--apply, so both still file exactly as before), the order, each audit's own
output verbatim, Python launches only (rb-225/rb-247), and that a failed audit
(non-zero exit, timeout, launch failure, empty output, a bug in the runner's
handling of it) is headed NOT RUN, never an empty section that reads as zero,
and never stops the other audit. Every audit here runs through an injected
runner or a temp script; no Mind store, daemon or goal is read or written.
"""
import importlib.util
import io
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (needs the path insert above)

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "core" / "scripts"
PY = SCRIPTS / "strategic-scan-audits.py"
SH = SCRIPTS / "strategic-scan-audits.sh"
SKILL = REPO_ROOT / ".claude" / "skills" / "aspirations-strategic-scan" / "SKILL.md"
RATIONALE = REPO_ROOT / "core" / "config" / "rationale" / "skill-reconsolidation-measurements.md"

_spec = importlib.util.spec_from_file_location("strategic_scan_audits", PY)
ssa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ssa)

S45 = ("silent-gap-audit.py", "--apply", "--output", "summary")
S46 = ("skill-evaluate.py", "reconsolidation", "--min-failures", "2", "--apply", "--summary")


def _stub(table, calls):
    """Runner returning table[script] = (rc, stdout, stderr, err); default clean."""
    def run(argv, timeout):
        calls.append((tuple(argv), timeout))
        return table.get(argv[0], (0, f"{argv[0]} line\n", "", None))
    return run


def _run(table=None):
    calls, out, err = [], io.StringIO(), io.StringIO()
    rc = ssa.run(runner=_stub(table or {}, calls), out=out, err_out=err)
    return rc, calls, out.getvalue(), err.getvalue()


def test_each_audit_keeps_its_phase_command_line_in_phase_order():
    rc, calls, out, err = _run()
    assert rc == 0
    assert [c[0] for c in calls] == [S45, S46]
    assert all(c[1] == ssa.CHILD_TIMEOUT_S for c in calls)
    assert out == ("== S4.5 silent-gap-audit (rc 0) ==\nsilent-gap-audit.py line\n"
                   "== S4.6 reconsolidation (rc 0) ==\nskill-evaluate.py line\n"
                   "== end: S4.5 ok; S4.6 ok ==\n")
    assert err == ""


def test_both_audits_together_end_inside_one_bash_call():
    """The skill gives the call 600000 ms: two hung audits must still leave the
    headers and the end line inside it."""
    assert len(ssa.AUDITS) == 2
    assert len(ssa.AUDITS) * ssa.CHILD_TIMEOUT_S <= 580


def test_output_passes_through_verbatim_and_clean_stderr_goes_to_stderr():
    body = "  counts: 0 NEW | 3 dedup\n\n  NEW [telemetry-stale] x: y\n"
    table = {"silent-gap-audit.py": (0, body, "warning: slow read\n", None),
             "skill-evaluate.py": (0, "COVERAGE-ONLY: no by counts", "", None)}
    _, _, out, err = _run(table)
    assert "== S4.5 silent-gap-audit (rc 0) ==\n" + body + "== S4.6" in out
    assert "== S4.6 reconsolidation (rc 0) ==\nCOVERAGE-ONLY: no by counts\n== end:" in out
    assert err == "warning: slow read\n"


def test_blind_rc_1_is_not_run_with_its_lines_and_stderr_and_s46_still_runs():
    table = {"silent-gap-audit.py": (1, "  counts\n  BLIND: the goal store returned 0 goals\n",
                                     "boom\n", None)}
    _, calls, out, err = _run(table)
    assert [c[0] for c in calls] == [S45, S46]
    assert ("== S4.5 silent-gap-audit: NOT RUN (rc 1) ==\n  counts\n"
            "  BLIND: the goal store returned 0 goals\n-- S4.5 stderr --\nboom\n") in out
    assert "== S4.6 reconsolidation (rc 0) ==\nskill-evaluate.py line\n" in out
    assert out.endswith("== end: S4.5 NOT RUN (rc 1); S4.6 ok ==\n")
    assert err == ""  # a failed audit's stderr is in its section, not repeated


def test_s46_read_error_rc_2_keeps_its_coverage_line_under_not_run():
    line = "COVERAGE-ONLY: yes (read_errors 1: agent/live: boom)\n>> Skill reconsolidation: 0\n"
    table = {"skill-evaluate.py": (2, line, "[skill-evaluate reconsolidation] goal store read failed\n", None)}
    _, _, out, _ = _run(table)
    assert "== S4.6 reconsolidation: NOT RUN (rc 2) ==\n" + line + "-- S4.6 stderr --\n" in out


def test_a_timed_out_audit_is_not_run_and_the_next_still_runs():
    table = {"silent-gap-audit.py": (None, "partial\n", "", "timeout 280s")}
    _, calls, out, _ = _run(table)
    assert len(calls) == 2
    assert "== S4.5 silent-gap-audit: NOT RUN (timeout 280s) ==\npartial\n== S4.6" in out
    assert out.endswith("== end: S4.5 NOT RUN (timeout 280s); S4.6 ok ==\n")


def test_a_launch_failure_or_an_empty_clean_exit_never_reads_as_an_empty_section():
    table = {"silent-gap-audit.py": (None, "", "", "could not start: [Errno 2] nope"),
             "skill-evaluate.py": (0, "  \n", "", None)}
    _, _, out, _ = _run(table)
    assert "== S4.5 silent-gap-audit: NOT RUN (could not start: [Errno 2] nope) ==\n(no output)\n" in out
    assert "== S4.6 reconsolidation: NOT RUN (rc 0, printed nothing) ==\n" in out
    for header in [ln for ln in out.splitlines() if ln.startswith("== S4.")]:
        assert "(rc 0) ==" not in header


def test_a_runner_bug_in_one_audit_is_reported_and_the_next_runs():
    def runner(argv, timeout):
        if argv[0] == "silent-gap-audit.py":
            raise RuntimeError("bad runner")
        return 0, "ok\n", "", None
    out = io.StringIO()
    assert ssa.run(runner=runner, out=out, err_out=io.StringIO()) == 0
    text = out.getvalue()
    assert "== S4.5 silent-gap-audit: NOT RUN (runner error: bad runner) ==\n" in text
    assert "== S4.6 reconsolidation (rc 0) ==\nok\n" in text


def test_a_long_stderr_keeps_its_tail():
    err = "".join(f"e{i}\n" for i in range(50))
    _, _, out, _ = _run({"skill-evaluate.py": (1, "", err, None)})
    assert "-- S4.6 stderr (last 20 of 50 lines) --\n" in out
    assert "e49\n" in out and "e29\n" not in out and "e30\n" in out


def test_real_runner_launches_this_python_never_bash_from_the_project_root(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return subprocess.CompletedProcess(cmd, 0, "x\n", "")
    monkeypatch.setattr(ssa.subprocess, "run", fake_run)
    assert ssa._run_python(list(S46), 7) == (0, "x\n", "", None)
    assert seen["cmd"][0] == sys.executable
    assert seen["cmd"][1] == str(SCRIPTS / "skill-evaluate.py")
    assert tuple(seen["cmd"][2:]) == S46[1:]
    assert "bash" not in Path(seen["cmd"][0]).name.lower()
    assert seen["kw"]["cwd"] == str(REPO_ROOT)
    assert seen["kw"]["timeout"] == 7
    assert seen["kw"].get("shell") is not True
    for argv in ssa.AUDITS:
        assert (SCRIPTS / argv["argv"][0]).is_file(), argv


def test_real_runner_reports_rc_timeout_and_launch_failure(tmp_path):
    (tmp_path / "rc.py").write_text("import sys\nprint('o')\nprint('e', file=sys.stderr)\nsys.exit(3)\n",
                                    encoding="utf-8")
    assert ssa._run_python(["rc.py", "--a"], 30, scripts_dir=tmp_path) == (3, "o\n", "e\n", None)
    (tmp_path / "slow.py").write_text("import time\nprint('early', flush=True)\ntime.sleep(30)\n",
                                      encoding="utf-8")
    rc, out, _, fail = ssa._run_python(["slow.py"], 2, scripts_dir=tmp_path)
    assert rc is None and fail == "timeout 2s"
    assert out in ("", "early\n")  # partial output when the platform hands it back


def test_launch_failure_is_caught(monkeypatch):
    def boom(cmd, **kw):
        raise OSError("no interpreter")
    monkeypatch.setattr(ssa.subprocess, "run", boom)
    assert ssa._run_python(list(S45), 5) == (None, "", "", "could not start: no interpreter")


def test_selftest_and_bad_arguments():
    r = subprocess.run([sys.executable, str(PY), "--selftest"], capture_output=True, text=True,
                       timeout=120, cwd=REPO_ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "strategic-scan-audits selftest: ok" in r.stdout
    r = subprocess.run([sys.executable, str(PY), "--bogus"], capture_output=True, text=True,
                       timeout=60, cwd=REPO_ROOT)
    assert r.returncode == 2


def test_wrapper_follows_the_repo_pattern():
    if os.name != "nt":  # Windows answers X_OK True for any file
        assert os.access(SH, os.X_OK)
        assert not os.access(PY, os.X_OK)
    lines = SH.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert lines[-5:] == [
        "set -euo pipefail",
        'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
        'cd "$PROJECT_ROOT"',
        'source "$CORE_ROOT/scripts/_platform.sh"',
        'exec python3 "$CORE_ROOT/scripts/strategic-scan-audits.py" "$@"',
    ]
    assert all(ln.startswith("#") for ln in lines[1:-5])
    r = subprocess.run([BASH, str(SH), "--selftest"], capture_output=True, text=True,
                       timeout=120, cwd=REPO_ROOT)
    assert r.returncode == 0, r.stderr
    assert "strategic-scan-audits selftest: ok" in r.stdout


def _section(text, start, end):
    return text[text.index(start):text.index(end)]


def test_skill_makes_the_one_call_and_no_longer_runs_either_audit_with_apply():
    text = SKILL.read_text(encoding="utf-8")
    s45 = _section(text, "## Phase S4.5:", "## Phase S4.6:")
    assert "Bash: py -3 core/scripts/strategic-scan-audits.py" in s45
    assert text.count("Bash: py -3 core/scripts/strategic-scan-audits.py") == 1
    assert "NOT RUN" in s45 and "BLIND" in s45 and "== end:" in s45
    s46 = _section(text, "## Phase S4.6:", "## Phase S5:")
    assert "COVERAGE-ONLY" in s46 and "skill-reconsolidation-measurements.md" in s46
    for ln in text.splitlines():
        if ln.startswith("Bash:"):
            assert "silent-gap-audit.py" not in ln and "skill-evaluate.py" not in ln, ln


def test_the_g_115_4215_marker_lives_in_the_rationale_not_the_skill():
    marker = "THE COMMAND NOW ENFORCES THE DISCRIMINATORS THIS MARKER"
    assert marker not in SKILL.read_text(encoding="utf-8")
    rat = RATIONALE.read_text(encoding="utf-8")
    assert rat.count(marker) == 1
    head = _section(rat, "## The g-115-4215 marker (moved from the skill)", "## Design (moved from the skill)")
    assert marker in head and "SO: RESOLVE EVERY MEMBER" in rat
