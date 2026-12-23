#!/usr/bin/env python3
"""Behavioral tests for guardrail-protocol-conflict-check ().

Per guard-1451 these are BEHAVIORAL, not structural: each test CALLS the
predicate or the scanner with a refuse-case and an allow-case rather than
grepping the source for wiring. Every assertion below was mutation-proved
during authoring -- see test docstrings naming the mutation that reddens it.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "guardrail-protocol-conflict-check.py"


def _load():
    spec = importlib.util.spec_from_file_location("gpcc", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gpcc = _load()


# --------------------------------------------------------------------------
# constrained_signatures: the core predicate
# --------------------------------------------------------------------------

def test_refuse_case_prohibition_governs_command():
    """The motivating case (guard-272 shape) MUST be extracted.

    This is the positive control. It caught a real bug during authoring:
    PROHIBITION_RE lacked re.I, so sentence-initial "Never" never matched
    and the predicate silently extracted nothing.
    Mutation: drop re.I from PROHIBITION_RE -> this goes RED.
    """
    rule = ("Never run 'stranded-claim-sweep.py --apply' before confirming "
            "no second live instance is running.")
    assert ("stranded-claim-sweep.py", ("--apply",)) in gpcc.constrained_signatures(rule)


def test_allow_case_prescriptive_guardrail_is_not_a_constraint():
    """A guardrail TEACHING correct usage must NOT register as prohibiting it.

    This is the inversion that made the naive design unusable: guardrails
    overwhelmingly prescribe the right invocation (rb-6305).
    Mutation: drop the marker.start() ordering check -> RED.
    """
    rule = ("Pass board-post.sh's message via STDIN "
            "(echo \"msg\" | board-post.sh --channel <ch> --type <kind>).")
    assert gpcc.constrained_signatures(rule) == set()


def test_allow_case_command_before_prohibition_is_not_governed():
    """The command must come AFTER the prohibition marker to be governed.

    The rule must keep both clauses in ONE sentence. An earlier version used
    "Use retrieve.sh --category for lookups; never guess a category." -- the
    semicolon splits it into two sentences, so the ordering guard was never
    reached and the test passed for the wrong reason. Mutation-proving caught
    that: neutering the guard left the test GREEN. Verified: with this rule,
    replacing the guard with `if False` turns this RED.
    """
    rule = "Always call retrieve.sh --category first and never skip the consult."
    assert gpcc.constrained_signatures(rule) == set()


def test_allow_case_no_flag_is_prose_not_a_signature():
    """A script name followed by prose must not become a command signature.

    Without this, '_env.sh must add the ...' registers as a constrained
    invocation with args ('must','add','the').
    Mutation: remove the any(a.startswith('--')) check -> RED.
    """
    rule = "Do not assume _env.sh must add the credential automatically."
    assert gpcc.constrained_signatures(rule) == set()


def test_prohibition_is_sentence_scoped():
    """A prohibition in a DIFFERENT sentence must not govern the command.

    Mutation: replace SENTENCE_SPLIT_RE splitting with a whole-rule scan -> RED.
    """
    rule = ("Never delete a pipeline record. "
            "Use pipeline-move.sh --to archived for retirement.")
    assert gpcc.constrained_signatures(rule) == set()


def test_placeholder_tokens_are_normalised_away():
    """<key> carries no matching power and must not enter the signature."""
    rule = "Never use tree-update.sh --set <key> last_update_trigger for that."
    sigs = gpcc.constrained_signatures(rule)
    assert ("tree-update.sh", ("--set", "last_update_trigger")) in sigs


# --------------------------------------------------------------------------
# scan: end-to-end behavior against a synthetic corpus
# --------------------------------------------------------------------------

def _corpus(tmp_path, guardrails, skill_lines, skill_name="demo"):
    world = tmp_path / "world"
    world.mkdir(parents=True, exist_ok=True)
    with open(world / "guardrails.jsonl", "w", encoding="utf-8") as fh:
        for g in guardrails:
            fh.write(json.dumps(g) + "\n")
    sk = tmp_path / ".claude" / "skills" / skill_name
    sk.mkdir(parents=True, exist_ok=True)
    (sk / "SKILL.md").write_text("\n".join(skill_lines), encoding="utf-8")
    return world, tmp_path


def test_scan_reports_a_real_conflict(tmp_path):
    """Refuse-case end-to-end: prohibited invocation present in SKILL.md.

    Mutation: make line_matches return False unconditionally -> RED.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-x", "status": "active",
          "rule": "Never run 'sweep.py --apply' before checking for a second instance."}],
        ["Phase 1", "Bash: `py -3 core/scripts/sweep.py --apply`"],
    )
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert len(hits) == 1
    assert hits[0]["line"] == 2
    assert hits[0]["guardrails"] == ["guard-x"]
    assert hits[0]["likely_compliance"] is False


