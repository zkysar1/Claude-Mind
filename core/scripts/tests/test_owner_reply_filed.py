"""Tests for the owner-reply pointer ().

WHAT THIS PROTECTS
------------------
On 2026-11-09 the owner answered a three-question digest by email. The drain filed
the reply as a directive and nothing tied it to the three question goals the digest
had listed, so the next digest listed them again 11 h after the owner had answered,
and the census read "no owner reply".

The fix is one pointer note per goal the reply's quoted digest lists, ending in the
sentinel line `[appended:owner-reply-filed-<directive>]`, and four readers that honour
it: the 72h escalation digest, the daily completion digest, the pending-question
reader (the census) and nothing else. This file pins each seam.

THE PROPERTIES MOST LIKELY TO BE "SIMPLIFIED" LATER
1. The sentinel is a WHOLE LINE, never a substring (g-375-132, guard-4015): a goal
   note that only MENTIONS the marker must still be listed.
2. Every failure fails toward LISTING the goal: a malformed id, a missing line, a
   predicate that did not import. The owner is told one time too many, never one
   time too few.
3. The digests leave the goal off and COUNT it. Nothing is closed (guard-5063), so
   the "Left off" line must offer no reply-to-close.
4. The extractor reads digest ROWS the composers actually write. A test quotes the
   real composer output, so a changed header reds here and not in production.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _pending_question_goal as pqg  # noqa: E402
import owner_reply_join as orj  # noqa: E402
import test_completion_digest as tcd  # noqa: E402
import test_owner_decided_park as odp  # noqa: E402
from gates import owner_reply_filed as orf  # noqa: E402
from test_completion_digest import world  # noqa: E402,F401  (fixture)
from test_pending_questions_read_goals import filed_body, rd, record, writer  # noqa: E402,F401  (fixtures)
from test_user_blocker_escalation_check import _reply_to_close_offers  # noqa: E402

DIRECTIVE = "g-115-14658"


def _marked_note(directive=DIRECTIVE):
    return "Owner reply filed.\nAuto-signed: a worker Body\n" + orf.sentinel_for(directive)


def _quote(body: str) -> str:
    """The body as a mail client quotes it in a reply."""
    return "\n".join(("> " + ln) if ln else ">" for ln in body.splitlines())


# ═══ 1. the predicate ════════════════════════════════════════════════════════


def _load_append_module():
    spec = importlib.util.spec_from_file_location(
        "goal_field_append_under_test", SCRIPT_DIR / "goal-field-append.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_sentinel_is_the_one_the_append_helper_writes():
    """Lock-step pin: this module copies the writer's sentinel shape, so it is pinned here."""
    gfa = _load_append_module()
    for d in (DIRECTIVE, "g-1-2"):
        assert orf.sentinel_for(d) == gfa.sentinel_for(orf.marker_for(d))
    sentinel = gfa.sentinel_for(orf.marker_for(DIRECTIVE))
    notes = {
        "whole line": "text\n" + sentinel,
        "crlf": "text\r\n" + sentinel + "\r\n",
        "mentioned in a sentence": "see " + sentinel + " in the prose",
        "indented": "text\n  " + sentinel,
        "another directive": "text\n" + gfa.sentinel_for(orf.marker_for("g-9-9")),
    }
    for label, note in notes.items():
        reader_says = orf.owner_reply_ref({"progress_note": note}) == DIRECTIVE
        assert reader_says == gfa.has_sentinel_line(note, sentinel), label


def test_a_whole_line_marker_names_the_directive():
    assert orf.owner_reply_ref({"progress_note": _marked_note()}) == DIRECTIVE
    assert orf.is_owner_reply_filed({"progress_note": _marked_note()}) is True


@pytest.mark.parametrize("note,why", [
    ("see [appended:owner-reply-filed-g-115-14658] in prose", "mentioned inside a sentence"),
    ("  [appended:owner-reply-filed-g-115-14658]", "indented copy"),
    ("[appended:owner-reply-filed-yes]", "names no record"),
    ("[appended:owner-reply-filed-G-115-14658]", "record ids are lowercase"),
    ("[appended:owner-reply-filed-]", "empty id"),
    ("[appended:owner-reply-filed-g-115-14658] trailing", "text after the sentinel"),
    ("[appended:something-else-g-115-14658]", "another marker"),
    ("the owner replied, do not re-ask", "prose with no marker"),
    ("", "empty note"),
])
def test_anything_but_the_declared_line_is_not_a_filed_reply(note, why):
    assert orf.owner_reply_ref({"progress_note": note}) is None, why


@pytest.mark.parametrize("goal", [None, "g-1-1", [], {}, {"progress_note": None},
                                  {"progress_note": ["[appended:owner-reply-filed-g-1-2]"]},
                                  {"progress_note": 7}])
def test_a_non_goal_or_a_non_text_note_is_not_a_filed_reply(goal):
    assert orf.owner_reply_ref(goal) is None


def test_the_last_reply_wins_when_two_were_filed():
    note = orf.sentinel_for("g-1-2") + "\nlater text\n" + orf.sentinel_for("g-3-4")
    assert orf.owner_reply_ref({"progress_note": note}) == "g-3-4"


