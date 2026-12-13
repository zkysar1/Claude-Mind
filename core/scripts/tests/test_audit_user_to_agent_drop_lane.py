"""Tests for audit-user-to-agent.py lane P: seeing, and re-deriving, 'user' goals.

Two defects are pinned here.

DEFECT 1 -- the auditor could not see its own population. `_find_user_only_goals`
required `participants == ["user"]` EXACTLY. Measured on the live world queue
2026-07-29: exactly ONE goal in the fleet matched (g-314-01), and that goal is a
deliberate park the audit then excluded -- so the live candidate set was ZERO and
the tool was structurally incapable of returning a result. The other 28
user-carrying goals were all ["agent", "user"] and invisible.

The cause is the uncomfortable kind: correct routing produced the blind spot.
capability-before-user.md tells the fleet to file [agent, user] whenever both
legs are real, so the creation-time gate working as designed generated exactly
the population the audit-time tool could not see. The creation-time advisory
(gates/user_leg_scope.py) has always tested `"user" in participants`; only this
half was narrower.

DEFECT 2 -- nothing asked whether the USER was still needed. The capability gate
answers "should the agent be involved?", which is a different question: the agent
being capable says nothing about whether the human leg is discharged. That is
decidable only when the leg was DECLARED, which is what `user_leg_scope` is for
-- the creation-time advisory says so verbatim ("Standing-grant matching will
fall back to prose recognition"). The drop lane performs that match as an exact
join against the Standing User Grants table.

The join is deliberately CONSERVATIVE and this suite pins that too. Grant scope
cells qualify at length, and the qualifications name scopes the grant does NOT
convey -- grant-008's body says "PROVIDED the commit is verified" and "grant-001
already covers the mechanical push". A whole-cell token scan reads both as
grants of `commit` and `push` (measured: it does). Cutting at the first period
keeps the declarative head only. Under-matching leaves a goal routed to the user
exactly as it is today; over-matching would recommend removing the human.

Pattern: importlib + sys.path (the script name has hyphens, so it cannot be a
plain `import`) -- same shape as test_audit_deferred_defers_stale_structured.py.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "audit-user-to-agent.py"


def _import():
    sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("audit_user_to_agent", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["audit_user_to_agent"] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = _import()

# The real grant-001 row shape: declarative scope, then parenthetical qualifier.
GRANT_001 = ("| grant-001 | commit, push (all repos, all branches) | 2026-04-20 "
             "| user email | \"go ahead with commit and push\" | never |")

# The real grant-008 shape, reduced: the HEAD grants deployment, but the BODY
# mentions `commit` and `push` while describing OTHER grants' preconditions.
# This row is the false-positive generator the head-cut exists to defuse.
GRANT_008 = ("| grant-008 | **Roblox PROD deploy / promotion.** grant-001 already "
             "covers the mechanical push; the agent may promote PROVIDED the commit "
             "is verified. | 2026-07-25 | user directive | \"...\" | never |")


def _grants_md(rows, section="## Standing User Grants"):
    return "\n".join([
        "# Capability Routing",
        "",
        "## Agent-Provisionable Services (NEVER route to user)",
        "",
        # A decoy row in the WRONG section. capability-gate.py's own
        # _load_capability_routing has the mirror-image bug (it scans only the
        # agent-provisionable heading and never the grants table), which is how
        # a standing grant could invalidate a defer verbatim and still score
        # matches:0. This parser must not repeat that error inverted.
        "| grant-999 | commit, push | 2020-01-01 | decoy | \"decoy\" | never |",
        "",
        section,
        "",
        "| id | scope | granted | source | verbatim quote | expires |",
        "|----|-------|---------|--------|---------------|---------|",
        *rows,
        "",
        "**Matching rule.** ...",
    ]) + "\n"


def _write_grants(tmp_path, rows, section="## Standing User Grants"):
    conv = tmp_path / "conventions"
    conv.mkdir(parents=True, exist_ok=True)
    (conv / "capability-routing.md").write_text(_grants_md(rows, section),
                                                encoding="utf-8")
    return tmp_path


def _goal(gid, participants, status="pending", scope=None, origin=None, **kw):
    g = {"id": gid, "participants": participants, "status": status,
         "title": f"title for {gid}"}
    if scope is not None:
        g["user_leg_scope"] = scope
    if origin is not None:
        g["origin_signal"] = origin
    g.update(kw)
    return g


def _write_asp(path, goals, asp_status="active", asp_id="asp-001"):
    path.write_text(json.dumps({"id": asp_id, "status": asp_status,
                                "goals": goals}) + "\n", encoding="utf-8")
    return path


def _cand(goal, deliberate=False, shape="agent-user"):
    return {"source": "world", "aspiration_id": "asp-001", "goal": goal,
            "file_path": "x", "shape": shape, "deliberate": deliberate}


# --------------------------------------------------------------------------
# Defect 1: the finder must SEE ['agent', 'user'] goals.
# --------------------------------------------------------------------------

def test_finder_sees_agent_user_goals(tmp_path):
    """THE guard for defect 1. Under the old `== ["user"]` predicate this
    returns nothing, which is precisely the zero-candidate blindness measured
    on the live queue."""
    p = _write_asp(tmp_path / "aspirations.jsonl",
                   [_goal("g-1", ["agent", "user"])])
    found = MOD._find_user_participant_goals("world", p)
    assert [c["goal"]["id"] for c in found] == ["g-1"]
    assert found[0]["shape"] == "agent-user"


def test_finder_still_sees_user_only_and_tags_shape(tmp_path):
    """The promote lane's original population must keep flowing, distinctly
    tagged -- widening the finder must not merge the two lanes."""
    p = _write_asp(tmp_path / "aspirations.jsonl", [
        _goal("g-only", ["user"]),
        _goal("g-both", ["user", "agent"]),
    ])
    shapes = {c["goal"]["id"]: c["shape"]
              for c in MOD._find_user_participant_goals("world", p)}
    assert shapes == {"g-only": "user-only", "g-both": "agent-user"}


def test_finder_ignores_goals_without_user(tmp_path):
    p = _write_asp(tmp_path / "aspirations.jsonl", [
        _goal("g-agent", ["agent"]),
        _goal("g-none", []),
        _goal("g-bad", "not-a-list"),
        _goal("g-yes", ["agent", "user"]),
    ])
    assert [c["goal"]["id"]
            for c in MOD._find_user_participant_goals("world", p)] == ["g-yes"]


def test_finder_tags_deliberate_rather_than_dropping_it(tmp_path):
    """A silent skip is indistinguishable from a clean sweep -- the exact
    failure this audit lane exists to correct. Deliberate routings must appear
    in the result, flagged, so they are counted and explained."""
    p = _write_asp(tmp_path / "aspirations.jsonl", [
        _goal("g-dir", ["agent", "user"], origin="user_directive"),
        _goal("g-dashed", ["agent", "user"], origin="user-directed:2026-07-26-quiesce"),
        _goal("g-org", ["agent", "user"], origin="idea:something"),
    ])
    got = {c["goal"]["id"]: c["deliberate"]
           for c in MOD._find_user_participant_goals("world", p)}
    assert got == {"g-dir": True, "g-dashed": True, "g-org": False}


def test_finder_excludes_terminal_goals_and_aspirations(tmp_path):
    p = _write_asp(tmp_path / "aspirations.jsonl", [
        _goal("g-done", ["agent", "user"], status="completed"),
        _goal("g-live", ["agent", "user"], status="blocked"),
    ])
    assert [c["goal"]["id"]
            for c in MOD._find_user_participant_goals("world", p)] == ["g-live"]

    q = _write_asp(tmp_path / "archived.jsonl",
                   [_goal("g-x", ["agent", "user"])], asp_status="archived")
    assert MOD._find_user_participant_goals("world", q) == []


# --------------------------------------------------------------------------
# The conservative scope-head extraction.
# --------------------------------------------------------------------------

def test_scope_head_cuts_at_first_period():
    assert MOD._scope_head("**Deploy.** grant-001 covers the push") == "**Deploy"
    assert MOD._scope_head("a. b. c") == "a"
    # No period -> the whole cell is the head. grant-001's real shape.
    assert MOD._scope_head("commit, push (all repos)") == "commit, push (all repos)"


def test_scope_head_undermatches_on_an_abbreviation():
    """The cut is crude and this is the price: 'incl.' ends the head early, so
    a scope named after it is missed. Pinned deliberately -- a missed match
    leaves the goal routed to the user exactly as it is today, while the
    alternative (scanning further) is what over-matches grant-008. If this ever
    needs to change, change it knowing which direction the error moves."""
    assert MOD._scope_head("PR merge (repos incl. Foo) grants push") == \
        "PR merge (repos incl"


def test_head_cut_defuses_the_grant_008_false_positive(tmp_path):
    """THE guard for the join's soundness.

    grant-008 grants deployment. Its BODY names `commit` and `push` while
    describing other grants' preconditions. A whole-cell scan therefore reads
    it as granting commit+push -- verified below on the same row -- and any
    goal declaring user_leg_scope=commit would be told the user leg is
    discharged by a grant that says no such thing.
    """
    root = _write_grants(tmp_path, [GRANT_008])
    parsed = MOD._parse_standing_grants(root)
    assert parsed["by_scope"] == {}, (
        "grant-008's head grants deployment, not commit/push -- the head-cut "
        f"leaked: {parsed['by_scope']}")
    assert [g for g, _ in parsed["unkeyed"]] == ["grant-008"]

    # Positive control: the naive predicate really does over-match this row,
    # so the assertion above is guarding a live hazard, not a hypothetical.
    import re
    cell = GRANT_008.split("|")[2].strip()
    naive = [s for s in sorted(MOD.VALID_USER_LEG_SCOPES)
             if re.search(rf"(?<![\w-]){re.escape(s)}(?![\w-])", cell, re.I)]
    assert set(naive) == {"commit", "push"}, (
        "the false-positive fixture stopped reproducing the hazard; if grant-008's "
        f"shape changed, re-derive this guard rather than deleting it (got {naive})")


# --------------------------------------------------------------------------
# Grant-table parsing.
# --------------------------------------------------------------------------

def test_parses_granted_scopes_from_the_real_row_shape(tmp_path):
    parsed = MOD._parse_standing_grants(_write_grants(tmp_path, [GRANT_001]))
    assert parsed["by_scope"] == {"commit": ["grant-001"], "push": ["grant-001"]}
    assert parsed["unkeyed"] == []
    assert parsed["error"] is None


def test_only_the_standing_grants_section_is_scanned(tmp_path):
    """The decoy row sits under '## Agent-Provisionable Services'. Reading it
    would be the mirror image of capability-gate.py's own section bug."""
    parsed = MOD._parse_standing_grants(_write_grants(tmp_path, [GRANT_001]))
    assert all("grant-999" not in ids for ids in parsed["by_scope"].values())


