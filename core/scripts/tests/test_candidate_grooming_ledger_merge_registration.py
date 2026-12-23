""" -- the candidate-grooming ledger is merge-registered, and the line-union
conserves the rows the REAL writer emits.

WHY THIS EXISTS. The ledger is a shared store: every grooming pass and every
candidate-tier status write appends to it, from more than one box. It had no entry in
coordination_merge._HANDLERS, so it was write-class (b), fence-only. Once each side held
rows the other lacked, the sync could not reconcile them: the fenced PUT kept a stale
fence, every later append 412'd, and candidate_transition.append_ledger -- fail-open by
contract -- logged the error and returned False. The status change stood and its audit
row was lost: 8 rows of one grooming pass never landed.

THE CONTRACT, as executable claims:
  1. the ledger resolves to the append-only line-union handler, for the world file and
     for every agent's copy (the registry is keyed on the basename)
  2. the premise that makes a line-union safe still holds: no store-hygiene entry caps,
     rotates or compacts the ledger. A removal path makes a union RESURRECT what was
     removed (guard-1816). If one is ever added, the test that goes red is the signal to
     re-derive the handler, not to edit the expectation
  3. the handler conserves every row the real writer emits, whichever side it is handed
     first, and a later sweep over the merged result changes nothing
  4. the writer's bytes and the handler's bytes are the same bytes. Every row carries a
     non-ASCII character in evidence.rule, so an encoding mismatch would touch ALL of
     them (rb-12974)

Rows come from candidate_transition.append_ledger, the one function that writes the
store, never from a hand-built string: a hand-built fixture encodes its author's idea of
the writer, and that idea is the thing under test.

Every test here is a top-level function on purpose: run-invisible-suites.sh classifies a
file with no top-level def test_ as main()-style and runs it directly, outside pytest.
"""
import fnmatch
import json
import sys
from pathlib import Path

import pytest

# parents[1] IS core/scripts: one hop, no re-descent (see
# test_desync_warnings_merge_registration.py for the path bug that costs).
SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import coordination_merge as cm  # noqa: E402
import jsonl_hygiene as jh  # noqa: E402
from gates import candidate_transition as ct  # noqa: E402

LEDGER = "candidate-grooming-ledger.jsonl"
# Free text with non-ASCII characters of its own, so the note fields exercise the encoding
# path apart from the character the writer already puts in every row.
ACCENT = "caf" + chr(0xE9) + " " + chr(0x2014) + " done"


@pytest.fixture(autouse=True)
def _allow_ledger_writes(monkeypatch):
    # append_ledger waives its write under pytest unless this is set ().
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")


def _append(world, goal_id, new_status="pending", agent="alpha", verdict=None, evidence=None):
    assert ct.append_ledger(world, goal_id=goal_id, new_status=new_status, agent=agent,
                            verdict=verdict, evidence=evidence) is True, goal_id


def _written(world):
    """The bytes the writer put under `world`: its day segment ()."""
    return b"".join(p.read_bytes() for p in ct.ledger_paths(world))


def _lines(blob):
    return [ln for ln in blob.split(b"\n") if ln]


def _goal_ids(blob):
    return [json.loads(ln)["goal_id"] for ln in _lines(blob)]


def _stamps(blob):
    return [json.loads(ln)["ts"] for ln in _lines(blob)]


def _both_diverged(tmp_path):
    """Three shared base rows, four rows only the local side holds and two only the store
    side holds: the shape the live ledger took (a shared prefix plus a tail on each side)."""
    base, local, store = tmp_path / "base", tmp_path / "local", tmp_path / "store"
    for goal in ("g-100-01", "g-100-02", "g-100-03"):
        _append(base, goal)
    for side in (local, store):
        for path in ct.ledger_paths(base):
            copy = side / path.relative_to(base)
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(path.read_bytes())
    for goal in ("g-200-01", "g-200-02", "g-200-03", "g-200-04"):
        _append(local, goal, new_status="skipped", evidence={"note": ACCENT})
    for goal in ("g-300-01", "g-300-02"):
        _append(store, goal, new_status="superseded", agent="bravo")
    return _written(local), _written(store)


ALL_NINE = ["g-100-01", "g-100-02", "g-100-03", "g-200-01", "g-200-02", "g-200-03",
            "g-200-04", "g-300-01", "g-300-02"]


# --- claim 1: registered, for the world file and every agent's copy ---------------------

@pytest.mark.parametrize("path", [
    "world/" + LEDGER,
    "/srv/x/world/" + LEDGER,
    "C:\\x\\world\\" + LEDGER,
    "agents/alpha/" + LEDGER,
    "agents/some-future-agent/" + LEDGER,
])
def test_the_ledger_resolves_to_the_append_only_handler(path):
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl, (
        path + " is not merge-registered. Without a handler a both-diverged ledger is a "
        "permanent wedge: the fenced PUT keeps a stale fence, every later append 412s, "
        "append_ledger fails open, and the status change stands with its audit row lost.")


def test_only_the_exact_basename_is_registered():
    # Controls, in the same test as the positive: the key is the whole basename, so a
    # near-miss name does not ride the registration.
    assert cm.merge_handler_for("world/" + LEDGER) is cm.merge_append_only_jsonl
    for near in ("world/candidate-grooming-ledger.json",
                 "world/candidate-grooming-ledger-2.jsonl",
                 "world/candidate-grooming-ledgers.jsonl"):
        assert cm.merge_handler_for(near) is None, near


def test_the_registry_key_is_the_name_the_writer_uses():
    # The registry is keyed on a string and the writer owns the name. A rename in
    # candidate_transition would move the store out from under its handler with no error.
    assert ct.LEDGER_NAME == LEDGER
    assert cm._HANDLERS[ct.LEDGER_NAME] is cm.merge_append_only_jsonl


