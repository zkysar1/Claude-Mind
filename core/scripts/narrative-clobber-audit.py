#!/usr/bin/env python3
"""Detect narrative-field CLOBBERS in the goal store (guard-5228).

`aspirations-update-goal.sh <id> progress_note|outcome_note` REPLACES the field.
It does not append and it warns about nothing, so a write meant as an addendum
silently destroys the prior note. Four such losses were measured in a single
session on 2026-08-26 (zeta); three of the four destroyed PEER findings,
including a safety correction against a command that would have emptied a live
production place.

THE PREDICATE IS CONTAINMENT, NOT LENGTH. A length delta detects only the
shrinking case: one measured clobber read +11 chars because the replacing note
happened to be the same size as the one it destroyed. This audit asks whether
the pre-write content still appears in the post-write content, which is the
question that actually matters. (guard-5679 calls this "a size heuristic
(post < pre)" — that was never true of this file and is corrected there.)

CONTAINMENT IS NECESSARY, NOT SUFFICIENT. SANCTIONED writes also fail it, so
a bare containment verdict over-reports, and that over-reporting is not merely
noisy: `if clob:` is the ONLY branch that prints the recovery footer, so every
false positive walks an agent up to a recipe whose destructive sibling has
already caught three of them (guard-5651, guard-4165). Measured 2026-09-01 on
two boxes independently — one 6 of 6, the other 4 of 5 — the majority of flagged
rows were sanctioned. Hence these reclassifications, each narrow, each still
printed (the rotation one is explained beside ROTATE_NOTICE_HEAD):

  superseded — a recurring goal's per-occurrence supersede, where the DESTROYED
    note itself carries a properly-shaped script provenance stamp (`:auto`, or
    `:deferred` — see _provenance_stamp; the second token was found only by
    widening --examine past its default). The stamp on the PRE value is
    load-bearing: the mechanism's own rule is that an unstamped note was
    hand-written and must never be superseded, and its recurring branch has no
    never-clobber test to enforce that (guard-5049, g-115-7733). Keying on
    `recurring` alone would have hidden that live defect, which is the one TRUE
    positive in this class — an exemption must never be broader than the thing
    it exempts (guard-3086).
  restored — the write re-inserts an OLDER snapshot's value, i.e. it is a repair
    putting destroyed history back. Containment cannot see this because recovered
    text lands in the MIDDLE and the immediately-prior string stops being
    contiguous, so the audit flags the very remedy it exists to prompt.
  superseded (second provenance) — a DELIBERATE CORRECTION the writer announced on
    the board (guard-5835 prescribes replacing a falsified note, and a correct
    replacement cannot carry the false text forward). The weakest evidence here, so
    it is tested last; the block comment above CORRECTION_WINDOW_S says what counts
    and why.

No reclassification drops a row; each is reported beside CLOBBERED. An
exemption you cannot audit is how an exempter's silent false miss survives
review (guard-4015).

MECHANISM. `.history` snapshots are PRE-write: the snapshot whose manifest
summary names an operation holds the state BEFORE that operation. So for a
snapshot at index i (newest-first), the post-state is snapshot i-1. New-store
snapshots carry their summary in the MANIFEST, not in a sibling `.meta` file —
reading `.meta` returns empty for every one of them and yields a confident
zero hits (measured; the first version of this audit did exactly that).

SCOPE — THIS AUDIT IS BOX-LOCAL AND CANNOT SEE PEER AGENTS. `.history/` is in
`owncloud_sync._EXCLUDE_NAMES` and is pruned from the sync walk, so it is never
pushed: it records only writes made ON THIS MACHINE. A fleet whose other agents
run on other boxes therefore reports as a single-agent population here. Measured
2026-08-26 (zeta): 4000 manifests spanning 2026-08-12..08-26 yielded 691
narrative writes and `by_agent: {zeta: 691}` — that is the instrument's blind
spot, NOT evidence that peers do not clobber. A clean run means "no clobber by
the resident agent on this box"; it can never mean "the fleet is clean"
(guard-1715: a scan with an empty population reports clean identically to one
that examined everything). To cover the fleet, run this on each box.

EXIT CODE. 1 = a CLOBBERED row. 2 = none among the writes it could judge, but a snapshot's
storage is gone (restore() raises FileNotFoundError because no blob or patch chain reaches its
hash), so the writes that needed it were NOT judged: a blind run, never a clean one. It names
the snapshot, and precheck-deferrable-battery.py reads rc 2 as BLIND. A clobber always wins the
code, so an unreadable snapshot cannot hide one. 0 = every examined write was judged and none
is an unresolved clobber (g-115-15536).

Read-only. Never writes, never mutates the store.
"""
import argparse, collections, datetime, difflib, json, re, sys, pathlib

_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import history as H
import _history_store
from _history_store import _read_manifest

FIELD_RE = re.compile(r"update-goal\s+(g-\d+-\d+)\s+(progress_note|outcome_note)")

