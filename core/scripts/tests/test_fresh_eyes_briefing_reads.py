"""fresh-eyes-briefing-reads: /fresh-eyes-review Phase 2.4-2.6b's five reads in one call.

Pins the five reads in order through the same wrappers and arguments the skill
used, each output printed verbatim under its own exit code; a failed read
(non-zero rc, timeout, a missing or unresolved evolution log) shown as FAILED
with its stderr while the other reads still run, never as an empty value; the
2.6 pipe's two exit codes; a large block kept whole in a scratch file (or
inline with a NOTE when there is no scratch folder); the real runner killing a
grandchild on timeout; the wrapper pattern; and that the skill makes one call.
With --from 2.2 (Phase 2.2-2.3b's six reads first): eleven blocks in order, the
2.3b pipe's two exit codes, an unset MIND_AGENT shown as two not-run blocks,
a `not read` line naming the fallback on every failed block, and a shared
budget that cuts later reads' timeouts and never runs a read past it.
With --program (/fresh-eyes-program 2.3, 2.4 and 2.6b): three blocks in order,
the 2.3 pipe's two exit codes, a fallback line on every failed block, the same
shared budget, the prepass's own "not read" reaching the model as `unknown`,
and that the program skill makes one call and keeps the 2.6b fallback.
No daemon: every read goes through an injected runner.
"""

import importlib.util
import os
import subprocess
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("febr", SCRIPTS / "fresh-eyes-briefing-reads.py")
febr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(febr)

SKILL = REPO / ".claude/skills/fresh-eyes-review/SKILL.md"
PROGRAM = REPO / ".claude/skills/fresh-eyes-program/SKILL.md"


class Runner:
    def __init__(self, results=None):
        self.calls = []
        self.results = results or {}

    def __call__(self, script, *args, input=None, timeout=febr.READ_TIMEOUT):
        self.calls.append((script, args, input))
        return self.results.get(script, (0, f"out of {script}\nline two\n", ""))


def _meta(tmp_path, lines=None):
    if lines is not None:
        (tmp_path / "evolution-log.jsonl").write_text(lines, encoding="utf-8")
    return tmp_path, ""


def _no_scratch():
    return None, "no scratch in this test"


def test_five_reads_in_order_with_the_skills_arguments(tmp_path, capsys):
    r = Runner({"team-state-read.sh": (0, '{"agent_status": {}}\n', "")})
    rc = febr.main([], runner=r, meta=_meta(tmp_path, '{"event": "a"}\n'), scratch=_no_scratch)
    assert rc == 0
    assert [(c[0], c[1]) for c in r.calls] == [
        ("curriculum-evaluate.sh", ()),
        ("wm-read.sh", ("portfolio_health_signal",)),
        ("team-state-read.sh", ("--json",)),
        ("partner-snapshot.sh", ("--detail",)),
        ("partner-beliefs.sh", ()),
    ]
    assert r.calls[3][2] == '{"agent_status": {}}\n'   # the pipe: team-state's stdout is the input
    out = capsys.readouterr().out
    heads = [ln for ln in out.splitlines() if ln.startswith("=== ")]
    assert heads == [
        "=== 2.4 bash core/scripts/curriculum-evaluate.sh (rc 0) ===",
        "=== 2.4 tail -n 5 <META_DIR>/evolution-log.jsonl (rc 0) ===",
        "=== 2.5 wm-read.sh portfolio_health_signal (rc 0) ===",
        "=== 2.6 team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail"
        " (team-state-read.sh rc 0, partner-snapshot.sh rc 0) ===",
        "=== 2.6b partner-beliefs.sh (rc 0) ===",
    ]
    assert out.splitlines()[0] == "fresh-eyes-briefing-reads: 5 reads, 0 failed"
    assert "out of partner-beliefs.sh\nline two\n" in out   # verbatim, every line


