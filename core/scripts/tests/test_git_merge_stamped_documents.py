"""git-merge-ayoai-ledger.py on the documents an agent's scripts keep rewriting ().

experiential-index.yaml, weakness-report.yaml and developmental-stage.yaml had no route, so
two boxes' copies conflicted and stopped the whole integrate. The rule under test is the
driver's LAST fallback: it runs only where git's own text merge conflicts or gives a file
that does not parse, and where it declines, git's clean merge stands. So routing a document
here never stops a merge that ``git merge-file`` makes.

The second half merges copies the documents' own scripts wrote, run in-process at a fixed
time, and edited in between the way the reflection and evolution skills tell an agent to.
"""
import importlib.util
import itertools
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _competence  # noqa: E402
from test_git_merge_ayoai_ledger import (  # noqa: E402  (the driver and the harness are shared)
    _RELEASE_ATTRIBUTES, _diverge_files, _git, _init_ledger_repo, drv)

_spec = importlib.util.spec_from_file_location("weakness_signals_m", CORE_SCRIPTS / "weakness-signals.py")
weakness_signals = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(weakness_signals)

INDEX, REPORT, STAGE = "experiential-index.yaml", "weakness-report.yaml", "developmental-stage.yaml"


def _index_doc(stamp, total, correct):
    """The recompute's own layout: a quoted day stamp, then the summary counts."""
    return (f'last_updated: "{stamp}"\nsummary:\n  total_resolved: {total}\n'
            f"  total_correct: {correct}\n").encode("utf-8")


def _report_doc(stamp, count, note="base note"):
    return (f"last_analyzed: '{stamp}'\nanalysis_count: {count}\nweaknesses: []\n"
            f"a: 1\nb: 2\nc: 3\nnotes: {note}\n").encode("utf-8")


def _stage_doc(stamp, epsilon):
    return f"last_updated: '{stamp}'\nexploration:\n  epsilon: {epsilon}\n".encode("utf-8")


# basename -> (base, the older rewrite, the newer rewrite). Only what the script computes
# differs, so the merge is the newer copy, byte for byte.
CASES = {
    INDEX: (_index_doc("2026-12-19", 1790, 1080),
            _index_doc("2026-12-20", 1801, 1090),
            _index_doc("2026-12-21", 1799, 1085)),
    REPORT: (_report_doc("2026-11-28T20:00:00", 30),
             _report_doc("2026-11-29T00:39:12", 31),
             _report_doc("2026-11-29T04:51:40", 32)),
    STAGE: (_stage_doc("2026-12-18T01:00:00", 0.61),
            _stage_doc("2026-12-19T09:00:00", 0.58),
            _stage_doc("2026-12-19T21:00:00", 0.55)),
}
every_document = pytest.mark.parametrize("basename", sorted(CASES))


def _merge_both_ways(basename, ours, theirs, base):
    """The merge of two copies git cannot merge unaided, done from each box's side. Both
    boxes must write the same bytes."""
    path = f"agents/x/{basename}"
    assert drv._validated_text_merge(path, base, ours, theirs) is None, (
        "fixture is void: git merges these two copies unaided")
    out = drv.merge_bytes(path, ours, theirs, base)
    assert out == drv.merge_bytes(path, theirs, ours, base), "the two boxes write different bytes"
    return out


def test_the_cases_cover_the_drivers_list():
    assert set(CASES) == set(drv._STAMPED_DOCS)


@every_document
def test_two_runs_of_the_script_resolve_to_the_newer_copy(basename):
    base, older, newer = CASES[basename]
    assert _merge_both_ways(basename, older, newer, base) == newer


@every_document
def test_the_stamp_decides_and_not_the_byte_order(basename):
    """The stamp mostly comes first in the file, so a plain byte comparison passes the test
    above. It would bring old copies back: between 2026-12-18 and 12-19 the index's writer
    changed its quotes, and '2026-12-18' sorts after "2026-12-21"."""
    base, older, newer = CASES[basename]
    older, newer = older.replace(b'"', b"'"), newer.replace(b"'", b'"')
    assert older > newer, "fixture is void: the byte order agrees with the stamp"
    assert _merge_both_ways(basename, older, newer, base) == newer


