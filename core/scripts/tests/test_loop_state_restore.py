"""Tests for loop-state-restore.py: runners are injected, no WM or meta store is touched."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("loop_state_restore", SCRIPTS / "loop-state-restore.py")
lsr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lsr)
from _loop_state_defaults import defaults  # noqa: E402


REPO = SCRIPTS.parents[1]


class Runner:
    def __init__(self, wm="null", wm_rc=0, meta=None, bump_rc=0, meta_rc=0, meta_raises=False):
        self.calls, self.wm, self.wm_rc, self.bump_rc = [], wm, wm_rc, bump_rc
        self.meta = meta if meta is not None else {"session_count": 41}
        self.meta_rc, self.meta_raises = meta_rc, meta_raises

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script == "wm-read.sh":
            return subprocess.CompletedProcess([], self.wm_rc, self.wm, "boom" if self.wm_rc else "")
        if script == "aspirations-read.sh":
            if self.meta_raises:
                raise OSError("no daemon")
            return subprocess.CompletedProcess([], self.meta_rc, json.dumps(self.meta),
                                               "meta down" if self.meta_rc else "")
        if script == "aspirations-meta-update.sh":
            return subprocess.CompletedProcess([], self.bump_rc, "", "")
        raise AssertionError(script)


def test_continuing_iteration_maps_counters_and_writes_nothing():
    state = {**defaults(), "goals_completed": 7, "productive_goals": 5, "evolutions": 1,
             "last_evolution_at": 4, "alignment_check_at": 2, "touched": ["asp-1"],
             "signals": {"routine_streak_global": 3}}
    r = Runner(wm=json.dumps(state))
    out, rc = lsr.restore(run=r)
    assert rc == 0 and out["first_iteration"] is False
    assert out["goals_completed_this_session"] == 7 and out["last_evolution_goal_count"] == 4
    assert out["aspirations_touched_this_session"] == ["asp-1"]
    assert out["session_signals"] == {"routine_streak_global": 3}
    assert [c[0] for c in r.calls] == ["wm-read.sh", "aspirations-read.sh"]


def _continuing():
    return json.dumps({**defaults(), "goals_completed": 3})


def test_continuing_iteration_prints_session_count_and_never_bumps():
    r = Runner(wm=_continuing(), meta={"session_count": 41})
    out, rc = lsr.restore(run=r)
    assert rc == 0 and out["session_count"] == 41 and "session_count_error" not in out
    assert r.calls[-1] == ("aspirations-read.sh", ("--source", "world", "--meta"))
    assert "aspirations-meta-update.sh" not in [c[0] for c in r.calls]
    assert "session_count_bumped" not in out  # the bump is first-iteration only


def test_failed_meta_read_prints_null_with_the_reason_never_zero():
    for runner, why in ((Runner(wm=_continuing(), meta_rc=1), "exited 1: meta down"),
                        (Runner(wm=_continuing(), meta_raises=True), "failed: no daemon"),
                        (Runner(wm=_continuing(), meta={"other": 1}), "no integer"),
                        (Runner(wm=_continuing(), meta={"session_count": "41"}), "no integer"),
                        (Runner(wm=_continuing(), meta={"session_count": True}), "no integer")):
        out, rc = lsr.restore(run=runner)
        assert rc == 0 and "session_count" in out and out["session_count"] is None
        assert why in out["session_count_error"]
        err = out["session_count_error"]
        assert "not 0" in err and "aspirations-read.sh --meta" in err  # says what to run instead
        assert out["goals_completed_this_session"] == 3  # the counters still print


def test_main_prints_a_json_null_not_zero(monkeypatch, capsys):
    monkeypatch.setattr(lsr, "_run", Runner(wm=_continuing(), meta_rc=2))
    assert lsr.main([]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["session_count"] is None and "exited 2" in out["session_count_error"]


def test_first_iteration_with_an_unreadable_meta_neither_bumps_nor_guesses():
    r = Runner(meta_rc=1)
    out, rc = lsr.restore(run=r)
    assert rc == 0 and out["first_iteration"] is True
    assert out["session_count"] is None and not out["session_count_bumped"]
    assert "exited 1" in out["session_count_error"] and "bump it by hand" in out["bump_error"]
    assert "aspirations-meta-update.sh" not in [c[0] for c in r.calls]


def test_first_iteration_uses_shared_defaults_and_bumps_once():
    r = Runner()
    out, rc = lsr.restore(run=r)
    assert rc == 0 and out["first_iteration"] is True and out["session_count"] == 42
    assert out["session_count_bumped"] is True
    assert r.calls[-1] == ("aspirations-meta-update.sh", ("--source", "world", "session_count", "42"))
    assert out["session_signals"] == defaults()["signals"]
    assert out["goals_completed_this_session"] == 0


def test_meta_without_a_count_never_guesses():
    r = Runner(meta={"other": 1})
    out, _ = lsr.restore(run=r)
    assert not out["session_count_bumped"] and "bump it by hand" in out["bump_error"]
    assert out["session_count"] is None and "no integer" in out["session_count_error"]
    assert "aspirations-meta-update.sh" not in [c[0] for c in r.calls]
    out, _ = lsr.restore(run=Runner(meta={"meta": {"session_count": 9}}))
    assert out["session_count"] == 10


def test_failed_bump_and_unreadable_slot_are_reported():
    out, _ = lsr.restore(run=Runner(bump_rc=1))
    assert out["session_count"] == 41 and not out["session_count_bumped"]
    r = Runner(wm_rc=1)
    out, rc = lsr.restore(run=r)
    assert rc == 1 and "read_error" in out and out["session_count"] == 41
    assert [c[0] for c in r.calls] == ["wm-read.sh", "aspirations-read.sh"]  # read, never bumped
    out, rc = lsr.restore(run=Runner(wm_rc=1, meta_rc=1))
    assert rc == 1 and out["session_count"] is None and "exited 1" in out["session_count_error"]


def test_mapping_covers_every_counter_the_defaults_carry():
    keys = {key for _, key in lsr.MAPPING}
    assert keys <= set(defaults())


def test_the_loop_takes_session_count_from_the_restore_alone():
    text = (REPO / ".claude" / "skills" / "aspirations" / "SKILL.md").read_text(encoding="utf-8")
    loop = text[text.index("## `loop`"):text.index("\n## ", text.index("## `loop`") + 1)]
    restore = next(ln for ln in loop.splitlines() if "loop-state-restore.sh" in ln)
    assert "aspirations-read.sh --meta" not in loop[:loop.index(restore)]  # no per-iteration read
    assert "session_count too" in restore
    rule = loop.splitlines()[loop.splitlines().index(restore) + 1]
    assert "session_count_error" in rule and "aspirations-read.sh --meta" in rule and "never 0" in rule
    passes = text[text.index("### Session-End Consolidation Pass"):]
    assert passes.count("invoke /aspirations-consolidate with: session_count,") == 1


# --entry-marks (LLM-reduction item 425): the orchestrator's Phase -0.5 marks, then the restore.

class MarkRunner:
    """Records each entry mark into the restore runner's call list, so one list holds the order."""

    def __init__(self, calls, rcs=None, raises=()):
        self.calls, self.rcs, self.raises = calls, rcs or {}, raises

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script in self.raises:
            raise OSError("cannot start")
        return self.rcs.get(script, 0)


