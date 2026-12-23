"""GET /v1/aspirations/read?nogoals_id=ASP — one aspiration without its goals.

WHY. The sq-013 spark handler (the most-fired handler) read its target
aspiration with `aspirations-read.sh --id` for two fields, `scope` and
`motivation`, and got the whole record with every goal: 162-373 KB on the
agent queue's active aspirations. `--id <asp> --no-goals` returns the same
record minus `goals`, plus `goal_count`.

WHAT THESE TESTS PIN:
  1. The new read drops `goals` and keeps every other key, adds `goal_count`.
  2. The existing `id` read is byte-for-byte what it was: the 200 body and both
     404 bodies.
  3. The new read uses the same live-then-archive lookup and the same 404s: a
     miss is an error, never an empty success, and an unverified agent queue
     still says so.
  4. It refuses what it does not support: an empty id, and any other selector
     or `limit` beside it.
  5. The id rides IN `nogoals_id`, never `id`, so a daemon that predates the
     key sees no selector and answers 400 missing_flag, not the full record.

Hermetic: a fake ctx over tmp_path stores (the shape
test_peer_queue_read_visibility.py uses), plus two calls through the
in-process `running_daemon` fixture for the real query parsing.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

from mind_api.src import peer_queue_read as pqr
from mind_api.src.endpoints import aspirations as ep
from mind_api.src.server import Response


class _Paths:
    def __init__(self, world, agent):
        self.world = world
        self.agent = agent


class _Ctx:
    def __init__(self, world, agent, query=None, headers=None):
        self.paths = _Paths(world, agent)
        self.query = query or {}
        self.headers = headers or {"x-mind-agent": "zeta"}


GOALS = [
    {"id": "g-010-01", "title": "first", "status": "pending"},
    {"id": "g-010-02", "title": "second", "status": "completed"},
    {"id": "g-010-03", "title": "third", "status": "pending"},
]
LIVE = {"description": "d", "goals": GOALS, "id": "asp-010",
        "motivation": "why it exists", "progress": {"total_goals": 3},
        "scope": "project", "status": "active", "title": "Live one"}
ARCHIVED = {"goals": [GOALS[1]], "id": "asp-005", "motivation": "old",
            "scope": "sprint", "status": "completed", "title": "Archived one"}
NO_GOALS_KEY = {"id": "asp-011", "motivation": "m", "scope": "initiative",
                "status": "active", "title": "No goals key"}


def _write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records),
                    encoding="utf-8")


@pytest.fixture
def ctx(tmp_path):
    world = tmp_path / "world"
    agent = tmp_path / "agents" / "zeta"
    _write(world / "aspirations.jsonl", [LIVE, NO_GOALS_KEY])
    _write(world / "aspirations-archive.jsonl", [ARCHIVED])
    _write(agent / "aspirations.jsonl", [dict(LIVE, id="asp-100")])
    return _Ctx(world, agent)


@pytest.fixture(autouse=True)
def _clean_verdict_cache():
    pqr.reset_cache()
    yield
    pqr.reset_cache()


def _read(ctx, query):
    ctx.query = dict(query)
    resp = ep.read(ctx)
    return resp.status, resp.body.decode("utf-8")


# --- 1. the new read -------------------------------------------------------

def test_no_goals_drops_goals_and_keeps_every_other_key(ctx):
    status, body = _read(ctx, {"source": "world", "nogoals_id": "asp-010"})
    assert status == 200, body
    out = json.loads(body)
    assert "goals" not in out
    assert out["goal_count"] == 3
    assert out["scope"] == "project"
    assert out["motivation"] == "why it exists"
    expected = {k: v for k, v in LIVE.items() if k != "goals"}
    expected["goal_count"] = 3
    assert out == expected


def test_no_goals_output_uses_the_id_reads_formatting(ctx):
    _, body = _read(ctx, {"source": "world", "nogoals_id": "asp-010"})
    expected = {k: v for k, v in LIVE.items() if k != "goals"}
    expected["goal_count"] = 3
    assert body == json.dumps(expected, indent=2, ensure_ascii=False)


def test_a_record_without_a_goals_key_counts_zero(ctx):
    status, body = _read(ctx, {"source": "world", "nogoals_id": "asp-011"})
    assert status == 200, body
    assert json.loads(body)["goal_count"] == 0


def test_an_archived_id_still_resolves(ctx):
    status, body = _read(ctx, {"source": "world", "nogoals_id": "asp-005"})
    assert status == 200, body
    out = json.loads(body)
    assert out["id"] == "asp-005" and out["goal_count"] == 1
    assert "goals" not in out


def test_the_agent_queue_is_read_with_source_agent(ctx, monkeypatch):
    monkeypatch.setattr(pqr, "_owned_now", lambda: (frozenset({"zeta"}), "live-claims"))
    monkeypatch.setattr(pqr, "agent_name_for", lambda _p: "zeta")
    status, body = _read(ctx, {"source": "agent", "nogoals_id": "asp-100"})
    assert status == 200, body
    assert json.loads(body)["id"] == "asp-100"


# --- 2. the existing id read is unchanged ----------------------------------

def test_id_read_body_is_byte_for_byte_the_whole_record(ctx):
    status, body = _read(ctx, {"source": "world", "id": "asp-010"})
    assert status == 200
    assert body == json.dumps(LIVE, indent=2, ensure_ascii=False)


def test_id_read_miss_body_is_unchanged(ctx):
    status, body = _read(ctx, {"source": "world", "id": "asp-999"})
    assert status == 404
    assert body == Response.error(
        404, "not_found", "Aspiration asp-999 not found").body.decode("utf-8")


# --- 3. a miss is an error, with the same bodies ---------------------------

def test_no_goals_miss_is_the_same_404_as_the_id_read(ctx):
    s_new, b_new = _read(ctx, {"source": "world", "nogoals_id": "asp-999"})
    s_old, b_old = _read(ctx, {"source": "world", "id": "asp-999"})
    assert s_new == s_old == 404
    assert b_new == b_old
    assert json.loads(b_new)["error"] == "not_found"


def test_no_goals_miss_on_an_unverified_agent_queue_says_so(ctx, monkeypatch):
    monkeypatch.setattr(pqr, "_owned_now", lambda: (frozenset(), "live-claims"))
    monkeypatch.setattr(pqr, "agent_name_for", lambda _p: "zeta")
    s_new, b_new = _read(ctx, {"source": "agent", "nogoals_id": "asp-999"})
    s_old, b_old = _read(ctx, {"source": "agent", "id": "asp-999"})
    assert s_new == s_old == 404
    assert json.loads(b_new)["error"] == "not_found_unverified"
    assert b_new == b_old


# --- 4. refusals ------------------------------------------------------------

@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_id_is_refused(ctx, value):
    status, body = _read(ctx, {"source": "world", "nogoals_id": value})
    assert status == 400
    assert json.loads(body)["error"] == "nogoals_needs_id"


@pytest.mark.parametrize("extra", [
    {"id": "asp-010"}, {"active": "1"}, {"active_compact": "1"},
    {"summary": "1"}, {"archive": "1"}, {"stepping_stones": "1"},
    {"meta": "1"}, {"blocked": "1"}, {"limit": "3"}, {"active": "0"},
])
def test_any_other_selector_beside_it_is_refused(ctx, extra):
    query = {"source": "world", "nogoals_id": "asp-010", **extra}
    status, body = _read(ctx, query)
    assert status == 400, body
    err = json.loads(body)
    assert err["error"] == "nogoals_combination"
    assert next(iter(extra)) in err["detail"]


# --- 5. an old daemon refuses rather than widening --------------------------

def test_what_an_old_daemon_sees_is_no_selector(ctx):
    """A daemon that predates `nogoals_id` ignores the key, so the request it
    handles is `source` alone. That is the missing_flag 400, not a record."""
    status, body = _read(ctx, {"source": "world"})
    assert status == 400
    assert json.loads(body)["error"] == "missing_flag"


# --- through the HTTP server -----------------------------------------------

def _http(port, query):
    url = (f"http://127.0.0.1:{port}/v1/aspirations/read?"
           + urllib.parse.urlencode(query))
    req = urllib.request.Request(url)
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def test_http_no_goals_read(running_daemon):
    project_root, port = running_daemon
    _write(project_root / "world" / "aspirations.jsonl", [LIVE])
    status, body = _http(port, {"source": "world", "nogoals_id": "asp-010"})
    assert status == 200, body
    out = json.loads(body)
    assert out["goal_count"] == 3 and "goals" not in out


def test_http_blank_no_goals_id_is_kept_and_refused(running_daemon):
    _, port = running_daemon
    status, body = _http(port, {"source": "world", "nogoals_id": ""})
    assert status == 400, body
    assert json.loads(body)["error"] == "nogoals_needs_id"
