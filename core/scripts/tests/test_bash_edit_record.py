"""test_bash_edit_record.py — rb-1761 Bash-blind gap closure (over-inclusion fix).

Verifies core/scripts/bash-edit-record.sh: the PostToolUse[Bash] companion to
uncommitted-edits-record.sh that records neutral-path framework files an agent
creates/modifies via the Bash tool into <agent>/session/uncommitted-edits.jsonl,
so iteration-commit.sh's partner-uncommitted-log filter (g-115-697) can drop
them from a partner's commit.

Root incident: alpha's brand-new core/scripts/knowledge-graph-build.py (+ test,
545 LOC) created via Bash were absent from alpha's uncommitted-edits.jsonl
(Write/Edit recorder is Bash-blind), so echo's iteration-commit d78979bd swept
them under echo's authorship with no fresh-eyes review (2026-06-20). Two prior
events.py sweeps the same week. This recorder closes the gap WITHOUT touching
iteration-commit.sh (purely additive) and WITHOUT the rb-1794 allowlist flip.

Design contract exercised here:
  - records a neutral file whose mtime is NEWER than the per-session cursor;
  - first run (no cursor) records NOTHING and seeds the cursor (no over-capture
    of pre-existing partner WIP);
  - skips a file OLDER than the cursor;
  - dedups against already-logged changes: same file AND mtime (g-115-11374),
    reading only the last 1 MiB of the log, so its cost does not follow the log's
    size (g-115-12620);
  - credits each change to the one session whose command was running when it
    happened, from the in-flight windows in _bash_inflight.py (g-115-11374);
  - logs no row for a change another agent of the checkout logged with its
    Write/Edit recorder, and names no session for one that a command of another
    agent can have made too (g-378-17490);
  - resolves the agent from the payload session_id binding when MIND_AGENT is
    absent (the production PostToolUse[Bash] case);
  - fails open on empty stdin;
  - does not walk the git-ignored trees under core/ and .claude/ (core/logs/ and
    the others in _edit_record_skip.py), records a real change made beside them,
    and keeps a real file changed twice as two rows (g-115-11716);
  - logs no row for the memo _paths.sh writes beside the scripts, which git
    ignores by its path (g-378-18700).
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
RECORD_SH = CORE_SCRIPTS / "bash-edit-record.sh"

PROJECT_TMP = SCRIPT_DIR / "_tmp_bash_edit_record_test"

# Strip the framework env namespace before spawning the record-script
# subprocess so a fresh shell sourcing _paths.sh resolves paths from the seeded
# temp repo, not from leaked parent env (rb-1324/rb-1565 non-hermetic class —
# mirrors test_uncommitted_edits_log_filter.py).
_FRAMEWORK_ENV_PREFIXES = (
    "MIND_", "WORLD_", "META_", "STORAGE_", "FILEOPS_", "RT_",
    "RUNTIME_", "AGENTS_", "MACHINE_", "OWNERSHIP_", "ENVIRONMENT_", "MIND_",
    "BODY_",  # : BODY_WM_PATH is the FIRST branch of wm_path()
)

sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(CORE_SCRIPTS))
from _bash_helpers import BASH as GIT_BASH  # noqa: E402
from _frontier_world import world_self_role  # noqa: E402


def _hermetic_env(**overrides) -> dict:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(_FRAMEWORK_ENV_PREFIXES) and k != "PROJECT_ROOT"
    }
    env.update(overrides)
    return env


def _to_bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def _setup_repo(tmp: Path, agents=("alpha", "zeta")) -> Path:
    """Temp repo whose core/scripts holds the real recorder + _paths.sh so
    _paths.sh anchors PROJECT_ROOT to `repo` via BASH_SOURCE."""
    repo = tmp / "repo"
    repo.mkdir()
    (repo / "agents").mkdir()
    for a in agents:
        d = repo / "agents" / a
        (d / "session").mkdir(parents=True)
        (d / "self.md").write_text(f"# {a}\n")
        (d / "local-paths.conf").write_text("WORLD_PATH=\nMETA_PATH=\n")
    core_scripts = repo / "core" / "scripts"
    core_scripts.mkdir(parents=True)
    (repo / ".claude").mkdir()
    for fname in ("bash-edit-record.sh", "bash-edit-record.py", "_bash_edit_record.py", "_paths.sh", "_bash_inflight.py", "_edit_record_skip.py"):
        dst = core_scripts / fname
        dst.write_bytes((CORE_SCRIPTS / fname).read_bytes())
        dst.chmod(0o755)
    # Pre-seed .python-shim so _paths.sh skips the Windows Store python3 probe.
    # The shim MUST exec the real interpreter (sys.executable), NOT `py -3`: on a
    # host where `py` is itself an `exec python3` wrapper (e.g. this Linux box's
    # /usr/local/bin/py), a `python3->py -3` shim plus a `py -3->python3` wrapper
    # form an infinite mutual recursion once the shim dir is on PATH — the record
    # script hangs and the subprocess times out (). sys.executable is an
    # absolute path, so there is no PATH re-resolution and no loop; it is also the
    # correct working interpreter on Windows (bypasses the Store stub).
    shim_dir = core_scripts / ".python-shim"
    shim_dir.mkdir()
    for name in ("python3", "python"):
        s = shim_dir / name
        s.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
        s.chmod(0o755)
    return repo


def _run(repo: Path, payload: str, **env_overrides):
    return subprocess.run(
        [GIT_BASH, _to_bash_path(repo / "core" / "scripts" / "bash-edit-record.sh")],
        input=payload,
        capture_output=True,
        text=True,
        timeout=30,
        env=_hermetic_env(**env_overrides),
    )


def _log(repo: Path, agent: str) -> Path:
    return repo / "agents" / agent / "session" / "uncommitted-edits.jsonl"


def _cursor(repo: Path, agent: str) -> Path:
    return repo / "agents" / agent / "session" / ".bash-edit-cursor"


def _seed_cursor(repo: Path, agent: str, epoch: int):
    _cursor(repo, agent).write_text(f"{epoch}\n")


def _make_file(repo: Path, rel: str, mtime: int, body: str = "# x\n") -> Path:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    os.utime(p, (mtime, mtime))
    return p


# ---------------------------------------------------------------------------


def test_records_bash_created_neutral_file():
    """A neutral file with mtime newer than the cursor is recorded."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        _make_file(repo, "core/scripts/new-tool.py", base - 5)

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        log = _log(repo, "alpha")
        assert log.exists(), "neutral Bash-created file was not logged"
        files = [json.loads(l)["file"] for l in log.read_text().splitlines() if l.strip()]
        assert "core/scripts/new-tool.py" in files, f"missing; log={files!r}"


