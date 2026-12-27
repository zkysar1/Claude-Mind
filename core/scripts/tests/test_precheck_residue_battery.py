"""Controls for core/scripts/precheck-residue-battery.sh (aspirations-precheck
Phase 0-pre.0 early block, Phase 0.5.0-pre2 late block).

The battery replaces eight fixed Bash calls the precheck skill had the model make
one by one. What it must keep: each lane's own command and order, each lane's own
output, that one lane's failure (non-zero exit, timeout, spawn error, even a
bug in the battery's handling of it) never hides the next lane's result, that no
block outlives its call, and that a guardrail pass cut short never reads as done. Every
lane here runs through an injected runner or a temp script; no Mind store, daemon
or git state is read or written.
"""
import importlib.util
import io
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (needs the path insert above)

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "core" / "scripts"
PY = SCRIPTS / "precheck-residue-battery.py"
SH = SCRIPTS / "precheck-residue-battery.sh"
SKILL = REPO_ROOT / ".claude" / "skills" / "aspirations-precheck" / "SKILL.md"

_spec = importlib.util.spec_from_file_location("precheck_residue_battery", PY)
prb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prb)


def _stub(table, calls):
    """Runner returning table[script] = (rc, stdout, stderr, err); default clean."""
    def run(argv, timeout, stdin_text=None):
        calls.append((tuple(argv), stdin_text))
        return table.get(argv[0], (0, "", "", None))
    return run


def _run(block, table=None, world_dir=""):
    calls, out, err = [], io.StringIO(), io.StringIO()
    rc = prb.run(block, runner=_stub(table or {}, calls), world_dir=world_dir,
                 out=out, err_out=err)
    return rc, calls, out.getvalue(), err.getvalue()


def _caps(block):
    return [lane.get("timeout", prb.LANE_TIMEOUT_S)
            for lane in prb.BLOCKS[block] for _ in lane["cmds"]]


def test_a_block_whose_every_command_hangs_still_ends_inside_one_call():
    """Each block's call allows 600 s (the Bash tool's maximum): a block that could
    outlive it would lose the status line of every lane. So the sum of each block's
    per-command caps stays 20 s inside the call, and the shared deadline that stops
    every cap is that same 580 s."""
    assert (_caps("early"), _caps("late")) == ([80] * 7, [80, 80, 300]), \
        "a cap changed or a command joined a block: re-check the budget"
    assert prb.BLOCK_BUDGET_S == 580
    for block in prb.BLOCKS:
        assert sum(_caps(block)) <= prb.BLOCK_BUDGET_S, block
    # Step 0's conventions lane (--conventions, early only) adds its own 15 s cap
    assert prb.CONVENTIONS_TIMEOUT_S + sum(_caps("early")) <= prb.BLOCK_BUDGET_S
    text = SKILL.read_text(encoding="utf-8")
    for block, flags in (("early", " --conventions"), ("late", "")):
        assert f"precheck-residue-battery.sh --block {block}{flags}   # timeout 600000" in text


def _timed_stub(calls, hang=(), slow=False):
    """Runner on a fake clock: a command in `hang` times out at its cap; with `slow`
    every other command also takes its whole cap, then exits 0."""
    now = [0.0]

    def clock():
        return now[0]

    def run(argv, timeout, stdin_text=None):
        calls.append((argv[0], timeout))
        if argv[0] in hang:
            now[0] += timeout
            return None, "", "", f"timeout {timeout}s"
        now[0] += timeout if slow else 0
        return 0, "", "", None
    return run, clock


def test_every_command_keeps_its_own_cap_when_each_runs_to_it():
    for block in prb.BLOCKS:
        calls = []
        runner, clock = _timed_stub(calls, slow=True)
        out = io.StringIO()
        prb.run(block, runner=runner, world_dir="", out=out, err_out=io.StringIO(), clock=clock)
        assert [t for _, t in calls] == _caps(block), block  # the deadline cut nothing
        assert clock() <= prb.BLOCK_BUDGET_S
        assert f"[residue-battery] {block}: " in out.getvalue()


