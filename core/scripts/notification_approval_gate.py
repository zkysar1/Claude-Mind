#!/usr/bin/env python3
"""notification_approval_gate.py -- the owner-ask half of notify-user Step 1.5, as code ().

WHY IT EXISTS. Step 1.5 of the notify-user skill refuses a notification that asks the owner for
something the fleet can do itself. It is prose an agent has to remember to run, not code a send
passes through: its gate id holds 81 firing rows since 2026-08-17 (153 since 2026-07-27: 151 `noop`,
2 `pass`), while the outreach ledger holds 815 sends with rc 0 in the categories it applies to over
the same days (two counts, not a coverage rate; measured 2026-11-23). On 2026-11-23 two notices went
out that asked the owner to permit a sudo shim for a billed run's guard units (category `blocker`)
and to allow a merge command or to merge a pull request (category `decision-needed`). grant-036
(world/conventions/capability-routing.md) says that none of these routes to the owner, and the
owner's reply was that they do not want to be bothered like this again. The merge notice did meet
Step 1.5: a `noop` row bearing the hash of its subject sits 10 seconds before the send, because its
words were not in the list. The sudo notice did not: a `blocker` is exempt from the list by
construction, and no row carries its subject's hash. This module is the same check, in the one
place every send passes.

WHAT IS ENFORCED, AND WHAT IS NOT. Only OWNER_ASK_PATTERNS: the asks grant-036 retires. Step 1.5's
broad list (explicit approval language and the narrative framings) stays prose. Replayed over the
7,497 rows of the outreach ledger (subject plus the first 400 characters of each body) it fires on 3
(0.04%); 2 of the 3 are narration (a notice saying "no approval needed", a quoted self-description
bullet), which predicate-fp-measure.sh scores "unshippable" (66.7% of the classified fires), so
enforcing it here would refuse mail the owner wants. OWNER_ASK_PATTERNS fires on 1 of those 7,497
rows (the 2026-11-23 notice) and on 3 of the 1,543 posts of the decisions channel (the three that
ask the owner for these things); all 4 read as genuine asks, scored "clean" (0 false positives).
Both sets are small: read them as a bound on how often the phrases occur in mail, not as a rate of
wrongly refused mail.

THE GATE HAS TWO LEGS, AS STEP 1.5 DOES. A phrase of OWNER_ASK_PATTERNS must appear in the subject
or body (lower-cased), and capability-gate.py, run on that same text, must answer `would_block`:
the capability register lists the subject matter as something the fleet can do. A phrase with no
register match is a human decision and passes. Categories `completion` and `user-digest` are exempt
because they QUOTE text their sender did not write (a digest quotes goal descriptions verbatim, a
completion report names remaining manual steps); a refusal there would wedge the lane on a quotation.
`blocker` is NOT exempt here, although it is exempt from Step 1.5's broad list.

THREE VERDICTS, NEVER TWO (guard-5287). allow / refuse / unavailable. When the capability gate
cannot produce a verdict, or this module raises, the verdict is `unavailable` and the caller sends
unchecked after a loud WARN and a `fail_open` firing row (guard-142, guard-3737): a broken gate must
never take notification down, and must never read as a refusal. A refusal is exit 9.

SEAM. One: notify_dispatch.py, in-process, AFTER the routing gate. Whatever the routing gate
suppresses never reaches the owner and is already re-routed to the board, so refusing it here would
only discard that copy. The gate runs under --dry-run too (the verdict is the point of a dry run)
and a dry run records nothing. It logs under the id Step 1.5 has always used
(core/config/gates.yaml: notify-user-approval-gate); the capability gate it calls logs its own row.

KNOWN LIMITS, stated so a clean verdict is not over-read. The match is lexical: an ask in other
words passes, and the owner's reply is the only complete detector. A false positive is fixed by
correcting the pattern list, not by an override: a bypass that takes a sentence of justification is
the thing the rule forbids. Agents use merge requests freely between themselves (11 distinct board
messages hold "please merge", all addressed to a peer, 5 of them "please merge nothing", a freeze
request, which is why the bare phrase is not in the list); none reached the owner's mail in the
ledger, but an email that relays "please merge pr 12" would be refused. A send that does not pass
through the dispatcher is not seen. The register leg is keyword-broad: `would_block` says the register holds a
row whose words the text carries, not that it covers this exact ask.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

GATE_ID = "notify-user-approval-gate"
SURFACE = "notify_dispatch.py"
REFUSAL_RC = 9
RULE_REF = "grant-036"
CAPABILITY_GATE = Path(__file__).resolve().parent / "capability-gate.py"
CAPABILITY_TIMEOUT_S = 60

# Categories whose text quotes words their sender did not write. Never add `reply` or `blocker`:
# a reply is the one shape the routing gate always sends (guard-4722), and the 2026-11-23 sudo
# notice was a blocker.
QUOTING_CATEGORIES = frozenset({"completion", "user-digest"})

# Lower-case substrings of the lower-cased subject + body. Each one is an ask grant-036 retires, in
# the words an agent used, or the same ask in the form Step 1.5's list already has for push, commit
# and deploy. The mirror of this tuple is the "Owner-ask phrasings" block of approval_patterns in
# .claude/skills/notify-user/SKILL.md and the rows of the "Forbidden narrative framings" table in
# world/conventions/capability-routing.md; test_notification_approval_gate_g115_15701.py pins all three.
OWNER_ASK_PATTERNS = (
    "permit the sudo",              # the blocker notice's ask; grant-036's first retired text
    "no standing grant covers",     # its justification clause; retired in the same sentence
    "may not edit your permission", # "I may not edit your permission settings"
    "add an allow rule",            # the same ask in the decisions post's words
    "allow the command",            # the decision-needed notice's subject
    "allow the gh pr merge",        # its body; grant-036's retired text
    "please merge pr",              # the merge family, shaped like "please push" in Step 1.5; NOT bare
    "need you to merge",            # "please merge": 5 of the 11 board messages with it read "please
    "can you merge",                # merge nothing to main", a freeze request, not an ask
)


@dataclass
class Verdict:
    decision: str                                   # allow | refuse | unavailable
    message: str = ""                               # refusal text for the caller (refuse only)
    notes: list = field(default_factory=list)       # WARN lines (unavailable only)
    path: str = ""                                  # the branch taken: one label per branch (guard-502)
    pattern: str = ""                               # the phrase that matched, when one did
    detail: dict = field(default_factory=dict)      # what the capability gate answered, for the firing row


def matched_pattern(subject, body):
    """The first OWNER_ASK_PATTERNS phrase in the lower-cased subject + body, or None."""
    combined = f"{subject or ''}\n{body or ''}".lower()
    for pattern in OWNER_ASK_PATTERNS:
        if pattern in combined:
            return pattern
    return None


def capability_verdict(text, agent=""):
    """(would_block, detail) from capability-gate.py, called as Step 1.5 calls it by hand.

    Raises when the gate gave no verdict: check() turns that into `unavailable`. The gate exits 1
    on would_block, so the JSON is judged and the return code is not."""
    env = dict(os.environ)
    if agent:
        env["MIND_AGENT"] = agent      # the gate finds the world through the agent's local-paths.conf
    proc = subprocess.run(
        [sys.executable, str(CAPABILITY_GATE), "--failure-reason", text,
         "--intended-participants", "user", "--output", "json"],
        capture_output=True, text=True, timeout=CAPABILITY_TIMEOUT_S, env=env)
    start = proc.stdout.find("{")
    result = json.loads(proc.stdout[start:]) if start >= 0 else None
    if not isinstance(result, dict) or "would_block" not in result:
        raise ValueError(f"capability-gate returned no verdict (rc={proc.returncode}): "
                         f"{(proc.stderr or proc.stdout).strip()[:160]!r}")
    matches = result.get("matches") or []
    first = matches[0] if matches and isinstance(matches[0], dict) else {}
    return bool(result["would_block"]), {
        "would_block": bool(result["would_block"]), "matches": len(matches),
        "matched_skill": first.get("skill") or (first.get("row") or "")[:60],
        "matched_kw": first.get("matched_keyword", "")}


def _refusal(subject, pattern):
    return (f"[notify-user approval gate] REFUSED (exit {REFUSAL_RC}): '{(subject or '')[:120]}' asks the "
            f"owner for something {RULE_REF} says never routes to the owner (matched \"{pattern}\"). A merge, billed "
            f"test spend or its guard tooling, sudo, user lingering or a machine's permission settings is "
            f"fleet work: do it yourself, hand it to the seat whose machine allows it, or file it as "
            f"participants:[agent]. Re-sending under another category is the same ask (guard-4722).")


def _judge(category, subject, body, agent, capability):
    if (category or "").strip().lower() in QUOTING_CATEGORIES:
        return Verdict("allow", path="exempt_category")
    pattern = matched_pattern(subject, body)
    if pattern is None:
        return Verdict("allow", path="no_pattern")
    try:
        would_block, detail = capability(f"{subject or ''}\n{body or ''}".lower(), agent)
    except Exception as exc:  # noqa: BLE001 -- a gate that cannot answer fails OPEN and LOUD
        return Verdict("unavailable", path="gate_unavailable", pattern=pattern,
                       detail={"error": f"{type(exc).__name__}: {exc}"[:300]}, notes=[
            f"[notify-user approval gate] WARN: the capability gate gave no verdict "
            f"({type(exc).__name__}: {exc}) -- sending UNCHECKED."])
    if not would_block:
        return Verdict("allow", path="no_register_match", pattern=pattern, detail=detail)
    return Verdict("refuse", path="refused", pattern=pattern, detail=detail,
                   message=_refusal(subject, pattern))


_DECISION_FOR_PATH = {"exempt_category": "noop", "no_pattern": "noop", "no_register_match": "pass",
                      "refused": "block", "gate_unavailable": "fail_open", "internal_error": "fail_open"}


def _telemetry(verdict, category, subject):
    """One gate-firings row for EVERY verdict, the clean ones included: a gate wrapped in a fail-open
    handler is indistinguishable from an inert one unless the call itself leaves a trace (guard-3737).
    Best-effort, never raises."""
    try:
        import _gate_log
        _gate_log.log(
            GATE_ID, _DECISION_FOR_PATH.get(verdict.path, "fail_open"), caller=SURFACE,
            trigger_matched=verdict.pattern or None, payload=subject or "",
            gate_error=(verdict.detail.get("error") if verdict.path in ("gate_unavailable", "internal_error") else None),
            extra={"category": category or "", "decision_path": verdict.path, **{
                k: v for k, v in verdict.detail.items() if k != "error"}})
    except Exception:  # noqa: BLE001
        pass


def check(category, subject, body, *, agent="", record=True, capability=None):
    """Judge one outbound notification. Never raises."""
    try:
        verdict = _judge(category, subject, body, agent, capability or capability_verdict)
    except Exception as exc:  # noqa: BLE001
        verdict = Verdict("unavailable", path="internal_error", detail={"error": f"{type(exc).__name__}: {exc}"[:300]},
                          notes=[f"[notify-user approval gate] WARN: the gate could not run "
                                 f"({type(exc).__name__}: {exc}) -- sending UNCHECKED."])
    if record:
        _telemetry(verdict, category, subject)
    return verdict
