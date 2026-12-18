"""test_narrative_clobber_audit.py —  regression suite.

WHAT THIS PINS. `narrative-clobber-audit.py` asks whether a narrative write
destroyed the note it replaced. Its predicate is CONTAINMENT (does the pre-write
text still appear in the post-write text), which is right and must not be
weakened — a length delta misses the same-size clobber the audit's own docstring
records at +11 chars. But containment is NECESSARY, NOT SUFFICIENT: two
SANCTIONED writes also fail it, and before this goal both were reported as data
loss.

WHY THE OVER-REPORT WAS NOT MERELY NOISE, which is the part worth carrying.
`if clob:` is the ONLY branch that prints the recovery footer, and that footer
sits one line away from `history.py restore` / `history-restore.sh` — destructive
CLI siblings of a safe module function with the identical name, which have caught
three agents (guard-5651, guard-4165; one truncated a live 18MB store by 7.5MB).
So every false positive walked an agent up to the trap. Measured 2026-09-01 on
two boxes independently: cc-07 6 of 6 flagged rows sanctioned, cc-02 4 of 5.
Real data loss on cc-07: ZERO.

THE ASYMMETRY THAT SHAPES EVERY TEST BELOW. This code is an EXEMPTER, not a
detector. A detector that over-matches is noisy and self-announcing; an exempter
that over-matches is a SILENT FALSE MISS that disables the protection (guard-4015).
So the tests that matter most are the ones asserting the exemption does NOT fire:
`test_marker_quoted_in_prose_does_not_exempt` and
`test_recurring_but_hand_written_pre_stays_clobbered`. If those two ever go green
by accident the audit still reports "clean" while blind.

THE TIGHTENING, and why it is deliberately narrower than the filing asked for.
g-115-8514's scope addition proposed skipping rows where `recurring` is true and
the post note carries the closure-evidence marker. That is too broad. The
mechanism's own rule (guard-5679) is that a note WITHOUT the auto stamp was
hand-written and must never be superseded — and closure-evidence-write.sh's
recurring branch has no never-clobber test to enforce it, so it CAN silently
destroy a hand-written note (guard-5049, tracked as g-115-7733). Keying on
`recurring` alone would have hidden that live defect, which is the one TRUE
positive in this class. The exemption therefore requires the auto stamp on the
DESTROYED note.

THE BASH TWIN. `_has_auto_marker` mirrors closure-evidence-write.sh::_ce_marker_ach,
which shipped this same anchoring fix for this same reason (g-115-7853). Two
consumers of one marker convention is exactly the shape guard-4015's corollary
warns about, so `test_marker_constants_match_the_bash_twin` is a drift tripwire:
if either side re-spells the token, this fails rather than one side silently
exempting things the other does not.
"""
import gc
import importlib.util
import json
import pathlib
import re
import sys
import types
import weakref

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parent.parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))


