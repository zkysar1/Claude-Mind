"""archive-sweep RESURRECTION RECONCILE + single-record archive UPSERT
(goal-completion audit, 2026-08-16).

The class: merge_aspirations is a union by aspiration id, so an aspiration
removed from the live file by retire / complete / archive_sweep is re-added
PRISTINE the next time a box that still holds it merges a stale live file.
Measured 9 of 29 live aspirations also present in the archive; 8 were
resurrected retirements (7 cross-world asp-xw-* stubs the 2026-08-10 sprint
had retired as duplicates of native goals, back as `pending` with no
outcome_note and no last_modified).

Pins:
  - a pristine resurrected copy of a RETIRED aspiration is re-dispositioned
    from the archive (goal status + outcome_note restored) and archived again
    by the same sweep, replacing (not doubling) its archive row
  - a live copy that carries POST-archive work (a goal the archive never
    saw / a claimed goal / a goal modified after the archive stamp) is left
    live; only the stale duplicates inside it are re-dispositioned
  - a live copy whose goals the archive holds NON-terminal is untouched
    (nothing to re-apply)
  - the retire endpoint upserts: re-retiring a resurrected copy leaves ONE
    archive row for that id
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest


def _post(port: int, path: str, agent: str = "alpha", body=None):
    import urllib.request
    import urllib.error
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, method="POST", data=data,
        headers={"X-Mind-Agent": agent, "X-Runtime-Client": "test",
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def _sweep(port: int):
    code, body = _post(port, "/v1/aspirations/archive-sweep?source=world")
    assert code == 200, body
    return body


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()
            if l.strip()]


def _write_jsonl(path: Path, items: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=True) + "\n")


def _asp(asp_id: str, status: str, goals, **extra) -> Dict[str, Any]:
    rec = {
        "id": asp_id, "title": f"Test {asp_id}", "status": status,
        "priority": "LOW", "archived": status in ("completed", "retired"),
        "goals": goals,
        "progress": {"completed_goals": 0, "total_goals": len(goals)},
    }
    rec.update(extra)
    return rec


def _goal(goal_id: str, status: str, **kw) -> Dict[str, Any]:
    g = {"id": goal_id, "title": f"Goal {goal_id}", "status": status}
    g.update(kw)
    return g


# ---------------------------------------------------------------------------

def test_pristine_resurrected_retirement_is_redispositioned_and_rearchived(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    # The archive already records the retirement (sprint dispositioned the
    # goal to skipped with a note); the live file carries the PRISTINE copy.
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-xw-20260805T172222", "retired",
             [_goal("g-xw-20260805T172222-01", "skipped",
                    outcome_note="Cross-world stub, duplicate of g-115-5073 - sprint-2026-08-10")],
             retired_at="2026-08-10"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-xw-20260805T172222", "active",
             [_goal("g-xw-20260805T172222-01", "pending")]),
        _asp("asp-002", "active", [_goal("g-002-01", "pending")]),
    ])

    resp = _sweep(port)
    assert resp["resurrected_reconciled"] == ["g-xw-20260805T172222-01"]
    assert resp["archived_count"] == 1
    assert resp["deduped_replaced"] == 1, "must REPLACE the archive row, not append a second"
    assert any("RESURRECTION RECONCILE" in w for w in (resp["warnings"] or []))

    live = _read_jsonl(world / "aspirations.jsonl")
    assert [a["id"] for a in live] == ["asp-002"], "the zombie is gone from live; the real one stays"

    archive = _read_jsonl(world / "aspirations-archive.jsonl")
    rows = [a for a in archive if a["id"] == "asp-xw-20260805T172222"]
    assert len(rows) == 1, "exactly one archive row per id"
    g = rows[0]["goals"][0]
    assert g["status"] == "skipped"
    assert g["outcome_note"].startswith("Cross-world stub, duplicate of g-115-5073")
    assert g["resurrection_reconciled_at"]
    assert rows[0]["status"] == "retired" and rows[0]["retired_at"] == "2026-08-10"


def test_post_archive_work_keeps_the_aspiration_live(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-328", "completed",
             [_goal("g-328-01", "completed"), _goal("g-328-02", "skipped",
                                                    outcome_note="dropped")],
             completed_at="2026-07-12"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-328", "active", [
            # stale resurrected duplicate of an archived-terminal goal
            _goal("g-328-02", "pending"),
            # a goal the archive never saw = legitimate post-archive work
            _goal("g-328-36", "pending", created_at="2026-07-15T23:00:57"),
        ]),
    ])

    resp = _sweep(port)
    assert resp["resurrected_reconciled"] == ["g-328-02"]
    assert resp["archived_count"] == 0

    live = _read_jsonl(world / "aspirations.jsonl")
    assert len(live) == 1 and live[0]["id"] == "asp-328"
    assert live[0]["status"] == "active", "post-archive work => stays live"
    by_id = {g["id"]: g for g in live[0]["goals"]}
    assert by_id["g-328-02"]["status"] == "skipped"
    assert by_id["g-328-02"]["outcome_note"] == "dropped"
    assert by_id["g-328-36"]["status"] == "pending", "new work untouched"
    assert any("kept live" in w for w in (resp["warnings"] or []))


@pytest.mark.parametrize("live_extra", [
    {"claimed_by": "echo", "claimed_at": "2026-08-15T10:00:00"},
    {"last_modified": "2026-08-12T00:00:00"},
])
def test_a_live_hand_or_a_newer_edit_is_never_overruled(running_daemon, live_extra):
    project_root, port = running_daemon
    world = project_root / "world"
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-240", "retired",
             [_goal("g-240-101", "skipped", outcome_note="transplanted")],
             retired_at="2026-08-10"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-240", "active", [_goal("g-240-101", "pending", **live_extra)]),
    ])

    resp = _sweep(port)
    assert resp["resurrected_reconciled"] == []
    assert resp["archived_count"] == 0
    live = _read_jsonl(world / "aspirations.jsonl")
    assert live[0]["goals"][0]["status"] == "pending"
    assert live[0]["status"] == "active"


def test_archive_copy_with_open_goal_reapplies_nothing(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    # archive holds the goal NON-terminal (legacy pre- shape) —
    # there is no disposition to re-apply, so the sweep must not invent one
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-007", "retired", [_goal("g-007-01", "pending")], retired_at="2026-08-01"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-007", "active", [_goal("g-007-01", "pending")]),
    ])
    resp = _sweep(port)
    assert resp["resurrected_reconciled"] == []
    assert resp["archived_count"] == 0
    assert _read_jsonl(world / "aspirations.jsonl")[0]["goals"][0]["status"] == "pending"


def test_rearchiving_a_smaller_resurrected_snapshot_keeps_the_archive_rows_goals(running_daemon):
    """The archive row is the LAST home of a terminal goal record. A resurrected
    live copy is a stale snapshot that can carry FEWER goals than the row it
    supersedes (asp-240: 2 live vs 7 archived, 2026-08-16) — replace-by-id must
    UNION goals, never drop the ones only the archive holds."""
    project_root, port = running_daemon
    world = project_root / "world"
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-240", "retired", [
            _goal("g-240-101", "skipped", outcome_note="transplanted"),
            _goal("g-240-102", "skipped", outcome_note="false-positive auto-file"),
            _goal("g-240-104", "completed"),
        ], retired_at="2026-08-10"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-240", "active", [_goal("g-240-101", "pending")]),
    ])
    resp = _sweep(port)
    assert resp["archived_count"] == 1 and resp["deduped_replaced"] == 1
    rows = [a for a in _read_jsonl(world / "aspirations-archive.jsonl") if a["id"] == "asp-240"]
    assert len(rows) == 1
    by_id = {g["id"]: g for g in rows[0]["goals"]}
    assert set(by_id) == {"g-240-101", "g-240-102", "g-240-104"}, "archive-only goals survive the replace"
    assert by_id["g-240-101"]["status"] == "skipped" and by_id["g-240-101"]["resurrection_reconciled_at"]
    assert by_id["g-240-102"]["outcome_note"] == "false-positive auto-file"
    assert by_id["g-240-104"]["status"] == "completed"


def test_retire_endpoint_upserts_a_resurrected_copy(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-xw-20260731T042940", "retired",
             [_goal("g-xw-20260731T042940-01", "skipped", outcome_note="sprint")],
             retired_at="2026-08-10"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-xw-20260731T042940", "active",
             [_goal("g-xw-20260731T042940-01", "pending")]),
    ])
    code, body = _post(port, "/v1/aspirations/retire?asp_id=asp-xw-20260731T042940&source=world")
    assert code == 200, body

    archive = _read_jsonl(world / "aspirations-archive.jsonl")
    rows = [a for a in archive if a["id"] == "asp-xw-20260731T042940"]
    assert len(rows) == 1, f"retire must upsert, not append: {len(rows)} rows"
    assert rows[0]["status"] == "retired"
    assert rows[0]["goals"][0]["status"] == "skipped", "open goal auto-dispositioned on retire (g-115-2860)"
    assert _read_jsonl(world / "aspirations.jsonl") == []


# ---------------------------------------------------------------------------
# : the two stale-lane shapes the reconcile used to leave live.

def test_a_terminal_goal_the_archive_row_lost_does_not_keep_the_lane_live(running_daemon):
    """ORDER defect: eviction took  out of the archive row, the stale live copy
    still carries it, and it used to read as post-archive work, so the lane stayed live
    with a resurrected duplicate inside it."""
    project_root, port = running_daemon
    world = project_root / "world"
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-901", "completed", [_goal("g-901-18", "completed", outcome_note="done")],
             completed_at="2026-10-25"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-901", "active", [
            _goal("g-901-17", "completed", last_modified="2026-10-17T14:51:11"),
            _goal("g-901-18", "pending"),
        ]),
        _asp("asp-002", "active", [_goal("g-002-01", "pending")]),
    ])

    resp = _sweep(port)
    assert resp["resurrected_reconciled"] == ["g-901-18"]
    assert resp["archived_count"] == 1
    assert [a["id"] for a in _read_jsonl(world / "aspirations.jsonl")] == ["asp-002"]
    rows = [a for a in _read_jsonl(world / "aspirations-archive.jsonl") if a["id"] == "asp-901"]
    assert len(rows) == 1
    by_id = {g["id"]: g for g in rows[0]["goals"]}
    assert set(by_id) == {"g-901-17", "g-901-18"}, "the history the live copy kept is unioned, not lost"
    assert by_id["g-901-18"]["status"] == "completed" and by_id["g-901-18"]["outcome_note"] == "done"


def test_a_stale_recurring_copy_adopts_its_archived_twin_and_the_live_monitor_is_untouched(running_daemon):
    """RECURRING defect: a stale snapshot of a re-homed monitor sat live (paused) beside
    the real monitor, because the predicate skipped every recurring copy. The sweep hands
    the archived twin back (superseded, recurring false), archives the lane, and leaves the
    monitor of the same goal id in the other aspiration alone. The twin is the LATER state
    of the record, so it must survive the replace-by-id intact: nothing rolls back to the
    stale snapshot's counters, and the re-home pointer is not lost."""
    project_root, port = running_daemon
    world = project_root / "world"
    twin = _goal("g-902-18", "superseded", recurring=False, rehomed_to="asp-903",
                 rehomed_at="2026-10-24T19:07:34", achievedCount=15,
                 lastAchievedAt="2026-10-22T04:48:36", last_modified="2026-10-22T04:48:46",
                 outcome_note="re-homed with its lane",
                 disposition_reason="lane archived; monitor re-homed")
    stale = _goal("g-902-18", "pending", recurring=True, interval_hours=64, achievedCount=14,
                  lastAchievedAt="2026-10-19T02:53:12", last_modified="2026-10-19T02:53:21")
    monitor = _goal("g-902-18", "pending", recurring=True, interval_hours=64, achievedCount=17,
                    lastAchievedAt="2026-11-01T05:10:00", last_modified="2026-11-01T05:10:09")
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-902", "completed", [twin, _goal("g-902-202", "completed")],
             completed_at="2026-10-24"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-902", "paused", [stale]),
        _asp("asp-903", "active", [monitor]),
    ])
    monitor_before = [a for a in _read_jsonl(world / "aspirations.jsonl")
                      if a["id"] == "asp-903"][0]

    resp = _sweep(port)
    assert resp["resurrected_reconciled"] == ["g-902-18"]
    assert resp["archived_count"] == 1
    live = _read_jsonl(world / "aspirations.jsonl")
    assert [a["id"] for a in live] == ["asp-903"], "the stale lane is gone from live"
    assert live[0] == monitor_before, "the live monitor of the same goal id is not touched"

    rows = [a for a in _read_jsonl(world / "aspirations-archive.jsonl") if a["id"] == "asp-902"]
    assert len(rows) == 1
    by_id = {g["id"]: g for g in rows[0]["goals"]}
    g = by_id["g-902-18"]
    assert g["status"] == "superseded" and g["recurring"] is False
    assert g["resurrection_reconciled_at"]
    for key in ("rehomed_to", "rehomed_at", "achievedCount", "lastAchievedAt",
                "last_modified", "outcome_note", "disposition_reason"):
        assert g[key] == twin[key], f"{key}: the archived twin is the later state and must survive"
    assert "g-902-202" in by_id, "archive-only goals survive the replace"


