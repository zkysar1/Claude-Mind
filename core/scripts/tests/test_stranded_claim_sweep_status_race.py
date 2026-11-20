""": the stranded-claim sweep never writes `pending` over a status
its scan did not see.

THE DEFECT. stranded-claim-sweep.py decides at SCAN time (the claimed query
selects goal_status in-progress or pending; the no-claim scan keeps in-progress
only) and then wrote status "pending" through update-goal with nothing
re-checked (_release_goal after its release, _flip_pending_no_claim). A goal
closed between the scan and the write was reopened. Since g-115-15270 that
reopen holds: the daemon writer stamps reopened_at on a status write that
leaves a terminal status, and the goal merge lets the newer stamp decide the
merged status, so the close is lost on every box.

THE FIX, ONE PER WRITER.
- Claimed path: the status write is gone. release() already returns an
  in-progress goal to pending under its own write lock, and only an
  in-progress one (g-306-260), and it answers with the goal as it wrote it, so
  _release_goal reads the effect from that answer. A goal that closed after
  the scan comes back closed: its status changed, and it is not back in the
  pool.
- No-claim path: the flip is the only write, so it stays, and it now sends
  X-Mind-Expect-Field-Sha256, the sha256 of the status the scan read (the
  field precondition of g-115-10535). The daemon compares it inside its write
  lock and answers 409 field_precondition_failed when the stored status
  differs, writing nothing.
main() counts both in one counter, status_changed_after_scan, and never as
kept (guard-3881 action hint 3).

HOW A CLOSE "BETWEEN THE SCAN AND THE WRITE" IS MADE HERE. A close made on
another box reaches this box as a replaced mirror file, not as a write through
this daemon, so the end-to-end tests rewrite the fixture world's
aspirations.jsonl between the scan and the write, and then read the goal back
through the daemon before the write (the control that the daemon can see the
close). Without that control, a refusal could not be told from a write that
simply never saw the close.

THE SAME TESTS RUN AGAINST THE CODE BEFORE THE FIX. _write_as_main_does passes
the scanned status only to a writer that takes it. At merge 2dfa2932c6 the
writers take two arguments, so there the write lands, and the goal reads
pending with a reopen stamp: the defect, reached through the same calls.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import inspect
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = TESTS_DIR.parent
for _p in (str(TESTS_DIR), str(CORE_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _daemon_fixture import DaemonFixture  # noqa: E402
from test_stranded_claim_sweep import (  # noqa: E402,F401  (the harness is shared)
    tmp_agent, _FakeRtError, _import_and_patch_rt, _patch_agent_dir,
    _patch_no_bg, _run_main, _no_claim_goal,
)

AGENT = "alpha"
HEADER = "X-Mind-Expect-Field-Sha256"


# ---------------------------------------------------------------------------
# End-to-end helpers: a real daemon over a temporary world.
# ---------------------------------------------------------------------------


def _load_sweep():
    spec = importlib.util.spec_from_file_location(
        "stranded_claim_sweep_status_race", CORE_SCRIPTS / "stranded-claim-sweep.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _goal(gid: str, status: str, **extra) -> dict:
    g = {
        "id": gid,
        "title": f"Fixture goal {gid}",
        "description": "a goal the stranded-claim sweep scans",
        "status": status,
        "priority": "MEDIUM",
        "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "participants": ["agent"],
        "created_at": "2026-11-01T00:00:00",
    }
    g.update(extra)
    return g


def _claimed(gid: str, status: str) -> dict:
    return _goal(gid, status, claimed_by=AGENT, claimed_at="2026-11-19T00:00:00")


def _make_world(tmp: Path, goals: list) -> Path:
    world = tmp / "world"
    world.mkdir()
    asp = {
        "id": "asp-700",
        "title": "stranded-claim status race fixture",
        "motivation": "test",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-11-01T00:00:00",
        #  stays pending and unclaimed, so the aspiration is never
        # fully completed whatever happens to the goal under test, and nothing
        # here depends on how the store treats a completed aspiration.
        "goals": goals + [_goal("g-700-99", "pending")],
    }
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _read_asps(world: Path) -> list:
    text = (world / "aspirations.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _goal_on_disk(world: Path, gid: str) -> dict:
    for asp in _read_asps(world):
        for g in asp.get("goals", []):
            if g.get("id") == gid:
                return g
    raise AssertionError(f"{gid} is not in the fixture world")


def _close_behind_the_sweep(world: Path, gid: str, status: str = "completed") -> None:
    """Replace the world file with one in which `gid` is closed, the way a
    close made on another box arrives: a new file, not a daemon write."""
    asps = _read_asps(world)
    for asp in asps:
        for g in asp.get("goals", []):
            if g.get("id") == gid:
                g["status"] = status
                g["completed_at"] = "2026-11-20T04:00:00"
                g["completed_by"] = "bravo"
                g["outcome_class"] = "deep"
                g["outcome_note"] = ("closed on another box between the "
                                     "sweep's scan and its write")
    path = world / "aspirations.jsonl"
    tmp = path.with_name(path.name + ".swap")
    tmp.write_text("".join(json.dumps(a) + "\n" for a in asps), encoding="utf-8")
    os.replace(tmp, path)


def _status_seen_by_daemon(scs, gid: str) -> str:
    raw = scs._rt.aspirations_read(source="world", active=True)
    decoded = scs._rt.tolerant_decode_aggregate("active", raw)
    asps = decoded.get("aspirations", []) if isinstance(decoded, dict) else decoded
    for asp in asps or []:
        for g in asp.get("goals", []) or []:
            if g.get("id") == gid:
                return g.get("status")
    raise AssertionError(f"the daemon does not return {gid}")


def _write_as_main_does(writer, goal_id: str, source: str, scanned_status):
    """Call a sweep writer the way main() calls it.

    A writer that takes the scanned status gets it. The writers at merge
    2dfa2932c6 take (goal_id, source) only, so this is what lets the same test
    run, and fail on the defect itself, against the code before the fix.
    """
    if len(inspect.signature(writer).parameters) >= 3:
        return writer(goal_id, source, scanned_status)
    return writer(goal_id, source)


def _assert_still_closed(world: Path, gid: str, result: dict) -> None:
    g = _goal_on_disk(world, gid)
    assert g["status"] == "completed", (
        f"the sweep reopened {gid}, which had closed after its scan: "
        f"status={g['status']!r}, reopened_at={g.get('reopened_at')!r}, "
        f"writer returned {result!r}")
    assert "reopened_at" not in g, g
    assert g["completed_by"] == "bravo", g
    assert result.get("ok") is False, result
    assert result.get("status_changed") is True, result


def _spy_posts(monkeypatch, scs) -> list:
    """Record the path of every POST the sweep sends from here on, passing
    each call through to the real daemon."""
    posts: list = []
    real = scs._rt.rt_call

    def rt_call(method, path, *args, **kwargs):
        if method == "POST":
            posts.append(path)
        return real(method, path, *args, **kwargs)

    monkeypatch.setattr(scs._rt, "rt_call", rt_call)
    return posts


# ---------------------------------------------------------------------------
# OUTCOME 1: a goal closed between the scan and the write stays closed.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scanned", ["in-progress", "pending"])
def test_release_leaves_a_goal_closed_after_the_scan_closed(scanned, monkeypatch):
    """Claimed path, both strandable statuses (_STRANDABLE_STATUSES)."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_claimed("g-700-01", scanned)])
        with DaemonFixture(world, agent=AGENT):
            scs = _load_sweep()
            rows = [r for r in scs._query_claimed_goals(AGENT)
                    if r.get("goal_id") == "g-700-01"]
            assert [r.get("status") for r in rows] == [scanned], rows

            _close_behind_the_sweep(world, "g-700-01")
            assert _status_seen_by_daemon(scs, "g-700-01") == "completed"

            posts = _spy_posts(monkeypatch, scs)
            result = _write_as_main_does(
                scs._release_goal, "g-700-01", "world", rows[0].get("status"))
            _assert_still_closed(world, "g-700-01", result)
            assert result.get("status_after_release") == "completed", result
            assert posts == ["/v1/aspirations/release"], posts