def _main(monkeypatch, capsys, argv, restore_runner, **marks):
    monkeypatch.setattr(lsr, "_run", restore_runner)
    monkeypatch.setattr(lsr, "_run_mark", MarkRunner(restore_runner.calls, **marks))
    rc = lsr.main(argv)
    cap = capsys.readouterr()
    return rc, cap.out, cap.err, [c[0] for c in restore_runner.calls]


def test_entry_marks_run_in_the_skills_old_order_with_the_same_arguments(monkeypatch, capsys):
    r = Runner(wm=_continuing())
    rc, out, err, calls = _main(monkeypatch, capsys, ["--entry-marks"], r)
    assert calls == ["session-signal-set.sh", "heartbeat-tick.sh", "wm-read.sh", "aspirations-read.sh"]
    assert r.calls[0] == ("session-signal-set.sh", ("loop-active",))
    assert r.calls[1] == ("heartbeat-tick.sh", ())  # no --bypass-state: its IDLE gate still applies
    assert rc == 0 and json.loads(out)["goals_completed_this_session"] == 3 and err == ""


def test_without_the_flag_the_restore_is_byte_identical_and_runs_no_mark(monkeypatch, capsys):
    for make in (lambda: Runner(wm=_continuing()), lambda: Runner(), lambda: Runner(wm_rc=1),
                 lambda: Runner(wm=_continuing(), meta_rc=1), lambda: Runner(bump_rc=1)):
        plain = make()
        out, rc = lsr.restore(run=make())  # what the restore itself returns, outside main
        got_rc, got_out, got_err, calls = _main(monkeypatch, capsys, [], plain)
        assert got_out == json.dumps(out) + "\n" and got_rc == rc and got_err == ""
        assert "session-signal-set.sh" not in calls and "heartbeat-tick.sh" not in calls
        flagged = make()
        f_rc, f_out, f_err, f_calls = _main(monkeypatch, capsys, ["--entry-marks"], flagged)
        assert (f_out, f_rc) == (got_out, got_rc) and f_calls[2:] == calls  # same restore after


