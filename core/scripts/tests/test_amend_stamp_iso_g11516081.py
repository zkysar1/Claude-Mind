""": amendment-stamp fields accept only ISO 8601 timestamps.

The per-field recency tier (coordination_merge.py _ts_key) reads every value in
an amendment-stamp field as a timestamp. A prose value ("supersession note:
...") sorts ABOVE real timestamps (letters > digits in ASCII) and inverts
amendment order at cross-box merge. The stamp block in store.set_field never
runs for the stamp field itself (an explicit backfill stays authoritative),
which is exactly how prose got in.

These tests drive the REAL set_field handler in process against a temp world
seeded with a real guardrail record, so a refusal is the refusal production
would return. The refusal is pinned from both sides:

  - a non-ISO value (prose string, non-timestamp dict entry, list) is refused
    with 400 amend_stamp_not_iso and the record is left byte-identical;
  - a real ISO timestamp is still accepted (no false refusal on the legitimate
    backfill path).

Mutation-proof: without the fix in mind_api/src/endpoints/store.py, every
refusal case below is silently accepted and fails here.
"""

from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_ROOT = _SCRIPTS.parents[1]
for _p in (str(_SCRIPTS), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import storage_backend  # noqa: E402
from mind_api.src.endpoints import store as store_endpoints  # noqa: E402


GUARD_ID = "guard-16081"
ISO_NOW = "2026-12-18T10:00:00"


def _guard_rec(**extra) -> dict:
    rec = {"id": GUARD_ID, "category": "acme", "rule": "Ship gears in wooden crates.",
           "status": "active", "created": "2026-01-01T00:00:00", "source": "g-100-01",
           "trigger_condition": "when painting widgets", "tags": ["paint"],
           "title": "Crate gears", "severity": "HIGH"}
    rec.update(extra)
    return rec


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = tmp_path / "world"
    w.mkdir(parents=True)
    (w / "guardrails.jsonl").write_text(
        json.dumps(_guard_rec()) + "\n", encoding="utf-8")
    monkeypatch.setenv("WORLD_PATH", str(w))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    return w


def _read_rec(world: Path) -> dict:
    for line in (world / "guardrails.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            if rec.get("id") == GUARD_ID:
                return rec
    raise AssertionError("guardrail not found")


def _ctx(world: Path, field: str, value) -> SimpleNamespace:
    """A minimal _Ctx for store.set_field, mirroring the erase-sweep daemon
    stand-in: query + paths + agent header + body."""
    query = {"store": "guardrails", "id": GUARD_ID, "field": field,
             "value": json.dumps(value) if not isinstance(value, str) else value}
    return SimpleNamespace(
        query=query,
        paths=SimpleNamespace(world=world),
        headers={"x-mind-agent": "alpha"},
        body=b"",
    )


def _set_field(world: Path, field: str, value):
    return store_endpoints.set_field(_ctx(world, field, value))


# ---------------------------------------------------------------------------
# The refusal cases — each fails on the unfixed path (mutation-proof).
# ---------------------------------------------------------------------------

def test_prose_value_in_stamp_field_is_refused(world):
    before = _read_rec(world)
    resp = _set_field(world, "amended_fields", "supersession note: do this")
    assert resp.status == 400
    assert b"amend_stamp_not_iso" in resp.body
    assert _read_rec(world) == before, "a refused write must not touch the record"


def test_dict_entry_that_is_not_a_timestamp_is_refused(world):
    before = _read_rec(world)
    resp = _set_field(world, "amended_fields", {"rule": "2026-12-17T09:00:00",
                                                "severity": "prose here"})
    assert resp.status == 400
    assert b"amend_stamp_not_iso" in resp.body
    assert _read_rec(world) == before


def test_non_string_dict_entry_is_refused(world):
    before = _read_rec(world)
    resp = _set_field(world, "amended_fields", {"rule": 20261218})
    assert resp.status == 400
    assert b"amend_stamp_not_iso" in resp.body
    assert _read_rec(world) == before


def test_list_value_in_stamp_field_is_refused(world):
    """The census found guard-3982 holding a list ['rule'] where a stamp dict
    belongs. A list is not a timestamp."""
    before = _read_rec(world)
    resp = _set_field(world, "amended_fields", ["rule"])
    assert resp.status == 400
    assert b"amend_stamp_not_iso" in resp.body
    assert _read_rec(world) == before


# ---------------------------------------------------------------------------
# The legitimate path must still work — no false refusal.
# ---------------------------------------------------------------------------

def test_iso_timestamp_stamp_is_accepted(world):
    resp = _set_field(world, "amended_fields", {"rule": ISO_NOW})
    assert resp.status == 200, resp.body
    assert _read_rec(world)["amended_fields"]["rule"] == ISO_NOW


def test_iso_timestamp_without_time_is_accepted(world):
    resp = _set_field(world, "amended_fields", {"rule": "2026-12-18"})
    assert resp.status == 200, resp.body
    assert _read_rec(world)["amended_fields"]["rule"] == "2026-12-18"


def test_bare_iso_string_is_accepted(world):
    resp = _set_field(world, "amended_fields", ISO_NOW)
    assert resp.status == 200, resp.body
    assert _read_rec(world)["amended_fields"] == ISO_NOW

# ---------------------------------------------------------------------------
# A real date followed by anything else is not a timestamp. The first check
# matched only the date prefix, so prose after a date was accepted and sorted
# above the real stamps that share its date (RSI desk, 2026-12-18 8:09 AM).
# ---------------------------------------------------------------------------

_NOT_STAMPS = [
    "2026-12-18 supersession note: see g-1",
    "2026-12-18Tnote",
    "2026-12-18T10:00:00 plus prose",
    "9999-99-99",
    "2026-02-30T10:00:00",
    "2026-12-18T25:00:00",
]


@pytest.mark.parametrize("value", _NOT_STAMPS)
def test_date_prefix_with_trailing_text_in_dict_entry_is_refused(world, value):
    before = _read_rec(world)
    resp = _set_field(world, "amended_fields", {"rule": value})
    assert resp.status == 400, value
    assert b"amend_stamp_not_iso" in resp.body
    assert _read_rec(world) == before


@pytest.mark.parametrize("value", _NOT_STAMPS)
def test_date_prefix_with_trailing_text_as_bare_string_is_refused(world, value):
    before = _read_rec(world)
    resp = _set_field(world, "amended_fields", value)
    assert resp.status == 400, value
    assert b"amend_stamp_not_iso" in resp.body
    assert _read_rec(world) == before


@pytest.mark.parametrize("value", [
    "2026-12-18 10:00:00",            # the space form _ts_key normalizes
    "2026-12-18T10:00:00.123456",     # fractional seconds
    "2026-12-18T10:00:00Z",           # UTC marker
    "2026-12-18T10:00:00+00:00",      # explicit offset
])
def test_other_full_timestamp_spellings_are_accepted(world, value):
    resp = _set_field(world, "amended_fields", {"rule": value})
    assert resp.status == 200, resp.body
    assert _read_rec(world)["amended_fields"]["rule"] == value
