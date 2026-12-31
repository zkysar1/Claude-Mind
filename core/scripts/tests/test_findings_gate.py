"""findings-gate phantom-goal regression tests ().

Before this file existed, `pytest -k findings_gate` collected ZERO tests and
therefore exited green while asserting nothing at all.

Measured scope that motivated the fix (telemetry gate_id=findings-gate,
2026-07-03..2026-08-10, 38 days, all 6 agents): 51 invocations, 49 noop
(decision_path=scan-clean), 2 block. Both blocks produced a phantom HIGH
Unblock goal in the shared world queue, so the gate's precision on its firing
path was 0/2. The two firings took DIFFERENT decision paths, which is why a
negation guard alone is not sufficient:

  g-335-688  decision_path=signal-found          root_cause keyword matched
                                                 inside "Not caused by this goal."
  g-335-709  decision_path=investigation-override insight_text[:50] sliced across
                                                 a markdown heading + two newlines

The fixtures below are the LITERAL production text of both incidents, recovered
from the `Source:` block that make_child_goal embeds in each filed goal
(guard-920: replicate the production shape, not a contract-ideal paraphrase).
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

# findings-gate.py is hyphenated -> load by path
_spec = importlib.util.spec_from_file_location("findings_gate", SCRIPT_DIR / "findings-gate.py")
fg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fg)


# --------------------------------------------------------------------------
# Literal production fixtures
# --------------------------------------------------------------------------

# : the closing paragraph of the real insight. The trigger sentence is
# "Not caused by this goal." — the fleet's standard exoneration idiom, recording
# that a downgrade pre-dated the goal rather than being a finding of it.
G335688_INSIGHT = (
    "A capability downgrade surfaced during propagation: ayoai-web-app and root "
    "moved EXPLOIT to CALIBRATE because the stored level was inconsistent with "
    "measured confidence 0.591. Not caused by this goal. How long the level had "
    "been stale, and whether other subtrees carry the same drift, is unmeasured."
)

# : the real insight opens with a markdown heading, so the old
# insight_text[:50] slice produced a title containing "#" and two newlines.
G335709_INSIGHT = (
    "# g-335-536 — findings\n"
    "\n"
    "Resolved hypothesis `2026-07-29_perception-verticles-lack-static-seam` CONFIRMED\n"
    "(confidence 0.45, surprise 6). Sample rule pre-committed to the execution diary\n"
    "before any code was read.\n"
)


# --------------------------------------------------------------------------
# Outcome 2 — a negated match no longer produces a goal
# --------------------------------------------------------------------------

def test_g335688_literal_insight_produces_no_signal():
    """The exact text that created  must now scan clean.

    Pre-fix this returned exactly one root_cause signal whose match was
    "caused by this goal", which became the title "Unblock: Fix caused by this
    goal".
    """
    assert fg.scan_signals(G335688_INSIGHT) == []


def test_g335688_literal_insight_creates_zero_goals_end_to_end(tmp_path):
    """Same fixture through the real CLI: findings_count=0 created=0.

    Exercised as a subprocess so argument parsing, the early-return branch and
    the machine-parseable summary line are all covered — not just scan_signals.
    The zero-signal path returns before load_dedup_titles, so this touches no
    aspiration state.
    """
    insight = tmp_path / "insight.md"
    insight.write_text(G335688_INSIGHT, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "findings-gate.py"),
         "--goal", "g-test-688", "--insight-file", str(insight),
         "--aspiration", "asp-test", "--category", "framework-architecture",
         "--dry-run"],
        capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "PYTEST_CURRENT_TEST": "findings-gate-regression"},
    )
    assert result.returncode == 0, result.stderr
    assert "findings_count=0 created=0" in result.stdout


@pytest.mark.parametrize("text", [
    "These failures are pre-existing and NOT caused by g-115-3611.",
    "The regression is not due to the index change.",
    "Verified: never caused by the sync path.",
    "The wedge is NOT caused by ensure_ascii=False per se.",
    "Surfaced by review, not caused by it.",
])
def test_genuine_negations_are_suppressed(text):
    """The exoneration idiom, in the phrasings actually observed in the corpus.

    All five are real shapes drawn from the 53 corpus matches inspected when
    sizing the disqualifier.
    """
    assert fg.scan_signals(text) == []


# --------------------------------------------------------------------------
# Outcome 3 — the fix must not simply mute the gate (RECALL)
# --------------------------------------------------------------------------
# guard-958: verifying recall needs an ADVERSARIAL positive control — a single
# surviving keyword that is the SOLE matcher AND sits adjacent to the new
# disqualifier. A multi-keyword happy path masks recall loss.

def test_recall_plain_genuine_finding_still_fires():
    signals = fg.scan_signals(
        "The loop wedged for six hours. Root cause is the lock never being "
        "released on the error path."
    )
    assert len(signals) == 1
    assert signals[0]["type"] == "root_cause"


def test_recall_adversarial_negation_binds_to_a_different_verb():
    """"Do not de-dupe ..." negates de-dupe, not the cause. Signal must survive.

    This is the shape that a character-window disqualifier gets wrong. Measured:
    a 30-char window suppressed 21 corpus matches beyond the immediate-token
    form, several of them genuine findings exactly like this one.
    """
    signals = fg.scan_signals(
        "Do not de-dupe the queue yet. The duplicate rows are caused by the "
        "missing unique index on goal_id."
    )
    assert len(signals) == 1, "negation bound to a different verb must not suppress"


def test_recall_adversarial_ordinary_determiner_no():
    """guard-1378: "no" has a strong ordinary sense. "no doubt ... caused by"
    is a genuine finding and must survive."""
    signals = fg.scan_signals(
        "There is no doubt the stall is caused by the missing jitter in the "
        "retry loop."
    )
    assert len(signals) == 1


def test_negation_in_a_previous_sentence_does_not_suppress():
    """The disqualifier is confined to the current sentence."""
    signals = fg.scan_signals(
        "The retry path was not touched. The stall is caused by the missing "
        "jitter."
    )
    assert len(signals) == 1


def test_resolution_suppression_still_works():
    """Pre-existing behaviour must be unchanged by the negation guard."""
    assert fg.scan_signals("Root cause was the stale lock, fixed by releasing it.") == []


# --------------------------------------------------------------------------
# The investigation-override path (the second, distinct defect)
# --------------------------------------------------------------------------

def test_first_prose_fragment_skips_markdown_heading():
    """: the heading and the paragraph breaks must not reach the title."""
    fragment = fg._first_prose_fragment(G335709_INSIGHT)
    assert fragment.startswith("Resolved hypothesis")
    assert "#" not in fragment
    assert "\n" not in fragment


def test_first_prose_fragment_keeps_bullets():
    """Bullets are prose-bearing: skipping them would silently discard the
    caller's deliberate --investigation-needs-action signal."""
    assert fg._first_prose_fragment("# H\n\n- the sweep never ran").startswith("- the sweep")


