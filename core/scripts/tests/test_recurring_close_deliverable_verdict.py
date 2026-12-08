""": recurring-close.sh keeps a DURABLE record of a stale or missing
deliverable-verify verdict, and of a streak-break reflector that exited non-zero.

Before this goal, when deliverable-verify.py returned `stale` or `missing`, the
only signal was a line on stderr that died with the close's stdout — a recurring
goal that silently stopped producing its deliverable left no trace in the record
(ZDS omni, g-016-176: after a deliverable_file was added, 4 of the next 13 fires
skipped it anyway, and the warning string appeared 0 times in the diary). The
close now appends ONE execution-diary observation naming the goal, the verdict,
the deliverable path and its mtime, and stamps `last_deliverable_verdict` on the
goal (rides the counter-fields daemon write). The streak-break reflector's rc is
captured instead of swallowed by `|| true`, and a non-zero rc appends one
observation naming the step and its rc.

Everything here is FLAG-ONLY: neither record ever blocks a close.

The blocks under test are extracted from recurring-close.sh and run as shipped
(guard-920): the deliverable block verbatim against a real deliverable-verify.py
verdict, the streak-break block against a fake reflector whose exit code is the
injected variable. The diary is the real execution-diary.sh -> execution-diary.py
append path, isolated by MIND_AGENT_DIR.

Run: STORAGE_BACKEND=local python3 -m pytest \
    core/scripts/tests/test_recurring_close_deliverable_verdict.py -v
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
RECURRING_CLOSE_SH = CORE_SCRIPTS / "recurring-close.sh"

sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(REPO_ROOT))
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash")

SRC = RECURRING_CLOSE_SH.read_text(encoding="utf-8")
GID = "g-100-01"


# ─────────────────────────── block extraction ───────────────────────────
def _deliverable_block() -> str:
    """The `if [ stale ] || [ missing ]` diary block, verbatim. Anchored on its
    own comment so a reordering elsewhere cannot move it."""
    lines = SRC.split("\n")
    starts = [i for i, l in enumerate(lines)
              if l.startswith('if [ "$DELIV_VERDICT" = "stale" ]')]
    assert len(starts) == 1, f"deliverable-block anchor matched {len(starts)} lines, want 1"
    end = next(i for i in range(starts[0] + 1, len(lines)) if lines[i] == "fi")
    return "\n".join(lines[starts[0]:end + 1])


DELIVERABLE_BLOCK = _deliverable_block()


def _sbr_block() -> str:
    """The streak-break reflector block, verbatim. Anchored on its mktemp so the
    capture + diary branch both travel together."""
    lines = SRC.split("\n")
    starts = [i for i, l in enumerate(lines) if l == "SBR_OUT=$(mktemp)"]
    assert len(starts) == 1, f"SBR-block anchor matched {len(starts)} lines, want 1"
    end = next(i for i in range(starts[0] + 1, len(lines)) if lines[i] == "rm -f \"$SBR_OUT\"")
    return "\n".join(lines[starts[0]:end + 1])


SBR_BLOCK = _sbr_block()


# ─────────────────────────── fixture / runner ───────────────────────────
def _seed(world: Path, project_root: Path, *, deliverable=None, create_deliverable=True,
          last_achieved=None) -> Path:
    """A recurring goal (so the verify block and counter write both see it) and an
    optional deliverable_file. `deliverable` is the value stored on the goal
    (relative or absolute); `create_deliverable=False` names a path that is NOT on
    disk (the `missing` verdict). Returns the aspirations.jsonl path."""
    world.mkdir(parents=True, exist_ok=True)
    if deliverable is not None:
        if create_deliverable:
            df = project_root / deliverable
            df.parent.mkdir(parents=True, exist_ok=True)
            df.write_text("content\n", encoding="utf-8")
    goal = {"id": GID, "title": "Recurring goal", "status": "pending", "priority": "MEDIUM",
            "recurring": True, "interval_hours": 4.0, "consecutive_routine": 0,
            "consecutive_deep": 0, "substantive_runs": 0, "substantive_hits": 0,
            "blocked_by": [], "participants": ["agent"]}
    if deliverable is not None:
        goal["deliverable_file"] = deliverable
    if last_achieved is not None:
        goal["lastAchievedAt"] = last_achieved
    asp = {"id": "asp-100", "title": "Test", "motivation": "t", "scope": "project",
           "priority": "MEDIUM", "status": "active", "created": "2026-09-25T00:00:00",
           "goals": [goal]}
    sf = world / "aspirations.jsonl"
    sf.write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return sf


def _agent_dir(tmp: Path) -> Path:
    ad = tmp / "agents" / "alpha"
    (ad / "session").mkdir(parents=True, exist_ok=True)
    return ad


def _base_env(tmp: Path, agent_dir: Path, project_root: Path) -> dict:
    env = dict(os.environ)
    for key in ("BODY_ROLE", "MIND_SID", "RT_PORT_FILE", "BODY_WM_PATH"):
        env.pop(key, None)
    env.update({
        "MIND_AGENT": "alpha",
        "MIND_AGENT_DIR": str(agent_dir),
        "MIND_WORLD": str(tmp / "world"),
        "MIND_META": str(tmp / "meta"),
        "STORAGE_BACKEND": "local",  # guard-955
    })
    (tmp / "meta").mkdir(parents=True, exist_ok=True)
    return env


def _read_diary(agent_dir: Path) -> list:
    p = agent_dir / "session" / "execution-diary.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _verdict(sf: Path, project_root: Path) -> str:
    """Run the REAL deliverable-verify.py so the block under test gets the same
    verdict the production path would."""
    proc = subprocess.run(
        [sys.executable, str(CORE_SCRIPTS / "deliverable-verify.py"),
         "--goal-id", GID, "--source-file", str(sf), "--agent", "alpha",
         "--project-root", str(project_root)],
        capture_output=True, text=True, timeout=30)
    return proc.stdout.strip()


def _run_deliverable_block(tmp: Path, *, deliverable=None, last_achieved=None,
                           create_deliverable=True):
    """Run the extracted deliverable block end to end (heredoc -> execution-diary.sh
    append). Returns (proc, agent_dir, sf, verdict)."""
    world = tmp / "world"
    project_root = tmp / "proj"
    project_root.mkdir(parents=True, exist_ok=True)
    sf = _seed(world, project_root, deliverable=deliverable, last_achieved=last_achieved,
               create_deliverable=create_deliverable)
    agent_dir = _agent_dir(tmp)
    verdict = _verdict(sf, project_root)
    env = _base_env(tmp, agent_dir, project_root)
    env.update({"GOAL_ID": GID, "SRC_FILE": str(sf), "PROJECT_ROOT": str(project_root),
                "SCRIPT_DIR": str(CORE_SCRIPTS), "DELIV_VERDICT": verdict})
    proc = subprocess.run([BASH, "-c", DELIVERABLE_BLOCK], capture_output=True,
                          text=True, env=env, timeout=60)
    return proc, agent_dir, sf, verdict


# ─────────────────────── outcome 1: one observation ───────────────────────
def test_stale_deliverable_emits_exactly_one_diary_observation(tmp_path):
    """A stale deliverable (mtime <= lastAchievedAt) appends ONE observation naming
    the goal, the verdict, the resolved path and the file's mtime."""
    # lastAchievedAt far in the future -> mtime is never after it -> stale
    future = "2999-01-01T00:00:00"
    proc, agent_dir, sf, verdict = _run_deliverable_block(
        tmp_path, deliverable="agents/alpha/REPORT.md", last_achieved=future,
        create_deliverable=True)
    assert verdict == "stale", verdict
    assert proc.returncode == 0, proc.stderr  # flag-only: the close must not break
    entries = _read_diary(agent_dir)
    obs = [e for e in entries if e.get("entry_type") == "observation"]
    assert len(obs) == 1, f"expected exactly one observation, got {len(obs)}: {entries}"
    e = obs[0]
    assert e["goal_id"] == GID
    c = e["content"]
    assert f"verdict=stale" in c and f"goal={GID}" in c
    assert "agents/alpha/REPORT.md" in c, "the deliverable path must be named"
    assert "mtime=" in c and c.split("mtime=", 1)[1] != "(n/a)", \
        "an existing file must carry a real mtime, not (n/a)"