def test_scan_reads_the_core_config_protocol_a_skill_loads(tmp_path):
    """A step body moved out of SKILL.md into core/config still runs every time.

    The 2026-12-18 LLM-reduction moves put step bodies in digests and phase
    files a SKILL.md names; a SKILL.md-only scan lost 26 hits (g-353-13773).
    Markdown beside the SKILL.md is the skill's own bundle and is read too.
    Reference text (conventions/, rationale/) and a prose glob are not loads.
    Mutations, each RED: scan only the SKILL.md; skip the skill's own directory;
    drop the conventions/rationale skip; drop the placeholder-to-glob step; drop
    the literal-`*` skip.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-x", "status": "active",
          "rule": "Never run 'sweep.py --apply' before checking for a second instance."}],
        ["Phase 1: read `core/config/demo-digest.md` and run it.",
         "Phase 2: the handler is core/config/handlers/sq-<id>.md.",
         "Background: core/config/conventions/demo.md and core/config/rationale/demo.md.",
         "Leak check: flag any file matching core/config/*.md."],
    )
    for rel in ("core/config/demo-digest.md", "core/config/handlers/sq-7.md",
                "core/config/conventions/demo.md", "core/config/rationale/demo.md",
                "core/config/other.md", ".claude/skills/demo/demo-steps.md"):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("Bash: `py -3 core/scripts/sweep.py --apply`\n", encoding="utf-8")
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert sorted((h["file"], h["skill"], h["line"]) for h in hits) == [
        (".claude/skills/demo/demo-steps.md", "demo", 1),
        ("core/config/demo-digest.md", "demo", 1),
        ("core/config/handlers/sq-7.md", "demo", 1),
    ]


def test_a_loaded_file_two_skills_name_is_scanned_once(tmp_path):
    """Two skills naming one digest yield one row, under the first skill.

    Mutation: drop the seen-set check -> the row appears twice -> RED.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-x", "status": "active",
          "rule": "Never run 'sweep.py --apply' before checking for a second instance."}],
        ["Read core/config/shared-steps.md first."],
        skill_name="beta",
    )
    alpha = root / ".claude" / "skills" / "alpha"
    alpha.mkdir(parents=True)
    (alpha / "SKILL.md").write_text("Then core/config/shared-steps.md.\n", encoding="utf-8")
    cfg = root / "core" / "config"
    cfg.mkdir(parents=True)
    (cfg / "shared-steps.md").write_text(
        "Bash: `py -3 core/scripts/sweep.py --apply`\n", encoding="utf-8")
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert [(h["file"], h["skill"]) for h in hits] == [("core/config/shared-steps.md", "alpha")]


def test_scan_allow_case_different_flag_is_not_a_conflict(tmp_path):
    """guard-531 shape: the FIELD argument discriminates, not the flag.

    Prohibiting `--set <key> last_updated` must not flag `--set <key>
    growth_state`. Mutation: drop the trailing-argument tokens from the
    signature (match on flag alone) -> RED.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-y", "status": "active",
          "rule": "Never use tree-update.sh --set <key> last_updated after an Edit."}],
        ["bash core/scripts/tree-update.sh --set <node> growth_state ready_to_split"],
    )
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert hits == []


def test_compliance_is_ranked_not_dropped(tmp_path):
    """Compliance narration must still be REPORTED, just ranked last.

    A filter that silently drops rows can hide a genuine violation that
    happens to cite its own guardrail. Mutation: change scan() to skip
    compliance rows instead of sorting them last -> RED.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-z", "status": "active",
          "rule": "Never run 'sweep.py --apply' before checking."}],
        [
            "Bash: `py -3 core/scripts/sweep.py --apply`",          # real
            "# no explicit `sweep.py --apply` call needed here.",   # compliance
        ],
    )
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert len(hits) == 2, "compliance row must be reported, not dropped"
    assert hits[0]["likely_compliance"] is False, "real conflict must sort first"
    assert hits[1]["likely_compliance"] is True


