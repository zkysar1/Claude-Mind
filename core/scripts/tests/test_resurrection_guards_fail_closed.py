"""The resurrection guards fail CLOSED (, F-B and F-D).

F-B: the scan's store read returned [] on any failure and the scan SKIPPED only when BOTH reads were
empty, so a failed ARCHIVE read alone printed PASS rc 0 over a store the archive would have FAILED.
F-D: the home census keyed on goal and aspiration ids with no guard, so two id-less open goals read as
a duplicate home with goal id None and an id-less aspiration beside string ids raised TypeError.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import _aspirations_resurrection as R  # noqa: E402


def _asp(aid, status, goals, **extra):
    d = {"id": aid, "status": status, "goals": goals}
    d.update(extra)
    return d


def _g(gid, status, **kw):
    d = {"id": gid, "status": status}
    d.update(kw)
    return d


def _run_scan(tmp_path, live, archive, *, fail=()):
    """(rc, json body, text) of the scan CLI over a fake aspirations-read.sh. A flag named in
    `fail` makes the wrapper exit 1 for that store, the way a daemon restart window does."""
    for helper in ("aspirations-resurrection-scan.py", "_aspirations_resurrection.py",
                   "_goal_census.py", "_runtime_bash.py"):
        (tmp_path / helper).write_text((SCRIPTS / helper).read_text(encoding="utf-8"), encoding="utf-8")
    live_arm = "exit 1" if "live" in fail else 'cat "$here/live.json"'
    arch_arm = "exit 1" if "archive" in fail else 'cat "$here/archive.json"'
    (tmp_path / "aspirations-read.sh").write_text(
        '#!/usr/bin/env bash\nhere="$(cd "$(dirname "$0")" && pwd)"\n'
        f'case "$1" in\n  --active) {live_arm} ;;\n'
        f'  --archive) {arch_arm} ;;\n  *) exit 1 ;;\nesac\n', encoding="utf-8")
    (tmp_path / "live.json").write_text(json.dumps(live), encoding="utf-8")
    (tmp_path / "archive.json").write_text(json.dumps(archive), encoding="utf-8")
    scan = str(tmp_path / "aspirations-resurrection-scan.py")
    as_json = subprocess.run([sys.executable, scan, "--json"], capture_output=True, text=True)
    as_text = subprocess.run([sys.executable, scan], capture_output=True, text=True)
    return as_json.returncode, json.loads(as_json.stdout), as_text.stdout


def _stale_pair():
    """A pristine resurrected copy of a retired aspiration: the archive holds it terminal."""
    live = [_asp("asp-xw-1", "active", [_g("g-xw-1-01", "pending")])]
    arch = [_asp("asp-xw-1", "retired", [_g("g-xw-1-01", "skipped", outcome_note="stub")],
                 retired_at="2026-08-10")]
    return live, arch


def test_control_the_pristine_pair_fails_when_both_reads_succeed(tmp_path):
    live, arch = _stale_pair()
    rc, body, text = _run_scan(tmp_path, live, arch)
    assert rc == 1 and body["verdict"] == "FAIL", text


def test_a_failed_archive_read_alone_skips_instead_of_passing(tmp_path):
    live, arch = _stale_pair()
    rc, body, text = _run_scan(tmp_path, live, arch, fail=("archive",))
    assert rc == 2 and body["verdict"] == "SKIP", text
    assert "archive" in text.split(":", 1)[1].split("(")[0] and "live and" not in text, text


def test_a_failed_live_read_alone_skips(tmp_path):
    live, arch = _stale_pair()
    rc, body, text = _run_scan(tmp_path, live, arch, fail=("live",))
    assert rc == 2 and body["verdict"] == "SKIP", text


def test_both_reads_failing_still_skips(tmp_path):
    live, arch = _stale_pair()
    rc, body, text = _run_scan(tmp_path, live, arch, fail=("live", "archive"))
    assert rc == 2 and body["verdict"] == "SKIP", text


def test_an_archive_that_reads_but_is_empty_is_not_a_failure(tmp_path):
    """[] from a read that SUCCEEDED is a store holding nothing, which is a real reading."""
    a = _asp("asp-a", "active", [_g("g-ok-1", "pending")])
    rc, body, text = _run_scan(tmp_path, [a], [])
    assert rc == 0 and body["verdict"] == "PASS", text


def test_two_id_less_open_goals_are_not_a_duplicate_home():
    a = _asp("asp-a", "active", [{"status": "pending"}, {"status": "pending"}])
    assert R.find_duplicate_homes([a]) == []
    assert R.open_homes([a]) == {}


def test_an_id_less_goal_across_two_aspirations_is_not_a_duplicate_home():
    a = _asp("asp-a", "active", [{"status": "pending"}, _g("g-d-1", "pending")])
    b = _asp("asp-b", "active", [{"status": "pending"}, _g("g-d-1", "pending")])
    assert R.find_duplicate_homes([a, b]) == [{"goal_id": "g-d-1", "aspirations": ["asp-a", "asp-b"]}]


def test_an_id_less_aspiration_beside_string_ids_does_not_raise():
    """Pre-fix: sorted() over [None, 'asp-b'] raised TypeError when both held one goal id."""
    a = {"status": "active", "goals": [_g("g-d-1", "pending")]}
    b = _asp("asp-b", "active", [_g("g-d-1", "pending")])
    assert R.find_duplicate_homes([a, b]) == []
    assert R.open_homes([a, b]) == {"g-d-1": ["asp-b"]}


def test_the_scan_cli_survives_an_id_less_record(tmp_path):
    a = {"status": "active", "goals": [_g("g-d-1", "pending")]}
    b = _asp("asp-b", "active", [_g("g-d-1", "pending")])
    rc, body, text = _run_scan(tmp_path, [a, b], [_asp("asp-z", "completed", [])])
    assert rc == 0 and body["duplicate_homes"] == [], text
