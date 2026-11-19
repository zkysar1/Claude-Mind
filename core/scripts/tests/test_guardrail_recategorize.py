"""guardrail-recategorize: one locked write, merge-stable stamps, refuse on drift.

The tool exists so a reviewed category mapping of any size costs ONE whole-store
write instead of one per record. These tests pin the properties that make that
safe: it changes only the mapped fields of the mapped records, it stamps each
changed field so the cross-box merge keeps the change, it writes nothing at all
when the store no longer matches the mapping, the record shape it writes passes
the daemon's validator, a second run moves only what is still to move, and it
reads the store back after the write and reports any difference.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load(alias, filename):
    spec = importlib.util.spec_from_file_location(alias, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gr = _load("guardrail_recategorize_t", "guardrail-recategorize.py")
import coordination_merge as cm  # noqa: E402

STAMP = "2026-03-02T10:00:00"


def _rec(n, category, tags=None, **extra):
    rec = {"id": "guard-%03d" % n, "rule": "rule text %d" % n, "category": category,
           "trigger_condition": "when %d" % n, "source": "test",
           "created": "2026-01-0%dT00:00:00" % n, "status": "active"}
    if tags is not None:
        rec["tags"] = tags
    rec.update(extra)
    return rec


def _row(n, old, new, add_tags=None):
    row = {"id": "guard-%03d" % n, "from": old, "to": new}
    if add_tags is not None:
        row["add_tags"] = add_tags
    return row


def _write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def _read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _blob(records):
    return b"".join(json.dumps(r).encode("utf-8") + b"\n" for r in records)


# --- the change itself -------------------------------------------------------

def test_a_mapped_rule_gets_the_new_category_and_a_category_stamp():
    records = [_rec(1, "widget-tests", tags=["x"]), _rec(2, "widget-tests")]
    untouched = copy.deepcopy(records[1])
    mapping = [dict(_row(1, "widget-tests", "widget-testing"), add_tags=[])]
    ledger = gr.apply_mapping(records, mapping, STAMP)
    assert records[0]["category"] == "widget-testing"
    assert records[0]["amended_fields"] == {"category": STAMP}
    assert records[0]["tags"] == ["x"]
    assert records[1] == untouched
    assert ledger == [{"id": "guard-001", "from": "widget-tests", "to": "widget-testing",
                       "tags_added": [], "stamp": STAMP}]


def test_add_tags_appends_only_the_missing_tags_and_stamps_tags():
    records = [_rec(1, "old-name", tags=["kept", "old-name"]), _rec(2, "old-name")]
    mapping = [dict(_row(1, "old-name", "new-name"), add_tags=["old-name", "fresh"]),
               dict(_row(2, "old-name", "new-name"), add_tags=["old-name"])]
    ledger = gr.apply_mapping(records, mapping, STAMP)
    assert records[0]["tags"] == ["kept", "old-name", "fresh"]
    assert records[0]["amended_fields"] == {"category": STAMP, "tags": STAMP}
    assert records[1]["tags"] == ["old-name"]
    assert [row["tags_added"] for row in ledger] == [["fresh"], ["old-name"]]


def test_a_rule_whose_tags_do_not_change_gets_no_tags_stamp():
    records = [_rec(1, "old-name", tags=["old-name"])]
    gr.apply_mapping(records, [dict(_row(1, "old-name", "new-name"), add_tags=["old-name"])], STAMP)
    assert records[0]["amended_fields"] == {"category": STAMP}


def test_stamps_of_other_fields_are_kept_and_the_map_is_key_sorted():
    earlier = "2026-02-01T00:00:00"
    records = [_rec(1, "a", amended_fields={"trigger_condition": earlier, "category": earlier})]
    gr.apply_mapping(records, [dict(_row(1, "a", "b"), add_tags=["a"])], STAMP)
    stamps = records[0]["amended_fields"]
    assert stamps == {"category": STAMP, "tags": STAMP, "trigger_condition": earlier}
    assert list(stamps) == sorted(stamps)


def test_a_record_this_tool_changes_passes_the_daemons_validator():
    """The live record validator is the daemon's. This pins the shape the tool writes against it."""
    from mind_api.src.store_registry import validate_guard_record
    records = [_rec(1, "old-name", tags=["x"]), _rec(2, "old-name")]
    mapping = [dict(_row(1, "old-name", "new-name"), add_tags=["old-name"]),
               dict(_row(2, "old-name", "new-name"), add_tags=[])]
    gr.apply_mapping(records, mapping, STAMP)
    for rec in records:
        written = copy.deepcopy(rec)
        validate_guard_record(None, rec)             # raises ValueError on a record it refuses
        assert rec == written                        # and finds nothing to normalize in it
    with pytest.raises(ValueError):                  # the control: this validator does refuse
        validate_guard_record(None, dict(records[0], not_a_store_field=1))