def test_a_failing_read_keeps_rc_and_stderr_and_the_rest_still_run(tmp_path, capsys):
    r = Runner({"wm-read.sh": (1, "partial\n", "daemon refused\n"),
                "curriculum-evaluate.sh": ("timeout after 115s", "", "")})
    rc = febr.main([], runner=r, meta=_meta(tmp_path, "x\n"), scratch=_no_scratch)
    assert rc == 1
    assert len(r.calls) == 5
    out = capsys.readouterr().out
    assert out.splitlines()[0] == ("fresh-eyes-briefing-reads: 5 reads, 2 failed: "
                                   "2.4 curriculum-evaluate.sh (rc timeout after 115s); "
                                   "2.5 wm-read.sh (rc 1)")
    assert "=== 2.5 wm-read.sh portfolio_health_signal (rc 1 FAILED) ===\npartial\n" \
           "--- stderr ---\ndaemon refused\n" in out
    assert "(rc timeout after 115s FAILED) ===" in out
    assert "=== 2.6b partner-beliefs.sh (rc 0) ===" in out


def test_the_pipe_shows_both_exit_codes_and_fails_on_either(tmp_path, capsys):
    r = Runner({"team-state-read.sh": (2, "half", "team-state down\n"),
                "partner-snapshot.sh": (3, "", "team-state UNREADABLE (not JSON)\n")})
    rc = febr.main([], runner=r, meta=_meta(tmp_path, "x\n"), scratch=_no_scratch)
    assert rc == 1
    assert r.calls[3][2] == "half"   # still fed to partner-snapshot, as the pipe did
    out = capsys.readouterr().out
    assert "(team-state-read.sh rc 2, partner-snapshot.sh rc 3 FAILED) ===" in out
    assert "[team-state-read.sh stderr]\nteam-state down\nteam-state UNREADABLE" in out
    r = Runner({"team-state-read.sh": (2, "{}", "x\n")})
    assert febr.main([], runner=r, meta=_meta(tmp_path, "x\n"), scratch=_no_scratch) == 1


def test_the_log_tail_is_the_last_five_lines_whole(tmp_path, capsys):
    rows = "".join(f'{{"n": {i}, "details": "{"d" * 50}"}}\n' for i in range(9)) + '{"n": 9}'
    febr.main([], runner=Runner(), meta=_meta(tmp_path, rows), scratch=_no_scratch)
    out = capsys.readouterr().out
    block = out.split("evolution-log.jsonl (rc 0) ===\n", 1)[1].split("\n=== ", 1)[0]
    assert block.splitlines()[0].endswith("(5 of 10 lines)")
    assert block.splitlines()[1:] == rows.splitlines()[-5:]


def test_an_empty_log_is_a_measured_zero_not_a_failure(tmp_path, capsys):
    assert febr.main([], runner=Runner(), meta=_meta(tmp_path, ""), scratch=_no_scratch) == 0
    assert "(0 of 0 lines)" in capsys.readouterr().out


def test_a_missing_or_unresolved_log_is_a_failed_read(tmp_path, capsys):
    assert febr.main([], runner=Runner(), meta=_meta(tmp_path), scratch=_no_scratch) == 1
    out = capsys.readouterr().out
    assert "evolution-log.jsonl (rc 1 FAILED) ===\n--- stderr ---\nmissing: " in out
    assert "2.4 evolution-log.jsonl (rc 1)" in out.splitlines()[0]
    assert febr.main([], runner=Runner(), meta=(None, "no MIND_META / META_PATH configured"),
                     scratch=_no_scratch) == 1
    assert "unresolved: META_DIR (no MIND_META / META_PATH configured)" in capsys.readouterr().out


def test_a_large_block_is_written_whole_to_a_scratch_file(tmp_path, capsys):
    big = "".join(f"belief {i} " + "q" * 200 + " rather than drift\n" for i in range(60))
    folder = tmp_path / "scratch"
    folder.mkdir()
    made = []

    def scratch():
        made.append(1)
        return folder, ""

    r = Runner({"partner-beliefs.sh": (0, big, "")})
    assert febr.main([], runner=r, meta=_meta(tmp_path, "x\n"), scratch=scratch) == 0
    out = capsys.readouterr().out
    assert big not in out and "rather than drift" not in out
    f = folder / "read-5.txt"
    assert f.read_text(encoding="utf-8") == big
    assert f"=== 2.6b partner-beliefs.sh (rc 0; {len(big.encode())} bytes, written whole to {f}: Read it) ===" in out
    assert made == [1]
    assert "=== 2.5 wm-read.sh portfolio_health_signal (rc 0) ===\nout of wm-read.sh" in out


