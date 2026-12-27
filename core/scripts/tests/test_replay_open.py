"""replay-open: /replay Step 1's four fixed calls in one call.

Pins the calls in order through the same wrappers and arguments the skill
used: the candidate read's stdout saved byte for byte to --pool-out (and never
printed), the draw reading that file with only the flags passed, the two
experience reads with their exact flags. A failed read is "<step>: not read"
and a failed save is "pool: not saved", never an empty batch or an empty list;
nothing is drawn from a pool that was not saved or from a failed read; the
other steps still run and the exit is 1. Also the usage exits, the selftest,
the real runner's undecoded newlines, the wrapper pattern and the skill's
call. No daemon: every call goes through an injected runner or a stub script.
"""

import importlib.util
import os
import re
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("replay_open", SCRIPTS / "replay-open.py")
ro = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ro)

SKILL = REPO / ".claude/skills/replay/SKILL.md"
POOL = '[{"id": "2026-12-01_h\u00e9", "outcome": "CORRECTED", "surprise": 8}]\n'
EXP_GE = ("--type", "goal_execution", "--most-retrieved", "10", "--summary")
EXP_HF = ("--type", "hypothesis_formation", "--most-retrieved", "10", "--summary")


class Runner:
    def __init__(self, results=None):
        self.calls = []
        self.results = {"pipeline-read.sh": (0, POOL, ""),
                        "replay-batch.sh": (0, '{\n  "picks": [{"id": "h1"}]\n}\n', "")}
        self.results.update(results or {})

    def __call__(self, script, *args, timeout=ro.CALL_TIMEOUT):
        self.calls.append((script, args))
        if script == "experience-read.sh":
            return self.results.get(args[1], (0, f"exp-{args[1]} \u2014 summary\n", ""))
        return self.results[script]


def _main(tmp_path, capsys, argv=None, runner=None, **kw):
    pool = tmp_path / "replay-pool.json"
    r = runner or Runner()
    rc = ro.main(["--pool-out", str(pool), *(argv or [])], runner=r, **kw)
    return rc, capsys.readouterr().out, r, pool


def test_four_calls_in_order_with_the_skills_arguments(tmp_path, capsys):
    rc, out, r, pool = _main(tmp_path, capsys, ["--category", "infra", "--n", "7"])
    assert rc == 0
    assert r.calls == [
        ("pipeline-read.sh", ("--replay-candidates",)),
        ("replay-batch.sh", ("--pool", str(pool), "--category", "infra", "--n", "7")),
        ("experience-read.sh", EXP_GE),
        ("experience-read.sh", EXP_HF),
    ]
    assert out.startswith("replay-open: 4 steps, 0 failed\n")
    assert '"picks": [{"id": "h1"}]' in out
    assert "exp-goal_execution \u2014 summary" in out and "exp-hypothesis_formation" in out
    assert "FAILED" not in out and "not read" not in out


def test_the_pool_is_the_reads_stdout_byte_for_byte_and_never_printed(tmp_path, capsys):
    rc, out, _, pool = _main(tmp_path, capsys)
    assert pool.read_bytes() == POOL.encode("utf-8")
    assert f"pool: saved to {pool} ({len(POOL.encode('utf-8'))} bytes)" in out
    assert "CORRECTED" not in out


def test_draw_gets_only_the_flags_passed(tmp_path, capsys):
    rc, _, r, pool = _main(tmp_path, capsys)
    assert rc == 0 and r.calls[1] == ("replay-batch.sh", ("--pool", str(pool)))


def test_failed_candidate_read_is_not_read_and_nothing_is_drawn(tmp_path, capsys):
    pool = tmp_path / "replay-pool.json"
    pool.write_text("[stale pool from an earlier run]", encoding="utf-8")
    r = Runner({"pipeline-read.sh": (1, "", "[runtime] daemon error\n")})
    rc, out, r, pool = _main(tmp_path, capsys, runner=r)
    assert rc == 1
    assert "candidates: not read (rc 1)" in out and "[runtime] daemon error" in out
    assert pool.read_bytes() == b""   # truncated as the redirect did: no stale pool survives
    assert "batch: not drawn (the candidate read failed)" in out
    assert [c[0] for c in r.calls] == ["pipeline-read.sh", "experience-read.sh", "experience-read.sh"]
    assert "replay-open: 4 steps, 2 failed: candidates, batch" in out
    assert '"picks"' not in out


