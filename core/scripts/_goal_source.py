"""Goal-source inference () — single source of truth.

PARITY: imported by BOTH
  - core/scripts/aspirations.py            (fallback / direct-python path)
  - mind_api/src/endpoints/aspirations_write.py  (daemon hot path)
  - core/scripts/backfill-goal-source.py   (one-shot backfill)
If a new entry point files goals, import apply_default here — do NOT
duplicate the inference logic. Drift between the two write paths leaves
some goals with `goal_source` populated and others null, breaking the
framework-vs-domain attribution US-06 depends on.

The prefix→source mapping below is mirrored in
core/config/conventions/goal-schemas.md "Auto-derivation from origin_signal".
That table is the canonical reader-facing reference; keep the two locked.
"""
from __future__ import annotations

import _owner_approval
import _owner_prompt

VALID_GOAL_SOURCES = frozenset({
    "user", "agent-self", "recurring-cycle",
    "cycle-detector", "forge-skill",
})
# NOT a member, deliberately: "chat-originated". The chat-goal lane
# (core/config/chat-goal-protocol-digest.md) originally prescribed it as a
# goal_source, which is a category error this set is the SSOT for --
# goal_source answers WHO INITIATED (a chat request is initiated by the user),
# while "chat-originated" answers WHICH LANE FILED IT. Overloading the WHO
# vocabulary with a HOW value would have made every user-sourced consumer
# (drift denominators, US-06 attribution) blind to chat work. The lane
# discriminator lives in origin_signal as the sanctioned "chat-goal:" prefix
# below, which infers back to "user" -- so the goal is countable AS a lane and
# still classified correctly AS user-initiated. (, 2026-08-26.)


def infer(origin_signal):
    """Map an `origin_signal` value to a `goal_source` enum value, or None
    when the signal does not map cleanly. None contributions are excluded
    from drift denominators (not penalized).
    """
    if not origin_signal or not isinstance(origin_signal, str):
        return None
    sig = origin_signal.strip()
    if (sig == "user_directive"
            or sig.startswith("pending_question:")
            or sig.startswith("user-directed:")
            or sig.startswith("user_directed:")
            # chat-goal lane (): a substantive assistant-mode request
            # filed as a goal record. User-initiated, so it infers "user" like
            # its siblings; the prefix is what makes the LANE countable without
            # a second vocabulary. Keep locked with ALLOWED_PREFIXES.
            or sig.startswith("chat-goal:")):
        return "user"
    if sig.startswith("recurring_cadence:") or sig.startswith("recurring:"):
        return "recurring-cycle"
    if sig.startswith(("failing_test:", "resolved_hypothesis:",
                       "low_confidence_node:", "drift_detected:", "monitor:",
                       # automated detection-driven filers () — kept
                       # locked with ALLOWED_PREFIXES in gates/origin_signal.py
                       "alert-email:", "routing-mismatch:",
                       "routing-either-resolve:", "insight_trigger:",
                       # second reconciliation () — same lane, found
                       # by diffing prescribed SKILL.md literals against
                       # ALLOWED_PREFIXES; both are automated sweeps
                       "skill-discovery-audit:", "blocker_pattern:",
                       #  — S3 per-key churn alarm auto-Investigate
                       "s3-churn:",
                       # third reconciliation () — unit-economics-readout.py
                       # threshold-move auto-file; without it the Layer-D rewrite
                       # made this automated filer infer as "agent-self", i.e.
                       # misattributed rather than null
                       "unit-economics-move:",
                       # fourth reconciliation () - s3_churn_alarm.py
                       # per-hot-key breach auto-file; the DOMAIN suite pins this
                       # pair, check-origin-signal-drift.py cannot (markdown-only)
                       "s3-churn:",
                       # fifth reconciliation () - the generic lane
                       # prefix for automated detectors, `monitor:`-shaped:
                       # detector:<name>[:<discriminator>] (rb_undiagnosed_cluster.py
                       # and a domain reconcile script); locked with ALLOWED_PREFIXES
                       "detector:",
                       # what a finished goal left open (residual:<parent-goal-id>);
                       # locked with ALLOWED_PREFIXES
                       "residual:")):
        return "cycle-detector"
    if sig == "idle_fallback" or sig.startswith((
            "decomposition:", "parent_aspiration:", "unblock:",
            "investigate:", "investigation:",
            "idea:", "maintain:",
            "apply:", "brief:",
            "board_post:",
            # P4 (2026-11-29): a peer's Review Gate ask, filed by board_triage
            # from a typed review-request post; locked with ALLOWED_PREFIXES
            "review_request:",
            # : replacement-of-completed lane (complete-review) —
            # self-generated by construction; locked with ALLOWED_PREFIXES
            "successor:",
            # fresh-eyes program-review proposals (agent's own review cadence)
            "program-change-proposal:")):
        return "agent-self"
    return None