@pytest.mark.parametrize("fewer,more", [
    ((1807, 1092), (1808, 1087)),  # measured 2026-12-22: main, then the store and the wedged box
    ((999, 610), (1000, 604)),     # "1000" sorts before "999" as bytes
])
def test_an_index_stamped_on_the_same_day_resolves_to_the_higher_resolved_count(fewer, more):
    """The index stamps only a day. total_correct fell between the two measured copies, so
    it cannot order them."""
    earlier, later = _index_doc("2026-12-21", *fewer), _index_doc("2026-12-21", *more)
    assert _merge_both_ways(INDEX, earlier, later, _index_doc("2026-12-19", 990, 600)) == later


def test_equal_stamps_and_counts_still_give_both_boxes_the_same_bytes():
    a, b = _stage_doc("2026-12-19T09:00:00", 0.58), _stage_doc("2026-12-19T09:00:00", 0.55)
    assert _merge_both_ways(STAGE, a, b, _stage_doc("2026-12-18T01:00:00", 0.61)) in (a, b)


def test_an_unquoted_stamp_orders_with_a_quoted_one():
    """yaml loads an unquoted stamp as a datetime, whose str() puts a space where the text
    has a T: compared as text, 21:00 unquoted would sort before 09:00 quoted."""
    quoted = _stage_doc("2026-12-19T09:00:00", 0.58)
    unquoted = _stage_doc("2026-12-19T21:00:00", 0.55).replace(b"'", b"")
    assert _merge_both_ways(STAGE, quoted, unquoted, _stage_doc("2026-12-18T01:00:00", 0.61)) == unquoted


@every_document
@pytest.mark.parametrize("bad", ["unknown", "99999999", "null", "'2026-13-45'",
                                 "'2026-12-30T10:00:00Z'", "'20261230'"])
def test_a_copy_with_no_valid_stamp_never_outranks_a_stamped_one(basename, bad):
    """As text all of these but null sort above the other copy's stamp. Python reads the last
    two only from 3.11 on, so boxes on two versions would order the copies differently."""
    base, older, newer = CASES[basename]
    first, rest = newer.split(b"\n", 1)
    undated = first.split(b":")[0] + b": " + bad.encode() + b"\n" + rest
    assert _merge_both_ways(basename, undated, older, base) == older


@every_document
def test_two_copies_with_no_valid_stamp_keep_the_conflict(basename):
    """Neither copy is the newer one, so there is nothing to decide by."""
    base, older, newer = CASES[basename]
    ours, theirs = (b"undated: true\n" + blob.split(b"\n", 1)[1] for blob in (older, newer))
    with pytest.raises(ValueError):
        drv.merge_bytes(f"agents/x/{basename}", ours, theirs, base)


DAMAGED = [b"last_updated: '2026-12-21'\nx: [\n", b"last_updated: 2026-13-45\n", b"# nothing\n",
           b"- a list\n", b"\xff\xfe"]


def test_an_index_with_a_key_in_it_twice_is_still_the_newest_copy():
    """Git's own text merge left one like that behind on 2026-12-19. The next recompute rewrites
    the whole file, so it holds nothing to save, and a conflict would stop the integrate."""
    base, older, newer = CASES[INDEX]
    base, older, newer = (blob + b"by_context: {a: 1, a: 2}\n" for blob in (base, older, newer))
    assert _merge_both_ways(INDEX, older, newer, base) == newer


@pytest.mark.parametrize("damaged", [*DAMAGED, b""])
def test_a_damaged_index_loses_and_two_damaged_ones_keep_the_conflict(damaged):
    """The next recompute rewrites the whole index, so a copy that does not parse holds nothing
    to save."""
    base, older, _newer = CASES[INDEX]
    assert _merge_both_ways(INDEX, damaged, older, base) == older
    with pytest.raises(ValueError):
        drv.merge_bytes(f"agents/x/{INDEX}", damaged, damaged + b"\n- [", base)


def test_disjoint_edits_are_still_gits_own_merge():
    """The comment tells the two apart: git's merge keeps it, the merge by field cannot."""
    def doc(*args, **kw):
        return _report_doc(*args, **kw).replace(b"a: 1", b"# by hand\na: 1")

    base = doc("2026-11-28T20:00:00", 30)
    script = doc("2026-11-29T04:51:40", 31)
    model = doc("2026-11-28T20:00:00", 30, note="a weakness the model wrote")
    assert drv.merge_bytes(f"agents/x/{REPORT}", script, model, base) == doc(
        "2026-11-29T04:51:40", 31, note="a weakness the model wrote")