def test_a_specimen_of_three_stale_lanes_sweeps_clean_and_a_real_reopen_stays(running_daemon):
    """The shapes of the 2026-10-27 specimen in one sweep: a lane whose evicted terminal goal
    read as post-archive work, a lane holding only a stale recurring copy, and a pristine lane.
    A real reopen in the same file stays live, and the detector (same predicate) then reads
    the swept store as clean."""
    from mind_api.src.endpoints import aspirations_write as aw

    project_root, port = running_daemon
    world = project_root / "world"
    twin = _goal("g-912-18", "superseded", recurring=False, rehomed_to="asp-913",
                 outcome_note="re-homed")
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-911", "completed", [_goal("g-911-18", "completed")], completed_at="2026-10-25"),
        _asp("asp-912", "completed", [twin, _goal("g-912-202", "completed")],
             completed_at="2026-10-24"),
        _asp("asp-914", "completed", [_goal("g-914-25", "superseded")], completed_at="2026-10-20"),
        _asp("asp-915", "completed", [_goal("g-915-01", "completed"),
                                      _goal("g-915-02", "skipped", outcome_note="dropped")],
             completed_at="2026-07-12"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-911", "active", [_goal("g-911-17", "completed"), _goal("g-911-18", "pending")]),
        _asp("asp-912", "paused", [_goal("g-912-18", "pending", recurring=True,
                                         last_modified="2026-10-19T02:53:21")]),
        _asp("asp-913", "active", [_goal("g-912-18", "pending", recurring=True,
                                         last_modified="2026-11-01T05:10:09")]),
        _asp("asp-914", "active", [_goal("g-914-25", "pending")]),
        _asp("asp-915", "active", [_goal("g-915-02", "pending"),
                                   _goal("g-915-36", "pending", created_at="2026-07-15T23:00:57")]),
    ])
    assert len(aw._resurrection.find_resurrected(
        _read_jsonl(world / "aspirations.jsonl"),
        _read_jsonl(world / "aspirations-archive.jsonl"))) == 4, "the specimen is detected before the sweep"

    resp = _sweep(port)
    assert sorted(resp["resurrected_reconciled"]) == ["g-911-18", "g-912-18", "g-914-25", "g-915-02"]
    assert resp["archived_count"] == 3

    live = _read_jsonl(world / "aspirations.jsonl")
    assert sorted(a["id"] for a in live) == ["asp-913", "asp-915"], "no stale lane is left live"
    archive = _read_jsonl(world / "aspirations-archive.jsonl")
    for aid in ("asp-911", "asp-912", "asp-914", "asp-915"):
        assert len([a for a in archive if a["id"] == aid]) == 1, f"one archive row for {aid}"
    assert aw._resurrection.find_resurrected(live, archive) == [], "the detector reads the swept store clean"


