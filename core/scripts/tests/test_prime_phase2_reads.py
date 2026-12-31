"""prime-phase2-reads: /prime Phase 2's eight fixed calls (4.5 to 11), made by one script.

Pins the eight calls (order, arguments, 5.45 before 5.5), the recovery notice printed
before it is deleted and only once, a failed delete named rather than hidden, every
failure (non-zero rc, timeout, cannot start, budget spent, a crash) named as FAILED or
NOT RUN and never shown as a clean block, a failing step not stopping the next, the
8,192-byte spill to out_file / err_file, the end line naming every step, exit 0, the
wrapper pattern and the skill's 4.4 line with every step's own line kept. Unit tests
inject the runner; the runner tests use stand-in scripts in a temporary root.
"""

import importlib.util
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("prime_phase2_reads", SCRIPTS / "prime-phase2-reads.py")
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)

SKILL = REPO / ".claude" / "skills" / "prime" / "SKILL.md"
CALLS = [("commons-primer.sh", ("show",)), ("team-state-sync-blockers.sh", ()), ("team-state-read.sh", ("--json",)),
         ("mirror-health.sh", ()), ("prime-signal-lines.sh", ()),
         ("prime-board-lines.sh", ()), ("peer-surface.sh", ())]


def _runner(replies=None):
    replies = replies or {}
    calls = []

    def run(script, args, timeout):
        calls.append((script, tuple(args), timeout))
        r = replies.get(script, (0, f"{script} says hi\n", ""))
        if isinstance(r, BaseException):
            raise r
        return r
    return run, calls


def _agent(tmp_path, notice=None):
    a = tmp_path / "agent"
    (a / "session").mkdir(parents=True)
    if notice is not None:
        (a / "session" / "recovery-notice").write_text(notice, encoding="utf-8")
    return a


def _render(run, agent=None, **kw):
    out = []
    states = pr.render(run, agent, out.append, **kw)
    return out, states


def test_eight_calls_in_order_with_the_skills_arguments(tmp_path):
    run, calls = _runner()
    out, states = _render(run, _agent(tmp_path))
    assert [(c[0], c[1]) for c in calls] == CALLS
    assert all(c[2] == pr.STEP_TIMEOUT_S for c in calls)
    assert [s.split()[0] for s in states] == ["4.5", "5.4", "5.45", "5.5", "5.55", "5.5a", "6", "11"]
    names = [c[0] for c in calls]
    assert names.index("team-state-sync-blockers.sh") < names.index("team-state-read.sh")
    assert out[0] == "== 4.5 commons-primer (rc 0) ==" and out[1] == "commons-primer.sh says hi"


def test_the_notice_is_printed_before_it_is_deleted_and_only_once(tmp_path):
    agent = _agent(tmp_path, notice="runner pid 4242 died; state set IDLE\n")
    notice = agent / "session" / "recovery-notice"
    seen = []

    def emit(line):
        seen.append((line, notice.exists()))
    run, _ = _runner()
    pr.render(run, agent, emit)
    i = [ln for ln, _ in seen].index("runner pid 4242 died; state set IDLE")
    assert seen[i - 1][0] == "== 5.4 recovery-notice ==" and seen[i][1] is True   # shown while it still exists
    assert not notice.exists()
    out, _ = _render(run, agent)
    assert out[out.index("== 5.4 recovery-notice ==") + 1] == "recovery-notice: none"
    assert "runner pid 4242 died; state set IDLE" not in out


def test_a_failed_delete_is_named_never_hidden(tmp_path, monkeypatch):
    agent = _agent(tmp_path, notice="crash\n")

    def refuse(self, *a, **kw):
        raise PermissionError("read-only mount")
    monkeypatch.setattr(Path, "unlink", refuse)
    out, states = _render(_runner()[0], agent)
    assert "crash" in out and "recovery-notice: shown; delete failed (read-only mount)" in out
    assert "5.4 ok" in states


def test_an_unreadable_notice_is_failed_and_kept(tmp_path, monkeypatch):
    agent = _agent(tmp_path, notice="crash\n")
    real = Path.read_text

    def refuse(self, *a, **kw):
        if self.name == "recovery-notice":
            raise PermissionError("denied")
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "read_text", refuse)
    out, states = _render(_runner()[0], agent)
    assert any(ln.startswith("== 5.4 recovery-notice: FAILED (could not read") and "not deleted" in ln for ln in out)
    assert (agent / "session" / "recovery-notice").exists() and "5.4 FAILED" in states