def test_first_run_records_nothing_and_seeds_cursor():
    """No cursor => set cursor, record nothing (no over-capture of partner WIP)."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        # A recent file exists but there is no cursor yet.
        _make_file(repo, "core/scripts/pre-existing.py", base - 5)

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        log = _log(repo, "alpha")
        assert not log.exists() or log.read_text().strip() == "", \
            f"first run wrongly recorded: {log.read_text() if log.exists() else ''!r}"
        assert _cursor(repo, "alpha").exists(), "cursor was not seeded on first run"


def test_skips_file_older_than_cursor():
    """A file last touched BEFORE the cursor is not (re)recorded."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 30)
        _make_file(repo, "core/scripts/stale.py", base - 120)  # older than cursor

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        log = _log(repo, "alpha")
        assert not log.exists() or "stale.py" not in log.read_text(), \
            "file older than cursor was wrongly recorded"


def test_dedup_against_existing_log():
    """A change already logged (same file, same mtime: the Write recorder logged
    it) is not logged again, so it keeps the sid its writer's recorder gave it."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        log = _log(repo, "alpha")
        log.write_text(
            '{"file":"core/scripts/dup.py","mtime":%d,"edit_ts":"2026-06-20T00:00:00","goal_id":"g-x"}\n'
            % (base - 3)
        )
        _make_file(repo, "core/scripts/dup.py", base - 3)

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        entries = [json.loads(l)["file"] for l in log.read_text().splitlines() if l.strip()]
        assert entries.count("core/scripts/dup.py") == 1, f"duplicated; entries={entries!r}"


def _padding_row(i: int, base: int) -> str:
    """A row of another file, shaped as the Write recorder writes it."""
    return ('{"file":"core/scripts/pad-%06d.py","mtime":%d,"edit_ts":"2026-08-01T00:00:00","goal_id":"","sid":""}\n'
            % (i, base - 9_000_000 - i))


def test_the_dedup_reads_the_tail_of_a_large_log_not_all_of_it():
    """, guard-875: the dedup json.loads'ed every row of the log on every
    Bash call (0.3 s at 157,602 rows / 26.9 MB). It reads the last 1 MiB now, so its
    cost does not follow the log. A change whose row sits in that tail is still not
    logged twice; one whose row sits before it is recorded again: a duplicate row,
    never a lost one."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        row = '{"file":"core/scripts/%s.py","mtime":%d,"edit_ts":"2026-10-19T00:00:00","goal_id":"g-x"}\n'
        pad = "".join(_padding_row(i, base) for i in range((1 << 20) // len(_padding_row(0, base)) + 2000))
        assert len(pad) > (1 << 20) + 100_000, "the padding must outgrow the window it pushes a row out of"
        log = _log(repo, "alpha")
        log.write_text(row % ("far", base - 3) + pad + row % ("near", base - 3))
        _make_file(repo, "core/scripts/far.py", base - 3)
        _make_file(repo, "core/scripts/near.py", base - 3)

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        files = [json.loads(l)["file"] for l in log.read_text().splitlines() if l.strip()]
        assert files.count("core/scripts/near.py") == 1, "a row inside the window must still dedup"
        assert files.count("core/scripts/far.py") == 2, "a row before the window is not read, so its change is recorded again"


def test_an_old_row_for_a_file_does_not_hide_a_later_change():
    """ direction 2a: dedup on the file alone let a stale row (an
    August row with no sid, measured on desktop-host) suppress every later
    change to that file, so a session's own command-made edit was never recorded
    and --session-sid left it out. A different mtime is a different change."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        sd = _session_dir(repo, "alpha", SID_A)
        log = _log(repo, "alpha")
        log.write_text('{"file":"core/scripts/old.py","mtime":%d,"edit_ts":"2026-08-01T00:00:00",'
                       '"goal_id":""}\n' % (base - 5_000_000))
        _open(sd, CMD_A, base - 20)
        _make_file(repo, "core/scripts/old.py", base - 5)

        r = _run(repo, _payload(SID_A, CMD_A), MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        recs = [x for x in _records(repo, "alpha") if x["file"] == "core/scripts/old.py"]
        assert [x["mtime"] for x in recs] == [base - 5_000_000, base - 5], recs
        assert recs[-1]["sid"] == SID_A, recs


# --- Session attribution from in-flight windows () ---------------
# Each case stages the windows bash-agent-inject would have opened, runs the
# recorder as the PostToolUse of session A's command, and reads the stamp.

SID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
SID_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
CMD_A = "export MIND_SID=a; python3 retrieve-loop.py"
CMD_B = "export MIND_SID=b; python3 write-tests.py"


def _session_dir(repo: Path, agent: str, sid: str) -> Path:
    d = repo / "agents" / agent / "sessions" / sid
    d.mkdir(parents=True, exist_ok=True)
    return d


def _open(session_dir: Path, command: str, start: float, expires: float | None = None) -> Path:
    """A window as bash-agent-inject writes it, with a chosen start."""
    import _bash_inflight as bif
    d = session_dir / bif.DIRNAME
    d.mkdir(exist_ok=True)
    p = d / bif.command_key(command)
    p.write_text(json.dumps({"start": start, "expires": time.time() + 600 if expires is None else expires}))
    return p


def _payload(sid: str, command: str) -> str:
    return json.dumps({"session_id": sid, "tool_input": {"command": command}})


def _records(repo: Path, agent: str) -> list:
    log = _log(repo, agent)
    return [json.loads(l) for l in log.read_text().splitlines() if l.strip()] if log.exists() else []


def _stamp_of(repo: Path, rel: str) -> dict:
    recs = [x for x in _records(repo, "alpha") if x["file"] == rel]
    assert len(recs) == 1, f"{rel}: expected one record, got {recs}"
    return recs[0]


def test_a_change_goes_to_the_one_session_whose_command_was_running():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        own = _open(_session_dir(repo, "alpha", SID_A), CMD_A, base - 20)
        _make_file(repo, "core/scripts/mine.py", base - 5)

        r = _run(repo, _payload(SID_A, CMD_A), MIND_AGENT="alpha")
        assert r.returncode == 0, r.stderr

        rec = _stamp_of(repo, "core/scripts/mine.py")
        assert rec["sid"] == SID_A and "candidates" not in rec, rec
        assert not own.exists(), "the recorder did not close its own command's window"


def test_a_change_made_during_another_sessions_command_is_credited_to_it():
    """The measured incident (2026-09-28, e7311258): session B's command wrote a
    test file while session A had a long command running, and A's command ended
    first. The shared cursor let A record it, and the old stamp was A's. The
    change happened before A's command started, while B's was running, so it is
    B's."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        _open(_session_dir(repo, "alpha", SID_B), CMD_B, base - 50)
        _make_file(repo, "core/scripts/tests/test_theirs.py", base - 40)
        _open(_session_dir(repo, "alpha", SID_A), CMD_A, base - 30)

        r = _run(repo, _payload(SID_A, CMD_A), MIND_AGENT="alpha")
        assert r.returncode == 0, r.stderr

        rec = _stamp_of(repo, "core/scripts/tests/test_theirs.py")
        assert rec["sid"] == SID_B, f"credited to the session whose command ended first: {rec}"


def test_a_change_while_two_sessions_run_commands_is_ambiguous():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        _open(_session_dir(repo, "alpha", SID_B), CMD_B, base - 50)
        _open(_session_dir(repo, "alpha", SID_A), CMD_A, base - 30)
        _make_file(repo, "core/scripts/either.py", base - 10)

        r = _run(repo, _payload(SID_A, CMD_A), MIND_AGENT="alpha")
        assert r.returncode == 0, r.stderr

        rec = _stamp_of(repo, "core/scripts/either.py")
        assert rec["sid"] == "" and rec.get("candidates") == sorted([SID_A, SID_B]), rec


def test_a_change_while_no_command_was_running_is_unattributed():
    """Before the old stamp the whole idle gap went to whichever session's
    command ended next. A change made before this command started, with no
    other command running, is nobody's that the recorder can name."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        _make_file(repo, "core/scripts/background.py", base - 40)
        _open(_session_dir(repo, "alpha", SID_A), CMD_A, base - 20)

        r = _run(repo, _payload(SID_A, CMD_A), MIND_AGENT="alpha")
        assert r.returncode == 0, r.stderr

        rec = _stamp_of(repo, "core/scripts/background.py")
        assert rec["sid"] == "" and "candidates" not in rec, rec


def test_an_expired_window_does_not_count():
    """A command another gate refused keeps its window (no PostToolUse closes
    it) until it expires; after that it is no longer a candidate."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        _open(_session_dir(repo, "alpha", SID_B), CMD_B, base - 50, expires=base - 1)
        _open(_session_dir(repo, "alpha", SID_A), CMD_A, base - 30)
        _make_file(repo, "core/scripts/mine-too.py", base - 10)

        r = _run(repo, _payload(SID_A, CMD_A), MIND_AGENT="alpha")
        assert r.returncode == 0, r.stderr

        assert _stamp_of(repo, "core/scripts/mine-too.py")["sid"] == SID_A


# --- Several agents in one checkout () ---------------------------
# The scan of each agent finds every change in the checkout, whoever made it. Each
# case runs alpha's recorder as the PostToolUse of a command that began 20 s ago,
# and stages what the other agent, zeta, knows of the change.

SID_Z = "cccccccc-3333-4333-8333-cccccccccccc"
CMD_Z = "export MIND_SID=z; python3 zeta-build.py"


@contextlib.contextmanager
def _alpha_ran_a_command():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _age_setup_files(repo, base - 3600)
        _seed_cursor(repo, "alpha", base - 60)
        _open(_session_dir(repo, "alpha", SID_A), CMD_A, base - 20)
        yield repo, base


def _zeta_logged(repo: Path, rel: str, mtime: int, **fields):
    """A row of zeta's log: with `rec` as its Write/Edit recorder writes it, without as its scan does."""
    row = {"file": rel, "mtime": mtime, "edit_ts": "2026-12-22T00:00:00", "goal_id": "", **fields}
    with _log(repo, "zeta").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, separators=(",", ":")) + "\n")