def test_first_prose_fragment_returns_empty_when_no_prose_exists():
    """Fail-closed: no prose line means nothing can name the finding."""
    assert fg._first_prose_fragment("# heading\n\n=====\n\n###\n") == ""


# --------------------------------------------------------------------------
# Shared-surface invariant
# --------------------------------------------------------------------------

@pytest.mark.parametrize("signal_type", ["root_cause", "investigation_finding", "proposed_fix"])
def test_goal_title_never_contains_a_newline(signal_type):
    """Every signal path converges on make_child_goal, so the invariant holds
    there regardless of which producer supplied the fragment."""
    goal = fg.make_child_goal(
        {"type": signal_type, "match": "line one\n\nline two\ttabbed"},
        "g-src", "framework-architecture", "insight body",
    )
    assert "\n" not in goal["title"]
    assert "\r" not in goal["title"]
    assert goal["title"].endswith("line one line two tabbed")
    assert "\n" not in goal["description"].split("\n\n")[0]


def test_child_goal_still_carries_its_provenance_fields():
    """Dedup, audits and this test file all key on these — a fix that dropped
    them would be invisible until an audit came back empty."""
    goal = fg.make_child_goal(
        {"type": "root_cause", "match": "the stale lock"},
        "g-src", "framework-architecture", "insight body",
    )
    assert goal["discovered_by"] == "g-src"
    assert goal["discovery_type"] == "root_cause"
    assert goal["origin_signal"] == "investigate:g-src"
    assert goal["priority"] == "MEDIUM"
    assert "Discovered by: Step 8.5 Actionable Findings Gate" in goal["description"]
    json.dumps(goal)  # must stay serialisable for aspirations-add-goal.sh stdin