def test_section_heading_terminates_at_the_next_h2(tmp_path):
    root = _write_grants(tmp_path, [GRANT_001])
    md = (root / "conventions" / "capability-routing.md")
    md.write_text(md.read_text(encoding="utf-8")
                  + "\n## Some Later Section\n\n"
                    "| grant-777 | data-provision | x | y | z | never |\n",
                  encoding="utf-8")
    parsed = MOD._parse_standing_grants(root)
    assert "data-provision" not in parsed["by_scope"]


def test_unkeyed_grants_are_reported_not_dropped(tmp_path):
    """A grant nothing can key to is a finding: it carries real permission that
    this audit can never apply. Reporting it names the row to reword."""
    row = ("| grant-042 | end-to-end product-flow test cold-start | 2026-07-15 "
           "| user | \"...\" | never |")
    parsed = MOD._parse_standing_grants(_write_grants(tmp_path, [GRANT_001, row]))
    assert parsed["by_scope"] == {"commit": ["grant-001"], "push": ["grant-001"]}
    assert [g for g, _ in parsed["unkeyed"]] == ["grant-042"]


def test_parse_fails_open_on_missing_convention(tmp_path):
    """No grants file must degrade to 'nothing is granted' -- the direction that
    leaves goals routed to the user -- and must SAY so rather than reporting an
    empty table as a clean read."""
    parsed = MOD._parse_standing_grants(tmp_path / "nope")
    assert parsed["by_scope"] == {}
    assert parsed["error"]
    assert MOD._parse_standing_grants(None)["error"] == "no WORLD_PATH"


# --------------------------------------------------------------------------
# Defect 2: the user-leg re-derivation verdicts.
# --------------------------------------------------------------------------

def test_grant_covered_recommends_dropping_user():
    grants = {"by_scope": {"push": ["grant-001"]}, "unkeyed": [], "error": None}
    v = MOD._assess_user_leg(_cand(_goal("g-1", ["agent", "user"], scope="push")),
                             grants)
    assert v["verdict"] == "grant-covered"
    assert v["grants"] == ["grant-001"]
    assert "grant-001" in v["reason"]