def test_no_agent_is_not_run_for_the_notice_and_the_calls_still_run():
    run, calls = _runner()
    out, states = _render(run, None)
    assert "== 5.4 recovery-notice: NOT RUN (no agent resolved) ==" in out
    assert len(calls) == len(CALLS) and "5.4 NOT RUN" in states


def test_failures_are_named_and_do_not_stop_the_next(tmp_path):
    run, calls = _runner({
        "commons-primer.sh": (1, "half\n", "boom\n"),
        "team-state-read.sh": ("timeout", "partial", ""),
        "prime-signal-lines.sh": OSError("no bash"),
        "prime-board-lines.sh": ValueError("runner bug"),
    })
    out, states = _render(run, _agent(tmp_path))
    assert len(calls) == len(CALLS)
    assert out[:4] == ["== 4.5 commons-primer: FAILED (rc 1) ==", "half", "-- stderr --", "boom"]
    assert "== 5.5 team-state-read: FAILED (timed out after 120 s) ==" in out and "partial" in out
    assert "== 5.5a prime-signal-lines: NOT RUN (could not start: no bash) ==" in out
    assert "== 6 prime-board-lines: FAILED (ValueError: runner bug) ==" in out
    assert states == ["4.5 FAILED", "5.4 ok", "5.45 ok", "5.5 FAILED", "5.55 ok", "5.5a NOT RUN",
                      "6 FAILED", "11 ok"]
    assert not any(ln.startswith("== 4.5 commons-primer (rc") for ln in out)


@pytest.mark.parametrize("rc,head,state", [
    (0, "== 5.55 mirror-health (rc 0) ==", "5.55 ok"),
    (1, "== 5.55 mirror-health (rc 1) ==", "5.55 rc 1"),
    (2, "== 5.55 mirror-health (rc 2) ==", "5.55 rc 2"),
    (3, "== 5.55 mirror-health: FAILED (rc 3) ==", "5.55 FAILED"),
])
def test_mirror_health_rc_1_and_2_are_answers(tmp_path, rc, head, state):
    out, states = _render(_runner({"mirror-health.sh": (rc, "mirror-health: x\n", "")})[0], _agent(tmp_path))
    assert head in out and state in states


@pytest.mark.parametrize("script", ["team-state-sync-blockers.sh", "peer-surface.sh", "prime-signal-lines.sh"])
def test_any_non_zero_rc_outside_mirror_health_is_failed(tmp_path, script):
    out, states = _render(_runner({script: (2, "", "")})[0], _agent(tmp_path))
    assert any(ln.endswith(": FAILED (rc 2) ==") for ln in out) and any(s.endswith("FAILED") for s in states)


def test_empty_output_is_said_not_left_blank(tmp_path):
    out, _ = _render(_runner({"peer-surface.sh": (0, "", "")})[0], _agent(tmp_path))
    assert out[out.index("== 11 peer-surface (rc 0) ==") + 1] == "(no output)"


def test_a_big_stdout_spills_whole_to_out_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MIND_SID", "sid-1")
    agent = _agent(tmp_path)
    big = '{"agent_status": "' + "x" * pr.INLINE_MAX + '"}\n'
    small_err = "note\n"
    out, states = _render(_runner({"team-state-read.sh": (0, big, small_err),
                                   "peer-surface.sh": (0, "ok\n", "e" * (pr.INLINE_MAX + 1))})[0], agent)
    f = agent / "temp" / "scratch" / "sid-1" / "prime-5.5.out"
    assert f.read_text(encoding="utf-8") == big
    head = out.index("== 5.5 team-state-read (rc 0) ==")
    assert out[head + 1] == f"out_file: {f} ({len(big.encode())} B)"
    assert out[head + 2:head + 4] == ["-- stderr --", "note"]
    e = agent / "temp" / "scratch" / "sid-1" / "prime-11.err"
    assert f"err_file: {e} ({pr.INLINE_MAX + 1} B)" in out and e.stat().st_size == pr.INLINE_MAX + 1
    assert "5.5 ok" in states
    exact = "y" * pr.INLINE_MAX   # at the cap stays inline
    out, _ = _render(_runner({"team-state-read.sh": (0, exact, "")})[0], agent)
    assert exact in out