def test_compliance_window_spans_wrapped_comment_lines(tmp_path):
    """The negation routinely wraps onto the previous comment line.

    Measured on the live corpus: a line-scoped window mislabelled 2 of 6
    actionable rows. Mutation: shrink the window back to the matched line
    only, or drop the comment-leader strip -> RED.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-w", "status": "active",
          "rule": "Never use tree-update.sh --set <key> last_updated after an Edit."}],
        [
            "   # The hook bumps it on every Edit of a node .md file — no",
            "   # explicit `tree-update.sh --set <k> last_updated` call needed.",
        ],
    )
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert len(hits) == 1
    assert hits[0]["likely_compliance"] is True


def test_retired_guardrail_is_ignored(tmp_path):
    """Only ACTIVE guardrails constrain. Mutation: drop the status check -> RED."""
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-r", "status": "retired",
          "rule": "Never run 'sweep.py --apply' before checking."}],
        ["Bash: `py -3 core/scripts/sweep.py --apply`"],
    )
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert hits == []


def test_reconciled_annotation_suppresses_actionable(tmp_path):
    """An explicit `reconciled:` annotation marks a known-accepted pairing."""
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-q", "status": "active",
          "rule": ("Never run 'sweep.py --apply' before checking. "
                   "reconciled: the entry battery confirms single-instance first.")}],
        ["Bash: `py -3 core/scripts/sweep.py --apply`"],
    )
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert len(hits) == 1
    assert hits[0]["reconciled"], "reconciled reason must be carried on the row"


# --------------------------------------------------------------------------
# CLI contract
# --------------------------------------------------------------------------

def test_cli_exit_on_hits_is_opt_in(tmp_path):
    """Default exit is 0 (advisory); --exit-on-hits flips it to 1 on actionable."""
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-c", "status": "active",
          "rule": "Never run 'sweep.py --apply' before checking."}],
        ["Bash: `py -3 core/scripts/sweep.py --apply`"],
    )
    base = [sys.executable, str(SCRIPT), "--world", str(world), "--root", str(root)]
    assert subprocess.run(base + ["--output", "json"],
                          capture_output=True).returncode == 0
    r = subprocess.run(base + ["--output", "json", "--exit-on-hits"],
                       capture_output=True, text=True)
    assert r.returncode == 1
    assert json.loads(r.stdout)["actionable"] == 1


def test_known_guardrails_are_reported_but_not_novel(tmp_path):
    """--known baselines a triaged conflict WITHOUT hiding it.

    This is what makes --exit-on-hits mean "a NEW guardrail contradicts a
    protocol line" rather than "the backlog is nonzero" (red forever, which
    trains readers to ignore it). The row must still appear in `rows` --
    baselining that DELETED the row would reproduce the silent-suppression
    failure this whole check exists to detect.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-k", "status": "active",
          "rule": "Never run 'sweep.py --apply' before checking."}],
        ["Bash: `py -3 core/scripts/sweep.py --apply`"],
    )
    base = [sys.executable, str(SCRIPT), "--world", str(world),
            "--root", str(root), "--output", "json", "--exit-on-hits"]

    r = subprocess.run(base, capture_output=True, text=True)
    assert r.returncode == 1, "un-baselined conflict must be novel -> exit 1"
    assert json.loads(r.stdout)["novel"] == 1

    r = subprocess.run(base + ["--known", "guard-k"], capture_output=True, text=True)
    assert r.returncode == 0, "baselined conflict must not be novel"
    d = json.loads(r.stdout)
    assert d["novel"] == 0
    assert d["actionable"] == 1, "still actionable -- baselining is not resolution"
    assert len(d["rows"]) == 1, "baselined row must STILL be reported, not dropped"