# ANCHORED, LITERAL MARKER MATCH — mirrors closure-evidence-write.sh::_ce_marker_ach
# (its `index($0, tok) == 1 && index($0, " by closure-evidence-write.sh ...") > 0`).
# Keep the two in lockstep; tests/test_narrative_clobber_audit.py pins them together.
#
# WHY ANCHORED AND NOT A SUBSTRING (guard-4015). This is an EXEMPTER, not a
# detector, so a false match is a SILENT false MISS that disables the protection
# — the inverse of the noisy self-reference family. A bare `in` test would exempt
# any note that merely MENTIONS the token, and diagnostic notes about this very
# mechanism do exactly that (measured: the closure narrative for 
# quotes the supersede marker verbatim while explaining it). closure-evidence-
# write.sh already shipped this same fix for the same reason (); this
# is the second consumer of that shape, not a new idea.
CE_AUTO_MARK = "[closure-evidence:auto]"
CE_DEFER_MARK = "[closure-evidence:deferred]"
CE_AUTO_SHAPE = " by closure-evidence-write.sh (achievedCount="
CE_SUPERSEDE_MARK = "[closure-evidence] SUPERSEDES a prior-occurrence note"

# ANCHORED, LITERAL MARKER MATCH — mirrors goal-field-append.py::ROTATE_NOTICE_HEAD.
# Keep the two in lockstep; tests/test_narrative_clobber_audit.py pins them together.
#
# THE THIRD SANCTIONED WRITE that fails containment, after the two closure-evidence
# shapes above. goal-field-append.py bounds an oversize note by moving its OLDEST
# blocks to an archive sink and PREPENDING this notice, so the pre-write text stops
# being a substring and the row reads as total loss. guard-6715 already records this
# exact false positive for the hand-executed FOLD and patches the READER; this branch
# fixes the DETECTOR for the AUTOMATIC rotation, which is a different producer (no
# RECEIPT.* is written, so guard-6715's action_hint mis-routes it) and which recurs on
# every note crossing GOAL_NOTE_ROTATE_BYTES, fleet-wide, forever. Leaving it unfixed
# realises guard-6715's own stated cost: "permanent false alarms sitting in the lane's
# output dilute it, so a REAL clobber beside them is less likely to be acted on."
ROTATE_NOTICE_HEAD = "NOTE HISTORY ROTATED"


def _provenance_stamp(text):
    """Which script-written closure-evidence stamp `text` carries, or None.

    Returns "auto", "deferred", or None. The token must START a line AND that
    line must carry the full written shape. A note that pastes a token at the
    start of a line without the shape, or quotes it mid-prose, does NOT match —
    both are real observed cases.

    TWO tokens, not one, and the second was found only by widening the examine
    window past its default (measured: g-115-105, invisible at --examine 20 and
    the sole CLOBBERED row at 68). `deferred` is written when an occurrence
    DECLINES to supersede a note it cannot prove is machine-written, and its own
    text states the contract: "The NEXT occurrence MAY supersede it." So the
    write that consumes that grace is sanctioned by the mechanism itself.
    """
    for line in (text or "").splitlines():
        if CE_AUTO_SHAPE not in line:
            continue
        if line.startswith(CE_AUTO_MARK):
            return "auto"
        if line.startswith(CE_DEFER_MARK):
            return "deferred"
    return None


def _has_auto_marker(text):
    """True when text carries EITHER script-written provenance stamp."""
    return _provenance_stamp(text) is not None


def _summary(snap):
    try:
        return (_read_manifest(snap).get("summary") or "").strip()
    except Exception:
        return ""


def _goal(content, gid):
    for line in content.splitlines():
        if gid not in line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        for g in rec.get("goals", []):
            if g.get("id") == gid:
                return g
    return None


def _note(content, gid, field):
    g = _goal(content, gid)
    return None if g is None else (g.get(field) or "")


ROTATE_STAMP_RE = re.compile(
    re.escape(ROTATE_NOTICE_HEAD) + r"\s+(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")


def _rotation_stamp(value):
    """The ISO stamp of a rotation notice STARTING `value`, else None.

    Anchored at position 0 on purpose: a note that merely QUOTES the header
    mid-text must not read as a rotation (guard-4015 — the same shape the CE
    markers defend against; diagnostic notes about this very mechanism quote it
    verbatim, including the one that motivated this branch).
    """
    if not value or not value.startswith(ROTATE_NOTICE_HEAD):
        return None
    m = ROTATE_STAMP_RE.match(value)
    return m.group(1) if m else None