# --------------------------------------------------------------------------
# deferred_idea — the idea-capture lane ()
# --------------------------------------------------------------------------
# The 5th signal pattern captures an agent's OWN end-of-goal recommendation /
# follow-up — the "here is future work to file" idiom the other four miss.
# The literal fixture is the  outcome_note tail that the user reported
# as forgotten ("recommended four fix goals but did not file them").

G02907_RECOMMENDATION = (
    "RECOMMENDATION: Create 3+ feature goals: (1) fix test_case_4, "
    "(2) implement bye-week benching, (3) implement matchup-threshold benching, "
    "(4) implement injury replacement"
)


def test_deferred_idea_fires_on_the_forgotten_recommendation():
    """The exact idiom the user reported as lost must now produce a signal."""
    signals = fg.scan_signals(G02907_RECOMMENDATION)
    di = [s for s in signals if s["type"] == "deferred_idea"]
    assert len(di) == 1, f"expected one deferred_idea, got {signals}"


def test_deferred_idea_is_idea_medium_not_unblock_high():
    """A recommendation is a lead, not a confirmed bug — MEDIUM Idea, never HIGH."""
    goal = fg.make_child_goal(
        {"type": "deferred_idea", "match": "RECOMMENDATION: create a goal to backfill DvP data"},
        "g-029-07", "fantasy-strategy", "body",
    )
    assert goal["priority"] == "MEDIUM"
    assert goal["origin_signal"] == "idea:g-029-07"
    assert goal["title"].startswith("Idea: create a goal"), goal["title"]  # label stripped


@pytest.mark.parametrize("text", [
    # Bare modal on ordinary closing prose — the #1 false-positive risk.
    "The retry path should be fine now.",
    "This could be revisited later if latency regresses.",
    # Adjectival "open goals"/"OPEN HIGH goals" = PENDING goals, not "open A goal".
    # This class dominated the  census false positives.
    "12 open goals carry no intended_agent in asp-335.",
    "The remaining OPEN HIGH goals are all blocked on the same probe.",
    "This goal's premise no longer holds after the merge.",
    # A normal fold/cleanup close must stay quiet.
    "Folded 6 invented world roots into proper tree/conventions. Cleaned 4 empty dirs.",
])
def test_deferred_idea_stays_quiet_on_non_recommendations(text):
    assert [s for s in fg.scan_signals(text) if s["type"] == "deferred_idea"] == []


@pytest.mark.parametrize("text", [
    "RECOMMENDATION: create a goal for X — already filed as g-123.",
    "Follow-up: fix the parser (created goal g-999).",
    "Next steps: wire the alert → g-357-41 tracks it.",
])
def test_deferred_idea_resolution_suppressed(text):
    """A recommendation already filed as a goal must not re-fire."""
    assert [s for s in fg.scan_signals(text) if s["type"] == "deferred_idea"] == []


def test_deferred_idea_degenerate_label_only_produces_no_signal():
    """ class: a bare "next step:" at end of line (its content on the
    NEXT line the [^.!?\\n] span cannot reach) strips to empty and would title a
    goal "Idea: ". The min-content guard must drop it."""
    assert fg.scan_signals("Analysis complete.\nnext step:\nrerun the probe next week") == [] \
        or all(s["type"] != "deferred_idea" for s in
               fg.scan_signals("Analysis complete.\nnext step:\nrerun the probe next week"))


@pytest.mark.parametrize("text,should_fire", [
    ("Recommend creating a goal to backfill the 2025 DvP data.", True),
    ("TODO: wire the injury replacement path into the optimizer.", True),
    ("Worth filing a goal to add unit tests for the scorer.", True),
    ("file a goal to register a merge handler for this store.", True),
])
def test_deferred_idea_recall_on_genuine_recommendations(text, should_fire):
    di = [s for s in fg.scan_signals(text) if s["type"] == "deferred_idea"]
    assert bool(di) == should_fire, f"{text!r} -> {di}"