@pytest.mark.parametrize("path", [f"core/config/{STAGE}", "agents/x/curriculum.yaml"])
def test_the_rule_stays_inside_its_list_and_the_agent_directories(path):
    """Control: the same conflicting copies on any other path keep the conflict."""
    base, older, newer = CASES[STAGE]
    with pytest.raises(ValueError):
        drv.merge_bytes(path, older, newer, base)


# ── the two documents the agent also writes in by hand ───────────────────────

T0, T1, T2 = "2026-12-01T10:00:00", "2026-12-02T10:00:00", "2026-12-03T10:00:00"
HAND_LIST = {REPORT: ("weaknesses",), STAGE: ("schema_operations", "log")}
hand_written = pytest.mark.parametrize("basename", sorted(HAND_LIST))


@hand_written
@pytest.mark.parametrize("note", ["whole", "seen: twice"])
def test_edits_that_are_apart_still_merge_when_a_copy_does_not_parse(basename, note):
    """One unquoted colon stops the parse, not git: without the route these two edits merge,
    whether the colon is new or already in every copy. A conflict would stop the whole
    integrate."""
    key = drv._STAMPED_DOCS[basename][0]

    def doc(stamp, last):
        return f"{key}: '{stamp}'\nnote: {note}\na: 1\nb: 2\nc: 3\nlast: {last}\n".encode()

    assert _merge_both_ways(basename, doc(T1, "x"), doc(T0, "one: more"), doc(T0, "x")) == doc(T1, "one: more")


@hand_written
def test_a_key_both_boxes_added_in_different_places_is_not_left_in_twice(basename):
    """Git merges that cleanly into a file with the key in it twice, and yaml reads one of them.
    So the merge by field goes first, and git's text is only for where it declines."""
    key = drv._STAMPED_DOCS[basename][0]

    def doc(stamp, top="", end=""):
        return f"{top}a: 1\nb: 2\nc: 3\n{key}: '{stamp}'\nd: 4\n{end}".encode()

    base, older, newer = doc(T0), doc(T0, top="note: one\n"), doc(T1, end="note: two\n")
    assert drv._text_merge(base, older, newer).count(b"note:") == 2, "fixture is void: git keeps one"
    assert _merge_both_ways(basename, older, newer, base) == newer


@hand_written
def test_a_copy_with_a_key_in_it_twice_is_left_to_git(basename, two_boxes):
    """yaml reads only the last of the two, so a merge by field would drop the first unseen.
    Git keeps both lines where the edits are apart, and a conflict where they are not."""
    key = drv._STAMPED_DOCS[basename][0]

    def doc(stamp, last, extra=""):
        return f"note: one\na: 1\nb: 2\nc: 3\n{key}: '{stamp}'\nd: 4\ne: 5\nf: 6\nlast: {last}\n{extra}".encode()

    again = "g: 7\nnote: two\n"
    assert _merge_both_ways(basename, doc(T1, "x", again), doc(T0, "y", again), doc(T0, "x", again)) \
        == doc(T1, "y", again)
    base, older, newer = two_boxes(basename)
    assert _merge_both_ways(basename, older, newer, base), "control: these two merge"
    second = b"notes: a second one\n"
    for copies in ((older + second, newer, base), (older, newer + second, base), (older, newer, base + second)):
        with pytest.raises(ValueError):
            drv.merge_bytes(f"agents/x/{basename}", *copies)


@hand_written
@pytest.mark.parametrize("damaged", DAMAGED)
def test_a_damaged_copy_of_a_hand_written_document_keeps_the_conflict(basename, damaged):
    """One unquoted colon stops the parse, and a person can still read the rest. A blank copy
    has nothing to read, so there the other copy stands."""
    base, older, _newer = CASES[basename]
    for ours, theirs in ((damaged, older), (older, damaged)):
        with pytest.raises(ValueError):
            drv.merge_bytes(f"agents/x/{basename}", ours, theirs, base)
    assert _merge_both_ways(basename, b"\n", older, base) == older


def _entries(doc, basename):
    for key in HAND_LIST[basename]:
        doc = doc[key]
    return doc


