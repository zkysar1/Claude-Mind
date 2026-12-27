"""A maker's change to a Mind's work list ().

The steps of ``core/config/conventions/maker-change.md``, "A changed work list", taken in their order over a queue through
the daemon's own doors, as the wrappers take them. The new goal is the page's own example, so a gate that would refuse
what the page tells a Mind to write turns this test red.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PAGE = Path(__file__).resolve().parents[2] / "core" / "config" / "conventions" / "maker-change.md"


def _post(port, path, query, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}",
                                 data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _goals(project_root):
    lines = (project_root / "world" / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()
    return {g["id"]: g for line in lines if line.strip() for g in json.loads(line).get("goals", [])}


def test_the_steps_of_the_page_bring_the_queue_in_line(running_daemon):
    project_root, port = running_daemon
    page = PAGE.read_text(encoding="utf-8")
    example = json.loads(re.search(r"```json\n(.*?)```", page, re.S).group(1))

    def add(words, **more):
        goal = json.loads(json.dumps(example).replace("<the maker's words>", words))
        goal.update(more)
        code, body = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                           {k: v for k, v in goal.items() if v is not None})
        assert code == 200, body
        return body["goal_id"]

    def put(goal_id, field, value):
        return _post(port, "/v1/aspirations/update-goal", {"id": goal_id, "field": field, "source": "world"}, value)

    # 1. New: the page's example as it stands, and the same without its last three fields.
    comes_back = add("Watch the sky.")
    once = add("Learn to fish.", recurring=None, interval_hours=None, offload_decision=None)
    own = add("Find out who lives by the river.", recurring=None, interval_hours=None, offload_decision=None)
    assert _goals(project_root)[comes_back]["interval_hours"] == 1.5
    assert "recurring" not in _goals(project_root)[once]

    # 2. Changed: the same goal goes on, with the new words wherever the old ones stood.
    words = "Watch the sky from the tower."
    for field, value in (("title", words), ("description", words), ("verification", {"outcomes": [words], "checks": []}),
                         ("interval_hours", 0.5)):
        code, body = put(comes_back, field, value)
        assert code == 200, (field, body)
    goals = _goals(project_root)
    assert len(goals) == 3, "a second goal would lose what was done and when"
    assert (goals[comes_back]["title"], goals[comes_back]["interval_hours"], goals[comes_back]["recurring"]) == (words, 0.5, True)

    # 3. No longer wanted: in the page's order. The status it warns of is refused.
    assert put(comes_back, "status", "superseded")[0] == 400
    for field, value in (("recurring", False), ("outcome_note", "[Your maker changed your work list]"), ("status", "skipped")):
        code, body = put(comes_back, field, value)
        assert code == 200, (field, body)
    goals = _goals(project_root)
    assert (goals[comes_back]["status"], goals[comes_back]["recurring"], goals[comes_back].get("interval_hours")) == ("skipped", False, None)

    # 4. Everything else stays.
    assert (goals[once]["status"], goals[own]["status"]) == ("pending", "pending")
