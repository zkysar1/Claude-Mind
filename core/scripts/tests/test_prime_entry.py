"""prime-entry: /prime Phase 0.5's three startup calls, made by one script.

Pins the three calls (order, no arguments, stderr merged for the two advisories),
the state= line (first, and byte for byte what the skill's echo printed), that a
step that fails, times out, cannot start or prints what the script cannot read is
named "<step>: unknown|not run (<reason>)" and never shown as a clean result, that
a failing step does not stop the next, and exit 0. Unit tests inject the runner; the
end-to-end tests run the real wrapper, session-state-get.sh and validate-paths.sh in
a temporary home and compare with the three calls made by hand there.
"""

import importlib.util
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (needs the path insert above)

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("prime_entry", SCRIPTS / "prime-entry.py")
pe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pe)

SKILL = REPO / ".claude" / "skills" / "prime" / "SKILL.md"
RATIONALE = REPO / "core" / "config" / "rationale" / "prime-entry.md"

VP_OK = ">> L3 PATH VALIDATOR (agent=a)\n  WORLD_DIR: /w\n    ok (exists, writable)\n>> L3 PATH VALIDATOR: ok\n"
VP_WARN = ">> L3 PATH VALIDATOR (agent=a)\n  WARN META_DIR: NOT CONFIGURED\n>> L3 PATH VALIDATOR: 1 warning(s) — writes may land at wrong path\n"


def _p(stdout="", rc=0, stderr=""):
    return SimpleNamespace(returncode=rc, stdout=stdout, stderr=stderr)


def _runner(state=None, validate=None, lane=None):
    replies = {pe.STATE: state or _p("IDLE\n"), pe.VALIDATE: validate or _p(VP_OK), pe.LANE_PIN: lane or _p("")}
    calls = []

    def run(script, merge):
        calls.append((script, merge))
        r = replies[script]
        if isinstance(r, BaseException):
            raise r
        return r
    return run, calls


def test_three_calls_in_order_with_no_arguments():
    run, calls = _runner()
    pe.render(run)
    assert calls == [("session-state-get.sh", False), ("validate-paths.sh", True), ("lane-pin-review.sh", True)]


def test_state_line_is_first_and_unchanged():
    run, _ = _runner()
    assert pe.render(run) == [
        "state=IDLE",
        "== validate-paths (rc 0) ==", *VP_OK.splitlines(),
        "== lane-pin-review (rc 0) ==", "(no output)"]
    for value in ("NO_AGENT", "UNINITIALIZED", "RUNNING"):
        run, _ = _runner(state=_p(value + "\n"))
        assert pe.render(run)[0] == f"state={value}"


def test_state_read_stderr_follows_the_state_line():
    run, _ = _runner(state=_p("IDLE\n", stderr="note\n"))
    assert pe.render(run)[:2] == ["state=IDLE", "note"]


def test_an_unreadable_state_read_is_never_a_state_line():
    cases = {
        "rc 1": _p("IDLE\n", rc=1, stderr="boom\n"),
        "rc 0, empty output": _p(""),
        "rc 0, not one word": _p("IDLE\nRUNNING\n"),
    }
    for reason, reply in cases.items():
        run, calls = _runner(state=reply)
        got = pe.render(run)
        assert got[0] == f"session-state-get: unknown ({reason})", got
        assert not any(ln.startswith("state=") for ln in got), got
        assert len(calls) == 3
    run, _ = _runner(state=_p("IDLE\n", rc=1, stderr="boom\n"))
    assert pe.render(run)[1:3] == ["  IDLE", "  boom"]


def test_a_failing_step_does_not_stop_the_next():
    run, calls = _runner(state=subprocess.TimeoutExpired("x", 60), validate=FileNotFoundError("no bash"),
                         lane=_p("partial\n", rc=2))
    got = pe.render(run)
    assert got == ["session-state-get: unknown (timed out after 60s)",
                   "validate-paths: not run (no bash)",
                   "lane-pin-review: unknown (rc 2)", "partial"]
    assert [c[0] for c in calls] == list(pe.STEPS)


def test_validator_warnings_are_its_result_and_a_missing_summary_is_unknown():
    run, _ = _runner(validate=_p(VP_WARN))
    got = pe.render(run)
    assert got[1:5] == ["== validate-paths (rc 0) ==", *VP_WARN.splitlines()]
    run, _ = _runner(validate=_p(">> L3 PATH VALIDATOR (agent=a)\n"))
    got = pe.render(run)
    assert got[1] == "validate-paths: unknown (rc 0, no summary line)"
    assert "== validate-paths (rc 0) ==" not in got
    run, _ = _runner(validate=_p(""))
    assert pe.render(run)[1:3] == ["validate-paths: unknown (rc 0, no summary line)", "(no output)"]