def test_a_failed_or_refused_mark_never_changes_the_restores_output_or_exit(monkeypatch, capsys):
    for make in (lambda: Runner(wm=_continuing()), lambda: Runner(wm_rc=1)):
        base_rc, base_out, _, base_calls = _main(monkeypatch, capsys, [], make())
        for marks, want in (
                ({"rcs": {"heartbeat-tick.sh": 2}}, ["heartbeat-tick.sh refused rc=2"]),
                ({"rcs": {"heartbeat-tick.sh": 1}}, ["heartbeat-tick.sh failed rc=1"]),
                ({"rcs": {"session-signal-set.sh": 1}}, ["session-signal-set.sh loop-active failed rc=1"]),
                ({"rcs": {"session-signal-set.sh": 2}}, ["session-signal-set.sh loop-active failed rc=2"]),
                ({"raises": ("session-signal-set.sh", "heartbeat-tick.sh")},
                 ["session-signal-set.sh loop-active failed: cannot start",
                  "heartbeat-tick.sh failed: cannot start"])):
            rc, out, err, calls = _main(monkeypatch, capsys, ["--entry-marks"], make(), **marks)
            assert (out, rc) == (base_out, base_rc)
            assert calls[:2] == ["session-signal-set.sh", "heartbeat-tick.sh"]  # a failure skips nothing
            assert calls[2:] == base_calls
            lines = err.splitlines()
            assert len(lines) == len(want)  # one line of its own per failed mark, none on success
            for line, w in zip(lines, want):
                assert line.startswith("loop-state-restore: entry mark ") and w in line
                assert line.endswith("the restore runs as usual")


def test_any_other_argument_exits_2_and_runs_nothing(monkeypatch, capsys):
    for argv in (["--bogus"], ["--entry-marks", "x"], ["--entry-marks", "--entry-marks"]):
        r = Runner(wm=_continuing())
        rc, out, err, calls = _main(monkeypatch, capsys, argv, r)
        assert rc == 2 and out == "" and calls == [] and "--entry-marks" in err


def test_the_mark_runner_passes_output_through_uncaptured(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw, cmd=cmd)
        return subprocess.CompletedProcess(cmd, 2)

    monkeypatch.setattr(lsr.subprocess, "run", fake_run)
    assert lsr._run_mark("heartbeat-tick.sh") == 2
    assert seen["stdout"] == 2 and "stderr" not in seen and "capture_output" not in seen  # rb-400
    assert str(seen["cmd"][-1]).endswith("heartbeat-tick.sh")


def test_the_loop_calls_the_marks_through_the_restore_alone():
    text = (REPO / ".claude" / "skills" / "aspirations" / "SKILL.md").read_text(encoding="utf-8")
    loop = text[text.index("## `loop`"):text.index("\n## ", text.index("## `loop`") + 1)]
    bash = [ln.strip() for ln in loop.splitlines() if ln.strip().startswith("Bash:")]
    assert any("loop-state-restore.sh --entry-marks" in ln for ln in bash)
    assert not any("session-signal-set.sh loop-active" in ln for ln in bash)
    assert not any("heartbeat-tick.sh" in ln for ln in bash)
    gates = next(i for i, ln in enumerate(bash) if "loop-entry-gates.sh" in ln)
    restore = next(i for i, ln in enumerate(bash) if "loop-state-restore.sh" in ln)
    assert gates < restore and "--entry-marks" not in bash[gates]  # the gates stay their own call


def test_a_real_mark_lands_on_stderr_and_stdout_stays_clean(monkeypatch, tmp_path, capfd):
    fake = tmp_path / "heartbeat-tick.sh"
    fake.write_text("#!/usr/bin/env bash\necho tick-out\necho tick-err >&2\nexit 2\n", encoding="utf-8")
    monkeypatch.setattr(lsr, "SCRIPT_DIR", tmp_path)
    assert lsr._run_mark("heartbeat-tick.sh") == 2
    cap = capfd.readouterr()
    assert cap.out == "" and "tick-out" in cap.err and "tick-err" in cap.err