def _load():
    """Import the audit by path — its filename has hyphens, so no plain import."""
    spec = importlib.util.spec_from_file_location(
        "narrative_clobber_audit", _SCRIPTS / "narrative-clobber-audit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


nca = _load()

# A properly-shaped stamp, as closure-evidence-write.sh actually writes it.
AUTO_STAMP = ("[closure-evidence:auto] written 2026-09-01T02:02:48 by "
              "closure-evidence-write.sh (achievedCount=407)")


def _auto_note(body="prior occurrence body"):
    return "%s\n\n%s" % (body, AUTO_STAMP)


# ---------------------------------------------------------------- the marker

def test_properly_shaped_stamp_is_recognised():
    """Positive control. Without this, every negative below is vacuous."""
    assert nca._has_auto_marker(_auto_note()) is True


def test_marker_quoted_in_prose_does_not_exempt():
    """guard-4015: an exemption that matches its own documentation is a silent
    false miss. This is not hypothetical — the closure narrative written for
    g-115-8514 itself quotes the marker while explaining the mechanism, and a
    bare `in` test would have exempted it."""
    note = ("I am explaining the mechanism: closure-evidence-write.sh stamps "
            "notes with [closure-evidence:auto] written <ts> by "
            "closure-evidence-write.sh (achievedCount=N) so the next occurrence "
            "can recognise a machine-written note.")
    assert nca._has_auto_marker(note) is False


def test_token_starting_a_line_without_the_full_shape_does_not_exempt():
    """Mirrors the bash twin's own adversarial fixture: starting a line with the
    token is not enough, the line must carry the written shape."""
    assert nca._has_auto_marker(
        "[closure-evidence:auto] - I am pasting the marker at the start of a line."
    ) is False


def test_empty_and_none_are_not_exempt():
    assert nca._has_auto_marker("") is False
    assert nca._has_auto_marker(None) is False


DEFER_STAMP = ("[closure-evidence:deferred] written 2026-08-30T15:43:37 by "
               "closure-evidence-write.sh (achievedCount=361) - the note above "
               "predates the provenance marker or was hand-written, so THIS "
               "occurrence preserved it rather than superseding it. The NEXT "
               "occurrence (achievedCount > 361) MAY supersede it.")


def test_deferred_stamp_is_a_provenance_stamp_too():
    """FOUND ONLY BY WIDENING THE WINDOW. At the default --examine 20 this token
    is invisible; at 68 the single CLOBBERED row on cc-07 was a deferred->
    superseded transition (g-115-105, 7832 -> 4815). The prior occurrence
    DECLINED to supersede and said in the note itself that the next one may."""
    assert nca._provenance_stamp("body\n\n" + DEFER_STAMP) == "deferred"
    assert nca._provenance_stamp(_auto_note()) == "auto"
    assert nca._provenance_stamp("an ordinary hand-written note") is None


def test_deferred_supersede_names_the_hand_written_exposure():
    """Sanctioned, but it is the ONE place the framework knowingly destroys
    possibly-hand-written text — the row must say so rather than reading like
    any other supersede."""
    v, why = nca._classify("prior body\n\n" + DEFER_STAMP,
                           _auto_note("occurrence N"),
                           {"recurring": True})
    assert v == "superseded"
    assert "hand-written" in why and "g-115-7733" in why


def test_deferred_token_quoted_in_prose_does_not_exempt():
    note = ("Explaining: a note may carry [closure-evidence:deferred] written "
            "<ts> by closure-evidence-write.sh (achievedCount=N) when the "
            "occurrence declines to supersede.")
    assert nca._provenance_stamp(note) is None


def test_deferred_token_without_the_shape_does_not_exempt():
    assert nca._provenance_stamp(
        "[closure-evidence:deferred] pasted at a line start, no shape") is None


def test_marker_constants_match_the_bash_twin():
    """Drift tripwire across the two consumers of one marker convention.

    Asserts the LITERAL agrees with closure-evidence-write.sh. This reads the
    sibling's source deliberately and narrowly — it is a constant-agreement
    check, not a test that builds its population by grepping a name
    (guard-5611). The sibling's own suite does the same in reverse.
    """
    src = (_SCRIPTS / "closure-evidence-write.sh").read_text(encoding="utf-8")
    assert 'CE_AUTO_MARK="%s"' % nca.CE_AUTO_MARK in src, (
        "the audit and closure-evidence-write.sh disagree on the auto marker; "
        "one side will exempt notes the other does not")
    assert 'CE_DEFER_MARK="%s"' % nca.CE_DEFER_MARK in src, (
        "the audit and closure-evidence-write.sh disagree on the deferred marker")
    assert nca.CE_AUTO_SHAPE in src, (
        "the audit's shape anchor no longer appears in the bash matcher")


# -------------------------------------------------------------- the verdicts

def test_containment_still_wins_when_text_is_preserved():
    v, _ = nca._classify("old body", "old body\n\nplus an append", {})
    assert v == "preserved"


def test_absent_pre_is_new_not_loss():
    v, _ = nca._classify("", "a first note", {})
    assert v == "new"


def test_genuine_clobber_is_still_reported():
    """The whole point of the instrument. A hand-written note replaced by
    unrelated text on a one-shot goal is data loss and must stay loud."""
    v, _ = nca._classify("a hand-written finding", "something else entirely",
                         {"recurring": False})
    assert v == "CLOBBERED"


def test_same_size_replacement_is_still_a_clobber():
    """The class the containment predicate exists for: a length check reads +11
    chars and sees nothing wrong."""
    pre = "A" * 200
    post = "B" * 211
    v, _ = nca._classify(pre, post, {"recurring": False})
    assert v == "CLOBBERED"


def test_recurring_auto_to_auto_is_superseded_not_loss():
    v, why = nca._classify(_auto_note("occurrence N-1"),
                           _auto_note("occurrence N"),
                           {"recurring": True})
    assert v == "superseded"
    assert "auto-note" in why


def test_recurring_but_hand_written_pre_stays_clobbered():
    """THE LOAD-BEARING NEGATIVE (guard-5049 / ). closure-evidence-
    write.sh's recurring branch has no never-clobber test, so it CAN destroy a
    hand-written note. That is the one true positive in this class and the
    exemption must not swallow it."""
    v, _ = nca._classify("a hand-written artifact with no provenance stamp",
                         _auto_note("occurrence N"),
                         {"recurring": True})
    assert v == "CLOBBERED"


def test_non_recurring_with_auto_stamp_stays_clobbered():
    """The exemption is a conjunction; neither half alone may license it."""
    v, _ = nca._classify(_auto_note("prior"), "unrelated replacement",
                         {"recurring": False})
    assert v == "CLOBBERED"


def test_missing_goal_record_does_not_exempt():
    """Fail toward the loud side when the record cannot be resolved."""
    v, _ = nca._classify(_auto_note("prior"), "unrelated replacement", None)
    assert v == "CLOBBERED"


# --------------------------------------------------------------- the restore

def test_restore_is_recognised_when_older_text_is_reinserted():
    """A repair puts recovered history back into the MIDDLE of the field, so the
    immediately-prior text stops being contiguous and containment reads the
    remedy as the disease."""
    v, why = nca._classify("remnant tail only", "recovered head\nMIDDLE INSERT\nremnant",
                           {"recurring": False},
                           restore_lookup=lambda: "2026-08-31T22-42-55")
    assert v == "restored"
    assert "2026-08-31T22-42-55" in why


def test_restore_lookup_is_not_consulted_for_preserved_rows():
    """Laziness is load-bearing: each lookback reconstructs the whole store from
    its blob chain, so it must run only for rows that would otherwise report
    loss."""
    calls = []

    def lookup():
        calls.append(1)
        return None

    nca._classify("old body", "old body plus more", {}, restore_lookup=lookup)
    assert calls == [], "restore lookback ran on a row that never failed containment"


def test_restore_lookup_absent_falls_back_to_clobbered():
    v, _ = nca._classify("a hand-written finding", "something else", {}, None)
    assert v == "CLOBBERED"


# ------------------------------------------------------------ the instrument

def test_reclassified_rows_are_not_dropped_from_the_report():
    """An exemption you cannot audit is how a silent false miss survives review.
    The reclassified verdicts must remain printable rows, not deletions."""
    src = (_SCRIPTS / "narrative-clobber-audit.py").read_text(encoding="utf-8")
    # every row appended is printed; assert no filter drops the new verdicts
    assert re.search(r'for r in rows:', src), "the table no longer iterates all rows"
    assert 'superseded=%d restored=%d' in src, (
        "the reclassified counts are no longer reported beside CLOBBERED")


def test_exit_code_and_footer_key_on_clobbered_only():
    """The footer carries the destructive-sibling warning and must fire for real
    loss only — that is the entire point of the reclassification."""
    src = (_SCRIPTS / "narrative-clobber-audit.py").read_text(encoding="utf-8")
    assert 'clob = [r for r in rows if r["verdict"] == "CLOBBERED"]' in src
    assert "return 1 if clob else 0" in src


# ------------------------------------------------------------------ memory

class _Snapshot:
    """A restored snapshot the test can COUNT. A str cannot be weak-referenced, so
    the fake restore hands main() this instead: load() passes non-bytes through
    unchanged, and the audit only ever calls .splitlines() on what it loaded."""
    live = weakref.WeakSet()

    def __init__(self, text):
        self.text = text
        _Snapshot.live.add(self)

    def splitlines(self):
        return self.text.splitlines()


# Oldest -> newest writes: (goal, the progress_note the write leaves behind).
_WRITES = [
    ("g-1-1", "alpha"),                 # new
    ("g-1-2", "one"),                   # new
    ("g-1-1", "alpha beta"),            # preserved
    ("g-1-2", "two"),                   # CLOBBERED
    ("g-1-1", "gamma"),                 # CLOBBERED
    ("g-1-1", "alpha beta, restored"),  # restored: re-inserts an older value
    ("g-1-2", "two three"),             # preserved
    ("g-1-1", "zeta"),                  # newest: its post-state is the live file, never examined
]


def _run_audit(monkeypatch, capsys, cache_size):
    """main() over a synthetic .history. Returns (report, how many snapshots
    were already resident each time a new one was restored)."""
    state = {"g-1-1": "", "g-1-2": ""}
    pre = []  # (snapshot name, manifest summary, PRE-write content), oldest first
    for n, (gid, note) in enumerate(_WRITES):
        goals = [{"id": g, "progress_note": v} for g, v in state.items()]
        pre.append(("2026-09-22T00-00-%02d_alpha" % n,
                    "update-goal %s progress_note" % gid,
                    json.dumps({"id": "asp-1", "goals": goals})))
        state[gid] = note
    snaps = [types.SimpleNamespace(name=name) for name, _, _ in reversed(pre)]
    summaries = {name: summary for name, summary, _ in pre}
    contents = {name: content for name, _, content in pre}
    resident = []

    def restore(target, name, base):
        resident.append(len(_Snapshot.live))
        return _Snapshot(contents[name])

    monkeypatch.setattr(nca, "SNAPSHOT_CACHE", cache_size)
    monkeypatch.setattr(nca._history_store, "restore", restore)
    # This test measures MEMORY. Without the stub every CLOBBERED row would also
    # scan the real board (), making the run depend on this box's posts.
    monkeypatch.setattr(nca, "_board_correction", lambda *a, **k: None)
    monkeypatch.setattr(nca, "_summary", lambda p: summaries[p.name])
    monkeypatch.setattr(nca.H, "resolve_target", lambda f: "target")
    monkeypatch.setattr(nca.H, "resolve_base_dir", lambda t: "base")
    monkeypatch.setattr(nca.H, "_find_history_snapshots", lambda t: snaps)
    monkeypatch.setattr(nca.H, "parse_snapshot_name", lambda n: (n[:19], "alpha"))
    monkeypatch.setattr(sys, "argv", ["narrative-clobber-audit.py", "--examine", "100", "--json"])
    gc.collect()
    assert not _Snapshot.live, "an earlier run left restored snapshots alive"
    nca.main()
    return json.loads(capsys.readouterr().out), resident


def test_resident_snapshots_are_bounded_and_verdicts_unchanged(monkeypatch, capsys):
    """The cache used to keep one whole-store copy for every snapshot it ever
    loaded, and one copy of the goal store is 29 MB on disk: `--examine 400`
    reached 4.9 GB and then 7.4 GB on cc-13 (2026-09-22) and was OOM-killed both
    times. Bounded, at most SNAPSHOT_CACHE copies may be resident, and the report
    must match the unbounded cache's exactly — including the restored row, whose
    lookback loads a THIRD snapshot in the middle of a row."""
    bound = nca.SNAPSHOT_CACHE  # read before _run_audit monkeypatches it
    bounded, seen = _run_audit(monkeypatch, capsys, bound)
    unbounded, seen_all = _run_audit(monkeypatch, capsys, 10 ** 9)
    assert [r["verdict"] for r in bounded["rows"]] == [
        "preserved", "restored", "CLOBBERED", "CLOBBERED", "preserved", "new", "new"]
    assert bounded == unbounded, "bounding the cache changed the report"
    assert max(seen) + 1 <= bound, seen
    # Positive control: unbounded, the counter DOES see copies pile up, so the
    # bound asserted above is a measurement and not a vacuous pass.
    assert max(seen_all) + 1 > bound, seen_all


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


# ------------------------------------------------ the rotation exemption ( lane)
#
# THE THIRD SANCTIONED WRITE. goal-field-append.py bounds an oversize note by
# moving its OLDEST blocks to an archive sink and PREPENDING a notice, so the
# pre-write text stops being a substring and the row read as total loss.
# guard-6715 records this same false positive for the hand-executed FOLD and
# patches the READER; these pin the DETECTOR for the AUTOMATIC rotation, which
# recurs on every note crossing GOAL_NOTE_ROTATE_BYTES, fleet-wide.
#
# Same asymmetry as the marker tests above: this is an EXEMPTER, so the tests
# that matter most are the ones asserting it does NOT fire.

import _paths as _paths_mod


def _sink(tmp_path, gid, field):
    d = tmp_path / "audit-reports" / "goal-note-archive"
    d.mkdir(parents=True, exist_ok=True)
    return d / ("%s.%s.md" % (gid, field))


def _rotated_pair(sink_path):
    """(pre, post) for a rotation: pre fails containment, post opens with the notice."""
    pre = "OLDEST BLOCK\n\n[appended:a]\n\nNEWEST BLOCK\n\n[appended:b]"
    post = ("%s 2026-09-22T12:49:10: the 1 oldest block(s) (99 bytes) were moved to "
            "%s to keep this field readable. Nothing was deleted — read them there."
            "\n\nNEWEST BLOCK\n\n[appended:b]" % (nca.ROTATE_NOTICE_HEAD, sink_path))
    return pre, post


def test_rotation_notice_constant_matches_the_producer():
    """Drift tripwire, mirroring test_marker_constants_match_the_bash_twin.

    Two consumers of one literal: if goal-field-append.py re-spells the notice,
    this fails loudly rather than the audit silently re-flagging every rotation.
    """
    src = (_SCRIPTS / "goal-field-append.py").read_text(encoding="utf-8")
    assert 'ROTATE_NOTICE_HEAD = "%s"' % nca.ROTATE_NOTICE_HEAD in src, (
        "the audit and goal-field-append.py disagree on the rotation notice head; "
        "every rotation would be re-reported as a clobber")


def test_verified_rotation_is_reclassified(tmp_path, monkeypatch):
    """Positive control. Without this, every negative below is vacuous."""
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    s = _sink(tmp_path, "g-1-1", "progress_note")
    s.write_text("archived blocks", encoding="utf-8")
    pre, post = _rotated_pair(s)
    v, why = nca._classify(pre, post, {}, gid="g-1-1", field="progress_note")
    assert v == "rotated", why
    assert "archive verified" in why


def test_rotation_with_missing_archive_stays_clobbered(tmp_path, monkeypatch):
    """THE one that must never go green by accident.

    A notice ASSERTING an archive is a claim, not evidence (guard-6715,
    archive-before-delete.md step 4). No file on disk => real potential loss.
    """
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    s = _sink(tmp_path, "g-1-1", "progress_note")      # path derived, file NOT written
    pre, post = _rotated_pair(s)
    v, why = nca._classify(pre, post, {}, gid="g-1-1", field="progress_note")
    assert v == "CLOBBERED"
    assert "MISSING archive" in why


def test_rotation_header_quoted_in_prose_does_not_exempt(tmp_path, monkeypatch):
    """guard-4015 anchoring: a note EXPLAINING rotation must not exempt itself.

    This is not hypothetical — the goal note that motivated this branch quotes
    the header verbatim while describing the mechanism.
    """
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    s = _sink(tmp_path, "g-1-1", "progress_note")
    s.write_text("archived blocks", encoding="utf-8")
    post = ("I am explaining the mechanism: goal-field-append.py prepends "
            "%s <ts>: ... were moved to %s ... when a note gets too large."
            % (nca.ROTATE_NOTICE_HEAD, s))
    v, _ = nca._classify("OLDEST BLOCK\n\n[appended:a]", post, {},
                         gid="g-1-1", field="progress_note")
    assert v == "CLOBBERED"


def test_rotation_naming_another_goals_archive_does_not_exempt(tmp_path, monkeypatch):
    """Conjunct 3: a header copied from another goal's note must not borrow
    that goal's archive to exempt THIS row."""
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    other = _sink(tmp_path, "g-9-9", "progress_note")
    other.write_text("someone else's archive", encoding="utf-8")
    pre, post = _rotated_pair(other)
    v, why = nca._classify(pre, post, {}, gid="g-1-1", field="progress_note")
    assert v == "CLOBBERED"
    assert "does not name this goal" in why


def _rotated_pair_world_relative(gid, field, root="world"):
    """(pre, post) for a rotation written by the producer since 7b4eac3bfb: the
    notice names the archive WORLD-RELATIVE, not by the writing box's absolute path."""
    pre = "OLDEST BLOCK\n\n[appended:a]\n\nNEWEST BLOCK\n\n[appended:b]"
    post = ("%s 2026-12-17T12:03:20: the 1 oldest block(s) (99 bytes) were moved to "
            "%s/audit-reports/goal-note-archive/%s.%s.md to keep this field readable. "
            "Nothing was deleted — read them there.\n\nNEWEST BLOCK\n\n[appended:b]"
            % (nca.ROTATE_NOTICE_HEAD, root, gid, field))
    return pre, post


def test_world_relative_rotation_notice_is_reclassified(tmp_path, monkeypatch):
    """Positive control for the notice the producer writes TODAY. The audit matched
    only the absolute path, so every rotation after 7b4eac3bfb read as a clobber:
    measured g-374-2116 progress_note 45480 -> 2964 at 2026-12-17T12:03:22, the
    archive on disk and holding the moved text verbatim (guard-3251)."""
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    s = _sink(tmp_path, "g-1-1", "progress_note")
    s.write_text("archived blocks", encoding="utf-8")
    pre, post = _rotated_pair_world_relative("g-1-1", "progress_note")
    v, why = nca._classify(pre, post, {}, gid="g-1-1", field="progress_note")
    assert v == "rotated", why
    assert "archive verified" in why


def test_world_relative_rotation_with_missing_archive_stays_clobbered(tmp_path, monkeypatch):
    """A notice ASSERTING an archive is a claim, not evidence (guard-6715): the
    world-relative form must not weaken the existence conjunct."""
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    _sink(tmp_path, "g-1-1", "progress_note")          # path derived, file NOT written
    pre, post = _rotated_pair_world_relative("g-1-1", "progress_note")
    v, why = nca._classify(pre, post, {}, gid="g-1-1", field="progress_note")
    assert v == "CLOBBERED"
    assert "MISSING archive" in why


def test_world_relative_rotation_naming_another_goals_archive_does_not_exempt(tmp_path, monkeypatch):
    """The goal and field are in the archive's file name, so a header copied from
    another goal's note cannot borrow that goal's archive in the new form either."""
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    _sink(tmp_path, "g-1-1", "progress_note").write_text("mine", encoding="utf-8")
    _sink(tmp_path, "g-9-9", "progress_note").write_text("theirs", encoding="utf-8")
    pre, post = _rotated_pair_world_relative("g-9-9", "progress_note")
    v, why = nca._classify(pre, post, {}, gid="g-1-1", field="progress_note")
    assert v == "CLOBBERED"
    assert "does not name this goal" in why


def test_rotation_naming_the_archive_under_a_longer_root_does_not_exempt(tmp_path, monkeypatch):
    """guard-4015: the exempter fails toward CLOBBERED. The world-relative path must
    stand alone, so the same tail under another root (here "myworld/") is not it."""
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    _sink(tmp_path, "g-1-1", "progress_note").write_text("mine", encoding="utf-8")
    pre, post = _rotated_pair_world_relative("g-1-1", "progress_note", root="myworld")
    v, why = nca._classify(pre, post, {}, gid="g-1-1", field="progress_note")
    assert v == "CLOBBERED"
    assert "does not name this goal" in why


def test_rotation_without_gid_or_field_stays_clobbered(tmp_path, monkeypatch):
    """The default-argument path: an unidentified row cannot be verified, so it
    must fail to the loud side rather than exempt on the header alone."""
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    s = _sink(tmp_path, "g-1-1", "progress_note")
    s.write_text("archived blocks", encoding="utf-8")
    pre, post = _rotated_pair(s)
    v, why = nca._classify(pre, post, {})          # no gid/field
    assert v == "CLOBBERED"
    assert "cannot verify" in why


# -- the persistence trap: THE notice survives every later write (alpha cc-04 06:30) --
#
# rotate_oversize PREPENDS its notice, so a field that rotated once carries the
# marker forever. "Does post carry the marker?" answers "has this field EVER
# rotated?", never "was THIS write the rotation". Keying on presence alone is a
# FALSE GREEN — it clears a GENUINE clobber of a previously-rotated field, the
# one direction an exempter must never fail in. The discriminator is the STAMP
# DELTA: a rotation writes a NEW notice.

OLD_STAMP = "2026-09-01T00:00:00"
NEW_STAMP = "2026-09-22T12:49:10"


def _notice(stamp, sink_path):
    return ("%s %s: the 9 oldest block(s) (99999 bytes) were moved to %s to keep "
            "this field readable. Nothing was deleted — read them there."
            % (nca.ROTATE_NOTICE_HEAD, stamp, sink_path))


def test_genuine_clobber_of_a_previously_rotated_field_is_not_exempted(tmp_path, monkeypatch):
    """THE false-green regression. Reproduced adversarially before the fix.

    Field rotated long ago (notice persists at position 0, archive on disk),
    then suffers a real read-and-concatenate clobber from a stale copy. Every
    presence-based conjunct passes; only the stamp delta catches it.
    """
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    s = _sink(tmp_path, "g-1-1", "progress_note")
    s.write_text("blocks archived by the PAST rotation", encoding="utf-8")
    head = _notice(OLD_STAMP, s)
    pre = head + "\n\nblock A\n\n[appended:a]\n\nblock B\n\n[appended:b]"
    post = head + "\n\nTOTALLY DIFFERENT TEXT that destroyed A and B"
    v, why = nca._classify(pre, post, {}, gid="g-1-1", field="progress_note")
    assert v == "CLOBBERED", "exempted a real clobber: %s" % why
    assert "INHERITED" in why


def test_a_second_rotation_advances_the_stamp_and_is_still_exempted(tmp_path, monkeypatch):
    """Guard against over-correcting: a field CAN legitimately rotate twice, and
    the later rotation must still be reclassified."""
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    s = _sink(tmp_path, "g-1-1", "progress_note")
    s.write_text("append-only sink, two rotations deep", encoding="utf-8")
    pre = _notice(OLD_STAMP, s) + "\n\nblock A\n\n[appended:a]\n\nblock B\n\n[appended:b]"
    post = _notice(NEW_STAMP, s) + "\n\nblock B\n\n[appended:b]"
    v, why = nca._classify(pre, post, {}, gid="g-1-1", field="progress_note")
    assert v == "rotated", why
    assert NEW_STAMP in why


# ------------------------------------------- the correction exemption ()
#
# THE FOURTH SANCTIONED WRITE, and the weakest evidence in this file: a board post by
# the writer announcing the write as a correction (guard-5835 prescribes replacing a
# falsified note, and a correct replacement fails containment by construction).
#
# Same asymmetry as every exempter above: the tests that matter most are the ones
# asserting it does NOT fire. Each negative changes exactly ONE thing from the positive
# control, so a negative that stays green can only have done so for the reason it names
# (guard-7059: a subject the exemption is not load-bearing for passes vacuously), and
# the coverage tests are paired with over-match controls (guard-1836).

import datetime as _dt

import board as _board_mod

WHEN = _dt.datetime(2026, 9, 6, 7, 30, 7)      # the write; the real  instant
GID = "g-1-1"


def _at(delta_s, base=WHEN):
    return base + _dt.timedelta(seconds=delta_s)


def _post(when, author="bravo", tags=(GID, "correction"), typ="status", reply_to=None,
          channel="coordination", text="a correction", n=1):
    return {"id": "msg-%s-%s-%03d" % (when.strftime("%Y%m%d-%H%M%S"), author, n),
            "author": author, "session_id": "s",
            "timestamp": when.strftime("%Y-%m-%dT%H:%M:%S"), "channel": channel,
            "type": typ, "text": text, "reply_to": reply_to, "tags": list(tags)}


def _board(tmp_path, monkeypatch, *posts, fname=None, junk=()):
    """A tmp board the audit is pointed at. Each post goes to its own channel's file
    unless `fname` forces one (e.g. the rotated archive)."""
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    d = tmp_path / "board"
    d.mkdir(exist_ok=True)
    by_file = {}
    for p in posts:
        by_file.setdefault(fname or ("%s.jsonl" % p["channel"]), []).append(json.dumps(p))
    for name, lines in by_file.items():
        (d / name).write_text("\n".join(lines + list(junk)) + "\n", encoding="utf-8")
    return d


def _find(author="bravo", gid=GID, when=WHEN, stats=None):
    return nca._board_correction(gid, author, when, stats)


def test_announced_correction_is_found_and_reclassifies(tmp_path, monkeypatch):
    """Positive control. Without this, every negative below is vacuous."""
    p = _post(_at(-43))
    _board(tmp_path, monkeypatch, p)
    why = _find()
    assert p["id"] in why and "names the goal" in why and "43 s before" in why
    v, w = nca._classify("the old claim", "a replacement that retracts it", {},
                         gid=GID, field="progress_note", correction_lookup=_find)
    assert (v, w) == ("superseded", why)


@pytest.mark.parametrize("author, post", [
    # : bravo, 43 s BEFORE the write, `findings` channel, insight-trigger tags.
    ("bravo", dict(when=_at(-43), tags=("insight_trigger", "affects:" + GID, "self-correction"),
                   typ="finding", channel="findings")),
    # : echo, 18 s AFTER the write; the goal id is a bare tag.
    ("echo", dict(when=_at(18), author="echo", tags=("finding", GID, "correction"), typ="finding")),
    # the type alone, with no correction tag.
    ("bravo", dict(when=_at(5), tags=(GID,), typ="correction")),
    ("bravo", dict(when=_at(5), tags=(GID, "retraction"))),
], ids=["g-364-147-shape", "g-377-77-shape", "type-only", "retraction-tag"])
def test_the_announcements_agents_actually_post_are_found(tmp_path, monkeypatch, author, post):
    _board(tmp_path, monkeypatch, _post(**post))
    assert _find(author=author) is not None


def test_reply_hop_reaches_the_authors_own_post_that_names_the_goal(tmp_path, monkeypatch):
    """: the correction carried no goal tag, only `reply_to` into the
    post it corrected — and that parent may be far older than the window."""
    parent = _post(_at(-3 * 3600), author="alpha", tags=(GID,), typ="complete", n=1)
    corr = _post(_at(-14), author="alpha", tags=("correction", "alpha"),
                 reply_to=parent["id"], n=2)
    _board(tmp_path, monkeypatch, parent, corr)
    why = _find(author="alpha")
    assert corr["id"] in why and ("replies to %s" % parent["id"]) in why


_NEGATIVES = {
    "a peer wrote it, not the writer": dict(author="zeta"),
    # LITERAL seconds, not derived from CORRECTION_WINDOW_S: a bound computed from the
    # constant moves with it, so widening the window to eleven days left every one of
    # these green (found by mutation, 2026-10-18). The measured announcements sit 14 to
    # 181 s from their write; sixteen minutes is the nearest miss worth pinning.
    "sixteen minutes after": dict(when=_at(16 * 60)),
    "sixteen minutes before": dict(when=_at(-16 * 60)),
    "two hours before": dict(when=_at(-2 * 3600)),
    "two days after": dict(when=_at(2 * 24 * 3600)),
    "chatter on the goal, not a correction": dict(tags=(GID, "complete"), typ="complete"),
    "a correction of ANOTHER goal": dict(tags=("g-9-9", "correction")),
    "goal named only in prose": dict(tags=("correction",), text="correcting " + GID),
    "tag lookalike: noncorrection": dict(tags=(GID, "noncorrection")),
    "tag lookalike: correction-request": dict(tags=(GID, "correction-request")),
    "tag lookalike: corrections": dict(tags=(GID, "corrections")),
    "type lookalike: corrections": dict(tags=(GID,), typ="corrections"),
    "goal lookalike: longer id": dict(tags=(GID + "0", "correction")),
    "goal lookalike: prefixed": dict(tags=("x" + GID, "correction")),
    "affects lookalike: hyphen": dict(tags=("affects-" + GID, "correction")),
    "affects lookalike: longer id": dict(tags=("affects:" + GID + "0", "correction")),
}


@pytest.mark.parametrize("label", sorted(_NEGATIVES))
def test_exemption_does_not_fire(tmp_path, monkeypatch, label):
    kw = dict(when=_at(-43))
    kw.update(_NEGATIVES[label])
    _board(tmp_path, monkeypatch, _post(**kw))
    assert _find() is None, label


def test_window_is_inclusive_at_its_edge(tmp_path, monkeypatch):
    _board(tmp_path, monkeypatch, _post(_at(nca.CORRECTION_WINDOW_S)))
    assert _find() is not None


@pytest.mark.parametrize("secs", [-181, -43, -14, 18, 181, 14 * 60, -14 * 60])
def test_every_measured_announcement_distance_is_inside_the_window(tmp_path, monkeypatch, secs):
    """The other end of the pair above: the window must not be NARROWED past the
    distances actually measured (43 s and 14 s before, 18 s and 181 s after)."""
    _board(tmp_path, monkeypatch, _post(_at(secs)))
    assert _find() is not None


@pytest.mark.parametrize("which", ["parent by another author", "parent names another goal",
                                   "parent absent from the board", "reply_to is not a string"])
def test_reply_hop_does_not_fire(tmp_path, monkeypatch, which):
    parent = _post(_at(-600), author="alpha", tags=(GID,), typ="complete", n=1)
    if which == "parent by another author":
        parent = _post(_at(-600), author="zeta", tags=(GID,), typ="complete", n=1)
    if which == "parent names another goal":
        parent = _post(_at(-600), author="alpha", tags=("g-9-9",), typ="complete", n=1)
    reply_to = {"parent absent from the board": "msg-20260101-000000-alpha-001",
                "reply_to is not a string": ["x"]}.get(which, parent["id"])
    corr = _post(_at(-14), author="alpha", tags=("correction", "alpha"), reply_to=reply_to, n=2)
    _board(tmp_path, monkeypatch, parent, corr)
    assert _find(author="alpha") is None, which


def test_window_straddling_an_hour_and_a_day_is_covered(tmp_path, monkeypatch):
    """The prefilter keys on the id's date+hour, so a window that crosses an hour or a
    day boundary must search BOTH — or the post one minute across the line is missed."""
    late = _dt.datetime(2026, 9, 6, 23, 55, 0)
    _board(tmp_path, monkeypatch, _post(_at(10 * 60, base=late)))
    assert _find(when=late) is not None
    mid = _dt.datetime(2026, 9, 6, 7, 55, 0)
    _board(tmp_path, monkeypatch, _post(_at(10 * 60, base=mid)))
    assert _find(when=mid) is not None


def test_evidence_in_the_rotated_archive_and_in_a_date_segment_is_found(tmp_path, monkeypatch):
    """Rotation MOVES posts to the archive and deletes nothing, so a verdict must not
    flip when its evidence rotates; segmented writers append to a dated file."""
    _board(tmp_path, monkeypatch, _post(_at(-43)), fname="coordination-archive.jsonl")
    assert _find() is not None
    _board(tmp_path, monkeypatch, _post(_at(-43)), fname="coordination-2026-09-06.jsonl")
    assert _find() is not None


def test_missing_board_is_no_evidence_and_is_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path / "nowhere"))
    stats = {"board_unreadable": 0}
    assert _find(stats=stats) is None
    assert stats["board_unreadable"] >= 1, "an absent store was reported as an empty one"