def _the_command_returns(repo: Path):
    r = _run(repo, _payload(SID_A, CMD_A), MIND_AGENT="alpha")
    assert r.returncode == 0, r.stderr


def test_a_change_another_agents_edit_recorder_logged_gets_no_row():
    """53ddf92d0c: a commit of alpha's took two files another agent had not finished, on rows alpha's own log held.
    An edit has its author's row already. The file beside it is the positive control."""
    with _alpha_ran_a_command() as (repo, base):
        _make_file(repo, "core/scripts/theirs.py", base - 5)
        _zeta_logged(repo, "core/scripts/theirs.py", base - 5, sid=SID_Z, rec=2)
        _make_file(repo, "core/scripts/mine.py", base - 5)

        _the_command_returns(repo)

        assert _recorded_files(repo) == ["core/scripts/mine.py"], _records(repo, "alpha")
        assert _stamp_of(repo, "core/scripts/mine.py")["sid"] == SID_A


def test_a_later_change_to_a_file_another_agent_edited_is_recorded():
    """Zeta's row covers the second it names and no other."""
    with _alpha_ran_a_command() as (repo, base):
        _zeta_logged(repo, "core/scripts/shared.py", base - 12, sid=SID_Z, rec=2)
        _make_file(repo, "core/scripts/shared.py", base - 5)

        _the_command_returns(repo)

        rec = _stamp_of(repo, "core/scripts/shared.py")
        assert rec["sid"] == SID_A and "other_agents" not in rec, rec


