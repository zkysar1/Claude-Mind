"""Tests for loop-entry-gates.py: runners are injected, no session state is read or written."""
import importlib.util
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "loop-entry-gates.py"
spec = importlib.util.spec_from_file_location("loop_entry_gates", SCRIPT)
leg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(leg)


def runner(state="RUNNING", rid=(0, ""), stop=1, pin=(1, ""), calls=None):
    calls = [] if calls is None else calls

    def run(script, *args):
        calls.append(script)
        if script == "session-state-get.sh":
            return subprocess.CompletedProcess([], 0, state + "\n", "")
        if script == "runner-identity-check.sh":
            return subprocess.CompletedProcess([], rid[0], "", rid[1])
        if script == "session-signal-exists.sh":
            assert args == ("stop-requested",)
            return subprocess.CompletedProcess([], stop, "", "")
        if script == "interrupt-task.sh":
            assert args == ("check",)
            return subprocess.CompletedProcess([], pin[0], pin[1], "")
        raise AssertionError(script)
    return run


def test_all_clear_runs_four_gates_in_order():
    calls = []
    rec, say = leg.gates(run=runner(calls=calls))
    assert rec["verdict"] == "continue" and say == []
    assert calls == ["session-state-get.sh", "runner-identity-check.sh",
                     "session-signal-exists.sh", "interrupt-task.sh"]


def test_not_running_stops_first_and_cites_recovery_notice(tmp_path):
    (tmp_path / "session").mkdir()
    (tmp_path / "session" / "recovery-notice").write_text("recovery-gate demoted at 03:10\n")
    calls = []
    rec, say = leg.gates(run=runner(state="IDLE", calls=calls), agent_dir=tmp_path)
    assert calls == ["session-state-get.sh"]
    assert rec == {"verdict": "not_running", "state": "IDLE",
                   "recovery_notice": "recovery-gate demoted at 03:10"}
    assert "agent-state=IDLE" in say[0] and "recovery-gate demoted" in say[0]
    rec, _ = leg.gates(run=runner(state="IDLE"), agent_dir=tmp_path / "none")
    assert "recovery_notice" not in rec


def test_not_runner_passes_diagnostic_and_stops():
    calls = []
    rec, say = leg.gates(run=runner(rid=(1, "runner is sid-abc; you are sid-def"), calls=calls))
    assert rec["verdict"] == "not_runner" and say == ["runner is sid-abc; you are sid-def"]
    assert "session-signal-exists.sh" not in calls


def test_stop_wins_over_pin():
    calls = []
    rec, _ = leg.gates(run=runner(stop=0, pin=(0, "PIN"), calls=calls))
    assert rec["verdict"] == "graceful_stop" and "interrupt-task.sh" not in calls


def test_pinned_prints_pin_text():
    rec, say = leg.gates(run=runner(pin=(0, "PINNED: answer the user")))
    assert rec["verdict"] == "pinned" and say == ["PINNED: answer the user"]


def test_ambiguous_runner_and_failed_pin_check_fail_open():
    rec, _ = leg.gates(run=runner(rid=(0, "ambiguous: runner sid unknown"), pin=(1, "read error")))
    assert rec["verdict"] == "continue" and "ambiguous" in rec["runner_note"]


def test_codes_and_args():
    assert leg.CODES == {"continue": 0, "not_running": 10, "not_runner": 11,
                         "graceful_stop": 12, "pinned": 13}
    assert leg.main(["--x"]) == 2


# --wm (LLM-reduction item 487): Phase -1's wm-entry-check rides on a continue verdict.
WM_OK = '{"needs_init": false, "slots": 9, "slots_set": 3, "session_start": true}\n'


def wm_runner(wm=(0, WM_OK), calls=None, **kw):
    calls = [] if calls is None else calls
    gate = runner(calls=calls, **kw)

    def run(script, *args, timeout=None):
        if script != "wm-entry-check.sh":
            assert timeout is None  # the gates keep _run's 120 s default
            return gate(script, *args)
        calls.append(script)
        assert args == () and timeout == leg.WM_TIMEOUT
        if isinstance(wm, Exception):
            raise wm
        return subprocess.CompletedProcess([], wm[0], wm[1], "")
    return run


def test_wm_on_continue_runs_the_check_last_and_passes_its_object_whole():
    calls = []
    rec, say = leg.gates(run=wm_runner(calls=calls), wm=True)
    assert calls[-1] == "wm-entry-check.sh" and len(calls) == 5 and say == []
    assert rec == {"verdict": "continue", "state": "RUNNING",
                   "wm": {"needs_init": False, "slots": 9, "slots_set": 3, "session_start": True}}
    # The check's own failed read (needs_init false + error) is its contract: passed through.
    own = '{"needs_init": false, "slots": 0, "slots_set": 0, "session_start": false, "error": "x"}'
    rec, say = leg.gates(run=wm_runner(wm=(0, own)), wm=True)
    assert rec["wm"]["error"] == "x" and say == []