def test_flip_leaves_a_goal_closed_after_the_scan_closed():
    """No-claim path: in-progress with no claimed_by."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_goal("g-700-02", "in-progress")])
        with DaemonFixture(world, agent=AGENT):
            scs = _load_sweep()
            entries = [e for e in scs._query_inprogress_no_claim(AGENT, "world")
                       if e.get("goal_id") == "g-700-02"]
            assert len(entries) == 1, entries

            _close_behind_the_sweep(world, "g-700-02")
            assert _status_seen_by_daemon(scs, "g-700-02") == "completed"

            result = _write_as_main_does(
                scs._flip_pending_no_claim, "g-700-02", "world",
                entries[0].get("status"))
            _assert_still_closed(world, "g-700-02", result)


def test_the_no_claim_scan_records_the_status_it_read():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_goal("g-700-03", "in-progress")])
        with DaemonFixture(world, agent=AGENT):
            scs = _load_sweep()
            entries = [e for e in scs._query_inprogress_no_claim(AGENT, "world")
                       if e.get("goal_id") == "g-700-03"]
            assert [e.get("status") for e in entries] == ["in-progress"], entries


# Controls: with the status unchanged, both writers still return the goal to
# pending, and an in-progress -> pending write is not a reopen, so no stamp.

@pytest.mark.parametrize("scanned", ["in-progress", "pending"])
def test_release_still_returns_an_unchanged_goal_to_pending(scanned, monkeypatch):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_claimed("g-700-04", scanned)])
        with DaemonFixture(world, agent=AGENT):
            scs = _load_sweep()
            rows = [r for r in scs._query_claimed_goals(AGENT)
                    if r.get("goal_id") == "g-700-04"]
            posts = _spy_posts(monkeypatch, scs)
            result = _write_as_main_does(
                scs._release_goal, "g-700-04", "world", rows[0].get("status"))
            g = _goal_on_disk(world, "g-700-04")
            assert result.get("ok") is True, result
            assert g["status"] == "pending", g
            assert not g.get("claimed_by"), g
            assert "reopened_at" not in g, g
            # The daemon's release did the returning (): one write.
            assert posts == ["/v1/aspirations/release"], posts


def test_flip_still_returns_an_unchanged_goal_to_pending():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), [_goal("g-700-05", "in-progress")])
        with DaemonFixture(world, agent=AGENT):
            scs = _load_sweep()
            entries = [e for e in scs._query_inprogress_no_claim(AGENT, "world")
                       if e.get("goal_id") == "g-700-05"]
            result = _write_as_main_does(
                scs._flip_pending_no_claim, "g-700-05", "world",
                entries[0].get("status"))
            g = _goal_on_disk(world, "g-700-05")
            assert result.get("ok") is True, result
            assert "precondition_unconfirmed" not in result, result
            assert g["status"] == "pending", g
            assert "reopened_at" not in g, g


# ---------------------------------------------------------------------------
# OUTCOME 2: main() counts a status change on its own, never as kept.
# ---------------------------------------------------------------------------


def _daemon_409_body(goal_id: str, scanned: str, stored: str) -> str:
    """The body the daemon sends with this refusal: its own Response.error
    around the detail text update_goal writes (aspirations_write.py, the field
    precondition), so the fake carries the production shape, not an ideal one
    (the sweep's own g-357-69 note: a fake message shape let a handler ship
    inert)."""
    from mind_api.src.server import Response
    exp = _sha(scanned)
    cur = _sha(stored)
    resp = Response.error(
        409, "field_precondition_failed",
        f"refusing to write status on {goal_id}: it changed since the caller "
        f"read it (expected sha256 {exp[:12]}..., stored {cur[:12]}..., "
        f"stored length {len(stored)}). NOTHING WAS WRITTEN - re-read the "
        "field and recompose.")
    return resp.body.decode("utf-8")


class _FakeHttpError(_FakeRtError):
    """_rt.RtError's shape: the HTTP status and body ride on the exception."""

    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


