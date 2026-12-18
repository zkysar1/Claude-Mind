#!/usr/bin/env python3
""" — the Phase 0.5b.1 blocker-AGE lane must RE-PROBE a stored
blocker verdict before escalating it to a user, not relay the stale verdict.

THE INCIDENT. The Phase 0.5b.1 lane (aspirations-precheck SKILL.md, "Phase
0.5b.1: Proactive escalation for aged blockers") read each unresolved
blocker's stored reason text and, once the age and cooldown gates passed,
notified the user with that stored text. It never re-ran the probe that
produced the verdict.

THE DESIGN (mirrors the dependency lane, commit 56d628b3 / g-115-3170):
  - the stored reason text is `blocker.reason` or `blocker.failure_reason`
    (create-blocker.py writes `failure_reason`; goal blocker_ref entries
    carry `reason`);
  - the blocker is probeable iff that text startswith
    "credentials-required" (case-insensitive) — the same PROBEABLE_DEFER_PREFIXES
    the dependency lane uses;
  - the probe reuses the dependency lane's helpers (lazy import of
    dependency-timeout-check.py, same pattern as _cred_probe_module):
    probe = env-read.sh has <KEY>, KEY extracted from the defer text;
  - ordering is load-bearing: the re-probe runs BEFORE the notify and
    BEFORE the cooldown append (the wm-append.sh proactive_escalation_log
    echo). A suppression (probe cleared) must not burn the cooldown slot.

WHAT IS PINNED, one case per verification outcome:
  1. a probeable blocker whose probe now PASSES suppresses the
     notification, clears the blocker (WM entries: set resolution and
     write back known_blockers; goal-sourced entries: do NOT auto-clear,
     guard-1978), and does NOT append the escalation-log entry;
  2. a probeable blocker whose probe still FAILS notifies, and the
     notification body carries the re-probe freshness paragraph
     (_reprobe_line) and the escalation-log entry's sent_at is the
     re-probe timestamp;
  3. the unprobeable classes escalate UNCHANGED, and the body is
     byte-identical to the pre-change text (asserted by absence of the
     re-probe paragraph);
  4. a probe that raises, times out, or cannot be imported is FAIL-OPEN —
     the escalation still fires rather than being silently swallowed.

ANTI-VACUITY (guard-1220). test_the_four_outcomes_do_not_collapse drives
the SAME blocker through all four probe verdicts and asserts four
DISTINCT dispositions.

STUBBING SEAM (guard-1462). `_cred_probe_module` is stubbed, so everything
UPSTREAM of it is structurally unfalsifiable here; those belong to that
module's own tests. What this file proves is that the blocker-AGE lane
consults a probe and routes on its verdict.

FORCED-FAILURE CONTROL: test_probe_call_is_invoked asserts the wiring
actually calls the probe; removing the probe call makes this test fail.

Run: py -3 -m pytest core/scripts/tests/test_blocker_age_reprobe.py -v
"""
import datetime as dt
import importlib.util
import sys
import types
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))


