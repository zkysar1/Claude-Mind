""": execution-diary read, summary and trim survive a torn UTF-8 line.

One line cut mid-codepoint (the bytes E2 80, then a newline) at the head of the diary made
read_entries() raise UnicodeDecodeError, so `read`, `summary` and `trim` all exited 1. The
8-hour trim in iteration-close.sh is fail-open (`|| true`), so it never applied and the file
kept growing. The reader now decodes with errors="replace": the torn bytes become U+FFFD, the
line fails json.loads and is skipped like any other unparseable line (guard-2441).

Every test drives the script as a subprocess against a diary under tmp_path, and the fixture
writer refuses any path that is not under tmp_path. The live-diary clobber that created this
defect was a test writing its fixture through a patched in-process path
(test_postcompact_restore_terminal_anchor.py, reproduced in g-115-12519 and owned by
g-115-11843), so this file never patches a module global.

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_execution_diary_torn_line.py -q
"""
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
DIARY_SCRIPT = SCRIPT_DIR / "execution-diary.py"

# Two bytes of a three-byte codepoint, then the newline that ends the line: 39 bytes with the
# prefix below, the exact shape measured at line 2 of the damaged diaries.
TORN_LINE = b'{"entry_type":"note","content":"cut \xe2\x80'


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _row(entry_type, content, ts, goal="g-fixture-01"):
    return json.dumps({"entry_type": entry_type, "content": content,
                       "timestamp": ts, "goal_id": goal}).encode("utf-8")


def _write_fixture(tmp_path, lines):
    """Write the diary fixture under tmp_path, and nowhere else."""
    agent_dir = tmp_path / "agent"
    session = agent_dir / "session"
    session.mkdir(parents=True, exist_ok=True)
    diary = session / "execution-diary.jsonl"
    resolved = diary.resolve()
    assert tmp_path.resolve() in resolved.parents, f"fixture path escaped tmp_path: {resolved}"
    diary.write_bytes(b"\n".join(lines) + b"\n")
    return agent_dir, diary


def _run(agent_dir, *args, stdin=None):
    env = dict(os.environ)
    env.update({
        "MIND_AGENT": "diary-torn-test",
        "MIND_AGENT_DIR": str(agent_dir),
        "MIND_WORLD": str(agent_dir.parent / "world"),
        "MIND_META": str(agent_dir.parent / "meta"),
        "STORAGE_BACKEND": "local",
    })
    env.pop("MIND_SID", None)
    return subprocess.run([sys.executable, str(DIARY_SCRIPT), *args], env=env,
                          capture_output=True, text=True, timeout=120, input=stdin)


def _damaged_head(recent_ts):
    """The measured shape: a fixture row, the torn note, its phase_end, then a real row."""
    return [
        _row("phase_start", "phase_start phase-5-verify", "2026-10-03T05:00:00"),
        TORN_LINE,
        _row("phase_end", "phase_end phase-5-verify", "2026-10-03T05:00:00"),
        _row("decision", "recent entry that must survive", recent_ts, goal="g-fixture-02"),
    ]


def test_positive_control_fixture_is_undecodable_under_strict_utf8(tmp_path):
    # The pre-fix reader opened the file with encoding="utf-8" and no errors= argument. If
    # this fixture decoded cleanly, the tests below would pass for the wrong reason.
    _, diary = _write_fixture(tmp_path, _damaged_head(_now()))
    with pytest.raises(UnicodeDecodeError):
        diary.read_bytes().decode("utf-8")


def test_read_json_skips_only_the_torn_line(tmp_path):
    agent_dir, _ = _write_fixture(tmp_path, _damaged_head(_now()))
    res = _run(agent_dir, "read", "--json")
    assert res.returncode == 0, res.stderr[-400:]
    assert "Traceback" not in res.stderr
    entries = json.loads(res.stdout)
    assert [e["goal_id"] for e in entries] == ["g-fixture-01", "g-fixture-01", "g-fixture-02"]


def test_read_text_form_survives_the_torn_line(tmp_path):
    agent_dir, _ = _write_fixture(tmp_path, _damaged_head(_now()))
    res = _run(agent_dir, "read", "--limit", "10")
    assert res.returncode == 0, res.stderr[-400:]
    assert "recent entry that must survive" in res.stdout


def test_summary_counts_the_parseable_entries(tmp_path):
    agent_dir, _ = _write_fixture(tmp_path, _damaged_head(_now()))
    res = _run(agent_dir, "summary")
    assert res.returncode == 0, res.stderr[-400:]
    assert res.stdout.splitlines()[0] == "Diary: 3 total, 3 recent"


def test_trim_drops_the_torn_line_with_the_old_rows_and_leaves_valid_utf8(tmp_path):
    agent_dir, diary = _write_fixture(tmp_path, _damaged_head(_now()))
    res = _run(agent_dir, "trim", "--hours", "8")
    assert res.returncode == 0, res.stderr[-400:]
    assert "trimmed 2 entries older than 8h, 1 remaining" in res.stdout
    after = diary.read_bytes().decode("utf-8")  # strict: raises if any torn byte survived
    assert [json.loads(ln)["goal_id"] for ln in after.splitlines()] == ["g-fixture-02"]


def test_trim_with_nothing_old_exits_zero_and_leaves_the_torn_line(tmp_path):
    # trim only rewrites when it removes an aged entry, so it is not a repair verb for a small
    # fresh diary. Pinned so nobody assumes otherwise: readers are what must tolerate the line.
    agent_dir, diary = _write_fixture(tmp_path, [TORN_LINE, _row("decision", "fresh", _now())])
    before = diary.read_bytes()
    res = _run(agent_dir, "trim", "--hours", "8")
    assert res.returncode == 0, res.stderr[-400:]
    assert "no entries older than 8h" in res.stdout
    assert diary.read_bytes() == before


def test_a_damaged_byte_inside_a_valid_row_keeps_the_row(tmp_path):
    # errors="replace" keeps a row whose JSON is intact apart from one bad byte inside a
    # string (it parses with U+FFFD in the text) instead of dropping it.
    damaged = (b'{"entry_type": "note", "content": "a\xe2\x80b", "timestamp": "'
               + _now().encode() + b'", "goal_id": "g-fixture-03"}')
    agent_dir, _ = _write_fixture(tmp_path, [damaged])
    res = _run(agent_dir, "read", "--json")
    assert res.returncode == 0, res.stderr[-400:]
    entries = json.loads(res.stdout)
    assert len(entries) == 1 and entries[0]["goal_id"] == "g-fixture-03"
    assert "�" in entries[0]["content"]


def test_append_still_works_on_a_damaged_diary(tmp_path):
    agent_dir, _ = _write_fixture(tmp_path, _damaged_head(_now()))
    entry = {"entry_type": "observation", "content": "appended after damage",
             "goal_id": "g-fixture-04"}
    res = _run(agent_dir, "append", stdin=json.dumps(entry))
    assert res.returncode == 0, res.stderr[-400:]
    read = _run(agent_dir, "read", "--json")
    assert read.returncode == 0, read.stderr[-400:]
    assert json.loads(read.stdout)[-1]["goal_id"] == "g-fixture-04"