def test_malformed_lines_do_not_stop_the_scan(tmp_path, monkeypatch):
    junk = ["{not json", "", "[1, 2, 3]", '"a bare string"', "null"]
    d = _board(tmp_path, monkeypatch, _post(_at(-43)), junk=junk)
    raw = (d / "coordination.jsonl").read_text(encoding="utf-8")
    # the garbage sits AFTER the real post and also carries the id-hour needle
    (d / "coordination.jsonl").write_text(
        "{not json msg-20260906-07\n" + raw, encoding="utf-8")
    assert _find() is not None


def test_unusable_inputs_are_no_evidence():
    assert nca._snapshot_time("not-a-snapshot-name") is None
    assert nca._snapshot_time("2026-09-06T07-30-07.269779_bravo.yaml") == WHEN
    assert nca._board_correction(GID, "bravo", None) is None
    assert nca._board_correction(None, "bravo", WHEN) is None
    assert nca._board_correction(GID, "", WHEN) is None


# -- routing inside _classify (guard-3328: where every outcome of the new test goes) --

def test_without_a_lookup_a_deliberate_correction_still_reads_clobbered(tmp_path, monkeypatch):
    """The default-argument path (rb-9839): a caller that has not been migrated gets
    the LOUD verdict, never the new benign one — even with the evidence on the board."""
    _board(tmp_path, monkeypatch, _post(_at(-43)))
    v, why = nca._classify("old claim", "a replacement", {}, gid=GID, field="progress_note")
    assert (v, why) == ("CLOBBERED", "")