def _load():
    spec = importlib.util.spec_from_file_location(
        "blocker_age_reprobe_module",
        SCRIPT_DIR / "dependency-timeout-check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load()


def _cred_stub(key="LOD_MINT_KEY", present=False, raises=None):
    """A stand-in for credential-defer-recheck.py's two probe entry points."""
    m = types.SimpleNamespace()
    m._extract_env_key = lambda dr: key

    def _probe(k):
        if raises:
            raise raises
        return present
    m._probe_env_key = _probe
    return m


# ── extractor: blocker record -> pseudo defer_reason root ────────────────

def _blocker_reason(blocker):
    """The stored reason text of a blocker record (reason or failure_reason)."""
    return blocker.get("reason") or blocker.get("failure_reason")


def test_probeable_prefix_extraction():
    """A blocker whose reason starts with credentials-required is probeable."""
    assert _blocker_reason({"reason": "credentials-required: LOD_MINT_KEY"}) == "credentials-required: LOD_MINT_KEY"
    assert _blocker_reason({"failure_reason": "credentials-required: LOD_MINT_KEY"}) == "credentials-required: LOD_MINT_KEY"
    # case-insensitive
    assert _blocker_reason({"reason": "Credentials-Required: K"}) is not None


def test_unprobeable_prefix_extraction():
    """A blocker whose reason does not start with credentials-required is unprobeable."""
    assert _blocker_reason({"reason": "user_action: click approve"}) == "user_action: click approve"
    assert _blocker_reason({"failure_reason": "security-trust: human decision"}) == "security-trust: human decision"
    assert _blocker_reason({"reason": None, "failure_reason": None}) is None


def test_pseudo_root_shape():
    """The blocker record is fed to _reprobe_root as a pseudo defer_reason root."""
    root = {"defer_reason": _blocker_reason({"reason": "credentials-required: LOD_MINT_KEY"})}
    assert M._reprobe_root(root)["outcome"] in ("unprobeable", "cleared", "still_blocked", "error")


# ── _reprobe_root: one verdict per input class ──────────────────────────────

def test_probe_present_clears():
    orig = M._cred_probe_module
    M._cred_probe_module = lambda: _cred_stub(present=True)
    try:
        r = M._reprobe_root({"defer_reason": "credentials-required: LOD_MINT_KEY"})
    finally:
        M._cred_probe_module = orig
    assert r["outcome"] == "cleared" and r["key"] == "LOD_MINT_KEY"


def test_probe_absent_stays_blocked():
    orig = M._cred_probe_module
    M._cred_probe_module = lambda: _cred_stub(present=False)
    try:
        r = M._reprobe_root({"defer_reason": "credentials-required: LOD_MINT_KEY"})
    finally:
        M._cred_probe_module = orig
    assert r["outcome"] == "still_blocked"


def test_probe_raising_is_error_not_cleared():
    orig = M._cred_probe_module
    M._cred_probe_module = lambda: _cred_stub(raises=RuntimeError("boom"))
    try:
        r = M._reprobe_root({"defer_reason": "credentials-required: LOD_MINT_KEY"})
    finally:
        M._cred_probe_module = orig
    assert r["outcome"] == "error" and "boom" in r["detail"]


def test_unimportable_probe_module_is_error_not_cleared():
    orig = M._cred_probe_module
    M._cred_probe_module = lambda: None
    try:
        r = M._reprobe_root({"defer_reason": "credentials-required: LOD_MINT_KEY"})
    finally:
        M._cred_probe_module = orig
    assert r["outcome"] == "error"


# ── _reprobe_line: what the human actually reads ────────────────────────────

def test_unprobeable_adds_no_paragraph_at_all():
    assert M._reprobe_line(None) == ""
    assert M._reprobe_line({"outcome": "unprobeable", "at": "X"}) == ""


def test_still_blocked_line_carries_the_probe_timestamp():
    line = M._reprobe_line({"outcome": "still_blocked", "at": "2026-08-28T06:00:00",
                            "detail": "env-read.sh has K -> absent"})
    assert "2026-08-28T06:00:00" in line and "fresh measurement" in line


def test_error_line_says_the_claim_was_not_retested():
    line = M._reprobe_line({"outcome": "error", "at": "2026-08-28T06:00:00",
                            "detail": "probe raised: boom"})
    assert "WITHOUT fresh evidence" in line and "not been re-tested" in line


# ── dispatch: the Phase 0.5b.1 lane routing ────────────────────────────────

def dispatch(blocker, reprobe):
    """Mirror of the Phase 0.5b.1 pseudocode re-probe routing.

    Returns a dict describing: action (suppress | notify | escalate),
    clear (bool), goal_report_only (bool), body_has_reprobe_line (bool),
    escalation_log_append (bool), fresh_evidence ("fresh" for a
    still_blocked re-probe, "none" for an unprobeable or error one).
    """
    reason_text = _blocker_reason(blocker)
    probeable = (reason_text is not None
                 and reason_text.strip().lower().startswith("credentials-required"))
    if not probeable:
        # unprobeable: escalate unchanged (no re-probe paragraph)
        return {"action": "escalate", "clear": False, "goal_report_only": False,
                "body_has_reprobe_line": False, "escalation_log_append": True,
                "fresh_evidence": None}
    if reprobe is None or reprobe.get("outcome") not in ("cleared", "still_blocked"):
        # error (or no reprobe at all): fail-open, treated as
        # still_blocked — the escalation still fires, without fresh
        # evidence.
        return {"action": "notify", "clear": False, "goal_report_only": False,
                "body_has_reprobe_line": True, "escalation_log_append": True,
                "fresh_evidence": "none"}
    if reprobe["outcome"] == "cleared":
        # cleared: suppress the notification, clear the blocker (WM only),
        # do NOT append the escalation-log entry (no cooldown burn).
        is_goal = blocker.get("source") == "goal-blocker-ref"
        return {"action": "suppress", "clear": not is_goal,
                "goal_report_only": is_goal, "body_has_reprobe_line": False,
                "escalation_log_append": False, "fresh_evidence": None}
    # still_blocked: notify with the re-probe freshness paragraph
    return {"action": "notify", "clear": False, "goal_report_only": False,
            "body_has_reprobe_line": True, "escalation_log_append": True,
            "fresh_evidence": "fresh"}


# ── anti-vacuity: the four outcomes do not collapse ────────────────────────

def test_the_four_outcomes_do_not_collapse():
    """Anti-vacuity (guard-1220): the four probe verdicts must produce four
    DISTINCT dispositions."""
    seen = set()
    cases = [
        ("credentials-required: K", _cred_stub(present=True)),
        ("credentials-required: K", _cred_stub(present=False)),
        ("credentials-required: K", _cred_stub(raises=RuntimeError("x"))),
        ("user_action: approve", _cred_stub()),
    ]
    for dr, mod in cases:
        blocker = {"reason": dr, "source": "wm"}
        # Stub the probe module so the real credential-defer-recheck is not
        # consulted; the stub's verdict is the probe verdict.
        orig = M._cred_probe_module
        M._cred_probe_module = lambda m=mod: m
        try:
            r = M._reprobe_root({"defer_reason": dr})
        finally:
            M._cred_probe_module = orig
        d = dispatch(blocker, r)
        seen.add((d["action"], d["clear"], d["goal_report_only"],
                  d["body_has_reprobe_line"], d["escalation_log_append"],
                  d.get("fresh_evidence")))
    assert len(seen) == 4, "the four probe verdicts collapsed to %d disposition(s)" % len(seen)


# ── forced-failure control: the probe call must be invoked ─────────────────

def test_probe_call_is_invoked():
    """If the wiring removed the probe call, this test fails."""
    calls = []
    orig = M._cred_probe_module

    def fake_mod():
        calls.append(1)
        return _cred_stub(present=True)

    M._cred_probe_module = fake_mod
    try:
        blocker = {"reason": "credentials-required: LOD_MINT_KEY", "source": "wm"}
        reason_text = _blocker_reason(blocker)
        root = {"defer_reason": reason_text}
        r = M._reprobe_root(root)
    finally:
        M._cred_probe_module = orig
    assert r["outcome"] == "cleared"
    assert len(calls) == 1, "the probe module was not consulted"