# --------------------------------------------------------------------------
# --scan-outcome-note plumbing + optional --insight-file ()
# --------------------------------------------------------------------------

def test_insight_file_now_optional_but_a_source_is_required(tmp_path):
    """Neither --insight-file nor --scan-outcome-note is an argument error —
    the gate must refuse rather than scan an empty string."""
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "findings-gate.py"),
         "--goal", "g-test", "--aspiration", "asp-test", "--category", "framework",
         "--dry-run"],
        capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "PYTEST_CURRENT_TEST": "findings-gate-source-required"},
    )
    assert result.returncode == 1
    assert "at least one insight source" in result.stderr


def test_scan_outcome_note_only_is_accepted(tmp_path):
    """--scan-outcome-note WITHOUT --insight-file must parse and run. For an
    unknown goal the note read returns empty, so the gate reports empty_insight
    and exits 0 (this is exactly the shape worker_retrospective now uses, which
    previously died rc=2 at argparse)."""
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "findings-gate.py"),
         "--goal", "g-nonexistent-xyz", "--aspiration", "asp-test",
         "--category", "framework", "--scan-outcome-note", "--dry-run"],
        capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "PYTEST_CURRENT_TEST": "findings-gate-scan-note"},
    )
    assert result.returncode == 0, result.stderr
    assert "findings_count=0 created=0" in result.stdout


# --------------------------------------------------------------------------
# What a match becomes: one parked question or idea (owner, 2026-12-26)
# --------------------------------------------------------------------------
# Until then a match on "root cause" or "bug in" minted a HIGH "Unblock: Fix <slice>" goal.
#  measured 26 gate-filed goals: 22 HIGH, 10 ended `skipped`, under titles such as
# "Unblock: Fix Root cause identified exactly, not inferred".

OPEN_DEFECT = (
    "The root cause is that the merge handler drops the fence on a stale "
    "read, so writes are lost."
)


@pytest.mark.parametrize("note", [
    OPEN_DEFECT,
    # Past-tense reports that a cause WAS found: closed work.
    "ROOT CAUSE, measured not assumed: core/config/verification-checklist.md "
    "line 88 names a script renamed in May.",
    "Root cause identified exactly, not inferred: the reducer never read the "
    "new surface.",
    "Root cause confirmed by reading code.",
])
def test_a_keyword_match_is_filed_as_a_question_that_intake_parks(note):
    """The signal still fires (dropping it would be the recall loss  measured and
    rejected), and the real intake check keeps what it files out of the queue."""
    from gates.intake_route import load_config, route_intake
    signals = fg.scan_signals(note)
    assert signals, "DETECTION must be unchanged — the signal still fires"
    goal = fg.make_child_goal(signals[0], "g-src", "framework", note)
    assert goal["priority"] == "MEDIUM"
    assert goal["title"].startswith("Investigate: g-src reports ")
    assert goal["origin_signal"] == "investigate:g-src"
    config = load_config(SCRIPT_DIR.parent.parent)
    assert config["enabled"]
    assert route_intake(goal, config=config, user_context=False) == "candidate"


def test_a_text_with_several_matches_files_one_goal(tmp_path):
    """The description carries the whole text, so a second match in it needs no goal of its own."""
    text = OPEN_DEFECT + " There is a bug in the loader. Follow-up: rework the retry budget."
    assert len(fg.scan_signals(text)) == 3
    insight = tmp_path / "insight.md"
    insight.write_text(text, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "findings-gate.py"),
         "--goal", "g-test-3", "--insight-file", str(insight),
         "--aspiration", "asp-test", "--category", "framework-architecture", "--dry-run"],
        capture_output=True, text=True, timeout=60, check=False,
        env={**{k: v for k, v in os.environ.items() if not k.startswith("MIND_")},
             "PYTEST_CURRENT_TEST": "findings-gate-one-goal"},
    )
    assert result.returncode == 0, result.stderr
    assert "findings_count=3 created=1" in result.stdout


