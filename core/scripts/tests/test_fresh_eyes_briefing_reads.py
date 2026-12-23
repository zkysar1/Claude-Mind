"""fresh-eyes-briefing-reads: /fresh-eyes-review Phase 2.4-2.6b's five reads in one call.

Pins the five reads in order through the same wrappers and arguments the skill
used, each output printed verbatim under its own exit code; a failed read
(non-zero rc, timeout, a missing or unresolved evolution log) shown as FAILED
with its stderr while the other reads still run, never as an empty value; the
2.6 pipe's two exit codes; a large block kept whole in a scratch file (or
inline with a NOTE when there is no scratch folder); the real runner killing a
grandchild on timeout; the wrapper pattern; and that the skill makes one call.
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
    p2 = skill[skill.index("# 2.4 Evolution engine"):skill.index("## Phase 3")]
    assert p2.count("Bash: bash core/scripts/fresh-eyes-briefing-reads.sh") == 1
    for old in ("tail -n 5 <META_DIR>", "Bash: bash core/scripts/curriculum-evaluate.sh",
                "Bash: wm-read.sh portfolio_health_signal", "Bash: partner-beliefs.sh",
                "Bash: team-state-read.sh --json"):
        assert old not in p2
    assert "Bash: fresh-eyes-cadence-check.sh --verbose" in p2[p2.index("# 2.7 "):]
    assert "`fresh-eyes-briefing-reads.sh`" in skill[skill.index("## Chaining"):]