# --entry-battery (LLM-reduction item 530): the orchestrator's Phase -0.5a0 battery, run after
# the restore's JSON, its lines on stderr.

class BatteryRunner:
    """Records the battery into the restore runner's call list, and what stdout held when it ran."""

    def __init__(self, calls, capsys=None, rc=0, raises=None, says=""):
        self.calls, self.capsys, self.rc, self.raises, self.says = calls, capsys, rc, raises, says
        self.stdout_before = None

    def __call__(self):
        self.calls.append((lsr.BATTERY, ()))
        if self.capsys is not None:
            self.stdout_before = self.capsys.readouterr().out
        if self.raises is not None:
            raise self.raises
        if self.says:
            print(self.says, file=sys.stderr)
        return self.rc


def _main_b(monkeypatch, capsys, argv, restore_runner, battery=None, **marks):
    battery = battery or BatteryRunner(restore_runner.calls)
    monkeypatch.setattr(lsr, "_run_battery", battery)
    rc, out, err, calls = _main(monkeypatch, capsys, argv, restore_runner, **marks)
    return rc, (battery.stdout_before or "") + out, err, calls


def test_the_battery_runs_after_the_json_and_stdout_stays_that_one_object(monkeypatch, capsys):
    r = Runner(wm=_continuing())
    battery = BatteryRunner(r.calls, capsys=capsys, says="[entry-battery] all 9 entry checks clean")
    rc, out, err, calls = _main_b(monkeypatch, capsys, ["--entry-battery"], r, battery)
    assert calls == ["wm-read.sh", "aspirations-read.sh", lsr.BATTERY]
    assert battery.stdout_before == out  # the JSON was printed and flushed before the battery ran
    assert rc == 0 and json.loads(out)["goals_completed_this_session"] == 3
    assert out.count("\n") == 1 and err == "[entry-battery] all 9 entry checks clean\n"


def test_the_flags_go_in_either_order_marks_first_battery_last(monkeypatch, capsys):
    for argv in (["--entry-marks", "--entry-battery"], ["--entry-battery", "--entry-marks"]):
        r = Runner(wm=_continuing())
        rc, out, err, calls = _main_b(monkeypatch, capsys, argv, r)
        assert calls == ["session-signal-set.sh", "heartbeat-tick.sh", "wm-read.sh",
                         "aspirations-read.sh", lsr.BATTERY]
        assert rc == 0 and json.loads(out)["goals_completed_this_session"] == 3 and err == ""


def test_the_battery_runs_whatever_the_restore_returned(monkeypatch, capsys):
    for make in (lambda: Runner(wm_rc=1), lambda: Runner(), lambda: Runner(wm=_continuing(), meta_rc=1)):
        base_rc, base_out, _, base_calls = _main(monkeypatch, capsys, [], make())
        rc, out, err, calls = _main_b(monkeypatch, capsys, ["--entry-battery"], make())
        assert (out, rc) == (base_out, base_rc) and calls == base_calls + [lsr.BATTERY]


def test_a_battery_that_did_not_run_says_so_and_leaves_output_and_exit_alone(monkeypatch, capsys):
    for make in (lambda: Runner(wm=_continuing()), lambda: Runner(wm_rc=1)):
        base_rc, base_out, _, _ = _main(monkeypatch, capsys, [], make())
        for kw, why in (({"raises": OSError("cannot start")}, "(failed: cannot start)"),
                        ({"raises": subprocess.TimeoutExpired("bash", lsr.BATTERY_TIMEOUT_S)},
                         f"(timed out after {lsr.BATTERY_TIMEOUT_S} s; any lines above are partial)"),
                        ({"rc": 127}, "(exited rc=127)")):
            r = make()
            rc, out, err, calls = _main_b(monkeypatch, capsys, ["--entry-battery"], r,
                                          BatteryRunner(r.calls, **kw))
            assert (out, rc) == (base_out, base_rc)
            assert err == (f"loop-state-restore: entry battery not run {why}; "
                           "run bash core/scripts/orchestrator-entry-battery.sh\n")


def test_without_the_battery_flag_no_battery_runs(monkeypatch, capsys):
    for argv in ([], ["--entry-marks"]):
        r = Runner(wm=_continuing())
        _rc, _out, err, calls = _main_b(monkeypatch, capsys, argv, r)
        assert lsr.BATTERY not in calls and err == ""


