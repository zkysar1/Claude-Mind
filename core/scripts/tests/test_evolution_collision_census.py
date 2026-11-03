"""test_evolution_collision_census.py -- the detector for .

``merge_evolution_stream`` keeps ONE row per revision_id, so rows that share an id
with distinct content lose all but one of them at the next cross-box merge. These
tests pin the census that finds such a family BEFORE the merge, and each pins one
of the three things the goal's outcomes demand:

  * it FIRES on a synthetic 2-row family and stays silent on a rescued one;
  * it counts rows PER ID and never thresholds on a row count (guard-5474);
  * the streams come from the merge dispatcher, not a list (it was five, then six).

The positive control is the first test on purpose: a clean live reading means
nothing until the same code is shown to fire on a known-bad input (guard-1665).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import coordination_merge as cm  # noqa: E402
import evolution_collision_census as ec  # noqa: E402

STREAM = "rule-evolution.jsonl"


def _row(rid, reasoning="r", **kw):
    return {"revision_id": rid, "ts": "2026-08-01T00:00:00", "status": "final",
            "reasoning": reasoning, **kw}


def _twin(of, row, tag="0" * 12):
    """The additive rescue's shape: new id, _collision_rescue_of, same content."""
    t = {k: v for k, v in row.items() if k != "revision_id"}
    t["revision_id"] = "%s-rescue-%s" % (of, tag)
    t["_collision_rescue_of"] = of
    return t


def _raw(*rows):
    return ("\n".join(json.dumps(r) for r in rows) + "\n").encode()


def _world(tmp_path, *rows, name=STREAM):
    d = tmp_path / "world"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(_raw(*rows))
    return d


# -- the positive control, then the discrimination -----------------------------

def test_fires_on_a_two_row_family_of_distinct_content():
    rep = ec.census_bytes(_raw(_row("a", "one"), _row("a", "two"), _row("b")))
    (fam,) = rep["collisions"]
    assert fam["revision_id"] == "a" and fam["rows"] == 2
    assert fam["distinct_contents"] == 2 and fam["unrescued_contents"] == 2
    assert fam["rescued"] is False
    assert fam["differing_fields"] == ["reasoning"]   # tells a collision from a lifecycle pair


def test_silent_on_a_family_whose_every_content_has_a_rescue_twin(tmp_path):
    a, b = _row("a", "one"), _row("a", "two")
    raw = _raw(a, b, _twin("a", a, "1" * 12), _twin("a", b, "2" * 12))
    (fam,) = ec.census_bytes(raw)["collisions"]
    assert fam["rescued"] is True and fam["rescued_contents"] == 2
    rep = ec.census([_world(tmp_path, a, b, _twin("a", a, "1" * 12), _twin("a", b, "2" * 12))])
    assert rep["verdict"] == "clean" and rep["unrescued_families"] == []


def test_a_half_rescued_family_still_fires():
    """Discrimination, not just detection (guard-6244): the narrow reading of the
    goal -- 'a twin exists for the id' -- would call this family safe while two of
    its three contents are destroyed. Coverage is per CONTENT."""
    a, b, c = _row("a", "one"), _row("a", "two"), _row("a", "three")
    (fam,) = ec.census_bytes(_raw(a, b, c, _twin("a", a)))["collisions"]
    assert (fam["distinct_contents"], fam["rescued_contents"], fam["unrescued_contents"]) == (3, 1, 2)
    assert fam["rescued"] is False


def test_a_twin_of_some_other_content_protects_nothing():
    a, b = _row("a", "one"), _row("a", "two")
    elsewhere = _twin("a", _row("a", "something the family never held"))
    (fam,) = ec.census_bytes(_raw(a, b, elsewhere))["collisions"]
    assert fam["rescued_contents"] == 0 and fam["unrescued_contents"] == 2


def test_a_rescue_row_that_kept_the_family_id_is_a_member_not_protection():
    a = _row("a", "one")
    kept = dict(_row("a", "two"), _collision_rescue_of="a")     # collapses WITH the family
    (fam,) = ec.census_bytes(_raw(a, kept))["collisions"]
    assert fam["rows"] == 2 and fam["rescued_contents"] == 0 and fam["rescued"] is False


def test_rescue_rows_are_not_exempt_from_the_census():
    """Rescue ids must be content-derived. Two different contents rescued under ONE
    id are a new family of the same defect, and the census reports it (a fixed tag
    in this suite's own first probe fixture did exactly that)."""
    a, b = _row("a", "one"), _row("a", "two")
    (fam,) = [f for f in ec.census_bytes(_raw(a, b, _twin("a", a, "7" * 12),
                                              _twin("a", b, "7" * 12)))["collisions"]
              if not f["rescued"]]
    assert fam["revision_id"] == "a-rescue-" + "7" * 12 and fam["unrescued_contents"] == 2