def _rotation_check(pre, post, gid, field):
    """Did THIS write rotate? -> (is_rotation, why).

    This is an EXEMPTER, so it must fail toward CLOBBERED (guard-4015): an
    exempter that over-matches is a SILENT false miss that disables the
    protection, unlike a detector that over-matches and announces itself.

    THE NOTICE IS PERSISTENT — this is the whole difficulty, and the naive
    reading of it is a FALSE GREEN. rotate_oversize PREPENDS the notice, so it
    survives every later append and a field that rotated once carries it
    forever. "Does post carry the marker?" therefore answers "has this field
    EVER rotated?", never "was THIS write the rotation" — and it would clear a
    GENUINE clobber of a previously-rotated field, which is the one direction an
    exempter must never fail in. Measured by alpha on a fleet box 2026-09-22T06:30
    (a `preserved` row that GREW, 7567 -> 16117, carried the marker too) and
    reproduced adversarially here before this branch was rewritten.

    THE DISCRIMINATOR IS THE STAMP DELTA. A rotation writes a NEW notice with
    its own timestamp, so:

        post's notice stamp must be STRICTLY NEWER than pre's (or pre has none).

    That is exact, needs no wall-clock tolerance and no KEEP_BYTES arithmetic —
    the latter would be wrong anyway, because the trim lands on a BLOCK boundary
    rather than on the constant (measured by zeta on a fleet box, same day). Both
    values are already in hand, so it costs nothing.

    Then two conjuncts for RECOVERABILITY, because a rotation's promise is that
    the removed blocks are still readable:
      * the notice NAMES this goal's own sink (a header copied from another
        goal's note cannot borrow that goal's archive);
      * that sink EXISTS — a note ASSERTING an archive is a claim, not evidence
        (guard-6715; archive-before-delete.md step 4). The path is DERIVED the
        way the producer derives it, never parsed out of a sentence that may be
        reworded.
    """
    post_stamp = _rotation_stamp(post)
    if post_stamp is None:
        return False, ""                      # not a rotation — caller falls through
    pre_stamp = _rotation_stamp(pre)
    if pre_stamp is not None and post_stamp <= pre_stamp:
        # Inherited notice, unchanged by this write. ISO-8601 in a fixed shape
        # sorts lexicographically, so string compare IS chronological compare.
        return False, ("rotation notice is INHERITED (unchanged stamp %s) — this "
                       "write did not rotate" % post_stamp)
    if not gid or not field:
        return False, "rotation notice present but goal/field unknown — cannot verify"
    try:
        from _paths import WORLD_DIR          # resolved per-agent; never hand-derived
        sink = pathlib.Path(WORLD_DIR) / "audit-reports" / "goal-note-archive" \
            / ("%s.%s.md" % (gid, field))
    except Exception as e:                    # pragma: no cover - env-dependent
        return False, "rotation notice present but WORLD_DIR unresolvable (%s)" % e
    # THE NOTICE NAMES THE SINK IN TWO SPELLINGS. rotate_oversize writes it
    # world-relative since 7b4eac3bfb (the writing box's absolute path resolves on no
    # other box); a notice written before that carries the absolute path. Both name
    # THIS goal's own sink, and neither can borrow another goal's, because the goal and
    # field are in the file name. The relative spelling must stand alone (no longer root
    # in front of it), so the exempter still fails toward CLOBBERED (guard-4015).
    # Measured when only the absolute spelling matched:  progress_note
    # 45480 -> 2964 at 2026-12-17T12:03:22 read CLOBBERED, the archive on disk and
    # holding the moved text verbatim (guard-3251, guard-6715).
    head = post[:4000]
    shown = "world/" + sink.relative_to(pathlib.Path(WORLD_DIR)).as_posix()
    if str(sink) not in head and not re.search(r"(?<![\w./-])" + re.escape(shown), head):
        return False, "rotation notice does not name this goal's archive sink"
    if not sink.exists():
        return False, "rotation notice names a MISSING archive: %s" % sink
    return True, "rotated at %s; archive verified: %s (%d B)" % (
        post_stamp, sink.name, sink.stat().st_size)