def test_declared_but_ungranted_scope_is_kept():
    """3 of the 4 declared legs on the live queue are credential-grant, which
    grant-009 explicitly still routes to the user. Keeping them is the correct
    answer, and a lane that recommended dropping them would be worse than one
    that saw nothing at all."""
    grants = {"by_scope": {"commit": ["grant-001"]}, "unkeyed": [], "error": None}
    v = MOD._assess_user_leg(
        _cand(_goal("g-1", ["agent", "user"], scope="credential-grant")), grants)
    assert v["verdict"] == "keep"


def test_undeclared_leg_is_named_as_the_finding():
    grants = {"by_scope": {}, "unkeyed": [], "error": None}
    v = MOD._assess_user_leg(_cand(_goal("g-1", ["agent", "user"])), grants)
    assert v["verdict"] == "undeclared"
    assert "aspirations-update-goal.sh g-1 user_leg_scope" in v["reason"]
    assert "commit" in v["valid_scopes"]


def test_scope_outside_the_canonical_set_is_scope_unrecognized():
    """The leg IS written down, in words the grants table cannot key to, so the
    verdict must not say it was never declared: its remedy is the opposite of
    `undeclared`'s (reconcile the vocabulary, do not backfill)."""
    grants = {"by_scope": {"commit": ["grant-001"]}, "unkeyed": [], "error": None}
    v = MOD._assess_user_leg(
        _cand(_goal("g-1", ["agent", "user"], scope="vibes")), grants)
    assert v["verdict"] == "scope-unrecognized"
    assert "'vibes'" in v["reason"] and "aspirations-update-goal.sh" not in v["reason"]
    assert "commit" in v["valid_scopes"]


def test_deliberate_routing_outranks_a_covering_grant():
    """Even a granted scope must not override an explicit user directive --
    the reversal for a park is the user editing participants, not a sweep."""
    grants = {"by_scope": {"push": ["grant-001"]}, "unkeyed": [], "error": None}
    v = MOD._assess_user_leg(
        _cand(_goal("g-1", ["agent", "user"], scope="push",
                    origin="user_directive"), deliberate=True), grants)
    assert v["verdict"] == "deliberate"


def test_assess_never_mutates_the_goal():
    """The drop lane reports; it does not act. Removing the human is a one-way
    door inside the loop."""
    grants = {"by_scope": {"push": ["grant-001"]}, "unkeyed": [], "error": None}
    g = _goal("g-1", ["agent", "user"], scope="push")
    before = json.dumps(g, sort_keys=True)
    MOD._assess_user_leg(_cand(g), grants)
    assert json.dumps(g, sort_keys=True) == before


# --------------------------------------------------------------------------
# main() wiring: the report must reach a consumer intact.
# --------------------------------------------------------------------------

def _run_main(monkeypatch, tmp_path, goals, grants, argv):
    """Drive the real main() over fixtures. Hermetic: no live world, no
    capability-gate subprocess (the promote lane is empty in these cases, so
    the gate is never invoked)."""
    import contextlib
    import io
    monkeypatch.setattr(MOD, "_discover_agents", lambda: [])
    monkeypatch.setattr(MOD, "_world_dir_for", lambda a: tmp_path)
    monkeypatch.setattr(MOD, "_find_user_participant_goals",
                        lambda src, path: list(goals))
    monkeypatch.setattr(MOD, "_parse_standing_grants", lambda w: grants)
    monkeypatch.setenv("MIND_AGENT", "test-agent")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = MOD.main(argv)
    return rc, buf.getvalue()


def test_json_mode_stdout_is_parseable(monkeypatch, tmp_path):
    """A human-readable banner printed ahead of the JSON makes `json.load` fail
    on char 1 -- which is how a machine-readable mode ends up documented but
    unusable. aspirations-precheck Phase 0.5b.14 consumes this by field path."""
    goals = [_cand(_goal("g-1", ["agent", "user"], scope="push"))]
    grants = {"by_scope": {"push": ["grant-001"]}, "unkeyed": [], "error": None}
    rc, out = _run_main(monkeypatch, tmp_path, goals, grants, ["--output", "json"])
    assert rc == 0
    doc = json.loads(out)          # the assertion: nothing but JSON on stdout
    assert doc["drop_lane"]["counts"] == {"grant-covered": 1}
    assert doc["grants"]["by_scope"] == {"push": ["grant-001"]}
    assert doc["applied"] is False
    # Every field path named in the Phase 0.5b.14 pseudocode must resolve.
    assert isinstance(doc["promote_lane"]["reclassified"], list)
    assert isinstance(doc["drop_lane"]["verdicts"], list)
    assert isinstance(doc["grants"]["unkeyed"], list)


def test_report_names_the_blank_and_the_unrecognized_populations_apart(monkeypatch, tmp_path):
    """One label for both read "cannot be re-derived until backfilled" over goals that
    were already declared, and a reader re-declared them: the split's measured origin."""
    goals = [_cand(_goal("g-blank", ["agent", "user"])),
             _cand(_goal("g-word", ["agent", "user"], scope="vibes"))]
    grants = {"by_scope": {}, "unkeyed": [], "error": None}
    rc, out = _run_main(monkeypatch, tmp_path, goals, grants, ["--output", "json"])
    assert rc == 0
    assert json.loads(out)["drop_lane"]["counts"] == {"scope-unrecognized": 1, "undeclared": 1}
    rc, text = _run_main(monkeypatch, tmp_path, goals, grants, [])
    blank_block = text.split("UNDECLARED user leg")[1].split("\n\n")[0]
    word_block = text.split("SCOPE UNRECOGNIZED")[1].split("\n\n")[0]
    assert "g-blank" in blank_block and "g-word" not in blank_block
    assert "g-word" in word_block and "g-blank" not in word_block


def test_empty_promote_lane_still_reports_the_drop_lane(monkeypatch, tmp_path):
    """THE guard for the early return. On the live queue the promote lane is
    legitimately empty while the drop lane has 28 goals; an early `return 0`
    there prints a clean line and strands the entire drop lane."""
    goals = [_cand(_goal("g-1", ["agent", "user"], scope="push"))]
    grants = {"by_scope": {"push": ["grant-001"]}, "unkeyed": [], "error": None}
    rc, out = _run_main(monkeypatch, tmp_path, goals, grants, [])
    assert rc == 0
    assert "g-1" in out, "drop lane vanished when the promote lane was empty"
    assert "DROP 'user'" in out