def test_the_shared_deadline_cuts_later_commands_and_still_prints_the_summary(monkeypatch):
    calls = []
    runner, clock = _timed_stub(calls, hang={"self-drift-gate.sh"})
    monkeypatch.setattr(prb, "BLOCK_BUDGET_S", 150)
    prb.run("late", runner=runner, world_dir="", out=io.StringIO(), err_out=io.StringIO(),
            clock=clock)
    assert calls == [("self-drift-gate.sh", 80), ("load-conventions.sh", 70),
                     ("precheck-guardrail-pass.sh", 70)]  # each cut to the time left
    calls.clear()
    monkeypatch.setattr(prb, "BLOCK_BUDGET_S", 80)
    out = io.StringIO()
    prb.run("late", runner=runner, world_dir="", out=out, err_out=io.StringIO(), clock=clock)
    text = out.getvalue()
    assert calls == [("self-drift-gate.sh", 80)]  # nothing left: the rest never start
    assert "[residue] signal-refresh (phase 0.5.0-pre): failed (block deadline)" in text
    assert "guardrails: not run (block deadline)" in text
    assert text.rstrip().endswith("[residue-battery] late: 3 lanes, 0 surfaced, 3 failed")


def test_early_block_runs_each_phase_command_unchanged_in_phase_order():
    rc, calls, out, _ = _run("early")
    assert rc == 0
    assert [c[0] for c in calls] == [
        ("team-state-read.sh", "--json"), ("partner-snapshot.sh",),
        ("belief-contradiction-check.sh",),
        ("wm-read.sh", "loop_state", "--json"), ("boredom-surface.sh",),
        ("stash-carryover-probe.sh",), ("branch-stall-probe.sh",)]
    lanes = re.findall(r"^\[residue\] (\S+) \(phase (\S+)\): ok$", out, re.M)
    assert lanes == [("partner", "0-pre.0"), ("belief", "0-pre.0a"),
                     ("boredom", "0-pre.0b"), ("stash", "0-pre.0c"),
                     ("branch-stall", "0-pre.0c.5")]
    assert out.rstrip().endswith("[residue-battery] early: 5 lanes, 0 surfaced, 0 failed")


_PASS = (0, ("▸ 0.5a matched=3 hints=1 hints_run=0 alerts=0\n"
             '{"hints_run": 0, "note": "0.5a matched=3 hints=1 hints_run=0 alerts=0"}\n'), "", None)


def test_late_block_runs_self_drift_then_signal_refresh_then_the_guardrail_pass():
    rc, calls, out, _ = _run("late", {"precheck-guardrail-pass.sh": _PASS})
    assert rc == 0
    assert [c[0] for c in calls] == [("self-drift-gate.sh",),
                                     ("load-conventions.sh", "signal-refresh"),
                                     ("precheck-guardrail-pass.sh",)]
    assert "[residue] self-drift (phase 0.5.0-pre2): ok" in out
    assert "[residue] signal-refresh (phase 0.5.0-pre): ok" in out
    assert ("▸ 0.5a matched=3 hints=1 hints_run=0 alerts=0\n" + _PASS[1].splitlines()[1] +
            "\n[residue] guardrail (phase 0.5a): surfaced (2 lines)\n") in out
    assert "not run" not in out
    assert out.rstrip().endswith("[residue-battery] late: 3 lanes, 1 surfaced, 0 failed")


def test_a_guardrail_pass_that_did_not_finish_never_reads_as_done():
    for result, why in (((None, "", "", "timeout 300s"), "timeout 300s"),
                        ((None, "", "", "error: no bash"), "error: no bash"),
                        ((1, _PASS[1], "", None), "rc 1"),
                        ((0, "▸ 0.5a matched=3 hints=1\n", "", None), "unparseable output"),
                        ((0, "", "", None), "unparseable output"),
                        ((0, "[1, 2]\n", "", None), "unparseable output")):
        rc, _, out, _ = _run("late", {"precheck-guardrail-pass.sh": result})
        assert rc == 0
        assert (f"guardrails: not run ({why})\n"
                f"[residue] guardrail (phase 0.5a): failed ({why})\n") in out, why
        assert "[residue-battery] late: 3 lanes" in out


