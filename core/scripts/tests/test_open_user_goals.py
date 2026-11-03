"""test_open_user_goals.py - .

The user-goal recap used to Read the BOUNDED compact summary (8 of 32 open user
goals visible on 2026-11-02). Pins the script that replaces that read (open
filter, order, refusal, the query contract it sends) and the three recap sites
that must call it: a site reverted to the summary read fails here.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from _bash_helpers import BASH  # noqa: E402  (resolved bash, never the bare name: guard-580)

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "open-user-goals.py"
WRAPPER = ROOT / "core" / "scripts" / "open-user-goals.sh"

# site -> (file, anchor opening its recap block, anchor opening the NEXT block)
SITES = {
    "aspirations-consolidate": (
        ROOT / ".claude" / "skills" / "aspirations-consolidate" / "SKILL.md",
        "8.7. User Goal Recap", "8.87. Team State Session Summary"),
    "consolidation-housekeeping": (
        ROOT / "core" / "config" / "consolidation-housekeeping.md",
        "## Step 8.7: User Goal Recap", "## Step 8.9: Release Held Claims"),
    "respond": (
        ROOT / ".claude" / "skills" / "respond" / "SKILL.md",
        "### User Goal Reminders", "## Step 4c"),
}

# The three blocks as they read BEFORE  (the positive controls).
OLD_BLOCKS = {
    "aspirations-consolidate": (
        '8.7. User Goal Recap (skip in stop_mode):\n   IF stop_mode != true:\n'
        '     Bash: load-aspirations-compact.sh → IF path returned: Read it\n'
        '     (compact aspirations now in context for user goal recap)\n'
        '     Filter goals where participants contains "user" and status != "completed"\n'),
    "consolidation-housekeeping": (
        '## Step 8.7: User Goal Recap (skip in stop_mode)\n\n```\nIF stop_mode != true:\n'
        '    Bash: load-aspirations-compact.sh → IF path returned: Read it\n'
        '    Filter goals where participants contains "user" and status != "completed"\n'
        '    IF any: output visible recap with goal IDs and titles\n'),
    "respond": (
        '### User Goal Reminders\n\n'
        '- Run `load-aspirations-compact.sh` → IF path returned: Read it (IDs, titles, statuses,\n'
        '  priorities, participants)\n'
        '  Filter for goals with `participants` containing `user`, except a question\'s `carrier_goal`\n'),
}

# The outcome's own grep: the summary read, then a participants filter on user.
SUMMARY_READ_THEN_FILTER = re.compile(
    r"aspirations-compact[^\n]*\n(?:[^\n]*\n){0,3}?[^\n]*participants[^\n]*user")


def _load():
    spec = importlib.util.spec_from_file_location("open_user_goals", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def recap_block(text: str, start: str, end: str) -> str:
    """The text between two anchors. Each anchor must occur exactly once: a second
    block sharing one would silently redirect the pin (rb-5118)."""
    assert text.count(start) == 1, f"anchor not unique: {start!r}"
    assert text.count(end) == 1, f"anchor not unique: {end!r}"
    first = text.index(start)
    return text[first:text.index(end, first)]


def site_problems(block: str) -> list:
    problems = []
    if "open-user-goals.sh" not in block:
        problems.append("does not call open-user-goals.sh")
    if "aspirations-compact" in block:
        problems.append("reads the bounded compact summary")
    return problems


def _g(gid, status="pending", participants=("agent", "user"), priority="MEDIUM", **extra):
    return {"goal_id": gid, "id": gid, "status": status, "priority": priority,
            "participants": list(participants) if participants is not None else None,
            "title": f"title {gid}", **extra}


# --- the recap sites -------------------------------------------------------

@pytest.mark.parametrize("site", sorted(SITES))
def test_each_site_calls_the_live_store_script(site):
    path, start, end = SITES[site]
    block = recap_block(path.read_text(encoding="utf-8"), start, end)
    assert site_problems(block) == [], f"{site} recap: {site_problems(block)}"


@pytest.mark.parametrize("site", sorted(SITES))
def test_a_site_reverted_to_the_summary_read_fails_the_pin(site):
    problems = site_problems(OLD_BLOCKS[site])
    assert "does not call open-user-goals.sh" in problems
    assert "reads the bounded compact summary" in problems
    assert SUMMARY_READ_THEN_FILTER.search(OLD_BLOCKS[site]), "the outcome's grep must hit the old block"


def test_no_site_file_reads_the_summary_and_then_filters_on_user():
    for site, (path, _s, _e) in SITES.items():
        hit = SUMMARY_READ_THEN_FILTER.search(path.read_text(encoding="utf-8"))
        assert hit is None, f"{site}: {hit.group(0)!r}"


def test_a_duplicated_anchor_is_refused_not_silently_redirected():
    text = "## A\nbody\n## B\n## A\nother\n## B\n"
    with pytest.raises(AssertionError, match="not unique"):
        recap_block(text, "## A", "## B")


# --- the script ------------------------------------------------------------

def test_only_open_goals_with_user_in_participants_are_kept():
    m = _load()
    rows = [_g("g-1-01"), _g("g-1-02", status="in-progress"), _g("g-1-03", status="blocked"),
            _g("g-1-04", status="candidate"),
            _g("g-1-05", status="completed"), _g("g-1-06", status="skipped"),
            _g("g-1-07", status="superseded"), _g("g-1-08", participants=("agent",)),
            _g("g-1-09", participants=None), _g("g-1-10", participants=("user",))]
    out = m.build_recap(rows)
    assert [g["goal_id"] for g in out["goals"]] == ["g-1-01", "g-1-02", "g-1-03", "g-1-04", "g-1-10"]
    assert out["count"] == 5 and out["returned"] == 10


def test_a_string_participants_value_is_not_a_membership_hit():
    m = _load()
    assert m.build_recap([{**_g("g-1-01"), "participants": "user-and-agent"}])["count"] == 0


def test_order_is_high_to_low_then_by_id():
    m = _load()
    rows = [_g("g-1-09", priority="LOW"), _g("g-1-05", priority="HIGH"),
            _g("g-1-02", priority="MEDIUM"), _g("g-1-01", priority="MEDIUM"),
            _g("g-1-03", priority=None)]
    assert [g["goal_id"] for g in m.build_recap(rows)["goals"]] == [
        "g-1-05", "g-1-01", "g-1-02", "g-1-09", "g-1-03"]


def test_description_head_is_the_first_nonempty_line_and_bounded():
    m = _load()
    long_line = "x" * 400
    rows = [_g("g-1-01", description="\n  \n  first   line here \nsecond"),
            _g("g-1-02", description=long_line), _g("g-1-03", description=None)]
    heads = {g["goal_id"]: g["description_head"] for g in m.build_recap(rows)["goals"]}
    assert heads["g-1-01"] == "first line here"
    assert len(heads["g-1-02"]) == 160 and heads["g-1-02"].endswith("...")
    assert heads["g-1-03"] == ""


def test_count_equals_an_independent_filter_over_a_mixed_population():
    m = _load()
    statuses = ["pending", "in-progress", "blocked", "candidate", "completed", "skipped", "expired"]
    shapes = [("agent",), ("agent", "user"), ("user",), None, ()]
    rows = [_g(f"g-2-{i:02d}", status=statuses[i % 7], participants=shapes[i % 5]) for i in range(70)]
    independent = sorted(r["goal_id"] for r in rows
                         if r["status"] in ("pending", "in-progress", "blocked", "candidate")
                         and "user" in (r["participants"] or []))
    out = m.build_recap(rows)
    assert independent, "the fixture must contain hits"
    assert out["count"] == len(independent)
    assert sorted(g["goal_id"] for g in out["goals"]) == independent


# --- the query it sends, and how it fails -----------------------------------

def _run_with(monkeypatch, m, *, rc=0, out="[]", err=""):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=rc, stdout=out, stderr=err)
    monkeypatch.setattr(m.subprocess, "run", fake_run)
    return seen


def test_the_query_carries_the_open_statuses_the_user_filter_and_full(monkeypatch):
    m = _load()
    seen = _run_with(monkeypatch, m, out="[]")
    rows, nbytes = m._load_rows(30)
    argv = seen["argv"]
    assert argv[-6:] == ["--goal-status", "pending,in-progress,blocked,candidate",
                         "--goal-field", "participants", "user", "--full"]
    assert argv[-7].endswith("aspirations-query.sh")
    assert rows == [] and nbytes == 2


@pytest.mark.parametrize("kw", [
    {"rc": 1, "out": "[]", "err": "daemon down"},
    {"rc": 0, "out": "   "},
    {"rc": 0, "out": "not json"},
    {"rc": 0, "out": '{"error": "invalid_goal_status"}'},
])
def test_an_unreadable_store_is_refused_never_rendered_as_zero(monkeypatch, kw):
    m = _load()
    _run_with(monkeypatch, m, **kw)
    with pytest.raises(SystemExit) as exc:
        m._load_rows(30)
    assert "REFUSING" in str(exc.value)


def test_main_prints_count_returned_and_bytes_beside_each_other(monkeypatch, capsys):
    m = _load()
    monkeypatch.setattr(m, "_load_rows", lambda timeout: ([_g("g-3-01", description="why")], 4321))
    monkeypatch.setattr(sys, "argv", ["open-user-goals.py"])
    assert m.main() == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == ("[open-user-goals] count=1 returned=1 bytes=4321 "
                        "statuses=pending,in-progress,blocked,candidate")
    assert lines[1] == "- g-3-01 [MEDIUM pending] title g-3-01"
    assert lines[2] == "    why"


# --- the entry point the sites call ------------------------------------------

def test_the_wrapper_is_executable_and_reaches_the_script():
    assert os.access(WRAPPER, os.X_OK)
    assert "open-user-goals.py" in WRAPPER.read_text(encoding="utf-8")
    proc = subprocess.run([BASH, WRAPPER.as_posix(), "--help"], capture_output=True, text=True,
                          timeout=60, env={**os.environ, "STORAGE_BACKEND": "local"})
    assert proc.returncode == 0, proc.stderr[-400:]
    assert "--json" in proc.stdout