def test_a_lookup_that_finds_nothing_stays_clobbered():
    assert nca._classify("old", "new", {}, correction_lookup=lambda: None) == ("CLOBBERED", "")


def test_correction_lookup_runs_only_for_rows_that_would_otherwise_be_clobbered(tmp_path, monkeypatch):
    """Laziness is load-bearing: each lookup scans the board, and a row that already
    has a stronger verdict must never pay for — or be overridden by — the weakest."""
    calls = []

    def look():
        calls.append(1)
        return "an announcement"

    nca._classify("old body", "old body plus more", {}, correction_lookup=look)          # preserved
    nca._classify("", "first", {}, correction_lookup=look)                               # new
    nca._classify(_auto_note("N-1"), _auto_note("N"), {"recurring": True},
                  correction_lookup=look)                                                # superseded
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path))
    s = _sink(tmp_path, "g-1-1", "progress_note")
    s.write_text("archived blocks", encoding="utf-8")
    pre, post = _rotated_pair(s)
    nca._classify(pre, post, {}, gid="g-1-1", field="progress_note", correction_lookup=look)  # rotated
    v, _ = nca._classify("remnant tail only", "recovered head\nMIDDLE INSERT\nremnant", {},
                         restore_lookup=lambda: "2026-08-31T22-42-55",
                         correction_lookup=look)                                         # restored
    assert v == "restored"
    assert calls == [], "the correction lookup ran for a row with a stronger verdict"


