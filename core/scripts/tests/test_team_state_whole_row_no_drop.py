"""A whole-row agent_status.<name> set may add and change fields, never delete one.

`team-state-update.sh --field agent_status.<name> --value <object>` REPLACES the
stored row. The row is written by every session of the agent (each body row under
`in_flight_bodies` by its own session), so an empty or partial value deletes what
it leaves out, and the success message is the same as for an edit. On 2026-11-21
one hand-run `--value '{}'` replaced a 22-field row holding 16 body rows with the
two stamp fields; the stranded-claim sweep then released 7 live claims whose rows
were gone. The check lives once in `_team_state` and both writers call it.

Covers:
  - the predicate: an empty value drops every stored field; a superset or an edit
    drops none; a missing body row counts; a mapping replaced by a scalar drops
    its keys; a stored None, the two stamp fields and an absent row never count
  - the refusal text names fields with session ids cut to 8 characters
  - CLI subprocess: `{}` is refused and the shard stays byte-identical; a superset
    whole-row set still writes
  - both the CLI and the daemon call the shared check and neither copies it
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import yaml  # noqa: E402

from _team_state import (  # noqa: E402
    RowWriteWouldDropData,
    row_path,
    whole_row_dropped_paths,
)

SID_A = "a1b2c3d4" + "e" * 24
SID_B = "f9e8d7c6" + "0" * 24


def _stored():
    """A row shaped like a live one: body rows, a list, a mapping, a null, stamps."""
    return {
        "last_active": "2026-11-21T18:32:31",
        "beliefs": [{"id": "bel-1", "claim": "x"}],
        "last_handoff": {"at": "2026-11-21T10:00:00", "to": "bravo"},
        "in_flight": None,
        "in_flight_bodies": {
            SID_A: {"goal_id": "g-1-01", "claimed_at": "2026-11-21T17:43:49", "phase": "4"},
            SID_B: {"goal_id": "g-1-02", "claimed_at": "2026-11-21T15:34:21", "phase": "4"},
        },
        "row_updated": "2026-11-21T18:32:31",
        "row_updated_by": "bravo",
    }


# --- the predicate --------------------------------------------------------------

def test_empty_value_drops_every_stored_field():
    assert sorted(whole_row_dropped_paths(_stored(), {})) == [
        "beliefs", "in_flight_bodies", "last_active", "last_handoff"]


def test_superset_and_edits_drop_nothing():
    new = _stored()
    new["last_active"] = "2026-11-21T19:00:00"           # an edit
    new["in_flight_bodies"][SID_A]["phase"] = "5"         # a nested edit
    new["current_focus"] = "asp-1: x"                     # an addition
    del new["row_updated"]                                # stamps are rewritten anyway
    assert whole_row_dropped_paths(_stored(), new) == []


def test_a_missing_body_row_counts():
    """A value read before another session claimed would miss that session's row."""
    new = _stored()
    del new["in_flight_bodies"][SID_B]
    assert whole_row_dropped_paths(_stored(), new) == [f"in_flight_bodies.{SID_B}"]


def test_mapping_replaced_by_scalar_drops_its_keys():
    new = _stored()
    new["last_handoff"] = "none"
    assert sorted(whole_row_dropped_paths(_stored(), new)) == [
        "last_handoff.at", "last_handoff.to"]


def test_absent_or_empty_stored_row_drops_nothing():
    for stored in (None, {}, "not-a-row", [1, 2]):
        assert whole_row_dropped_paths(stored, {}) == []


def test_refusal_text_cuts_session_ids_to_eight_characters():
    msg = str(RowWriteWouldDropData(whole_row_dropped_paths(_stored(), {"beliefs": []})))
    assert msg.startswith("refused: a whole-row set")
    assert "3 of its fields" in msg
    many = RowWriteWouldDropData([f"in_flight_bodies.{SID_A}"] + [f"k{i}" for i in range(8)])
    assert f"in_flight_bodies.{SID_A[:8]}" in str(many)
    assert SID_A not in str(many)
    assert "and 3 more" in str(many)


# --- CLI (isolated tmp world, never the live store) ----------------------------

def _cli(world, *args):
    env = dict(os.environ)
    env["MIND_WORLD"] = str(world)
    env["MIND_AGENT"] = "bravo"
    env["STORAGE_BACKEND"] = "local"          # guard-955
    return subprocess.run(
        [sys.executable, str(CORE_SCRIPTS / "team-state.py"), "update", *args],
        capture_output=True, text=True, env=env, cwd=str(CORE_SCRIPTS.parent.parent))


def _seed(world):
    p = row_path(world, "bravo")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(_stored(), sort_keys=False), encoding="utf-8")
    return p


def test_cli_refuses_an_empty_whole_row_and_leaves_the_shard_byte_identical():
    with tempfile.TemporaryDirectory() as d:
        world = Path(d)
        p = _seed(world)
        before = p.read_bytes()
        r = _cli(world, "--field", "agent_status.bravo", "--value", "{}")
        assert r.returncode != 0
        assert "refused: a whole-row set" in r.stderr
        assert p.read_bytes() == before


def test_cli_whole_row_superset_still_writes():
    with tempfile.TemporaryDirectory() as d:
        world = Path(d)
        p = _seed(world)
        new = _stored()
        new["current_focus"] = "asp-1: x"
        import json
        r = _cli(world, "--field", "agent_status.bravo", "--value", json.dumps(new))
        assert r.returncode == 0, r.stderr
        after = yaml.safe_load(p.read_text(encoding="utf-8"))
        assert after["current_focus"] == "asp-1: x"
        assert set(after["in_flight_bodies"]) == {SID_A, SID_B}


# --- one check, both writers (guard-742) ----------------------------------------

def test_cli_and_daemon_share_the_check():
    cli = (CORE_SCRIPTS / "team-state.py").read_text(encoding="utf-8")
    daemon = (CORE_SCRIPTS.parent.parent / "mind_api" / "src" / "world"
              / "team_state_write.py").read_text(encoding="utf-8")
    for src, who in ((cli, "CLI"), (daemon, "daemon")):
        assert "whole_row_dropped_paths(row, parsed)" in src, f"{who} lost the check"
        assert "def whole_row_dropped_paths" not in src, f"{who} copied the check"
