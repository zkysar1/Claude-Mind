"""test_aspirations_query_stranded_archive.py —  regression test.

THE DEFECT THIS PINS. When `aspirations-query.sh --goal-field id <gid> --full`
runs and the live scan returns empty, Step 1 calls `_archive_scan()`. If the
goal is found in `aspirations-archive.jsonl` with `stranded_on_retire: true`
and a non-completed status (usually "skipped"), and the eviction census holds
that id under `evicted_ids.completed`, the archived row is only OLDER — the
census recorded a later completion. Before g-115-16664, the endpoint returned
the stale archived row (status: skipped, disposition: archived), shadowing the
census's authoritative terminal status. The fix falls through to Step 2 (the
census tombstone) which returns {disposition: evicted, terminal_status:
completed}.

Contract pinned here:
  1. A stranded archive row + census "completed" → answer is the CENSUS
     tombstone ({disposition: evicted, terminal_status: completed}), NOT the
     stale archive row. This is the load-bearing assertion — a pre-fix
     implementation returns the archive row here.
  2. A stranded archive row + census "skipped" → answer is the ARCHIVE row
     (census says the same thing; no override). Positive control.
  3. A stranded archive row + NO census → answer is the ARCHIVE row (no
     tombstone, archive is the only copy). Negative control.
  4. A non-stranded archive row → answer is the ARCHIVE row regardless of
     census. Positive control (the stranded check is specific to the
     stranded_on_retire marker).

Live-daemon safe (guard-672): uses the in-process DaemonFixture against a temp
world (ephemeral OS port, temp mind_api/state/) - never touches the live daemon
or world directory. Run this file standalone, not the full suite, while a live
daemon serves agents.
"""
from __future__ import annotations

import json
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _daemon_fixture import DaemonFixture  # noqa: E402


def _seed_world(tmp: Path, *, archived_status: str = "skipped",
                stranded: bool = True, census_completed: bool = True,
                include_census: bool = True) -> Path:
    """Seed a minimal world for the stranded-archive test.

    Parameters control the four test scenarios:
      archived_status: status on the archived goal row (default "skipped").
      stranded: whether the archived goal carries stranded_on_retire (default True).
      census_completed: whether the census evicted_ids has the goal under "completed"
                        (default True; ignored when include_census=False).
      include_census: whether the aspiration record carries archived_census at all
                      (default True; False = negative control).
    """
    world = tmp / "world"
    (world / "knowledge" / "tree").mkdir(parents=True, exist_ok=True)
    (world / "knowledge" / "tree" / "_tree.yaml").write_text(
        "nodes: {}\n", encoding="utf-8")

    goal_id = "g-strand-001"
    decoy_id = "g-strand-000"
    asp_id = "asp-strand"

    # Live store: aspiration carrying ONE unrelated decoy goal. The decoy is
    # load-bearing, not filler: the live scan must see a goal whose record
    # CARRIES the "id" key (field_key_seen), or the endpoint takes the
    # field-validation early-return (: "a store with zero goal
    # records cannot validate a field name") and answers [] BEFORE the
    # archive/census path ever runs. The decoy never matches the filter, so
    # `results` stays empty and the identity-lookup-empty path is reached —
    # exactly the production shape (a live store full of other goals, the
    # target absent).
    asp = {"id": asp_id, "title": "stranded-archive test asp", "status": "active",
           "goals": [{"id": decoy_id, "title": "decoy — keeps field_key_seen true",
                      "status": "pending"}]}
    if include_census:
        census: dict = {}
        if census_completed:
            census["evicted_ids"] = {"completed": [goal_id]}
        else:
            census["evicted_ids"] = {"skipped": [goal_id]}
        asp["archived_census"] = census
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp) + "\n", encoding="utf-8")

    # Archive store: the goal row with stranded_on_retire and the given status.
    archived_goal: dict = {
        "id": goal_id,
        "title": "a goal that was stranded at retire time",
        "status": archived_status,
    }
    if stranded:
        archived_goal["stranded_on_retire"] = True
    arch_asp = {"id": asp_id, "title": asp_id, "goals": [archived_goal]}
    (world / "aspirations-archive.jsonl").write_text(
        json.dumps(arch_asp) + "\n", encoding="utf-8")

    return world


def _http_get(port: int, path: str, agent: str = "alpha"):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={"X-Mind-Agent": agent},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, resp.read().decode("utf-8")