# --- claim 2: nothing in store-hygiene can remove a row ---------------------------------

def _hygiene_paths_matching(registry, virtual_path):
    """Registry entries whose path (a glob) names virtual_path. Disabled entries count: an
    owner goal flips enabled, and the handler must already be right by then."""
    return [e["path"] for e in registry.get("stores") or []
            if isinstance(e, dict) and fnmatch.fnmatchcase(virtual_path, str(e.get("path", "")))]


def test_no_store_hygiene_entry_can_remove_a_ledger_row():
    registry = jh._load_registry()
    for virtual in ("world/" + LEDGER, "agents/alpha/" + LEDGER):
        hits = _hygiene_paths_matching(registry, virtual)
        assert not hits, (
            virtual + " is now named by store-hygiene.yaml entry " + repr(hits) + ". A cap, "
            "rotate or compact drops rows from the live file, and the line-union registered "
            "for this ledger puts a dropped row back whenever a peer still holds it "
            "(guard-1816). Re-derive the handler before changing this expectation.")


def test_the_hygiene_matcher_sees_what_it_must():
    # Positive controls: a matcher that matched nothing would pass the test above vacuously.
    assert _hygiene_paths_matching(jh._load_registry(), "meta/gate-firings.jsonl") == [
        "meta/gate-firings.jsonl"]
    for planted, virtual in (("world/" + LEDGER, "world/" + LEDGER),
                             ("world/*.jsonl", "world/" + LEDGER),
                             ("agents/*/" + LEDGER, "agents/alpha/" + LEDGER)):
        reg = {"stores": [{"path": planted, "mode": "cap", "enabled": False}]}
        assert _hygiene_paths_matching(reg, virtual) == [planted]
    unrelated = {"stores": [{"path": "world/board/*.jsonl"}]}
    assert _hygiene_paths_matching(unrelated, "world/" + LEDGER) == []


# --- claim 4: the writer's bytes are the handler's bytes --------------------------------

def test_the_writers_bytes_are_the_bytes_the_merge_dumps(tmp_path):
    _append(tmp_path, "g-995-01", evidence={"note": ACCENT})
    blob = _written(tmp_path)
    # Positive controls: the row really is non-ASCII-bearing, in the escaped form.
    assert all(b < 0x80 for b in blob), "the writer emitted a raw non-ASCII byte"
    assert b"\\" + b"u00a7" in blob, "the row no longer carries the section sign live rows do"
    assert b"\\" + b"u00e9" in blob, "the free-text field was not escaped"
    records = [json.loads(ln) for ln in _lines(blob)]
    assert records[0]["evidence"]["note"] == ACCENT
    assert cm._dump_jsonl(records) == blob
    assert cm.merge_append_only_jsonl(blob, blob) == blob


# --- claim 3: conservation, commutativity, a later sweep is a no-op ---------------------

def test_a_both_diverged_pair_unions_without_losing_or_doubling_a_row(tmp_path):
    a, b = _both_diverged(tmp_path)
    assert sorted(_goal_ids(a)) == sorted(ALL_NINE[:7]), "fixture: local side"
    assert sorted(_goal_ids(b)) == sorted(ALL_NINE[:3] + ALL_NINE[7:]), "fixture: store side"
    handler = cm.merge_handler_for(str(ct.ledger_paths(tmp_path / "local")[-1]))
    assert handler is cm.merge_append_only_jsonl
    merged = handler(a, b)
    assert sorted(_goal_ids(merged)) == sorted(ALL_NINE), (
        "the union lost or doubled a row: the three shared rows must collapse to one copy "
        "each and every row held by only one side must survive")
    assert merged == handler(b, a), "guard-907: both boxes must write the same bytes"
    assert _stamps(merged) == sorted(_stamps(merged)), "the merged ledger is not chronological"
    kept = {json.loads(ln)["goal_id"]: json.loads(ln) for ln in _lines(merged)}
    assert kept["g-200-01"]["evidence"]["note"] == ACCENT, "a row's content changed in the union"


def test_a_later_sweep_over_the_merged_result_changes_nothing(tmp_path):
    a, b = _both_diverged(tmp_path)
    merged = cm.merge_append_only_jsonl(a, b)
    assert cm.merge_append_only_jsonl(merged, a) == merged
    assert cm.merge_append_only_jsonl(merged, b) == merged
    assert cm.merge_append_only_jsonl(merged, merged) == merged
    assert cm.merge_append_only_jsonl(cm.merge_append_only_jsonl(merged, b), a) == merged


def _at(template, ts, goal_id):
    row = dict(template)  # a copy keeps the writer's key order
    row["ts"], row["goal_id"] = ts, goal_id
    return json.dumps(row, ensure_ascii=True).encode("ascii") + b"\n"


def test_the_merged_ledger_is_chronological_and_a_same_second_tie_keeps_both_rows(tmp_path):
    _append(tmp_path, "g-995-02")
    template = json.loads(_lines(_written(tmp_path))[0])
    a = _at(template, "2026-12-17T17:40:07", "g-1-03") + _at(template, "2026-12-17T17:38:16", "g-1-01")
    b = (_at(template, "2026-12-17T17:39:08", "g-1-02") + _at(template, "2026-12-17T23:35:22", "g-1-04")
         + _at(template, "2026-12-17T17:39:08", "g-1-05"))
    merged = cm.merge_append_only_jsonl(a, b)
    assert _goal_ids(merged) == ["g-1-01", "g-1-02", "g-1-05", "g-1-03", "g-1-04"]
    assert merged == cm.merge_append_only_jsonl(b, a)
