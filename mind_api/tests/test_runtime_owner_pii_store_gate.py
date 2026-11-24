"""Daemon routes through the owner-address store gate (, guard-4061).

owner_pii_store_gate refuses, inside _fileops, a write to one of the five authored stores that would ADD the
owner's personal address in full. The daemon is where most of those writes land, so this suite pins what a CALLER
sees and the one place that could hide a refusal:

  * a refusal is an HTTP 400 owner_address_refused that carries the shape form to write instead, never a 500
    internal_error (a 500 reads as a daemon fault and sends an agent to file an infrastructure blocker);
  * the store is byte-identical afterwards and nothing is left beside it;
  * the shaped form, and an address that is not the owner's, write normally (BOTH DIRECTIONS, rb-8987);
  * every endpoint-local _atomic_write_jsonl wrapper reaches the same gate, and the experience store, which is
    written by a mover and is outside the gate's scope on purpose, does not.

The daemon runs IN-PROCESS (running_daemon), so monkeypatch.setenv reaches the handler on the next request.
Fixtures use the reserved example.com and example.org domains only; the real owner address appears nowhere in this file.
"""
from __future__ import annotations

import importlib
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

OWNER = "operator@example.com"
SHAPED = "o***@e***.com"
OTHER = "ops@example.org"       # a work/role address: guard-4061 permits it in full


def _post(port, path, query, body=b"", *, agent="alpha"):
    qs = urllib.parse.urlencode(query) if query else ""
    url = ("http://127.0.0.1:%d%s?%s" % (port, path, qs)) if qs else ("http://127.0.0.1:%d%s" % (port, path))
    data = body if isinstance(body, bytes) else body.encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _append(port, store, rec):
    return _post(port, "/v1/store/append", {"store": store}, json.dumps(rec).encode("utf-8"))


def _bytes(path: Path):
    return path.read_bytes() if path.exists() else None


# Made-up vocabulary: the near-duplicate refusal must not be what stops a record.
def _guard_rec(tag, **kw):
    base = {
        "rule": "before the %s zorblax manifold is quindled always bleed the %s wumpus line" % (tag, tag),
        "category": "test-guard",
        "trigger_condition": "before any %s quindle" % tag,
        "source": "g-115-15557-test",
        "tags": ["pii-store-gate-test"],
    }
    base.update(kw)
    return base


def _rb_rec(tag, **kw):
    base = {
        "title": "The %s zorblax manifold needs its wumpus line bled first" % tag,
        "type": "success",
        "category": "test-cat",
        "content": "A %s quindle run skipped the bleed and the gauge drifted." % tag,
        "applies_to": "framework",
        "tags": ["pii-store-gate-test"],
    }
    base.update(kw)
    return base


def _sig_rec(tag, **kw):
    base = {
        "name": "The %s zorblax manifold wants its wumpus line bled" % tag,
        "description": "A %s quindle run that skips the bleed lets the gauge drift." % tag,
        "conditions": ["a %s quindle run" % tag],
        "expected_outcome": "the gauge drifts",
    }
    base.update(kw)
    return base


def _aspiration(asp_id, description):
    return {"id": asp_id, "title": "Test aspiration", "status": "active", "priority": "MEDIUM",
            "archived": False,
            "goals": [{"id": "g-%s-01" % asp_id[4:], "title": "Goal for %s" % asp_id, "status": "pending",
                       "origin_signal": "user_directive", "description": description}]}


@pytest.fixture(autouse=True)
def _owner_env(monkeypatch):
    monkeypatch.setenv("USER_EMAIL", OWNER)
    monkeypatch.delenv("MIND_API_DESIGNATED_MINTER", raising=False)
    # keep this file's gate calls out of the production firings store when the session also collects a module that
    # sets GATE_LOG_ALLOW_PYTEST=1 at import (, ; same fixture in test_owner_pii_store_gate.py)
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)


@pytest.fixture
def gate_rows(monkeypatch):
    import _gate_log
    seen = []
    monkeypatch.setattr(_gate_log, "log", lambda gate_id, decision, **kw: seen.append((gate_id, decision, kw)))
    return seen


# --- the refusal, as a caller sees it ------------------------------------------------------------------------

# The three fields that cannot be repaired after the write (a guardrail rule, a reasoning-bank title, a pattern-signature
# name): for them the add path is the only control that can work.
IMMUTABLE_FIELDS = [
    pytest.param("guardrails", _guard_rec, "rule", "guardrails.jsonl", id="guardrail-rule"),
    pytest.param("reasoning-bank", _rb_rec, "title", "reasoning-bank.jsonl", id="reasoning-bank-title"),
    pytest.param("pattern-signatures", _sig_rec, "name", "pattern-signatures.jsonl", id="pattern-signature-name"),
]