def test_marker_for_refuses_a_non_goal_id():
    for bad in ("", "yes", "G-1-2", "g-1", None, "g-1-2 "):
        with pytest.raises(ValueError):
            orf.marker_for(bad)


# ═══ 2. which goals a reply names ════════════════════════════════════════════

# The 2026-11-09 shape: a three-question digest quoted under the owner's short answer.
# Every goal's title and description is indented under `   > ` in the digest, so a
# goal id that merely appears in that text must NOT read as a row.
_REPLY_2026_11_09 = """\
Yes to all three. Use the defaults. Also look at g-777-7 for me.

On Mon, Nov 9, 2026 at 2:49 AM The fleet <fleet@example.invalid> wrote:
> 3 goal(s) need something from you. Oldest first.
>
> 1. [g-115-13897]
>    > Question: which pool should the sidecar use?
>    > NEEDS FROM YOU: a choice. Blocked by [g-326-63] and g-999-9.
> 2. [g-374-1348]
>    > Question: keep the old name?
> 3. [g-374-1359]
>    > Question: widen the window?
"""


def test_the_2026_11_09_reply_names_exactly_the_three_digest_rows():
    assert orf.named_goal_ids(_REPLY_2026_11_09) == ["g-115-13897", "g-374-1348", "g-374-1359"]


def test_extraction_reads_what_the_digest_composer_actually_writes():
    """Quote the REAL composer output: a changed row header reds this, not production."""
    mod = odp._load_module()
    goals = [odp._goal("g-115-13897", 40.0), odp._goal("g-374-1348", 30.0), odp._goal("g-374-1359", 20.0)]
    goals[0]["description"] = "Compare with [g-326-63] before choosing. " * 3
    batch = [({"aspiration_id": "asp-1"}, g, age, "blocked_since")
             for g, age in zip(goals, (40.0, 30.0, 20.0))]
    body = mod._compose_digest_body(batch, 72.0)
    assert orf.named_goal_ids(_quote(body)) == ["g-115-13897", "g-374-1348", "g-374-1359"]
    # ...and the unquoted digest, as the agent's own copy reads, names nothing: only a QUOTED row counts.
    assert orf.named_goal_ids(body) == []


def test_the_completion_digest_bold_row_shape_is_read_too():
    quoted = "> 1. **g-1-1** NEW Ship it  _( assigned to you, 3d old, asp-1 )_\n> 2. **g-2-2** Fix it\n"
    assert orf.named_goal_ids(quoted) == ["g-1-1", "g-2-2"]


def test_a_nested_quote_a_repeat_and_crlf_are_handled():
    text = "> > 1. [g-1-1]\r\n>> 2. [g-2-2]\r\n> 1. [g-1-1]\r\n"
    assert orf.named_goal_ids(text) == ["g-1-1", "g-2-2"]


@pytest.mark.parametrize("text,why", [
    ("1. [g-1-1]", "an unquoted numbered list is the owner's own words"),
    ("> see [g-1-1] for context", "a mention inside a quoted line is not a row"),
    ("> [g-1-1] mid line", "a row needs its number"),
    (">    > 1. [g-1-1]", "indented quoted goal text is never a row"),
    ("> 1. [g-1-1", "an unclosed bracket"),
    ("> 1. [G-1-1]", "ids are lowercase"),
    ("", "empty"),
    ("> For anyone under 18. Then [g-1-1] applies.", "a number that ends a clause is not an item marker"),
    ("> 1. HIGH, open 7.8 days: see goal g-1-1 for context", "a bare id inside an item is a mention"),
    ("> 1. " + "lead-in " * 20 + "(g-1-1)", "an id past the item head is a citation, not the item's own"),
    ("> Version 2.0 (g-1-1)", "a decimal is not an item marker"),
])
def test_text_that_is_not_a_digest_row_names_nothing(text, why):
    assert orf.named_goal_ids(text) == [], why


@pytest.mark.parametrize("text", [
    "> 1. g-1-1 — the question",
    "> 1) (g-1-1): a parenthesis ordinal",
    "> Some intro text. 1. HIGH, open 2 days (g-1-1)",
    "> 1. HIGH, open 2 days\n> (g-1-1): the id wrapped onto the next line",
    "> a\n>\n> 1. [g-1-1]",
], ids=["bare-opening", "paren-ordinal", "mid-line-after-sentence", "wrapped-id", "later-paragraph"])
def test_a_listed_goal_is_named_in_each_shape_a_digest_is_written_in(text):
    assert orf.named_goal_ids(text) == ["g-1-1"]