def test_a_spill_that_cannot_be_written_prints_the_read_whole(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    big = "z" * (pr.INLINE_MAX + 5)
    out, _ = _render(_runner({"team-state-read.sh": (0, big, "")})[0], _agent(tmp_path))
    head = out.index("== 5.5 team-state-read (rc 0) ==")
    assert out[head + 1].startswith("out_file: not written (no $MIND_SID); printed whole")
    assert out[head + 2] == big


def test_a_spent_budget_starts_no_further_step(tmp_path):
    ticks = iter([0, 0, 0, 0, 0, 539.5, 539.5, 600, 600, 600, 600])
    run, calls = _runner()
    out, states = _render(run, _agent(tmp_path), clock=lambda: next(ticks))
    assert [c[0] for c in calls] == ["commons-primer.sh", "team-state-sync-blockers.sh", "team-state-read.sh"]
    assert "== 5.55 mirror-health: NOT RUN (the 540 s budget was spent before it) ==" in out
    assert states[-1] == "11 NOT RUN" and out[-1].startswith("== end: 4.5 ok, 5.4 ok, 5.45 ok, 5.5 ok, 5.55 NOT RUN")


def test_a_late_step_gets_only_what_is_left_of_the_budget(tmp_path):
    ticks = iter([0, 0, 500, 500, 500, 500, 500, 500, 500, 500])
    run, calls = _runner()
    _render(run, _agent(tmp_path), clock=lambda: next(ticks, 500))
    assert calls[0][2] == 120 and calls[1][2] == 40


def test_the_end_line_names_every_step(tmp_path):
    out, _ = _render(_runner()[0], _agent(tmp_path))
    assert out[-1] == "== end: 4.5 ok, 5.4 ok, 5.45 ok, 5.5 ok, 5.55 ok, 5.5a ok, 6 ok, 11 ok =="


def test_main_prints_every_block_and_exits_0(monkeypatch, capsys, tmp_path):
    run, _ = _runner({s: (1, "", "") for s, _ in CALLS})
    monkeypatch.setattr(pr, "_run", run)
    monkeypatch.setattr(pr, "_agent_dir", lambda: _agent(tmp_path))
    assert pr.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "== 4.5 commons-primer: FAILED (rc 1) ==" and lines[-1].startswith("== end: 4.5 FAILED")

    def broken():
        raise RuntimeError("no world")
    monkeypatch.setattr(pr, "_agent_dir", broken)
    assert pr.main([]) == 0
    assert "== 5.4 recovery-notice: NOT RUN (no agent resolved) ==" in capsys.readouterr().out


def test_selftest_passes(capsys):
    assert pr.main(["--selftest"]) == 0
    assert "selftest: ok" in capsys.readouterr().out


# --- the real runner, against stand-in scripts in a temporary root -------------------------------

def _root(tmp_path, monkeypatch, scripts):
    root = tmp_path / "root"
    (root / "core" / "scripts").mkdir(parents=True)
    for name, body in scripts.items():
        (root / "core" / "scripts" / name).write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8", newline="\n")
    monkeypatch.setattr(pr, "PROJECT_ROOT", root)
    return root


def test_runner_passes_args_from_the_root_with_no_stdin_and_no_msys_flag(tmp_path, monkeypatch):
    root = _root(tmp_path, monkeypatch, {"probe.sh": 'echo "args=$* cwd=${PWD##*/} msys=${MSYS_NO_PATHCONV:-unset}"\n'
                                                    'cat; echo "rc-of-cat=$?" >&2; exit 3\n'})
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    rc, out, err = pr._run("probe.sh", ("--json", "x y"), 30)
    assert rc == 3
    # The base name only: bash on Windows prints PWD as /c/... (review of PR 796).
    assert out.strip() == f"args=--json x y cwd={root.name} msys=unset"
    assert err.strip() == "rc-of-cat=0"


@pytest.mark.skipif(os.name == "nt", reason="process groups")
def test_runner_timeout_kills_the_whole_group(tmp_path, monkeypatch):
    _root(tmp_path, monkeypatch, {"slow.sh": "echo started\n(sleep 60; echo late) &\nsleep 60\n"})
    t0 = time.monotonic()
    rc, out, _ = pr._run("slow.sh", (), 1)
    assert rc == "timeout" and "started" in out
    assert time.monotonic() - t0 < 20


def test_runner_timeout_still_kills_bash_when_taskkill_fails(tmp_path, monkeypatch):
    # Review of PR 796: a taskkill that cannot start must not skip p.kill().
    _root(tmp_path, monkeypatch, {"slow.sh": "echo started\nexec sleep 60\n"})
    real_run = pr.subprocess.run
    monkeypatch.delattr(pr.os, "killpg", raising=False)
    def fake_run(cmd, *a, **k):
        if cmd and cmd[0] == "taskkill":
            raise FileNotFoundError("taskkill")
        return real_run(cmd, *a, **k)
    monkeypatch.setattr(pr.subprocess, "run", fake_run)
    t0 = time.monotonic()
    rc, out, _ = pr._run("slow.sh", (), 1)
    assert rc == "timeout" and "started" in out
    assert time.monotonic() - t0 < 20


def test_runner_timeout_without_process_groups_calls_taskkill(tmp_path, monkeypatch):
    # Review of PR 796: on Windows p.kill() ends bash alone; taskkill /T ends its children too.
    _root(tmp_path, monkeypatch, {"slow.sh": "echo started\nexec sleep 60\n"})
    calls = []
    real_run = pr.subprocess.run
    monkeypatch.delattr(pr.os, "killpg", raising=False)
    def fake_run(cmd, *a, **k):
        if cmd and cmd[0] == "taskkill":
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0)
        return real_run(cmd, *a, **k)
    monkeypatch.setattr(pr.subprocess, "run", fake_run)
    rc, out, _ = pr._run("slow.sh", (), 1)
    assert rc == "timeout"
    assert len(calls) == 1 and calls[0][:4] == ["taskkill", "/T", "/F", "/PID"]