def test_lane_pin_banner_is_clean_and_a_crash_or_unread_registry_is_unknown():
    banner = "\n" + "=" * 62 + "\nLANE PIN REVIEW DUE -- the pin is STILL ENFORCED\n"
    run, _ = _runner(lane=_p(banner))
    got = pe.render(run)
    i = got.index("== lane-pin-review (rc 0) ==")
    assert got[i + 1:] == banner.splitlines()
    unread = "[lane-pin-review] could not read the pin registry (nope) -- no review state known\n"
    crash = "Traceback (most recent call last):\n  File x\nImportError: y\n"
    for text, reason in ((unread, "rc 0, pin registry not read"), (crash, "rc 0, crashed")):
        run, _ = _runner(lane=_p(text))
        got = pe.render(run)
        assert f"lane-pin-review: unknown ({reason})" in got, got
        assert "== lane-pin-review (rc 0) ==" not in got


def test_main_prints_every_line_and_exits_0(monkeypatch, capsys):
    run, _ = _runner(state=_p("", rc=1), validate=_p("", rc=1), lane=_p("", rc=1))
    monkeypatch.setattr(pe, "_run", run)
    assert pe.main([]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "session-state-get: unknown (rc 1)", "validate-paths: unknown (rc 1)", "(no output)",
        "lane-pin-review: unknown (rc 1)", "(no output)"]


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "prime-entry.sh"
    text = sh.read_text(encoding="utf-8")
    for line in ('#!/usr/bin/env bash', 'set -euo pipefail',
                 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"', 'cd "$PROJECT_ROOT"',
                 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/prime-entry.py" "$@"'):
        assert line in text.splitlines(), line
    if os.name != "nt":
        assert stat.S_IMODE(sh.stat().st_mode) == 0o755
        assert stat.S_IMODE((SCRIPTS / "prime-entry.py").stat().st_mode) == 0o644


def test_skill_phase_0_5_makes_the_call_and_keeps_the_fallback():
    text = SKILL.read_text(encoding="utf-8")
    phase = text.split("## Phase 0.5: Agent Mode Detection", 1)[1].split("## Phase 1", 1)[0]
    assert "Bash: bash core/scripts/prime-entry.sh" in phase
    for literal in ('state=$(bash core/scripts/session-state-get.sh); echo "state=$state"',
                    "validate-paths.sh", "lane-pin-review.sh", 'IF state == "NO_AGENT":',
                    "core/config/rationale/prime-entry.md"):
        assert literal in phase, literal
    why = RATIONALE.read_text(encoding="utf-8")
    for literal in ("The trailing echo (H1, 2026-05-20)", "L3 PATH DEFENSE (g-115-35)",
                    "LANE-PIN REVIEW SURFACE (g-115-5901)", "Bash: validate-paths.sh", "Bash: lane-pin-review.sh"):
        assert literal in why, literal


# --- end to end: the real wrapper and calls in a temporary home ---------------------------------

def _home(tmp_path, agent_state):
    root = tmp_path / "home"
    (root / "core/scripts").mkdir(parents=True)
    for name in ("prime-entry.sh", "prime-entry.py", "_paths.sh", "_platform.sh", "_runtime_bash.py",
                 "session-state-get.sh", "validate-paths.sh"):
        shutil.copy2(SCRIPTS / name, root / "core/scripts" / name)
    # lane-pin-review.sh needs the world's pin registry; a stand-in prints a known line.
    (root / "core/scripts/lane-pin-review.sh").write_text("#!/usr/bin/env bash\necho 'pin stand-in'\nexit 0\n",
                                                          encoding="utf-8", newline="\n")
    for d in ("world", "meta", "agents/rowan/session"):
        (root / d).mkdir(parents=True)
    (root / "agents/rowan/local-paths.conf").write_text(
        f"WORLD_PATH={(root / 'world').as_posix()}\nMETA_PATH={(root / 'meta').as_posix()}\n",
        encoding="utf-8", newline="\n")
    if agent_state is not None:
        (root / "agents/rowan/session/agent-state").write_text(agent_state, encoding="utf-8")
    return root


def _env(agent):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MIND_", "MIND_")) and k not in ("WORLD_PATH", "META_PATH", "MSYS_NO_PATHCONV")}
    if agent:
        env["MIND_AGENT"] = agent
    return env


def _sh(root, env, cmd):
    return subprocess.run([BASH, "-c", cmd], cwd=root, env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=120)


def test_end_to_end_matches_the_three_calls_made_by_hand(tmp_path):
    for agent, agent_state, expect in (("rowan", "IDLE\n", "state=IDLE"), ("rowan", None, "state=UNINITIALIZED"),
                                       (None, None, "state=NO_AGENT")):
        root = _home(tmp_path / (expect + str(agent)), agent_state)
        env = _env(agent)
        r = _sh(root, env, "bash core/scripts/prime-entry.sh")
        assert r.returncode == 0, r.stderr
        out = r.stdout.splitlines()
        hand_state = _sh(root, env, 'state=$(bash core/scripts/session-state-get.sh); echo "state=$state"')
        assert out[0] == hand_state.stdout.strip() == expect
        hand_vp = _sh(root, env, "bash core/scripts/validate-paths.sh")
        i, j = out.index("== validate-paths (rc 0) =="), out.index("== lane-pin-review (rc 0) ==")
        assert out[i + 1:j] == (hand_vp.stdout + hand_vp.stderr).splitlines()
        assert out[j + 1:] == ["pin stand-in"]