# A digest the agent WROTE rather than a script composed: no row per line, the numbered items run
# inline inside hard-wrapped paragraphs, each opening "N. PRIORITY, from <agent>, open <days> (<id>)",
# and an item cites another goal in passing. The 2026-11-09 reply answered one of these and the
# extractor, which knew only the two composer shapes, named nothing from it. The shape is the real
# one; the words are invented.
_REPLY_PROSE_DIGEST = """\
Yes to the first, no to the second. Also see g-777-7 and g-888-8 for me.

On Sun, Nov 8, 2026, 9:49 PM <fleet@example.invalid> wrote:

> Three questions only you can answer (oldest 7.8 days)
>
> 2026-11-09 02:49:09 UTC
> Three of the fleet's open questions need a decision only you can make, and
> the oldest has now waited a week. Each is a goal in the shared queue; reply
> with the number and your answer. 1. HIGH, from alpha, open 7.8 days
> (g-101-1): may the sidecar use the shared pool? The earlier request is
> archived in goal g-102-2. Yes: it is used. No: it stays off. 2. MEDIUM, from
> alpha, open 4.8 days (g-103-3), your call with counsel: is the new wording
> acceptable for anyone under 18. Whatever they ask, the rule holds. 3. MEDIUM,
> from alpha, open 4.5 days (g-105-5): keep the old name? Seven other open
> questions each carry a default the fleet already took.
>
> Reply to this email to send a message to the agent.
"""


def test_a_digest_written_by_hand_is_read_item_by_item():
    assert orf.named_goal_ids(_REPLY_PROSE_DIGEST) == ["g-101-1", "g-103-3", "g-105-5"]


def test_an_id_cited_in_passing_is_quoted_but_never_named():
    quoted = orf.quoted_goal_ids(_REPLY_PROSE_DIGEST)
    assert quoted == ["g-101-1", "g-102-2", "g-103-3", "g-105-5"]
    assert "g-102-2" not in orf.named_goal_ids(_REPLY_PROSE_DIGEST)
    # the owner's own words cite goals too, and are not a quoted line
    assert "g-777-7" not in quoted and orf.quoted_goal_ids(None) == []


def test_a_numbered_list_inside_a_goals_own_indented_text_is_not_a_listing():
    """The composer collapses a description onto one indented line, ordinals and all."""
    text = ("> 1. [g-1-1]\n"
            ">    > Steps to consider: 1. [g-9-9] first thing 2. [g-8-8] second thing\n"
            "> 2. [g-2-2]\n")
    assert orf.named_goal_ids(text) == ["g-1-1", "g-2-2"]


def test_a_non_string_names_nothing():
    assert orf.named_goal_ids(None) == [] and orf.named_goal_ids(5) == []


# ═══ 3. the drain helper ═════════════════════════════════════════════════════


class _Store:
    """An in-memory goal store behind the two seams `join` takes."""

    def __init__(self, rows, append_error=None, read_error=()):
        self.rows, self.append_error, self.read_error = rows, append_error, set(read_error)
        self.appended = []
        self.reads = []

    def read(self, gid):
        self.reads.append(gid)
        if gid in self.read_error:
            return None, "read rc=1: boom"
        return list(self.rows.get(gid, [])), None

    def append(self, gid, source, directive, note):
        self.appended.append((gid, source, directive, note))
        err = self.append_error.get(gid) if isinstance(self.append_error, dict) else self.append_error
        if err == "already":
            return False, None
        return (None, err) if err else (True, None)


def _row(gid, status="pending", source="world"):
    return {"goal_id": gid, "status": status, "source": source}


def _join(store, text=_REPLY_2026_11_09, **kw):
    return orj.join(DIRECTIVE, text, read=store.read, append=store.append, **kw)


def _fixture_store(**kw):
    return _Store({DIRECTIVE: [_row(DIRECTIVE)],
                   "g-115-13897": [_row("g-115-13897")],
                   "g-374-1348": [_row("g-374-1348", status="in-progress", source="agent")],
                   "g-374-1359": [_row("g-374-1359", status="completed")]}, **kw)


def test_the_join_annotates_each_open_goal_and_skips_the_rest():
    store = _fixture_store()
    rep, rc = _join(store)
    assert rc == 0
    assert rep["named"] == ["g-115-13897", "g-374-1348", "g-374-1359"]
    assert [a["goal_id"] for a in rep["annotated"]] == ["g-115-13897", "g-374-1348"]
    assert rep["skipped_terminal"] == [{"goal_id": "g-374-1359", "status": "completed"}]
    # each write names the goal's OWN source and carries the directive and the marker
    assert [(g, s, d) for g, s, d, _n in store.appended] == [
        ("g-115-13897", "world", DIRECTIVE), ("g-374-1348", "agent", DIRECTIVE)]
    note = store.appended[0][3]
    assert DIRECTIVE in note and "closes nothing" in note and "@" not in note


def test_the_note_carries_the_manifest_stem_when_given():
    store = _fixture_store()
    _join(store, manifest_stem="a" * 40)
    assert "source manifest " + "a" * 40 in store.appended[0][3]


def test_a_rerun_reports_already_and_changes_nothing():
    store = _fixture_store(append_error="already")
    rep, rc = _join(store)
    assert rc == 0 and rep["annotated"] == []
    assert [a["goal_id"] for a in rep["already"]] == ["g-115-13897", "g-374-1348"]