def _dump(doc):
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True).encode("utf-8")


def _by_hand(blob, basename, *entries, **top_level):
    """``blob`` with entries appended to its hand-written list and top-level keys set."""
    doc = yaml.safe_load(blob)
    _entries(doc, basename).extend(entries)
    doc.update(top_level)
    return _dump(doc)


def _entry(name, basename):
    """A list entry in the document's shape: a weakness has an id, a log entry has none."""
    if basename == REPORT:
        return _weakness(name, "2026-11-30T09:00:00", "dead_end")
    return {"op": "ASSIMILATION", "detail": f"{name}, seen in the caf\u00e9 run"}


def _weakness(number, born, kind, **fields):
    return {"id": number, "type": kind, "detail": f"{number}, seen in the caf\u00e9 run",
            "remediation": {"proposed": "none yet", "goal_id": None}, "first_detected": born, **fields}


@pytest.fixture
def script_run(tmp_path, monkeypatch):
    """script_run(basename, blob, stamp, n): ``blob`` after its own script ran over it at
    ``stamp`` and measured ``n``."""
    def reply(cmd):
        joined = " ".join(map(str, cmd))
        if "meta-backpressure.sh" in joined:
            return 0, '{"rollback_history": []}', ""
        return 0, "[]" if "experience-read.sh" in joined else "{}", ""

    def run(basename, blob, stamp, n):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(stamp)

        doc = tmp_path / basename
        doc.write_bytes(blob)
        if basename == STAGE:
            monkeypatch.setattr(_competence, "datetime", Clock)
            _competence.write_developmental_stage(tmp_path, {
                "average_competence": n / 100, "components": {"tree": n},
                "evidence": {"pipeline_resolved": n},
                "stage_assessment": {"stage": f"stage-{n}", "tree_maturity": n / 100,
                                     "highest_capability": "EXPLOIT", "lowest_capability": "EXPLORE",
                                     "exploration_budget": 1 - n / 100}})
        else:
            monkeypatch.setattr(weakness_signals, "datetime", Clock)
            guards = [{"id": gid, "status": "active", "rule": "r", "utilization": {"times_active": count}}
                      for gid, count in ((f"guard-{n}", 1), ("guard-1", n))]
            (tmp_path / "guardrails.jsonl").write_text(
                "".join(json.dumps(g) + "\n" for g in guards), encoding="utf-8")
            weakness_signals.main(["--world-dir", str(tmp_path), "--report-path", str(doc)], run=reply)
        return doc.read_bytes()
    return run


@pytest.fixture
def two_boxes(script_run):
    """two_boxes(basename) -> (base, older, newer): since the base each box ran the script
    and then wrote one list entry and one note of its own. ``summary`` is a mapping only in
    the index: here it is a line the agent wrote."""
    def build(basename):
        empty = _dump({"weaknesses": [], "schema_operations": {"log": []}})
        base = _by_hand(script_run(basename, empty, T0, 5), basename,
                        _entry("shared", basename), notes="first wording", summary="one line")
        older = _by_hand(script_run(basename, base, T1, 7), basename,
                         _entry("from-older", basename), note_older="older's note")
        newer = _by_hand(script_run(basename, base, T2, 5), basename,
                         _entry("from-newer", basename), note_newer="newer's note")
        return base, older, newer
    return build


def _script_part(blob, basename):
    stamp_key, script_keys, _raw = drv._STAMPED_DOCS[basename]
    doc = yaml.safe_load(blob)
    return {k: doc[k] for k in (stamp_key, *script_keys)}


@hand_written
def test_the_table_names_exactly_what_the_script_writes(basename, script_run):
    """A key the script starts to write and the table does not name would be merged as the
    agent's own text, one number at a time."""
    doc = yaml.safe_load(script_run(basename, b"{}\n", T0, 5))
    assert doc.pop("weaknesses", []) == []   # made empty for the agent to fill
    assert doc == _script_part(_dump(doc), basename)


@hand_written
def test_both_boxes_keep_what_the_agent_wrote_on_each(basename, two_boxes):
    base, older, newer = two_boxes(basename)
    out = yaml.safe_load(_merge_both_ways(basename, older, newer, base))
    assert _entries(out, basename) == [_entry(n, basename) for n in ("shared", "from-older", "from-newer")]
    assert (out["notes"], out["note_older"], out["note_newer"]) == (
        "first wording", "older's note", "newer's note")