def test_the_evidence_string_cannot_reselect_the_row(tmp_path, monkeypatch):
    """guard-3296: the precheck lane selects on the audit's own verdict token. An
    exemption that explains itself by naming that token re-selects the row it just
    cleared — a silent no-op at the consumer, invisible to a category assertion."""
    _board(tmp_path, monkeypatch, _post(_at(-43)))
    assert "CLOBBERED" not in _find()


# -- THE REQUIRED REGRESSION ( verification item 2) --------------------------

def test_genuine_read_and_concatenate_clobber_stays_clobbered_beside_board_activity(
        tmp_path, monkeypatch):
    """A writer read a stale copy and wrote stale+addition, destroying a peer's append
    that landed in between. The writer is busy on the board — closing chatter on this
    goal, a peer's correction, its own correction of ANOTHER goal — and NONE of it is
    an announcement of THIS write. The audit must stay loud.

    The second half changes ONE thing, the announcement, and the verdict flips: that
    is what shows the first half is green for the reason it names."""
    stale = "established finding A\n\nestablished finding B"
    pre = stale + "\n\nA PEER'S APPEND that landed after the stale read"
    post = stale + "\n\nthe clobberer's own addition"
    noise = [
        _post(_at(-5), tags=(GID, "complete"), typ="complete", n=1),
        _post(_at(-20), author="zeta", tags=(GID, "correction"), n=2),
        _post(_at(-30), tags=("g-9-9", "correction"), n=3),
        _post(_at(60), tags=(GID,), typ="finding", n=4),
    ]
    _board(tmp_path, monkeypatch, *noise)
    got = nca._classify(pre, post, {"recurring": False}, gid=GID, field="progress_note",
                        correction_lookup=_find)
    assert got == ("CLOBBERED", "")
    _board(tmp_path, monkeypatch, *noise, _post(_at(-43), n=5))
    v, _ = nca._classify(pre, post, {"recurring": False}, gid=GID, field="progress_note",
                         correction_lookup=_find)
    assert v == "superseded"