@pytest.mark.parametrize("zeta_knows, sessions", [
    ("a command that still runs", [SID_A, SID_Z]),
    ({"sid": SID_Z}, [SID_A, SID_Z]),
    ({"sid": "", "candidates": [SID_B, SID_Z]}, [SID_A, SID_B, SID_Z]),
], ids=["it still runs", "it ended and its scan named it", "it ended and its scan named two"])
def test_a_change_that_a_command_of_another_agent_can_have_made_is_ambiguous(zeta_knows, sessions):
    with _alpha_ran_a_command() as (repo, base):
        if isinstance(zeta_knows, dict):
            _zeta_logged(repo, "core/scripts/either.py", base - 10, **zeta_knows)
        else:
            _open(_session_dir(repo, "zeta", SID_Z), CMD_Z, base - 50)
        _make_file(repo, "core/scripts/either.py", base - 10)

        _the_command_returns(repo)

        rec = _stamp_of(repo, "core/scripts/either.py")
        assert rec["sid"] == "" and rec["candidates"] == sessions and rec["other_agents"] == ["zeta"], rec


def test_what_cannot_be_another_agents_change_keeps_its_session():
    """Zeta's scan found the change but no command of zeta's ran then, and a later command of zeta's cannot have made it."""
    with _alpha_ran_a_command() as (repo, base):
        _make_file(repo, "core/scripts/mine.py", base - 10)
        _zeta_logged(repo, "core/scripts/mine.py", base - 10, sid="")
        _open(_session_dir(repo, "zeta", SID_Z), CMD_Z, base - 2)

        _the_command_returns(repo)

        rec = _stamp_of(repo, "core/scripts/mine.py")
        assert rec["sid"] == SID_A and "candidates" not in rec and "other_agents" not in rec, rec


def test_a_change_while_only_another_agent_ran_a_command_names_nobody():
    """Alpha's command began after it. The row stays, unattributed: that is what the commit filters read as no proof."""
    with _alpha_ran_a_command() as (repo, base):
        _open(_session_dir(repo, "zeta", SID_Z), CMD_Z, base - 50)
        _make_file(repo, "core/scripts/theirs.py", base - 40)

        _the_command_returns(repo)

        rec = _stamp_of(repo, "core/scripts/theirs.py")
        assert rec["sid"] == "" and "candidates" not in rec and "other_agents" not in rec, rec