@hand_written
def test_what_the_script_computes_is_one_snapshot(basename, two_boxes):
    """The newer run measured the base's numbers again, so only the older copy changed them,
    and a plain three-way merge would take the older run's."""
    base, older, newer = two_boxes(basename)
    out = _merge_both_ways(basename, older, newer, base)
    assert _script_part(out, basename) == _script_part(newer, basename)
    assert _script_part(older, basename) != _script_part(newer, basename)


@hand_written
def test_an_edit_of_the_agents_text_beats_a_copy_that_left_it_alone(basename, two_boxes):
    """The third pair is an agent that wrote while its script did not run, so its copy still
    has the base's stamp."""
    base, older, newer = two_boxes(basename)
    for edited, other in ((older, newer), (newer, older), (base, newer)):
        edited = _by_hand(edited, basename, _entry("with-the-edit", basename), notes="second wording")
        out = yaml.safe_load(_merge_both_ways(basename, edited, other, base))
        assert out["notes"] == "second wording"
        assert _entry("with-the-edit", basename) in _entries(out, basename)


@hand_written
@pytest.mark.parametrize("based", [True, False])
def test_the_newer_wording_stands_where_both_boxes_changed_it(basename, two_boxes, based):
    """Without a common base (both boxes added the file) every difference is such a change."""
    base, older, newer = two_boxes(basename)
    out = yaml.safe_load(_merge_both_ways(
        basename, _by_hand(older, basename, notes="older's wording"),
        _by_hand(newer, basename, notes="newer's wording"), base if based else b""))
    assert out["notes"] == "newer's wording"
    assert [e["detail"].split(",")[0] for e in _entries(out, basename)] == ["shared", "from-older", "from-newer"]


@pytest.mark.parametrize("held", [b"notes: \"x\"\nmore: y\n", b"notes: x\nmore: \"y\"\n"])
def test_a_copy_that_already_holds_the_other_keeps_its_own_bytes(held):
    """The tick puts an unchanged copy back untouched, which keeps the store mirror's
    checksum true; a re-dump would lose these quotes. With one stamp on both copies the byte
    order picks the newer one, and the fuller copy is the older in the first case."""
    base = _stage_doc("2026-12-19T09:00:00", 0.58)
    fuller, other = base + held, base + b"notes: x\n"
    assert (fuller > other) == held.startswith(b"notes: x")
    assert _merge_both_ways(STAGE, fuller, other, base) == fuller


@hand_written
def test_a_missing_entry_or_key_is_not_read_as_a_removal(basename, two_boxes):
    base, older, newer = two_boxes(basename)

    def without_the_shared_text(blob):
        doc = yaml.safe_load(blob)
        del _entries(doc, basename)[0], doc["notes"]
        return _dump(doc)

    for short, full in ((older, newer), (newer, older)):
        out = yaml.safe_load(_merge_both_ways(basename, without_the_shared_text(short), full, base))
        assert _entry("shared", basename) in _entries(out, basename)
        assert out["notes"] == "first wording"


@hand_written
def test_a_copy_stamped_before_the_base_brings_no_old_value_back(basename, script_run):
    """An old store mirror against a newer HEAD: what it holds differently is old, not an
    edit. Control: the same text in a copy stamped after the base does count as one."""
    empty = _dump({"weaknesses": [], "schema_operations": {"log": []}})
    mirror = _by_hand(script_run(basename, empty, T0, 3), basename, notes="old wording")
    base = _by_hand(script_run(basename, mirror, T1, 5), basename, notes="new wording")
    incoming = script_run(basename, base, T2, 7)
    assert _merge_both_ways(basename, mirror, incoming, base) == incoming
    edited = script_run(basename, mirror, "2026-12-02T11:00:00", 3)
    out = _merge_both_ways(basename, edited, incoming, base)
    assert yaml.safe_load(out)["notes"] == "old wording", "the control no longer reads as an edit"