def test_a_series_replace_with_no_announcement_stays_clobbered(tmp_path, monkeypatch):
    """, the true positive in the same run as a correct retraction: UNIT 18
    replaced UNIT 17 and destroyed the shipping record. Both rows were outcome_note,
    both GREW, both replaced the whole note — only the announcement separates them."""
    _board(tmp_path, monkeypatch, _post(_at(-90), tags=(GID, "complete"), typ="complete"))
    v, _ = nca._classify("UNIT 17: PR #390 shipped as 99ae755", "UNIT 18: the next unit's record, " * 9,
                         {"recurring": False}, gid=GID, field="outcome_note",
                         correction_lookup=_find)
    assert v == "CLOBBERED"


# -- main(), end to end ----------------------------------------------------------------

# What restore() says for a snapshot whose blob and patch chain are gone ().
GONE_MSG = "No reachable blob or patch for hash f53bf84b"


def _run_main(monkeypatch, capsys, writes, author="alpha", as_json=True, gone=(), broken=(),
              examine=100, with_err=False):
    """main() over a synthetic .history, as _run_audit does, returning (output, rc).
    Write n is stamped 2026-09-22T00:00:<n>. `gone` lists the writes whose PRE-write snapshot
    raises FileNotFoundError on restore and `broken` those that raise ValueError (a vacuumed
    snapshot, g-115-15536); `examine` is the --examine bound; `with_err` returns (output, rc,
    stderr)."""
    state = {gid: "" for gid, _ in writes}
    pre = []
    for n, (gid, note) in enumerate(writes):
        goals = [{"id": g, "progress_note": v} for g, v in state.items()]
        pre.append(("2026-09-22T00-00-%02d_%s" % (n, author),
                    "update-goal %s progress_note" % gid,
                    json.dumps({"id": "asp-1", "goals": goals})))
        state[gid] = note
    snaps = [types.SimpleNamespace(name=name) for name, _, _ in reversed(pre)]
    summaries = {name: summary for name, summary, _ in pre}
    contents = {name: content for name, _, content in pre}
    missing = {pre[n][0] for n in gone}
    vacuumed = {pre[n][0] for n in broken}

    def restore(target, name, base):
        if name in missing:
            raise FileNotFoundError(GONE_MSG)
        if name in vacuumed:
            raise ValueError("Snapshot %r content was vacuumed (metadata-only)" % name)
        return contents[name]

    monkeypatch.setattr(nca._history_store, "restore", restore)
    monkeypatch.setattr(nca, "_summary", lambda p: summaries[p.name])
    monkeypatch.setattr(nca.H, "resolve_target", lambda f: "target")
    monkeypatch.setattr(nca.H, "resolve_base_dir", lambda t: "base")
    monkeypatch.setattr(nca.H, "_find_history_snapshots", lambda t: snaps)
    monkeypatch.setattr(nca.H, "parse_snapshot_name", lambda n: (n[:19], author))
    monkeypatch.setattr(sys, "argv", ["narrative-clobber-audit.py", "--examine", str(examine)]
                        + (["--json"] if as_json else []))
    rc = nca.main()
    cap = capsys.readouterr()
    data = json.loads(cap.out) if as_json else cap.out
    return (data, rc, cap.err) if with_err else (data, rc)


# write 1 replaces write 0 wholesale; write 2 follows so write 1 is examinable
_REPLACE = [(GID, "first note"), (GID, "a corrected note that carries none of it"),
            (GID, "a corrected note that carries none of it, plus an append")]
_W1 = _dt.datetime(2026, 9, 22, 0, 0, 1)


def test_main_reports_an_announced_correction_as_superseded_and_exits_clean(
        tmp_path, monkeypatch, capsys):
    ann = _post(_at(-30, base=_W1), author="alpha")
    _board(tmp_path, monkeypatch, ann)
    rep, rc = _run_main(monkeypatch, capsys, _REPLACE)
    row = [r for r in rep["rows"] if r["snapshot"] == "2026-09-22T00-00-01"][0]
    assert row["verdict"] == "superseded" and ann["id"] in row["note"], row
    assert rep["clobbered"] == 0 and rc == 0
    assert rep["board_unreadable"] == 0


def test_main_without_the_announcement_is_loud_and_selected_by_the_lane(
        tmp_path, monkeypatch, capsys):
    """The positive control for the lane's selector: the same history with the
    announcement removed must print the token the precheck lane keys on."""
    _board(tmp_path, monkeypatch, _post(_at(-30, base=_W1), author="alpha", tags=(GID, "complete"),
                                         typ="complete"))
    out, rc = _run_main(monkeypatch, capsys, _REPLACE, as_json=False)
    assert rc == 1 and re.search(r"CLOBBERED=[1-9]", out), out


