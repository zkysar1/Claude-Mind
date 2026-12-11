"""Firing rows for the aspiration-supply CLOSURE gate ().

g-393-14 read zero firing rows for this gate over 2026-11-09..2026-12-09, called that a
logging defect, and used 389 completed GOALS as its positive control. The measured cause is
different. The gate fires on ASPIRATION completions, never on goal completions: that window
holds 4 of them (all in the world archive, none in any of the 8 agent archives), none
carries supply_evidence.needle, and evaluate_close() returned early for a needle-less
record without a log call. Its whole live traffic left no row, which reads as a dead gate
(rb-782, guard-502).

Every test reads the rows back from the store. Under pytest the firing log is a no-op
unless GATE_LOG_ALLOW_PYTEST is set, and then it writes only below the temp root
(g-248-102, g-115-13537), so each test points meta_dir at tmp_path.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "core" / "scripts"))

import _gate_log  # noqa: E402
from gates import aspiration_supply as gate  # noqa: E402

GATE_ID = "aspiration-supply-close-gate"
NEEDLE = "weekly ranked digest of open items backed by documented evidence per item"
GOOD_STATEMENT = ("Every week the operator now receives a ranked digest of the open items, each one "
                  "backed by the documented evidence for that item.")
ARTIFACT = "reports/weekly-digest.md"


@pytest.fixture(autouse=True)
def _firing_log_on(monkeypatch):
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    # guard-955: a direct append into the tmp meta dir, never the own-cloud spool
    monkeypatch.setenv("STORAGE_BACKEND", "local")


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    (w / "reports").mkdir(parents=True)
    (w / ARTIFACT).write_text("# Weekly digest\n", encoding="utf-8")
    return w


@pytest.fixture
def meta(tmp_path):
    m = tmp_path / "meta"
    m.mkdir()
    return m


def _asp(needle=True):
    asp = {
        "id": "asp-025", "title": "Open-item digest while the feed is blocked",
        "origin_signal": "all_blocked_gap", "status": "active", "scope": "sprint",
        "motivation": "Build the digest of open items for the operator.",
        "goals": [{"id": "g-025-01", "title": "Compile the open items", "status": "completed"}],
    }
    if needle:
        asp["supply_evidence"] = {"gap": "No ranked list of open items exists for the operator.",
                                  "needle": NEEDLE, "needle_by": "2026-09-14"}
    return asp


def _close(asp, world, meta, **kw):
    kw.setdefault("world_dir", world)
    kw.setdefault("project_root", world.parent)
    kw.setdefault("meta_dir", meta)
    kw.setdefault("agent_name", "alpha")
    return gate.evaluate_close(asp, **kw)


def _rows(meta):
    out = []
    for path in _gate_log.firings_paths(meta):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if r.get("gate_id") == GATE_ID:
                    out.append(r)
    return out


def test_a_needle_less_close_leaves_one_noop_row(world, meta):
    asp = _asp(needle=False)
    result = _close(asp, world, meta)
    assert result["gated"] is False and result["would_block"] is False
    rows = _rows(meta)
    assert len(rows) == 1, rows
    row = rows[0]
    assert (row["decision"], row["agent"]) == ("noop", "alpha")
    assert row["extra"] == {"gated": False, "decision_path": "no_needle"}
    assert row["payload_hash"] == _gate_log._hash_payload(f"{asp['id']} {asp['title']}"[:120])


def test_a_disabled_gate_leaves_a_noop_row_naming_its_own_path(world, meta):
    _close(_asp(), world, meta, config={"enabled": False})
    [row] = _rows(meta)
    assert row["decision"] == "noop" and row["extra"]["decision_path"] == "disabled"


def test_each_decision_the_close_path_makes_leaves_exactly_one_row(world, meta):
    _close(_asp(needle=False), world, meta)
    _close(_asp(), world, meta)
    _close(_asp(), world, meta, override_close="owner directed this close")
    _close(_asp(), world, meta, satisfaction={"statement": GOOD_STATEMENT, "artifacts": [ARTIFACT]})
    rows = _rows(meta)
    assert [r["decision"] for r in rows] == ["noop", "block", "override", "pass"], rows
    assert rows[1]["trigger_matched"] == "needle_unaddressed"
    assert rows[2]["override_reason"] == "owner directed this close"
    assert all(r["agent"] == "alpha" for r in rows)


def test_logging_changes_no_decision(world, meta, monkeypatch):
    """Outcome 4: only the logging is new. The same calls return the same dicts with the
    firing log on and with it off, and the off run writes nothing (the control)."""
    good = {"statement": GOOD_STATEMENT, "artifacts": [ARTIFACT]}
    shapes = [
        lambda: _close(_asp(needle=False), world, meta),
        lambda: _close(_asp(), world, meta),
        lambda: _close(_asp(), world, meta, override_close="why"),
        lambda: _close(_asp(), world, meta, satisfaction=good),
        lambda: _close(_asp(), world, meta, config={"enabled": False}),
    ]
    on = [shape() for shape in shapes]
    assert len(_rows(meta)) == len(shapes)
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST")
    off = [shape() for shape in shapes]
    assert len(_rows(meta)) == len(shapes), "the off run must write nothing"
    assert on == off