def test_each_flag_twice_or_an_unknown_one_exits_2_naming_both(monkeypatch, capsys):
    for argv in (["--entry-battery", "--entry-battery"], ["--entry-marks", "--entry-battery", "--entry-marks"],
                 ["--entry-battery", "x"], ["--bogus"]):
        r = Runner(wm=_continuing())
        rc, out, err, calls = _main_b(monkeypatch, capsys, argv, r)
        assert rc == 2 and out == "" and calls == []
        assert "--entry-marks" in err and "--entry-battery" in err


def test_the_battery_runner_passes_output_through_uncaptured_with_a_cap(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw, cmd=cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(lsr.subprocess, "run", fake_run)
    assert lsr._run_battery() == 0
    assert seen["stdout"] == 2 and "stderr" not in seen and "capture_output" not in seen
    assert seen["timeout"] == lsr.BATTERY_TIMEOUT_S
    assert str(seen["cmd"][-1]).endswith("orchestrator-entry-battery.sh")  # no arguments


def test_a_real_battery_lands_on_stderr_after_the_json(monkeypatch, tmp_path, capfd):
    fake = tmp_path / lsr.BATTERY
    fake.write_text("#!/usr/bin/env bash\necho '▸ ENTRY: x (phase -0.5a) payload={} → dispatch: y'\n"
                    "echo '[entry-battery] 1 actionable / 9 checks' >&2\n", encoding="utf-8")
    monkeypatch.setattr(lsr, "SCRIPT_DIR", tmp_path)
    monkeypatch.setattr(lsr, "_run", Runner(wm=_continuing()))
    assert lsr.main(["--entry-battery"]) == 0
    cap = capfd.readouterr()
    assert json.loads(cap.out)["goals_completed_this_session"] == 3 and cap.out.count("\n") == 1
    assert "▸ ENTRY: x" in cap.err and "[entry-battery] 1 actionable" in cap.err


def test_the_loop_runs_the_battery_through_the_restore_and_keeps_the_fallback():
    text = (REPO / ".claude" / "skills" / "aspirations" / "SKILL.md").read_text(encoding="utf-8")
    loop = text[text.index("## `loop`"):text.index("\n## ", text.index("## `loop`") + 1)]
    bash = [ln.strip() for ln in loop.splitlines() if ln.strip().startswith("Bash:")]
    assert any("loop-state-restore.sh --entry-marks --entry-battery" in ln for ln in bash)
    a0 = loop[loop.index("# Phase -0.5a0: Orchestrator Entry Battery"):loop.index("# Phase -0.5a (pending-agents")]
    assert "stderr" in a0 and "▸ ENTRY" in a0 and "[entry-battery]" in a0  # where the lines are
    fallback = [ln for ln in a0.splitlines() if "orchestrator-entry-battery.sh" in ln]
    assert len(fallback) == 1 and not fallback[0].startswith("Bash:")  # run by hand only when missing
    assert "`entry battery not run`" in fallback[0]
    assert "wrapper_failed" in a0 and "entry checks clean" in a0  # the reading text is kept


def test_on_one_pipe_the_json_comes_before_the_battery_lines(tmp_path):
    """Real buffering: stdout is a pipe (block-buffered), so the JSON must be flushed first."""
    fake = tmp_path / lsr.BATTERY
    fake.write_text("#!/usr/bin/env bash\necho '[entry-battery] all 9 entry checks clean'\n", encoding="utf-8")
    code = (
        "import importlib.util, json, subprocess, sys\n"
        f"spec = importlib.util.spec_from_file_location('lsr', {str(SCRIPTS / 'loop-state-restore.py')!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "def run(script, *args):\n"
        "    out = json.dumps({'goals_completed': 3}) if script == 'wm-read.sh' else json.dumps({'session_count': 4})\n"
        "    return subprocess.CompletedProcess([], 0, out, '')\n"
        f"m._run = run; m.SCRIPT_DIR = m.Path({str(tmp_path)!r})\n"
        "sys.exit(m.main(['--entry-battery']))\n")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}  # a real block-buffered stdout
    proc = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, timeout=60, env=env)
    lines = proc.stdout.splitlines()
    assert proc.returncode == 0 and len(lines) == 2, proc.stdout
    assert json.loads(lines[0])["session_count"] == 4
    assert lines[1] == "[entry-battery] all 9 entry checks clean"