def test_main_text_output_of_a_correction_does_not_trip_the_lane_selector(
        tmp_path, monkeypatch, capsys):
    """guard-3296 end to end. precheck-deferrable-battery.py selects this lane's
    findings with `CLOBBERED=[1-9]` and rc 1; a cleared row must match neither."""
    _board(tmp_path, monkeypatch, _post(_at(-30, base=_W1), author="alpha"))
    out, rc = _run_main(monkeypatch, capsys, _REPLACE, as_json=False)
    assert rc == 0 and not re.search(r"CLOBBERED=[1-9]", out), out
    assert "superseded=1" in out and "deliberate correction" in out


def test_main_says_so_when_the_board_could_not_be_read(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path / "nowhere"))
    rep, rc = _run_main(monkeypatch, capsys, _REPLACE)
    assert rc == 1 and rep["clobbered"] == 1 and rep["board_unreadable"] >= 1
    monkeypatch.setattr(_paths_mod, "WORLD_DIR", str(tmp_path / "nowhere"))
    out, _ = _run_main(monkeypatch, capsys, _REPLACE, as_json=False)
    assert "the board could not be fully read" in out


# -- lockstep with the documents agents follow ---------------------------------------

def test_board_channels_match_the_board_module():
    """Pinned, not imported (board.py is an argparse CLI that reconfigures stdio on
    import): the audit searches exactly the channels the board defaults to."""
    assert nca.BOARD_CHANNELS == tuple(_board_mod.DEFAULT_CHANNELS)


def test_the_correction_conventions_are_documented_where_agents_read_them():
    """Two consumers of one convention: agents post by board.md, the audit reads by
    these constants. If either side re-spells a tag, a correct announcement would stop
    clearing its row and nothing would say why."""
    doc = (_SCRIPTS.parent / "config" / "conventions" / "board.md").read_text(encoding="utf-8")
    for token in sorted(nca.CORRECTION_TAGS) + [nca.CORRECTION_TYPE, nca.AFFECTS_PREFIX]:
        assert token in doc, "board.md no longer documents %r" % token


# -- : a repaired clobber reads RESOLVED, an unrepaired one stays loud -------

def _live(note, gid=GID, field="progress_note"):
    return json.dumps({"id": "asp-1", "goals": [{"id": gid, field: note}]})


def _main_with_live(monkeypatch, capsys, tmp_path, live_note, as_json=True):
    """_run_main over a note that is replaced wholesale at write 1, with the LIVE
    store reading `live_note` for the goal (None = unreadable live store)."""
    _board(tmp_path, monkeypatch, _post(_at(-30, base=_W1), author="alpha", tags=(GID, "complete"),
                                         typ="complete"))
    monkeypatch.setattr(nca, "_live_content",
                        lambda target: None if live_note is None else _live(live_note))
    return _run_main(monkeypatch, capsys, _REPLACE, as_json=as_json)


def test_a_restored_note_moves_the_row_to_resolved_and_rc_to_zero(tmp_path, monkeypatch, capsys):
    """Outcomes 1-3: write 1 destroyed "first note"; the live note carries it again
    (inside a longer one). The row is reported RESOLVED, not CLOBBERED, and rc is 0."""
    rep, rc = _main_with_live(monkeypatch, capsys, tmp_path,
                              "head\nfirst note\nplus everything written since")
    row = [r for r in rep["rows"] if r["snapshot"] == "2026-09-22T00-00-01"][0]
    assert row["verdict"] == "RESOLVED", row
    assert rep["clobbered"] == 0 and rep["resolved"] == 1 and rc == 0
    assert row["live_chars"] == len("head\nfirst note\nplus everything written since")


def test_an_unrepaired_clobber_stays_loud_beside_the_resolver(tmp_path, monkeypatch, capsys):
    """Positive control: the live note does NOT carry the destroyed text, so the audit
    has not simply been disarmed."""
    rep, rc = _main_with_live(monkeypatch, capsys, tmp_path, "a corrected note, nothing of the first")
    row = [r for r in rep["rows"] if r["snapshot"] == "2026-09-22T00-00-01"][0]
    assert row["verdict"] == "CLOBBERED", row
    assert rep["clobbered"] == 1 and rep["resolved"] == 0 and rc == 1


def test_an_unreadable_live_store_is_no_evidence_and_stays_clobbered(tmp_path, monkeypatch, capsys):
    rep, rc = _main_with_live(monkeypatch, capsys, tmp_path, None)
    assert rep["clobbered"] == 1 and rep["resolved"] == 0 and rc == 1


def test_resolved_text_output_does_not_trip_the_lane_selector(tmp_path, monkeypatch, capsys):
    """The precheck lane selects on CLOBBERED=[1-9] and rc 1; a resolved row matches neither."""
    out, rc = _main_with_live(monkeypatch, capsys, tmp_path, "first note, kept", as_json=False)
    assert rc == 0 and not re.search(r"CLOBBERED=[1-9]", out), out
    assert "resolved=1" in out and "RESOLVED" in out


def test_resolved_matches_in_order_lines_and_refuses_partial_or_reworded_recovery():
    pre = "line one\nline two\nline three"
    assert nca._resolved(pre, "x\nline one\ny\nline two\nline three\nz")  # in order, insertions around
    assert nca._resolved(pre, "line three\nline two\nline one") is None   # out of order
    assert nca._resolved(pre, "line one\nline three") is None             # a line is gone
    assert nca._resolved("one long line, edited since", "one long line, edited later") is None
    assert nca._resolved(pre, None) is None and nca._resolved("", "anything") is None


def test_every_row_reports_direction_and_delta_beside_the_verdict(tmp_path, monkeypatch, capsys):
    """Extra acceptance: a rewrite that GREW the field is distinguishable from one that
    lost content, whatever the verdict."""
    rep, _ = _main_with_live(monkeypatch, capsys, tmp_path, "nothing of it")
    row = [r for r in rep["rows"] if r["snapshot"] == "2026-09-22T00-00-01"][0]
    assert row["direction"] == "grew" and row["delta_chars"] == row["post_chars"] - row["pre_chars"] > 0
    assert nca._direction(10, 4) == ("shrank", -6) and nca._direction(5, 5) == ("same", 0)


# -- : a snapshot whose storage is gone must not end the whole run -------------------
#
# The goal's traceback: restore() raised FileNotFoundError from _resolve_chain ("No reachable blob or
# patch for hash f53bf84b") and the audit died with no rows, so the lane was blind. An unreadable
# snapshot hides every write that needed it, so the run names it and exits 2 (blind, never clean)
# while the rest is still judged, and a real clobber among the rest still wins the exit code.

# Rows by write, newest first: 4 preserved, 3 preserved, 2 new, 1 preserved, 0 new. Write 5 is the
# newest, so its post-state is the live file and it is never examined.
_INTACT = [("g-1-1", "alpha"), ("g-1-1", "alpha beta"), ("g-1-2", "one"),
           ("g-1-1", "alpha beta gamma"), ("g-1-2", "one two"), ("g-1-1", "zeta")]
# Write 1 replaces "first note" with unrelated text: its row is a real clobber.
_WITH_CLOBBER = [("g-1-1", "first note"), ("g-1-1", "an unrelated replacement"),
                 ("g-1-1", "an unrelated replacement, extended"), ("g-1-2", "other"),
                 ("g-1-2", "other, extended"), ("g-1-1", "last")]