def test_partially_known_conflict_is_still_novel(tmp_path):
    """A row owned by a known AND an unknown guardrail is still novel.

    Subset semantics, not intersection: baselining guard-a must not silently
    absorb a new guard-b that landed on the same line.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-a", "status": "active",
          "rule": "Never run 'sweep.py --apply' before checking."},
         {"id": "guard-b", "status": "active",
          "rule": "Do not run 'sweep.py --apply' during a live fleet window."}],
        ["Bash: `py -3 core/scripts/sweep.py --apply`"],
    )
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--world", str(world), "--root", str(root),
         "--output", "json", "--exit-on-hits", "--known", "guard-a"],
        capture_output=True, text=True)
    assert r.returncode == 1, "guard-b is not baselined -> row is still novel"
    assert json.loads(r.stdout)["novel"] == 1


def test_cli_json_shape(tmp_path):
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-j", "status": "active",
          "rule": "Never run 'sweep.py --apply' before checking."}],
        ["Bash: `py -3 core/scripts/sweep.py --apply`"],
    )
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--world", str(world),
         "--root", str(root), "--output", "json"],
        capture_output=True, text=True, check=True)
    d = json.loads(r.stdout)
    for k in ("active_guardrails", "constrained_signatures", "hits", "actionable", "rows"):
        assert k in d, f"missing key {k}"
    assert d["rows"][0]["script"] == "sweep.py"


def test_missing_guardrails_file_is_not_a_crash(tmp_path):
    """Fail-open: an absent store yields an empty index, not a traceback."""
    assert gpcc.load_guardrails(tmp_path / "nope") == []


# --------------------------------------------------------------------------
# prescribed_signatures: the REMEDY-INDEXED-AS-PROHIBITED discriminator
# (). A guardrail whose remedy is itself a command puts the
# prohibition and its sanctioned alternative in ONE sentence, so
# constrained_signatures indexes the REMEDY. COMPLIANCE_RE cannot rescue
# those rows: it keys on NARRATION, and a line that simply DOES the
# prescribed thing narrates nothing.
# --------------------------------------------------------------------------

def test_prescribed_refuse_case_colon_use_is_the_remedy(tmp_path):
    """The guard-6732 shape: the command after "do not X: use Y" is the REMEDY.

    Measured on the live corpus 2026-09-20: this one signature supplied 28 of
    137 actionable rows (20%), every one of them a call site OBEYING the rule.
    Mutation: drop `:\\s*use\\b` from PRESCRIPTION_RE -> RED.
    """
    rule = ("If it prints 0, do not line-grep: use tree-find-node.sh --text "
            "for tree lookups.")
    sig = ("tree-find-node.sh", ("--text",))
    assert sig in gpcc.constrained_signatures(rule), "precondition: still indexed"
    assert sig in gpcc.prescribed_signatures(rule)


def test_prescribed_allow_case_bare_use_after_never_is_a_prohibition():
    """"NEVER use foo.sh --bar" must NOT read as a prescription.

    A bare `use` sits between the prohibition marker and the invocation in the
    commonest prohibition idiom in the store, so admitting it would silently
    reclassify genuine prohibitions as remedies -- the exact false-negative
    this discriminator must not create. Every PRESCRIPTION_RE member is a
    CONTRASTIVE connective for that reason.
    Mutation: add a bare `\\buse\\b` alternative to PRESCRIPTION_RE -> RED.
    """
    rule = "NEVER use stranded-claim-sweep.py --apply."
    sig = ("stranded-claim-sweep.py", ("--apply",))
    assert sig in gpcc.constrained_signatures(rule), "precondition: still indexed"
    assert gpcc.prescribed_signatures(rule) == set()


def test_prescribed_allow_case_needs_a_governing_prohibition():
    """A prescription with no prohibition before it was never indexed.

    prescribed_signatures is deliberately a SUBSET of constrained_signatures:
    rescuing a signature nothing indexed would be a no-op that invites a
    future reader to widen it. Mutation: drop the `if not marker: continue`
    guard -> RED.
    """
    rule = "Instead of guessing, prefer retrieve.sh --category for lookups."
    assert gpcc.prescribed_signatures(rule) == set()


def test_scan_prescribed_row_is_compliance_and_still_reported(tmp_path):
    """A call site that OBEYS a remedy rule narrates nothing -- and must not
    be reported as violating the rule it is following.

    The row stays in `hits` (ranked last) so a genuine violation citing its
    own guardrail is never silently dropped -- the invariant the whole check
    exists to protect. Mutation: drop `or all_owners_prescribe` from scan()
    -> RED on likely_compliance.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-p", "status": "active",
          "rule": "Do not line-grep the tree: use finder.sh --text."}],
        ["Bash: `bash core/scripts/finder.sh --text widget`"],
    )
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert len(hits) == 1, "prescribed row must be REPORTED, not dropped"
    assert hits[0]["likely_compliance"] is True
    assert hits[0]["compliance_reason"] == "prescribed"
    assert hits[0]["prescribed_by"] == ["guard-p"]