# THE FOURTH SANCTIONED WRITE: a DELIBERATE CORRECTION (guard-5835, ).
#
# guard-5835 prescribes REPLACING a narrative field whose claim was falsified, and a
# retraction must not carry the false text forward — so a correct replacement fails
# containment by construction and is byte-indistinguishable, at that predicate, from
# an accidental read-and-concatenate clobber. Five rows by four agents between
# 2026-09-06 and 2026-10-16 were exactly this, and each walked its reader toward a
# footer whose append recipe guard-5835 calls inverted for this shape.
#
# WHAT SEPARATES THE TWO IS NOT THE TEXT, IT IS WHETHER THE AUTHOR ANNOUNCED IT. A
# similarity score cannot tell them apart:  (a true loss) and  (a
# correct retraction) both grew, both were outcome_note, both replaced the whole note.
# The announcement is already made, by existing practice, on the board — measured
# 2026-10-18 (alpha): 790 posts tagged or typed `correction` across
# coordination, findings and general in the preceding 60 days.
#
# THE EVIDENCE, every part a STRUCTURED field compared for equality, never a
# substring of prose (guard-4015: an exempter that scrapes free text inherits the
# scraper's precision, and its false matches are silent):
#   * the post's author IS the snapshot's author — a peer's correction is not this
#     writer's announcement;
#   * the post lies within CORRECTION_WINDOW_S of the write. The measured pairs were
#     43 s before, 14 s before, 18 s after and 181 s after, so 15 minutes is margin
#     and not tuning;
#   * the post is correction-class: type `correction`, or a WHOLE tag in
#     CORRECTION_TAGS (board.md documents them and a test pins the two together);
#   * the post is tied to THIS goal by a whole tag — the goal id, or the
#     `affects:<id>` form insight-trigger posts use — or by one reply_to hop to a
#     post of the same author that is.
#
# IT IS THE WEAKEST EVIDENCE IN THIS FILE. A rotation has a verified archive and a
# recurring supersede has a script stamp; this is an announcement, and it cannot prove
# that nothing ELSE was lost along with the retracted claim. So it is the LAST test
# before CLOBBERED (guard-6943: below every stronger test, above the fall-through it
# corrects), and the row says what it rests on: the post's id, and that the replaced
# text now survives only in box-local .history.
#
# NOTHING RE-VERIFIES IT AFTER THE FACT (guard-6244): no script compares the post with
# the replaced text. The only re-check is a reader opening the cited post, and the row
# is printed on every run so that reader has something to open.
#
# ABSENCE FAILS LOUD. No board, an unreadable file, a post outside the window, a
# mislabelled tag, a goal named only in prose — each leaves the row CLOBBERED.
CORRECTION_WINDOW_S = 15 * 60
CORRECTION_TAGS = frozenset({"correction", "self-correction", "retraction"})
CORRECTION_TYPE = "correction"
AFFECTS_PREFIX = "affects:"
# == board.DEFAULT_CHANNELS. Pinned by a test rather than imported: board.py is an
# argparse CLI that reconfigures stdio on import. Partition check (guard-4164), measured
# 2026-10-18 on every channel store in the board dir: of 919 correction-class posts in
# the preceding 60 days, 904 sit on these four channels and 15 on `reasoning`, none of
# which names a goal by tag or by a same-author reply hop, so reading it reclassifies no
# row; no other channel holds one.
BOARD_CHANNELS = ("general", "findings", "coordination", "decisions")


def _snapshot_time(name):
    """UTC datetime a snapshot name stamps (the moment of the write), or None."""
    try:
        return datetime.datetime.strptime(name[:19], "%Y-%m-%dT%H-%M-%S")
    except ValueError:
        return None


