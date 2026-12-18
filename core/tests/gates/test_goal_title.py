"""Behavior tests for the goal-title standard check (gates/goal_title.py).

Warn-first: every rule warns until it is listed in refuse_rules. These tests pin
each rule's hits AND its known non-hits (the false alarms measured on real titles
before the check shipped: the prose word "verdict", slash word lists, rates,
versions, verbs the list lacked), the rewrite suggestion, the decision logic, the
config loader, and the one firing logged per call.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "core" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from gates import goal_title as gt  # noqa: E402


def rules(title, **kw):
    return [f["rule"] for f in gt.check(title, **kw)]


# --- clean titles -------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Fix the parser crash on empty input",
    "Idea: cache the selector ranking between iterations",
    "Recurring: sweep stale claims",
    "Residual: finish the export step",
    "Investigate: why the nightly backup skipped two stores",
    "Re-run the smoke test after the deploy",
    "Back-port the retry fix to the staging branch",
    "Re-state the defer reason in today's terms",
    "Auto-propagate the new field to the readers",
    "USER DIRECTIVE: archive the old reports",
    "Decide: keep or retire the weekly digest",
    "Forge skill: census the shared store",
    "Question: which lane owns the nightly sweep",
    "Upgrade the Node.js runtime on the build box",
    "Measure the 1.6/min/unit call rate",
    "Check read/write and location/time/event access",
    "Read the verdict from the audit trail",
    "Rank the #1 goal first",
    "Trust write attribution for runner detection",
])
def test_clean_titles_have_no_findings(title):
    assert gt.check(title) == []


def test_empty_or_non_string_title_is_left_to_validation():
    assert gt.check("") == []
    assert gt.check("   ") == []
    assert gt.check(None) == []  # type: ignore[arg-type]


# --- rule 1: length and cut-off ---------------------------------------------------

def test_too_long_fires_past_max_chars_only():
    assert "too-long" not in rules("Fix " + "x" * 76)          # 80 chars
    assert "too-long" in rules("Fix " + "x" * 77)              # 81 chars
    assert "too-long" in rules("Fix the parser\nand the lexer")


def test_too_long_honours_configured_max():
    assert "too-long" in rules("Fix the parser crash", config={"max_chars": 10})


@pytest.mark.parametrize("title", ["Fix the parser...", "Fix the parser…"])
def test_cut_off_fires_on_trailing_ellipsis(title):
    assert "cut-off" in rules(title)


# --- rule 2: verb first -----------------------------------------------------------

def test_verb_first_fires_on_a_statement():
    found = gt.check("The parser crashes on empty input")
    assert [f["rule"] for f in found] == ["verb-first"]
    assert found[0]["match"] == "The"


def test_verb_first_fires_on_a_non_verb_label():
    found = gt.check("Phase 2: build the export step")
    assert [f["rule"] for f in found] == ["verb-first"]
    assert found[0]["match"] == "Phase 2"


def test_verb_first_fires_on_a_leading_script_name():
    assert rules("iteration-close auto-detect tree edits") == ["verb-first"]


def test_routing_prefixes_allow_their_labels(monkeypatch):
    assert rules("Hotfix: the failing nightly job") == ["verb-first"]
    monkeypatch.setattr(gt, "_routing_prefixes", lambda: ["hotfix:"])
    assert rules("Hotfix: the failing nightly job") == []


# --- rule 3: references -------------------------------------------------------------

@pytest.mark.parametrize("title,match", [
    ("Fix the retry for g-123-45", "g-123-45"),
    ("Close asp-123 once it is done", "asp-123"),
    ("Retire guard-12 now", "guard-12"),
    ("Apply the msg-20260906-193447-zeta-5230 note", "msg-20260906-193447-zeta-5230"),
])
def test_goal_id(title, match):
    found = [f for f in gt.check(title) if f["rule"] == "goal-id"]
    assert found and found[0]["match"] == match


@pytest.mark.parametrize("title", [
    "Review PR 1122 before the merge",
    "Merge the two fixes #267 and #268",
    "Review pull request #12",
])
def test_pr_number(title):
    assert "pr-number" in rules(title)


def test_hex_id_needs_a_digit_and_a_letter():
    assert "hex-id" in rules("Revert commit 95cb3d3d5")
    assert "hex-id" not in rules("Measure 1000000 rows")
    assert "hex-id" not in rules("Deploy the deadbeef service")


def test_date_time_catches_dates_and_glued_times():
    found = [f for f in gt.check("Review the read owed 2026-12-10T23:00Z")
             if f["rule"] == "date-time"]
    assert found and "2026-12-10" in found[0]["detail"] and "23:00" in found[0]["detail"]
    assert "date-time" in rules("Resolve by 2026-08-14")
    assert "date-time" not in rules("Read the 16:9 frames")


@pytest.mark.parametrize("title", [
    "Fix tree-update.sh add-child",
    "Implement solver_v0/perception.py",
    "Clear the ./build/output dir",
    "Fix the SKILL.md table",
])
def test_file_path_hits(title):
    assert "file-path" in rules(title)


@pytest.mark.parametrize("title", [
    "Check read/write and location/time/event access",
    "Measure the 1.6/min/unit call rate",
    "Compare v1.2/v1.3 behaviour",
    "Upgrade Node.js",
])
def test_file_path_non_hits(title):
    assert "file-path" not in rules(title)


# --- rule 4: code names ---------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Rename the loop_state writers",
    "Wire buildPlaceContext to the place",
    "Pass --dry-run to the sweep",
    "Call refresh() before the read",
])
def test_code_name_hits(title):
    assert "code-name" in rules(title)


def test_one_token_never_counts_under_two_rules():
    # insight_trigger is pasted text; the msg id is an id: neither is a code name.
    assert "code-name" not in rules(
        "Apply: amend (from alpha insight_trigger msg-20260907-080643-alpha-5385)")
    # solver_v0 is inside a path, so it is a path, not a code name.
    assert "code-name" not in rules("Implement solver_v0/perception.py")


# --- rule 5: pasted text ----------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Directive: Re: Acme ✅: [Bravo] Notification",
    'Unblock: ALARM: "Widget-Errors" in the east region',
    "Fwd: Report domain: example.com",
    "Apply: review-verdict — VERDICT: APPROVE",
])
def test_pasted_text_hits(title):
    assert "pasted-text" in rules(title)


@pytest.mark.parametrize("title", [
    "Read the verdict from the audit trail",
    "Recurring: candidate grooming sweep (one verdict per candidate)",
    "Investigate the orphaned-verdict class",
    "Investigate: why the churn alarm fires twice",
])
def test_pasted_text_non_hits(title):
    assert "pasted-text" not in rules(title)


# --- rule 6: look-alike ------------------------------------------------------------------

def test_look_alike_compares_the_first_40_chars_case_and_space_blind():
    sib = ["Investigate: a clock time typed short in the X store"]
    new = "investigate:  a clock time typed short in the Y store"
    assert "look-alike" in rules(new, sibling_titles=sib)
    assert "look-alike" not in rules("Investigate: a different first forty characters",
                                     sibling_titles=sib)


def test_look_alike_length_follows_config():
    sib = ["Fix the parser crash on empty input"]
    assert "look-alike" in rules("Fix the parser for unicode", sibling_titles=sib,
                                 config={"lookalike_chars": 14})


def test_open_sibling_titles_skips_closed_and_excluded_goals():
    items = [
        {"goals": [
            {"id": "g-1", "title": "Open one", "status": "pending"},
            {"id": "g-2", "title": "Done one", "status": "completed"},
            {"id": "g-3", "title": "Myself", "status": "in-progress"},
            {"id": "g-4", "title": "No status"},
            {"id": "g-5", "title": "   "},
            "not a goal",
        ]},
        "not an aspiration",
        {"goals": None},
    ]
    assert gt.open_sibling_titles(items, exclude_id="g-3") == ["Open one", "No status"]


# --- suggestion -----------------------------------------------------------------------

def test_suggest_drops_reference_parentheticals():
    assert gt.suggest("Investigate: why the commit is stranded on a branch (PR #175)") \
        == "Investigate: why the commit is stranded on a branch"


def test_suggest_keeps_plain_parentheticals():
    assert gt.suggest("Fix the parser (the lexer stays)...") == "Fix the parser (the lexer stays)"


def test_suggest_drops_a_non_verb_label_before_a_verb():
    assert gt.suggest("Phase 2: build the export step") == "Build the export step"


def test_suggest_keeps_an_allowed_label():
    assert gt.suggest("Residual: finish the export step (from g-123-45)") \
        == "Residual: finish the export step"


def test_suggest_never_cuts_words():
    long_title = "Fix " + " ".join(["word"] * 40)
    assert gt.suggest(long_title) is None
    assert gt.suggest("Fix the parser crash on empty input") is None


# --- evaluate -------------------------------------------------------------------------

def test_evaluate_clean_title_is_noop():
    out = gt.evaluate("Fix the parser crash on empty input")
    assert out["decision"] == "noop" and out["refuse"] is False
    assert out["message"] is None


def test_evaluate_is_warn_only_by_default():
    out = gt.evaluate("Phase 2: build g-123-45 export (PR 12)")
    assert out["decision"] == "pass" and out["refuse"] is False
    assert {"verb-first", "goal-id", "pr-number"} <= {f["rule"] for f in out["findings"]}
    assert out["message"].startswith("[goal-title] warning:")
    assert "Warning only" in out["message"]
    assert "Suggested start: 'Build g-123-45 export'" in out["message"]


def test_evaluate_refuses_only_listed_rules():
    cfg = {"refuse_rules": ("goal-id",)}
    out = gt.evaluate("Fix the retry for g-123-45", config=cfg)
    assert out["decision"] == "block" and out["refuse"] is True
    assert out["refusing_rules"] == ["goal-id"]
    assert "REFUSED" in out["message"] and "--override-title" in out["message"]
    assert "goal-id [refuses]" in out["message"]
    # A rule that is not listed still only warns.
    out = gt.evaluate("The parser crashes", config=cfg)
    assert out["decision"] == "pass" and out["refuse"] is False


def test_evaluate_override_lets_a_refused_title_through():
    out = gt.evaluate("Fix the retry for g-123-45", config={"refuse_rules": ("goal-id",)},
                      override="the id is the subject")
    assert out["decision"] == "override" and out["refuse"] is False


def test_evaluate_disabled_is_off():
    out = gt.evaluate("The parser crashes", config={"enabled": False})
    assert out["decision"] == "off" and out["findings"] == []


def test_evaluate_never_raises(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(gt, "check", boom)
    out = gt.evaluate("Fix the parser")
    assert out["decision"] == "fail_open" and out["refuse"] is False
    assert "synthetic" in out["error"]
    assert "write proceeds unchecked" in capsys.readouterr().err


def _firings(meta_dir):
    import _gate_log
    rows = []
    for p in _gate_log.firings_paths(meta_dir):
        rows += [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
    return rows


def test_evaluate_logs_one_firing_per_call(monkeypatch, tmp_path):
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    gt.evaluate("Fix the parser crash on empty input", meta_dir=tmp_path, site="add-goal")
    gt.evaluate("Phase 2: build g-123-45 export", meta_dir=tmp_path, site="update-goal",
                source="world", origin_signal="idea:test", goal_id="g-9-9")
    rows = [r for r in _firings(tmp_path) if r.get("gate_id") == gt.GATE_ID]
    assert [r["decision"] for r in rows] == ["noop", "pass"]
    clean, warned = rows
    assert "trigger_matched" not in clean and clean["extra"]["rules"] == []
    assert warned["trigger_matched"] == "verb-first,goal-id"
    assert warned["caller"] == "aspirations_write:update-goal"
    assert warned["extra"]["title"] == "Phase 2: build g-123-45 export"
    assert warned["extra"]["goal_id"] == "g-9-9"
    assert warned["extra"]["origin_signal"] == "idea:test"


# --- config -------------------------------------------------------------------------

def _write_cfg(root, text):
    p = root / "core" / "config"
    p.mkdir(parents=True, exist_ok=True)
    (p / "goal-titles.yaml").write_text(text, encoding="utf-8")


def test_load_config_missing_file_is_defaults(tmp_path):
    assert gt.load_config(tmp_path) == gt.DEFAULTS


def test_load_config_reads_values_and_ignores_unknown_rules(tmp_path, capsys):
    _write_cfg(tmp_path, "enabled: true\nmax_chars: 70\nlookalike_chars: 30\n"
                         "refuse_rules: [goal-id, no-such-rule]\n")
    cfg = gt.load_config(tmp_path)
    assert cfg["max_chars"] == 70 and cfg["lookalike_chars"] == 30
    assert cfg["refuse_rules"] == ("goal-id",)
    assert "no-such-rule" in capsys.readouterr().err


def test_load_config_bad_types_keep_defaults(tmp_path):
    _write_cfg(tmp_path, "enabled: maybe\nmax_chars: -3\nlookalike_chars: true\n"
                         "refuse_rules: goal-id\n")
    assert gt.load_config(tmp_path) == gt.DEFAULTS


@pytest.mark.parametrize("text", ["- just\n- a list\n", "max_chars: [unclosed\n"])
def test_load_config_unusable_file_is_defaults_and_says_so(tmp_path, capsys, text):
    _write_cfg(tmp_path, text)
    assert gt.load_config(tmp_path) == gt.DEFAULTS
    assert "[goal-title] WARN" in capsys.readouterr().err


def test_shipped_config_is_warn_only():
    cfg = gt.load_config(REPO_ROOT)
    assert cfg["enabled"] is True
    assert cfg["refuse_rules"] == ()
    assert cfg["max_chars"] == 80 and cfg["lookalike_chars"] == 40


def test_gate_is_registered_in_the_registry():
    """The retirement evaluator and gate-stats key firings on the registry id."""
    import yaml
    reg = yaml.safe_load((REPO_ROOT / "core" / "config" / "gates.yaml").read_text(
        encoding="utf-8"))
    entry = next((g for g in reg["gates"] if g["id"] == gt.GATE_ID), None)
    assert entry is not None, "goal-title is not in the gate registry"
    assert entry["override_flag"] == "--override-title"
    assert entry["instrumented"] is True
    assert entry["script"] == "core/scripts/gates/goal_title.py"
    assert "RETIREMENT CRITERION" in entry["tuning_notes"], \
        "guard-769: a new defense records its retirement criterion at birth"


def test_a_token_inside_a_longer_one_is_named_once():
    found = {f["rule"]: f for f in gt.check("Move a/b_c.py next to b_c.py")}
    assert list(found) == ["file-path"]          # b_c is not a code name too
    assert found["file-path"]["detail"] == "carries a/b_c.py"
    code = {f["rule"]: f for f in gt.check("Make load_rows() keep the header")}
    assert code["code-name"]["detail"] == "carries load_rows()"