def _refuse_status_writes(fake, goal_id: str) -> list:
    """Answer every update-goal call the way the daemon refuses a status write
    whose goal closed after the scan, and record the headers each call carried
    (the fake's own call log keeps no headers)."""
    seen: list = []
    served = fake.rt_call  # the fake's route table, bound before the swap
    refusal = _daemon_409_body(goal_id, "in-progress", "completed")

    def rt_call(method, path, query=None, body=None, headers=None):
        if path == "/v1/aspirations/update-goal":
            seen.append({"query": query, "body": body,
                         "headers": dict(headers or {})})
            fake.calls.append({"method": method, "path": path,
                               "query": query, "body": body})
            raise _FakeHttpError(f"daemon HTTP 409 for {method} {path}",
                                 status=409, body=refusal)
        return served(method, path, query=query, body=body, headers=headers)

    # The sweep reaches the fake through its module's _rt attribute, so an
    # instance attribute here shadows the class method for every later call.
    fake.rt_call = rt_call
    return seen


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_main_counts_a_claimed_goal_whose_status_changed(tmp_agent, monkeypatch, capsys):
    """Claimed path: the release answers with the goal closed, because it
    closed after the scan."""
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    claimed_at = (dt.datetime.now() - dt.timedelta(minutes=30)).replace(microsecond=0)
    fake.set_query_response([{
        "goal_id": "g-test-r01", "asp_id": "asp-test", "source": "world",
        "title": "Closed after the scan", "status": "in-progress",
    }])
    fake.set_active_aspirations([{
        "id": "asp-test",
        "goals": [{"id": "g-test-r01", "claimed_at": claimed_at.isoformat()}],
    }])
    fake.set_team_row({"goal_id": "g-test-r01", "phase": "4"})
    fake.responses["release_goal_status"] = "completed"

    summary = _run_main(mod, ["--apply", "--stale-minutes", "5"], capsys)

    assert summary["status_changed_after_scan"] == 1
    assert summary["kept"] == 0
    assert summary["released"] == 0
    record = summary["stranded"][0]
    assert record["verdict"] == "status-changed-after-scan", record
    rel = record["release_result"]
    assert rel["status_changed"] is True, record
    assert rel["scanned_status"] == "in-progress", record  # main() passed it
    assert rel["status_after_release"] == "completed", record
    # One write, the release; no status write follows it.
    assert len([c for c in fake.calls
                if c["path"] == "/v1/aspirations/release"]) == 1
    assert [c for c in fake.calls
            if c["path"] == "/v1/aspirations/update-goal"] == []
    # A status change is not a release. A world release announces on the board
    # and clears the holder's team-state row (test_apply_releases_stranded,
    # test_world_release_announces_on_the_board); this does neither.
    assert [c for c in fake.calls if c["path"] == "/v1/board/post"] == []
    assert fake.team_row.get("in_flight", {}).get("goal_id") == "g-test-r01"