def test_unreadable_grants_are_announced_not_silently_empty(monkeypatch, tmp_path):
    """An unreadable grants table yields the same by_scope as a table granting
    nothing. The fail-safe direction is right, but reporting it as a clean read
    would let 'no drops found' mean 'the file was missing'."""
    goals = [_cand(_goal("g-1", ["agent", "user"], scope="push"))]
    grants = {"by_scope": {}, "unkeyed": [], "error": "not found: x"}
    _, out = _run_main(monkeypatch, tmp_path, goals, grants, [])
    assert "UNREADABLE" in out
    assert "NOT evidence" in out


# --------------------------------------------------------------------------
# Structural guards.
# --------------------------------------------------------------------------

def test_scope_vocabulary_is_imported_not_copied():
    """gates/user_leg_scope.py is the SSOT and also backs the creation-time
    advisory. A local copy would let audit time and creation time drift, which
    is how the two halves diverged in the first place."""
    src = SCRIPT.read_text(encoding="utf-8")
    assert "from gates.user_leg_scope import VALID_USER_LEG_SCOPES" in src
    assert "frozenset({" not in src, "vocabulary appears to be redefined locally"
    from gates.user_leg_scope import VALID_USER_LEG_SCOPES as SSOT
    assert MOD.VALID_USER_LEG_SCOPES is SSOT


def test_no_early_return_strands_the_drop_lane():
    """main() used to `return 0` when the promote lane was empty. On the live
    queue that lane IS empty, so the early return would print a clean line and
    silently skip the whole drop lane -- reproducing the invisibility this
    change exists to fix."""
    src = SCRIPT.read_text(encoding="utf-8")
    head = src.index("reclassified = []")
    assert "if not candidates:\n        return 0" not in src[:head], (
        "the empty-promote-lane early return is back; it strands the drop lane")


def test_apply_flag_cannot_reach_the_drop_lane():
    """--apply governs promotion only. If a future edit wires it to the drop
    path, dropping the human becomes automatic on a field populated for a
    minority of goals."""
    src = SCRIPT.read_text(encoding="utf-8")
    start = src.index("def _assess_user_leg")
    end = src.index("def _summarize")
    body = src[start:end]
    # Forbid INVOCATION, not the substring. `aspirations-update-goal.sh` occurs
    # legitimately inside the advice text the assessor prints for the reader --
    # a naive "update-goal" token check flags that string and would push a
    # future author to weaken the guard to silence a false alarm.
    for forbidden in ("args.apply", "_update_goal_participants(",
                      "subprocess", "locked_append_jsonl", "_log_reclassification("):
        assert forbidden not in body, f"drop-lane assessor references {forbidden!r}"


# --------------------------------------------------------------------------
#  (a) -- a QUALIFIED grant must not recommend removing a human.
#
# The goal's diagnosis and `_scope_head`'s docstring are BOTH right, about
# opposite failure directions of one predicate: scanning the whole cell reads a
# refusal as a grant, and cutting at the period hides the carve-out where the
# residual human leg lives. A token-presence test on prose cannot express
# "granted EXCEPT when X" either way, so the fix is to stop claiming coverage
# when a qualifier exists -- NOT to move the cut, which would reintroduce the
# exact false-positive class the tests above already pin (guard-2260: the
# goal's REMEDY is a separate claim from its DIAGNOSIS).
# --------------------------------------------------------------------------

# Head keys to `credential-grant`; the carve-out past the period is the real
# human leg, and it is invisible to a head match.
GRANT_CARVEOUT = ("| grant-020 | credential-grant for minted service keys. "
                  "Excludes any credential requiring a human-owned account, which "
                  "still routes to the user. | 2026-08-01 | user email | \"...\" "
                  "| never |")
GRANT_CLEAN = ("| grant-021 | credential-grant | 2026-08-01 | user email "
               "| \"...\" | never |")


def test_qualified_grant_downgrades_to_review_not_drop(tmp_path):
    _write_grants(tmp_path, [GRANT_CARVEOUT])
    grants = MOD._parse_standing_grants(tmp_path)
    assert "grant-020" in grants["by_scope"].get("credential-grant", []), \
        "precondition: the head must still key, or this test proves nothing"
    v = MOD._assess_user_leg(
        _cand(_goal("g-1", ["agent", "user"], scope="credential-grant")), grants)
    assert v["verdict"] == "grant-qualified"
    assert "grant-020" in v["grant_qualifiers"]
    assert "human-owned account" in v["grant_qualifiers"]["grant-020"]


def test_unqualified_grant_still_recommends_the_drop(tmp_path):
    # The load-bearing negative: without this, disabling the lane entirely
    # would pass the test above and look like a fix.
    _write_grants(tmp_path, [GRANT_CLEAN])
    grants = MOD._parse_standing_grants(tmp_path)
    v = MOD._assess_user_leg(
        _cand(_goal("g-2", ["agent", "user"], scope="credential-grant")), grants)
    assert v["verdict"] == "grant-covered"
    assert v["grants"] == ["grant-021"]


def test_one_unqualified_grant_is_enough_and_it_alone_is_cited(tmp_path):
    _write_grants(tmp_path, [GRANT_CARVEOUT, GRANT_CLEAN])
    grants = MOD._parse_standing_grants(tmp_path)
    v = MOD._assess_user_leg(
        _cand(_goal("g-3", ["agent", "user"], scope="credential-grant")), grants)
    assert v["verdict"] == "grant-covered"
    # The qualified grant must not be cited as the authority for the drop.
    assert v["grants"] == ["grant-021"]


# --------------------------------------------------------------------------
#  (b) -- the drop lane must REMEMBER refusals.
# Measured downstream: 3 runs, 8 lifetime opportunities, 8 refusals, 0 true
# positives, run 3 re-presenting run 2's six goals byte-for-byte and cold.
# --------------------------------------------------------------------------

def _ledger(tmp_path, rows):
    p = tmp_path / MOD._REFUSAL_LEDGER
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return p


def test_previously_refused_candidate_is_suppressed_with_its_reason(tmp_path):
    _ledger(tmp_path, [{"goal_id": "g-9", "run_date": "2026-08-05T01:02:03",
                        "verdict": "keep", "reason": "the key is human-owned"}])
    verdicts = [{"goal_id": "g-9", "verdict": "grant-covered", "reason": "orig"}]
    n = MOD._apply_refusals(verdicts, MOD._load_refusal_ledger(tmp_path))
    assert n == 1
    assert verdicts[0]["verdict"] == "previously-refused"
    assert verdicts[0]["prior_verdict"] == "grant-covered"
    assert verdicts[0]["prior"]["reason"] == "the key is human-owned"
    # The REASON must reach the reader: one refusal downstream was stored with a
    # factually false reason and would otherwise be re-derived wrongly forever.
    assert "the key is human-owned" in verdicts[0]["reason"]
    assert "2026-08-05" in verdicts[0]["reason"]