def test_a_dry_run_writes_nothing():
    store = _fixture_store()
    rep, rc = _join(store, dry_run=True)
    assert rc == 0 and store.appended == []
    assert [w["goal_id"] for w in rep["would_annotate"]] == ["g-115-13897", "g-374-1348"]
    assert rep["annotated"] == []


def test_one_failed_write_is_reported_and_the_rest_still_land():
    store = _fixture_store(append_error={"g-115-13897": "append rc=7: verify failed"})
    rep, rc = _join(store)
    assert rc == 1
    assert [f["goal_id"] for f in rep["failed"]] == ["g-115-13897"]
    assert [a["goal_id"] for a in rep["annotated"]] == ["g-374-1348"]


def test_an_unreadable_goal_is_failed_not_skipped():
    store = _fixture_store(read_error=("g-374-1348",))
    rep, rc = _join(store)
    assert rc == 1 and [f["goal_id"] for f in rep["failed"]] == ["g-374-1348"]
    assert "g-374-1348" not in [a["goal_id"] for a in rep["annotated"]]


def test_a_goal_in_no_store_is_not_found_and_is_not_a_failure():
    """Closed 72 h ago and evicted: a reply quoting it is ordinary and there is nothing to write to."""
    store = _fixture_store()
    del store.rows["g-374-1348"]
    rep, rc = _join(store)
    assert rc == 0 and rep["not_found"] == ["g-374-1348"]


def test_the_directive_is_never_annotated_with_itself():
    store = _fixture_store()
    rep, _ = _join(store, text="> 1. [%s]\n> 2. [g-115-13897]\n" % DIRECTIVE)
    assert rep["named"] == ["g-115-13897"]


@pytest.mark.parametrize("rows", [
    {}, {DIRECTIVE: []},
    {DIRECTIVE: [_row(DIRECTIVE), _row(DIRECTIVE, source="agent")]},
], ids=["unknown", "empty", "ambiguous"])
def test_nothing_is_written_when_the_directive_is_not_one_record_on_the_store(rows):
    """A pointer to a directive that never landed would leave a question unasked for good."""
    store = _Store(rows)
    rep, rc = _join(store)
    assert rc == 3 and store.appended == [] and "nothing written" in rep["error"]
    assert store.reads == [DIRECTIVE]


def test_nothing_is_written_when_the_directive_cannot_be_read():
    store = _Store({}, read_error=(DIRECTIVE,))
    rep, rc = _join(store)
    assert rc == 3 and store.appended == [] and "could not be read" in rep["error"]


def test_a_superseded_pointer_beside_a_live_copy_is_one_record():
    rows = [_row("g-1-1", status="superseded"), _row("g-1-1", status="pending")]
    assert orj.classify(rows) == ("open", "world", "pending")
    assert orj.classify([_row("g-1-1", status="superseded")])[0] == "terminal"
    assert orj.classify([_row("g-1-1"), _row("g-1-1", source="agent")])[0] == "ambiguous"
    assert orj.classify([])[0] == "not_found"


def test_a_record_with_no_usable_source_is_failed_and_nothing_is_written():
    store = _Store({DIRECTIVE: [_row(DIRECTIVE)], "g-1-1": [{"goal_id": "g-1-1", "status": "pending"}]})
    rep, rc = _join(store, text="> 1. [g-1-1]\n")
    assert rc == 1 and store.appended == [] and rep["failed"][0]["goal_id"] == "g-1-1"


def test_terminal_statuses_come_from_the_owner_of_the_status_set():
    from aspirations import TERMINAL_GOAL_STATUSES
    for st in TERMINAL_GOAL_STATUSES:
        assert orj.classify([_row("g-1-1", status=st)])[0] == "terminal", st
    for st in ("pending", "in-progress", "blocked", "candidate"):
        assert orj.classify([_row("g-1-1", status=st)])[0] == "open", st


def _tomb(gid, terminal_status="completed"):
    """The row the goal store returns for an EVICTED goal: no status, no description, only the census."""
    return {"goal_id": gid, "asp_id": "asp-1", "disposition": "evicted",
            "terminal_status": terminal_status, "source": "world:archived_census",
            "census": "archived_census.evicted_ids"}


def test_an_evicted_goal_tombstone_is_closed_and_never_open():
    """Read as open it has no usable source, and every reply quoting a goal closed 72 h ago failed."""
    assert orj.classify([_tomb("g-1-1")]) == ("terminal", None, "completed")
    assert orj.classify([_tomb("g-1-1", "skipped")]) == ("terminal", None, "skipped")
    # the disposition alone decides it: a census bucket this code has never heard of is still closed
    assert orj.classify([_tomb("g-1-1", "some-future-bucket")])[0] == "terminal"
    assert orj.classify([{"goal_id": "g-1-1", "disposition": "evicted"}]) == ("terminal", None, "evicted")
    # a tombstone for a superseded id is the same kind of non-record as a live superseded pointer
    assert orj.classify([_tomb("g-1-1", "superseded")])[0] == "terminal"