def test_a_hung_guardrail_pass_gets_its_own_300s_cap_and_the_block_still_ends():
    calls = []
    runner, clock = _timed_stub(calls, hang={"precheck-guardrail-pass.sh"})
    out = io.StringIO()
    assert prb.run("late", runner=runner, world_dir="", out=out, err_out=io.StringIO(),
                   clock=clock) == 0
    assert calls[-1] == ("precheck-guardrail-pass.sh", 300)
    assert "guardrails: not run (timeout 300s)" in out.getvalue()
    assert out.getvalue().rstrip().endswith("late: 3 lanes, 0 surfaced, 1 failed")


def test_a_battery_bug_in_the_guardrail_lane_still_says_not_run():
    def runner(argv, timeout, stdin_text=None):
        if argv[0] == "precheck-guardrail-pass.sh":
            raise RuntimeError("bad runner")
        return 0, "", "", None
    out = io.StringIO()
    prb.run("late", runner=runner, world_dir="", out=out, err_out=io.StringIO())
    assert ("guardrails: not run (battery error: bad runner)\n[residue] guardrail "
            "(phase 0.5a): failed (battery error: bad runner)") in out.getvalue()


def test_a_pipeline_feeds_each_stdout_to_the_next_command():
    table = {"team-state-read.sh": (0, '{"agent_status": {"bravo": {}}}', "", None),
             "wm-read.sh": (0, '{"signals": {}}', "", None)}
    _, calls, _, _ = _run("early", table)
    stdin_of = {c[0][0]: c[1] for c in calls}
    assert stdin_of["partner-snapshot.sh"] == '{"agent_status": {"bravo": {}}}'
    assert stdin_of["boredom-surface.sh"] == '{"signals": {}}'
    assert stdin_of["team-state-read.sh"] is None


def test_lane_output_passes_through_above_its_status_line():
    table = {"partner-snapshot.sh": (0, "partner bravo: claims g-7\ninbox: 2\n", "", None),
             "branch-stall-probe.sh": (0, "▸ DETACHED HEAD: re-attach\n", "", None)}
    _, _, out, _ = _run("early", table)
    assert ("partner bravo: claims g-7\ninbox: 2\n"
            "[residue] partner (phase 0-pre.0): surfaced (2 lines)\n") in out
    assert ("▸ DETACHED HEAD: re-attach\n"
            "[residue] branch-stall (phase 0-pre.0c.5): surfaced (1 line)\n") in out
    assert "early: 5 lanes, 2 surfaced, 0 failed" in out


def test_one_lane_failing_never_hides_the_next_lanes_result():
    table = {"belief-contradiction-check.sh": (4, "half a line\n", "trace\n", None),
             "wm-read.sh": (None, "", "", "timeout 120s"),
             "stash-carryover-probe.sh": (0, "WARN: 1 stash\n", "", None)}
    rc, calls, out, err = _run("early", table)
    assert rc == 0
    assert "[residue] belief (phase 0-pre.0a): failed (rc 4)" in out
    assert "half a line" in out  # what it printed before failing is still shown
    assert "trace" in err
    # a producer that could not finish stops ITS pipeline, not the block
    assert "[residue] boredom (phase 0-pre.0b): failed (timeout 120s: wm-read.sh)" in out
    assert ("boredom-surface.sh",) not in [c[0] for c in calls]
    assert "WARN: 1 stash\n[residue] stash (phase 0-pre.0c): surfaced (1 line)" in out
    assert "[residue] branch-stall (phase 0-pre.0c.5): ok" in out
    assert "early: 5 lanes, 1 surfaced, 2 failed" in out


def test_a_failed_producer_still_feeds_the_consumer_like_a_shell_pipe():
    table = {"team-state-read.sh": (1, "{}", "daemon down\n", None),
             "partner-snapshot.sh": (0, "", "", None)}
    _, calls, out, err = _run("early", table)
    assert ("partner-snapshot.sh",) in [c[0] for c in calls]
    assert "[residue] partner (phase 0-pre.0): failed (rc 1: team-state-read.sh)" in out
    assert "daemon down" in err