def test_blocks_past_the_printed_total_go_to_files_too(tmp_path, capsys):
    mid = "m" * (febr.INLINE_MAX - 10) + "\n"
    r = Runner({s: (0, mid, "") for s in ("curriculum-evaluate.sh", "wm-read.sh",
                                          "partner-snapshot.sh", "partner-beliefs.sh")})
    folder = tmp_path / "s"
    folder.mkdir()
    febr.main([], runner=r, meta=_meta(tmp_path, "x\n"), scratch=lambda: (folder, ""))
    out = capsys.readouterr().out
    assert sorted(p.name for p in folder.iterdir()) == ["read-4.txt", "read-5.txt"]
    assert len(out.encode()) < febr.TOTAL_INLINE_MAX + 2000


def test_without_a_scratch_folder_a_large_block_prints_whole_with_a_note(tmp_path, capsys):
    big = "z" * (febr.INLINE_MAX + 10) + "\n"
    r = Runner({"curriculum-evaluate.sh": (0, big, "")})
    febr.main([], runner=r, meta=_meta(tmp_path, "x\n"), scratch=_no_scratch)
    out = capsys.readouterr().out
    assert big in out
    assert ("NOTE: %d bytes printed inline (no scratch file: no scratch in this test); if the"
            " output was cut, run `bash core/scripts/curriculum-evaluate.sh` on its own" % len(big)) in out