def test_missing_deliverable_emits_exactly_one_diary_observation(tmp_path):
    """A named deliverable_file that does not exist appends ONE observation with
    verdict=missing and mtime=(n/a) (there is no file to stat)."""
    future = "2999-01-01T00:00:00"
    proc, agent_dir, sf, verdict = _run_deliverable_block(
        tmp_path, deliverable="agents/alpha/GONE.md", last_achieved=future,
        create_deliverable=False)
    assert verdict == "missing", verdict
    assert proc.returncode == 0, proc.stderr
    obs = [e for e in _read_diary(agent_dir) if e.get("entry_type") == "observation"]
    assert len(obs) == 1, f"expected exactly one observation, got {len(obs)}"
    c = obs[0]["content"]
    assert "verdict=missing" in c and f"goal={GID}" in c
    assert "agents/alpha/GONE.md" in c
    assert "mtime=(n/a)" in c, "a missing file has no mtime"


# ─────────────────────── outcome 3: flag-only, close proceeds ───────────────────────
@pytest.mark.parametrize("verdict", ["advanced", "skip"])
def test_no_observation_when_the_deliverable_is_fine(tmp_path, verdict):
    """advanced / skip are the healthy verdicts: the block is gated on
    stale/missing, so neither appends anything. This is the flag-only floor —
    a healthy close is indistinguishable from before."""
    world = tmp_path / "world"
    project_root = tmp_path / "proj"
    project_root.mkdir(parents=True, exist_ok=True)
    # Build a store whose goal carries the verdict we want to force, bypassing the
    # real verify by setting DELIV_VERDICT directly.
    sf = _seed(world, project_root, deliverable="agents/alpha/REPORT.md",
               last_achieved="2000-01-01T00:00:00")
    agent_dir = _agent_dir(tmp_path)
    env = _base_env(tmp_path, agent_dir, project_root)
    env.update({"GOAL_ID": GID, "SRC_FILE": str(sf), "PROJECT_ROOT": str(project_root),
                "SCRIPT_DIR": str(CORE_SCRIPTS), "DELIV_VERDICT": verdict})
    proc = subprocess.run([BASH, "-c", DELIVERABLE_BLOCK], capture_output=True,
                          text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert _read_diary(agent_dir) == [], f"{verdict} is healthy; nothing may be written"


def test_a_diary_failure_never_breaks_the_close(tmp_path, monkeypatch):
    """FLAG-ONLY proof: even if the diary append itself fails, the block exits 0
    (the `|| true` tail), so the close proceeds. Inject a broken diary writer."""
    project_root = tmp_path / "proj"
    project_root.mkdir(parents=True, exist_ok=True)
    sf = _seed(tmp_path / "world", project_root, deliverable="agents/alpha/R.md",
               last_achieved="2999-01-01T00:00:00")
    agent_dir = _agent_dir(tmp_path)
    # Point SCRIPT_DIR at a dir with a diary writer that always fails.
    fake_sd = tmp_path / "fake_sd"
    (fake_sd / "session").mkdir(parents=True)
    (fake_sd / "execution-diary.sh").write_text("#!/usr/bin/env bash\nexit 7\n", encoding="utf-8")
    (fake_sd / "execution-diary.sh").chmod(0o755)
    env = _base_env(tmp_path, agent_dir, project_root)
    env.update({"GOAL_ID": GID, "SRC_FILE": str(sf), "PROJECT_ROOT": str(project_root),
                "SCRIPT_DIR": str(fake_sd), "DELIV_VERDICT": "stale"})
    proc = subprocess.run([BASH, "-c", DELIVERABLE_BLOCK], capture_output=True,
                          text=True, env=env, timeout=60)
    assert proc.returncode == 0, (
        f"a diary failure must not break the close (flag-only), got rc={proc.returncode}: "
        f"{proc.stderr}")


# ─────────────────────── outcome 2: the stamp rides the counter write ───────────────────────
def test_the_verdict_is_stamped_on_the_goal(tmp_path):
    """The counter-fields heredoc carries DELIV_VERDICT into last_deliverable_verdict.
    Driven through the real counter block (same extraction the batch test uses) so
    the stamp is proven on the record, not just in a dict."""
    from _daemon_fixture import DaemonFixture
    src = SRC
    # Extract the counter-fields heredoc exactly as test_recurring_close_counter_batch does.
    i = src.index("finalize_counters() {")
    h = src.index("python3 - <<'PYEOF'", i)
    start = src.index("\n", h) + 1
    heredoc = src[start:src.index("\nPYEOF\n", start) + 1]

    world = tmp_path / "world"
    project_root = tmp_path / "proj"
    project_root.mkdir(parents=True, exist_ok=True)
    sf = _seed(world, project_root, deliverable="agents/alpha/R.md",
               last_achieved="2000-01-01T00:00:00")
    agent_dir = _agent_dir(tmp_path)
    env = dict(os.environ)
    for key in ("BODY_ROLE", "MIND_SID", "RT_PORT_FILE", "BODY_WM_PATH"):
        env.pop(key, None)
    env.update({
        "GID": GID, "SF": str(sf), "OUTCOME": "routine", "OUTCOME_ORIGIN": "genuine",
        "SRC_FLAG": "world", "SD": str(CORE_SCRIPTS), "NOW": "2026-10-03T12:00:00",
        "INTERVAL_REVIEW_FILE": str(tmp_path / "review.txt"),
        "COUNTER_FAILURE_FILE": str(tmp_path / "cff.txt"),
        "DELIV_VERDICT": "stale",
        "MIND_WORLD": str(world), "MIND_META": str(tmp_path / "meta"),
        "MIND_AGENT": "alpha", "MIND_AGENT_DIR": str(agent_dir),
        "BODY_WM_PATH": str(tmp_path / "wm.yaml"),
        "STORAGE_BACKEND": "local",
    })
    (tmp_path / "meta").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cff.txt").write_text("", encoding="utf-8")
    with DaemonFixture(world) as df:
        env["RT_DIR"] = str(df.runtime_dir)  # child _rt must reach THE fixture, not a box daemon
        proc = subprocess.run([sys.executable, "-"], input=heredoc, capture_output=True,
                              text=True, env=env, cwd=str(REPO_ROOT), timeout=120)
    assert proc.returncode == 0, proc.stderr
    g = next(g for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()
             for g in json.loads(line).get("goals", []) if g["id"] == GID)
    assert g.get("last_deliverable_verdict") == "stale", (
        f"the close must stamp the verdict on the goal; got {g.get('last_deliverable_verdict')!r}")


def test_the_stamp_is_never_written_empty(tmp_path):
    """An empty DELIV_VERDICT (verify unreachable and nothing echoed) must not put
    an empty string on the goal."""
    from _daemon_fixture import DaemonFixture
    src = SRC
    i = src.index("finalize_counters() {")
    h = src.index("python3 - <<'PYEOF'", i)
    start = src.index("\n", h) + 1
    heredoc = src[start:src.index("\nPYEOF\n", start) + 1]

    world = tmp_path / "world"
    project_root = tmp_path / "proj"
    project_root.mkdir(parents=True, exist_ok=True)
    sf = _seed(world, project_root, deliverable=None)
    agent_dir = _agent_dir(tmp_path)
    env = dict(os.environ)
    for key in ("BODY_ROLE", "MIND_SID", "RT_PORT_FILE", "BODY_WM_PATH"):
        env.pop(key, None)
    env.update({
        "GID": GID, "SF": str(sf), "OUTCOME": "routine", "OUTCOME_ORIGIN": "genuine",
        "SRC_FLAG": "world", "SD": str(CORE_SCRIPTS), "NOW": "2026-10-03T12:00:00",
        "INTERVAL_REVIEW_FILE": str(tmp_path / "review.txt"),
        "COUNTER_FAILURE_FILE": str(tmp_path / "cff.txt"),
        "DELIV_VERDICT": "",
        "MIND_WORLD": str(world), "MIND_META": str(tmp_path / "meta"),
        "MIND_AGENT": "alpha", "MIND_AGENT_DIR": str(agent_dir),
        "BODY_WM_PATH": str(tmp_path / "wm.yaml"),
        "STORAGE_BACKEND": "local",
    })
    (tmp_path / "meta").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cff.txt").write_text("", encoding="utf-8")
    with DaemonFixture(world) as df:
        env["RT_DIR"] = str(df.runtime_dir)  # child _rt must reach THE fixture, not a box daemon
        proc = subprocess.run([sys.executable, "-"], input=heredoc, capture_output=True,
                              text=True, env=env, cwd=str(REPO_ROOT), timeout=120)
    assert proc.returncode == 0, proc.stderr
    g = next(g for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()
             for g in json.loads(line).get("goals", []) if g["id"] == GID)
    assert "last_deliverable_verdict" not in g, "an empty verdict must not be written"


# ─────────────────────── streak-break reflector rc ───────────────────────
def _run_sbr_block(tmp_path, *, reflector_rc: int):
    """Run the extracted streak-break block against a fake reflector that exits with
    reflector_rc. Returns (proc, agent_dir, captured_stdout)."""
    project_root = tmp_path / "proj"
    project_root.mkdir(parents=True, exist_ok=True)
    agent_dir = _agent_dir(tmp_path)
    # A fake streak-break-reflector.py on a fake SCRIPT_DIR, so the block calls OUR
    # stub (same argv shape) and we control its exit code.
    fake_sd = tmp_path / "fake_sd"
    fake_sd.mkdir()
    stub = fake_sd / "streak-break-reflector.py"
    stub.write_text(
        "import sys\nprint('reflector ran')\n"
        f"sys.exit({reflector_rc})\n", encoding="utf-8")
    # The block hardcodes "$SCRIPT_DIR/execution-diary.sh". A COPY of the real
    # wrapper into the fake dir breaks it: the wrapper sources _paths.sh from its
    # OWN $0 dir, which in a temp dir has no _paths.sh -> set -euo pipefail dies
    # -> `|| true` swallows it -> zero observations. Forward to the REAL wrapper
    # instead: its $0 then resolves _paths.sh / execution-diary.py correctly, and
    # execution-diary.py honours MIND_AGENT_DIR for the isolated diary.
    (fake_sd / "execution-diary.sh").write_text(
        '#!/usr/bin/env bash\nexec bash "%s" "$@"\n' % (CORE_SCRIPTS / "execution-diary.sh"),
        encoding="utf-8")
    env = _base_env(tmp_path, agent_dir, project_root)
    env.update({"GOAL_ID": GID, "SCRIPT_DIR": str(fake_sd), "MIND_AGENT": "alpha"})
    proc = subprocess.run([BASH, "-c", SBR_BLOCK], capture_output=True, text=True,
                          env=env, timeout=60)
    return proc, agent_dir, proc.stdout


def test_a_failing_reflector_is_recorded_and_does_not_break_close(tmp_path):
    """A non-zero reflector rc appends ONE observation naming the step and the rc,
    and the block still exits 0 (fail-silent preserved, now fail-VISIBLE)."""
    proc, agent_dir, stdout = _run_sbr_block(tmp_path, reflector_rc=3)
    assert proc.returncode == 0, (
        f"a reflector failure must not break the close (flag-only), got rc={proc.returncode}: "
        f"{proc.stderr}")
    obs = [e for e in _read_diary(agent_dir) if e.get("entry_type") == "observation"]
    assert len(obs) == 1, f"expected one observation for a failing reflector, got {len(obs)}"
    c = obs[0]["content"]
    assert "streak-break reflector failed" in c
    assert "streak-break-reflector.py" in c, "the failing step must be named"
    assert "rc=3" in c, f"the rc must be named, got {c!r}"
    assert "reflector ran" in stdout, "the reflector's own stdout must still be surfaced"


def test_a_clean_reflector_writes_nothing(tmp_path):
    """rc=0 is the healthy path: no observation (nothing to record), close proceeds."""
    proc, agent_dir, stdout = _run_sbr_block(tmp_path, reflector_rc=0)
    assert proc.returncode == 0, proc.stderr
    assert _read_diary(agent_dir) == [], "a clean reflector must not be recorded"
    assert "reflector ran" in stdout


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))