def apply_default(goal):
    """Mutate `goal` in place: set goal_source from origin_signal when absent.

    Explicit caller value always wins; this only fills None / missing keys.
    No-ops when origin_signal does not map.
    """
    if "goal_source" not in goal or goal.get("goal_source") is None:
        inferred = infer(goal.get("origin_signal"))
        if inferred is not None:
            goal["goal_source"] = inferred


# Owner-ask provenance (P7: observed from 2026-11-30, enforced from 2026-12-01). An owner
# head in origin_signal (infer() == "user") is a label the filer chose: any loop can write
# user_directive. The add path stamps what IT saw at filing, BEFORE intake routing, and
# routing parks a `none` filing as a candidate (gates/intake_route.py):
#   interactive   the filing session's binding mode is assistant or reader, and that
#                 binding is the filing agent's (_session_binding.binding_mode). It says a
#                 person was there, not that they asked: `quotes_owner` says whether the goal
#                 quotes what the owner typed in that session (_owner_prompt.quotes_any), and
#                 routing reads that (2026-12-26: 278 of 278 such labels in 72 h were taken
#                 as the owner's ask; 7 of 34 read by hand pointed to one)
#   user_context  a world filing with no agent behind it, the owner's own context
#                 (gates.origin_signal.world_user_context, the predicate routing reads)
#   cited         no such session, but owner_cites names a record that proves the ask
#                 (_owner_cite.verified: a goal the owner filed on the same aspiration,
#                 a live booking for its own aspiration, a directive the drain claimed)
#   question      a pending_question: goal, which is an agent asking the owner
#   none          nothing above backs the owner label
# One more kind is written by inherit_owner_ask, on a goal of any head:
#   inherited     it holds a piece of what the owner asked for: it was filed as a part or a
#                 leftover of a goal they asked for (gates/intake_route.py, which commits it),
#                 or such a goal closed and left its rest with it (gates/residual_work.hand_over)
# The stamp's `reason` says which route decided and, for `none`, why each one failed.
# The stamp is the add path's alone: a caller-supplied owner_ask_provenance is dropped,
# update-goal refuses to write it, and after filing an owner head enters origin_signal
# only from an interactive session (owner_field_refusal, guard_goals_rewrite).
# owner_approval () is gated the same way, by who WRITES it and not by the board
# record it points at: update-goal accepts it from an interactive session, or with a prompt
# cite proving the owner's own message in the writing session (_owner_approval.write_refusal);
# add-goal drops a caller's value and a whole-aspiration rewrite keeps the stored one.
INTERACTIVE_MODES = ("assistant", "reader")
INHERITED = "inherited"