def test_a_battery_bug_in_one_lane_is_reported_and_the_next_lane_runs():
    def runner(argv, timeout, stdin_text=None):
        if argv[0] == "belief-contradiction-check.sh":
            raise RuntimeError("bad runner")
        return 0, "", "", None
    out = io.StringIO()
    assert prb.run("early", runner=runner, world_dir="", out=out, err_out=io.StringIO()) == 0
    text = out.getvalue()
    assert "[residue] belief (phase 0-pre.0a): failed (battery error: bad runner)" in text
    assert "[residue] branch-stall (phase 0-pre.0c.5): ok" in text


def test_self_drift_stderr_stays_discarded_as_the_phase_did():
    table = {"self-drift-gate.sh": (1, "", "ERROR: MIND_AGENT not set\n", None),
             "load-conventions.sh": (0, "", "kept\n", None)}
    _, _, out, err = _run("late", table)
    assert "MIND_AGENT not set" not in err and "kept" in err
    assert "[residue] self-drift (phase 0.5.0-pre2): failed (rc 1)" in out
    assert "[residue] signal-refresh (phase 0.5.0-pre): ok" in out


def test_signal_refresh_names_the_world_convention_when_it_exists(tmp_path):
    (tmp_path / "conventions").mkdir()
    conv = tmp_path / "conventions" / "signal-refresh.md"
    conv.write_text("## Step 1\n", encoding="utf-8")
    table = {"load-conventions.sh": (0, f"{conv}\n", "", None)}
    _, _, out, _ = _run("late", table, world_dir=str(tmp_path))
    assert f"{conv}\n▸ signal-refresh: world convention exists ({conv})" in out
    assert "[residue] signal-refresh (phase 0.5.0-pre): surfaced (2 lines)" in out


def test_signal_refresh_without_a_world_convention_is_ok(tmp_path):
    _, _, out, _ = _run("late", world_dir=str(tmp_path))
    assert "▸ signal-refresh" not in out
    assert "[residue] signal-refresh (phase 0.5.0-pre): ok" in out
    _, _, out, _ = _run("late", world_dir="")  # WORLD_DIR unset: absent, as `test -f` read it
    assert "[residue] signal-refresh (phase 0.5.0-pre): ok" in out


def test_iteration_open_lanes_stay_out_of_the_battery():
    # The recurring safety net and monitor-stale lanes run in iteration-open's
    # medium battery (test_iteration_open_medium_lanes); running them here too
    # would apply them twice.
    names = {argv[0] for b in prb.BLOCKS.values() for s in b for argv in s["cmds"]}
    assert not {n for n in names if "recover-recurring" in n or "monitor-stale" in n}
    for n in names:
        assert (SCRIPTS / n).is_file(), n


def test_real_runner_feeds_stdin_and_reports_rc_and_timeout(tmp_path):
    ok = tmp_path / "echo.sh"
    ok.write_text("#!/usr/bin/env bash\ncat; echo; echo err >&2; exit 3\n", encoding="utf-8")
    rc, out, err, fail = prb._run_bash([str(ok)], 30, "piped")
    assert (rc, out, err.strip(), fail) == (3, "piped\n", "err", None)
    slow = tmp_path / "slow.sh"
    slow.write_text("#!/usr/bin/env bash\nsleep 5\n", encoding="utf-8")
    rc, out, err, fail = prb._run_bash([str(slow)], 1)
    assert rc is None and fail == "timeout 1s"


def test_selftest_through_the_wrapper():
    assert os.access(SH, os.X_OK)
    assert not os.access(PY, os.X_OK)
    r = subprocess.run([BASH, str(SH), "--selftest"], capture_output=True, text=True,
                       timeout=60, cwd=REPO_ROOT)
    assert r.returncode == 0, r.stderr
    assert "precheck-residue-battery selftest: ok" in r.stdout