# --- : an archive row that is itself the mistake ---------------------------

def _asp115_shape(world, n, *, live_selected):
    """The 2026-11-06 asp-115 shape. A force-complete wrote a completed archive row beside the
    LIVE, ACTIVE aspiration: its n open goals are `skipped` in the row by the retirement's own
    auto-disposition, one recurring monitor is a re-homed `superseded` twin there, and the live
    copy still holds the backlog open, one goal claimed, the monitor recurring."""
    auto = dict(disposition_reason="parent asp-115 retired/archived with this goal open; auto-disposition",
                stranded_on_retire=True, skipped_at="2026-11-06T01:43:13")
    twin = _goal("g-115-9001", "superseded", recurring=False, rehomed_to="asp-353")
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-115", "completed",
             [_goal(f"g-115-{i:04d}", "skipped", **auto) for i in range(n)] + [twin],
             completed_at="2026-11-06", last_selected="2026-11-06T01:37:04"),
    ])
    goals = [_goal(f"g-115-{i:04d}", "pending", last_modified="2026-10-30T09:00:00") for i in range(n)]
    goals[0] = _goal("g-115-0000", "in-progress", claimed_by="alpha", last_modified="2026-11-06T03:00:00")
    goals.append(_goal("g-115-9001", "pending", recurring=True, interval_hours=24))
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-115", "active", goals, last_selected=live_selected),
        _asp("asp-002", "active", [_goal("g-002-01", "pending")]),
    ])