# --- wiring ---------------------------------------------------------------------------------------

def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "prime-phase2-reads.sh"
    text = sh.read_text(encoding="utf-8")
    for line in ('#!/usr/bin/env bash', 'set -euo pipefail',
                 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"', 'cd "$PROJECT_ROOT"',
                 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/prime-phase2-reads.py" "$@"'):
        assert line in text.splitlines(), line
    if os.name != "nt":
        assert stat.S_IMODE(sh.stat().st_mode) == 0o755
        assert stat.S_IMODE((SCRIPTS / "prime-phase2-reads.py").stat().st_mode) == 0o644


def test_skill_phase_2_makes_the_call_and_keeps_every_steps_own_line():
    text = SKILL.read_text(encoding="utf-8")
    phase = text.split("## Phase 2: Load Domain-Agnostic Stores", 1)[1].split("## Phase 3", 1)[0]
    assert "\n4.4. Bash: bash core/scripts/prime-phase2-reads.sh   # Bash timeout 600000\n" in phase
    head = phase.split("\n4.4. ", 1)[1].split("\n4.5. ", 1)[0]
    for absent in ("6. Bash:", "5.5a.", "\n5.45.", "\n5.5."):   # the other tests' split anchors
        assert absent not in head, absent
    assert phase.index("\n4.4. ") < phase.index("\n4.5. ")
    for line in ("4.5. Bash: bash core/scripts/commons-primer.sh show",
                 "5.4. Bash: `[ -f agents/<agent>/session/recovery-notice ] && cat agents/<agent>/session/recovery-notice"
                 " && rm -f agents/<agent>/session/recovery-notice || true`",
                 "5.45. Bash: team-state-sync-blockers.sh", "5.5. Bash: team-state-read.sh --json",
                 "5.55. Bash: bash core/scripts/mirror-health.sh", "5.5a. Bash: bash core/scripts/prime-signal-lines.sh",
                 "6. Bash: bash core/scripts/prime-board-lines.sh", "11. Bash: peer-surface.sh"):
        assert "\n" + line in phase, line
    for state in ("FAILED", "NOT RUN", "out_file:", "== end:"):
        assert state in head, state