def test_a_rule_already_in_its_new_category_is_left_alone_and_gets_no_ledger_row():
    records = [_rec(1, "new-name", tags=["x"]), _rec(2, "old-name")]
    done = copy.deepcopy(records[0])
    mapping = [dict(_row(1, "old-name", "new-name"), add_tags=["old-name"]),
               dict(_row(2, "old-name", "new-name"), add_tags=["old-name"])]
    ledger = gr.apply_mapping(records, mapping, STAMP)
    assert records[0] == done
    assert [row["id"] for row in ledger] == ["guard-002"]
    assert gr.check(records, mapping) == [] and gr.pending_rows(records, mapping) == []


# --- refusal -----------------------------------------------------------------

def test_one_row_that_no_longer_matches_refuses_the_whole_run_and_changes_nothing():
    records = [_rec(1, "a"), _rec(2, "moved-meanwhile")]
    before = copy.deepcopy(records)
    mapping = [dict(_row(1, "a", "b"), add_tags=[]), dict(_row(2, "a", "b"), add_tags=[])]
    with pytest.raises(gr.StoreMismatch) as err:
        gr.apply_mapping(records, mapping, STAMP)
    assert records == before
    assert len(err.value.problems) == 1 and "guard-002" in err.value.problems[0]


def test_a_missing_id_and_a_twice_present_id_are_both_problems():
    records = [_rec(1, "a"), _rec(1, "a")]
    problems = gr.check(records, [dict(_row(1, "a", "b"), add_tags=[]), dict(_row(9, "a", "b"), add_tags=[])])
    assert len(problems) == 2
    assert "2 records" in problems[0] and "not in the store" in problems[1]


def test_tags_that_are_not_a_list_stop_the_run_only_when_the_row_adds_a_tag():
    records = [_rec(1, "a", tags="one,two"), _rec(2, "a", tags="one,two")]
    problems = gr.check(records, [dict(_row(1, "a", "b"), add_tags=["a"]), dict(_row(2, "a", "b"), add_tags=[])])
    assert len(problems) == 1 and "guard-001" in problems[0] and "not a list" in problems[0]


def test_a_stamp_map_that_is_not_a_map_stops_the_run():
    records = [_rec(1, "a", amended_fields="2026-01-01T00:00:00")]
    problems = gr.check(records, [dict(_row(1, "a", "b"), add_tags=[])])
    assert len(problems) == 1 and "amended_fields is a str" in problems[0]


@pytest.mark.parametrize("line, why", [
    ('{"id": "rule-7", "from": "a", "to": "b"}', "not a guardrail id"),
    ('{"id": "guard-001", "from": "a", "to": "Not Kebab"}', "kebab-case"),
    ('{"id": "guard-001", "from": "a", "to": "a/b"}', "kebab-case"),
    ('{"id": "guard-001", "from": "a", "to": "a"}', "equals 'from'"),
    ('{"id": "guard-001", "from": "", "to": "b"}', "no 'from'"),
    ('{"id": "guard-001", "from": "a", "to": "b", "add_tags": "a"}', "add_tags"),
    ('{"id": "guard-001", "from": "a", "to": "b", "add_tags": [""]}', "add_tags"),
    ('{"id": "guard-001", "from": "a", "to": "b", "add_tags": ["Old Name"]}', "tag form"),
    ('{"id": "guard-001", "from": "a", "to": "b", "add_tags": ["old_name"]}', "tag form"),
    ('not json', "not JSON"),
    ('', "no rows"),
])
def test_a_bad_mapping_line_is_refused_before_the_store_is_read(tmp_path, line, why):
    path = tmp_path / "m.jsonl"
    path.write_text(line + "\n", encoding="utf-8")
    with pytest.raises(gr.MappingError) as err:
        gr.load_mapping(path)
    assert why in str(err.value)


def test_the_same_id_on_two_lines_is_refused(tmp_path):
    path = tmp_path / "m.jsonl"
    _write_jsonl(path, [_row(1, "a", "b"), _row(1, "a", "c")])
    with pytest.raises(gr.MappingError) as err:
        gr.load_mapping(path)
    assert "already on line 1" in str(err.value)


# --- the command, end to end on a copy ---------------------------------------

