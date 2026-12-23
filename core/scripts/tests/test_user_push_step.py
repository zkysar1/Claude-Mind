"""Tests for user-push-step.py (Step 8.77 input gathering).

Every test injects a fake `run`; the real classify() from user-push-classify.py
decides, so the verdicts here are the classifier's own.
"""
import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "user-push-step.py"
_spec = importlib.util.spec_from_file_location("user_push_step", SCRIPT)
ups = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ups)
classify = ups._load_classifier()


class Fake:
    def __init__(self, rows, slots=None, unreadable=()):
        self.rows = rows
        self.slots = slots or {}
        self.unreadable = set(unreadable)
        self.calls = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script,) + args)
        if script == "aspirations-query.sh":
            if "goal" in self.unreadable:
                return 1, "", "daemon down"
            return 0, json.dumps(self.rows), ""
        if script == "wm-read.sh":
            if args[0] in self.unreadable:
                return 1, "", "daemon down"
            v = self.slots.get(args[0])
            return 0, ("null" if v is None else (v if isinstance(v, str) else json.dumps(v))), ""
        raise AssertionError(script)


ROW = {"id": "g-9-01", "source": "world", "title": "Ship the retry fix",
       "category": "framework", "created_at": "2026-12-18T10:00:00"}


def test_payload_is_built_from_the_goal_and_both_slots():
    run = Fake([dict(ROW, source="agent", title="agent twin"), ROW],
               {"suppress_user_push": None, "notification_log": [{"subject": "x", "sent_at": "2026-01-01T00:00:00"}]})
    payload, unread = ups.gather("g-9-01", "deep", True, "insight", run, agent="alpha")
    assert unread == []
    assert payload == {
        "outcome_class": "deep", "goal_succeeded": True,
        "goal": {"title": "Ship the retry fix", "category": "framework",
                 "created_at": "2026-12-18T10:00:00"},
        "insight_text": "insight", "suppress_user_push": None,
        "notification_log": [{"subject": "x", "sent_at": "2026-01-01T00:00:00"}],
        "agent_name": "alpha"}
    assert ("wm-read.sh", "suppress_user_push") in run.calls
    assert ("wm-read.sh", "notification_log") in run.calls


def test_verdict_matches_classify_on_the_hand_built_payload(capsys):
    run = Fake([ROW])
    assert ups.main(["--goal-id", "g-9-01", "--outcome-class", "deep", "--succeeded", "true",
                     "--insight-text", "done"], run=run) == 0
    out = json.loads(capsys.readouterr().out)
    payload, _ = ups.gather("g-9-01", "deep", True, "done", run)
    expected = classify(payload)
    expected["inputs_unread"] = []
    assert out == expected


def test_hand_written_true_string_mutes():
    run = Fake([ROW], {"suppress_user_push": "true"})
    payload, _ = ups.gather("g-9-01", "deep", True, None, run)
    assert payload["suppress_user_push"] in (True, "true")
    assert classify(payload)["skip"] == "user_muted"


def test_routine_skips_as_before(capsys):
    ups.main(["--goal-id", "g-9-01", "--outcome-class", "routine", "--succeeded", "true"],
             run=Fake([ROW]))
    assert json.loads(capsys.readouterr().out)["skip"] == "routine"


def test_unreadable_inputs_are_named_and_passed_as_null():
    run = Fake([ROW], unreadable={"goal", "notification_log"})
    payload, unread = ups.gather("g-9-01", "deep", True, None, run)
    assert unread == ["goal", "notification_log"]
    assert payload["goal"] == {"title": None, "category": None, "created_at": None}
    assert payload["notification_log"] is None


def test_insight_file_is_read(tmp_path, capsys):
    f = tmp_path / "insight.txt"
    f.write_text("from a file", encoding="utf-8")
    seen = {}

    def fake_classify(payload):
        seen.update(payload)
        return {"skip": "no_trigger"}

    ups.main(["--goal-id", "g-9-01", "--outcome-class", "deep", "--succeeded", "false",
              "--insight-file", str(f)], run=Fake([ROW]), classify=fake_classify)
    assert seen["insight_text"] == "from a file" and seen["goal_succeeded"] is False
    assert json.loads(capsys.readouterr().out) == {"skip": "no_trigger", "inputs_unread": []}