def test_the_2026_11_09_goals_as_the_store_returns_them_today_join_clean():
    """The real replay: the directive and two of the three question goals are tombstones, the third a skipped record."""
    store = _Store({DIRECTIVE: [_tomb(DIRECTIVE)],
                    "g-115-13897": [_row("g-115-13897", status="skipped")],
                    "g-374-1348": [_tomb("g-374-1348")],
                    "g-374-1359": [_tomb("g-374-1359")]})
    rep, rc = _join(store)
    assert rc == 0, rep
    assert store.appended == [] and rep["failed"] == [] and rep["annotated"] == []
    assert rep["skipped_terminal"] == [
        {"goal_id": "g-115-13897", "status": "skipped"},
        {"goal_id": "g-374-1348", "status": "completed"},
        {"goal_id": "g-374-1359", "status": "completed"}]


def test_a_tombstone_beside_a_live_goal_does_not_stop_the_live_one_being_annotated():
    store = _Store({DIRECTIVE: [_row(DIRECTIVE)],
                    "g-115-13897": [_row("g-115-13897")],
                    "g-374-1348": [_tomb("g-374-1348")],
                    "g-374-1359": [_row("g-374-1359", status="blocked")]})
    rep, rc = _join(store)
    assert rc == 0
    assert [a["goal_id"] for a in rep["annotated"]] == ["g-115-13897", "g-374-1359"]
    assert [s["goal_id"] for s in rep["skipped_terminal"]] == ["g-374-1348"]


def _fake_run(rc=0, out="", err=""):
    calls = []

    def run(argv, stdin_text=None):
        calls.append((argv, stdin_text))
        return SimpleNamespace(returncode=rc, stdout=out.encode(), stderr=err.encode())

    return run, calls


def test_a_query_that_matches_nothing_reads_as_empty_not_as_a_failed_read(monkeypatch):
    err = json.dumps({"error": "agent_queue_unverified_empty", "detail": "no goal matched"})
    run, _ = _fake_run(rc=1, err=err)
    monkeypatch.setattr(orj, "_run", run)
    assert orj.read_rows("g-1-1") == ([], None)


def test_any_other_query_failure_is_a_failed_read(monkeypatch):
    run, _ = _fake_run(rc=1, err="daemon down")
    monkeypatch.setattr(orj, "_run", run)
    rows, err = orj.read_rows("g-1-1")
    assert rows is None and "daemon down" in err
    run, _ = _fake_run(rc=0, out="not json")
    monkeypatch.setattr(orj, "_run", run)
    assert orj.read_rows("g-1-1")[0] is None


def test_the_append_call_uses_the_marker_the_readers_look_for(monkeypatch):
    run, calls = _fake_run(out=json.dumps({"ok": True, "changed": True}))
    monkeypatch.setattr(orj, "_run", run)
    assert orj.append_pointer("g-1-1", "agent", DIRECTIVE, "the note") == (True, None)
    argv, stdin_text = calls[0]
    assert [str(a) for a in argv[-6:]] == ["--source", "agent", "g-1-1", "progress_note",
                                           "owner-reply-filed-" + DIRECTIVE, "--value-stdin"]
    assert stdin_text == "the note"
    # the sentinel the script will write is the line the readers accept
    assert orf.sentinel_for(DIRECTIVE) == "[appended:" + "owner-reply-filed-" + DIRECTIVE + "]"


def test_a_write_that_cannot_be_read_back_is_not_a_success(monkeypatch):
    for out in ("garbage", json.dumps({"ok": False}), json.dumps(["x"])):
        run, _ = _fake_run(out=out)
        monkeypatch.setattr(orj, "_run", run)
        changed, err = orj.append_pointer("g-1-1", "world", DIRECTIVE, "n")
        assert changed is None and err, out
    run, _ = _fake_run(rc=7, err="verify failed")
    monkeypatch.setattr(orj, "_run", run)
    assert orj.append_pointer("g-1-1", "world", DIRECTIVE, "n")[0] is None


def test_the_cli_refuses_a_directive_that_is_not_a_goal_id(tmp_path, capsys):
    f = tmp_path / "reply.txt"
    f.write_text(_REPLY_2026_11_09, encoding="utf-8")
    assert orj.main(["--directive", "yes", "--text-file", str(f), "--dry-run"]) == orj.RC_USAGE


def test_a_hand_written_digest_reply_annotates_its_items_and_reports_the_goal_it_only_cited():
    store = _Store({DIRECTIVE: [_row(DIRECTIVE)], "g-101-1": [_row("g-101-1")],
                    "g-103-3": [_row("g-103-3")], "g-105-5": [_row("g-105-5", status="blocked")]})
    rep, rc = _join(store, text=_REPLY_PROSE_DIGEST)
    assert rc == 0, rep
    assert [a["goal_id"] for a in rep["annotated"]] == ["g-101-1", "g-103-3", "g-105-5"]
    assert rep["mentioned_only"] == ["g-102-2"]
    # the cited goal is neither read nor written: a citation is not a listing
    assert "g-102-2" not in store.reads and all(a[0] != "g-102-2" for a in store.appended)