@hand_written
def test_no_order_of_three_merges_loses_what_one_box_wrote(basename, two_boxes):
    """The third copy moved no stamp: the agent wrote and its script did not run."""
    base, older, newer = two_boxes(basename)
    third = _by_hand(base, basename, _entry("from-third", basename), note_third="third's note")
    path = f"agents/x/{basename}"
    for a, b, c in itertools.permutations((older, newer, third)):
        out = yaml.safe_load(drv.merge_bytes(path, drv.merge_bytes(path, a, b, base), c, base))
        assert sorted(e["detail"].split(",")[0] for e in _entries(out, basename)) == [
            "from-newer", "from-older", "from-third", "shared"]
        assert {"note_older", "note_newer", "note_third"} <= set(out)


@hand_written
def test_a_merge_is_written_the_way_the_script_writes(basename, two_boxes, script_run):
    """In another dump style each merge would rewrite every non-ASCII line and the next
    script run would write it back. So the script, run again over the merge, changes
    nothing but its own run counter."""
    base, older, newer = two_boxes(basename)
    out = _merge_both_ways(basename, older, newer, base)
    again = script_run(basename, out, T2, 5)

    def lines(blob):
        return [ln for ln in blob.splitlines() if not ln.startswith(b"analysis_count:")]
    assert lines(again) == lines(out)


def test_a_weakness_both_boxes_edited_stays_one_entry(two_boxes):
    """The older box rewrote a value inside a mapping the newer one left alone, and the newer
    one closed the weakness. The older box also saved the birth time without its quotes, so
    there yaml loads a datetime."""
    base, older, newer = two_boxes(REPORT)

    def edit(blob, **fields):
        doc = yaml.safe_load(blob)
        doc["weaknesses"][0].update(fields)
        return _dump(doc)

    older = edit(older, remediation={"proposed": "rewrite the probe", "goal_id": "g-1"})
    unquoted = older.replace(b"'2026-11-30T09:00:00'", b"2026-11-30T09:00:00")
    assert unquoted != older, "fixture is void: the birth time was not quoted"
    out = yaml.safe_load(_merge_both_ways(REPORT, unquoted, edit(newer, status="closed"), base))
    assert [w["id"] for w in out["weaknesses"]] == ["shared", "from-older", "from-newer"]
    assert out["weaknesses"][0]["remediation"] == {"proposed": "rewrite the probe", "goal_id": "g-1"}
    assert out["weaknesses"][0]["status"] == "closed"


@pytest.mark.parametrize("first,second", [
    (("2026-12-02T10:05:00", "regression"), ("2026-12-03T10:05:00", "dead_end")),
    (("2026-12-02", "dead_end"), ("2026-12-03", "dead_end")),
    (("2026-12-03", "regression"), ("2026-12-03", "dead_end")),
])
def test_two_weaknesses_under_one_number_both_stay_whole(two_boxes, first, second):
    """Each box takes the next free number of its own copy. Read as one entry, the second would
    get the first one's goal, and the first would be gone."""
    base, older, newer = two_boxes(REPORT)
    one = _weakness("wk-002", *first, detail="retry storms", remediation={"goal_id": "g-1"})
    two = _weakness("wk-002", *second, detail="old mirrors")
    older, newer = _by_hand(older, REPORT, one), _by_hand(newer, REPORT, two)
    merged = _merge_both_ways(REPORT, older, newer, base)
    path = f"agents/x/{REPORT}"
    for blob in (merged, drv.merge_bytes(path, merged, older, base), drv.merge_bytes(path, newer, merged, base)):
        both = [w for w in yaml.safe_load(blob)["weaknesses"] if w["id"] == "wk-002"]
        assert sorted(both, key=str) == sorted([one, two], key=str)


def test_a_null_erases_nothing_the_other_copy_holds(two_boxes, script_run):
    base, older, newer = two_boxes(REPORT)

    def nulled(blob):
        doc = yaml.safe_load(blob)
        doc.update(weaknesses=None, notes=None)
        return _dump(doc)

    left_alone = script_run(REPORT, base, T2, 6)      # its list and its note are still the base's
    for ours, theirs in ((nulled(older), newer), (nulled(newer), older), (nulled(older), left_alone)):
        out, full = (yaml.safe_load(b) for b in (_merge_both_ways(REPORT, ours, theirs, base), theirs))
        assert (out["weaknesses"], out["notes"]) == (full["weaknesses"], full["notes"])