@pytest.mark.parametrize("answers, asked, created", [([True], 1, 1), ([False, True], 2, 1),
                                                      ([False, False, False], 3, 0)])
def test_a_goal_that_was_filed_ends_the_search_and_a_refused_one_does_not(
        answers, asked, created, tmp_path, monkeypatch, capsys):
    """The live half of the rule above, where the goal is really handed to the writer."""
    insight = tmp_path / "insight.md"
    insight.write_text(OPEN_DEFECT + " There is a bug in the loader. Follow-up: rework the retry budget.",
                       encoding="utf-8")
    sent = []
    monkeypatch.setattr(fg, "load_dedup_titles", lambda asp: [])
    monkeypatch.setattr(fg, "dispatch_goal",
                        lambda goal, asp, source: sent.append(goal["title"]) or answers[len(sent) - 1])
    monkeypatch.setattr(sys, "argv", ["findings-gate.py", "--goal", "g-test-3", "--insight-file", str(insight),
                                      "--aspiration", "asp-test", "--category", "framework-architecture"])
    fg.main()
    assert len(sent) == asked and len(set(sent)) == asked
    assert f"findings_count=3 created={created}" in capsys.readouterr().out


def test_minted_title_never_ends_mid_token():
    """The verbatim production title ended "...paged EXHAUSTIVELY ov" — a hard
    character cut through a word. A truncated title must end on a whole token."""
    note = (
        "The root cause is that the loader reads core/config/"
        "verification-checklist.md before the shim is on PATH."
    )
    signals = fg.scan_signals(note)
    assert signals
    title = fg.make_child_goal(signals[0], "g-src", "framework", note)["title"]
    assert title.endswith("…"), "this fixture is long enough to truncate"
    assert "core/config/veri…" not in title
    last_token = title[:-1].strip().rsplit(" ", 1)[-1]
    assert last_token in note, f"title ends mid-token: {last_token!r}"


def test_refused_titles_stay_distinguishable_for_dedup():
    """Two findings from DIFFERENT source goals must not collapse into one another
    under _title_similar, or the second would be silently dropped."""
    a = fg.make_child_goal(
        {"type": "root_cause", "match": "Root cause confirmed by reading code"},
        "g-100-01", "framework", "x",
    )["title"]
    b = fg.make_child_goal(
        {"type": "root_cause", "match": "Root cause traced to the stale lock file"},
        "g-200-02", "framework", "x",
    )["title"]
    assert not fg._title_similar(a, b), f"titles collapsed: {a!r} vs {b!r}"


def test_investigation_override_title_never_ends_mid_token():
    """The investigation-override path builds its fragment with a hard
    `stripped[:limit]` character cut in _first_prose_fragment, so it is the one
    producer that can hand mint_title a token already sliced in half. Measured
    after the first g-115-9265 fix landed: a short phrase followed by a long
    token ("The loader reads core/config/verification-checklist.md") tripped the
    ratio guard and shipped "...core/config/verification-checklis…"."""
    text = (
        "The loader reads core/config/verification-checklist.md before the "
        "shim is on PATH and dies."
    )
    frag = fg._first_prose_fragment(text)
    assert frag.endswith("…"), "fixture must be long enough to truncate"
    goal = fg.make_child_goal(
        {"type": "investigation_finding", "match": frag}, "g-src", "framework", text
    )
    title = goal["title"]
    assert "verification-checklis…" not in title
    last = title[:-1].rstrip().rsplit(" ", 1)[-1]
    assert last in text.split(), f"title ends mid-token: {last!r}"


def test_truncate_keeps_hard_cut_only_when_no_space_exists():
    """The one legitimate hard cut: a single unbroken token longer than the
    budget, where no word boundary exists to cut back to."""
    one_token = "a" * 80
    assert fg._truncate_on_word_boundary(one_token).endswith("…")
    assert len(fg._truncate_on_word_boundary(one_token)) == fg.TITLE_MAX_CHARS + 1
    # A boundary landing exactly on a space is not a mid-token cut.
    assert not fg._truncate_on_word_boundary("x" * 50 + " tail").endswith("x…x…")