@pytest.fixture
def staged(tmp_path):
    store = tmp_path / "guardrails.jsonl"
    _write_jsonl(store, [_rec(1, "widget-tests", tags=["x"]), _rec(2, "widget-tests"), _rec(3, "other")])
    mapping = tmp_path / "mapping.jsonl"
    _write_jsonl(mapping, [_row(1, "widget-tests", "widget-testing", ["widget-tests"]),
                           _row(2, "widget-tests", "widget-testing", ["widget-tests"])])
    return store, mapping, tmp_path / "ledger.jsonl"


def test_a_dry_run_prints_the_plan_and_writes_nothing(staged, capsys):
    store, mapping, ledger = staged
    before = store.read_bytes()
    assert gr.main(["--mapping", str(mapping), "--store", str(store)]) == 0
    out = capsys.readouterr().out
    assert "rules to move:           2" in out and "categories before/after: 2 / 2" in out
    assert "DRY RUN" in out
    assert store.read_bytes() == before and not ledger.exists()


def test_apply_writes_the_mapped_rules_once_and_keeps_every_record(staged, capsys):
    store, mapping, ledger = staged
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply", "--ledger", str(ledger)]) == 0
    records = _read_jsonl(store)
    assert [r["id"] for r in records] == ["guard-001", "guard-002", "guard-003"]
    assert [r["category"] for r in records] == ["widget-testing", "widget-testing", "other"]
    assert records[0]["tags"] == ["x", "widget-tests"] and records[1]["tags"] == ["widget-tests"]
    assert "amended_fields" not in records[2]
    rows = _read_jsonl(ledger)
    assert [(r["id"], r["from"], r["to"]) for r in rows] == [
        ("guard-001", "widget-tests", "widget-testing"), ("guard-002", "widget-tests", "widget-testing")]
    assert rows[0]["stamp"] == records[0]["amended_fields"]["category"]
    out = capsys.readouterr().out
    assert "APPLIED: 2 rule(s) moved in one write of 3 records" in out
    assert "VERIFIED: read back 3 records" in out


def test_a_second_apply_of_the_same_mapping_writes_nothing(staged, capsys):
    store, mapping, ledger = staged
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply", "--ledger", str(ledger)]) == 0
    after_first = store.read_bytes()
    second = ledger.with_name("ledger-2.jsonl")
    capsys.readouterr()
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply", "--ledger", str(second)]) == 0
    assert store.read_bytes() == after_first and not second.exists()
    assert "NOTHING TO MOVE" in capsys.readouterr().out
    assert gr.main(["--mapping", str(mapping), "--store", str(store)]) == 0
    assert "would write nothing" in capsys.readouterr().out


def test_a_rerun_after_one_rule_was_put_back_moves_only_that_rule(staged):
    store, mapping, ledger = staged
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply"]) == 0
    records = _read_jsonl(store)
    _write_jsonl(store, [records[0], _rec(2, "widget-tests"), records[2]])   # a stale copy put one rule back
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply", "--ledger", str(ledger)]) == 0
    assert [r["category"] for r in _read_jsonl(store)] == ["widget-testing", "widget-testing", "other"]
    assert [r["id"] for r in _read_jsonl(ledger)] == ["guard-002"]


def test_a_read_back_that_differs_exits_4_after_the_write(staged, monkeypatch, capsys):
    store, mapping, _ = staged
    monkeypatch.setattr(gr, "verify", lambda before, records, ledger: ["guard-001: category reads 'x', not 'y'"])
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply"]) == 4
    err = capsys.readouterr().err
    assert "DIFFERS guard-001" in err and "READ-BACK DIFFERS in 1 place" in err


def test_apply_on_a_store_that_moved_on_writes_nothing_and_exits_2(staged, capsys):
    store, mapping, ledger = staged
    records = _read_jsonl(store)
    records[1]["category"] = "changed-by-someone-else"
    _write_jsonl(store, records)
    before = store.read_bytes()
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply", "--ledger", str(ledger)]) == 2
    assert store.read_bytes() == before and not ledger.exists()
    assert "REFUSED" in capsys.readouterr().err


def test_a_dry_run_on_a_store_that_moved_on_exits_2(staged, capsys):
    store, mapping, _ = staged
    records = _read_jsonl(store)
    records[0]["category"] = "changed-by-someone-else"
    _write_jsonl(store, records)
    assert gr.main(["--mapping", str(mapping), "--store", str(store)]) == 2
    assert "MISMATCH guard-001" in capsys.readouterr().err


def test_an_existing_ledger_is_never_overwritten(staged):
    store, mapping, ledger = staged
    ledger.write_text("an earlier ledger\n", encoding="utf-8")
    before = store.read_bytes()
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply", "--ledger", str(ledger)]) == 1
    assert store.read_bytes() == before
    assert ledger.read_text(encoding="utf-8") == "an earlier ledger\n"


