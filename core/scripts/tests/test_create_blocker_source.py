"""Which queue create-blocker.py files into (CREATE_BLOCKER, Steps 1, 3 and 7).

Until 2026-12-23 `--source` defaulted to "aspirations-execute", which is no queue, and neither text that
hands the model this call named the flag. So the call as printed always ended in exit 4 (the daemon answers
400 invalid_source): no Unblock goal, no known_blockers entry, no blocker_ref on the goal, and one conclusion
record left behind per try. The queue is now read from the goal id by goal-store-resolve.py, which
iteration-close.sh asks for the same thing, before anything is written.
"""
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location("create_blocker_source_mod", SCRIPTS / "create-blocker.py")
cb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cb)

GOAL = "g-900-01"


class Stores:
    """The daemon and the helper scripts create-blocker.py calls, as it sees them."""

    def __init__(self, monkeypatch, tmp_path, resolver=(0, "agent\nresolved from the goal id\n", ""), blockers=()):
        self.resolver, self.blockers = resolver, list(blockers)
        self.scripts, self.filed = [], []
        monkeypatch.setattr(cb, "AGENT_DIR", tmp_path)
        monkeypatch.setattr(cb, "_run_py", self.run_py)
        monkeypatch.setattr(cb, "log_script_decision", lambda *a, **k: None)
        monkeypatch.setattr(cb, "audit_bulk_override", lambda *a, **k: None)
        monkeypatch.setattr(cb._rt, "wm_read", lambda **k: json.dumps(self.blockers))
        monkeypatch.setattr(cb._rt, "aspirations_add_goal", self.add_goal)

    def run_py(self, script, args, stdin_payload=None, timeout=30):
        self.scripts.append((script, list(args)))
        if script != "goal-store-resolve.py":
            return 0, "", ""
        return self.resolver(args) if callable(self.resolver) else self.resolver

    def add_goal(self, asp_id, record, source="world", overrides=None):
        if source not in ("world", "agent"):  # the daemon's own answer
            raise cb._rt.RtError("400", status=400, body='{"error": "invalid_source"}')
        self.filed.append((asp_id, source))
        return {"goal_id": "g-900-02"}

    def called(self, script):
        return [args for name, args in self.scripts if name == script]


def _call(monkeypatch, capsys, *extra):
    monkeypatch.setattr(sys, "argv", [
        "create-blocker.py", "--failure-skill", "widget-sync", "--failure-reason", "the remote store is unreachable",
        "--goal-id", GOAL, "--aspiration-id", "asp-900", "--evidence", "[]", "--probe-command", "probe",
        "--diagnostic-context", "{}", "--intended-participants", "agent", *extra])
    with pytest.raises(SystemExit) as done:
        cb.main()
    return done.value.code, json.loads(capsys.readouterr().out)


def test_the_call_without_a_queue_files_into_the_goals_own(monkeypatch, tmp_path, capsys):
    stores = Stores(monkeypatch, tmp_path)
    rc, out = _call(monkeypatch, capsys)
    assert (rc, out["flags"], out["unblocking_goal_id"]) == (0, ["created"], "g-900-02")
    assert stores.called("goal-store-resolve.py")[0][:2] == ["--goal", GOAL]
    assert stores.filed == [("asp-900", "agent")]
    assert stores.called("aspirations.py")[0][:4] == ["--source", "agent", "update-goal", GOAL]


def test_a_blocker_that_is_known_marks_the_goal_in_its_own_queue(monkeypatch, tmp_path, capsys):
    known = {"blocker_id": "infra-widget-sync-1", "affected_skills": ["widget-sync"], "resolution": None,
             "blocker_ref": {"type": "infrastructure", "external_id": "x"}}
    stores = Stores(monkeypatch, tmp_path, blockers=[known])
    rc, out = _call(monkeypatch, capsys)
    assert (rc, out["flags"], stores.filed) == (0, ["existing_blocker_appended"], [])
    assert stores.called("aspirations.py")[0][:4] == ["--source", "agent", "update-goal", GOAL]


@pytest.mark.parametrize("queue", ["world", "agent"])
def test_a_queue_the_caller_names_is_used_as_it_is(monkeypatch, tmp_path, capsys, queue):
    stores = Stores(monkeypatch, tmp_path, resolver=(1, "", "never asked"))
    rc, _ = _call(monkeypatch, capsys, "--source", queue)
    assert (rc, stores.filed, stores.called("goal-store-resolve.py")) == (0, [("asp-900", queue)], [])


@pytest.mark.parametrize("resolver", [(1, "", f"--source omitted and {GOAL} was found in neither queue\n"), (2, "", "")])
def test_a_goal_no_queue_answers_for_is_refused_before_anything_is_written(monkeypatch, tmp_path, capsys, resolver):
    stores = Stores(monkeypatch, tmp_path, resolver=resolver)
    rc, out = _call(monkeypatch, capsys)
    assert (rc, out["flags"]) == (3, ["input_error"])
    assert GOAL in out["error"] and "--source world" in out["error"]
    assert [name for name, _ in stores.scripts] == ["goal-store-resolve.py"] and stores.filed == []


def _held_by(*queues):
    """goal-store-resolve.py's answers for an id that `queues` hold, world first."""
    def answer(args):
        given = args[args.index("--source") + 1]
        return 0, (given if given in queues else queues[0]) + "\n", ""
    return answer


def test_an_id_both_queues_hold_is_refused_until_the_call_names_one(monkeypatch, tmp_path, capsys):
    """Both queues are seeded with the same ids. Unnamed, the world goal was marked: another goal."""
    stores = Stores(monkeypatch, tmp_path, resolver=_held_by("world", "agent"))
    rc, out = _call(monkeypatch, capsys)
    assert (rc, out["flags"], stores.filed) == (3, ["input_error"], []) and "both queues" in out["error"]
    assert {name for name, _ in stores.scripts} == {"goal-store-resolve.py"}


@pytest.mark.parametrize("extra", [(), ("--source", "aspirations-execute")])
def test_a_goal_only_the_world_queue_holds_is_filed_there(monkeypatch, tmp_path, capsys, extra):
    stores = Stores(monkeypatch, tmp_path, resolver=_held_by("world"))
    rc, _ = _call(monkeypatch, capsys, *extra)
    assert (rc, stores.filed) == (0, [("asp-900", "world")])


@pytest.mark.parametrize("text", ["core/config/create-blocker-protocol-digest.md",
                                  "core/config/execute-branches/skip-fastpath.md"])
def test_the_printed_call_names_the_queue(text):
    """An id can sit in both queues, so the call names its queue as its neighbours in the loop's text do."""
    calls = re.findall(r"create-blocker\.sh \\\n(?:.*\\\n)*.*", (REPO / text).read_text(encoding="utf-8"))
    assert calls and all("--source <world|agent>" in call for call in calls)