def test_failed_save_is_not_saved_and_nothing_is_drawn(tmp_path, capsys):
    r = Runner()
    pool = tmp_path / "no-such-dir" / "replay-pool.json"
    rc = ro.main(["--pool-out", str(pool)], runner=r)
    out = capsys.readouterr().out
    assert rc == 1
    assert re.search(r"pool: not saved \(FileNotFoundError: ", out)
    assert "batch: not drawn (the pool was not saved)" in out
    assert "replay-batch.sh" not in [c[0] for c in r.calls]
    assert [c[1] for c in r.calls if c[0] == "experience-read.sh"] == [EXP_GE, EXP_HF]
    assert "=== candidates: pipeline-read.sh --replay-candidates (rc 0) FAILED ===" in out


def test_a_refused_draw_is_not_drawn_never_an_empty_batch(tmp_path, capsys):
    msg = "replay-batch: the pool is empty input -- refusing to report an empty batch\n"
    r = Runner({"pipeline-read.sh": (0, "", ""), "replay-batch.sh": (1, "", msg)})
    rc, out, r, pool = _main(tmp_path, capsys, runner=r)
    assert rc == 1
    assert "batch: not drawn (rc 1)" in out and msg.strip() in out
    assert "pool: saved to" in out and "(0 bytes)" in out
    assert len([c for c in r.calls if c[0] == "experience-read.sh"]) == 2


def test_failed_experience_read_is_not_read_and_an_empty_one_is_none(tmp_path, capsys):
    r = Runner({"goal_execution": (3, "", "no daemon\n"),
                "hypothesis_formation": (0, "", "")})
    rc, out, r, _ = _main(tmp_path, capsys, runner=r)
    assert rc == 1
    assert "goal_execution: not read (rc 3)" in out and "no daemon" in out
    assert "(nothing printed: none)" in out
    assert "replay-open: 4 steps, 1 failed: goal_execution" in out


def test_a_timeout_or_unstarted_call_is_not_read(tmp_path, capsys):
    r = Runner({"pipeline-read.sh": ("timeout after 115s", "", ""),
                "hypothesis_formation": ("not run: boom", "", "")})
    rc, out, _, _ = _main(tmp_path, capsys, runner=r)
    assert rc == 1
    assert "candidates: not read (rc timeout after 115s)" in out
    assert "hypothesis_formation: not read (rc not run: boom)" in out


def test_usage_errors_exit_2(tmp_path, capsys):
    assert ro.main([], runner=Runner()) == 2
    with pytest.raises(SystemExit) as e:
        ro.main(["--pool-out", str(tmp_path / "p"), "--n", "ten"], runner=Runner())
    assert e.value.code == 2


def test_selftest_passes(capsys):
    assert ro.main(["--selftest"]) == 0
    assert "selftest OK" in capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="POSIX stub script")
def test_real_runner_keeps_newlines_and_bytes(tmp_path, monkeypatch):
    stub = tmp_path / "stub.sh"
    stub.write_bytes(b"#!/usr/bin/env bash\nprintf 'a\\r\\nb\\xc3\\xa9\\n'; echo warn >&2; exit 4\n")
    monkeypatch.setattr(ro, "SCRIPT_DIR", tmp_path)
    rc, out, err = ro.run("stub.sh")
    assert (rc, out, err) == (4, "a\r\nb\u00e9\n", "warn\n")


def test_wrapper_follows_the_repo_pattern():
    sh = (SCRIPTS / "replay-open.sh").read_text(encoding="utf-8")
    assert sh.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/replay-open.py" "$@"'):
        assert line in sh
    if os.name != "nt":
        assert (SCRIPTS / "replay-open.sh").stat().st_mode & 0o777 == 0o755
        assert (SCRIPTS / "replay-open.py").stat().st_mode & 0o777 == 0o644


def test_skill_step1_makes_the_call_and_keeps_the_fallback():
    text = SKILL.read_text(encoding="utf-8")
    step = text[text.index("## Step 1: Select Replay Candidates"):text.index("## Step 1.5")]
    assert "Bash: replay-open.sh --pool-out <scratch>/replay-pool.json" in step
    assert "[--category <cat>] [--n <max_replay_items>]" in step
    assert "Bash: pipeline-read.sh --replay-candidates" not in step
    assert "pipeline-read.sh --replay-candidates > F" in step
    assert "replay-batch.sh --pool F with the same flags" in step