def _query_id(port, goal_id: str = "g-strand-001"):
    """GET the goal-by-id query."""
    params = {"goal_field_name": "id", "goal_field_value": goal_id}
    q = urllib.parse.urlencode(params)
    status, body = _http_get(port, f"/v1/aspirations/query?{q}")
    assert status == 200, f"expected HTTP 200, got {status}: {body[:200]}"
    data = json.loads(body)
    assert isinstance(data, list), f"expected list, got {type(data)}: {body[:200]}"
    return data


# ---------------------------------------------------------------------------
# LOAD-BEARING: the only assertion a pre-fix implementation fails
# ---------------------------------------------------------------------------

def test_stranded_archive_census_completed_returns_tombstone():
    """Stranded archive + census completed → census tombstone, NOT archive row.

    A pre-fix implementation returns the archive row (status: skipped,
    disposition: archived) here. The fix falls through to Step 2 and returns
    the census tombstone ({disposition: evicted, terminal_status: completed}).
    """
    with tempfile.TemporaryDirectory(prefix="q-strand-") as tmpd:
        world = _seed_world(Path(tmpd), archived_status="skipped",
                            stranded=True, census_completed=True)
        with DaemonFixture(world) as df:
            results = _query_id(df.port)
    assert len(results) == 1, f"expected 1 result, got {len(results)}: {results}"
    row = results[0]
    assert row.get("disposition") == "evicted", (
        f"stranded archive + census completed must return census tombstone, "
        f"got disposition={row.get('disposition')!r} (pre-fix returns 'archived'); "
        f"full row: {row}")
    assert row.get("terminal_status") == "completed", (
        f"census tombstone must carry terminal_status=completed, got "
        f"{row.get('terminal_status')!r}")
    assert row.get("goal_id") == "g-strand-001", row


# ---------------------------------------------------------------------------
# POSITIVE CONTROLS: pre-fix implementation passes these too
# ---------------------------------------------------------------------------

def test_stranded_archive_census_skipped_returns_archive_row():
    """Stranded archive + census skipped → archive row (census agrees, no override).

    The stranded check only fires when the census says "completed". When it
    says "skipped", the archived row is the correct answer.
    """
    with tempfile.TemporaryDirectory(prefix="q-strand-skip-") as tmpd:
        world = _seed_world(Path(tmpd), archived_status="skipped",
                            stranded=True, census_completed=False)
        with DaemonFixture(world) as df:
            results = _query_id(df.port)
    assert len(results) == 1, f"expected 1 result, got {len(results)}: {results}"
    row = results[0]
    assert row.get("disposition") == "archived", (
        f"stranded archive + census skipped must return archive row, "
        f"got disposition={row.get('disposition')!r}")
    assert row.get("status") == "skipped", row


def test_stranded_archive_no_census_returns_archive_row():
    """Stranded archive + NO census → archive row (no tombstone to consult).

    Without archived_census on the aspiration, there is nothing to override
    the archive row. This is the honest-unknown fallback at work: the archive
    is the only copy the endpoint can see.
    """
    with tempfile.TemporaryDirectory(prefix="q-strand-noc-") as tmpd:
        world = _seed_world(Path(tmpd), archived_status="skipped",
                            stranded=True, include_census=False)
        with DaemonFixture(world) as df:
            results = _query_id(df.port)
    assert len(results) == 1, f"expected 1 result, got {len(results)}: {results}"
    row = results[0]
    assert row.get("disposition") == "archived", (
        f"stranded archive + no census must return archive row, "
        f"got disposition={row.get('disposition')!r}")


def test_non_stranded_archive_returns_archive_row():
    """Non-stranded archive → archive row regardless of census.

    The stranded check is specific to the stranded_on_retire marker. A normal
    archived goal (even if the census holds it) returns the archive row.
    """
    with tempfile.TemporaryDirectory(prefix="q-strand-nons-") as tmpd:
        world = _seed_world(Path(tmpd), archived_status="completed",
                            stranded=False, census_completed=True)
        with DaemonFixture(world) as df:
            results = _query_id(df.port)
    assert len(results) == 1, f"expected 1 result, got {len(results)}: {results}"
    row = results[0]
    assert row.get("disposition") == "archived", (
        f"non-stranded archive must return archive row, "
        f"got disposition={row.get('disposition')!r}")
    assert row.get("status") == "completed", row


if __name__ == "__main__":
    test_stranded_archive_census_completed_returns_tombstone()
    test_stranded_archive_census_skipped_returns_archive_row()
    test_stranded_archive_no_census_returns_archive_row()
    test_non_stranded_archive_returns_archive_row()
    print("PASS: g-115-16664 stranded-archive-does-not-outrank-census "
          "(4 tests: 1 load-bearing + 3 controls)")