_EARLY_CMDS = [("team-state-read.sh", "--json"), ("partner-snapshot.sh",),
               ("belief-contradiction-check.sh",),
               ("wm-read.sh", "loop_state", "--json"), ("boredom-surface.sh",),
               ("stash-carryover-probe.sh",), ("branch-stall-probe.sh",)]


def _skill(tmp_path, front):
    p = tmp_path / "SKILL.md"
    p.write_text(front, encoding="utf-8")
    return p


def _run_conv(skill_path, table=None, runner=None, clock=time.monotonic):
    calls, out, err = [], io.StringIO(), io.StringIO()
    rc = prb.run("early", runner=runner or _stub(table or {}, calls), world_dir="",
                 out=out, err_out=err, clock=clock, conventions=True, skill_path=skill_path)
    return rc, calls, out.getvalue(), err.getvalue()


def test_conventions_lane_runs_first_with_the_front_matter_names(tmp_path):
    skill = _skill(tmp_path, "---\nname: x\nconventions: [aspirations, infrastructure, goal-schemas]\n---\n")
    rc, calls, out, _ = _run_conv(skill)
    assert rc == 0
    assert [c[0] for c in calls] == [
        ("load-conventions.sh", "aspirations", "infrastructure", "goal-schemas")] + _EARLY_CMDS
    assert out.startswith("[residue] conventions (phase 0): ok\n")  # ok = all in context
    assert out.rstrip().endswith("[residue-battery] early: 6 lanes, 0 surfaced, 0 failed")


def test_conventions_lane_has_its_own_15s_cap_and_the_early_block_still_fits(tmp_path):
    skill = _skill(tmp_path, "---\nconventions: [aspirations]\n---\n")
    calls = []
    runner, clock = _timed_stub(calls, slow=True)
    _run_conv(skill, runner=runner, clock=clock)
    assert [t for _, t in calls] == [15] + _caps("early")  # the deadline cut nothing
    assert clock() <= prb.BLOCK_BUDGET_S


def test_conventions_paths_pass_through_above_the_lane_status(tmp_path):
    skill = _skill(tmp_path, "---\nconventions: [aspirations, goal-schemas]\n---\n")
    table = {"load-conventions.sh": (0, "/r/core/config/conventions/aspirations.md\n"
                                        "/r/core/config/conventions/goal-schemas.md\n", "", None)}
    _, _, out, _ = _run_conv(skill, table)
    assert ("/r/core/config/conventions/aspirations.md\n/r/core/config/conventions/goal-schemas.md\n"
            "[residue] conventions (phase 0): surfaced (2 lines)\n") in out
    assert "early: 6 lanes, 1 surfaced, 0 failed" in out


def test_a_conventions_check_that_did_not_finish_is_failed_never_ok(tmp_path):
    skill = _skill(tmp_path, "---\nconventions: [aspirations]\n---\n")
    for result, why in (((1, "", "tracker boom\n", None), "rc 1"),
                        ((None, "", "", "timeout 15s"), "timeout 15s"),
                        ((None, "", "", "error: no bash"), "error: no bash")):
        _, calls, out, err = _run_conv(skill, {"load-conventions.sh": result})
        assert f"[residue] conventions (phase 0): failed ({why})\n" in out, why
        assert "conventions (phase 0): ok" not in out
        assert [c[0] for c in calls][1:] == _EARLY_CMDS  # the other lanes still run
        assert "early: 6 lanes, 0 surfaced, 1 failed" in out


def test_an_unreadable_or_empty_front_matter_fails_the_lane_and_runs_nothing_for_it(tmp_path):
    for i, front in enumerate(("---\nconventions: []\n---\n", "---\nname: x\n---\n",
                               "no front matter\n", "---\nconventions: aspirations\n---\n",
                               "---\nconventions: [aspirations, 3]\n---\n", "---\n: [\n---\n")):
        sub = tmp_path / str(i)
        sub.mkdir()
        _, calls, out, _ = _run_conv(_skill(sub, front))
        assert out.startswith("[residue] conventions (phase 0): failed "
                              "(no conventions: in front matter)\n"), front
        assert [c[0] for c in calls] == _EARLY_CMDS, front
        assert "early: 6 lanes, 0 surfaced, 1 failed" in out, front
    _, calls, out, _ = _run_conv(tmp_path / "missing.md")
    assert "[residue] conventions (phase 0): failed (no conventions: in front matter)" in out


