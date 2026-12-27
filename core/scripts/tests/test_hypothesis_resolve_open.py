"""hypothesis-resolve-open: /review-hypotheses resolve Step 1's three calls in one call.

Pins the three calls in order through the same scripts and arguments resolve.md
used (--hypothesis passed to the due list only), each output printed whole
under its own exit code; a call that fails, times out, cannot start or prints
what cannot be read shown as `not run/unknown (<reason>)` with its stderr while
the other calls still run, never as an empty result; exit 1 then; a large block
kept whole in a scratch file (or inline with a NOTE); the real runner killing a
grandchild on timeout; usage errors; the wrapper pattern; and that resolve.md
makes the one call and keeps the three calls as its by-hand fallback.
No daemon: every call goes through an injected runner.
"""

import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("hro", SCRIPTS / "hypothesis-resolve-open.py")
hro = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hro)

RESOLVE = REPO / "core/config/review-hypotheses-modes/resolve.md"
SWEEP_OUT = json.dumps({"scanned": 3, "promoted": ["h-1"], "needs_judgment": []}) + "\n"
LANDED_OUT = json.dumps({"scanned": 2, "flagged": [], "degraded": False}, indent=2) + "\n"
DUE_OUT = "active total: 2\nresolves_no_earlier_than arrived: 1\npast resolves_by: 0\nskipped_not_due: 1\n"


class Runner:
    def __init__(self, results=None):
        self.calls = []
        self.results = {hro.SWEEP: (0, SWEEP_OUT, ""), hro.LANDED: (0, LANDED_OUT, ""),
                        hro.DUE: (0, DUE_OUT, "")}
        self.results.update(results or {})

    def __call__(self, script, *args, timeout=hro.CALL_TIMEOUT):
        self.calls.append((script, args))
        return self.results[script]


def _no_scratch():
    return None, "no scratch in this test"


def _heads(out):
    return [ln for ln in out.splitlines() if ln.startswith("=== ")]


def test_three_calls_in_order_with_resolve_mds_arguments(capsys):
    r = Runner()
    assert hro.main([], runner=r, scratch=_no_scratch) == 0
    assert r.calls == [
        ("hypothesis-discovered-overdue-sweep.py", ("--apply", "--output", "json")),
        ("hypothesis-landed-channel-sweep.sh", ("--output", "json")),
        ("hypothesis-due-list.sh", ()),
    ]
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "hypothesis-resolve-open: 3 calls, 0 not run/unknown"
    assert _heads(out) == [
        "=== 1.0 py -3 core/scripts/hypothesis-discovered-overdue-sweep.py --apply --output json (rc 0) ===",
        "=== 1.0b bash core/scripts/hypothesis-landed-channel-sweep.sh --output json (rc 0) ===",
        "=== due bash core/scripts/hypothesis-due-list.sh (rc 0) ===",
    ]
    for whole in (SWEEP_OUT, LANDED_OUT, DUE_OUT):   # verbatim, every line, in order
        assert whole.rstrip("\n") in out
    assert out.index(SWEEP_OUT.strip()) < out.index('"flagged"') < out.index("active total")


def test_hypothesis_goes_to_the_due_list_only(capsys):
    r = Runner()
    assert hro.main(["--hypothesis", "2026-12-01_h-x"], runner=r, scratch=_no_scratch) == 0
    assert r.calls[0][1] == ("--apply", "--output", "json")
    assert r.calls[1][1] == ("--output", "json")
    assert r.calls[2] == ("hypothesis-due-list.sh", ("--hypothesis", "2026-12-01_h-x"))
    assert "=== due bash core/scripts/hypothesis-due-list.sh --hypothesis 2026-12-01_h-x (rc 0) ===" \
        in capsys.readouterr().out


def test_a_failing_call_is_not_run_unknown_and_the_rest_still_run(capsys):
    r = Runner({hro.LANDED: (1, "", "Traceback: boom\n")})
    assert hro.main([], runner=r, scratch=_no_scratch) == 1
    assert [c[0] for c in r.calls] == [hro.SWEEP, hro.LANDED, hro.DUE]
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "hypothesis-resolve-open: 3 calls, 1 not run/unknown: 1.0b (rc 1)"
    assert ("=== 1.0b bash core/scripts/hypothesis-landed-channel-sweep.sh --output json:"
            " not run/unknown (rc 1) ===\n--- stderr ---\nTraceback: boom\n") in out
    assert "=== due bash core/scripts/hypothesis-due-list.sh (rc 0) ===\nactive total: 2" in out


def test_due_list_exit_2_timeout_and_not_started_are_each_named(capsys):
    r = Runner({hro.SWEEP: ("timeout after 115s", "", ""),
                hro.LANDED: ("not run: [Errno 2] No such file", "", ""),
                hro.DUE: (2, "", "pipeline unreadable\n")})
    assert hro.main([], runner=r, scratch=_no_scratch) == 1
    assert len(r.calls) == 3
    out = capsys.readouterr().out
    assert out.splitlines()[0] == ("hypothesis-resolve-open: 3 calls, 3 not run/unknown: "
                                   "1.0 (timeout after 115s); 1.0b (not run: [Errno 2] No such file); "
                                   "due (rc 2)")
    assert "--output json: not run/unknown (timeout after 115s) ===" in out
    assert "--output json: not run/unknown (not run: [Errno 2] No such file) ===" in out
    assert ("=== due bash core/scripts/hypothesis-due-list.sh: not run/unknown (rc 2) ===\n"
            "--- stderr ---\npipeline unreadable") in out


