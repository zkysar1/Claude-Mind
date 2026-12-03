"""Pins for user-push-classify.py, the code baseline under state-update Step 8.77.

Step 8.77 was pseudocode the LLM evaluated by hand on every deep iteration. Each
pin below restates one line of that pseudocode (core/config/state-update-audit-
digest.md) so the script and the prose cannot drift apart silently, plus the
three choices the prose left open (see the script docstring).
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "user_push_classify", SCRIPTS / "user-push-classify.py")
upc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(upc)

NOW = "2026-11-29T12:00:00"


def _payload(**over):
    base = {
        "outcome_class": "deep",
        "goal_succeeded": True,
        "goal": {"title": "Add retry to the sync wrapper", "category": "infra",
                 "created_at": "2026-11-28T12:00:00"},
        "insight_text": "Retry now wraps the push.",
        "suppress_user_push": None,
        "notification_log": [],
        "agent_name": "bravo",
        "now": NOW,
    }
    base.update(over)
    return base


def _ids(items):
    return [t["trigger_id"] for t in items]


# --- skip conditions, in the prose's order ---------------------------------

def test_routine_skips_before_anything_else():
    v = upc.classify(_payload(outcome_class="routine", goal_succeeded=False))
    assert v["skip"] == "routine" and v["dispatch"] == []


def test_failed_goal_skips():
    assert upc.classify(_payload(goal_succeeded=False))["skip"] == "not_succeeded"


def test_blocker_category_or_title_skips():
    g = {"title": "Add x", "category": "blocker", "created_at": None}
    assert upc.classify(_payload(goal=g))["skip"] == "blocker"
    g = {"title": "Blocker: sync down", "category": "infra", "created_at": None}
    assert upc.classify(_payload(goal=g))["skip"] == "blocker"


def test_user_mute_accepts_string_or_bool():
    for value in ("true", "TRUE", True):
        assert upc.classify(_payload(suppress_user_push=value))["skip"] == "user_muted"
    for value in ("false", None, ""):
        assert upc.classify(_payload(suppress_user_push=value))["skip"] is None


def test_nothing_matched_is_no_trigger():
    g = {"title": "Investigate: odd counter", "category": "x", "created_at": None}
    v = upc.classify(_payload(goal=g, insight_text="Counter was fine."))
    assert v["skip"] == "no_trigger" and v["triggers"] == []


# --- trigger 1: shipped -----------------------------------------------------

def test_ship_verb_title_fires_with_agent_name_read_not_hardcoded():
    v = upc.classify(_payload())
    assert _ids(v["dispatch"]) == ["shipped"]
    assert v["dispatch"][0]["subject"] == "Bravo shipped: Add retry to the sync wrapper"
    assert v["dispatch"][0]["message"] == "Retry now wraps the push."


def test_ship_verb_needs_a_word_boundary():
    g = {"title": "Addendum to the notes", "category": "x", "created_at": None}
    assert upc.classify(_payload(goal=g, insight_text=""))["skip"] == "no_trigger"


def test_ship_language_in_insight_fires_without_ship_title():
    g = {"title": "Fix the parser", "category": "x", "created_at": None}
    v = upc.classify(_payload(goal=g, insight_text="Landed in main today."))
    assert _ids(v["triggers"]) == ["shipped"]


def test_message_falls_back_to_title_and_truncates():
    g = {"title": "Ship " + "y" * 80, "category": "x", "created_at": None}
    v = upc.classify(_payload(goal=g, insight_text=None))
    t = v["triggers"][0]
    assert t["subject"] == "Bravo shipped: " + g["title"][:60]
    assert t["message"] == g["title"]


# --- trigger 2: resolved-long-blocker ----------------------------------------

def test_unblock_open_seven_days_fires():
    g = {"title": "Unblock: sync wrapper times out", "category": "infra",
         "created_at": "2026-11-22T12:00:00"}
    v = upc.classify(_payload(goal=g, insight_text="Raised the timeout."))
    t = v["triggers"][0]
    assert t["trigger_id"] == "resolved-long-blocker"
    assert t["subject"] == "Unblocked after 7d: sync wrapper times out"
    assert t["message"] == "Raised the timeout.\n\nBlocker had been open 7 days."


def test_unblock_under_seven_days_does_not_fire():
    g = {"title": "Unblock: x", "category": "infra", "created_at": "2026-11-23T12:00:01"}
    assert upc.classify(_payload(goal=g, insight_text=""))["skip"] == "no_trigger"


def test_missing_or_unparseable_created_at_skips_trigger_2():
    for created in (None, "", "last tuesday"):
        g = {"title": "Unblock: x", "category": "infra", "created_at": created}
        assert upc.classify(_payload(goal=g, insight_text=""))["skip"] == "no_trigger"


def test_zulu_and_offset_timestamps_parse():
    g = {"title": "Unblock: x", "category": "infra", "created_at": "2026-11-01T00:00:00Z"}
    v = upc.classify(_payload(goal=g, insight_text="", now="2026-11-29T00:00:00+00:00"))
    assert v["triggers"][0]["subject"] == "Unblocked after 28d: x"


# --- trigger 3: recovered -----------------------------------------------------

def test_recover_title_or_recovery_language_fires():
    g = {"title": "Recover: runner", "category": "x", "created_at": None}
    assert _ids(upc.classify(_payload(goal=g, insight_text=""))["triggers"]) == ["recovered"]
    g = {"title": "Check runners", "category": "x", "created_at": None}
    v = upc.classify(_payload(goal=g, insight_text="Two orphans reaped."))
    assert _ids(v["triggers"]) == ["recovered"]


def test_several_triggers_keep_evaluation_order():
    g = {"title": "Unblock: deploy path", "category": "x",
         "created_at": "2026-11-01T00:00:00"}
    v = upc.classify(_payload(goal=g, insight_text="Deployed; stale scanner killed."))
    assert _ids(v["triggers"]) == ["shipped", "resolved-long-blocker", "recovered"]


# --- rate cap -----------------------------------------------------------------

def _log(*sent):
    return [{"subject": "s", "category": "info", "sent_at": s} for s in sent]


def test_rate_cap_counts_the_last_hour_only():
    g = {"title": "Unblock: deploy path", "category": "x",
         "created_at": "2026-11-01T00:00:00"}
    log = _log("2026-11-29T11:30:00", "2026-11-29T10:59:59")
    v = upc.classify(_payload(goal=g, insight_text="Deployed; reaped.",
                              notification_log=log))
    assert _ids(v["dispatch"]) == ["shipped", "resolved-long-blocker"]
    assert _ids(v["suppressed"]) == ["recovered"]
    assert v["push_slots_remaining"] == 0


def test_full_hour_suppresses_everything():
    log = _log("2026-11-29T11:10:00", "2026-11-29T11:20:00", "2026-11-29T11:59:00")
    v = upc.classify(_payload(notification_log=log))
    assert v["dispatch"] == [] and _ids(v["suppressed"]) == ["shipped"]


def test_unparseable_sent_at_spends_a_slot():
    log = _log("garbage", "2026-11-29T11:50:00", "2026-11-29T11:55:00")
    assert upc.classify(_payload(notification_log=log))["dispatch"] == []


# --- the wrapper's contract -----------------------------------------------------

def test_cli_round_trip_and_bad_input():
    script = str(SCRIPTS / "user-push-classify.py")
    ok = subprocess.run([sys.executable, script], input=json.dumps(_payload()),
                        capture_output=True, text=True)
    assert ok.returncode == 0
    assert _ids(json.loads(ok.stdout)["dispatch"]) == ["shipped"]
    bad = subprocess.run([sys.executable, script], input="not json",
                         capture_output=True, text=True)
    assert bad.returncode == 2
