"""GET /v1/pipeline/read?resolved_since=<ISO> — one window read for the completion report.

The completion report's Phase 2 Step 4 used to fetch `stage=resolved` and
`stage=archived` (the whole archive file, every record in full) and have the
model filter the union by resolved_at. This selector answers the same question
over the same union, server-side, with the window rule the completion digest
uses (core/scripts/_hyp_window.place). These tests pin the three things the
hand filter had to get right: the UNION (a record archived inside the window
still counts), live-wins dedup, and the date-only fallback that is counted apart
rather than folded into either side. The wrapper test pins the arg shape the
skill emits (`pipeline-read.sh --resolved-since <ts>`), not a tidied query.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SINCE = "2026-08-16T14:30:00"  # a window that opens mid-day


def _get(port: int, query: dict):
    qs = urllib.parse.urlencode(query)
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/pipeline/read?{qs}", method="GET")
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _rec(rid, stage, outcome="", **kw):
    r = {"id": rid, "stage": stage, "title": f"title of {rid}", "hypothesis": f"h {rid}"}
    if outcome:
        r["outcome"] = outcome
    r.update(kw)
    return r


LIVE = [
    _rec("live-in-confirmed", "resolved", "CONFIRMED", resolved_at="2026-08-16T15:00:00"),
    _rec("live-out", "resolved", "CORRECTED", resolved_at="2026-08-16T14:29:59",
         outcome_date="2026-08-16"),
    # date-only fallback on since's own day: the window cannot place it
    _rec("live-unplaceable", "resolved", "CORRECTED", outcome_date="2026-08-16"),
    # date-only fallback on a later day: placed inside by outcome_date
    _rec("live-by-date", "resolved", "CONFIRMED", outcome_date="2026-08-17"),
    _rec("live-active", "active"),
    # an archived tombstone kept in live: the live copy wins the dedup
    _rec("both-archived", "archived", "CORRECTED", resolved_at="2026-08-16T20:00:00"),
    # live says the record is no longer resolved: the fresher stage excludes it
    _rec("both-reopened", "discovered"),
    _rec("live-no-outcome", "resolved"),
]
ARCHIVE = [
    _rec("archive-in", "archived", "EXPIRED", resolved_at="2026-08-17T09:00:00"),
    _rec("archive-old", "archived", "CONFIRMED", resolved_at="2026-07-01T09:00:00"),
    _rec("both-archived", "archived", "CONFIRMED", resolved_at="2026-07-01T09:00:00"),
    _rec("both-reopened", "archived", "CONFIRMED", resolved_at="2026-08-16T16:00:00"),
]


@pytest.fixture
def seeded(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    world.mkdir(parents=True, exist_ok=True)
    (world / "pipeline.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in LIVE), encoding="utf-8")
    (world / "pipeline-archive.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in ARCHIVE), encoding="utf-8")
    return project_root, port


def test_window_over_the_union_with_live_wins(seeded):
    _, port = seeded
    status, body = _get(port, {"resolved_since": SINCE})
    assert status == 200, body[:300]
    data = json.loads(body)
    ids = [r["id"] for r in data["records"]]
    assert sorted(ids) == sorted(
        ["live-in-confirmed", "live-by-date", "both-archived", "archive-in"]), ids
    by_id = {r["id"]: r for r in data["records"]}
    # live copy won: its outcome and clock, not the archive's
    assert by_id["both-archived"]["outcome"] == "CORRECTED"
    assert by_id["live-by-date"]["placed_by"] == "outcome_date"
    assert by_id["live-in-confirmed"]["placed_by"] == "resolved_at"
    c = data["counts"]
    assert c["in_window"] == 4
    assert c["by_outcome"] == {"CONFIRMED": 2, "CORRECTED": 1, "EXPIRED": 1}
    assert c["scoreable"] == 3
    assert c["still_in_resolved_stage"] == 2
    assert c["placed_by"] == {"resolved_at": 3, "outcome_date": 1}
    assert c["unplaceable"] == 1 and c["unplaceable_by_outcome"] == {"CORRECTED": 1}
    assert c["skipped_without_outcome"] == 1
    assert data["since"] == SINCE


def test_rows_are_compact(seeded):
    """The point of the selector: the report gets rows, not whole records."""
    _, port = seeded
    _, body = _get(port, {"resolved_since": SINCE})
    for row in json.loads(body)["records"]:
        assert set(row) == {"id", "stage", "outcome", "resolved_at",
                            "outcome_date", "placed_by", "title"}


def test_date_only_since_compares_dates_exactly(seeded):
    """With a date-only since the window opens at midnight, so a same-day
    outcome_date is inside, not unplaceable."""
    _, port = seeded
    _, body = _get(port, {"resolved_since": "2026-08-16"})
    data = json.loads(body)
    ids = {r["id"] for r in data["records"]}
    assert "live-unplaceable" in ids and "live-out" in ids
    assert data["counts"]["unplaceable"] == 0


def test_invalid_since_is_refused(seeded):
    _, port = seeded
    status, body = _get(port, {"resolved_since": "last tuesday"})
    assert status == 400 and "invalid_since" in body


def test_does_not_compose_with_another_selector(seeded):
    _, port = seeded
    status, body = _get(port, {"resolved_since": SINCE, "stage": "resolved"})
    assert status == 400 and "ambiguous_selectors" in body


def test_wrapper_emits_the_selector(seeded):
    project_root, _ = seeded
    env = os.environ.copy()
    env["MSYS_NO_PATHCONV"] = "1"
    env["RT_DIR"] = str(project_root / "mind_api" / "state")
    env["MIND_AGENT"] = "alpha"
    env["MIND_RUNTIME_DISABLE_SPAWN"] = "1"
    script = REPO_ROOT / "core" / "scripts" / "pipeline-read.sh"
    r = subprocess.run([shutil.which("bash") or "bash", script.as_posix(),
                        "--resolved-since", SINCE],
                       capture_output=True, text=True, timeout=15, env=env)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["counts"]["in_window"] == 4
