"""Tests for strategic-scan-open.py: runners are injected, no store, snapshot or tracker is read."""
import importlib.util
import io
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "strategic-scan-open.py"
WRAPPER = ROOT / "core" / "scripts" / "strategic-scan-open.sh"
SKILL = ROOT / ".claude" / "skills" / "aspirations-strategic-scan" / "SKILL.md"
spec = importlib.util.spec_from_file_location("strategic_scan_open", SCRIPT)
sso = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sso)


def skill_with(tmp_path, front="conventions: [aspirations, goal-schemas]"):
    p = tmp_path / "SKILL.md"
    p.write_text(f"---\nname: x\n{front}\n---\nbody\n", encoding="utf-8")
    return p


def runner_from(answers, calls):
    """answers maps the wrapper name to (rc, stdout, stderr, err) or an exception to raise."""
    def run(argv, timeout):
        calls.append((tuple(argv), timeout))
        a = answers[argv[0]]
        if isinstance(a, Exception):
            raise a
        return a
    return run


OK = {
    "load-conventions.sh": (0, "/w/core/config/conventions/aspirations.md\n", "", None),
    "strategic-scan-world.sh": (0, "REUSED snapshot ssw-1\nLEDGER OWNER: no\n", "", None),
    "strategic-scan-sensors.sh": (0, '{"selected": []}\n', "", None),
}


def go(tmp_path, answers, front="conventions: [aspirations, goal-schemas]", clock=None):
    calls, out = [], io.StringIO()
    kw = {"clock": clock} if clock else {}
    assert sso.run(runner=runner_from(answers, calls), out=out,
                   skill_path=skill_with(tmp_path, front), **kw) == 0
    return out.getvalue(), calls


def test_runs_the_three_step_commands_in_order_with_their_own_arguments_and_caps(tmp_path):
    text, calls = go(tmp_path, OK)
    assert calls == [
        (("load-conventions.sh", "aspirations", "goal-schemas"), 30),
        (("strategic-scan-world.sh", "ensure", "--record"), 200),
        (("strategic-scan-sensors.sh", "--json", "--fleet", "--entries", "3", "--coverage"), 200),
    ]
    heads = re.findall(r"^== .* ==$", text, re.M)
    assert heads == ["== conventions (rc 0) ==", "== world (rc 0) ==", "== sensors (rc 0) ==",
                     "== end: conventions rc 0; world rc 0; sensors rc 0 =="]
    assert "== world (rc 0) ==\nREUSED snapshot ssw-1\nLEDGER OWNER: no\n" in text
    assert '== sensors (rc 0) ==\n{"selected": []}\n' in text


def test_world_rc_4_is_an_answer_and_its_stderr_stays_in_its_section(tmp_path):
    answers = dict(OK, **{"strategic-scan-world.sh": (
        4, "COMPUTED\nLEDGER BLOCK:\n### x\n", "NOT RECORDED -- append the printed LEDGER BLOCK by hand", None)})
    text, _ = go(tmp_path, answers)
    assert ("== world (rc 4) ==\nCOMPUTED\nLEDGER BLOCK:\n### x\n-- world stderr --\n"
            "NOT RECORDED -- append the printed LEDGER BLOCK by hand\n") in text
    assert "world rc 4;" in text


def test_a_failing_child_is_not_run_with_its_output_and_the_next_still_runs(tmp_path):
    answers = dict(OK, **{
        "strategic-scan-world.sh": (2, "controls: s3_active_nonzero FAIL\n", "nothing published", None),
        "strategic-scan-sensors.sh": (2, "", "compact not found: /x", None)})
    text, calls = go(tmp_path, answers)
    assert len(calls) == 3
    assert ("== world: NOT RUN (rc 2) ==\ncontrols: s3_active_nonzero FAIL\n"
            "-- world stderr --\nnothing published\n") in text
    assert "== sensors: NOT RUN (rc 2) ==\n-- sensors stderr --\ncompact not found: /x\n" in text
    assert text.rstrip().endswith(
        "== end: conventions rc 0; world NOT RUN (rc 2); sensors NOT RUN (rc 2) ==")


def test_timeouts_launch_failures_silence_and_runner_bugs_are_never_a_clean_section(tmp_path):
    answers = {
        "load-conventions.sh": (1, "", "Traceback\nboom", None),
        "strategic-scan-world.sh": (None, "partial\n", "", "timeout 200s"),
        "strategic-scan-sensors.sh": (0, "  \n", "", None)}
    text, _ = go(tmp_path, answers)
    assert "== conventions: NOT RUN (rc 1) ==\n-- conventions stderr --\nTraceback\nboom\n" in text
    assert "(all in context)" not in text
    assert "== world: NOT RUN (timeout 200s) ==\npartial\n" in text
    assert "== sensors: NOT RUN (rc 0, printed nothing) ==\n(no output)\n" in text
    text, calls = go(tmp_path, dict(OK, **{"strategic-scan-world.sh": RuntimeError("bad")}))
    assert "== world: NOT RUN (runner error: bad) ==" in text and len(calls) == 3
    assert "== sensors (rc 0) ==" in text


