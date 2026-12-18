"""Tests for compose_title (gates/goal_title.py): the title a script files.

Scripts that file goals (blocker filing, the board-insight sweep, the drift and
closure sweeps, the capability gate's Unblocks) build a title from an action they
own plus the thing it is about, quoted from another record. Until 2026-12-11 each
did that its own way, and the quoted part brought goal ids, message ids, PR
numbers, a "..." cut and pasted verdict lines into the title (standard rules 1, 3
and 5, core/config/conventions/goal-titles.md).

compose_title is now the one way. What these tests pin: whatever the subject
holds, the result breaks none of the rules a title alone decides that can be
made to refuse (code-name stays a warning by policy; verb-first rests on the
caller's head; look-alike on the open goals). A producer filing through the
add-goal pipeline must not start failing the day one of those rules refuses.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "core" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from gates import goal_title as gt  # noqa: E402

CFG = dict(gt.DEFAULTS)  # max_chars 80, every rule a warning
DASH = " — "
TITLE_ONLY = {"too-long", "cut-off", "goal-id", "pr-number", "hex-id", "date-time",
              "file-path", "pasted-text"}


def compose(head, subject, **kw):
    kw.setdefault("config", CFG)
    return gt.compose_title(head, subject, **kw)


def broken(title):
    return [f["rule"] for f in gt.check(title, config=CFG) if f["rule"] in TITLE_ONLY]


# --- the shape ----------------------------------------------------------------

def test_a_short_subject_is_kept_whole():
    assert compose("Unblock: deploy", "Some original goal") == \
        "Unblock: deploy" + DASH + "Some original goal"


def test_the_separator_is_the_callers():
    assert compose("Unblock:", "the export job times out", sep=" ") == \
        "Unblock: the export job times out"


def test_whitespace_collapses_to_one_line():
    out = compose("Unblock: deploy", "the export\njob   times\tout")
    assert out == "Unblock: deploy" + DASH + "the export job times out"


def test_a_long_subject_is_cut_on_a_word_boundary_to_fit():
    subject = ("Keep the header row when the exporter reloads a file and the "
               "importer retries the upload twice in a row")
    out = compose("Unblock: deploy", subject)
    assert len(out) <= CFG["max_chars"]
    kept = out[len("Unblock: deploy" + DASH):]
    assert subject.startswith(kept) and subject[len(kept)] == " ", "never mid-word"


def test_no_ellipsis_is_added_and_a_trailing_one_is_dropped():
    cut = compose("Unblock: deploy", " ".join(["word"] * 40))
    assert not cut.endswith(("...", "…"))
    pasted = compose("Unblock: deploy", "Assign and start routes have no path to sched...")
    assert pasted == "Unblock: deploy" + DASH + "Assign and start routes have no path to sched"


def test_max_chars_comes_from_the_config():
    out = gt.compose_title("Unblock: deploy", " ".join(["word"] * 40),
                           config={"max_chars": 40})
    assert len(out) <= 40 and out.startswith("Unblock: deploy" + DASH + "word")


# --- references never reach the title ----------------------------------------

@pytest.mark.parametrize("ref", [
    "g-115-149", "asp-115", "guard-4238", "msg-20260916-174721-alpha-5279",
    "PR #12", "#812", "3f9a2c1d", "2026-12-01", "10:15", "core/scripts/export_runner.py",
    "export_runner.py", "VERDICT: REJECT", "insight_trigger",
])
def test_the_subject_is_cut_before_the_first_reference(ref):
    out = compose("Unblock: deploy", f"Fix the export retry for {ref} in the importer")
    assert out == "Unblock: deploy" + DASH + "Fix the export retry"
    assert broken(out) == []


def test_a_cut_drops_the_word_it_leaves_hanging():
    """A cut that ends on "for" or "and the" reads as broken off; a subject kept
    whole keeps its last word, whatever it is."""
    assert compose("Unblock: deploy", "Fix the export retry for g-115-149") == \
        "Unblock: deploy" + DASH + "Fix the export retry"
    out = compose("Unblock: deploy", "Keep the header row when the exporter reloads a "
                  "file and the importer retries the upload twice in a row")
    assert out == "Unblock: deploy" + DASH + \
        "Keep the header row when the exporter reloads a file"
    assert compose("Unblock: deploy", "Decide which export job to wait for") == \
        "Unblock: deploy" + DASH + "Decide which export job to wait for"


def test_a_cut_ends_at_the_last_clause_break_when_that_keeps_half():
    """"... DEPLOYED ENDPOINT — MEASURED" and "... for the importer - make" read
    as half-said; the clause before the break does not. A break in the first
    half is not used, so a cut never throws most of the subject away."""
    assert compose("Apply: implement",
                   "THE KEY IS CONSUMED BY A DEPLOYED ENDPOINT — MEASURED WITH FAKE "
                   "KEYS ONLY, NOTHING WRITTEN") == \
        "Apply: implement" + DASH + "THE KEY IS CONSUMED BY A DEPLOYED ENDPOINT"
    assert compose("Unblock: deploy", "Live validation for the widget importer - make "
                   "the retry loop visible on every upload") == \
        "Unblock: deploy" + DASH + "Live validation for the widget importer"
    early = compose("Unblock: deploy", "Fix: the widget importer drops the header row "
                    "when the exporter reloads a file twice")
    assert early == "Unblock: deploy" + DASH + "Fix: the widget importer drops the header row"


def test_a_tail_follows_the_subject_and_counts_against_the_limit():
    """A script that keeps many goals open puts the subject first (rule 6)."""
    tail = " — stranded, PR unmerged"
    bare = "Investigate: stranded commit, unmerged PR"
    out = compose("Investigate:", "Fix the importer retry for g-115-149", sep=" ",
                  tail=tail, fallback=bare)
    assert out == "Investigate: Fix the importer retry" + tail
    long_out = compose("Investigate:", " ".join(["word"] * 40), sep=" ", tail=tail,
                       fallback=bare)
    assert len(long_out) <= CFG["max_chars"] and long_out.endswith(tail)
    assert compose("Investigate:", "g-115-149", sep=" ", tail=tail, fallback=bare) == bare


@pytest.mark.parametrize("subject,kept", [
    ("VERDICT: APPROVE — widen the retry window on the importer",
     "APPROVE — widen the retry window on the importer"),
    ("g-115-149: retry the export upload twice", "retry the export upload twice"),
    ("g-115-149 - retry the export upload twice", "retry the export upload twice"),
    ("msg-20260916-174721-alpha-5279 retry the export upload", "retry the export upload"),
    ("Re: Fwd: export job failed again tonight", "export job failed again tonight"),
    ("[EXTERNAL] Subject: widget importer drops rows", "widget importer drops rows"),
    ("✅ export job green again after the retry fix", "export job green again after the retry fix"),
])
def test_leading_tags_are_dropped(subject, kept):
    assert compose("Apply: review", subject) == "Apply: review" + DASH + kept


def test_a_leading_minus_is_never_stripped():
    """"-40%" is a measurement: stripping the minus inverts it (the leading-minus
    regression of the board sweep's headline helper, 2026-09-20)."""
    assert compose("Apply: fix", "-40% latency after the export fix") == \
        "Apply: fix" + DASH + "-40% latency after the export fix"
    assert compose("Apply: fix", "g-115-149: -40% latency after the export fix") == \
        "Apply: fix" + DASH + "-40% latency after the export fix"


def test_reference_parentheticals_go_and_plain_ones_stay():
    assert compose("Apply: fix", "Fix the importer (PR #12) retry loop") == \
        "Apply: fix" + DASH + "Fix the importer retry loop"
    assert compose("Apply: fix", "Fix the importer (the nightly one) retry loop") == \
        "Apply: fix" + DASH + "Fix the importer (the nightly one) retry loop"


# --- when nothing usable is left ---------------------------------------------

@pytest.mark.parametrize("subject", ["", None, "   ", "ok", "g-115-149", "PR #12 g-1-1",
                                     "x" * 300])
def test_too_little_subject_left_returns_the_head(subject):
    assert compose("Unblock: deploy", subject) == "Unblock: deploy"


def test_a_fallback_replaces_the_bare_head():
    assert compose("Unblock:", "g-115-149", sep=" ",
                   fallback="Unblock: clear the export failure") == \
        "Unblock: clear the export failure"
    assert compose("Unblock:", "the export job times out", sep=" ",
                   fallback="Unblock: clear the export failure") == \
        "Unblock: the export job times out"


def test_a_head_with_no_room_left_is_returned_alone():
    head = "Investigate: " + "the long fixed head of a script that files goals " * 2
    head = " ".join(head.split())
    assert len(head) > CFG["max_chars"] - 12
    assert compose(head, "the export job times out") == head


def test_it_never_raises():
    assert compose("Unblock: deploy", 12345678901234) == "Unblock: deploy" + DASH + "12345678901234"
    assert gt.compose_title("Unblock: deploy", "the export job times out",
                            config={"max_chars": "eighty"}) == "Unblock: deploy"
    assert gt.compose_title("Unblock: deploy", "the export job times out",
                            fallback="Unblock: x", config={"max_chars": None}) == "Unblock: x"


# --- the guarantee, over the shapes producers really quoted ------------------

REAL_SHAPES = [
    "Investigate: g-326-201 closed completed but its commit is stranded on an unmerged branch (PR #259)",
    "Apply: correction (from foxtrot insight_trigger msg-20260918-130654-foxtrot-5861)",
    "THE vin_ KEY IS CONSUMED BY A DEPLOYED ENDPOINT — MEASURED WITH FABRICATED KEYS "
    "ONLY, NO SECRET DECRYPTED, NOTHING WRITTEN, NO SPEND.",
    "Unblock: fix failed deploy acme/widget-service@e828dc6 for unknown-goal",
    "Fix bug in core/scripts/export_runner.py where load_rows() drops the header...",
    "Investigate: ALARM: queue-depth-high 2026-12-01T10:15 on widget-service",
    "Follow-up on g-123-45 per PR #812 (commit 3f9a2c1d)",
    "Quiet-window member of g-115-14883: restart the box and compact the disk image",
    "Unblock: merge for g-374-2064",
    "Investigate: re-gate 3 drifted defer(s) g-304-11 g-304-15 g-304-20",
    "code-review — non-alpha delta read of widget-web PR 1406 at 725a4656e8c0 (v2)",
    "ops-ssh.sh returns rc=255 connecting to the operator box",
    "word " * 60,
]
# The producers' shapes (2026-12-11): Layer-D, board sweep, drift and
# reason-less audits, blocker filing, and the closure sweep's subject-first form.
HEADS = [("Unblock: deploy", DASH, ""), ("Apply: implement", DASH, ""),
         ("Investigate: defer date passed", DASH, ""),
         ("Investigate: 2 blocked goals name no blocker", DASH, ""), ("Unblock:", " ", ""),
         ("Investigate:", " ", " — stranded, PR unmerged")]


def test_the_real_shapes_break_the_rules_raw():
    """Positive control: the detector below is not blind. Each shape, filed raw
    the way the producers filed it, breaks at least one title-only rule."""
    for shape in REAL_SHAPES[:12]:
        assert broken(shape) or len(shape) > CFG["max_chars"], shape


@pytest.mark.parametrize("head,sep,tail", HEADS)
def test_nothing_it_returns_breaks_a_title_only_rule(head, sep, tail):
    for shape in REAL_SHAPES:
        out = compose(head, shape, sep=sep, tail=tail)
        assert broken(out) == [], (head, shape, out)
        assert out.startswith(head) and "\n" not in out