def test_wm_does_not_run_on_any_early_verdict():
    for kw, verdict in (({"state": "IDLE"}, "not_running"), ({"rid": (1, "")}, "not_runner"),
                        ({"stop": 0}, "graceful_stop"), ({"pin": (0, "P")}, "pinned")):
        calls = []
        rec, _ = leg.gates(run=wm_runner(calls=calls, **kw), wm=True)
        assert rec["verdict"] == verdict and "wm" not in rec
        assert "wm-entry-check.sh" not in calls


def test_wm_failure_gives_error_without_needs_init_and_the_same_verdict():
    cases = ((1, WM_OK), (0, ""), (0, "not json\n"), (0, "[1]\n"), (0, '{"slots": 2}\n'),
             subprocess.TimeoutExpired("wm-entry-check.sh", leg.WM_TIMEOUT), OSError("no bash"))
    for wm in cases:
        rec, say = leg.gates(run=wm_runner(wm=wm), wm=True)
        assert rec["verdict"] == "continue" and set(rec["wm"]) == {"error"}, wm
        assert say == [f"wm-entry: not read ({rec['wm']['error']})"]
    rec, _ = leg.gates(run=wm_runner(wm=subprocess.TimeoutExpired("x", 30)), wm=True)
    assert rec["wm"]["error"] == f"timed out after {leg.WM_TIMEOUT}s"


def test_wm_timeout_is_its_own_and_shorter_than_the_gates():
    assert 0 < leg.WM_TIMEOUT < 120
    import inspect
    assert inspect.signature(leg._run).parameters["timeout"].default == 120


def test_main_accepts_only_wm_and_keeps_the_exit_code(monkeypatch, capsys):
    seen = []

    def fake_gates(agent_dir=None, wm=False):
        seen.append(wm)
        return {"verdict": "pinned", "state": "RUNNING"}, ["PIN"]
    monkeypatch.setattr(leg, "gates", fake_gates)
    assert leg.main(["--wm"]) == 13 and leg.main([]) == 13 and seen == [True, False]
    assert capsys.readouterr().out.splitlines()[-1] == '{"verdict": "pinned", "state": "RUNNING"}'
    assert leg.main(["--wm", "--wm"]) == 2 and leg.main(["--w"]) == 2 and seen == [True, False]


def test_skill_calls_gates_with_wm_and_keeps_the_fallback():
    s = (SCRIPT.parents[2] / ".claude/skills/aspirations/SKILL.md").read_text(encoding="utf-8")
    p15 = s[s.index("# Phase -1.5:"):s.index("# Phase -1.45:")]
    assert "call ALONE, do NOT batch" in p15
    assert "Bash: `bash core/scripts/loop-entry-gates.sh --wm --conventions`" in p15
    p1 = s[s.index("# Phase -1: Initialize Working Memory"):s.index("# Phase -0.5:")]
    assert 'the verdict\'s "wm"; IF it lacks needs_init: Bash: wm-entry-check.sh' in p1


# --conventions (LLM-reduction item 524): Step 0's convention check rides on a continue verdict,
# read-only (context_reads.run_check with peek=True).
import context_reads as engine  # noqa: E402  (core/scripts is on sys.path via loop-entry-gates)


def conv_tree(tmp_path, tracked=(), header=None, names=("alpha", "beta")):
    root = tmp_path / "root"
    (root / "core" / "config" / "conventions").mkdir(parents=True)
    for n in names:
        (root / "core" / "config" / "conventions" / f"{n}.md").write_text(f"# {n}\n")
    agent = root / "agents" / "a1"
    (agent / "session").mkdir(parents=True)
    scope = engine.Scope(project_root=root, agent_dir=agent, agent_name="a1")
    paths = [engine.normalize_path(scope.conventions_dir / f"{n}.md") for n in names]
    lines = ([f"{engine.SESSION_HEADER_PREFIX}{header}"] if header else []) + [paths[i] for i in tracked]
    if lines:
        (agent / "session" / "context-reads.txt").write_text("\n".join(lines) + "\n")
    skill = tmp_path / "SKILL.md"
    skill.write_text("---\nname: x\nconventions: [" + ", ".join(names) + "]\n---\nbody\n")
    return scope, skill, paths


def test_conventions_prints_each_path_not_in_context_or_all_in_context(tmp_path):
    scope, skill, paths = conv_tree(tmp_path, tracked=(1,))
    assert leg.conventions_lines(skill, scope) == [f"conventions: Read {paths[0]}"]
    scope, skill, paths = conv_tree(tmp_path / "b", tracked=(0, 1))
    assert leg.conventions_lines(skill, scope) == ["conventions: all in context"]