@pytest.mark.parametrize("before,after", [([10, 11], [12, 15]), ([0.41, 0.38], [0.52, 0.47])])
def test_a_list_of_numbers_is_one_value(two_boxes, before, after):
    """Two fields of a live report are such lists: figures taken together. Merged entry by
    entry, the figures before and after an edit would come out as one list of four. An empty
    list lacks its figures, and what a copy lacks is no edit."""
    base, older, newer = (_by_hand(b, REPORT, figures=before) for b in two_boxes(REPORT))
    for ours, theirs in ((older, _by_hand(newer, REPORT, figures=after)),
                         (_by_hand(older, REPORT, figures=after), newer),
                         (_by_hand(older, REPORT, figures=after), _by_hand(newer, REPORT, figures=[]))):
        assert yaml.safe_load(_merge_both_ways(REPORT, ours, theirs, base))["figures"] == after


@every_document
def test_a_copy_no_commit_holds_is_left_to_git_unless_a_script_wrote_it_all(basename, two_boxes, monkeypatch):
    """tick_churn_merge.py deletes its copy after a merge, so a wording, a cleared field or a
    comment the merge let go would be gone. An index is rewritten whole by its next recompute."""
    base, older, newer = CASES[INDEX] if basename == INDEX else two_boxes(basename)
    merged = _merge_both_ways(basename, older, newer, base)     # control: with both committed
    monkeypatch.setenv("MIND_MERGE_OURS_UNCOMMITTED", "1")
    if basename == INDEX:
        assert _merge_both_ways(basename, older, newer, base) == merged
        return
    with pytest.raises(ValueError):
        drv.merge_bytes(f"agents/x/{basename}", older, newer, base)


def test_repeated_entries_and_date_keys_in_a_list_survive(two_boxes):
    """Entries with no id are told apart by content. Two equal ones are still two, and
    ``- 2026-12-21: text`` loads with a date for a key, which JSON cannot spell."""
    base, older, newer = two_boxes(STAGE)
    twice = {"op": "ACCOMMODATION", "detail": "seen again"}
    dated = yaml.safe_load("2026-12-21: a dated entry")
    out = yaml.safe_load(_merge_both_ways(
        STAGE, _by_hand(older, STAGE, twice, twice, dated), _by_hand(newer, STAGE, twice), base))
    log = out["schema_operations"]["log"]
    assert (log.count(twice), log.count(dated), len(log)) == (2, 1, 6)


@pytest.mark.skipif(subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
                    reason="git not available")
@pytest.mark.parametrize("routed", [True, False])
def test_live_git_merge(tmp_path, two_boxes, routed):
    """Outcome 1 of  as a REAL merge on the release's own routes. The unrouted run
    is its control: the same merge conflicts on all three paths. A second agent's copies do
    not parse and are edited at both ends: git merges those unrouted, so it must routed."""
    def torn(stamp, last):
        return f"last_updated: '{stamp}'\nnote: seen: twice\na: 1\nb: 2\nc: 3\nlast: {last}\n".encode()

    routes = {f"agents/*/{name} merge=ayoai-ledger" for name in CASES}
    kept = [ln for ln in _RELEASE_ATTRIBUTES.splitlines() if routed or ln not in routes]
    if not routed:
        assert len(kept) == len(_RELEASE_ATTRIBUTES.splitlines()) - len(routes), "a route is missing"
    cases = {INDEX: CASES[INDEX], REPORT: two_boxes(REPORT), STAGE: two_boxes(STAGE)}
    root = tmp_path / "live"
    root.mkdir()
    repo = _init_ledger_repo(root, "\n".join(kept) + "\n")
    agent, second = repo / "agents" / "alpha", repo / "agents" / "bravo"
    res = _diverge_files(repo, {**{agent / name: case for name, case in cases.items()}, **{
        second / name: (torn(T0, "x"), torn(T1, "x"), torn(T0, "y")) for name in CASES}})

    unmerged = set(_git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split())
    for name in CASES:
        assert (second / name).read_bytes() == torn(T1, "y"), name
    if not routed:
        assert res.returncode != 0 and unmerged == {f"agents/alpha/{name}" for name in CASES}
        return
    assert res.returncode == 0 and unmerged == set(), f"{res.stdout}{res.stderr}"
    for name, (base, older, newer) in cases.items():
        assert (agent / name).read_bytes() == _merge_both_ways(name, older, newer, base), name