def test_quoted_ids_that_no_item_lists_are_reported_not_passed_as_a_clean_no_op():
    store = _fixture_store()
    rep, rc = _join(store, text="> We spoke about g-115-13897 and g-374-1348 earlier.\n")
    assert rc == 0 and rep["named"] == [] and store.appended == []
    assert rep["mentioned_only"] == ["g-115-13897", "g-374-1348"]
    # the directive is never reported as a goal the reply merely cites
    rep, _ = _join(store, text="> and %s too\n" % DIRECTIVE)
    assert rep["mentioned_only"] == []


def test_the_cli_says_so_on_stderr_when_ids_are_quoted_and_no_item_lists_one(tmp_path, capsys, monkeypatch):
    f = tmp_path / "reply.txt"
    f.write_text("> see g-1-1\n", encoding="utf-8")
    monkeypatch.setattr(orj, "join", lambda *a, **k: (
        {"directive": DIRECTIVE, "named": [], "mentioned_only": ["g-1-1"], "failed": []}, orj.RC_OK))
    assert orj.main(["--directive", DIRECTIVE, "--text-file", str(f)]) == orj.RC_OK
    assert "no numbered item lists one" in capsys.readouterr().err
    monkeypatch.setattr(orj, "join", lambda *a, **k: (
        {"directive": DIRECTIVE, "named": ["g-1-1"], "mentioned_only": ["g-2-2"], "failed": []}, orj.RC_OK))
    assert orj.main(["--directive", DIRECTIVE, "--text-file", str(f)]) == orj.RC_OK
    assert capsys.readouterr().err == ""


# ═══ 4. the reader (the census sees the pointer) ═════════════════════════════


def _question_goal(**extra):
    g = {"origin_signal": "pending_question:pq-x", "title": "Question: q?", "goal_id": "g-1-1",
         "status": "pending",
         "description": "x\n\nQUESTION: q?\n\nfiled through pending-questions-add.sh"}
    g.update(extra)
    return g


def test_a_pending_question_with_a_filed_reply_carries_the_directive():
    e = pqg.entry_from_goal(_question_goal(progress_note=_marked_note()))
    assert e["status"] == "pending" and e["owner_reply_filed"] == DIRECTIVE


def test_the_key_is_absent_without_a_marker_and_on_a_settled_question():
    assert "owner_reply_filed" not in pqg.entry_from_goal(_question_goal())
    assert "owner_reply_filed" not in pqg.entry_from_goal(_question_goal(
        progress_note="it was mentioned [appended:owner-reply-filed-g-1-2] here"))
    done = pqg.entry_from_goal(_question_goal(progress_note=_marked_note(), status="completed",
                                              outcome_note="CLOSED by bravo at 2026-11-10T01:02:03: ok"))
    assert done["status"] == "resolved" and "owner_reply_filed" not in done


