""": the add-goal 404 names the aspirations the source HOLDS.

A caller that names an id its world lacks (a literal copied from a document written
for another deployment) used to learn only which id was missing, and 2 of 13 such
refusals on resident worlds were never re-filed. The refusal now lists the live
ids, bounded to the first 10 in file order with the total when there are more, so
the caller can retarget in one step. Retired, archived and completed aspirations
are never offered: a listed id must be one add-goal accepts.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


def _post(port: int, query: dict, body: bytes, *, agent: str = "alpha"):
    url = (f"http://127.0.0.1:{port}/v1/aspirations/add-goal?"
           f"{urllib.parse.urlencode(query)}")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _asp(asp_id: str, status: str = "active", archived: bool = False) -> dict:
    return {"id": asp_id, "title": f"Widget lane {asp_id}", "status": status,
            "priority": "LOW", "archived": archived, "goals": [],
            "progress": {"completed_goals": 0, "total_goals": 0}}


def _seed(project_root, aspirations) -> None:
    (project_root / "world" / "aspirations.jsonl").write_text(
        "".join(json.dumps(a) + "\n" for a in aspirations), encoding="utf-8")


GOAL = json.dumps({"title": "Test goal", "status": "pending",
                   "origin_signal": "user_directive"}).encode("utf-8")
MISSING = {"asp_id": "asp-999", "source": "world"}


def test_refusal_lists_the_first_ten_live_ids_and_the_total(running_daemon):
    project_root, port = running_daemon
    live = [f"asp-{900 + i}" for i in range(12)]
    _seed(project_root,
          [_asp(live[0]), _asp("asp-950", status="retired"),
           _asp("asp-951", status="completed"), _asp("asp-952", archived=True)]
          + [_asp(i) for i in live[1:]])

    status, err = _post(port, MISSING, GOAL)

    assert status == 404 and err["error"] == "aspiration_not_found"
    detail = err["detail"]
    assert detail.startswith("Aspiration asp-999 not found in world")
    assert "this source holds: " + ", ".join(live[:10]) in detail
    assert "(first 10 of 12)" in detail
    assert live[10] not in detail and live[11] not in detail      # bounded to 10
    for dead in ("asp-950", "asp-951", "asp-952"):                  # never offered
        assert dead not in detail


def test_refiling_under_a_listed_id_lands(running_daemon):
    project_root, port = running_daemon
    _seed(project_root, [_asp("asp-901"), _asp("asp-902")])

    status, err = _post(port, MISSING, GOAL)
    assert status == 404
    listed = err["detail"].split("this source holds: ")[1].rstrip(".").split(", ")
    assert listed == ["asp-901", "asp-902"]

    status, ok = _post(port, {"asp_id": listed[0], "source": "world"}, GOAL)
    assert status == 200
    assert ok["aspiration_id"] == "asp-901" and ok["goal_id"] == "g-901-01"


def test_a_small_world_lists_everything_without_a_count(running_daemon):
    project_root, port = running_daemon
    _seed(project_root, [_asp("asp-901"), _asp("asp-902")])
    _, err = _post(port, MISSING, GOAL)
    assert "this source holds: asp-901, asp-902." in err["detail"]
    assert "(first" not in err["detail"]


def test_a_world_with_no_live_aspiration_says_so(running_daemon):
    project_root, port = running_daemon
    _seed(project_root, [_asp("asp-950", status="retired")])
    _, err = _post(port, MISSING, GOAL)
    assert "this source holds no live aspiration" in err["detail"]
    assert "asp-950" not in err["detail"]