def owner_ask_provenance(goal, session_mode, cite_check=None, user_context=False,
                         session_dir=None):
    """The provenance stamp for an owner-labelled goal, or None for any other goal.

    `user_context` is the owner's own context exactly as intake routing reads it, and
    `cite_check(goal)` answers whether owner_cites proves the ask (_owner_cite.check, a
    (proves, why) pair; a bare bool reads as one with no why); the check runs only when
    neither an interactive session nor that context decided. `session_dir` is the filing
    session's directory when it is bound to the filing agent, where an interactive session's
    owner prompts are logged. The stamp's `reason` says
    which route decided and, for `none`, why each route failed."""
    sig = str(goal.get("origin_signal") or "").strip()
    if infer(sig) != "user":
        return None
    mode = (session_mode or "").strip() or None
    if sig.startswith("pending_question:"):
        kind, reason = "question", "a pending_question: goal, an agent asking the owner"
    elif mode in INTERACTIVE_MODES:
        kind, reason = "interactive", f"filed from an interactive session ({mode} mode) bound to the filing agent"
    elif user_context:
        kind, reason = "user_context", "a world filing with no agent behind it, the owner's own context"
    else:
        cited, why = _cite_result(goal, cite_check)
        if cited:
            kind, reason = "cited", why or "owner_cites proves the ask"
        else:
            kind = "none"
            reason = (f"nothing backs the owner label: no interactive session (mode "
                      f"{mode or 'not seen'}), not the owner's own context, "
                      f"{why or 'owner_cites does not prove the ask'}")
    stamp = {"kind": kind, "session_mode": mode, "reason": _bounded(reason)}
    if kind == "interactive":
        stamp["quotes_owner"] = _owner_prompt.quotes_any(session_dir, goal)
    return stamp


def owner_label_unproven(prov) -> bool:
    """True when a stamp says nothing showed that the owner asked: kind none, or an interactive
    session's goal that quotes nothing the owner typed there. A goal with no stamp, and an
    interactive stamp from before 2026-12-26, which never looked, are not unproven."""
    return isinstance(prov, dict) and (prov.get("kind") == "none"
                                       or prov.get("quotes_owner") is False)


def owner_asked(goal) -> bool:
    """The owner asked for this goal, or for a piece of work it holds: an inherited mark, or an owner
    head that no stamp calls unproven. A goal filed before the stamps has none and counts. A
    pending_question: is an agent asking."""
    prov = goal.get("owner_ask_provenance")
    if isinstance(prov, dict) and prov.get("kind") == INHERITED:
        return True
    head = str(goal.get("origin_signal") or "").strip()
    return (infer(head) == "user" and not head.startswith("pending_question:")
            and not owner_label_unproven(prov))


def inherit_owner_ask(goal, parent, how):
    """Mark `goal` when `parent`, whose work it holds, is something the owner asked for. A marked
    goal passes the mark on in its turn, so it follows the rest of the ask from goal to goal."""
    if owner_asked(parent) and not owner_asked(goal):
        goal["owner_ask_provenance"] = {
            "kind": INHERITED, "reason": _bounded(f"{how} {parent.get('id')}, which the owner asked for")}


#: a stamp's reason is read by people, and it quotes the filer's own cite text
REASON_MAX_CHARS = 600


def _bounded(text) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= REASON_MAX_CHARS else t[:REASON_MAX_CHARS - 3] + "..."


def _cite_result(goal, cite_check):
    """(proves, why) for the goal's owner_cites under cite_check."""
    if not str(goal.get("owner_cites") or "").strip():
        return False, "owner_cites is empty"
    if cite_check is None:
        return False, "no cite check on this path"
    res = cite_check(goal)
    if isinstance(res, tuple):
        return bool(res[0]), str(res[1] or "") if len(res) > 1 else ""
    return bool(res), ""


def apply_owner_provenance(goal, session_mode, cite_check=None, user_context=False,
                           session_dir=None):
    """Mutate `goal`: stamp owner_ask_provenance on an owner-labelled goal and drop
    any value the caller supplied, so the stamp is never self-asserted. An owner_approval
    the caller supplied goes too: an approval is set on a goal that exists (update-goal)."""
    goal.pop("owner_ask_provenance", None)
    goal.pop(_owner_approval.FIELD, None)
    prov = owner_ask_provenance(goal, session_mode, cite_check, user_context, session_dir)
    if prov is not None:
        goal["owner_ask_provenance"] = prov


