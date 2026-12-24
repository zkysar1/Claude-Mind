"""User-leg-scope advisory — daemon-safe extraction (PR 7c/5).

Emits a WARN when a goal's participants include 'user' but user_leg_scope
is absent. Warn-not-block: legacy goals keep moving; the field is
backfillable via `aspirations-update-goal.sh <id> user_leg_scope <scope>`.

Single source of truth for the check — used by the daemon's add_goal
(single goal), add (aspiration with embedded goals) and update_goal (when
participants is updated), and by aspirations.py cmd_update_goal.

Public API:
    evaluate(*, goal_id, participants, user_leg_scope,
             valid_scopes=VALID_USER_LEG_SCOPES) -> dict
    is_decision_like(*, user_leg_scope=None, title="") -> bool

Return shape:
    {
      "warned": bool,
      "message": str | None,
      "participants_include_user": bool,
    }

Caller emits `message` to stderr / wherever appropriate. No telemetry —
the legacy inline helper had none.

Daemon safety: pure function, no I/O, no env reads.
"""
from __future__ import annotations

from typing import Iterable, Optional


# Canonical set — duplicated from aspirations.py for the standalone module.
# If the set changes, both copies must update, and a parity test DOES enforce
# it: tests/test_allowlist_parity_batch3.py::test_2b_user_leg_scopes_equal
# asserts EQUALITY against the aspirations.py SSOT, so editing one copy alone
# reddens the suite. (This comment read "a parity test could enforce" until
# 2026-09-07; the test has existed for some time and the stale wording had
# already caused one agent to file a false "parity check is MISSING" claim,
# caught by a grep before filing — .)
VALID_USER_LEG_SCOPES = frozenset({
    "commit", "push", "deployment-approval",
    "architecture-decision", "credential-grant",
    "data-provision", "new-resource",
    # An act the principal must perform AS A LEGAL OR CREDENTIALED PERSON:
    # signature, certification, attestation, or a filing made under their
    # identity. Added 2026-08-28 (zeta,  / ) because two
    # genuinely-human goals were unclassifiable: an unsigned counterparty
    # agreement and an OASIS+ SDVOSB submission asserting the principal's
    # certification. `data-provision` was the nearest fit and is FALSE for
    # both — the user is not supplying data to the agent, they are being the
    # legal person. grant-010 retains exactly this class.
    "principal-identity",
    # A quiesced or scheduled WINDOW only the principal can open (fleet
    # stop/kill/start, or being at the terminal). Added 2026-09-07 (alpha,
    # ). Registers the token defer_scope.py's DEFER_SCOPES
    # ALREADY carried for this exact shape rather than minting a synonym; see
    # the SSOT copy in aspirations.py for the full rationale and blast radius.
    "human-window",
    # Human legs of a business-operations world that none of the values above
    # names. Added 2026-12-08 (alpha, ). Each value's class is set
    # below (DECISION_LIKE_SCOPES / NON_DECISION_SCOPE_CLASS); the evidence, and
    # the one candidate rejected, are in
    # core/config/rationale/user-leg-scope-verdict-split.md.
    "pricing-decision", "product-positioning-decision",
    "strategic-direction", "submission-approval",
    "third-party-console-login", "workstation-and-network-configuration",
    "user-account-edit", "repo-write-approval", "standing-stand-down",
})

# Scopes where the user's JUDGMENT is the deliverable (approval, architectural
# choice, credential grant). Goals with these scopes MUST surface individually
# in /open-questions "Decisions Needed" — never compressed or collapsed
# (2026-08-04 incident: , architecture-decision, was folded into a
# collapsed reviewer bucket and the user found out later).
# SYNC OBLIGATION: any value added to VALID_USER_LEG_SCOPES above needs a
# classification decision here — decision-like or not. Keep the two sets in
# the same file precisely so that decision cannot be skipped silently.
DECISION_LIKE_SCOPES = frozenset({
    "architecture-decision",
    "deployment-approval",
    "credential-grant",
    # SYNC OBLIGATION discharged for "principal-identity": decision-like YES.
    # The principal's own person/judgment IS the deliverable, so it must
    # surface individually in /open-questions. Note it does NOT match
    # _DECISION_SCOPE_SUBSTRINGS ("decision"/"approval"/"grant"), so this
    # explicit membership is load-bearing, not belt-and-braces.
    "principal-identity",
    # SYNC OBLIGATION discharged for "human-window": decision-like YES.
    # The literal criterion above is "the user's JUDGMENT is the deliverable",
    # and a window request sits at the edge of it — what the principal supplies
    # is their TIME and presence. It is admitted anyway because the judgment IS
    # WHEN, and because the failure this set exists to prevent is precisely a
    # human-gated goal folded into a collapsed bucket where "the user found out
    # later" (the 2026-08-04  incident): a quiet window blocks the
    # whole fleet while it waits, so it must surface individually. Like
    # principal-identity it does NOT match _DECISION_SCOPE_SUBSTRINGS
    # ("decision"/"approval"/"grant"), so this membership is load-bearing.
    # Reversible in one line if /open-questions proves noisier for it.
    "human-window",
    # SYNC OBLIGATION discharged for the 2026-12-08 extension (): the
    # principal's own judgment is the deliverable for these four, so each
    # surfaces individually. "strategic-direction" matches none of
    # _DECISION_SCOPE_SUBSTRINGS, so its membership here is load-bearing.
    "pricing-decision", "product-positioning-decision",
    "strategic-direction", "submission-approval",
})