def test_without_the_window_module_another_agents_edit_still_gets_no_row():
    with _alpha_ran_a_command() as (repo, base):
        (repo / "core" / "scripts" / "_bash_inflight.py").unlink()
        _make_file(repo, "core/scripts/theirs.py", base - 5)
        _zeta_logged(repo, "core/scripts/theirs.py", base - 5, sid=SID_Z, rec=2)
        _make_file(repo, "core/scripts/mine.py", base - 5)

        _the_command_returns(repo)

        assert _recorded_files(repo) == ["core/scripts/mine.py"], _records(repo, "alpha")


def test_resolves_agent_from_session_binding():
    """Production path: MIND_AGENT absent, agent resolved from session_id
    binding.yaml (PostToolUse[Bash] gets no MIND_AGENT in env)."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        sid = "sess-abc-123"
        bdir = repo / "agents" / "zeta" / "sessions" / sid
        bdir.mkdir(parents=True)
        (bdir / "binding.yaml").write_text(f"agent: zeta\nmode: autonomous\n")
        base = int(time.time())
        _seed_cursor(repo, "zeta", base - 60)
        _make_file(repo, "core/scripts/zeta-tool.py", base - 5)

        # No MIND_AGENT override -> must resolve from the binding.
        r = _run(repo, json.dumps({"session_id": sid}))
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        log = _log(repo, "zeta")
        assert log.exists() and "zeta-tool.py" in log.read_text(), \
            f"binding-resolved record missing; log={log.read_text() if log.exists() else '(absent)'!r}"


def test_fail_open_empty_stdin():
    """Empty stdin must exit 0 (fail-open, no crash)."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        r = _run(repo, "")
        assert r.returncode == 0, f"non-zero on empty stdin: {r.stderr!r}"


def test_agent_private_path_not_recorded():
    """A file under agents/<name>/ is NOT a neutral framework path — the scan
    roots are core/ + .claude/ only, so agent-private files never land here."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        _make_file(repo, "agents/alpha/scratch.py", base - 5)

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        log = _log(repo, "alpha")
        assert not log.exists() or "scratch.py" not in log.read_text(), \
            "agent-private path was wrongly recorded"


# --- Git-ignored trees are not walked () -------------------------
# Measured 2026-10-02 (alpha, cc-07, 6.8.0-142-generic): 153,872 of 158,268 rows
# under the scan roots were paths git ignores (core/logs/ 72.6%, core/.pycache/
# 23.0%), and each Bash call stat'ed 40,659 files, 36,607 of them under
# core/.pycache. One file per ignored class, so a class dropped from the skip
# list fails by name.

IGNORED_TREE_FILES = [
    "core/logs/hook-fires/full-suite-imperative-gate",
    "core/logs/bash-inject-resolved/aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa",
    "core/logs/owncloud-sweep-stats.jsonl",
    "core/.pycache/opt/ayoai-mind/core/scripts/_history_store.cpython-312.pyc",
    "core/scripts/tests/_tmp_case_test/tmpab12cd/repo/agents/zeta/self.md",
    ".claude/.history/snapshots/skills/s/SKILL.md/2026-10-02T00-00-00_alpha.yaml",
    ".claude/worktrees/wt1/core/scripts/copy.py",
]


def _recorded_files(repo: Path) -> list:
    """Files the recorder logged."""
    return sorted({r["file"] for r in _records(repo, "alpha")})


def _age_setup_files(repo: Path, mtime: int):
    """Back-date what _setup_repo copied in, so only the files a test makes count
    as changes."""
    for p in (repo / "core").rglob("*"):
        if p.is_file():
            os.utime(p, (mtime, mtime))


def test_hook_touches_of_git_ignored_trees_add_no_row_beside_a_real_change():
    """A Bash call whose only effect on the tree is a hook touching core/logs/ files
    records nothing; a real change made in the same window is recorded. The real
    file is the positive control: it shows the recorder ran and walked the same
    tree the ignored files sit in, so the empty result for them is a skip and not
    a recorder that never fired (guard-2421)."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _age_setup_files(repo, base - 3600)
        _seed_cursor(repo, "alpha", base - 60)
        for rel in IGNORED_TREE_FILES:
            _make_file(repo, rel, base - 5)
        _make_file(repo, "core/scripts/real-tool.py", base - 5)

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        assert _recorded_files(repo) == ["core/scripts/real-tool.py"], _records(repo, "alpha")


def test_a_bash_call_that_only_touches_ignored_files_leaves_the_log_alone():
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _age_setup_files(repo, base - 3600)
        _seed_cursor(repo, "alpha", base - 60)
        for rel in IGNORED_TREE_FILES:
            _make_file(repo, rel, base - 5)

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        assert _recorded_files(repo) == [], _records(repo, "alpha")