def _asp115_untouched(world, n):
    live = {a["id"]: a for a in _read_jsonl(world / "aspirations.jsonl")}
    a = live["asp-115"]
    assert a["status"] == "active" and not a.get("archived")
    by_id = {g["id"]: g for g in a["goals"]}
    assert len(by_id) == n + 1
    assert by_id["g-115-0000"]["status"] == "in-progress"
    assert all(g["status"] == "pending" for gid, g in by_id.items() if gid != "g-115-0000")
    assert by_id["g-115-9001"]["recurring"] is True, "the live monitor is not turned into the archived twin"
    assert not any("resurrection_reconciled_at" in g for g in a["goals"])
    rows = [r for r in _read_jsonl(world / "aspirations-archive.jsonl") if r["id"] == "asp-115"]
    assert len(rows) == 1 and rows[0]["status"] == "completed" and len(rows[0]["goals"]) == n + 1


def test_a_wholesale_pairing_beside_a_live_active_aspiration_is_refused(running_daemon):
    """Before the guard this sweep skipped every open goal of asp-115 and replaced its live
    monitors with the archived twins. Now it touches nothing and says which side is stale."""
    from mind_api.src.endpoints import aspirations_write as aw

    project_root, port = running_daemon
    world = project_root / "world"
    n = aw._resurrection.WHOLESALE_PAIR_LIMIT + 25
    _asp115_shape(world, n, live_selected="2026-11-06T03:43:20")
    # the control: the per-goal test alone would have paired the whole backlog
    pairs, _ = aw._resurrection._raw_pairs(
        [a for a in _read_jsonl(world / "aspirations.jsonl") if a["id"] == "asp-115"][0],
        _read_jsonl(world / "aspirations-archive.jsonl")[0])
    assert len(pairs) == n

    resp = _sweep(port)
    assert resp["resurrected_reconciled"] == [] and resp["archived_count"] == 0
    refused = [w for w in (resp["warnings"] or []) if "RESURRECTION RECONCILE REFUSED" in w]
    assert len(refused) == 1 and "asp-115" in refused[0] and "archive row is the stale side" in refused[0]
    _asp115_untouched(world, n)