def test_main_counts_a_no_claim_goal_whose_status_changed(tmp_agent, monkeypatch, capsys):
    """No-claim path: the daemon refuses the flip, because the status changed
    after the scan. World source, so the no-board-post check has teeth: a world
    no-claim flip that lands announces
    (test_world_no_claim_flip_announces_as_informational)."""
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    last_modified = (dt.datetime.now() - dt.timedelta(minutes=30)).replace(microsecond=0)
    fake.set_query_response([])
    fake.set_active_aspirations([{
        "id": "asp-test",
        "goals": [_no_claim_goal("g-test-r02", last_modified.isoformat())],
    }], source="world")
    fake.set_all_agent_status({})  # nobody has it in flight
    seen = _refuse_status_writes(fake, "g-test-r02")

    summary = _run_main(mod, ["--apply", "--stale-minutes", "5"], capsys)

    assert summary["status_changed_after_scan"] == 1
    assert summary["kept"] == 0
    assert summary["released"] == 0
    record = [r for r in summary["stranded"] if r.get("shape") == "no-claim"][0]
    assert record["verdict"] == "status-changed-after-scan", record
    res = record["flip_result"]
    assert res["status_changed"] is True, record
    assert res["scanned_status"] == "in-progress", record
    assert "refusing to write status on g-test-r02" in res["detail"], record
    assert [s["query"]["source"] for s in seen] == ["world"]
    assert [s["headers"].get(HEADER) for s in seen] == [_sha("in-progress")]
    assert [c for c in fake.calls if c["path"] == "/v1/board/post"] == []