def _post_time(post):
    try:
        return datetime.datetime.strptime(str(post.get("timestamp"))[:19],
                                          "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def _tags(post):
    tags = post.get("tags")
    return [t for t in tags if isinstance(t, str)] if isinstance(tags, list) else []


def _is_correction(post):
    return post.get("type") == CORRECTION_TYPE or any(t in CORRECTION_TAGS for t in _tags(post))


def _names_goal(post, gid):
    tags = _tags(post)
    return gid in tags or AFFECTS_PREFIX + gid in tags


def _board_posts(needles, stats=None):
    """Stream every post, from every default channel's WHOLE store, whose line holds a needle.

    Streamed and prefiltered on a substring so memory stays flat: the coordination
    archive alone is 55 MB, and this script has already been OOM-killed once by
    holding whole stores (SNAPSHOT_CACHE). Measured 2026-10-18 (alpha): all
    four channels' live halves, 27 MB, scan in 0.01 s. The archive is read on
    purpose — rotation moves old posts there and deletes nothing, so a verdict must
    not flip when its evidence rotates. A store that cannot be read is COUNTED in
    `stats`, never raised, so the caller can say so while the row stays loud.
    """
    try:
        from _paths import WORLD_DIR
        import _board_paths
    except Exception:  # pragma: no cover - env-dependent
        if stats is not None:
            stats["board_unreadable"] += 1
        return
    board_dir = pathlib.Path(WORLD_DIR) / "board"
    if not board_dir.is_dir():
        # An absent store is not an empty one (guard-1715): say so.
        if stats is not None:
            stats["board_unreadable"] += 1
        return
    for channel in BOARD_CHANNELS:
        for path in _board_paths.channel_paths(board_dir, channel):
            try:
                fh = open(path, "r", encoding="utf-8", errors="replace")
            except OSError:
                if stats is not None:
                    stats["board_unreadable"] += 1
                continue
            with fh:
                for line in fh:
                    if not any(n in line for n in needles):
                        continue
                    try:
                        post = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(post, dict):
                        yield post


def _board_post(post_id, stats=None):
    """The board post whose id is `post_id`, or None."""
    for post in _board_posts((post_id,), stats):
        if post.get("id") == post_id:
            return post
    return None


def _board_correction(gid, author, when, stats=None):
    """The board announcement that makes this write a deliberate correction, or None.

    Returns the row's `why` — the evidence, named — rather than a bool, so the
    reader can open the post and check it. What counts, and why, is the block
    comment above. The `why` must never contain the audit's own verdict token
    followed by `=` and a digit: the precheck lane selects on that text (guard-3296).
    """
    if not (gid and author and when):
        return None
    lo = when - datetime.timedelta(seconds=CORRECTION_WINDOW_S)
    hi = when + datetime.timedelta(seconds=CORRECTION_WINDOW_S)
    hours, t = set(), lo.replace(minute=0, second=0, microsecond=0)
    while t <= hi:
        hours.add("msg-" + t.strftime("%Y%m%d-%H"))   # every hour the window touches
        t += datetime.timedelta(hours=1)
    near = []
    for post in _board_posts(hours, stats):
        at = _post_time(post)
        if (post.get("author") == author and at is not None and lo <= at <= hi
                and _is_correction(post)):
            near.append((abs((at - when).total_seconds()), str(post.get("id")), at, post))
    for _dist, _pid, at, post in sorted(near, key=lambda n: n[:2]):
        if _names_goal(post, gid):
            tie = "names the goal"
        else:
            target = post.get("reply_to")
            parent = _board_post(target, stats) if isinstance(target, str) and target else None
            if not (parent and parent.get("author") == author and _names_goal(parent, gid)):
                continue
            tie = "replies to %s, which names the goal" % target
        secs = int((at - when).total_seconds())
        return ("deliberate correction: board post %s (type %s, tags %s) by the same author, "
                "%d s %s the write; it %s. The replaced text survives only in box-local .history"
                % (post.get("id"), post.get("type"), ",".join(_tags(post)),
                   abs(secs), "before" if secs < 0 else "after", tie))
    return None


def _classify(pre, post, goal, restore_lookup=None, gid=None, field=None,
              correction_lookup=None):
    """Verdict for one narrative write, as (verdict, why).

    `goal` is the POST-write goal record (may be None). `restore_lookup` is a
    zero-arg callable returning the older snapshot name whose value `post`
    re-inserts, or None — a callable rather than a value so the expensive
    lookback runs ONLY for rows that would otherwise be reported as loss.
    `correction_lookup` is the same shape for a deliberate correction: it returns
    the `why` naming the board post that announced this write, or None. It is
    consulted last and only for a row that would otherwise be CLOBBERED; omitting
    it leaves such a row CLOBBERED (the loud default).
    `gid`/`field` identify the row so the rotation exemption can VERIFY the
    archive; both default to None, and without them a rotation stays CLOBBERED.
    """
    if not pre:
        return "new", ""
    if pre.strip() in post:
        return "preserved", ""
    # Containment failed. Necessary, not sufficient: FOUR SANCTIONED writes also
    # fail it. Reclassify those four narrowly; everything else stays CLOBBERED.
    #
    # guard-3328: enumerate where EVERY outcome of a new test routes. This one
    # has four, and only the first is new-quiet —
    #   notice absent                      -> why == "", fall through UNCHANGED
    #   notice INHERITED (stamp unchanged) -> CLOBBERED, and say so  <- the false-green case
    #   notice NEW + archive verified      -> "rotated"  (exempt)
    #   notice NEW + archive MISSING       -> CLOBBERED, and say so (the alarming case)
    #   notice NEW + unnamed/unresolvable  -> CLOBBERED, and say so
    is_rot, rot_why = _rotation_check(pre, post, gid, field)
    if is_rot:
        return "rotated", rot_why
    if rot_why:
        return "CLOBBERED", rot_why
    stamp = _provenance_stamp(pre)
    if (goal or {}).get("recurring") and stamp:
        # closure-evidence-write.sh deliberately replaces occurrence N-1's note
        # with occurrence N's, says so in the note it writes, and leaves the
        # prior text in .history. The auto marker must be on the DESTROYED note:
        # the mechanism's own rule is that an unstamped note was hand-written and
        # must never be superseded, and its recurring branch has no never-clobber
        # test to enforce that (guard-5049, ). Keying on `recurring`
        # alone would hide that live defect — the one TRUE positive in this class.
        if stamp == "deferred":
            # The prior occurrence DECLINED to supersede because it could not
            # prove the note was machine-written, and said so: "The NEXT
            # occurrence MAY supersede it." This write consumes that grace. It
            # is sanctioned, but it is also the ONE place the framework
            # knowingly destroys possibly-hand-written text, so say so in the
            # row rather than letting it read like any other supersede.
            return ("superseded",
                    "deferred grace consumed — prior note may be hand-written (g-115-7733)")
        return "superseded", "recurring auto-note -> auto-note"
    if restore_lookup:
        src = restore_lookup()
        if src:
            # A repair re-inserts recovered history into the MIDDLE of the field,
            # so the immediately-prior text stops being contiguous and containment
            # reads the remedy as the disease.
            return "restored", "re-inserts %s" % src
    if correction_lookup:
        # The weakest evidence, so the last test (guard-6943): a same-author board
        # post announced this write as a correction. guard-3328 routing for it —
        #   lookup omitted                     -> CLOBBERED (loud default)
        #   lookup finds no qualifying post    -> CLOBBERED
        #   lookup finds one                   -> "superseded", with the post named
        announced = correction_lookup()
        if announced:
            return "superseded", announced
    return "CLOBBERED", ""


def _live_content(target):
    """The live goal store's text, or None when it cannot be read. None is NO
    EVIDENCE: a row that needed it stays CLOBBERED (the loud default)."""
    try:
        return pathlib.Path(target).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None


def _resolved(pre, current):
    """Why the destroyed text is back in the field's CURRENT value, or None ().

    A clobber is a write event; once the text is restored the event is still in
    `.history` forever, so a verdict keyed on the write alone never clears and rc
    stays 1 on a fully repaired box. Two tests, strictest first:
      contained  — the whole pre-write note appears verbatim in the live note;
      in order   — every non-blank pre-write LINE appears in the live note, in
                   order, i.e. the live note has insertions around it and no
                   deletion of it. A repair that lands the old block in the MIDDLE
                   of a longer note fails the first test and passes this one.
    A note with one long line that the live value has since edited passes neither,
    so partial or reworded recovery stays CLOBBERED. Compared against THIS box's
    live mirror, so a lagging mirror can only fail toward CLOBBERED."""
    if current is None:
        return None
    p = (pre or "").strip()
    if not p:
        return None
    if p in current:
        return "pre-write text is present again in the live note (contained)"
    pre_lines = [ln.strip() for ln in p.splitlines() if ln.strip()]
    cur_lines = [ln.strip() for ln in current.splitlines() if ln.strip()]
    if len(pre_lines) < 2:
        return None
    sm = difflib.SequenceMatcher(None, pre_lines, cur_lines, autojunk=False)
    if sum(b.size for b in sm.get_matching_blocks()) == len(pre_lines):
        return "every pre-write line is present again in the live note, in order"
    return None


def _direction(pre_chars, post_chars):
    """How the write changed the field's size: (word, signed delta in chars)."""
    delta = post_chars - pre_chars
    return ("grew" if delta > 0 else "shrank" if delta < 0 else "same"), delta


# How many OLDER writes to the same goal+field a restore check will materialize.
# Bounded because each load reconstructs the whole store from the blob chain.
# The bound is REPORTED when it bites (never a silent cap): a truncated lookback
# can only UNDER-detect restores, which fails toward CLOBBERED — the loud side.
RESTORE_LOOKBACK = 8

# How many whole-store snapshots load() keeps in memory at once. Each one is the
# ENTIRE target file (the goal store by default: 29 MB on disk, more once
# decoded) and a row only ever compares two. Unbounded until 2026-09-22:
# `--examine 400` grew to 4.9 GB and then 7.4 GB on a fleet box and was OOM-killed
# both times. The bound changes memory only, never a verdict: load() returns
# the same content either way, and an evicted snapshot is reconstructed again.
SNAPSHOT_CACHE = 2


def _restored_from(post, gid, field, i, hits, load, stats=None):
    """Name the older snapshot whose value `post` re-inserts, or None.

    `hits` is newest-first, so an index j > i is OLDER. A repair write puts
    destroyed history back into the field; the recovered text is the value from
    a PRIOR write, so it appears verbatim inside `post` even though the
    immediately-prior text does not.
    """
    checked = 0
    for j, p2, gid2, f2 in hits:
        if j <= i or gid2 != gid or f2 != field:
            continue
        if checked >= RESTORE_LOOKBACK:
            if stats is not None:
                stats["restore_lookback_truncated"] += 1
            return None
        checked += 1
        try:
            old = _note(load(p2), gid, field)
        except FileNotFoundError:  # lookback: an older snapshot whose storage is gone
            # It cannot witness a restore, which can only UNDER-detect restores and so fails
            # toward CLOBBERED, the loud side. load() has recorded it, so the report names it
            # ().
            continue
        if old and old.strip() and old.strip() in post:
            return p2.name[:19]
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scan", type=int, default=400,
                    help="manifests to scan for narrative writes (cheap; default 400)")
    ap.add_argument("--examine", type=int, default=20,
                    help="most-recent narrative writes to materialize (expensive; default 20)")
    ap.add_argument("--file", default="world/aspirations.jsonl")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    target = H.resolve_target(a.file)
    base = H.resolve_base_dir(target)
    snaps = H._find_history_snapshots(target)[:a.scan]

    non_empty = 0
    hits = []
    for i, p in enumerate(snaps):
        s = _summary(p)
        if s:
            non_empty += 1
        if i > 0:
            m = FIELD_RE.search(s)
            if m:
                hits.append((i, p, m.group(1), m.group(2)))

    # POSITIVE CONTROL. Zero non-empty summaries across a non-empty snapshot list
    # means the manifest read is broken, not that nothing was written — the exact
    # failure that made this audit's first version report 0 hits (guard-2298).
    if snaps and non_empty == 0:
        print("[narrative-clobber-audit] MANIFEST READ IS BROKEN: %d snapshots, 0 with a "
              "summary. This is NOT a clean result — hits below are meaningless."
              % len(snaps), file=sys.stderr)
        return 2

    cache = collections.OrderedDict()  # least recently used first
    unreadable = {}  # snapshot name -> {"error": str, "blocked": [(row snapshot, goal, field)]}

    def load(p):
        if p.name in cache:
            cache.move_to_end(p.name)
            return cache[p.name]
        while cache and len(cache) >= SNAPSHOT_CACHE:
            cache.popitem(last=False)  # evict BEFORE restoring, so the peak stays bounded
        try:
            c = _history_store.restore(target, p.name, base)
        except FileNotFoundError as e:  # load: the snapshot, or its blob/patch chain, is gone
            # Only this class (guard-373): it is the documented "storage is gone" condition, and
            # a corrupt blob or a malformed manifest must still crash loudly. Record it, then let
            # the caller skip the writes that needed it: one snapshot must not end the run
            # (). _history_store keeps raising: save() and the restore CLI rely on it.
            unreadable.setdefault(p.name, {"error": str(e), "blocked": []})
            raise
        cache[p.name] = c.decode("utf-8") if isinstance(c, bytes) else c
        return cache[p.name]

    rows = []
    live = {"text": None, "tried": False}
    stats = {"restore_lookback_truncated": 0, "board_unreadable": 0}
    for i, p, gid, field in hits[:a.examine]:
        _ts, agent = H.parse_snapshot_name(p.name)
        loading = p  # the snapshot being restored, so a failure names the right one
        try:
            pre = _note(load(p), gid, field)
            loading = snaps[i - 1]
            post = _note(load(loading), gid, field)
        except FileNotFoundError:  # main loop: this write cannot be judged; the rest still are
            unreadable[loading.name]["blocked"].append((p.name[:19], gid, field))
            continue
        if pre is None or post is None:
            continue
        verdict, note = _classify(
            pre, post, _goal(load(snaps[i - 1]), gid),
            lambda: _restored_from(post, gid, field, i, hits, load, stats),
            gid=gid, field=field,
            correction_lookup=lambda: _board_correction(
                gid, agent, _snapshot_time(p.name), stats))
        live_chars = None
        if verdict == "CLOBBERED":
            # The write was a loss; is the text back NOW? Read the live store once,
            # only for a row that needs it.
            if live["text"] is None and not live["tried"]:
                live["tried"] = True
                live["text"] = _live_content(target)
            cur = None if live["text"] is None else _note(live["text"], gid, field)
            why = _resolved(pre, cur)
            if why:
                verdict, note, live_chars = "RESOLVED", why, len(cur)
        direction, delta = _direction(len(pre), len(post))
        row = {"snapshot": p.name[:19], "agent": agent, "goal": gid,
               "field": field, "pre_chars": len(pre), "post_chars": len(post),
               "direction": direction, "delta_chars": delta,
               "verdict": verdict, "note": note}
        if live_chars is not None:
            row["live_chars"] = live_chars
        rows.append(row)

    clob = [r for r in rows if r["verdict"] == "CLOBBERED"]
    sup = [r for r in rows if r["verdict"] == "superseded"]
    res = [r for r in rows if r["verdict"] == "restored"]
    rot = [r for r in rows if r["verdict"] == "rotated"]
    rsv = [r for r in rows if r["verdict"] == "RESOLVED"]
    blocked = [r for u in unreadable.values() for r in u["blocked"]]  # unjudged writes
    by_agent = {}
    for r in clob:
        by_agent[r["agent"]] = by_agent.get(r["agent"], 0) + 1

    if a.json:
        print(json.dumps({"scanned": len(snaps), "narrative_writes_found": len(hits),
                          "examined": len(rows), "clobbered": len(clob),
                          "superseded": len(sup), "restored": len(res),
                          "rotated": len(rot), "resolved": len(rsv),
                          "restore_lookback_truncated": stats["restore_lookback_truncated"],
                          "board_unreadable": stats["board_unreadable"],
                          "unreadable": len(unreadable), "unjudged": len(blocked),
                          "unreadable_snapshots": [
                              {"snapshot": n, "error": u["error"],
                               "blocked": [{"snapshot": s, "goal": g, "field": f}
                                           for s, g, f in u["blocked"]]}
                              for n, u in unreadable.items()],
                          "by_agent": by_agent, "rows": rows}, indent=1))
    else:
        print("scanned=%d manifests | narrative writes found=%d | examined=%d"
              % (len(snaps), len(hits), len(rows)))
        print("%-20s %-9s %-13s %-13s %6s %6s  %-10s %s"
              % ("snapshot", "agent", "goal", "field", "pre", "post", "verdict", "why"))
        for r in rows:
            mark = "  <==" if r["verdict"] == "CLOBBERED" else ""
            print("%-20s %-9s %-13s %-13s %6d %6d  %-10s %s%s"
                  % (r["snapshot"], r["agent"], r["goal"], r["field"],
                     r["pre_chars"], r["post_chars"], r["verdict"],
                     "(%s %+d chars) %s" % (r["direction"], r["delta_chars"],
                                            r.get("note", "")), mark))
        print("\nCLOBBERED=%d  by agent: %s" % (len(clob), by_agent or "none"))
        # The reclassified rows are PRINTED, not dropped. They failed containment
        # and were then shown to be sanctioned; hiding them would make the
        # exemption unauditable, which is how an exempter's silent false miss
        # (guard-4015) survives review.
        print("reclassified (NOT data loss, and NOT hidden — rows above): "
              "superseded=%d restored=%d rotated=%d resolved=%d"
              % (len(sup), len(res), len(rot), len(rsv)))
        if rsv:
            print("RESOLVED = the write destroyed text, and that text is present again in the "
                  "LIVE note (this box's mirror); the row stays in `.history` forever, so it "
                  "is reported, not counted, and rc keys on unresolved clobbers only.")
        if stats["restore_lookback_truncated"]:
            print("NOTE: restore lookback hit its %d-write bound on %d row(s) — those "
                  "may be restores reported as CLOBBERED. Truncation can only "
                  "UNDER-detect restores, so it fails toward the loud side."
                  % (RESTORE_LOOKBACK, stats["restore_lookback_truncated"]))
        if stats["board_unreadable"]:
            print("NOTE: the board could not be fully read (%d store/file(s) unreadable) while "
                  "looking for correction announcements — a row listed as CLOBBERED may be a "
                  "deliberate correction. An unread board can only UNDER-detect, so it fails "
                  "toward the loud side." % stats["board_unreadable"])
        if unreadable:
            # A snapshot whose storage is gone hides every write that needed it, and a clobber in
            # one of those writes would be invisible here, so each is named ().
            print("UNREADABLE=%d snapshot(s) could not be restored; %d narrative write(s) were NOT "
                  "judged%s." % (len(unreadable), len(blocked), "" if blocked else
                                 " (each was only a restore-lookback candidate, which can only "
                                 "under-detect restores and so fails toward CLOBBERED)"))
            for n, u in unreadable.items():
                print("  %s  %s" % (n, u["error"]))
                for s, g, f in u["blocked"]:
                    print("    not judged: %s %s (the write at %s)" % (g, f, s))
        print("SCOPE: box-local. .history is never synced, so only writes made ON THIS "
              "MACHINE are visible — a single-agent result is expected and is NOT a "
              "fleet all-clear. Run on each box to cover the fleet.")
        if clob:
            print("Recover per guard-5228: the snapshot named in each row IS the pre-write "
                  "state; _history_store.restore() RETURNS content instead of writing it.")
            # The sentence above is TRUE of the module function and FALSE of the
            # identically-named CLI subcommand, and this footer is read at the exact
            # moment an agent is already recovering from data loss. Three agents have
            # reached for the destructive sibling from here (guard-5651 names this
            # footer as "the one to fix"; guard-4165 records the first firing). Naming
            # the safe call without naming its dangerous twins is what made it a trap.
            print("*** NOT THE CLI. `history.py restore` and `history-restore.sh` are "
                  "IDENTICALLY NAMED and DESTRUCTIVE — they OVERWRITE the live file and "
                  "print one line, so a bare call looks like it returned nothing while it "
                  "has already reverted the store. Three agents have been caught here "
                  "(guard-5651, guard-4165).")
            print("READ-ONLY inspection: py -3 core/scripts/history.py diff <file> <version>. "
                  "FIELD-GRANULAR — takes THIS TABLE'S OWN COLUMNS and is what you actually "
                  "want here: bash core/scripts/history-field.sh <file> <snapshot> "
                  "--goal <goal> --field <field>. Read-only by construction (it never "
                  "reaches a restore path) and it resolves goals NESTED inside an "
                  "aspiration line, which a top-level-only scan reports as a clean "
                  "not-found. `history.py diff` is whole-file: on aspirations.jsonl that "
                  "is one megabytes-long line per aspiration, unreadable per row — which "
                  "is why this recovery kept reading as non-executable (g-115-8462). "
                  "APPEND-SAFE narrative writes: core/scripts/goal-field-append.sh — it avoids "
                  "the read-and-concatenate clobber class entirely (g-115-8404).")
            print("IF A ROW WAS A DELIBERATE CORRECTION of a claim that turned out false, "
                  "REPLACING the note is what guard-5835 prescribes and the append advice above "
                  "does not apply (guard-2407's alternative — the correction at the head, the "
                  "superseded text kept below it — passes containment and never lands here). "
                  "The audit reclassifies a replacement when the writer announced it: a board "
                  "post by the SAME author within %d minutes of the write, tagged correction, "
                  "self-correction or retraction (or typed correction), naming this goal. A row "
                  "still listed has no such post — read its pre-write text read-only before "
                  "deciding it is loss (guard-5904)." % (CORRECTION_WINDOW_S // 60))
    if blocked:
        # On stderr, so the battery's BLIND reason (it keeps a stderr tail) names the snapshot.
        first = next(n for n, u in unreadable.items() if u["blocked"])
        print("[narrative-clobber-audit] UNREADABLE: %d write(s) were NOT judged because a "
              "snapshot could not be restored — this is NOT a clean result (first: %s: %s)."
              % (len(blocked), first, unreadable[first]["error"]), file=sys.stderr)
    if blocked and not clob:
        # A clobber wins the code, so an unreadable snapshot cannot hide one. With none found, the
        # writes it could not judge make this a BLIND run: 2, the code the manifest check above
        # uses and the battery lane reads as BLIND ().
        return 2
    return 1 if clob else 0


if __name__ == "__main__":
    sys.exit(main())
