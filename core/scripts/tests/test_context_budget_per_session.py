"""test_context_budget_per_session.py: each session reads its own context budget.

One agent can run several sessions on one box (a worker Body beside an assistant seat, two
Bodies of one mind). Every session's status line wrote the same agent-wide file,
<agent>/session/context-budget.json, so the banner, the one sanctioned authority for a
context-pressure claim, printed the reading of whichever session had rendered last. Measured
2026-12-19 on a box with two live sessions of one agent: with no model call from the reading
session, the file went from 312,000 tokens in use (52%, zone normal) to 236,900 (39%, zone
fresh) inside 6 s, and ten minutes earlier the banner had told that session it had 78,000
tokens to compaction when the reading was the other session's.

Pinned here, against a temporary agent dir (MIND_AGENT_DIR), never live agent state:
  - the writer stamps session_id into the reading and keeps a copy in the session's own dir,
    sessions/<SID>/context-budget.json, when that dir exists (it never creates one);
  - with two sessions writing, the banner run with MIND_SID prints that session's reading,
    whichever wrote last (the test that fails on the code before this change);
  - a session whose status line has written nothing refuses another session's reading;
  - with no MIND_SID, or with a reading that names no session, the banner prints as before.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_context_budget_per_session.py -q
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BANNER = PROJECT_ROOT / "core" / "scripts" / "context-budget-banner.sh"
WRITER = PROJECT_ROOT / "core" / "scripts" / "context-budget-status.sh"

# The audited prefix (context-citation-audit.sh banner_re, abbreviated-obligation-audit.py).
AUDITED = re.compile(r"^CTX: raw \d+% \| of-autocompact \d+% \| zone (fresh|normal|tight) \|")

SID_A = "11111111-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SID_B = "22222222-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

# A 200000-token window compacting at 90%: the limit is 180000 tokens. A session at 10% holds
# 20000 tokens (160,000 to compaction, zone fresh); one at 50% holds 100000 (80,000, normal).
A_PCT, A_TO_COMPACT = 10, "to-compact 160,000 tokens"
B_PCT, B_TO_COMPACT = 50, "to-compact 80,000 tokens"


def _agent(tmp_path: Path, *sids: str) -> Path:
    agent = tmp_path / "agents" / "testagent"
    (agent / "session").mkdir(parents=True)
    for sid in sids:
        (agent / "sessions" / sid).mkdir(parents=True)
    return agent


def _env(agent: Path, sid: str | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("MIND_SID", None)
    env["MIND_AGENT"] = "testagent"
    env["MIND_AGENT_DIR"] = str(agent)
    env["STORAGE_BACKEND"] = "local"
    env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = "200000"
    env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"] = "90"
    if sid is not None:
        env["MIND_SID"] = sid
    return env


def _write(agent: Path, sid: str | None, used_pct: int, writer: str | None = None, **extra_env: str) -> None:
    """One status-line delivery for session sid (None: a payload that names no session)."""
    doc = {"context_window": {"used_percentage": used_pct, "remaining_percentage": 100 - used_pct,
                              "context_window_size": 200000,
                              "current_usage": {"input_tokens": used_pct * 2000}}}
    if sid is not None:
        doc["session_id"] = sid
    out = subprocess.run([BASH, writer or WRITER.as_posix()], input=json.dumps(doc), capture_output=True,
                         text=True, timeout=60, env=dict(_env(agent), **extra_env), cwd=str(PROJECT_ROOT))
    assert out.returncode == 0 and out.stdout.startswith("CTX: "), (out.stdout, out.stderr[-800:])


def _banner(agent: Path, sid: str | None) -> str:
    out = subprocess.run([BASH, BANNER.as_posix()], capture_output=True, text=True, timeout=60,
                         env=_env(agent, sid), cwd=str(PROJECT_ROOT))
    assert out.returncode == 0, out.stderr[-800:]
    return out.stdout.strip()


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_writer_stamps_the_session_and_keeps_a_copy_in_the_sessions_own_dir(tmp_path):
    agent = _agent(tmp_path, SID_A)
    _write(agent, SID_A, A_PCT)
    wide = _read(agent / "session" / "context-budget.json")
    own = _read(agent / "sessions" / SID_A / "context-budget.json")
    assert wide["session_id"] == SID_A and own == wide, (wide, own)
    assert own["headroom_tokens"] == 160000 and own["zone"] == "fresh", own


def test_the_writer_never_creates_a_session_dir(tmp_path):
    agent = _agent(tmp_path)
    _write(agent, SID_A, A_PCT)
    assert (agent / "session" / "context-budget.json").is_file()
    assert not (agent / "sessions").exists()


def test_each_session_reads_its_own_reading_whichever_wrote_last(tmp_path):
    agent = _agent(tmp_path, SID_A, SID_B)
    _write(agent, SID_A, A_PCT)
    _write(agent, SID_B, B_PCT)  # the agent-wide file now holds B's reading
    a, b = _banner(agent, SID_A), _banner(agent, SID_B)
    assert AUDITED.match(a) and A_TO_COMPACT in a and "zone fresh" in a, a
    assert AUDITED.match(b) and B_TO_COMPACT in b and "zone normal" in b, b


def test_a_session_with_no_reading_of_its_own_refuses_another_sessions(tmp_path):
    agent = _agent(tmp_path, SID_A, SID_B)
    _write(agent, SID_B, B_PCT)  # only B's status line has written
    line = _banner(agent, SID_A)
    assert line.startswith("CTX: unavailable ("), line
    assert "another session's reading (22222222)" in line, line
    assert "No context-pressure claim can rest on it." in line, line
    assert "zone" not in line and "to-compact" not in line, line
    assert not AUDITED.match(line), line


def test_with_no_session_id_the_agent_wide_reading_prints_as_before(tmp_path):
    agent = _agent(tmp_path, SID_A, SID_B)
    _write(agent, SID_A, A_PCT)
    _write(agent, SID_B, B_PCT)
    line = _banner(agent, None)
    assert AUDITED.match(line) and B_TO_COMPACT in line, line


def test_a_reading_that_names_no_session_still_prints(tmp_path):
    # A file from a writer older than this change, or from a payload with no session_id.
    agent = _agent(tmp_path, SID_A)
    _write(agent, None, B_PCT)
    assert "session_id" not in _read(agent / "session" / "context-budget.json")
    line = _banner(agent, SID_A)
    assert AUDITED.match(line) and B_TO_COMPACT in line, line


def test_a_session_id_that_is_no_path_segment_reads_the_agent_wide_file(tmp_path):
    agent = _agent(tmp_path, SID_B)
    _write(agent, SID_B, B_PCT)
    line = _banner(agent, "../" + SID_B)
    assert AUDITED.match(line) and B_TO_COMPACT in line, line


@pytest.mark.skipif(not Path("C:/Windows/py.exe").is_file(), reason="the direct hand-over is Windows-only")
def test_on_windows_the_writer_hands_over_without_the_shell_setup(tmp_path):
    # : each extra shell program is one more chance for a cancelled status line to orphan a helper.
    out = subprocess.run([BASH, "-x", WRITER.as_posix()], stdin=subprocess.DEVNULL, capture_output=True,
                         text=True, timeout=60, env=_env(_agent(tmp_path)), cwd=str(PROJECT_ROOT))
    assert "exec /c/Windows/py -3" in out.stderr and "_paths.sh" not in out.stderr, out.stderr[-800:]


def test_without_the_windows_launcher_the_writer_still_runs_through_the_shell_setup(tmp_path):
    # The branch every non-Windows box takes, run on any box by taking the launcher path away.
    agent = _agent(tmp_path, SID_A)
    body = tmp_path / "writer.sh"
    body.write_text(WRITER.read_text(encoding="utf-8").replace("/c/Windows/py", "/nonexistent/py"),
                    encoding="utf-8", newline="\n")
    doc = {"session_id": SID_A, "context_window": {"used_percentage": A_PCT, "context_window_size": 200000,
                                                    "current_usage": {"input_tokens": A_PCT * 2000}}}
    # Sourced from the real path, so $0 is the writer's and it finds _paths.sh beside itself.
    out = subprocess.run([BASH, "-c", '. "$1"', WRITER.as_posix(), body.as_posix()], input=json.dumps(doc),
                         capture_output=True, text=True, timeout=60, env=_env(agent), cwd=str(PROJECT_ROOT))
    assert out.returncode == 0 and out.stdout.startswith("CTX: "), (out.stdout, out.stderr[-800:])
    assert _read(agent / "sessions" / SID_A / "context-budget.json")["headroom_tokens"] == 160000


@pytest.mark.parametrize("spelling", [str(WRITER), re.sub(r"^([A-Za-z]):", lambda m: "/" + m[1].lower(), WRITER.as_posix())],
                         ids=["native", "msys"])
def test_any_spelling_of_the_writers_path_finds_the_reader_beside_it(tmp_path, spelling):
    # : the Windows branch derives the .py path from $0 itself, so every spelling must work.
    agent = _agent(tmp_path, SID_A)
    _write(agent, SID_A, A_PCT, writer=spelling, MSYS_NO_PATHCONV="1")
    assert _read(agent / "sessions" / SID_A / "context-budget.json")["headroom_tokens"] == 160000