@pytest.mark.parametrize("store,build,field,fname", IMMUTABLE_FIELDS)
def test_an_add_that_carries_the_address_in_an_immutable_field_is_a_400_and_writes_nothing(
        store, build, field, fname, running_daemon, gate_rows):
    root, port = running_daemon
    path = root / "world" / fname
    before = _bytes(path)
    status, body = _append(port, store, build("alpha", **{field: "mail " + OWNER + " about the zorblax manifold"}))
    assert status == 400, body
    resp = json.loads(body)
    text = json.dumps(resp)
    assert "owner_address_refused" in text and SHAPED in text
    assert OWNER not in body and OWNER.upper() not in body
    assert _bytes(path) == before
    assert not list((root / "world").glob("*.tmp"))
    assert [(g, d) for g, d, _ in gate_rows] == [("owner-pii-store-gate", "block")]
    assert gate_rows[0][2]["extra"]["store"] == fname and OWNER not in json.dumps(gate_rows[0][2])


@pytest.mark.parametrize("store,build,field,fname", IMMUTABLE_FIELDS)
def test_the_shaped_form_and_another_address_are_stored(store, build, field, fname, running_daemon, gate_rows):
    root, port = running_daemon
    for tag, text in (("beta", "mail " + SHAPED + " about the zorblax manifold"),
                      ("gamma", "mail " + OTHER + " about the zorblax manifold")):
        status, body = _append(port, store, build(tag, **{field: text}))
        assert status == 200, body
        assert json.loads(body)["record"][field] == text
    assert OWNER not in (root / "world" / fname).read_text(encoding="utf-8")
    assert gate_rows == []          # a clean scan leaves no row


def test_an_aspiration_whose_goal_carries_the_address_is_a_400_and_writes_nothing(running_daemon):
    root, port = running_daemon
    path = root / "world" / "aspirations.jsonl"
    before = _bytes(path)
    status, body = _post(port, "/v1/aspirations/add", {"source": "world"},
                         json.dumps(_aspiration("asp-950", "reply to " + OWNER + " today")))
    assert status == 400, body
    assert "owner_address_refused" in body and SHAPED in body and OWNER not in body
    assert _bytes(path) == before
    status, body = _post(port, "/v1/aspirations/add", {"source": "world"},
                         json.dumps(_aspiration("asp-950", "reply to " + SHAPED + " today")))
    assert status == 200, body
    assert OWNER not in path.read_text(encoding="utf-8")


def test_an_edit_that_leaves_an_existing_occurrence_alone_is_not_refused(running_daemon):
    """The net-increase rule through the daemon: a store that already carries one occurrence (written here
    straight to disk, as an old leak would be) takes an unrelated update without a refusal."""
    root, port = running_daemon
    path = root / "world" / "aspirations.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    asp = _aspiration("asp-951", "old leak " + OWNER)
    path.write_text(json.dumps(asp) + "\n", encoding="utf-8")
    status, body = _post(port, "/v1/aspirations/add", {"source": "world"}, json.dumps(_aspiration("asp-952", "fine")))
    assert status == 200, body      # the add rewrites the whole file and keeps the old occurrence: count unchanged
    assert path.read_text(encoding="utf-8").count(OWNER) == 1


# --- every wrapper funnels through the one gate -----------------------------------------------------------------

WRAPPERS = [
    pytest.param("mind_api.src.endpoints.aspirations_write", "aspirations.jsonl", id="aspirations_write"),
    pytest.param("mind_api.src.endpoints.store", "guardrails.jsonl", id="store"),
    pytest.param("mind_api.src.world.pipeline_write", "pipeline.jsonl", id="pipeline_write"),
    pytest.param("mind_api.src.world.pattern_signatures_write", "pattern-signatures.jsonl",
                 id="pattern_signatures_write"),
]


@pytest.mark.parametrize("module,fname", WRAPPERS)
def test_each_endpoint_wrapper_reaches_the_gate(module, fname, tmp_path):
    import owner_pii_store_gate as gate
    mod = importlib.import_module(module)
    p = tmp_path / fname
    with pytest.raises(gate.OwnerPiiRefused):
        mod._atomic_write_jsonl(p, [{"id": "x-1", "note": "ping " + OWNER}])
    assert not p.exists()
    mod._atomic_write_jsonl(p, [{"id": "x-1", "note": "ping " + SHAPED}])
    assert SHAPED in p.read_text(encoding="utf-8")


def test_the_experience_store_is_outside_the_gate_on_purpose(tmp_path):
    mod = importlib.import_module("mind_api.src.endpoints.experience_write")
    p = tmp_path / "experience.jsonl"
    mod._atomic_write_jsonl(p, [{"id": "exp-1", "note": "ping " + OWNER}])
    assert OWNER in p.read_text(encoding="utf-8")