def test_a_qualified_review_is_suppressible_too(tmp_path):
    _ledger(tmp_path, [{"goal_id": "g-10", "run_date": "d", "verdict": "keep",
                        "reason": "r"}])
    verdicts = [{"goal_id": "g-10", "verdict": "grant-qualified", "reason": "orig"}]
    assert MOD._apply_refusals(verdicts, MOD._load_refusal_ledger(tmp_path)) == 1


def test_keep_and_undeclared_are_never_suppressed(tmp_path):
    # Suppressing `undeclared` would hide a backfill that is still owed, and
    # suppressing `keep` would suppress a verdict that already says "leave it".
    _ledger(tmp_path, [{"goal_id": "g-11", "run_date": "d", "verdict": "keep",
                        "reason": "r"},
                       {"goal_id": "g-12", "run_date": "d", "verdict": "keep",
                        "reason": "r"}])
    verdicts = [{"goal_id": "g-11", "verdict": "keep", "reason": "o"},
                {"goal_id": "g-12", "verdict": "undeclared", "reason": "o"}]
    assert MOD._apply_refusals(verdicts, MOD._load_refusal_ledger(tmp_path)) == 0
    assert [v["verdict"] for v in verdicts] == ["keep", "undeclared"]


def test_scope_unrecognized_is_never_suppressed_by_a_prior_refusal(tmp_path):
    # _ACTIONABLE_VERDICTS is an ALLOW-list, so a verdict added later defaults to
    # never-suppressed; a deny-list would have swallowed this one silently the
    # moment it was added (a predicate narrower than the population it must cover).
    _ledger(tmp_path, [{"goal_id": "g-14", "run_date": "d", "verdict": "keep",
                        "reason": "r"}])
    verdicts = [{"goal_id": "g-14", "verdict": "scope-unrecognized", "reason": "o"}]
    assert MOD._apply_refusals(verdicts, MOD._load_refusal_ledger(tmp_path)) == 0
    assert verdicts[0]["verdict"] == "scope-unrecognized"


def test_a_corrected_reason_supersedes_the_original(tmp_path):
    _ledger(tmp_path, [
        {"goal_id": "g-13", "run_date": "2026-08-01", "verdict": "keep",
         "reason": "WRONG -- misread the grant"},
        {"goal_id": "g-13", "run_date": "2026-08-09", "verdict": "keep",
         "reason": "corrected: the account is human-owned"},
    ])
    led = MOD._load_refusal_ledger(tmp_path)
    assert led["g-13"]["reason"].startswith("corrected:")


def test_absent_ledger_suppresses_nothing_and_does_not_raise(tmp_path):
    verdicts = [{"goal_id": "g-14", "verdict": "grant-covered", "reason": "o"}]
    assert MOD._apply_refusals(verdicts, MOD._load_refusal_ledger(tmp_path)) == 0
    assert verdicts[0]["verdict"] == "grant-covered"