def test_output_that_cannot_be_read_is_never_a_confident_empty(capsys):
    # rc 0 is not enough: an empty or non-JSON sweep, or a due list that printed
    # nothing, has told the model nothing, so it is named, not shown as clean.
    r = Runner({hro.SWEEP: (0, "", ""), hro.LANDED: (0, "[]\n", ""), hro.DUE: (0, "\n", "")})
    assert hro.main([], runner=r, scratch=_no_scratch) == 1
    out = capsys.readouterr().out
    assert "--apply --output json: not run/unknown (rc 0, stdout is not one JSON object) ===" in out
    assert "sweep.sh --output json: not run/unknown (rc 0, stdout is not one JSON object) ===\n[]" in out
    assert "due-list.sh: not run/unknown (rc 0, printed nothing) ===" in out


def test_a_large_block_is_written_whole_to_a_scratch_file(tmp_path, capsys):
    big = "".join(f"due h-{i} [active, short] " + "q" * 200 + "\n" for i in range(60))
    folder = tmp_path / "scratch"
    folder.mkdir()
    r = Runner({hro.DUE: (0, big, "")})
    assert hro.main([], runner=r, scratch=lambda: (folder, "")) == 0
    out = capsys.readouterr().out
    assert big not in out
    f = folder / "call-3.txt"
    assert f.read_text(encoding="utf-8") == big
    assert (f"=== due bash core/scripts/hypothesis-due-list.sh (rc 0; {len(big.encode())} bytes,"
            f" written whole to {f}: Read it) ===") in out


def test_without_a_scratch_folder_a_large_block_prints_whole_with_a_note(capsys):
    big = "z" * (hro.INLINE_MAX + 10) + "\n"
    r = Runner({hro.DUE: (0, big, "")})
    hro.main([], runner=r, scratch=_no_scratch)
    out = capsys.readouterr().out
    assert big in out
    assert ("NOTE: %d bytes printed inline (no scratch file: no scratch in this test); if the"
            " output was cut, run `bash core/scripts/hypothesis-due-list.sh` on its own" % len(big)) in out


def test_scratch_home_needs_agent_and_sid(monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert hro._scratch() == (None, "MIND_AGENT or MIND_SID unset")


def test_the_real_runner_kills_a_grandchild_on_timeout(tmp_path):
    sh = tmp_path / "slow.sh"
    sh.write_text("#!/usr/bin/env bash\necho started\nsleep 30 &\nwait\n", encoding="utf-8")
    t0 = time.monotonic()
    rc, out, err = hro.run(str(sh), timeout=1)
    assert rc == "timeout after 1s" and "started" in out
    assert time.monotonic() - t0 < 15


def test_the_real_runner_runs_a_py_with_this_interpreter_and_a_sh_with_bash(tmp_path):
    py = tmp_path / "echo.py"
    py.write_text("import sys\nprint(' '.join(sys.argv[1:]))\nsys.stderr.write('oops\\n')\nsys.exit(3)\n",
                  encoding="utf-8")
    assert hro.run(str(py), "--apply", "--output", "json") == (3, "--apply --output json\n", "oops\n")
    sh = tmp_path / "echo.sh"
    sh.write_text('#!/usr/bin/env bash\necho "$@"\n', encoding="utf-8")
    assert hro.run(str(sh), "--output", "json") == (0, "--output json\n", "")


def test_arguments_other_than_one_hypothesis_are_a_usage_error(capsys):
    for argv in (["--apply"], ["--hypothesis"], ["--hypothesis", ""], ["--hypothesis", "--json"],
                 ["--hypothesis", "a", "b"]):
        r = Runner()
        assert hro.main(argv, runner=r, scratch=_no_scratch) == 2, argv
        assert r.calls == []
    assert "usage:" in capsys.readouterr().err


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "hypothesis-resolve-open.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/hypothesis-resolve-open.py" "$@"'):
        assert line in text
    assert os.access(sh, os.X_OK)
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    r = subprocess.run(bash_cmd("-n", str(sh)), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_resolve_md_makes_one_call_and_keeps_the_three_as_the_fallback():
    text = RESOLVE.read_text(encoding="utf-8")
    step1 = text[text.index("### Step 1: Load Hypotheses to Check"):text.index("### Step 1.5")]
    bash = [ln for ln in step1.splitlines() if ln.startswith("Bash:")]
    assert bash == ["Bash: bash core/scripts/hypothesis-resolve-open.sh [--hypothesis <id>]"
                    "   # Bash timeout 600000"]
    fallback = step1[step1.index("run its call by hand:"):step1.index("# Step 1.0 (g-115-1629)")]
    for call in ("py -3 core/scripts/hypothesis-discovered-overdue-sweep.py --apply --output json",
                 "bash core/scripts/hypothesis-landed-channel-sweep.sh --output json",
                 "bash core/scripts/hypothesis-due-list.sh [--hypothesis <id>]"):
        assert call in fallback
    for kept in ("ELIGIBLE LANE (g-115-4721)", "never EXPIRE one", "Step 1.0b (g-378-18901)",
                 "Exit 2 = the pipeline could", "never \"nothing due\""):
        assert kept in step1
