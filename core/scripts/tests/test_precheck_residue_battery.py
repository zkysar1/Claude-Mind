"""Controls for core/scripts/precheck-residue-battery.sh (aspirations-precheck
Phase 0-pre.0 early block, Phase 0.5.0-pre2 late block).

The battery replaces seven fixed Bash calls the precheck skill had the model make
one by one. What it must keep: each lane's own command and order, each lane's own
output, and that one lane's failure (non-zero exit, timeout, spawn error, even a
bug in the battery's handling of it) never hides the next lane's result. Every
lane here runs through an injected runner or a temp script; no Mind store, daemon
or git state is read or written.
"""
import importlib.util
import io
import os
import re
import subprocess
import sys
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


def test_a_block_whose_every_command_hangs_still_ends_inside_one_call():
    """One Bash call ends at 600 s: a block that could outlive it would lose the
    status line of every lane, so the per-command cap times the longest block's
    command count must stay under it."""
    worst = max(sum(len(lane["cmds"]) for lane in lanes) for lanes in prb.BLOCKS.values())
    assert worst == 7, "a command joined the longest block: re-check the cap"
    assert worst * prb.LANE_TIMEOUT_S <= 580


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


def test_late_block_runs_self_drift_then_signal_refresh():
    rc, calls, out, _ = _run("late")
    assert rc == 0
    assert [c[0] for c in calls] == [("self-drift-gate.sh",),
                                     ("load-conventions.sh", "signal-refresh")]
    assert "[residue] self-drift (phase 0.5.0-pre2): ok" in out
    assert "[residue] signal-refresh (phase 0.5.0-pre): ok" in out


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
            ("## Phase 0.5.0-pre:", "## Phase 0.5.0:", "load-conventions.sh signal-refresh")):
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