def test_conventions_check_leaves_another_sessions_tracker_on_disk(tmp_path):
    scope, skill, paths = conv_tree(tmp_path, tracked=(0, 1), header="sid-old")
    tracker = scope.session_dir / "context-reads.txt"
    before = tracker.read_bytes()
    # Plain check (load-conventions.sh) treats that tracker as empty AND deletes it.
    assert leg.conventions_lines(skill, scope, session_id="sid-new") == [
        f"conventions: Read {p}" for p in paths]
    assert tracker.read_bytes() == before
    assert engine.run_check(scope, ["alpha", "beta"], session_id="sid-new")[1].split() == paths
    assert not tracker.exists()


def test_peek_check_gives_plain_checks_answer(tmp_path):
    for i, (tracked, header, sid) in enumerate((((), None, None), ((0,), None, None),
                                                 ((0, 1), "s1", "s1"), ((0,), "s1", "s2"))):
        scope, _skill, _paths = conv_tree(tmp_path / str(i), tracked=tracked, header=header)
        peek = engine.run_check(scope, ["alpha", "beta", "gamma"], session_id=sid, peek=True)
        assert peek == engine.run_check(scope, ["alpha", "beta", "gamma"], session_id=sid)


def test_conventions_not_checked_when_the_front_matter_or_the_check_fails(tmp_path, monkeypatch):
    scope, skill, _ = conv_tree(tmp_path)
    for text in ("no front matter\n", "---\nname: x\n---\n", "---\nconventions: []\n---\n",
                 "---\nconventions: aspirations\n---\n", "---\nconventions: [a, 3]\n---\n"):
        skill.write_text(text)
        assert leg.conventions_lines(skill, scope) == [
            "conventions: not checked (no conventions: in front matter)"], text
    assert leg.conventions_lines(tmp_path / "missing.md", scope) == [
        "conventions: not checked (no conventions: in front matter)"]
    scope, skill, _ = conv_tree(tmp_path / "b")
    monkeypatch.setattr(engine, "run_check", lambda *a, **k: (1, "", "tracker locked\n"))
    assert leg.conventions_lines(skill, scope) == ["conventions: not checked (rc 1: tracker locked)"]

    def boom(*a, **k):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte")
    monkeypatch.setattr(engine, "run_check", boom)
    [line] = leg.conventions_lines(skill, scope)
    assert line.startswith("conventions: not checked (UnicodeDecodeError: ")


def test_conventions_check_passes_peek_and_the_skills_own_names(monkeypatch):
    seen = []

    def fake(scope, names, session_id=None, peek=False):
        seen.append((list(names), session_id, peek))
        return 0, "", ""
    monkeypatch.setattr(engine, "run_check", fake)
    assert leg.conventions_lines(scope=object(), session_id="s9") == ["conventions: all in context"]
    front = leg.SKILL_MD.read_text(encoding="utf-8").split("conventions: [", 1)[1].split("]", 1)[0]
    assert seen == [([n.strip() for n in front.split(",")], "s9", True)]


def test_main_conventions_prints_before_the_verdict_only_on_continue(monkeypatch, capsys):
    verdicts, calls = ["continue"], []
    monkeypatch.setattr(leg, "gates", lambda agent_dir=None, wm=False: (
        {"verdict": verdicts[0], "state": "RUNNING"}, ["note"]))
    monkeypatch.setattr(leg, "conventions_lines", lambda session_id=None: calls.append(session_id)
                        or ["conventions: Read /x/a.md"])
    monkeypatch.setenv("MIND_SID", "sid-7")
    assert leg.main(["--conventions", "--wm"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["note", "conventions: Read /x/a.md", '{"verdict": "continue", "state": "RUNNING"}']
    assert calls == ["sid-7"]
    for verdict, code in (("not_running", 10), ("not_runner", 11), ("graceful_stop", 12), ("pinned", 13)):
        verdicts[0] = verdict
        assert leg.main(["--wm", "--conventions"]) == code
        assert "conventions:" not in capsys.readouterr().out
    assert calls == ["sid-7"]
    verdicts[0] = "continue"
    assert leg.main(["--wm"]) == 0 and "conventions:" not in capsys.readouterr().out
    for bad in (["--conventions", "--conventions"], ["--wm", "--conventions", "--wm"], ["--conv"]):
        assert leg.main(bad) == 2
    assert calls == ["sid-7"]


def test_skill_step0_reads_the_gate_lines_and_keeps_the_by_hand_call():
    s = (SCRIPT.parents[2] / ".claude/skills/aspirations/SKILL.md").read_text(encoding="utf-8")
    step0 = s[s.index("**Step 0: Load Conventions**"):s.index("**Step 0.5:")]
    assert "Phase -1.5's `conventions:` lines" in step0
    assert "no such line: `Bash: load-conventions.sh` with each front-matter name" in step0
    # Review of PR 758: a "not checked" line carries no path, so it must send the reader to the hand call too.
    assert "`not checked`" in step0