def test_the_memo_a_launcher_writes_beside_the_scripts_is_no_edit():
    """_paths.sh writes core/scripts/.platform-memo.sh when it is missing or older than
    itself, so the recorder's own start can make the one change its scan then finds. git
    ignores the file, and its row named a session as the writer of a file nobody commits.
    The real file is the positive control, and so is the memo: it has to be there, written
    inside the window, or nothing was left out."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _age_setup_files(repo, base - 3600)
        _seed_cursor(repo, "alpha", base - 60)
        _make_file(repo, "core/scripts/real-tool.py", base - 5)
        memo = repo / "core" / "scripts" / ".platform-memo.sh"
        assert not memo.exists()

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        assert memo.is_file() and memo.stat().st_mtime >= base - 60, "the launcher wrote no memo: the probe cannot fire"
        assert _recorded_files(repo) == ["core/scripts/real-tool.py"], _records(repo, "alpha")


def test_paths_git_tracks_are_still_recorded_beside_look_alike_ignored_names():
    """The skip is anchored: a directory that merely shares a name with an ignored
    tree (logs, history, _tmp_ elsewhere, pycache without the dot) is a path git
    tracks, and dropping its edits would be the over-inclusion this log exists to
    prevent."""
    look_alikes = [
        "core/config/logs/notes.md",
        "core/scripts/logs.py",
        "core/scripts/tests/tmp_case/test_x.py",
        "core/scripts/other/_tmp_case/x.py",
        ".claude/skills/history/SKILL.md",
        "core/pycache/notes.md",
    ]
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _age_setup_files(repo, base - 3600)
        _seed_cursor(repo, "alpha", base - 60)
        for rel in look_alikes:
            _make_file(repo, rel, base - 5)

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        assert _recorded_files(repo) == sorted(look_alikes), _records(repo, "alpha")


def test_a_real_file_changed_twice_by_bash_is_recorded_twice():
    """ stays: rows dedup on (file, mtime), so a second change to the
    same real file is a second row. The skip list must not turn the dedup back
    into per-file."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time())
        _seed_cursor(repo, "alpha", base - 60)
        path = _make_file(repo, "core/scripts/twice.py", base - 30)
        _make_file(repo, "core/logs/hook-fires/some-gate", base - 30)

        assert _run(repo, '{"session_id":""}', MIND_AGENT="alpha").returncode == 0
        mine = lambda: [(r["file"], r["mtime"]) for r in _records(repo, "alpha")
                        if r["file"] in ("core/scripts/twice.py", "core/logs/hook-fires/some-gate")]
        assert mine() == [("core/scripts/twice.py", base - 30)], _records(repo, "alpha")

        _seed_cursor(repo, "alpha", base - 20)
        os.utime(path, (base - 5, base - 5))
        os.utime(repo / "core/logs/hook-fires/some-gate", (base - 5, base - 5))
        assert _run(repo, '{"session_id":""}', MIND_AGENT="alpha").returncode == 0

        assert mine() == [
            ("core/scripts/twice.py", base - 30),
            ("core/scripts/twice.py", base - 5),
        ], _records(repo, "alpha")


