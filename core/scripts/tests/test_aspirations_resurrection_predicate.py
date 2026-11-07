"""_aspirations_resurrection — the ONE predicate behind the daemon's archive-sweep
reconcile and the read-only /verify-learning scan (goal-completion audit,
2026-08-16). Cases mirror mind_api/tests/test_runtime_aspirations_archive_sweep_resurrection.py
so the detector and the remedy are pinned to the same verdicts.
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


ARCH = [_asp("asp-xw-1", "retired", [_g("g-xw-1-01", "skipped", outcome_note="stub")],
             retired_at="2026-08-10"),
        _asp("asp-328", "completed", [_g("g-328-01", "completed"), _g("g-328-02", "skipped")],
             completed_at="2026-07-12"),
        _asp("asp-007", "retired", [_g("g-007-01", "pending")], retired_at="2026-08-01"),
        _asp("asp-009", "active", [_g("g-009-01", "completed")])]


def test_pristine_resurrected_copy_is_flagged_and_would_rearchive():
    live = [_asp("asp-xw-1", "active", [_g("g-xw-1-01", "pending")])]
    found = R.find_resurrected(live, ARCH)
    assert found == [{"asp_id": "asp-xw-1", "arch_status": "retired", "stamp": "2026-08-10",
                      "goal_ids": ["g-xw-1-01"], "post_archive_work": False,
                      "would_rearchive": True}]


def test_post_archive_work_keeps_the_aspiration_but_flags_the_stale_goal():
    live = [_asp("asp-328", "active", [_g("g-328-02", "pending"), _g("g-328-36", "pending")])]
    found = R.find_resurrected(live, ARCH)
    assert len(found) == 1
    assert found[0]["goal_ids"] == ["g-328-02"]
    assert found[0]["post_archive_work"] is True and found[0]["would_rearchive"] is False


def test_claimed_or_newer_live_goal_is_not_a_resurrection():
    live = [_asp("asp-xw-1", "active", [_g("g-xw-1-01", "pending", claimed_by="echo")])]
    assert R.find_resurrected(live, ARCH) == []
    live = [_asp("asp-xw-1", "active", [_g("g-xw-1-01", "pending", last_modified="2026-08-12T00:00:00")])]
    assert R.find_resurrected(live, ARCH) == []
    # same-day edit is NOT newer than the stamp -> still a resurrection
    live = [_asp("asp-xw-1", "active", [_g("g-xw-1-01", "pending", last_modified="2026-08-10T23:59:59")])]
    assert R.find_resurrected(live, ARCH)[0]["goal_ids"] == ["g-xw-1-01"]


def test_archive_holding_the_goal_open_or_the_aspiration_active_is_no_resurrection():
    live = [_asp("asp-007", "active", [_g("g-007-01", "pending")]),
            _asp("asp-009", "active", [_g("g-009-01", "pending")]),
            _asp("asp-new", "active", [_g("g-new-01", "pending")])]
    assert R.find_resurrected(live, ARCH) == []


def test_terminal_live_goal_is_skipped():
    live = [_asp("asp-xw-1", "active", [_g("g-xw-1-01", "completed")])]
    assert R.find_resurrected(live, ARCH) == []


def test_archive_by_id_last_row_wins_and_stamp_prefers_retired_at():
    rows = [_asp("a", "completed", [], completed_at="2026-01-01"),
            _asp("a", "retired", [], retired_at="2026-02-02", completed_at=None)]
    by = R.archive_by_id(rows)
    assert by["a"]["status"] == "retired"
    assert R.archive_terminal_stamp(by["a"]) == "2026-02-02"
    assert R.archive_terminal_stamp({"archived_at": "2026-03-03T10:00:00"}) == "2026-03-03"
    assert R.archive_terminal_stamp({}) == ""


def test_scan_cli_skips_loudly_when_stores_are_unreadable(tmp_path):
    # point the scan at a wrapper that returns nothing -> SKIP rc=2, never PASS
    fake = tmp_path / "aspirations-read.sh"
    fake.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    scan = tmp_path / "aspirations-resurrection-scan.py"
    scan.write_text((SCRIPTS / "aspirations-resurrection-scan.py").read_text(encoding="utf-8"),
                    encoding="utf-8")
    for helper in ("_aspirations_resurrection.py", "_goal_census.py", "_runtime_bash.py"):
        (tmp_path / helper).write_text((SCRIPTS / helper).read_text(encoding="utf-8"),
                                       encoding="utf-8")
    out = subprocess.run([sys.executable, str(scan), "--json"], capture_output=True, text=True)
    assert out.returncode == 2, out.stderr
    assert json.loads(out.stdout)["verdict"] == "SKIP"


# --- : the two stale-lane shapes the reconcile used to leave live ---

@pytest.mark.parametrize("status", sorted(R.TERMINAL_STATUSES))
def test_terminal_live_goal_the_archive_row_lost_is_not_post_archive_work(status):
    """ORDER defect. Eviction takes a terminal goal out of the archive row, but a stale
    live copy still carries it. That goal is history, not new work: it must not keep the
    lane live. Looped over the status SSOT, never a hand-typed set (guard-6006)."""
    arch = [_asp("asp-e", "completed", [_g("g-e-02", "completed")], completed_at="2026-10-25")]
    live = [_asp("asp-e", "active", [_g("g-e-01", status), _g("g-e-02", "pending")])]
    assert R.find_resurrected(live, arch) == [{
        "asp_id": "asp-e", "arch_status": "completed", "stamp": "2026-10-25",
        "goal_ids": ["g-e-02"], "post_archive_work": False, "would_rearchive": True}]


def test_an_open_goal_the_archive_row_never_saw_still_keeps_the_lane_live():
    """The other direction: the reorder must not turn a real reopen into a resurrection."""
    arch = [_asp("asp-e", "completed", [_g("g-e-02", "completed")], completed_at="2026-10-25")]
    live = [_asp("asp-e", "active", [_g("g-e-01", "pending"), _g("g-e-02", "pending")])]
    found = R.find_resurrected(live, arch)
    assert found[0]["post_archive_work"] is True and found[0]["would_rearchive"] is False


def test_recurring_stale_copy_with_a_terminal_archived_twin_is_a_resurrection():
    """RECURRING defect. A recurring copy is skipped today, so a stale snapshot of a
    re-homed monitor stays live beside the real one for as long as nobody notices."""
    arch = [_asp("asp-r", "completed", [_g("g-r-01", "superseded", recurring=False)],
                 completed_at="2026-10-24")]
    live = [_asp("asp-r", "paused", [_g("g-r-01", "pending", recurring=True,
                                       last_modified="2026-10-19T02:53:21")])]
    assert R.find_resurrected(live, arch) == [{
        "asp_id": "asp-r", "arch_status": "completed", "stamp": "2026-10-24",
        "goal_ids": ["g-r-01"], "post_archive_work": False, "would_rearchive": True}]


def test_a_recurring_copy_is_not_overruled_when_the_archive_holds_it_open_or_a_live_hand_has_it():
    arch = [_asp("asp-r", "completed", [_g("g-r-01", "superseded")], completed_at="2026-10-24"),
            _asp("asp-o", "completed", [_g("g-o-01", "pending")], completed_at="2026-10-24")]
    # the archive holds the twin OPEN: there is no disposition to re-apply
    live = [_asp("asp-o", "active", [_g("g-o-01", "pending", recurring=True)])]
    assert R.find_resurrected(live, arch) == []
    # a claim, or an edit after the archive stamp, is a live hand
    for extra in ({"claimed_by": "echo"}, {"last_modified": "2026-10-26T00:00:00"}):
        live = [_asp("asp-r", "active", [_g("g-r-01", "pending", recurring=True, **extra)])]
        assert R.find_resurrected(live, arch) == [], extra


def test_the_live_monitor_of_the_same_goal_id_in_an_active_aspiration_is_not_flagged():
    arch = [_asp("asp-r", "completed", [_g("g-r-01", "superseded")], completed_at="2026-10-24")]
    live = [_asp("asp-live", "active", [_g("g-r-01", "pending", recurring=True)])]
    assert R.find_resurrected(live, arch) == []


def test_scan_cli_fails_on_the_stale_lane_specimen_and_passes_once_it_is_swept(tmp_path):
    """The detector over a store shaped like the 2026-10-27 specimen: a recurring stale copy
    beside the real monitor, and a lane whose evicted terminal goal read as post-archive
    work. Both are FAIL; the store without them is PASS."""
    for helper in ("aspirations-resurrection-scan.py", "_aspirations_resurrection.py",
                   "_goal_census.py", "_runtime_bash.py"):
        (tmp_path / helper).write_text((SCRIPTS / helper).read_text(encoding="utf-8"),
                                       encoding="utf-8")
    (tmp_path / "aspirations-read.sh").write_text(
        '#!/usr/bin/env bash\nhere="$(cd "$(dirname "$0")" && pwd)"\n'
        'case "$1" in\n  --active) cat "$here/live.json" ;;\n'
        '  --archive) cat "$here/archive.json" ;;\n  *) exit 1 ;;\nesac\n', encoding="utf-8")
    archive = [
        _asp("asp-r", "completed", [_g("g-r-01", "superseded", recurring=False)],
             completed_at="2026-10-24"),
        _asp("asp-e", "completed", [_g("g-e-02", "completed")], completed_at="2026-10-25"),
    ]
    monitor = _asp("asp-live", "active", [_g("g-r-01", "pending", recurring=True)])
    stale = [
        _asp("asp-r", "paused", [_g("g-r-01", "pending", recurring=True,
                                   last_modified="2026-10-19T02:53:21")]),
        _asp("asp-e", "active", [_g("g-e-01", "completed"), _g("g-e-02", "pending")]),
        monitor,
    ]

    def scan(live):
        (tmp_path / "live.json").write_text(json.dumps(live), encoding="utf-8")
        (tmp_path / "archive.json").write_text(json.dumps(archive), encoding="utf-8")
        out = subprocess.run([sys.executable, str(tmp_path / "aspirations-resurrection-scan.py"),
                              "--json"], capture_output=True, text=True)
        return out.returncode, json.loads(out.stdout)

    rc, body = scan(stale)
    assert rc == 1 and body["verdict"] == "FAIL", body
    assert sorted(f["asp_id"] for f in body["resurrected"]) == ["asp-e", "asp-r"]
    rc, body = scan([monitor])
    assert rc == 0 and body["verdict"] == "PASS", body


# --- : the guards (an archive row that is itself the mistake) ---------------

LIMIT = R.WHOLESALE_PAIR_LIMIT
AUTO = {"disposition_reason": "parent asp-w retired/archived with this goal open; auto-disposition",
        "stranded_on_retire": True}


def _wholesale(n, *, live_sel="2026-11-06T03:43:20", claimed=False, monitor=True):
    """The 2026-11-06 asp-115 shape: a completed archive row that auto-dispositioned n open goals
    (and re-homed one recurring monitor), beside the LIVE aspiration still holding them open."""
    arch_goals = [_g(f"g-w-{i:04d}", "skipped", **AUTO) for i in range(n)]
    live_goals = [_g(f"g-w-{i:04d}", "pending", last_modified="2026-10-30T09:00:00") for i in range(n)]
    if claimed:
        live_goals.append(_g("g-w-held", "in-progress", claimed_by="alpha"))
    if monitor:
        arch_goals.append(_g("g-w-mon", "superseded", recurring=False, rehomed_to="asp-353"))
        live_goals.append(_g("g-w-mon", "pending", recurring=True, interval_hours=24))
    arch = [_asp("asp-w", "completed", arch_goals, completed_at="2026-11-06",
                 last_selected="2026-11-06T01:37:04")]
    live = [_asp("asp-w", "active", live_goals, last_selected=live_sel)]
    return live, arch


def test_the_asp115_shape_is_guarded_alive_and_not_a_resurrection():
    live, arch = _wholesale(LIMIT + 25, claimed=True)
    # without the guard every one of these goals pairs with its auto-skipped twin (the control)
    raw_pairs, _ = R._raw_pairs(live[0], arch[0])
    assert len(raw_pairs) == LIMIT + 26
    assert R.find_resurrected(live, arch) == []
    assert R.classify(live[0], arch[0]) == ([], True)
    (g,) = R.find_guarded(live, arch)
    assert g["guard"] == "wholesale-alive" and g["asp_id"] == "asp-w"
    assert g["pair_count"] == LIMIT + 25 and g["kept_recurring"] == ["g-w-mon"]
    assert any("selected 2026-11-06T03:43:20" in x for x in g["life"])
    assert any("claimed" in x for x in g["life"])


def test_the_same_shape_with_no_work_since_the_row_is_wholesale_pristine_and_still_not_applied():
    live, arch = _wholesale(LIMIT + 25, live_sel="2026-11-05T22:00:00")
    assert R.classify(live[0], arch[0]) == ([], False)
    assert R.find_resurrected(live, arch) == []
    (g,) = R.find_guarded(live, arch)
    assert g["guard"] == "wholesale-pristine" and g["life"] == [] and g["kept_recurring"] == []
    assert g["pair_count"] == LIMIT + 26, "no life: the monitor pairs like any other goal"


def test_the_wholesale_limit_is_inclusive():
    live, arch = _wholesale(LIMIT, monitor=False, live_sel="2026-11-05T22:00:00")
    (f,) = R.find_resurrected(live, arch)
    assert len(f["goal_ids"]) == LIMIT and R.find_guarded(live, arch) == []
    live, arch = _wholesale(LIMIT + 1, monitor=False, live_sel="2026-11-05T22:00:00")
    assert R.find_resurrected(live, arch) == []
    assert R.find_guarded(live, arch)[0]["guard"] == "wholesale-pristine"


def test_life_needs_a_full_resolution_stamp_strictly_later_than_the_row():
    for sel, alive in (("2026-11-06", False),                # date-only cannot order same-day events
                       ("2026-11-06T01:37:04", False),       # equal is not later
                       ("2026-11-06T01:37:05", True)):       # one second later at full resolution is
        live, arch = _wholesale(LIMIT + 1, monitor=False, live_sel=sel)
        assert bool(R.life_after_archive(live[0], arch[0])) is alive, sel


def test_a_recurring_copy_with_life_is_kept_unless_the_lane_lives_on_elsewhere():
    arch = [_asp("asp-r", "completed",
                 [_g("g-r-01", "superseded", recurring=False, rehomed_to="asp-live"),
                  _g("g-r-02", "skipped")],
                 completed_at="2026-11-06", last_selected="2026-11-06T01:00:00")]
    stale = _asp("asp-r", "active", [_g("g-r-01", "pending", recurring=True), _g("g-r-02", "pending")],
                 last_selected="2026-11-06T02:00:00")
    # the sole monitor, with work since the row: kept; the plain stale goal is still reconciled
    (f,) = R.find_resurrected([stale], arch)
    assert f["goal_ids"] == ["g-r-02"] and f["post_archive_work"] is True and f["would_rearchive"] is False
    (g,) = R.find_guarded([stale], arch)
    assert g["guard"] == "sole-monitor" and g["kept_recurring"] == ["g-r-01"]
    # the same lane open in ANOTHER live aspiration: this copy is the stale one, so both pair
    real = _asp("asp-live", "active", [_g("g-r-01", "pending", recurring=True)])
    (f,) = R.find_resurrected([stale, real], arch)
    assert f["goal_ids"] == ["g-r-01", "g-r-02"]
    assert R.find_guarded([stale, real], arch) == []
    # no work since the row: a stale snapshot, reconciled even as the only copy ()
    old = dict(stale, last_selected="2026-11-05T00:00:00")
    assert R.find_resurrected([old], arch)[0]["goal_ids"] == ["g-r-01", "g-r-02"]


def test_duplicate_homes_are_found_by_a_planted_control_and_clear_when_the_stale_address_is_superseded():
    a = _asp("asp-a", "active", [_g("g-d-1", "pending", recurring=True), _g("g-d-2", "pending")])
    b = _asp("asp-b", "active", [_g("g-d-1", "pending", recurring=True)])
    assert R.find_duplicate_homes([a, b]) == [{"goal_id": "g-d-1", "aspirations": ["asp-a", "asp-b"]}]
    pointer = _asp("asp-b", "active", [_g("g-d-1", "superseded", rehomed_to="asp-a")])
    assert R.find_duplicate_homes([a, pointer]) == [], "a superseded pointer is not a home"
    history = _asp("asp-b", "active", [_g("g-d-1", "completed")])
    assert R.find_duplicate_homes([a, history]) == [], "a terminal copy is history, not a home"


def _run_scan(tmp_path, live, archive):
    """(rc, json body, text verdict) of the scan CLI over a fake aspirations-read.sh."""
    for helper in ("aspirations-resurrection-scan.py", "_aspirations_resurrection.py",
                   "_goal_census.py", "_runtime_bash.py"):
        (tmp_path / helper).write_text((SCRIPTS / helper).read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "aspirations-read.sh").write_text(
        '#!/usr/bin/env bash\nhere="$(cd "$(dirname "$0")" && pwd)"\n'
        'case "$1" in\n  --active) cat "$here/live.json" ;;\n'
        '  --archive) cat "$here/archive.json" ;;\n  *) exit 1 ;;\nesac\n', encoding="utf-8")
    (tmp_path / "live.json").write_text(json.dumps(live), encoding="utf-8")
    (tmp_path / "archive.json").write_text(json.dumps(archive), encoding="utf-8")
    scan = str(tmp_path / "aspirations-resurrection-scan.py")
    as_json = subprocess.run([sys.executable, scan, "--json"], capture_output=True, text=True)
    as_text = subprocess.run([sys.executable, scan], capture_output=True, text=True)
    return as_json.returncode, json.loads(as_json.stdout), as_text.stdout


def test_scan_reads_the_asp115_shape_as_pass_with_the_guard_named(tmp_path):
    live, arch = _wholesale(LIMIT + 25, claimed=True)
    rc, body, text = _run_scan(tmp_path, live, arch)
    assert rc == 0 and body["verdict"] == "PASS", text
    assert "asp-w GUARDED wholesale-alive" in text and "asp-w (live active, archive completed)" in text
    assert [g["guard"] for g in body["guarded"]] == ["wholesale-alive"] and body["resurrected"] == []
    assert body["in_both"] == [{"asp_id": "asp-w", "live_status": "active", "arch_status": "completed"}]


def test_scan_fails_a_wholesale_pairing_with_no_work_since_the_row(tmp_path):
    live, arch = _wholesale(LIMIT + 25, live_sel="2026-11-05T22:00:00")
    rc, body, text = _run_scan(tmp_path, live, arch)
    assert rc == 1 and body["verdict"] == "FAIL" and "WHOLESALE asp-w" in text, text


def test_scan_fails_a_goal_open_in_two_live_aspirations_and_passes_once_one_is_a_pointer(tmp_path):
    a = _asp("asp-a", "active", [_g("g-d-1", "pending", recurring=True)])
    b = _asp("asp-b", "active", [_g("g-d-1", "pending", recurring=True)])
    rc, body, text = _run_scan(tmp_path, [a, b], [])
    assert rc == 1 and "DUPLICATE HOMES" in text, text
    assert body["duplicate_homes"] == [{"goal_id": "g-d-1", "aspirations": ["asp-a", "asp-b"]}]
    pointer = _asp("asp-b", "active", [_g("g-d-1", "superseded", rehomed_to="asp-a")])
    rc, body, text = _run_scan(tmp_path, [a, pointer], [])
    assert rc == 0 and body["duplicate_homes"] == [], text