def test_a_wholesale_pairing_with_no_work_since_the_row_is_refused_too(running_daemon):
    """A giant pristine resurrection is not applied either: it needs a person, and the scan fails."""
    from mind_api.src.endpoints import aspirations_write as aw

    project_root, port = running_daemon
    world = project_root / "world"
    n = aw._resurrection.WHOLESALE_PAIR_LIMIT + 25
    _asp115_shape(world, n, live_selected="2026-11-05T22:00:00")
    live = _read_jsonl(world / "aspirations.jsonl")
    live[0]["goals"][0] = _goal("g-115-0000", "pending", last_modified="2026-10-30T09:00:00")
    _write_jsonl(world / "aspirations.jsonl", live)

    resp = _sweep(port)
    assert resp["resurrected_reconciled"] == []
    refused = [w for w in (resp["warnings"] or []) if "RESURRECTION RECONCILE REFUSED" in w]
    assert len(refused) == 1 and "needs a person" in refused[0]
    live = _read_jsonl(world / "aspirations.jsonl")
    assert [g["status"] for g in live[0]["goals"] if g["id"] != "g-115-9001"] == ["pending"] * n
    guarded = aw._resurrection.find_guarded(live, _read_jsonl(world / "aspirations-archive.jsonl"))
    assert [g["guard"] for g in guarded] == ["wholesale-pristine"]


def test_a_sole_recurring_monitor_with_work_since_the_row_is_kept_by_the_sweep(running_daemon):
    """Below the wholesale limit: the stale plain goal is still re-skipped, but the live copy of a
    monitor whose lane lives nowhere else is left recurring."""
    project_root, port = running_daemon
    world = project_root / "world"
    _write_jsonl(world / "aspirations-archive.jsonl", [
        _asp("asp-904", "completed",
             [_goal("g-904-01", "superseded", recurring=False, rehomed_to="asp-905"),
              _goal("g-904-02", "skipped", outcome_note="dropped")],
             completed_at="2026-11-06", last_selected="2026-11-06T01:00:00"),
    ])
    _write_jsonl(world / "aspirations.jsonl", [
        _asp("asp-904", "active",
             [_goal("g-904-01", "pending", recurring=True, interval_hours=24),
              _goal("g-904-02", "pending", last_modified="2026-10-30T09:00:00"),
              _goal("g-904-03", "in-progress", claimed_by="alpha")],
             last_selected="2026-11-06T02:00:00"),
    ])

    resp = _sweep(port)
    assert resp["resurrected_reconciled"] == ["g-904-02"]
    kept = [w for w in (resp["warnings"] or []) if "RESURRECTION RECONCILE KEPT" in w]
    assert len(kept) == 1 and "g-904-01" in kept[0]
    live = _read_jsonl(world / "aspirations.jsonl")
    assert [a["id"] for a in live] == ["asp-904"], "work since the row keeps the aspiration live"
    by_id = {g["id"]: g for g in live[0]["goals"]}
    assert by_id["g-904-01"]["recurring"] is True and by_id["g-904-01"]["status"] == "pending"
    assert by_id["g-904-02"]["status"] == "skipped"