def test_main_still_keeps_a_flip_that_failed_for_another_reason(tmp_agent, monkeypatch, capsys):
    """Control: only the daemon's precondition refusal is counted as a status
    change. Any other failed flip stays release-failed and kept, as before."""
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    last_modified = (dt.datetime.now() - dt.timedelta(minutes=30)).replace(microsecond=0)
    fake.set_query_response([])
    fake.set_active_aspirations([{
        "id": "asp-test",
        "goals": [_no_claim_goal("g-test-r03", last_modified.isoformat())],
    }], source="world")
    fake.set_all_agent_status({})
    fake.responses["update_goal_fail"] = True

    summary = _run_main(mod, ["--apply", "--stale-minutes", "5"], capsys)

    assert summary["kept"] == 1
    assert summary["status_changed_after_scan"] == 0
    record = [r for r in summary["stranded"] if r.get("shape") == "no-claim"][0]
    assert record["verdict"] == "release-failed", record


@pytest.mark.parametrize("answer", [None, "in-progress"])
def test_a_release_not_known_to_have_returned_the_goal_is_kept(
        answer, tmp_agent, monkeypatch, capsys):
    """Control: a release answer with no goal status, or one that still reads
    the scanned status (a daemon older than g-306-260), is neither a status
    change nor a release. It stays release-failed and kept, as any failed
    release does, and nothing is written after it."""
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    claimed_at = (dt.datetime.now() - dt.timedelta(minutes=30)).replace(microsecond=0)
    fake.set_query_response([{
        "goal_id": "g-test-r05", "asp_id": "asp-test", "source": "world",
        "title": "Answer without pending", "status": "in-progress",
    }])
    fake.set_active_aspirations([{
        "id": "asp-test",
        "goals": [{"id": "g-test-r05", "claimed_at": claimed_at.isoformat()}],
    }])
    fake.responses["release_goal_status"] = answer

    summary = _run_main(mod, ["--apply", "--stale-minutes", "5"], capsys)

    assert summary["kept"] == 1
    assert summary["released"] == 0
    assert summary["status_changed_after_scan"] == 0
    record = summary["stranded"][0]
    assert record["verdict"] == "release-failed", record
    assert ("not known to be back in the pool"
            in record["release_result"]["error"]), record
    assert [c for c in fake.calls
            if c["path"] == "/v1/aspirations/update-goal"] == []
    assert [c for c in fake.calls if c["path"] == "/v1/board/post"] == []


def test_the_status_change_counter_is_published_on_every_run(tmp_agent, monkeypatch, capsys):
    """A reader must tell 'no status changes' from 'not counted', so the key
    is present at 0 on a run with nothing to release."""
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    fake.set_query_response([])

    summary = _run_main(mod, [], capsys)

    assert summary["status_changed_after_scan"] == 0


def test_a_flip_the_daemon_did_not_confirm_is_flagged(tmp_agent, monkeypatch, capsys):
    """A daemon that predates the field precondition ignores the header and
    answers 200 with no echo (guard-5505). The flip stands, since it is the
    old unconditional write, but the record and stderr say it was unconfirmed
    (rb-11604). The shared fake's update-goal route is that old daemon: it
    echoes nothing. The flip control above shows a real daemon's echo is read."""
    agent_name, agent_dir, diary = tmp_agent
    mod, fake = _import_and_patch_rt(monkeypatch)
    _patch_agent_dir(monkeypatch, mod, agent_dir)
    _patch_no_bg(monkeypatch, mod)
    last_modified = (dt.datetime.now() - dt.timedelta(minutes=30)).replace(microsecond=0)
    fake.set_query_response([])
    fake.set_active_aspirations([{
        "id": "asp-test",
        "goals": [_no_claim_goal("g-test-r04", last_modified.isoformat())],
    }], source="world")
    fake.set_all_agent_status({})

    # NOT _run_main: it drains stderr, and the warning under test is on stderr.
    old_argv = sys.argv
    sys.argv = ["stranded-claim-sweep.py", "--apply", "--stale-minutes", "5"]
    try:
        assert mod.main() == 0
    finally:
        sys.argv = old_argv
    captured = capsys.readouterr()
    summary = json.loads(captured.out)

    assert summary["released"] == 1
    assert summary["status_changed_after_scan"] == 0
    record = [r for r in summary["stranded"] if r.get("shape") == "no-claim"][0]
    assert record["verdict"] == "released", record
    assert record["flip_result"]["precondition_unconfirmed"] is True, record
    assert "PRECONDITION-UNCONFIRMED g-test-r04" in captured.err