def owner_field_refusal(field, value, session_mode, prev=None, session_dir=None, now=None):
    """Why update-goal may not write `field` = `value`, or None. Both update-goal twins
    (aspirations_write.update_goal, aspirations.cmd_update_goal) call it before the lock,
    with no `prev`. guard_goals_rewrite passes the stored origin_signal as `prev`: an
    owner head may then be retyped as another of its own class from any session.
    `session_dir` (the writing session's directory when it is bound to the writing agent)
    and `now` serve owner_approval's prompt cite and are read for no other field."""
    if field == "owner_ask_provenance":
        return ("owner_ask_provenance is the add path's reading of what it saw at filing; "
                "update-goal never writes it (P7)")
    if field == _owner_approval.FIELD:
        return _owner_approval.write_refusal(
            value, (session_mode or "").strip() in INTERACTIVE_MODES, session_dir, now)
    if (field == "origin_signal" and infer(value) == "user"
            and (session_mode or "").strip() not in INTERACTIVE_MODES
            and not _same_owner_class(prev, value)):
        return ("an owner head (user_directive, user_directed:, user-directed:, chat-goal:, "
                "pending_question:) enters origin_signal after filing only from an "
                "interactive session; from anywhere else, file a new goal whose owner_cites "
                "proves the owner's ask (P7)")
    return None


def _same_owner_class(prev, value) -> bool:
    """prev and value are both owner heads, and both or neither a pending_question:."""
    p, v = str(prev or "").strip(), str(value or "").strip()
    return (infer(p) == "user"
            and p.startswith("pending_question:") == v.startswith("pending_question:"))


#: what a whole-aspiration rewrite may set on a goal stored as a candidate: the tier, or a
#: close. Every other status is a promotion, and a promotion names its promoter (P5).
CANDIDATE_REWRITE_EXITS = ("candidate", "completed", "skipped", "expired", "superseded")


def guard_goals_rewrite(queue_goals, new_goals, session_mode):
    """A whole-aspiration 'goals' rewrite is an edit path too. Each goal already on the
    queue keeps its stored stamp and its stored owner_approval, a new goal keeps none of
    its own (add-goal routing stamps the first; update-goal sets the second), an existing
    goal moves into an owner head only from an interactive
    session (or from another owner head of its class), and a candidate never leaves the
    tier for an open status. Mutates new_goals; returns why the rewrite is refused, or
    None. Both update-aspiration twins call it inside the lock, before routing a new goal."""
    stored = {g.get("id"): g for g in queue_goals or []
              if isinstance(g, dict) and g.get("id")}
    for g in new_goals or []:
        if not isinstance(g, dict):
            continue
        prev = stored.get(g.get("id"))
        g.pop("owner_ask_provenance", None)
        g.pop(_owner_approval.FIELD, None)
        if prev is None:
            continue
        if "owner_ask_provenance" in prev:
            g["owner_ask_provenance"] = prev["owner_ask_provenance"]
        if _owner_approval.FIELD in prev:
            g[_owner_approval.FIELD] = prev[_owner_approval.FIELD]
        if g.get("origin_signal") != prev.get("origin_signal"):
            why = owner_field_refusal("origin_signal", g.get("origin_signal"), session_mode,
                                      prev=prev.get("origin_signal"))
            if why:
                return f"{g.get('id')}: {why}"
        if prev.get("status") == "candidate" and g.get("status") not in CANDIDATE_REWRITE_EXITS:
            return (f"{g.get('id')}: a goals rewrite never moves a candidate to "
                    f"{g.get('status')!r}; it leaves the tier through update-goal's status "
                    f"write, which names its promoter (P5), or through a groom verdict")
    return None
