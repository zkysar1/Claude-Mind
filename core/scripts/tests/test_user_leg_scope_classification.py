"""Pins the explicit class of every user_leg_scope value ().

user_leg_scope is an exact-membership key (guard-6104). Every recognized value
has ONE explicit class, because the class decides what /open-questions lists
under "Decisions Needed":

  decision-like  the principal's judgment is the deliverable; always listed
                 individually. Members of DECISION_LIKE_SCOPES.
  mechanical     human hands, no judgment (a login, a restart, an account
                 edit); must NOT inflate "Decisions Needed".
  posture        an owner stance already decided; surfacing it re-asks a
                 settled question.

The gate module states the obligation in a comment ("any value added to
VALID_USER_LEG_SCOPES needs a classification decision here"); this file makes
the comment a failing test. EXPECTED_CLASS restates the contract at its current
size (guard-4223): a value added without a class, or a class flipped by
accident, goes red here and the author restates the table on purpose.

The case that can make "classified" and "behaves as classified" disagree is a
mechanical value whose NAME carries a decision word: repo-write-approval holds
"approval", which the free-text heuristic (_DECISION_SCOPE_SUBSTRINGS) reads as
a decision. It is pinned on its own below (guard-7260).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "gates"))

import user_leg_scope as ULS  # noqa: E402

DECISION = "decision-like"

EXPECTED_CLASS = {
    "architecture-decision": DECISION,
    "deployment-approval": DECISION,
    "credential-grant": DECISION,
    "principal-identity": DECISION,
    "human-window": DECISION,
    "pricing-decision": DECISION,
    "product-positioning-decision": DECISION,
    "strategic-direction": DECISION,
    "submission-approval": DECISION,
    "commit": "mechanical",
    "push": "mechanical",
    "data-provision": "mechanical",
    "new-resource": "mechanical",
    "third-party-console-login": "mechanical",
    "workstation-and-network-configuration": "mechanical",
    "user-account-edit": "mechanical",
    "repo-write-approval": "mechanical",
    "standing-stand-down": "posture",
}


def _class_of(scope):
    if scope in ULS.DECISION_LIKE_SCOPES:
        return DECISION
    return ULS.NON_DECISION_SCOPE_CLASS.get(scope)


def test_every_recognized_value_has_exactly_one_class():
    decision = set(ULS.DECISION_LIKE_SCOPES)
    other = set(ULS.NON_DECISION_SCOPE_CLASS)
    assert not (decision & other), f"in both classes: {sorted(decision & other)}"
    unclassified = set(ULS.VALID_USER_LEG_SCOPES) - decision - other
    assert not unclassified, (
        f"recognized value(s) with no class: {sorted(unclassified)}. Put each in "
        f"DECISION_LIKE_SCOPES or NON_DECISION_SCOPE_CLASS (gates/user_leg_scope.py).")
    stray = (decision | other) - set(ULS.VALID_USER_LEG_SCOPES)
    assert not stray, f"classified but not in the vocabulary: {sorted(stray)}"


def test_non_decision_classes_are_the_two_named_ones():
    assert set(ULS.NON_DECISION_SCOPE_CLASS.values()) <= {"mechanical", "posture"}


def test_class_table_matches_the_module_value_by_value():
    got = {s: _class_of(s) for s in ULS.VALID_USER_LEG_SCOPES}
    assert got == EXPECTED_CLASS


def test_ssot_copy_holds_exactly_the_classified_values():
    import aspirations
    assert set(aspirations.VALID_USER_LEG_SCOPES) == set(EXPECTED_CLASS)


@pytest.mark.parametrize("scope,cls", sorted(EXPECTED_CLASS.items()))
def test_is_decision_like_follows_the_class_for_every_value(scope, cls):
    assert ULS.is_decision_like(user_leg_scope=scope, title="Apply: x") is (cls == DECISION)


def test_recognized_mechanical_value_naming_approval_is_not_promoted_by_the_word():
    assert "approval" in "repo-write-approval"
    assert ULS.is_decision_like(user_leg_scope="repo-write-approval", title="Apply: x") is False


def test_free_text_scope_outside_the_vocabulary_still_reads_by_substring():
    for free in ("values-tradeoff-decision",
                 "restart-timing-approval-for-live-agent",
                 "permission-grant-only"):
        assert free not in ULS.VALID_USER_LEG_SCOPES
        assert ULS.is_decision_like(user_leg_scope=free, title="Apply: x") is True, free
    assert ULS.is_decision_like(user_leg_scope="some-other-free-text", title="Apply: x") is False


def test_a_decision_title_still_marks_a_mechanical_scoped_goal():
    assert ULS.is_decision_like(user_leg_scope="repo-write-approval", title="Decide: whether to") is True


def test_blank_scope_falls_back_to_the_title_only():
    assert ULS.is_decision_like(user_leg_scope=None, title="Apply: x") is False
    assert ULS.is_decision_like(user_leg_scope="", title="Decide: x") is True


def test_the_blank_scope_warning_names_the_vocabulary_and_only_the_decision_like_hint():
    out = ULS.evaluate(goal_id="g-test-1", participants=["agent", "user"], user_leg_scope=None)
    assert out["warned"] is True
    msg = out["message"]
    assert "workstation-and-network-configuration" in msg
    hint = msg.split("(decision-like:", 1)[1]
    assert "pricing-decision" in hint and "strategic-direction" in hint
    assert "repo-write-approval" not in hint and "standing-stand-down" not in hint