# The other half of the SYNC OBLIGATION: every recognized scope NOT above, with
# the reason it is not decision-like. "mechanical" = human hands, no judgment
# (a login, a restart, an account edit): it must NOT inflate "Decisions Needed".
# "posture" = an owner stance already decided, so surfacing it re-asks a settled
# question. tests/test_user_leg_scope_classification.py fails unless
# DECISION_LIKE_SCOPES and these keys partition VALID_USER_LEG_SCOPES exactly,
# so a value cannot land without this call. Reasons per value:
# core/config/rationale/user-leg-scope-verdict-split.md.
NON_DECISION_SCOPE_CLASS = {
    "commit": "mechanical", "push": "mechanical",
    "data-provision": "mechanical", "new-resource": "mechanical",
    "third-party-console-login": "mechanical",
    "workstation-and-network-configuration": "mechanical",
    "user-account-edit": "mechanical",
    "repo-write-approval": "mechanical",
    "standing-stand-down": "posture",
}

# Title prefixes that imply a decision even when user_leg_scope is unset —
# fallback classification for the unscoped majority (21 of 39 open
# user-participant goals measured 2026-08-04).
DECISION_TITLE_PREFIXES = (
    "Decide:",
    "Decide ",
    "USER DIRECTIVE:",
    "USER:",
    "PARKED tracker:",
)

# Free-text substrings that mark a NON-vocabulary scope as decision-like.
# Historical records carry free-text scopes ("values-tradeoff-decision",
# "restart-timing-approval-for-live-agent", "resource-allocation-decision-
# on-user-hardware") that predate vocabulary validation. Over-surfacing is
# the safe direction: a false positive costs the user one glance; a false
# negative hides a decision they owe.
_DECISION_SCOPE_SUBSTRINGS = ("decision", "approval", "grant")


def is_decision_like(*, user_leg_scope=None, title: str = "") -> bool:
    """Whether a goal belongs in /open-questions "Decisions Needed" (Bucket A).

    True when the scope is a decision-like vocabulary value, when a
    free-text scope reads as a decision, or when the title's framing
    implies one. Pure function, no I/O.
    """
    if user_leg_scope:
        if user_leg_scope in DECISION_LIKE_SCOPES:
            return True
        # A recognized value was classified explicitly (NON_DECISION_SCOPE_CLASS),
        # so the free-text heuristic is for values OUTSIDE the vocabulary only:
        # without this the mechanical "repo-write-approval" reads as a decision
        # on the word "approval".
        if user_leg_scope not in VALID_USER_LEG_SCOPES:
            low = str(user_leg_scope).lower()
            if any(s in low for s in _DECISION_SCOPE_SUBSTRINGS):
                return True
    return any(title.startswith(p) for p in DECISION_TITLE_PREFIXES)


def evaluate(*, goal_id: str,
             participants,
             user_leg_scope: Optional[str],
             valid_scopes: Iterable[str] = VALID_USER_LEG_SCOPES) -> dict:
    """Run the advisory. See module docstring.

    Args:
        goal_id: Goal identifier (for the warning text).
        participants: List from the goal record. Non-list inputs are
            treated as "no user participant" (no warning).
        user_leg_scope: The scope value, or None / "".
        valid_scopes: Iterable of scope strings shown in the warning to
            help the user pick a value.
    """
    user_present = isinstance(participants, list) and "user" in participants
    if not user_present:
        return {
            "warned": False,
            "message": None,
            "participants_include_user": False,
        }
    if user_leg_scope:
        return {
            "warned": False,
            "message": None,
            "participants_include_user": True,
        }
    # The decision-like hint must respect the caller's valid_scopes override —
    # test_custom_valid_scopes pins that default scopes never leak into a
    # customized warning. Intersect; omit the hint when nothing survives.
    decision_hint = sorted(DECISION_LIKE_SCOPES & set(valid_scopes))
    hint = f" (decision-like: {decision_hint})" if decision_hint else ""
    return {
        "warned": True,
        "message": (
            f"[aspirations] WARN: goal {goal_id} has participants including 'user' but no "
            f"user_leg_scope set. Standing-grant matching will fall back to prose recognition, "
            f"and /open-questions will render this goal in the collapsed 'Reviewer / Improvement "
            f"Work' bucket — if the user must DECIDE something here, it will not be surfaced "
            f"individually. Set user_leg_scope to one of {sorted(valid_scopes)}{hint}."
        ),
        "participants_include_user": True,
    }
