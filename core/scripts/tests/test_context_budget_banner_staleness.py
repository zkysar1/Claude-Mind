"""test_context_budget_banner_staleness.py: an old budget reading is not about now.

context-budget-banner.sh is the one sanctioned authority for a context-pressure claim (the
abbreviation policy, the stop hook's falsifier line, the release wrapper's sensor line). It
printed whatever context-budget.json held, however old. Measured 2026-11-27: one box's file
was 98 days old and read "zone fresh" on every call, a live session's was 1.7 h behind, and
on vessel hosts nothing writes the file at all. A worker that got no zone then ran the
status-line WRITER by hand (22 runs with --help, --zone, --raw in two hours); with no payload
on stdin it exits 0 and prints nothing.

Pinned here, against a temporary agent dir (MIND_AGENT_DIR), never live agent state:
  - a file older than the bound prints "CTX: unavailable", and never its numbers;
  - a file one minute inside the bound still prints the audited banner (the boundary control);
  - no file says that no status line writes one;
  - a printed reading says its age; past 120 s (inside the bound) it is also marked STALE,
    because it may predate the last compaction (g-115-1538, g-115-14350);
  - the writer run with no payload says what it is and names the banner, on stderr;
  - the writer given a real payload prints its status line and no note.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_context_budget_banner_staleness.py -q
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from _bash_helpers import BASH

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BANNER = PROJECT_ROOT / "core" / "scripts" / "context-budget-banner.sh"
WRITER = PROJECT_ROOT / "core" / "scripts" / "context-budget-status.sh"
STALE_AFTER_S = 1800  # the banner's bound
STALE_MARK_S = 120  # past this age a printed reading is marked STALE

# The audited prefix (context-citation-audit.sh banner_re, abbreviated-obligation-audit.py).
AUDITED = re.compile(r"^CTX: raw \d+% \| of-autocompact \d+% \| zone (fresh|normal|tight) \|")

BUDGET = {
    "autocompact_pct": 80,
    "autocompact_token_limit": 480000,
    "effective_window": 600000,
    "env_seen": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "600000", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "80"},
    "headroom_tokens": 479998,
    "input_tokens": 2,
    "pct_to_autocompact": 0.0,
    "remaining_pct": 74,
    "updated_at": "2026-08-21T11:32:55",
    "used_pct": 26,
    "window_size": 600000,
    "zone": "fresh",
}


def _agent(tmp_path: Path) -> Path:
    agent = tmp_path / "agents" / "testagent"
    (agent / "session").mkdir(parents=True)
    return agent


def _env(agent: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("MIND_SID", None)
    env["MIND_AGENT"] = "testagent"
    env["MIND_AGENT_DIR"] = str(agent)
    env["STORAGE_BACKEND"] = "local"
    return env


def _budget_file(agent: Path, age_s: float) -> Path:
    f = agent / "session" / "context-budget.json"
    f.write_text(json.dumps(BUDGET), encoding="utf-8")
    t = time.time() - age_s
    os.utime(f, (t, t))
    return f


def _banner(agent: Path) -> str:
    out = subprocess.run([BASH, BANNER.as_posix()], capture_output=True, text=True, timeout=60,
                         env=_env(agent), cwd=str(PROJECT_ROOT))
    assert out.returncode == 0, out.stderr[-800:]
    return out.stdout.strip()


def test_a_stale_reading_is_unavailable_and_never_its_numbers(tmp_path):
    agent = _agent(tmp_path)
    _budget_file(agent, age_s=2 * 3600)
    line = _banner(agent)
    assert line.startswith("CTX: unavailable (budget file last written 2026-08-21T11:32:55, 2.0 h old"), line
    assert "No context-pressure claim can rest on it." in line, line
    assert "zone" not in line and "to-compact" not in line, line
    assert not AUDITED.match(line), line


def test_a_reading_inside_the_bound_still_prints_the_audited_banner(tmp_path):
    agent = _agent(tmp_path)
    _budget_file(agent, age_s=STALE_AFTER_S - 60)
    line = _banner(agent)
    assert AUDITED.match(line), line
    assert "to-compact 479,998 tokens" in line and "updated 2026-08-21T11:32:55" in line, line


AGE_AFTER_UPDATED = re.compile(r"\| updated 2026-08-21T11:32:55 \((\d+) s ago(, STALE)?\)")


def _age_and_mark(tmp_path: Path, age_s: float) -> tuple[int, str | None]:
    agent = _agent(tmp_path)
    _budget_file(agent, age_s=age_s)
    line = _banner(agent)
    assert AUDITED.match(line), line
    found = AGE_AFTER_UPDATED.search(line)
    assert found, line
    return int(found.group(1)), found.group(2)


def test_a_reading_past_the_mark_says_its_age_and_STALE(tmp_path):
    age, mark = _age_and_mark(tmp_path, STALE_MARK_S + 30)
    assert STALE_MARK_S + 30 <= age < STALE_MARK_S + 90 and mark == ", STALE", (age, mark)


def test_a_reading_inside_the_mark_says_its_age_and_no_STALE(tmp_path):
    age, mark = _age_and_mark(tmp_path, STALE_MARK_S - 30)
    assert STALE_MARK_S - 30 <= age < STALE_MARK_S and mark is None, (age, mark)


def test_no_budget_file_says_no_status_line_writes_one(tmp_path):
    agent = _agent(tmp_path)
    line = _banner(agent)
    assert line.startswith("CTX: unavailable (no budget file: no status line writes one"), line
    assert "No context-pressure claim can rest on it." in line, line


def _writer(agent: Path, stdin_text: str | None):
    kwargs = {"input": stdin_text} if stdin_text is not None else {"stdin": subprocess.DEVNULL}
    return subprocess.run([BASH, WRITER.as_posix()], capture_output=True, text=True, timeout=60,
                          env=_env(agent), cwd=str(PROJECT_ROOT), **kwargs)


def test_the_writer_run_by_hand_says_what_it_is_and_names_the_banner(tmp_path):
    agent = _agent(tmp_path)
    out = _writer(agent, None)  # the vessel's Bash tool: stdin is /dev/null
    assert out.returncode == 0, out.stderr[-800:]
    assert out.stdout == "", out.stdout
    assert "no status-line JSON on stdin" in out.stderr, out.stderr[-800:]
    assert "bash core/scripts/context-budget-banner.sh" in out.stderr, out.stderr[-800:]
    assert not (agent / "session" / "context-budget.json").exists()


def test_the_writer_given_a_payload_prints_its_line_and_no_note(tmp_path):
    agent = _agent(tmp_path)
    payload = {"context_window": {"used_percentage": 10, "remaining_percentage": 90,
                                  "context_window_size": 200000,
                                  "current_usage": {"input_tokens": 20000}}}
    out = _writer(agent, json.dumps(payload))
    assert out.returncode == 0, out.stderr[-800:]
    assert out.stdout.startswith("CTX: "), out.stdout
    assert "no status-line JSON on stdin" not in out.stderr, out.stderr[-800:]
    # The write went to the temporary agent dir: the isolation this file depends on.
    assert (agent / "session" / "context-budget.json").is_file()


def test_the_writer_given_a_payload_without_a_context_window_stays_quiet(tmp_path):
    # The vessel's own status-line payload carries no context_window: no reading, and no note.
    agent = _agent(tmp_path)
    out = _writer(agent, json.dumps({"session_id": "s", "model": {"id": "m"}}))
    assert out.returncode == 0, out.stderr[-800:]
    assert out.stdout == "" and "no status-line JSON on stdin" not in out.stderr, out.stderr[-800:]