def test_conventions_names_come_from_the_precheck_skill_front_matter():
    spec, why = prb.conventions_lane()
    assert why is None and prb.CONVENTIONS_SKILL == SKILL
    assert spec["cmds"] == (("load-conventions.sh", "aspirations", "infrastructure", "goal-schemas"),)
    assert (spec["lane"], spec["phase"], spec["timeout"]) == ("conventions", "0", 15)


def test_conventions_flag_is_early_only_and_absent_means_the_block_as_before(monkeypatch):
    seen = []
    monkeypatch.setattr(prb, "run", lambda block, conventions=False: seen.append((block, conventions)) or 0)
    assert prb.main(["--block", "early"]) == 0
    assert prb.main(["--block", "early", "--conventions"]) == 0
    assert prb.main(["--conventions", "--block", "early"]) == 0
    assert seen == [("early", False), ("early", True), ("early", True)]
    for argv in (["--block", "late", "--conventions"], ["--selftest", "--conventions"]):
        try:
            prb.main(argv)
        except SystemExit as exc:
            assert exc.code == 2, argv
        else:
            raise AssertionError(argv)


def test_step_0_names_the_lane_and_its_fallback_not_the_battery_call():
    text = SKILL.read_text(encoding="utf-8")
    step0 = _section(text, "**Step 0: Load Conventions**", "**Step 0-open:")
    assert "`[residue] conventions`" in step0 and "`failed`" in step0
    assert "`Bash: load-conventions.sh` with each name from the `conventions:` front matter" in step0
    assert "precheck-residue-battery" not in step0


def _section(text, start, end):
    return text[text.index(start):text.index(end)]


def test_skill_calls_each_block_at_its_phase_and_keeps_each_lane_command():
    text = SKILL.read_text(encoding="utf-8")
    early = _section(text, "## Phase 0-pre.0: Live Partner Snapshot", "## Phase 0-pre.0a:")
    assert "Bash: bash core/scripts/precheck-residue-battery.sh --block early" in early
    late = _section(text, "## Phase 0.5.0-pre2:", "## Phase 0.5.0-pre:")
    assert "Bash: bash core/scripts/precheck-residue-battery.sh --block late" in late
    assert text.count("precheck-residue-battery.sh --block") == 2
    # each lane's own command stays in its own phase section, the fallback when
    # the battery itself fails
    for start, end, cmd in (
            ("## Phase 0-pre.0a:", "## Phase 0-pre.0b:", "bash core/scripts/belief-contradiction-check.sh"),
            ("## Phase 0-pre.0c.5:", "## Phase 0-pre.0d:", "bash core/scripts/branch-stall-probe.sh"),
            ("## Phase 0.5.0-pre2:", "## Phase 0.5.0-pre:", "bash core/scripts/self-drift-gate.sh 2>/dev/null || true"),
            ("## Phase 0.5.0-pre:", "## Phase 0.5.0:", "load-conventions.sh signal-refresh"),
            ("## Phase 0.5a:", "## Phase 0.5b:", "Bash: bash core/scripts/precheck-guardrail-pass.sh"),
            ("## Phase 0.5a:", "## Phase 0.5b:", "`guardrails: not run`"),
            ("## Phase 0.5a:", "## Phase 0.5b:",
             "guardrail-check.sh --context any --phase pre-selection --type both")):
        assert cmd in _section(text, start, end), cmd
    # verification-checklist item 59: each exactly once
    assert text.count("Phase 0-pre.0c.5") == 1
    assert text.count("branch-stall-probe.sh") == 1
    assert text.count("Branch-Stall / Detached-HEAD Probe") == 1


def test_phase_1_names_no_undefined_function():
    body = _section(SKILL.read_text(encoding="utf-8"),
                    "## Phase 1: Recurring Goal Check", "## Phase 2:")
    assert "check_recurring_goals" not in body
    assert "Recurring Goal Safety Net" in body
