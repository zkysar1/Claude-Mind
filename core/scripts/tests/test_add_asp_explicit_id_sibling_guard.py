"""test_add_asp_explicit_id_sibling_guard.py — regression for  Part B.

The daemon add endpoint's auto-mint path scans sibling stores (world + every
agent queue) because "the world file and each agent file allocate from one id
space" (g-003-04 lineage, 2026-08-28 asp-002 double-mint). But an EXPLICIT id
(transplant/migration caller) bypassed that scan: the in-lock duplicate check
only read the target queue's live file, so a caller could land asp-100 in the
agent queue while the world queue already held asp-100. The selector keys on
the asp number alone (all_aspirations = world + own-agent), so two aspirations
behind one name would aggregate.

guard-815: "uniqueness-check any caller-supplied id at the write path before
honoring it." This test pins the explicit-id sibling check added at
aspirations_write.py add endpoint (~L12513).

Three contracts:
  1. An explicit asp id that collides with a SIBLING store is refused (400,
     duplicate_id naming the sibling).
  2. An explicit asp id that does NOT collide is preserved (200).
  3. The auto-mint path still works (regression guard): omitting id mints a
     fresh number that clears all sibling stores.

Pattern: DaemonFixture + direct HTTP POST (mirrors
test_add_goal_id_uniqueness_guard.py).
"""

from __future__ import annotations

import json
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _daemon_fixture import DaemonFixture  # noqa: E402


def _make_world(tmp: Path) -> tuple[Path, Path]:
    """Tempdir world with asp-100 in the WORLD queue; agent queue empty."""
    world = tmp / "world"
    world.mkdir()

    asp = {
        "id": "asp-100",
        "title": "World-side aspiration",
        "motivation": "Test explicit-id sibling guard",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-05-01T00:00:00",
        "goals": [],
    }
    with open(world / "aspirations.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps(asp, ensure_ascii=False) + "\n")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")

    agent_dir = tmp / "alpha"
    agent_dir.mkdir()
    (agent_dir / "session").mkdir()
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world, agent_dir


def _add_asp(port: int, body: dict, source: str = "agent",
             agent: str = "alpha") -> tuple[int, str]:
    """POST a full aspiration to the daemon add endpoint."""
    url = f"http://127.0.0.1:{port}/v1/aspirations/add?source={source}"
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _read_asp_ids(path: Path) -> list[str]:
    """Read aspiration ids from a JSONL store."""
    out: list[str] = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if isinstance(rec, dict) and rec.get("id"):
            out.append(str(rec["id"]))
    return out


def test_explicit_id_colliding_with_sibling_is_refused():
    """An explicit asp id that already exists in the WORLD queue must be
    refused when filing into the AGENT queue (the sibling blind spot)."""
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            body = {
                "id": "asp-100",  # collides with the world-side asp-100
                "title": "Agent-side collision attempt",
                "motivation": "Explicit id crossing the queue boundary",
                "scope": "project",
                "priority": "HIGH",
                "status": "active",
                "created": "2026-05-02T00:00:00",
                "goals": [],
            }
            status, out = _add_asp(df.port, body, source="agent")
            assert status == 400, (
                f"explicit-id sibling collision must be refused; "
                f"got status={status}, body={out!r}")
            assert "duplicate_id" in out or "sibling" in out.lower(), (
                f"error must name the sibling store; body={out!r}")

            # The agent queue must NOT have the record.
            agent_ids = _read_asp_ids(agent_dir / "aspirations.jsonl")
            assert "asp-100" not in agent_ids, (
                f"agent queue must not hold the collided id; got {agent_ids}")


def test_explicit_id_not_colliding_is_preserved():
    """An explicit asp id that does NOT collide in any sibling is kept."""
    with tempfile.TemporaryDirectory() as tmpd:
        world, _agent_dir = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            body = {
                "id": "asp-200",  # fresh, no collision
                "title": "Agent-side fresh explicit id",
                "motivation": "Explicit id within the shared space",
                "scope": "project",
                "priority": "MEDIUM",
                "status": "active",
                "created": "2026-05-02T00:00:00",
                "goals": [],
            }
            status, out = _add_asp(df.port, body, source="agent")
            assert status == 200, (
                f"non-colliding explicit id must be preserved; "
                f"got status={status}, body={out!r}")

            # DaemonFixture creates agents/alpha/ under its temp project root
            fixture_agent_dir = df.project_root / "agents" / "alpha"
            agent_ids = _read_asp_ids(fixture_agent_dir / "aspirations.jsonl")
            assert "asp-200" in agent_ids, (
                f"agent queue must hold the fresh explicit id; got {agent_ids}")


def test_auto_mint_still_clears_siblings():
    """Omitting id still auto-mints a number that clears all sibling stores
    (regression guard for the existing g-003-04 sibling-scan path)."""
    with tempfile.TemporaryDirectory() as tmpd:
        world, _agent_dir = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            body = {
                # no "id" field — auto-mint
                "title": "Auto-minted agent aspiration",
                "motivation": "Verify sibling-aware mint still works",
                "scope": "project",
                "priority": "MEDIUM",
                "status": "active",
                "created": "2026-05-02T00:00:00",
                "goals": [],
            }
            status, out = _add_asp(df.port, body, source="agent")
            assert status == 200, (
                f"auto-mint must succeed; got status={status}, body={out!r}")
            # The response should carry the allocated id.
            resp = json.loads(out)
            asp_id = resp.get("aspiration_id") or resp.get("id_allocated")
            assert asp_id is not None, (
                f"response must name the allocated id; body={out!r}")
            # It must not be asp-100 (the world-side number).
            assert asp_id != "asp-100", (
                f"auto-mint must clear the sibling store; got {asp_id}")

            # DaemonFixture creates agents/alpha/ under its temp project root
            fixture_agent_dir = df.project_root / "agents" / "alpha"
            agent_ids = _read_asp_ids(fixture_agent_dir / "aspirations.jsonl")
            assert asp_id in agent_ids, (
                f"agent queue must hold the minted id; got {agent_ids}")


if __name__ == "__main__":
    test_explicit_id_colliding_with_sibling_is_refused()
    test_explicit_id_not_colliding_is_preserved()
    test_auto_mint_still_clears_siblings()
    print("ok")