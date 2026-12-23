"""insights-read.sh --newest N [--brief]: the newest unprocessed insights, newest first.

The prime and felt-sense-checkin skills used to read the whole array (stored
oldest first) and sort it by hand to take the latest 5 or 30. The script now
does the sort, so these tests pin the order, the brief line format and the
two skill call sites.
"""
import json
import os
import subprocess
from pathlib import Path

from _bash_helpers import BASH

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "insights-read.sh"


def _run(tmp_path, *args, write=True, entries=None):
    agent = tmp_path / "agent"
    agent.mkdir(exist_ok=True)
    if write:
        rows = entries if entries is not None else [
            {"timestamp": "2026-12-01T10:00:00", "content": "old one", "processed": False},
            {"timestamp": "2026-12-02T08:00:00", "content": "done", "processed": True},
            {"content": "no ts", "processed": False},
            {"timestamp": "2026-12-03T09:05:00", "content": "newest\n line   two", "processed": False},
        ]
        (agent / "insights.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    env = {**os.environ, "MIND_AGENT_DIR": str(agent), "MIND_AGENT": "t", "MIND_AGENT": "t",
           "STORAGE_BACKEND": "local"}
    return subprocess.run([BASH, SCRIPT.as_posix(), *args], capture_output=True, text=True,
                          env=env, cwd=ROOT, timeout=60)


def test_newest_orders_newest_first_undated_last_and_skips_processed(tmp_path):
    r = _run(tmp_path, "--newest", "10")
    assert r.returncode == 0, r.stderr
    got = [e["content"] for e in json.loads(r.stdout)]
    assert got == ["newest\n line   two", "old one", "no ts"]


def test_newest_slices_to_n(tmp_path):
    r = _run(tmp_path, "--newest", "1")
    assert [e["content"] for e in json.loads(r.stdout)] == ["newest\n line   two"]


def test_brief_line_format(tmp_path):
    r = _run(tmp_path, "--newest", "5", "--brief")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "2026-12-03 09:05  newest line two",
        "2026-12-01 10:00  old one",
        "(no time)  no ts",
    ]


def test_brief_truncates_at_140(tmp_path):
    long = "x" * 200
    r = _run(tmp_path, "--newest", "1", "--brief",
             entries=[{"timestamp": "2026-12-01T00:00:00", "content": long}])
    line = r.stdout.splitlines()[0]
    assert line == "2026-12-01 00:00  " + "x" * 140 + "\u2026"


def test_non_string_timestamp_counts_as_undated(tmp_path):
    r = _run(tmp_path, "--newest", "5", "--brief",
             entries=[{"timestamp": 5, "content": "odd"},
                      {"timestamp": "2026-12-01T00:00:00", "content": "real"}])
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["2026-12-01 00:00  real", "(no time)  odd"]


def test_bad_n_exits_2(tmp_path):
    r = _run(tmp_path, "--newest", "x")
    assert r.returncode == 2
    assert "usage" in r.stderr


def test_missing_file_brief_prints_nothing_json_prints_empty_array(tmp_path):
    assert _run(tmp_path, "--newest", "5", "--brief", write=False).stdout == ""
    assert _run(tmp_path, "--newest", "5", write=False).stdout.strip() == "[]"


def test_bare_read_and_count_unchanged(tmp_path):
    assert _run(tmp_path, "--count").stdout.strip() == "3"
    assert len(json.loads(_run(tmp_path).stdout)) == 3


def test_skills_call_newest():
    prime = (ROOT / ".claude/skills/prime/SKILL.md").read_text(encoding="utf-8")
    felt = (ROOT / ".claude/skills/felt-sense-checkin/SKILL.md").read_text(encoding="utf-8")
    assert "insights-read.sh --newest 5 --brief" in prime
    assert "insights-read.sh --newest 30" in felt
    assert "sort by timestamp desc yourself" not in felt