def test_record_refusal_refuses_without_a_reason(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(MOD, "_world_dir_for", lambda a: tmp_path)
    monkeypatch.setattr(MOD, "_discover_agents", lambda: ["alpha"])
    rc = MOD.main(["--record-refusal", "g-15"])
    assert rc == 2
    assert not (tmp_path / MOD._REFUSAL_LEDGER).exists()


def test_record_refusal_writes_a_row_the_next_run_can_join_on(tmp_path, monkeypatch):
    monkeypatch.setattr(MOD, "_world_dir_for", lambda a: tmp_path)
    monkeypatch.setattr(MOD, "_discover_agents", lambda: ["alpha"])
    rc = MOD.main(["--record-refusal", "g-16",
                   "--refusal-reason", "the account is human-owned"])
    assert rc == 0
    led = MOD._load_refusal_ledger(tmp_path)
    assert set(("run_date", "verdict", "reason")) <= set(led["g-16"])
    assert led["g-16"]["reason"] == "the account is human-owned"
    # Round-trip: the row it wrote must actually suppress on the next run.
    verdicts = [{"goal_id": "g-16", "verdict": "grant-covered", "reason": "o"}]
    assert MOD._apply_refusals(verdicts, led) == 1


# ──  -- the PROMOTE lane must honour the refusal ledger too. ──
# The drop lane remembered refusals since , but the promote lane had
# no memory: a [user]-only goal correctly refused on a prior run still
# re-presented on every later run, byte-for-byte, the same cold re-presentation
# defect. The refusal is lane-scoped by verdict value ("promote"), so the two
# lanes cannot suppress each other through one shared goal_id row.

def test_promote_refusal_suppresses_its_candidate(tmp_path):
    _ledger(tmp_path, [{"goal_id": "g-20", "run_date": "2026-12-07T00:00:00",
                        "verdict": "promote", "reason": "user leg stands"}])
    kept, suppressed = MOD._apply_promote_refusals(
        [_cand(_goal("g-20", ["user"]), shape="user-only")],
        MOD._load_refusal_ledger(tmp_path))
    assert kept == []
    assert len(suppressed) == 1
    c = suppressed[0]
    assert c["verdict"] == "previously-refused"
    assert c["prior"]["reason"] == "user leg stands"
    assert "user leg stands" in c["reason"]
    assert "2026-12-07" in c["reason"]


def test_a_drop_lane_keep_row_does_not_suppress_promotion(tmp_path):
    """The lane-scoping guard: a drop-lane 'keep' on the SAME goal_id must not
    retire the promote candidate. Without the verdict=='promote' check the two
    lanes share one ledger and one suppression leaks across lanes."""
    _ledger(tmp_path, [{"goal_id": "g-21", "run_date": "d", "verdict": "keep",
                        "reason": "user leg real"}])
    kept, suppressed = MOD._apply_promote_refusals(
        [_cand(_goal("g-21", ["user"]), shape="user-only")],
        MOD._load_refusal_ledger(tmp_path))
    assert suppressed == []
    assert len(kept) == 1


def test_absent_ledger_suppresses_nothing_in_the_promote_lane(tmp_path):
    kept, suppressed = MOD._apply_promote_refusals(
        [_cand(_goal("g-22", ["user"]), shape="user-only")], {})
    assert suppressed == []
    assert len(kept) == 1


def test_record_refusal_defaults_to_the_promote_lane_and_round_trips(tmp_path, monkeypatch):
    monkeypatch.setattr(MOD, "_world_dir_for", lambda a: tmp_path)
    monkeypatch.setattr(MOD, "_discover_agents", lambda: ["alpha"])
    rc = MOD.main(["--record-refusal", "g-23",
                   "--refusal-reason", "the user leg is a live decision"])
    assert rc == 0
    led = MOD._load_refusal_ledger(tmp_path)
    assert led["g-23"]["verdict"] == "promote"
    # Round-trip: the row the default wrote must actually suppress on re-run.
    kept, suppressed = MOD._apply_promote_refusals(
        [_cand(_goal("g-23", ["user"]), shape="user-only")], led)
    assert kept == []
    assert len(suppressed) == 1


# ── _retired_scopes: the explicit "Retires ... user_leg_scope tokens" clause ──
# . `_scope_head` cuts a grant's scope cell at the first period, so a
# grant that names the tokens it retires -- the machine-findable form
# `reclaim-routed-work.md` rule 4 asks authors for -- was landing in `unkeyed`
# and every goal it covered read "matches no standing grant". Measured on the
# live table: grant-013 and grant-014 both carry the clause, and 3 goals were
# reported as ungranted against it.

def test_retired_scopes_reads_the_declared_clause_past_the_head():
    cell = ("**Standing approval of fleet recommendations.** "
            "**Retires, as valid routing reasons, the `user_leg_scope` tokens** "
            "`approve-and-merge-pr`, `architecture-decision`, and "
            "`product-fork-decision`.")
    # Only the canonical token survives -- a grant may retire vocabulary no
    # goal can carry, and only canonical tokens can ever join a goal.
    assert MOD._retired_scopes(cell) == ["architecture-decision"]


def test_retired_scopes_stops_at_the_end_of_the_declared_run():
    # A later backticked token in DIFFERENT prose must not be absorbed --
    # this is what keeps the predicate role-aware rather than `text CONTAINS`
    # (guard-4883). `commit` here belongs to a defer_reason clause, not the
    # retired-scope list.
    cell = ("Head. Retires, as valid routing reasons, the `user_leg_scope` "
            "tokens `architecture-decision`, and these `defer_reason` texts: "
            "`commit`.")
    assert MOD._retired_scopes(cell) == ["architecture-decision"]


def test_retired_scopes_ignores_prose_that_merely_mentions_scope_words():
    # The two shapes `_scope_head` exists to refuse must stay refused: a
    # precondition and an explicit carve-out both name scope tokens while
    # granting nothing.
    assert MOD._retired_scopes("Grants X. PROVIDED the `commit` is verified") == []
    assert MOD._retired_scopes(
        "Grants X. Anything needing a NEW `credential-grant` still routes to user") == []
    assert MOD._retired_scopes("No declaration here at all.") == []


def test_declaration_keyed_grant_is_qualified_so_it_never_auto_drops(tmp_path):
    # The asymmetry guard-5470 protects: keying a grant this way must SURFACE
    # it for review, never recommend removing the human leg. These grants
    # continue past their head, so they are QUALIFIED and `_assess_user_leg`
    # returns `grant-qualified`.
    conv = tmp_path / "conventions"
    conv.mkdir()
    (conv / "capability-routing.md").write_text(
        "## Standing User Grants\n"
        "| grant-099 | **Approval of recommendations.** Retires, as valid routing "
        "reasons, the `user_leg_scope` tokens `architecture-decision`. Still routes: "
        "credentials. | 2026-08-27 | src | q | never |\n",
        encoding="utf-8")
    grants = MOD._parse_standing_grants(tmp_path)
    assert grants["by_scope"].get("architecture-decision") == ["grant-099"]
    assert "grant-099" in grants["qualified"]

    verdict = MOD._assess_user_leg(
        {"goal": {"id": "g-1", "title": "t", "participants": ["agent", "user"],
                  "user_leg_scope": "architecture-decision"},
         "aspiration_id": "asp-1", "source": "world"}, grants)
    assert verdict["verdict"] == "grant-qualified"
    assert verdict["grants"] == ["grant-099"]


def test_retired_scopes_reads_the_singular_token_form():
    # : a one-scope grant is written "the `user_leg_scope` token `x`".
    # The plural-only anchor left that row `unkeyed` although it names its scope.
    cell = ("**Testing spend is pre-approved.** **Retires, as valid routing "
            "reasons, the `user_leg_scope` token** `deployment-approval` on the "
            "weekly ritual.")
    assert MOD._retired_scopes(cell) == ["deployment-approval"]
    # Negative control: a sentence that keeps a scope routed keys nothing.
    assert MOD._retired_scopes(
        "A later peer is a new decision: route it to the user "
        "(`user_leg_scope: credential-grant` stays valid there).") == []


def test_a_singular_declaration_keys_its_grant_for_review(tmp_path):
    grants = MOD._parse_standing_grants(_write_grants(tmp_path, [
        "| grant-098 | **Testing spend is pre-approved.** Retires, as valid routing "
        "reasons, the `user_leg_scope` token `deployment-approval`. Still routes: "
        "credentials. | 2026-09-18 | src | q | never |"]))
    assert grants["by_scope"] == {"deployment-approval": ["grant-098"]}
    assert grants["unkeyed"] == []
    verdict = MOD._assess_user_leg(
        _cand(_goal("g-1", ["agent", "user"], scope="deployment-approval")), grants)
    assert (verdict["verdict"], verdict["grants"]) == ("grant-qualified", ["grant-098"])


@pytest.mark.parametrize("compound", ["commit,new-resource", "commit+new-resource",
                                      "commit new-resource"])
def test_one_user_leg_never_matches_a_union_of_two_grants(tmp_path, compound):
    # Composition refusal (): one declared leg joins one grant. A leg
    # that is covered only by two grants TOGETHER is covered by neither, so it
    # must not read as granted however the two scopes are strung together.
    grants = MOD._parse_standing_grants(_write_grants(tmp_path, [
        "| grant-101 | commit | 2026-01-01 | src | q | never |",
        "| grant-102 | new-resource | 2026-01-01 | src | q | never |"]))
    # Positive control: each half alone IS covered, by its own grant only.
    for scope, gid in (("commit", "grant-101"), ("new-resource", "grant-102")):
        half = MOD._assess_user_leg(
            _cand(_goal("g-1", ["agent", "user"], scope=scope)), grants)
        assert (half["verdict"], half["grants"]) == ("grant-covered", [gid])
    whole = MOD._assess_user_leg(
        _cand(_goal("g-2", ["agent", "user"], scope=compound)), grants)
    assert whole["verdict"] == "scope-unrecognized"
    assert whole["verdict"] not in ("grant-covered", "grant-qualified")
    assert "grants" not in whole


# --------------------------------------------------------------------------
#  u3d -- an owner question filed as a goal is not a drop candidate.
#
# pending-questions-add.sh files a question as ['agent', 'user'] with
# user_leg_scope architecture-decision, so the drop lane joined it to the grants
# table. Measured 2026-10-24: all 12 of the lane's actionable goals were questions, each
# a grant-qualified REVIEW, and five were refused by hand (one ledger row each). A
# question whose scope sat under an UNQUALIFIED grant would have been recommended for DROP -- the
# person being asked, removed from their own question. Its user leg IS the answer.
# --------------------------------------------------------------------------

def _question_goal(gid, qid="pq-x", scope="architecture-decision", **kw):
    g = _goal(gid, ["agent", "user"], scope=scope, origin=MOD.pqg.ORIGIN_PREFIX + qid,
              title="Question: should we ship it?",
              description="Owner question (legacy id %s), %s.\n\nQUESTION: should we ship it?"
                          % (qid, MOD.pqg.DESCRIPTION_MARKER))
    g.update(kw)
    return g


def _found(tmp_path, *goals):
    """Candidates exactly as the real finder emits them, tags included."""
    p = _write_asp(tmp_path / "aspirations.jsonl", list(goals))
    return MOD._find_user_participant_goals("world", p)


def _both_grants(tmp_path):
    _write_grants(tmp_path, [GRANT_CARVEOUT, GRANT_CLEAN])
    return MOD._parse_standing_grants(tmp_path)


def test_finder_tags_a_question_goal_and_not_a_follow_up_sharing_its_origin(tmp_path):
    # The all-blocked scan files "Follow up on <question>" under the question's origin_signal.
    # It is ordinary work parked on the owner, so it keeps its place in the drop lane.
    follow_up = _goal("g-fu", ["agent", "user"], scope="architecture-decision",
                      origin=MOD.pqg.ORIGIN_PREFIX + "pq-x", title="Follow up on pq-x",
                      description="Ordinary work parked on the answer to pq-x.")
    # The mirror case: a goal that only QUOTES the writer's description marker, with another origin.
    quoting = _goal("g-quote", ["agent", "user"], scope="architecture-decision", origin="idea:docs",
                    description="Fix the labels of goals " + MOD.pqg.DESCRIPTION_MARKER + ".")
    got = {c["goal"]["id"]: c["question"] for c in _found(
        tmp_path, _question_goal("g-q"), follow_up, quoting, _goal("g-plain", ["agent", "user"], scope="push"))}
    assert got == {"g-q": True, "g-fu": False, "g-quote": False, "g-plain": False}   # tagged, none dropped


@pytest.mark.parametrize("scope", ["credential-grant", "architecture-decision", "not-a-scope", None])
def test_a_question_gets_the_question_verdict_whatever_its_scope_and_grants(tmp_path, scope):
    """credential-grant is covered by an UNQUALIFIED grant (the would-be DROP), architecture-decision
    is the scope every filed question carries, and the last two are what the branch above the scope
    checks protects: without it they read `undeclared` and send a reader to backfill a scope on a
    goal whose user leg is its own question."""
    grants = _both_grants(tmp_path)
    (cand,) = _found(tmp_path, _question_goal("g-q", scope=scope))
    v = MOD._assess_user_leg(cand, grants)
    assert v["verdict"] == "question"
    assert "grants" not in v and "grant_qualifiers" not in v
    assert "lane Q" in v["reason"] and "pq-x" in v["reason"]


def test_a_follow_up_sharing_the_origin_is_still_graded_by_the_grants(tmp_path):
    # The load-bearing negative: a tag keyed on the origin alone would swallow it, and the
    # lane would stop recommending drops for real work parked under a covering grant.
    grants = _both_grants(tmp_path)
    follow_up = _goal("g-fu", ["agent", "user"], scope="credential-grant",
                      origin=MOD.pqg.ORIGIN_PREFIX + "pq-x", title="Follow up on pq-x",
                      description="Ordinary work parked on the answer to pq-x.")
    (cand,) = _found(tmp_path, follow_up)
    v = MOD._assess_user_leg(cand, grants)
    assert v["verdict"] == "grant-covered" and v["grants"] == ["grant-021"]


def test_json_counts_questions_apart_and_they_are_never_actionable(monkeypatch, tmp_path):
    goals = _found(tmp_path, _question_goal("g-q1", scope="credential-grant"), _question_goal("g-q2"),
                   _goal("g-plain", ["agent", "user"], scope="credential-grant"))
    rc, out = _run_main(monkeypatch, tmp_path, goals, _both_grants(tmp_path), ["--output", "json"])
    assert rc == 0
    doc = json.loads(out)
    assert doc["drop_lane"]["counts"] == {"grant-covered": 1, "question": 2}
    assert doc["drop_lane"]["actionable"] == 1            # the ordinary goal only
    assert {v["goal_id"] for v in doc["drop_lane"]["verdicts"] if v["verdict"] == "question"} == {"g-q1", "g-q2"}


def test_an_old_refusal_row_on_a_question_goal_is_inert(monkeypatch, tmp_path):
    # Five questions were refused by hand before this verdict existed. Their ledger rows stay
    # (the ledger is append-only); the goals must now read `question`, not `previously-refused`.
    _ledger(tmp_path, [{"goal_id": "g-q1", "run_date": "2026-10-24T21:56:34", "verdict": "keep",
                        "reason": "a physical session restart only the owner can perform"}])
    goals = _found(tmp_path, _question_goal("g-q1"))
    rc, out = _run_main(monkeypatch, tmp_path, goals, _both_grants(tmp_path), ["--output", "json"])
    doc = json.loads(out)
    assert doc["drop_lane"]["counts"] == {"question": 1}
    assert doc["drop_lane"]["suppressed_previously_refused"] == 0


def test_the_text_report_names_the_question_group_and_recommends_no_drop_for_it(monkeypatch, tmp_path):
    goals = _found(tmp_path, _question_goal("g-q1", scope="credential-grant"),
                   _goal("g-plain", ["agent", "user"], scope="credential-grant"))
    rc, out = _run_main(monkeypatch, tmp_path, goals, _both_grants(tmp_path), [])
    assert rc == 0
    assert "(lane Q, not lane P): 1" in out and "g-q1" in out
    assert out.count("DROP 'user'") == 1                  # the ordinary goal's group only


def test_audit_gate_call_carries_its_own_caller_context(monkeypatch):
    """: an audit re-score must not be logged as a CREATE_BLOCKER block."""
    seen = []

    class _R:
        stdout = "{}"
        stderr = ""
        returncode = 0

    def fake_run(argv, **kw):
        seen.append(list(argv))
        return _R()

    monkeypatch.setattr(MOD.subprocess, "run", fake_run)
    MOD._run_gate("some failure text", "alpha")
    argv = seen[0]
    assert argv[argv.index("--caller-context") + 1] == "audit"


# --------------------------------------------------------------------------
#  -- standing grants recorded as GUARDRAILS, not only as table rows.
#
# Measured 2026-08-18 on a merge-authorization goal whose human leg two
# guardrail-grants had retired: the table-only join returned keep, and a human
# running the sweep caught it. The guardrail join keys a scope ONLY through the
# explicit "Retires ... user_leg_scope tokens" clause, never through prose.
# --------------------------------------------------------------------------

GR_DECL = ("Standing merge-now grant. Retires, as valid routing reasons, the "
           "`user_leg_scope` tokens `deployment-approval`. Still routes: credentials.")


def _guardrails(tmp_path, rows):
    p = tmp_path / "guardrails.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return tmp_path


def _gr(gid, rule, category="capability-routing", status="active", **kw):
    r = {"id": gid, "rule": rule, "category": category, "status": status, "valid_to": None}
    r.update(kw)
    return r


def test_guardrail_grant_keys_only_through_the_declared_clause(tmp_path):
    _guardrails(tmp_path, [
        _gr("guard-1", GR_DECL),
        # prose that merely names scope words: nearly every active guardrail does this
        _gr("guard-2", "Before a commit or push, verify CI. Anything needing a NEW "
                       "`credential-grant` still routes to user."),
    ])
    out = MOD._parse_guardrail_grants(tmp_path)
    assert out["by_scope"] == {"deployment-approval": ["guard-1"]}
    assert out["error"] is None


def test_guardrail_grant_reads_only_active_unexpired_rows_in_the_grant_categories(tmp_path):
    _guardrails(tmp_path, [
        _gr("guard-1", GR_DECL, status="retired"),
        _gr("guard-2", GR_DECL, valid_to="2026-09-01"),
        _gr("guard-3", GR_DECL, category="code"),
        _gr("guard-4", GR_DECL, category="coordination"),
    ])
    assert MOD._parse_guardrail_grants(tmp_path)["by_scope"] == {
        "deployment-approval": ["guard-4"]}


def test_guardrail_grant_parse_fails_open_and_says_so(tmp_path):
    assert MOD._parse_guardrail_grants(tmp_path)["error"].startswith("not found")
    assert MOD._parse_guardrail_grants(None)["error"] == "no WORLD_PATH"
    assert MOD._parse_guardrail_grants(tmp_path)["by_scope"] == {}


def test_goal_retired_only_by_a_guardrail_grant_surfaces_naming_the_guardrail():
    goal = _cand(_goal("g-1", ["agent", "user"], scope="deployment-approval"))
    table_only = {"by_scope": {}, "unkeyed": [], "error": None}
    with_guardrail = dict(table_only, guardrail_by_scope={"deployment-approval": ["guard-1"]})
    # the control: the table-only path (what the auditor did before) reads keep
    assert MOD._assess_user_leg(goal, table_only)["verdict"] == "keep"
    v = MOD._assess_user_leg(goal, with_guardrail)
    assert v["verdict"] == "guardrail-grant"
    assert v["guardrails"] == ["guard-1"]
    assert "guard-1" in v["reason"]
    assert "NOT a recommendation to drop" in v["reason"]


def test_a_table_grant_outranks_a_guardrail_grant():
    grants = {"by_scope": {"push": ["grant-001"]}, "unkeyed": [], "error": None,
              "guardrail_by_scope": {"push": ["guard-1"]}}
    v = MOD._assess_user_leg(_cand(_goal("g-1", ["agent", "user"], scope="push")), grants)
    assert v["verdict"] == "grant-covered"


@pytest.mark.parametrize("kind", ["deliberate", "question"])
def test_deliberate_and_question_outrank_a_guardrail_grant(kind):
    grants = {"by_scope": {}, "unkeyed": [], "error": None,
              "guardrail_by_scope": {"architecture-decision": ["guard-1"]}}
    g = (_goal("g-1", ["agent", "user"], scope="architecture-decision")
         if kind == "deliberate" else _question_goal("g-1"))
    cand = _cand(g, deliberate=(kind == "deliberate"))
    cand["question"] = (kind == "question")
    assert MOD._assess_user_leg(cand, grants)["verdict"] == kind


def test_guardrail_grant_is_not_actionable_but_a_refusal_suppresses_it(tmp_path):
    assert "guardrail-grant" not in MOD._ACTIONABLE_VERDICTS
    _ledger(tmp_path, [{"goal_id": "g-9", "run_date": "d", "verdict": "keep", "reason": "r"}])
    verdicts = [{"goal_id": "g-9", "verdict": "guardrail-grant", "reason": "orig"}]
    assert MOD._apply_refusals(verdicts, MOD._load_refusal_ledger(tmp_path)) == 1
    assert verdicts[0]["verdict"] == "previously-refused"


def test_assess_does_not_mutate_a_goal_on_the_guardrail_path():
    grants = {"by_scope": {}, "unkeyed": [], "error": None,
              "guardrail_by_scope": {"push": ["guard-1"]}}
    g = _goal("g-1", ["agent", "user"], scope="push")
    before = json.dumps(g, sort_keys=True)
    MOD._assess_user_leg(_cand(g), grants)
    assert json.dumps(g, sort_keys=True) == before


def test_main_reads_the_guardrail_store_and_reports_it_end_to_end(monkeypatch, tmp_path):
    _guardrails(tmp_path, [_gr("guard-1", GR_DECL)])
    goals = [_cand(_goal("g-1", ["agent", "user"], scope="deployment-approval"))]
    grants = {"by_scope": {}, "unkeyed": [], "error": None}
    rc, out = _run_main(monkeypatch, tmp_path, goals, grants, ["--output", "json"])
    assert rc == 0
    doc = json.loads(out)
    assert doc["drop_lane"]["counts"] == {"guardrail-grant": 1}
    assert doc["drop_lane"]["actionable"] == 0
    assert doc["drop_lane"]["verdicts"][0]["guardrails"] == ["guard-1"]
    assert doc["grants"]["guardrail_by_scope"] == {"deployment-approval": ["guard-1"]}
    rc, text = _run_main(monkeypatch, tmp_path, goals, grants, [])
    assert "guardrail-grant" not in text  # the label, not the verdict token, is printed
    assert "a GUARDRAIL declares this scope retired" in text
    assert "guard-1" in text