def test_a_ledger_without_apply_is_a_usage_error(staged):
    store, mapping, ledger = staged
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--ledger", str(ledger)]) == 1


def test_apply_on_a_remote_backend_with_no_world_path_refuses(staged, monkeypatch, capsys):
    store, mapping, _ = staged
    before = store.read_bytes()
    monkeypatch.setattr(gr, "_remote_backend_without_world_path", lambda: True)
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply"]) == 1
    assert store.read_bytes() == before
    assert "_paths.sh" in capsys.readouterr().err


def test_apply_to_a_copy_is_refused_on_a_remote_backend(staged, monkeypatch, capsys):
    """A copy's path can resolve to the live store's remote object, so a rehearsal is local-only."""
    store, mapping, _ = staged
    before = store.read_bytes()
    monkeypatch.setattr(gr, "_backend_is_local", lambda: False)
    assert gr.main(["--mapping", str(mapping), "--store", str(store), "--apply"]) == 1
    assert store.read_bytes() == before
    assert "STORAGE_BACKEND=local" in capsys.readouterr().err


def test_the_local_backend_is_not_remote(monkeypatch):
    monkeypatch.delenv("MIND_WORLD", raising=False)
    monkeypatch.delenv("WORLD_PATH", raising=False)
    assert gr._remote_backend_without_world_path() is False


# --- the read-back -----------------------------------------------------------

def _moved_pair():
    records = [_rec(1, "a", tags=["x"]), _rec(2, "other")]
    mapping = [dict(_row(1, "a", "b"), add_tags=["a"])]
    before = gr.snapshot(records, mapping)
    ledger = gr.apply_mapping(records, mapping, STAMP)
    return before, records, ledger


def test_a_read_back_equal_to_the_write_has_no_differences_and_an_appended_record_is_expected():
    before, records, ledger = _moved_pair()
    assert gr.verify(before, records, ledger) == []
    assert gr.verify(before, records + [_rec(3, "appended-by-another-writer")], ledger) == []


@pytest.mark.parametrize("damage, why", [
    (lambda recs: recs[0].update(category="a"), "category reads"),
    (lambda recs: recs[0].update(amended_fields={}), "category stamp"),
    (lambda recs: recs[0].update(tags=["x"]), "added tags are missing"),
    (lambda recs: recs[0].update(rule="another rule"), "does not write"),
    (lambda recs: recs[1].update(category="changed"), "did not touch"),
    (lambda recs: recs.pop(1), "did not touch"),
    (lambda recs: recs.append(copy.deepcopy(recs[0])), "2 records carry this id"),
])
def test_a_read_back_that_differs_from_the_write_is_reported(damage, why):
    before, records, ledger = _moved_pair()
    damage(records)
    problems = gr.verify(before, records, ledger)
    assert problems and any(why in line for line in problems), problems


# --- the reason for the stamp: the cross-box merge ----------------------------

def test_the_stamped_category_survives_a_merge_with_a_stale_copy_in_both_orders():
    stale = [_rec(1, "widget-tests", tags=["x"]), _rec(2, "other")]
    moved = copy.deepcopy(stale)
    gr.apply_mapping(moved, [dict(_row(1, "widget-tests", "widget-testing"), add_tags=["widget-tests"])], STAMP)
    stale.append(_rec(3, "added-on-the-other-box"))
    for merged in (cm.merge_guardrails(_blob(moved), _blob(stale)),
                   cm.merge_guardrails(_blob(stale), _blob(moved))):
        by_id = {r["id"]: r for r in (json.loads(line) for line in merged.splitlines() if line.strip())}
        assert by_id["guard-001"]["category"] == "widget-testing"
        assert by_id["guard-001"]["tags"] == ["x", "widget-tests"]
        assert by_id["guard-003"]["category"] == "added-on-the-other-box"
        assert len(by_id) == 3


def test_without_the_stamp_the_same_merge_can_put_the_old_category_back():
    """The control for the test above: the stamp, not the write order, is what holds the change."""
    stale = [_rec(1, "widget-tests")]
    moved = copy.deepcopy(stale)
    moved[0]["category"] = "widget-testing"          # the change with no stamp
    merged = [cm.merge_guardrails(_blob(moved), _blob(stale)), cm.merge_guardrails(_blob(stale), _blob(moved))]
    kept = {json.loads(m.splitlines()[0])["category"] for m in merged}
    assert kept == {"widget-tests"}, "an unstamped change is expected to lose the byte-order tiebreak here"