def test_scratch_home_needs_agent_and_sid(monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert febr._scratch() == (None, "MIND_AGENT or MIND_SID unset")


def test_the_real_runner_kills_a_grandchild_on_timeout(tmp_path):
    sh = tmp_path / "slow.sh"
    sh.write_text("#!/usr/bin/env bash\necho started\nsleep 30 &\nwait\n", encoding="utf-8")
    t0 = time.monotonic()
    rc, out, err = febr.run(str(sh), timeout=1)
    assert rc == "timeout after 1s" and "started" in out
    assert time.monotonic() - t0 < 15


def test_the_real_runner_reports_rc_and_passes_input(tmp_path):
    sh = tmp_path / "echo.sh"
    sh.write_text("#!/usr/bin/env bash\ncat\necho oops >&2\nexit 3\n", encoding="utf-8")
    assert febr.run(str(sh), input="piped\n") == (3, "piped\n", "oops\n")


def test_arguments_are_a_usage_error(capsys):
    assert febr.main(["--log-lines", "9"], runner=Runner()) == 2
    assert "usage:" in capsys.readouterr().err


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "fresh-eyes-briefing-reads.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/fresh-eyes-briefing-reads.py" "$@"'):
        assert line in text
    assert os.access(sh, os.X_OK)
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    r = subprocess.run(bash_cmd("-n", str(sh)), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_skill_makes_one_reads_call_and_keeps_step_2_7():
    skill = SKILL.read_text(encoding="utf-8")
    p2 = skill[skill.index("# 2.2 Aspiration portfolio"):skill.index("## Phase 3")]
    assert p2.count("Bash: bash core/scripts/fresh-eyes-briefing-reads.sh") == 1
    assert "Bash: bash core/scripts/fresh-eyes-briefing-reads.sh --from 2.2" in p2
    early = p2[:p2.index("# 2.4 Evolution engine")]
    for old in ("Bash: program-portfolio.sh", "Bash: team-state-read.sh --field",
                "Bash: bash core/scripts/directive-mix-check.sh", "Bash: pq-signal-classify.sh",
                "Bash: board-read.sh"):
        assert old not in early
    for block in ("# block: program-portfolio.sh --json; program-portfolio.sh --source agent --json",
                  "# block: team-state-read.sh --field strategic_focus --json",
                  "# block: bash core/scripts/directive-mix-check.sh",
                  '# block: pq-signal-classify.sh --agent "$MIND_AGENT"',
                  "# block: board-read.sh --channel findings --since 30d --unread-only --json"):
        assert early.count(block) == 1, block
    for old in ("tail -n 5 <META_DIR>", "Bash: bash core/scripts/curriculum-evaluate.sh",
                "Bash: wm-read.sh portfolio_health_signal", "Bash: partner-beliefs.sh",
                "Bash: team-state-read.sh --json"):
        assert old not in p2
    assert "Bash: fresh-eyes-cadence-check.sh --verbose" in p2[p2.index("# 2.7 "):]
    assert "`fresh-eyes-briefing-reads.sh`" in skill[skill.index("## Chaining"):]


# --- --from 2.2: Phase 2.2-2.3b's fixed reads first --------------------------

EARLY_CALLS = [
    ("program-portfolio.sh", ("--json",)),
    ("program-portfolio.sh", ("--source", "agent", "--json")),
    ("team-state-read.sh", ("--field", "strategic_focus", "--json")),
    ("directive-mix-check.sh", ()),
    ("pq-signal-classify.sh", ("--agent", "alpha")),
    ("board-read.sh", ("--channel", "findings", "--since", "30d", "--unread-only", "--json")),
    ("board-signal-classify.py", ("--agent", "alpha", "--with-text")),
]
LATE_CALLS = [
    ("curriculum-evaluate.sh", ()),
    ("wm-read.sh", ("portfolio_health_signal",)),
    ("team-state-read.sh", ("--json",)),
    ("partner-snapshot.sh", ("--detail",)),
    ("partner-beliefs.sh", ()),
]


class KeyedRunner(Runner):
    """Results keyed by (script, args), so the two team-state reads differ."""

    def __call__(self, script, *args, input=None, timeout=febr.READ_TIMEOUT):
        self.calls.append((script, args, input, timeout))
        return self.results.get((script, args), (0, f"out of {script}\n", ""))


def test_from_2_2_makes_eleven_reads_in_order(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    r = KeyedRunner({("board-read.sh", EARLY_CALLS[5][1]): (0, '{"id": "f1"}\n', "")})
    rc = febr.main(["--from", "2.2"], runner=r, meta=_meta(tmp_path, "x\n"), scratch=_no_scratch)
    assert rc == 0
    assert [(c[0], c[1]) for c in r.calls] == EARLY_CALLS + LATE_CALLS
    assert r.calls[6][2] == '{"id": "f1"}\n'   # the 2.3b pipe: the board read is the input
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "fresh-eyes-briefing-reads: 11 reads, 0 failed"
    heads = [ln for ln in out.splitlines() if ln.startswith("=== ")]
    assert heads[:6] == [
        "=== 2.2 program-portfolio.sh --json (rc 0) ===",
        "=== 2.2 program-portfolio.sh --source agent --json (rc 0) ===",
        "=== 2.2b team-state-read.sh --field strategic_focus --json (rc 0) ===",
        "=== 2.2b bash core/scripts/directive-mix-check.sh (rc 0) ===",
        '=== 2.3 pq-signal-classify.sh --agent "$MIND_AGENT" (rc 0) ===',
        "=== 2.3b board-read.sh --channel findings --since 30d --unread-only --json"
        ' | py -3 core/scripts/board-signal-classify.py --agent "$MIND_AGENT" --with-text'
        " (board-read.sh rc 0, board-signal-classify.py rc 0) ===",
    ]
    assert heads[6] == "=== 2.4 bash core/scripts/curriculum-evaluate.sh (rc 0) ==="
    assert len(heads) == 11 and "not read" not in out


def test_from_2_2_each_queue_has_its_own_rc_and_a_not_read_line(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    r = KeyedRunner({("program-portfolio.sh", ("--source", "agent", "--json")):
                     (2, "", "program-portfolio: boom (portfolio UNMEASURED)\n")})
    rc = febr.main(["--from", "2.2"], runner=r, meta=_meta(tmp_path, "x\n"), scratch=_no_scratch)
    assert rc == 1
    assert len(r.calls) == 12   # every read still ran
    out = capsys.readouterr().out
    assert out.splitlines()[0] == ("fresh-eyes-briefing-reads: 11 reads, 1 failed: "
                                   "2.2 program-portfolio.sh --source agent (rc 2)")
    assert "=== 2.2 program-portfolio.sh --json (rc 0) ===\nout of program-portfolio.sh" in out
    assert ("=== 2.2 program-portfolio.sh --source agent --json (rc 2 FAILED) ===\n"
            "2.2 program-portfolio.sh --source agent: not read (rc 2); fallback: "
            "`program-portfolio.sh --source agent --json`\n--- stderr ---\n"
            "program-portfolio: boom (portfolio UNMEASURED)") in out


def test_without_the_flag_a_failed_block_has_no_not_read_line(tmp_path, capsys):
    r = Runner({"wm-read.sh": (1, "", "x\n")})
    assert febr.main([], runner=r, meta=_meta(tmp_path, "x\n"), scratch=_no_scratch) == 1
    assert "not read" not in capsys.readouterr().out


def test_from_2_2_the_board_pipe_shows_both_rcs_and_fails_on_either(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    r = KeyedRunner({("board-read.sh", EARLY_CALLS[5][1]): (1, "", "board unreadable\n"),
                     ("board-signal-classify.py", EARLY_CALLS[6][1]):
                     (0, '{"input_bytes": 0, "total": 0}\n', "")})
    assert febr.main(["--from", "2.2"], runner=r, meta=_meta(tmp_path, "x\n"),
                     scratch=_no_scratch) == 1
    assert r.calls[6][2] == ""   # still fed to the classifier, as the pipe did
    out = capsys.readouterr().out
    assert "(board-read.sh rc 1, board-signal-classify.py rc 0 FAILED) ===" in out
    assert "2.3b board-signal-classify.py: not read (board-read.sh rc 1, board-signal-classify.py rc 0)" in out
    assert '{"input_bytes": 0, "total": 0}\n--- stderr ---\n[board-read.sh stderr]\nboard unreadable' in out


def test_from_2_2_with_no_agent_never_runs_an_empty_name(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    r = KeyedRunner()
    assert febr.main(["--from", "2.2"], runner=r, meta=_meta(tmp_path, "x\n"),
                     scratch=_no_scratch) == 1
    called = [c[0] for c in r.calls]
    assert "pq-signal-classify.sh" not in called and "board-read.sh" not in called
    assert "board-signal-classify.py" not in called
    assert called[:4] == ["program-portfolio.sh", "program-portfolio.sh",
                          "team-state-read.sh", "directive-mix-check.sh"]
    assert len(called) == 4 + 5   # the other reads still run
    out = capsys.readouterr().out
    assert "fresh-eyes-briefing-reads: 11 reads, 2 failed" in out.splitlines()[0]
    assert ('=== 2.3 pq-signal-classify.sh --agent "$MIND_AGENT" (not run: MIND_AGENT unset'
            " (the read would pass an empty --agent) FAILED) ===") in out
    assert "2.3b board-signal-classify.py: not read (not run: MIND_AGENT unset" in out


def test_from_2_2_reads_share_one_budget(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    now = [0.0]

    class SlowRunner(KeyedRunner):
        def __call__(self, script, *args, input=None, timeout=febr.READ_TIMEOUT):
            super().__call__(script, *args, input=input, timeout=timeout)
            now[0] += timeout   # every read runs to its timeout
            return f"timeout after {timeout}s", "", ""

    r = SlowRunner()
    rc = febr.main(["--from", "2.2"], runner=r, meta=_meta(tmp_path, "x\n"),
                   scratch=_no_scratch, clock=lambda: now[0])
    assert rc == 1
    timeouts = [c[3] for c in r.calls]
    assert timeouts == [115, 115, 115, 115, 110]   # 570 s in all, never more
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("fresh-eyes-briefing-reads: 11 reads, 10 failed")
    assert "(rc not run: the call's 570s budget is spent FAILED) ===" in out
    assert "2.6b partner-beliefs.sh: not read (rc not run: the call's 570s budget is spent)" in out


def test_only_from_2_2_is_accepted(capsys):
    for argv in (["--from", "2.4"], ["--from"], ["--from", "2.2", "x"]):
        assert febr.main(argv, runner=Runner()) == 2
        assert "usage: fresh-eyes-briefing-reads.sh [--from 2.2]" in capsys.readouterr().err


def test_the_real_runner_runs_a_py_script_with_python(tmp_path):
    py = tmp_path / "echo.py"
    py.write_text("import sys\nsys.stdout.write(sys.stdin.read())\nsys.exit(3)\n", encoding="utf-8")
    assert febr.run(str(py), input="piped\n") == (3, "piped\n", "")


# --- --conventions (LLM-reduction item 543): Step 0's check rides the 2.2 call -----------------

def test_from_2_2_conventions_prints_the_lines_after_line_1_and_changes_nothing_else(
        tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    febr.main(["--from", "2.2"], runner=KeyedRunner(), meta=_meta(tmp_path, "x\n"),
              scratch=_no_scratch, check=lambda: 1 / 0)   # without the flag the check never runs
    plain = capsys.readouterr().out
    lines = ["conventions: Read /c/aspirations.md", "conventions: Read /c/working-memory.md"]
    for argv in (["--from", "2.2", "--conventions"], ["--conventions", "--from", "2.2"]):
        checks, r = [], KeyedRunner({("wm-read.sh", ("portfolio_health_signal",)): (1, "", "x\n")})
        rc = febr.main(argv, runner=r, meta=_meta(tmp_path, "x\n"), scratch=_no_scratch,
                       check=lambda: checks.append(1) or lines)
        assert rc == 1 and checks == [1]   # a failed read still exits 1; the check is no read
        assert [(c[0], c[1]) for c in r.calls] == EARLY_CALLS + LATE_CALLS
        out = capsys.readouterr().out.splitlines()
        assert out[0].startswith("fresh-eyes-briefing-reads: 11 reads, 1 failed")
        assert out[1:3] == lines and out[3].startswith("=== 2.2 program-portfolio.sh --json")
    assert "conventions:" not in plain and plain.splitlines()[1].startswith("=== 2.2 ")


def test_conventions_uses_the_gates_check_on_this_skill_with_the_session(tmp_path, monkeypatch):
    (tmp_path / "loop-entry-gates.py").write_text(
        "def conventions_lines(skill_md=None, scope=None, session_id=None):\n"
        "    return [f'conventions: Read {skill_md}|{session_id}']\n", encoding="utf-8")
    monkeypatch.setattr(febr, "SCRIPT_DIR", tmp_path)
    monkeypatch.setenv("MIND_SID", "sid-3")
    assert febr.conventions() == [f"conventions: Read {SKILL}|sid-3"]
    monkeypatch.delenv("MIND_SID")
    assert febr.conventions() == [f"conventions: Read {SKILL}|None"]


def test_conventions_reads_this_skills_names_with_peek(monkeypatch):
    import context_reads as engine
    seen = []

    def fake(scope, names, session_id=None, peek=False):
        seen.append((list(names), session_id, peek))
        return 0, "/c/session-state.md\n", ""
    monkeypatch.setattr(engine, "run_check", fake)
    monkeypatch.setenv("MIND_SID", "sid-4")
    assert febr.conventions() == ["conventions: Read /c/session-state.md"]
    front = SKILL.read_text(encoding="utf-8").split("conventions: [", 1)[1].split("]", 1)[0]
    assert seen == [([n.strip() for n in front.split(",")], "sid-4", True)]
    monkeypatch.setattr(engine, "run_check", lambda *a, **k: (1, "", "tracker locked\n"))
    assert febr.conventions() == ["conventions: not checked (rc 1: tracker locked)"]


def test_a_check_that_raises_or_cannot_load_is_not_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(febr, "SCRIPT_DIR", tmp_path)
    [line] = febr.conventions()   # no loop-entry-gates.py to load
    assert line.startswith("conventions: not checked (FileNotFoundError: ")
    (tmp_path / "loop-entry-gates.py").write_text(
        "def conventions_lines(**kw):\n    raise RuntimeError('boom')\n", encoding="utf-8")
    assert febr.conventions() == ["conventions: not checked (RuntimeError: boom)"]


def test_conventions_needs_from_2_2(capsys):
    for argv in (["--conventions"], ["--from", "2.2", "--conventions", "--conventions"],
                 ["--from", "--conventions", "2.2"], ["--conventions", "--from", "2.4"]):
        assert febr.main(argv, runner=Runner(), check=lambda: 1 / 0) == 2, argv
        assert "usage: fresh-eyes-briefing-reads.sh [--from 2.2]" in capsys.readouterr().err


def test_skill_step0_reads_the_2_2_lines_and_keeps_the_by_hand_call():
    skill = SKILL.read_text(encoding="utf-8")
    step0 = skill[skill.index("## Step 0: Load Conventions"):skill.index("## Phase 1:")]
    assert "Phase 2.2's `conventions:` lines" in step0
    assert "`not checked` or no such" in step0 and "`Bash: load-conventions.sh` with each front-matter name" in step0
    p2 = skill[skill.index("# 2.2 Aspiration portfolio"):skill.index("## Phase 3")]
    assert "Bash: bash core/scripts/fresh-eyes-briefing-reads.sh --from 2.2 --conventions" in p2


# --- --program (LLM-reduction item 563): /fresh-eyes-program 2.3, 2.4 and 2.6b ----------------

PROGRAM_CALLS = [
    ("team-state-read.sh", ("--json",)),
    ("partner-snapshot.sh", ("--detail", "--completions", "20")),
    ("program-portfolio.sh", ("--json",)),
    ("fresh-eyes-program-prepass.sh", ("--drift-posts",)),
]


def test_program_makes_three_reads_in_order_and_no_review_read(capsys):
    r = KeyedRunner({("team-state-read.sh", ("--json",)): (0, '{"agent_status": {}}\n', "")})
    rc = febr.main(["--program"], runner=r, meta=(None, "never read in this mode"),
                   scratch=_no_scratch)
    assert rc == 0
    assert [(c[0], c[1]) for c in r.calls] == PROGRAM_CALLS
    assert r.calls[1][2] == '{"agent_status": {}}\n'   # the 2.3 pipe: team-state's stdout is the input
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "fresh-eyes-briefing-reads: 3 reads, 0 failed"
    assert [ln for ln in out.splitlines() if ln.startswith("=== ")] == [
        "=== 2.3 team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail"
        " --completions 20 (team-state-read.sh rc 0, partner-snapshot.sh rc 0) ===",
        "=== 2.4 program-portfolio.sh --json (rc 0) ===",
        "=== 2.6b bash core/scripts/fresh-eyes-program-prepass.sh --drift-posts (rc 0) ===",
    ]
    assert "evolution-log" not in out and "not read" not in out
    assert "out of fresh-eyes-program-prepass.sh\n" in out   # verbatim


def test_program_a_failed_read_names_its_fallback_and_the_rest_still_run(capsys):
    r = KeyedRunner({("partner-snapshot.sh", PROGRAM_CALLS[1][1]): (3, "", "team-state UNREADABLE\n"),
                     ("program-portfolio.sh", ("--json",)):
                     (2, "", "program-portfolio: boom (portfolio UNMEASURED)\n")})
    rc = febr.main(["--program"], runner=r, scratch=_no_scratch)
    assert rc == 1
    assert [(c[0], c[1]) for c in r.calls] == PROGRAM_CALLS   # every read still ran
    out = capsys.readouterr().out
    assert out.splitlines()[0] == (
        "fresh-eyes-briefing-reads: 3 reads, 2 failed: 2.3 partner-snapshot.sh"
        " (team-state-read.sh rc 0, partner-snapshot.sh rc 3); 2.4 program-portfolio.sh (rc 2)")
    assert ("2.3 partner-snapshot.sh: not read (team-state-read.sh rc 0, partner-snapshot.sh rc 3);"
            " fallback: `team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail"
            " --completions 20`") in out
    assert ("=== 2.4 program-portfolio.sh --json (rc 2 FAILED) ===\n2.4 program-portfolio.sh: not read"
            " (rc 2); fallback: `program-portfolio.sh --json`\n--- stderr ---\n"
            "program-portfolio: boom (portfolio UNMEASURED)") in out
    assert "=== 2.6b bash core/scripts/fresh-eyes-program-prepass.sh --drift-posts (rc 0) ===" in out


def test_program_prepass_not_read_reaches_the_model_as_unknown(capsys):
    said = ("drift-posts: not read (findings: rc 1)\n"
            "board_signals: unknown (a channel was not read)\n")
    r = KeyedRunner({("fresh-eyes-program-prepass.sh", ("--drift-posts",)): (0, said, "")})
    assert febr.main(["--program"], runner=r, scratch=_no_scratch) == 0
    out = capsys.readouterr().out
    assert said in out and "board_signals: 0" not in out


def test_program_reads_share_the_budget(capsys):
    now = [0.0]

    class SlowRunner(KeyedRunner):
        def __call__(self, script, *args, input=None, timeout=febr.READ_TIMEOUT):
            super().__call__(script, *args, input=input, timeout=timeout)
            now[0] += 300
            return f"timeout after {timeout}s", "", ""

    r = SlowRunner()
    rc = febr.main(["--program"], runner=r, scratch=_no_scratch, clock=lambda: now[0])
    assert rc == 1
    assert [c[3] for c in r.calls] == [115, 115]   # the pipe's two reads; then 570 s is spent
    text = capsys.readouterr().out
    assert text.splitlines()[0].startswith("fresh-eyes-briefing-reads: 3 reads, 3 failed")
    assert ("2.6b fresh-eyes-program-prepass.sh: not read (rc not run: the call's 570s budget"
            " is spent); fallback: `bash core/scripts/fresh-eyes-program-prepass.sh --drift-posts`") in text



def test_program_drift_read_gets_what_is_left_of_the_budget(capsys):
    now = [0.0]

    class TimedRunner(KeyedRunner):
        def __call__(self, script, *args, input=None, timeout=febr.READ_TIMEOUT):
            now[0] += 10
            return super().__call__(script, *args, input=input, timeout=timeout)

    r = TimedRunner()
    febr.main(["--program"], runner=r, scratch=_no_scratch, clock=lambda: now[0])
    timeouts = {c[0]: c[3] for c in r.calls}
    assert timeouts["team-state-read.sh"] == timeouts["program-portfolio.sh"] == febr.READ_TIMEOUT
    assert timeouts["fresh-eyes-program-prepass.sh"] == febr.CALL_BUDGET - 30   # three reads of 10 s before it

def test_program_is_its_own_mode(capsys):
    for argv in (["--program", "--from", "2.2"], ["--from", "2.2", "--program"],
                 ["--program", "--conventions"], ["--program", "--program"], ["--program", "x"]):
        r = Runner()
        assert febr.main(argv, runner=r, check=lambda: 1 / 0) == 2, argv
        assert r.calls == []
        assert "usage: fresh-eyes-briefing-reads.sh [--from 2.2]" in capsys.readouterr().err


def test_program_skill_makes_one_reads_call_and_keeps_each_fallback():
    skill = PROGRAM.read_text(encoding="utf-8")
    p2 = skill[skill.index("# 2.3 Self of partner"):skill.index("## Phase 3")]
    assert p2.count("Bash: bash core/scripts/fresh-eyes-briefing-reads.sh") == 1
    p23 = p2[:p2.index("# 2.4 ")]
    assert ("Bash: bash core/scripts/fresh-eyes-briefing-reads.sh --program   # Bash timeout 600000"
            in p23)
    assert "`not read` fallback alone" in p23 and "(rc 3: UNMEASURED, say so)" in p23
    assert "Bash: team-state-read.sh" not in p2 and "Bash: program-portfolio.sh" not in p2
    p26b = p2[p2.index("# 2.6b "):p2.index("# 2.7 ")]
    assert p26b.index("FAILED:\nBash: bash core/scripts/fresh-eyes-program-prepass.sh --drift-posts\n") \
        < p26b.index("Bash: board-read.sh --channel coordination")
    assert p2[p2.index("# 2.6 Drift"):p2.index("# 2.6b ")].count(
        "Bash: pending-questions-read.sh --all-agents") == 1   # 2.6 keeps its own call
    assert "`fresh-eyes-briefing-reads.sh --program`" in skill[skill.index("## Chaining"):]