def test_conventions_silence_reads_as_all_in_context_only_when_quick(tmp_path):
    quiet = dict(OK, **{"load-conventions.sh": (0, "", "", None)})
    text, _ = go(tmp_path, quiet)
    assert "== conventions (rc 0) ==\n(all in context)\n" in text
    ticks = iter([0.0, 9.5] + [0.0] * 10)
    text, _ = go(tmp_path, quiet, clock=lambda: next(ticks))
    assert "== conventions: NOT RUN (rc 0, printed nothing after 10s" in text
    assert "(all in context)" not in text and "(no output)" in text


def test_a_front_matter_naming_no_conventions_skips_the_check_and_is_not_run(tmp_path):
    for front in ("conventions: []", "other: 1", "conventions: aspirations"):
        text, calls = go(tmp_path, OK, front=front)
        assert [c[0][0] for c in calls] == ["strategic-scan-world.sh", "strategic-scan-sensors.sh"]
        assert "== conventions: NOT RUN (no conventions: in front matter) ==\n(no output)\n" in text
        assert "(all in context)" not in text
        assert "conventions NOT RUN (no conventions: in front matter); world rc 0" in text


def test_the_skill_front_matter_names_the_conventions_step_0_loaded():
    assert sso.convention_names(SKILL) == ["aspirations", "goal-schemas", "tree-retrieval", "infrastructure"]
    assert sso.SKILL == SKILL


def test_caps_fit_the_skill_call_timeout():
    total = sum(c["timeout"] for c in sso.CHILDREN)
    assert total <= 450, total
    assert "strategic-scan-open.sh   # timeout 480000" in SKILL.read_text(encoding="utf-8")


def test_run_sh_names_a_timeout_and_a_missing_wrapper(tmp_path):
    (tmp_path / "slow.sh").write_text("sleep 20\n", encoding="utf-8")
    (tmp_path / "ok.sh").write_text('echo "args $*"\necho note >&2\n', encoding="utf-8")
    rc, out, err, why = sso._run_sh(["slow.sh"], 1, scripts_dir=tmp_path)
    assert rc is None and why == "timeout 1s"
    assert sso._run_sh(["ok.sh", "a", "b"], 30, scripts_dir=tmp_path) == (0, "args a b\n", "note\n", None)
    rc, _, _, why = sso._run_sh(["missing.sh"], 30, scripts_dir=tmp_path)
    assert rc not in (0, None) and why is None


def test_selftest_passes_and_bad_arguments_exit_2(tmp_path):
    env = dict(os.environ, TMPDIR=str(tmp_path))
    r = subprocess.run([sys.executable, str(SCRIPT), "--selftest"], capture_output=True, text=True,
                       timeout=120, env=env)
    assert r.returncode == 0 and "selftest: ok" in r.stdout, r.stdout + r.stderr
    r = subprocess.run([sys.executable, str(SCRIPT), "--bogus"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 2


def test_wrapper_follows_the_repo_pattern():
    assert os.access(WRAPPER, os.X_OK)
    lines = WRAPPER.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert lines[-5:] == [
        "set -euo pipefail",
        'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
        'cd "$PROJECT_ROOT"',
        'source "$CORE_ROOT/scripts/_platform.sh"',
        'exec python3 "$CORE_ROOT/scripts/strategic-scan-open.py" "$@"',
    ]
    assert all(ln.startswith("#") for ln in lines[1:-5])


def test_skill_opens_with_the_one_call_and_keeps_each_by_hand_fallback():
    skill = SKILL.read_text(encoding="utf-8")
    head = skill.split("## Phase S1")[0]
    step0 = head[head.index("## Step 0:"):head.index("## Step 0.5:")]
    assert "`== conventions` section" in step0 and "NOT RUN" in step0
    assert "`Bash: load-conventions.sh` with each name from the `conventions:` front matter." in step0
    assert head.count("Bash: bash core/scripts/strategic-scan-open.sh") == 1
    assert "Bash: bash core/scripts/strategic-scan-world.sh" not in skill
    assert "no world section: run strategic-scan-world.sh ensure --record" in head
    assert "IF == world (rc 0) or (rc 4):" in head and "ELSE:         # world NOT RUN:" in head
    s1 = skill.split("## Phase S1")[1].split("## Phase S2")[0]
    assert s1.count("strategic-scan-sensors.sh --json --fleet --entries 3 --coverage") == 1
    fallback = s1[s1.index("== sensors (rc 0) JSON"):s1.index("recurring_goals = [")]
    assert "NOT RUN (rc 2) is rc 2" in fallback and "or none:" in fallback
    assert "\nBash: bash core/scripts/strategic-scan-sensors.sh --json --fleet --entries 3 --coverage\n" in fallback
