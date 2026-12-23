""": add-goal must survive a daemon that bound _paths.WORLD_DIR = None
at import (a daemon started before its world existed).

The step that used to fill in a missing category built a tree index through that
import-bound module global, so the whole add-goal request answered 500 with
"WORLD_DIR unresolved" while ctx.paths.world was correct on disk (the g-367-08
class). The step is gone (g-378-19078). This pins that no other step of the
request reads the global.

The daemon fixture runs IN-PROCESS (ThreadingHTTPServer thread), so the
monkeypatch below reaches the very module objects the endpoint uses.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request


def _post(port, path, query, body, *, agent="alpha"):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def test_add_goal_without_category_serves_when_daemon_started_before_world_was_configured(
        running_daemon, monkeypatch):
    _project_root, port = running_daemon
    monkeypatch.setattr(sys.modules["_paths"], "WORLD_DIR", None)

    goal = {
        "title": "Probe the alpha test node after a pre-world daemon start",
        "status": "pending",
        "origin_signal": "user_directive",
        "description": "Filed without a category on a daemon that started before its world existed. " * 2,
    }
    code, resp = _post(port, "/v1/aspirations/add-goal",
                       {"asp_id": "asp-001", "source": "world"}, goal)
    assert code == 200, f"add-goal must not 500 on a pre-world daemon: {code} {resp[:500]}"
    assert json.loads(resp)["goal"]["category"] == "uncategorized", resp[:500]