def test_the_question_module_still_loads_when_the_predicate_cannot_import(monkeypatch):
    monkeypatch.setitem(sys.modules, "gates.owner_reply_filed", None)
    spec = importlib.util.spec_from_file_location("pqg_degraded", SCRIPT_DIR / "_pending_question_goal.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.OWNER_REPLY_PREDICATE_LOADED is False
    e = mod.entry_from_goal(_question_goal(progress_note=_marked_note()))
    assert e["status"] == "pending" and "owner_reply_filed" not in e   # listed, the safe direction


def _with_gates(reader):
    """Give the reader's sandbox the predicate module, the way production has it."""
    gates = reader.dir / "gates"
    gates.mkdir()
    shutil.copy(SCRIPT_DIR / "gates" / "owner_reply_filed.py", gates / "owner_reply_filed.py")


def test_the_real_reader_hands_the_census_the_directive(rd, writer):
    _with_gates(rd)
    body = filed_body(writer, "pq-replied")
    rd.set_goals([record(body, "g-100-60", progress_note=_marked_note()),
                  record(filed_body(writer, "pq-waiting"), "g-100-61")])
    rc, out, err = rd.run()
    assert rc == 0, err
    by_id = {e["id"]: e for e in out}
    assert by_id["pq-replied"]["owner_reply_filed"] == DIRECTIVE
    assert by_id["pq-replied"]["status"] == "pending"            # still pending: only the digests stop asking
    assert "owner_reply_filed" not in by_id["pq-waiting"]


def test_the_real_reader_lists_everything_when_the_predicate_is_missing(rd, writer):
    body = filed_body(writer, "pq-replied")        # no gates/ in the sandbox: the import fails open
    rd.set_goals([record(body, "g-100-62", progress_note=_marked_note())])
    rc, out, err = rd.run()
    assert rc == 0, err
    assert out[0]["status"] == "pending" and "owner_reply_filed" not in out[0]


# ═══ 5. the 72h escalation digest ════════════════════════════════════════════


def _user_goal(gid, age, note=None, **kw):
    g = odp._goal(gid, age, participants=("agent", "user"), **kw)
    if note is not None:
        g["progress_note"] = note
    return g


def test_a_goal_whose_reply_is_filed_is_left_off_counted_and_not_closed(tmp_path):
    out = odp._run(tmp_path, [_user_goal("g-answered", 60, _marked_note()),
                              _user_goal("g-waiting", 50)])
    answered = odp._by_id(out, "g-answered")
    assert answered["action"] == "skip" and answered["reason"] == "owner_reply_filed"
    assert answered["owner_reply_directive"] == DIRECTIVE
    assert odp._by_id(out, "g-waiting")["action"] == "would_escalate"
    assert out["eligible"] == 1
    assert out["skipped"]["owner_reply_filed"] == 1
    assert out["owner_reply_filed"] == [{"goal_id": "g-answered", "ref": DIRECTIVE}]
    assert out["population"]["owner_reply_predicate_loaded"] is True


def test_a_note_that_only_mentions_the_marker_is_still_listed(tmp_path):
    out = odp._run(tmp_path, [_user_goal("g-prose", 60, "the owner said do not re-ask, see "
                                         + orf.sentinel_for(DIRECTIVE) + " later")])
    assert odp._by_id(out, "g-prose")["action"] == "would_escalate"
    assert out["skipped"]["owner_reply_filed"] == 0 and out["owner_reply_filed"] == []


def test_a_human_blocked_goal_with_a_filed_reply_is_left_off_on_the_second_leg_too(tmp_path):
    g = odp._goal("g-hb", 60, defer="human_blocked: needs the owner's pick")
    g["progress_note"] = _marked_note()
    out = odp._run(tmp_path, [g])
    rec = odp._by_id(out, "g-hb")
    assert rec["action"] == "skip" and rec["reason"] == "owner_reply_filed"
    assert rec["shape"] == "human-blocked-defer"


def _run_without_the_predicate(tmp_path, goals):
    """The script with `gates.owner_reply_filed` unimportable: a degraded sweep."""
    (tmp_path / "w.jsonl").write_text(json.dumps(
        {"id": "asp-999", "status": "active", "title": "t", "goals": goals}) + "\n", encoding="utf-8")
    (tmp_path / "a.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "b.json").write_text("[]", encoding="utf-8")
    code = ("import sys, runpy; sys.modules['gates.owner_reply_filed'] = None; "
            "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')")
    proc = subprocess.run(
        [sys.executable, "-c", code, str(odp.SCRIPT), "--agent", "testagent",
         "--world-aspirations", str(tmp_path / "w.jsonl"),
         "--agent-aspirations", str(tmp_path / "a.jsonl"),
         "--board-escalation-log", str(tmp_path / "b.json"), "--no-email", "--no-board"],
        capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout), proc.stderr


def test_a_sweep_that_cannot_import_the_predicate_lists_everything_and_says_so(tmp_path):
    out, err = _run_without_the_predicate(tmp_path, [_user_goal("g-answered", 60, _marked_note())])
    assert odp._by_id(out, "g-answered")["action"] == "would_escalate"
    assert out["population"]["owner_reply_predicate_loaded"] is False
    assert "owner_reply_filed" in err


def _batch(*ids):
    return [({"aspiration_id": "asp-1"}, odp._goal(g, 60.0), 60.0, "blocked_since") for g in ids]


def test_the_digest_says_how_many_were_left_off_and_names_only_the_directive():
    mod = odp._load_module()
    body = mod._compose_digest_body(_batch("g-waiting"), 72.0, (3, [DIRECTIVE]))
    assert "Left off this list: 3 goal(s) your reply is already filed against (directive %s)." % DIRECTIVE in body
    assert "g-answered" not in body
    assert _reply_to_close_offers(body) == []
    # Without anything left off the body is byte-for-byte the one every earlier caller got.
    assert "Left off this list" not in mod._compose_digest_body(_batch("g-waiting"), 72.0)
    assert mod._compose_digest_body(_batch("g-waiting"), 72.0) == mod._compose_digest_body(
        _batch("g-waiting"), 72.0, (0, []))


def test_the_all_clear_says_it_too_and_keeps_its_old_shape_when_nothing_was_left_off():
    mod = odp._load_module()
    plain = mod._compose_all_clear_body(72.0)
    assert plain == mod._compose_all_clear_body(72.0, (0, []))
    body = mod._compose_all_clear_body(72.0, (2, [DIRECTIVE, "g-9-9"]))
    assert "Left off this list: 2 goal(s)" in body and "%s, g-9-9" % DIRECTIVE in body
    assert body.count("Next check-in in about 72 hours.") == 1
    assert _reply_to_close_offers(body) == []


def test_the_footer_no_longer_promises_a_reply_changes_nothing_and_still_offers_no_close():
    mod = odp._load_module()
    body = mod._compose_digest_body(_batch("g-waiting"), 72.0)
    assert "changes nothing on this list" not in " ".join(body.split())
    assert "Goals your reply names leave the next list and stay open" in " ".join(body.split())
    assert "TELL THE AGENT" in body and _reply_to_close_offers(body) == []


# ═══ 6. the daily completion digest ══════════════════════════════════════════


def _pq_rows(*rows):
    def fake(script, *args, **kw):
        if str(script).endswith("pending-questions-read.sh"):
            return tcd._Ran(json.dumps(list(rows)))
        return None

    return fake


def _pq(qid, **kw):
    return {"id": qid, "status": "pending", "agent": "alpha", "question": "Which pool?",
            "default_action": "keep the old one", "created": "2026-08-10T00:00:00", **kw}


def test_a_question_whose_reply_is_filed_is_left_off_the_owner_list(world, monkeypatch):
    monkeypatch.setattr(tcd.cd, "_bash", _pq_rows(_pq("pq-answered", owner_reply_filed=DIRECTIVE),
                                                  _pq("pq-waiting")))
    tcd._write(world, [{"id": "asp-1", "title": "t", "status": "active", "goals": [tcd._goal("g-1-1", "pending")]}])
    data = tcd.cd.gather(world, "alpha", tcd.SINCE, tcd.NOW, 10)
    assert [q["id"] for q in data["pqs"]] == ["pq-waiting"]
    assert data["pqs_replied"] == [{"id": "pq-answered", "agent": "alpha", "ref": DIRECTIVE}]
    assert data["owner_reply_predicate_loaded"] is True
    for text in (tcd.cd.render(data, agent="alpha", since=tcd.SINCE, now=tcd.NOW, notes="", max_items=10),
                 tcd.cd.render_html(data, agent="alpha", since=tcd.SINCE, now=tcd.NOW, notes="", max_items=10)):
        assert "pq-waiting" in text and "pq-answered" not in text
        assert "Left off this list: 1 item(s) your reply is already filed against (directive %s)" % DIRECTIVE in text
    assert _reply_to_close_offers(tcd.cd._left_off_line(data)) == []


def test_a_goal_whose_reply_is_filed_is_left_off_both_needs_legs(world, monkeypatch):
    monkeypatch.setattr(tcd.cd, "_bash", tcd._bash_ok_empty)
    tcd._write(world, [{"id": "asp-1", "title": "t", "status": "active", "goals": [
        tcd._goal("g-1-1", "pending", participants=["agent", "user"], progress_note=_marked_note()),
        tcd._goal("g-1-2", "pending", defer_reason="human_blocked: needs a click", progress_note=_marked_note()),
        tcd._goal("g-1-3", "pending", participants=["agent", "user"]),
    ]}])
    data = tcd.cd.gather(world, "alpha", tcd.SINCE, tcd.NOW, 10)
    assert [n["id"] for n in data["needs"]] == ["g-1-3"]
    assert sorted(r["id"] for r in data["needs_replied"]) == ["g-1-1", "g-1-2"]
    md = tcd.cd.render(data, agent="alpha", since=tcd.SINCE, now=tcd.NOW, notes="", max_items=10)
    asks = md[md.index("## Needs you"):md.index("## Blocked")]
    assert "Left off this list: 2 item(s)" in asks and "g-1-3" in asks
    assert "g-1-1" not in asks and "g-1-2" not in asks
    # The Blocked section is the queue's own status, not an ask: a goal that IS deferred on a
    # human gate stays there until an agent clears the defer, so the report agrees with the queue.
    assert "g-1-2" in md[md.index("## Blocked"):]


def test_a_note_that_only_mentions_the_marker_keeps_the_goal_on_the_list(world, monkeypatch):
    monkeypatch.setattr(tcd.cd, "_bash", tcd._bash_ok_empty)
    tcd._write(world, [{"id": "asp-1", "title": "t", "status": "active", "goals": [
        tcd._goal("g-1-1", "pending", participants=["agent", "user"],
                  progress_note="mentions " + orf.sentinel_for(DIRECTIVE) + " in a sentence")]}])
    data = tcd.cd.gather(world, "alpha", tcd.SINCE, tcd.NOW, 10)
    assert [n["id"] for n in data["needs"]] == ["g-1-1"] and data["needs_replied"] == []


def test_nothing_left_off_means_no_line_in_either_twin(world, monkeypatch):
    monkeypatch.setattr(tcd.cd, "_bash", _pq_rows(_pq("pq-waiting")))
    tcd._write(world, [{"id": "asp-1", "title": "t", "status": "active", "goals": [tcd._goal("g-1-1", "pending")]}])
    data = tcd.cd.gather(world, "alpha", tcd.SINCE, tcd.NOW, 10)
    assert tcd.cd._left_off_line(data) == ""
    assert "Left off this list" not in tcd.cd.render(data, agent="alpha", since=tcd.SINCE, now=tcd.NOW,
                                                     notes="", max_items=10)
    assert "Left off this list" not in tcd.cd.render_html(data, agent="alpha", since=tcd.SINCE, now=tcd.NOW,
                                                          notes="", max_items=10)


def test_the_digest_still_loads_when_the_predicate_cannot_import(monkeypatch):
    monkeypatch.setitem(sys.modules, "gates.owner_reply_filed", None)
    spec = importlib.util.spec_from_file_location("cd_degraded", SCRIPT_DIR / "completion_digest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._OWNER_REPLY_LOADED is False
    assert mod.owner_reply_ref({"progress_note": _marked_note()}) is None   # listed, the safe direction