# Write 3 re-inserts the text write 1 left and drops what write 2 left: a restore.
_RESTORE = [("g-1-1", "alpha"), ("g-1-1", "alpha beta"), ("g-1-1", "gamma"),
            ("g-1-1", "restored: alpha beta"), ("g-1-1", "last")]
SNAP3 = "2026-09-22T00-00-03_alpha"  # the snapshot of write 3: pre of write 3, post of write 2


def test_an_unreadable_snapshot_does_not_end_the_run_and_the_rest_is_judged(monkeypatch, capsys):
    rep, rc = _run_main(monkeypatch, capsys, _INTACT, gone=(3,))
    assert [r["verdict"] for r in rep["rows"]] == ["preserved", "preserved", "new"], rep["rows"]
    assert rep["examined"] == 3 and rep["clobbered"] == 0
    assert rc == 2


def test_the_unreadable_snapshot_is_named_with_the_writes_it_blocked(monkeypatch, capsys):
    rep, _ = _run_main(monkeypatch, capsys, _INTACT, gone=(3,))
    assert rep["unreadable"] == 1 and rep["unjudged"] == 2
    (snap,) = rep["unreadable_snapshots"]
    assert snap["snapshot"] == SNAP3 and "f53bf84b" in snap["error"], snap
    assert sorted((b["goal"], b["snapshot"]) for b in snap["blocked"]) == [
        ("g-1-1", "2026-09-22T00-00-03"), ("g-1-2", "2026-09-22T00-00-02")]


def test_an_unreadable_snapshot_is_loud_on_both_streams_and_never_a_clean_result(
        monkeypatch, capsys):
    out, rc, err = _run_main(monkeypatch, capsys, _INTACT, as_json=False, gone=(3,), with_err=True)
    assert rc == 2
    assert ("UNREADABLE=1 snapshot(s) could not be restored; 2 narrative write(s) were NOT judged"
            in out)
    assert SNAP3 in out and GONE_MSG in out
    assert "NOT a clean result" in err and SNAP3 in err and GONE_MSG in err
    # The lane selects findings on CLOBBERED=[1-9]. No clobber was found, so none may be printed:
    # this run reads as BLIND through its exit code instead.
    assert not re.search(r"CLOBBERED=[1-9]", out + err), out


def test_an_intact_history_is_clean_beside_the_unreadable_cases(monkeypatch, capsys):
    """Positive control: the same history with nothing missing judges all five writes, exits 0."""
    rep, rc, err = _run_main(monkeypatch, capsys, _INTACT, with_err=True)
    assert rep["examined"] == 5 and rep["unreadable"] == 0 and rep["unjudged"] == 0
    assert rc == 0 and "UNREADABLE" not in err


def test_a_real_clobber_still_wins_the_exit_code_beside_an_unreadable_snapshot(
        monkeypatch, capsys):
    monkeypatch.setattr(nca, "_board_correction", lambda *a, **k: None)
    # Snapshot 4 is the pre of write 4 and the post of write 3; the clobbering write 1 stays judged.
    rep, rc = _run_main(monkeypatch, capsys, _WITH_CLOBBER, gone=(4,))
    assert [r["verdict"] for r in rep["rows"]] == ["preserved", "CLOBBERED", "new"], rep["rows"]
    assert rep["clobbered"] == 1 and rep["unreadable"] == 1 and rep["unjudged"] == 2
    assert rc == 1


@pytest.mark.parametrize("gone, restored_from, unreadable", [
    ((), "2026-09-22T00-00-02", 0), ((2,), "2026-09-22T00-00-01", 1)],
    ids=["intact", "nearest-older-snapshot-gone"])
def test_an_unreadable_older_snapshot_in_a_restore_lookback_is_skipped(
        monkeypatch, capsys, gone, restored_from, unreadable):
    """The lookback loads OLDER snapshots to find the value a repair re-inserted. One whose storage
    is gone cannot witness it, so it is skipped and the next older one still gets its turn: the row
    is still found to be a restore and nothing is left unjudged. --examine 1 keeps every older
    snapshot out of the examined rows, so this is the lookback path and no other."""
    rep, rc = _run_main(monkeypatch, capsys, _RESTORE, gone=gone, examine=1)
    (row,) = rep["rows"]
    assert row["verdict"] == "restored" and restored_from in row["note"], row
    assert rep["unreadable"] == unreadable and rep["unjudged"] == 0 and rc == 0


def test_only_a_missing_snapshot_is_unreadable_any_other_restore_failure_still_crashes(
        monkeypatch, capsys):
    """guard-373: the catch is the one documented condition, storage gone. A vacuumed snapshot, a
    corrupt blob or a malformed manifest must still end the run loudly, never read as a skip."""
    with pytest.raises(ValueError, match="vacuumed"):
        _run_main(monkeypatch, capsys, _INTACT, broken=(3,))


def _real_store(tmp_path, monkeypatch, writes):
    """A REAL .history store for `writes` (every snapshot a full blob, anchor_interval=1), with the
    audit pointed at it. Returns (target, base, manifest names oldest first)."""
    hs = nca._history_store
    base = tmp_path / "world"
    base.mkdir()
    target = base / "aspirations.jsonl"
    clock = iter(range(1000))
    monkeypatch.setattr(hs, "_now_iso", lambda: "2026-09-22T00-00-%02d.000000" % next(clock))
    state = {gid: "" for gid, _ in writes}
    names = []
    for gid, note in writes:
        goals = [{"id": g, "progress_note": v} for g, v in state.items()]
        content = json.dumps({"id": "asp-1", "goals": goals}).encode("utf-8")
        names.append(hs.save(target, content, base, "alpha", "update-goal %s progress_note" % gid,
                             anchor_interval=1).name)
        state[gid] = note
    monkeypatch.setattr(nca, "_board_correction", lambda *a, **k: None)
    monkeypatch.setattr(nca.H, "resolve_target", lambda f: target)
    monkeypatch.setattr(nca.H, "resolve_base_dir", lambda t: base)
    monkeypatch.setattr(nca.H, "_find_history_snapshots", lambda t: hs._list_manifest_files(base, t))
    monkeypatch.setattr(sys, "argv", ["narrative-clobber-audit.py", "--examine", "100", "--json"])
    return target, base, names


@pytest.mark.parametrize("patches_dir", [False, True], ids=["no-patches-dir", "empty-patches-dir"])
def test_a_real_history_store_with_an_unreadable_blob_is_survived(
        tmp_path, monkeypatch, capsys, patches_dir):
    """The seam test. The audit's catch only helps if _history_store really raises
    FileNotFoundError for a snapshot whose blob is gone, so both raise sites are driven: no patches
    directory for the hash prefix, and an empty one, which is the state in the goal's traceback
    (the last line of _resolve_chain)."""
    hs = nca._history_store
    target, base, names = _real_store(tmp_path, monkeypatch, _INTACT)
    assert nca.main() == 0  # positive control: the intact store audits clean
    assert json.loads(capsys.readouterr().out)["examined"] == 5
    victim = names[3]
    vhash = hs._read_manifest(hs._manifest_dir(base, target) / victim)["hash"]
    hs._blob_path(base, vhash).unlink()
    if patches_dir:
        (base / ".history" / "patches" / vhash[:2]).mkdir(parents=True, exist_ok=True)
    with pytest.raises(FileNotFoundError, match=vhash[:8]):
        hs.restore(target, victim, base)  # the contract the audit relies on
    rc = nca.main()
    rep = json.loads(capsys.readouterr().out)
    assert rc == 2 and rep["examined"] == 3 and rep["unreadable"] == 1 and rep["unjudged"] == 2
    (snap,) = rep["unreadable_snapshots"]
    assert snap["snapshot"] == victim and vhash[:8] in snap["error"], snap