def test_identical_copies_are_not_a_collision():
    rep = ec.census_bytes(_raw(_row("a"), _row("a"), _row("b")))
    assert rep["collisions"] == [] and rep["duplicate_only_families"] == 1
    assert rep["shrinkage"] == 1       # the merge still drops a row; it loses no content


# -- the two traps: per-id counting, and no row-count signal -------------------

def test_counts_rows_per_id_where_an_id_set_comparison_sees_nothing():
    rows = [_row("a", "one"), _row("a", "two"), _row("a", "three")]
    assert len({r["revision_id"] for r in rows}) == 1     # the set arithmetic: 0 lost
    rep = ec.census_bytes(_raw(*rows))
    assert rep["shrinkage"] == 2 and rep["collisions"][0]["rows"] == 3


def test_shrinkage_is_what_the_production_merge_drops():
    """Two independent arithmetics must agree (the goal's own check): the census's
    shrinkage against the row count the REAL merge function loses. The corpus
    mixes every shape the merge keys on: a family, a byte-equal copy, an id-less
    copy (keyed by whole-record content) and unique rows."""
    idless = {"ts": "2026-08-02T00:00:00", "reasoning": "no id"}
    rows = [_row("a", "one"), _row("a", "two"), _row("a", "three"), _row("b"), _row("b"),
            idless, dict(idless), _row("c"), _row("d")]
    raw = _raw(*rows)
    merged = cm._parse_jsonl(cm.merge_evolution_stream(raw, raw))
    rep = ec.census_bytes(raw)
    assert rep["shrinkage"] == len(rows) - len(merged) == 4
    assert rep["distinct_keys"] == len(merged)


def test_no_row_count_decides_anything():
    """Neither direction of a row count is evidence (guard-5474)."""
    assert ec.census_bytes(_raw(_row("only")))["collisions"] == []
    big = ec.census_bytes(_raw(*[_row("r%d" % i, str(i)) for i in range(2000)]))
    assert big["collisions"] == [] and big["shrinkage"] == 0
    small_bad = ec.census_bytes(_raw(_row("x", "1"), _row("x", "2")))
    assert len(small_bad["collisions"]) == 1       # two rows are enough; two thousand are not needed


# -- enumeration goes through the dispatcher -----------------------------------

def test_streams_are_enumerated_by_the_dispatcher_not_a_list(tmp_path, monkeypatch):
    w = tmp_path / "world"
    w.mkdir()
    mapped = sorted(k for k, v in cm._HANDLERS.items() if v is cm.merge_evolution_stream)
    for name in mapped + ["notes.jsonl", "rule-evolution.jsonl.bak", "rule-evolution.txt"]:
        (w / name).write_bytes(b"")
    assert [p.name for p in ec.stream_paths([w])] == mapped
    assert len(mapped) >= 6       # the canonical list is not the four in the old description
    # A stream registered after this module was written is censused with no change here.
    monkeypatch.setitem(cm._HANDLERS, "extra-evolution.jsonl", cm.merge_evolution_stream)
    (w / "extra-evolution.jsonl").write_bytes(b"")
    assert "extra-evolution.jsonl" in [p.name for p in ec.stream_paths([w])]


# -- a reading that read nothing is not a clean reading ------------------------

def test_an_empty_root_is_blind_not_clean(tmp_path):
    rep = ec.census([tmp_path])
    assert rep["streams_enumerated"] == 0 and rep["verdict"] == "blind"


def test_malformed_lines_are_counted_not_fatal(tmp_path):
    d = tmp_path / "world"
    d.mkdir()
    (d / STREAM).write_bytes(_raw(_row("a")) + b"{not json\n[1, 2]\n")
    s = ec.census([d])["streams"][0]
    assert (s["rows"], s["unparseable"], s["non_dict"], s["lines"]) == (1, 1, 1, 3)
    assert ec.census([d])["verdict"] == "blind"       # partly unread: not a clean reading


def test_families_outrank_blindness(tmp_path):
    d = tmp_path / "world"
    d.mkdir()
    (d / STREAM).write_bytes(_raw(_row("a", "1"), _row("a", "2")) + b"{broken\n")
    assert ec.census([d])["verdict"] == "families"


# -- the CLI --------------------------------------------------------------------

def test_cli_exit_codes_and_the_population_beside_a_clean_zero(tmp_path, capsys):
    clean = _world(tmp_path / "c", _row("a"), _row("b"))
    assert ec.main(["--root", str(clean)]) == 0
    out = capsys.readouterr().out
    assert "rows=2" in out and "streams enumerated=1 read=1" in out and "VERDICT: CLEAN" in out

    bad = _world(tmp_path / "b", _row("a", "1"), _row("a", "2"))
    assert ec.main(["--root", str(bad), "--json"]) == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["verdict"] == "families" and rep["unrescued_contents"] == 2

    assert ec.main(["--root", str(tmp_path / "nothing-here")]) == 2
    assert "VERDICT: BLIND" in capsys.readouterr().out
