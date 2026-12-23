""" — the user-goals lane must honor deliberate user routing.

Pins the fix: cmd_user_goals used to flag ANY participants==["user"] goal whose
title carried an agent-action keyword (or whose skill existed), never reading
origin_signal — so an owner-directed goal (user_directive / user-directed) got
flagged for a participants:["agent"] rewrite every iteration fleet-wide, while
the sibling audit (audit-user-to-agent.py) declined the same goals.

The SSOT predicate lives in core/scripts/_deliberate_user_routing.py and is
imported by BOTH consumers. A test that pins the shared module directly proves
the definition is shared; a test that pins cmd_user_goals proves the lane honors
it. Outcome 3 is the pair:
  - a user-directed participants ["user"] goal with a keyword title yields NO
    reclassifiable flag and is REPORTED under deliberate_kept;
  - the SAME goal without the origin_signal IS still flagged.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

# The SSOT module (shared definition — outcome 2).
import _deliberate_user_routing as dur  # noqa: E402

# The consumer under test (precheck-eval, loaded by path like its sibling tests).
spec = importlib.util.spec_from_file_location(
    "precheck_eval_user_goals", SCRIPT_DIR / "precheck-eval.py")
pe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pe)

APPLY = SimpleNamespace(apply=True)
DRY = SimpleNamespace(apply=False)


# ── helpers ───────────────────────────────────────────────────────────────────

def _asp(goals, asp_id="asp-901", source="world", status="active"):
    return {"id": asp_id, "source": source, "status": status, "goals": goals}


def _goal(gid, title, status="pending", participants=None, **kw):
    g = {"id": gid, "title": title, "status": status, **kw}
    g["participants"] = participants if participants is not None else ["user"]
    return g


def _compact(goals):
    return {"aspirations": [_asp(goals)]}


def _run(goals):
    """Invoke cmd_user_goals and return its result dict.

    config is unused by cmd_user_goals; DRY carries the (unused) apply flag.
    """
    return pe.cmd_user_goals(DRY, None, _compact(goals))


# ── shared SSOT predicate (outcome 2) ─────────────────────────────────────────

def test_ssot_predicate_both_prefixes_and_misses():
    # Both deliberate prefixes fire.
    assert dur.is_deliberate_user_goal(
        {"origin_signal": "user_directive:ask-for-X"}) is True
    assert dur.is_deliberate_user_goal(
        {"origin_signal": "user-directed:owner-chat"}) is True
    # Normalization: leading/trailing whitespace + case.
    assert dur.is_deliberate_user_goal(
        {"origin_signal": "  User_Directive:whatever  "}) is True
    # Non-deliberate origins miss (the safe direction).
    assert dur.is_deliberate_user_goal(
        {"origin_signal": "maintain:precheck-eval-user-goals"}) is False
    # Missing / empty / non-string origin_signal miss.
    assert dur.is_deliberate_user_goal({}) is False
    assert dur.is_deliberate_user_goal({"origin_signal": ""}) is False
    assert dur.is_deliberate_user_goal({"origin_signal": None}) is False
    assert dur.is_deliberate_user_goal({"origin_signal": 42}) is False


def test_both_consumers_import_the_shared_predicate():
    """Outcome 2: ONE definition, two consumers — no reimplementation."""
    assert pe.is_deliberate_user_goal is dur.is_deliberate_user_goal

    audit_spec = importlib.util.spec_from_file_location(
        "audit_user_to_agent_probe", SCRIPT_DIR / "audit-user-to-agent.py")
    audit = importlib.util.module_from_spec(audit_spec)
    audit_spec.loader.exec_module(audit)
    assert audit.is_deliberate_user_goal is dur.is_deliberate_user_goal

    # No startswith literal of the predicate survives in either consumer.
    for path in (SCRIPT_DIR / "precheck-eval.py", SCRIPT_DIR / "audit-user-to-agent.py"):
        text = path.read_text(encoding="utf-8")
        assert 'startswith(\n                ("user_directive"' not in text
        assert '"user_directive", "user-directed")' not in text


# ── the lane honors it (outcome 3) ────────────────────────────────────────────

def test_user_directed_goal_with_keyword_title_is_not_flagged():
    goal = _goal(
        "g-user-directed", "deploy the new service",
        origin_signal="user_directive:ask-for-deployment")
    res = _run([goal])

    # NOT flagged for reclassification.
    assert res["flags"] == []
    assert res["candidates"] == []
    # Reported under the separate key — never a silent skip.
    kept = res["deliberate_kept"]
    assert len(kept) == 1
    assert kept[0]["goal_id"] == "g-user-directed"
    assert kept[0]["would_have_flagged"].startswith(
        "title contains agent-action keyword 'deploy'")
    assert "owner" in kept[0]["kept_reason"] or "user-directed" in kept[0]["kept_reason"]
    # Summary names the owner-kept report.
    assert "owner-kept" in res["summary"]


def test_user_directed_hyphen_prefix_also_honored():
    goal = _goal(
        "g-hyphen", "run the migration",
        origin_signal="user-directed:owner-chat")
    res = _run([goal])
    assert res["flags"] == []
    assert res["candidates"] == []
    assert len(res["deliberate_kept"]) == 1


def test_same_goal_without_origin_signal_still_flagged():
    """The control: strip the origin_signal, the flag returns."""
    goal = _goal("g-no-signal", "deploy the new service")
    res = _run([goal])
    assert res["flags"] == ["reclassifiable_user_goals"]
    assert len(res["candidates"]) == 1
    assert res["candidates"][0]["goal_id"] == "g-no-signal"
    assert res["candidates"][0]["reclassify_reason"].startswith(
        "title contains agent-action keyword 'deploy'")
    assert res["deliberate_kept"] == []
    assert "owner-kept" not in res["summary"]


def test_mixed_queue_flags_only_the_non_deliberate():
    deliberate = _goal(
        "g-keep", "deploy the new service",
        origin_signal="user_directive:ask-for-deployment")
    ordinary = _goal("g-flag", "commit the fix")
    res = _run([deliberate, ordinary])
    assert res["flags"] == ["reclassifiable_user_goals"]
    assert [c["goal_id"] for c in res["candidates"]] == ["g-flag"]
    assert [k["goal_id"] for k in res["deliberate_kept"]] == ["g-keep"]


def test_deliberate_clean_goal_is_not_reported():
    """A deliberate goal that would NOT have matched produces no kept entry."""
    goal = _goal(
        "g-clean", "ponder the philosophy",
        origin_signal="user_directive:discuss")
    res = _run([goal])
    assert res["flags"] == []
    assert res["candidates"] == []
    assert res["deliberate_kept"] == []


def test_skill_path_deliberate_goal_is_kept():
    """The skill-exists reason is also suppressed for deliberate goals."""
    goal = _goal(
        "g-skill", "do something",
        origin_signal="user_directive:ask", skill="respond")
    res = _run([goal])
    # If .claude/skills/respond/SKILL.md exists this is a skill-match; if not,
    # no reason fires. Either way a deliberate goal is never a candidate.
    assert res["flags"] == []
    assert res["candidates"] == []
    if res["deliberate_kept"]:
        assert res["deliberate_kept"][0]["would_have_flagged"].startswith("skill '")


def test_participants_agent_user_goal_untouched():
    """Collaborative goals are an eligibility filter, not a lane firing."""
    goal = _goal(
        "g-collab", "deploy the new service",
        participants=["agent", "user"], origin_signal="user_directive:ask")
    res = _run([goal])
    assert res["flags"] == []
    assert res["candidates"] == []
    assert res["deliberate_kept"] == []