def test_scan_one_prohibiting_owner_keeps_the_row_actionable(tmp_path):
    """Prescribed by one owner, forbidden by another -> still a conflict.

    Two rules disagreeing about the same signature is precisely the condition
    this detector exists to surface, so the rescue requires ALL owners to
    prescribe it. Mutation: relax the check to `any` / non-empty
    prescribed_by -> RED.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-p", "status": "active",
          "rule": "Do not line-grep the tree: use finder.sh --text."},
         {"id": "guard-q", "status": "active",
          "rule": "Never run finder.sh --text."}],
        ["Bash: `bash core/scripts/finder.sh --text widget`"],
    )
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert len(hits) == 1
    assert sorted(hits[0]["guardrails"]) == ["guard-p", "guard-q"]
    assert hits[0]["prescribed_by"] == ["guard-p"]
    assert hits[0]["likely_compliance"] is False, "disagreement is a real conflict"


def test_scan_narration_still_classifies_without_a_prescription(tmp_path):
    """The narration heuristic is PRESERVED, not replaced.

    The two reasons are independent: a prohibition with no remedy clause must
    still be rescued by narration alone. Mutation: replace the
    COMPLIANCE_RE disjunct with `all_owners_prescribe` alone -> RED.
    """
    world, root = _corpus(
        tmp_path,
        [{"id": "guard-n", "status": "active",
          "rule": "Never run 'sweep.py --apply' before checking."}],
        ["# no explicit `sweep.py --apply` call needed here."],
    )
    hits = gpcc.scan(root, gpcc.build_index(gpcc.load_guardrails(world)))
    assert len(hits) == 1
    assert hits[0]["likely_compliance"] is True
    assert hits[0]["compliance_reason"] == "narrated"
    assert hits[0]["prescribed_by"] == []

# --------------------------------------------------------------------------
# cadence: _cadence_eval classifies, _cadence_gate acts, --cadence-status reports
# --------------------------------------------------------------------------

@pytest.mark.parametrize("current,last,want", [
    (5, None, ("not_due", 5)),                                    # unset slot, under one cadence
    (500, None, ("due", 50)),                                     # unset slot: diff capped at one cadence
    (40, {"goals_count_at_last_fire": 0}, ("not_due", 40)),       # a zero basis caps too
    (900, {"goals_count_at_last_fire": 0}, ("due", 50)),
    (149, {"goals_count_at_last_fire": 100}, ("not_due", 49)),
    (150, {"goals_count_at_last_fire": 100}, ("due", 50)),
    (0, {"goals_count_at_last_fire": 100}, ("failed_measurement", -100)),
    (80, {"goals_count_at_last_fire": 100}, ("rebaseline", -20)),
])
def test_cadence_eval_classifies_every_branch(current, last, want):
    assert gpcc._cadence_eval(current, last, 50) == want


CFG = {"goal_cadence": 50, "wm_slot": "test_slot", "slate_cap": 10}


def _cadence_inputs(monkeypatch, current, last):
    writes = []
    monkeypatch.setattr(gpcc, "_load_cadence_config", lambda: dict(CFG))
    monkeypatch.setattr(gpcc, "_count_completed_goals", lambda: current)
    monkeypatch.setattr(gpcc, "_wm_read", lambda slot: last)
    monkeypatch.setattr(gpcc, "_wm_set", lambda slot, value: writes.append((slot, value)))
    return writes


def test_cadence_gate_heals_a_stale_watermark_and_keeps_the_seen_set(monkeypatch):
    last = {"goals_count_at_last_fire": 100, "timestamp": "2026-09-16T00:00:00",
            "seen_guardrails": ["guard-1"]}
    writes = _cadence_inputs(monkeypatch, 80, last)
    assert gpcc._cadence_gate()[:2] == (False, 80)
    assert writes == [("test_slot", {"timestamp": "2026-09-16T00:00:00",
                                     "goals_count_at_last_fire": 80, "rebaselined_from": 100,
                                     "seen_guardrails": ["guard-1"]})]


def test_cadence_gate_does_not_restamp_on_a_failed_count(monkeypatch):
    writes = _cadence_inputs(monkeypatch, 0, {"goals_count_at_last_fire": 100})
    assert gpcc._cadence_gate()[0] is False
    assert writes == []


@pytest.mark.parametrize("current,last,want", [
    (150, {"goals_count_at_last_fire": 100}, True),
    (149, {"goals_count_at_last_fire": 100}, False),
    (50, None, True),
    (49, None, False),
])
def test_cadence_gate_fires_exactly_at_the_cadence(monkeypatch, current, last, want):
    writes = _cadence_inputs(monkeypatch, current, last)
    assert gpcc._cadence_gate()[0] is want
    assert writes == []


def _status(monkeypatch, capsys, current, last):
    writes = _cadence_inputs(monkeypatch, current, last)

    def no_scan(*a, **k):
        raise AssertionError("--cadence-status must not scan or post")

    monkeypatch.setattr(gpcc, "load_guardrails", no_scan)
    monkeypatch.setattr(gpcc, "_post_board", no_scan)
    # --cadence and --post-board ride along to prove --cadence-status takes precedence.
    rc = gpcc.main(["--cadence-status", "--cadence", "--post-board"])
    out = capsys.readouterr().out.strip().splitlines()
    assert rc == 0 and len(out) == 1, out
    return json.loads(out[0]), writes


def test_cadence_status_reports_a_stale_watermark_without_healing_it(monkeypatch, capsys):
    """The one state _cadence_gate WRITES on; --cadence-status must leave the slot alone.

    Mutation: route --cadence-status through _cadence_gate -> writes != [] -> RED.
    """
    got, writes = _status(monkeypatch, capsys, 80,
                          {"goals_count_at_last_fire": 100, "seen_guardrails": ["guard-1"]})
    assert got == {"state": "rebaseline", "due": False, "current": 80, "last_count": 100,
                   "slot_set": True, "diff": -20, "goal_cadence": 50, "wm_slot": "test_slot"}
    assert writes == []


@pytest.mark.parametrize("current,last,state,due", [
    (150, {"goals_count_at_last_fire": 100}, "due", True),
    (149, {"goals_count_at_last_fire": 100}, "not_due", False),
    (0, {"goals_count_at_last_fire": 100}, "failed_measurement", False),
    (10, None, "not_due", False),
])
def test_cadence_status_reports_each_state_and_writes_nothing(monkeypatch, capsys, current, last, state, due):
    got, writes = _status(monkeypatch, capsys, current, last)
    assert (got["state"], got["due"], got["slot_set"]) == (state, due, last is not None)
    assert got["last_count"] == (last["goals_count_at_last_fire"] if last else None)
    assert writes == []


def _cadence_fire(monkeypatch, n_hits, posted, argv=("--cadence", "--post-board")):
    """One due fire over n_hits novel rows, one guardrail id per row."""
    writes = _cadence_inputs(monkeypatch, 150, {"goals_count_at_last_fire": 100})
    hits = [{"file": "SKILL.md", "line": i, "script": "tool.sh", "args": ["--x"], "text": "t",
             "guardrails": [f"guard-{i:02d}"], "likely_compliance": False, "reconciled": []}
            for i in range(1, n_hits + 1)]
    monkeypatch.setattr(gpcc, "load_guardrails", lambda world: [])
    monkeypatch.setattr(gpcc, "build_index", lambda guardrails: {})
    monkeypatch.setattr(gpcc, "scan", lambda root, index: hits)
    posts = []
    monkeypatch.setattr(gpcc, "_post_board", lambda message: posts.append(message) or posted)
    assert gpcc.main(list(argv)) == 0
    return writes[-1][1]["seen_guardrails"], posts


def test_rows_past_the_slate_cap_stay_unseen(monkeypatch):
    """Only the posted slate is marked seen, so rows 11 and 12 post next fire ()."""
    seen, posts = _cadence_fire(monkeypatch, 12, True)
    assert "Showing 10 of 12" in posts[0]
    assert seen == [f"guard-{i:02d}" for i in range(1, 11)]


def test_a_failed_post_marks_nothing_seen(monkeypatch):
    """A post that returns False leaves every row to fire again ()."""
    seen, posts = _cadence_fire(monkeypatch, 3, False)
    assert len(posts) == 1 and seen == []


def test_a_fire_without_posting_still_records_every_row(monkeypatch):
    """That fire's own output listed every row; the cap bounds only the post."""
    seen, posts = _cadence_fire(monkeypatch, 12, True, argv=("--cadence",))
    assert posts == [] and len(seen) == 12