def test_without_the_skip_module_the_walk_still_records_real_changes():
    """Fail-open: if _edit_record_skip.py is missing or broken the recorder falls
    back to the names it skipped before the list existed. Extra rows are noise;
    a dropped real edit is not."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        (repo / "core" / "scripts" / "_edit_record_skip.py").unlink()
        base = int(time.time())
        _age_setup_files(repo, base - 3600)
        _seed_cursor(repo, "alpha", base - 60)
        _make_file(repo, "core/scripts/real-tool.py", base - 5)
        _make_file(repo, "core/scripts/__pycache__/real-tool.pyc", base - 5)

        r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
        assert r.returncode == 0, f"crashed: {r.stderr!r}"

        files = _recorded_files(repo)
        assert "core/scripts/real-tool.py" in files, files
        assert "core/scripts/__pycache__/real-tool.pyc" not in files, files


# --- The skip list against .gitignore and against the tracked tree ----------

REPO_ROOT = CORE_SCRIPTS.parent.parent


def _skip_module():
    import _edit_record_skip
    return _edit_record_skip


def _gitignore_dir_rules() -> set:
    gitignore = REPO_ROOT / ".gitignore"
    if not gitignore.is_file():
        pytest.skip(f"no .gitignore at {gitignore}")
    lines = [l.strip() for l in gitignore.read_text(encoding="utf-8").splitlines()]
    return {l[:-1] for l in lines if l.endswith("/") and not l.startswith(("#", "!"))}


def test_every_gitignore_directory_rule_under_a_scan_root_is_walked_around():
    """Drift: a directory rule added to .gitignore under core/ or .claude/ whose
    files hooks rewrite brings the junk rows back. This fails until the rule is
    added to SKIP_GLOBS/SKIP_DIRS in _edit_record_skip.py."""
    skip = _skip_module()
    rules = _gitignore_dir_rules()
    under_roots = sorted(r for r in rules if r.startswith(tuple(f"{root}/" for root in skip.SCAN_ROOTS)))
    assert under_roots, "no anchored directory rule found under core/ or .claude/: the probe cannot fire"
    uncovered = []
    for rule in under_roots:
        parent, _, name = rule.rpartition("/")
        if not skip.skip_dir(parent, name.replace("*", "x")):
            uncovered.append(rule)
    assert not uncovered, (
        f".gitignore directory rule(s) {uncovered} sit under a scan root but the recorder still walks them: "
        "add them to _edit_record_skip.py"
    )


def test_nothing_is_skipped_that_gitignore_does_not_ignore():
    skip = _skip_module()
    rules = _gitignore_dir_rules()
    unbacked = [g for g in skip.SKIP_GLOBS if g not in rules]
    unbacked += [n for n in sorted(skip.SKIP_DIRS - {".git"}) if n not in rules and f"**/{n}" not in rules]
    assert not unbacked, f"skipped but not a .gitignore directory rule: {unbacked}"


def _tracked_under_the_scan_roots() -> list:
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "-z", "--", "core", ".claude"],
            capture_output=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as e:
        pytest.skip(f"git unavailable: {e}")
    if out.returncode != 0:
        pytest.skip(f"not a git checkout: rc={out.returncode}")
    tracked = [p for p in out.stdout.decode("utf-8").split("\0") if p]
    assert len(tracked) > 100, f"git ls-files returned {len(tracked)} paths: the probe cannot fire"
    return tracked


def test_no_git_tracked_file_lies_under_a_skipped_directory():
    """The safety property itself, on the real checkout: skipping a tree git
    tracks, or a file it tracks, would drop real edits from the log."""
    skip = _skip_module()
    masked = [p for p in _tracked_under_the_scan_roots() if skip.is_skipped_path(p)]
    assert masked == [], f"tracked files the recorder leaves out: {masked[:10]}"


def _gitignore_file_rules(skip) -> set:
    """.gitignore rules that name exactly one file under a scan root: no wildcard, no trailing slash."""
    gitignore = REPO_ROOT / ".gitignore"
    if not gitignore.is_file():
        pytest.skip(f"no .gitignore at {gitignore}")
    roots = tuple(f"{root}/" for root in skip.SCAN_ROOTS)
    rules = (l.strip().lstrip("/") for l in gitignore.read_text(encoding="utf-8").splitlines())
    return {r for r in rules if r.startswith(roots) and not r.endswith("/") and not set(r) & set("*?[")}


def test_every_gitignore_rule_that_names_one_file_under_a_scan_root_is_left_out_of_the_log():
    """Drift, as for the directory rules: a file rule added to .gitignore under core/ or
    .claude/ is a file some script writes there, and its rows come back until it is added to
    SKIP_FILES. A rule for a file git tracks all the same ignores nothing (guard-3287): that
    file is a commit candidate and stays logged."""
    skip = _skip_module()
    rules = _gitignore_file_rules(skip)
    assert rules, "no rule names one file under core/ or .claude/: the probe cannot fire"
    unlisted = rules - set(skip.SKIP_FILES)
    if unlisted:
        unlisted -= set(_tracked_under_the_scan_roots())
    assert not unlisted, (
        f".gitignore names {sorted(unlisted)} under a scan root, git does not track them, and the recorder still logs them: "
        "add them to SKIP_FILES in _edit_record_skip.py"
    )


def test_no_file_is_left_out_that_gitignore_does_not_name():
    skip = _skip_module()
    unbacked = sorted(set(skip.SKIP_FILES) - _gitignore_file_rules(skip))
    if unbacked and world_self_role() not in (None, "frontier"):
        pytest.skip(f"a deployment owns its .gitignore, and this one has no rule for {unbacked}")
    assert not unbacked, f"left out of the log but not a .gitignore rule: {unbacked}"


# --- the window and the walk (2026-12-17, ) ------------------------


def test_a_file_written_in_the_second_of_the_last_scan_is_recorded_once():
    """The cursor is whole seconds and every session of the agent shares it. A scan at 12.3 s leaves it at 12, and a file another
    session wrote at 12.9 s was not newer than it, so no scan ever logged that file."""
    PROJECT_TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PROJECT_TMP) as td:
        repo = _setup_repo(Path(td))
        base = int(time.time()) - 5
        _make_file(repo, "core/scripts/same-second.py", base)
        for _ in range(2):                     # the second scan meets its own row, and leaves it at one
            _seed_cursor(repo, "alpha", base)
            r = _run(repo, '{"session_id":""}', MIND_AGENT="alpha")
            assert r.returncode == 0, r.stderr
            rows = [json.loads(l) for l in _log(repo, "alpha").read_text().splitlines() if l.strip()]
            assert [(x["file"], x["mtime"]) for x in rows if "same-second" in x["file"]] == [("core/scripts/same-second.py", base)]


def _walked_before(proot, since, until, skip_dir):
    """What _changed_files took the place of: os.walk and a stat of every file."""
    out = []
    for root in ("core", ".claude"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(proot, root)):
            rel_dir = os.path.relpath(dirpath, proot).replace("\\", "/")
            dirnames[:] = [d for d in dirnames if not skip_dir(rel_dir, d)]
            for name in filenames:
                try:
                    m = int(os.path.getmtime(os.path.join(dirpath, name)))
                except OSError:
                    continue
                if since <= m <= until:
                    out.append((rel_dir + "/" + name, m))
    return out


WALK_BASE = 1_790_000_000
WALK_FILES = ("core/a.py", "core/z.py", "core/b/y.py", "core/b/deep/x.py", "core/c/1.sh", "core/c/2.sh", "core/scripts/tool.py",
              "core/logs/hook.jsonl", "core/scripts/__pycache__/tool.pyc", "core/scripts/tests/_tmp_run/left.py",
              ".claude/settings.json", ".claude/rules/r.md", ".claude/skills/s/SKILL.md", ".claude/worktrees/w/core/copy.py")
WALK_SKIPPED = ("core/logs/", "/__pycache__/", "/_tmp_run/", ".claude/worktrees/")


def _walk_tree(tmp_path):
    for i, rel in enumerate(WALK_FILES):
        _make_file(tmp_path, rel, WALK_BASE + 10 * i)
    (tmp_path / "core" / "empty").mkdir()
    return str(tmp_path)


def test_the_walk_names_what_os_walk_and_a_stat_of_every_file_named(tmp_path):
    import _bash_edit_record as engine
    skip_dir = _skip_module().skip_dir
    proot = _walk_tree(tmp_path)
    last = WALK_BASE + 10 * len(WALK_FILES)
    for since, until in ((0, last), (WALK_BASE + 20, WALK_BASE + 60), (WALK_BASE + 21, WALK_BASE + 59), (last + 1, last + 9)):
        now = list(engine._changed_files(proot, since, until, skip_dir))
        assert now == _walked_before(proot, since, until, skip_dir), (since, until)
    every = [rel for rel, _ in engine._changed_files(proot, 0, last, skip_dir)]
    assert sorted(every) == sorted(rel for rel in WALK_FILES if not any(s in rel for s in WALK_SKIPPED))


def test_the_walk_enters_no_link_and_no_junction_and_reads_a_linked_file_by_its_target(tmp_path):
    import _bash_edit_record as engine
    skip_dir = _skip_module().skip_dir
    proot = _walk_tree(tmp_path)
    made = []
    try:
        os.symlink(os.path.join(proot, "core", "c"), os.path.join(proot, "core", "link-dir"), target_is_directory=True)
        os.symlink(os.path.join(proot, "core", "b", "y.py"), os.path.join(proot, "core", "link-file.py"))
        os.symlink(os.path.join(proot, "core", "gone.py"), os.path.join(proot, "core", "link-broken.py"))
        made.append("link")
    except (OSError, NotImplementedError):
        pass                                   # a Windows account without the right to make one
    if os.name == "nt" and hasattr(os.DirEntry, "is_junction"):
        import _winapi
        _winapi.CreateJunction(os.path.join(proot, "core", "c"), os.path.join(proot, "core", "junction"))
        made.append("junction")
    if not made:
        pytest.skip("neither a symbolic link nor a junction can be made here")
    last = int(time.time()) + 60
    now = list(engine._changed_files(proot, 0, last, skip_dir))
    assert now == [row for row in _walked_before(proot, 0, last, skip_dir) if "/junction/" not in row[0]]      # os.walk goes in there
    names = dict(now)
    assert not [rel for rel in names if "link-dir" in rel or "junction" in rel or "link-broken" in rel], names
    assert "link" not in made or names["core/link-file.py"] == names["core/b/y.py"] == WALK_BASE + 20


def test_the_walk_passes_over_what_it_cannot_read(tmp_path):
    import _bash_edit_record as engine
    skip_dir = _skip_module().skip_dir
    _make_file(tmp_path, "core/a.py", WALK_BASE)
    assert list(engine._changed_files(str(tmp_path), 0, WALK_BASE, skip_dir)) == [("core/a.py", WALK_BASE)]     # no .claude/ here
    assert list(engine._changed_files(str(tmp_path / "gone"), 0, WALK_BASE, skip_dir)) == []
    if os.name == "nt" or os.geteuid() == 0:
        return                                 # no directory this account cannot read can be made here
    _make_file(tmp_path, "core/shut/b.py", WALK_BASE)
    _make_file(tmp_path, "core/t/c.py", WALK_BASE)
    (tmp_path / "core" / "shut").chmod(0)
    try:
        assert [rel for rel, _ in engine._changed_files(str(tmp_path), 0, WALK_BASE, skip_dir)] == ["core/a.py", "core/t/c.py"]
    finally:
        (tmp_path / "core" / "shut").chmod(0o755)


def test_the_time_of_a_closed_file_is_in_its_directory_entry_at_once(tmp_path):
    """The walk reads the time from the directory entry. On Windows that copy follows a write when the file is closed, not before."""
    import _bash_edit_record as engine
    skip_dir = _skip_module().skip_dir
    target = tmp_path / "core" / "a.py"
    target.parent.mkdir()
    for i in range(200):
        target.write_text("x" * i)
        stamp = int(os.stat(target).st_mtime)
        assert list(engine._changed_files(str(tmp_path), stamp, stamp, skip_dir)) == [("core/a.py", stamp)], i


def test_the_walk_asks_for_no_stat_of_its_own(tmp_path, monkeypatch):
    import _bash_edit_record as engine
    skip_dir = _skip_module().skip_dir
    proot = _walk_tree(tmp_path)

    def asked(*_args, **_kwargs):
        raise AssertionError("one stat per file was nine tenths of this walk on Windows")
    for owner, name in ((os, "stat"), (os, "lstat"), (os.path, "getmtime"), (os.path, "isdir")):
        monkeypatch.setattr(owner, name, asked)
    found = list(engine._changed_files(proot, 0, WALK_BASE + 1000, skip_dir))
    monkeypatch.undo()
    assert len(found) == len([rel for rel in WALK_FILES if not any(s in rel for s in WALK_SKIPPED)])
