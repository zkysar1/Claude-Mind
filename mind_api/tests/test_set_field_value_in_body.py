"""A field value rides the request body, not the query string ().

THE DEFECT. The update-field wrappers put the value in the URL query. The stdlib HTTP server
refuses a request line over 65,536 bytes with 414, so a text field whose URL-encoded form passed
that size could not be updated again, and an append to it failed after the read.

THE FIX. The wrappers send the value as the request body. set-field and pipeline update-field read
the body first and ?value= second, so a caller that still sends the query is served as before.
The two handlers are mind_api/src/endpoints/store.py (set-field) and
mind_api/src/world/pipeline_write.py (pipeline update-field).

WHAT THESE PIN, against a real server on an isolated tree: the old ceiling from both sides, the
query fallback, that the body wins over a query value, and that every wrapper that sends a value,
and the append helper over it, writes a value past the old ceiling exactly as given.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "core" / "scripts"
CEILING = 65536  # http.server refuses a longer request line with 414

# 65,000 bytes of ordinary text. URL-encoding turns each space into three bytes, so the encoded
# form is well past the ceiling while the raw form is past the 60 KB the append must handle.
BIG = "word " * 13000 + "end."


def _read_jsonl(path: Path):
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _env(project_root: Path) -> dict:
    env = os.environ.copy()
    # World and meta named here so the append helper, which imports the path module, resolves
    # them inside the test tree and never to a live one.
    env.update(MSYS_NO_PATHCONV="1", RT_DIR=str(project_root / "mind_api" / "state"),
               MIND_AGENT="alpha", MIND_RUNTIME_DISABLE_SPAWN="1",
               MIND_WORLD=str(project_root / "world"), MIND_META=str(project_root / "meta"))
    return env


def _run(project_root: Path, argv: list, stdin_data: str = ""):
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                          timeout=60, input=stdin_data, env=_env(project_root))


def _wrapper(project_root: Path, name: str, args: list, stdin_data: str = ""):
    return _run(project_root, [shutil.which("bash") or "bash", (SCRIPTS / name).as_posix()] + args,
                stdin_data)


def _ok(result) -> dict:
    assert result.returncode == 0, result.stderr[-800:]
    return json.loads(result.stdout)


# store -> (its file under the test tree; a long text field; how to make a record; the wrapper that
# updates it, spelled out so the scoped test runner can see that this file exercises it)
_PIPELINE_SEED = {
    "id": "2026-05-12_test-long-value", "title": "Long value record", "stage": "active",
    "horizon": "session", "type": "calibration", "confidence": 0.6,
    "position": "YES this is a valid multi-word active position", "formed_date": "2026-05-12",
    "category": "test-cat", "reflected": False,
}

_STORES = {
    "reasoning-bank": ("world/reasoning-bank.jsonl", "content", {
        "title": "Long value RB", "type": "success", "category": "test-cat",
        "content": "seed", "applies_to": "framework", "tags": ["long"]}, "reasoning-bank-update-field.sh"),
    "guardrails": ("world/guardrails.jsonl", "action_hint", {
        "rule": "long value guard", "category": "test-guard", "trigger_condition": "before a write",
        "source": "long-value-test", "when_to_use": "always", "tags": ["long"]}, "guardrails-update-field.sh"),
    "pattern-signatures": ("world/pattern-signatures.jsonl", "description", {
        "name": "long value pattern", "description": "seed", "conditions": ["cond-a"],
        "expected_outcome": "outcome-z"}, "pattern-signatures-update-field.sh"),
    "spark-questions": ("meta/spark-questions.jsonl", "notes", {
        "type": "question", "text": "seed question?", "category": "surprise"}, "spark-questions-update-field.sh"),
    "pipeline": ("world/pipeline.jsonl", "rationale", None, "pipeline-update-field.sh"),
}


def _make_record(project_root: Path, store: str) -> str:
    record = _STORES[store][2]
    if store == "pipeline":
        (project_root / "world" / "pipeline.jsonl").write_text(
            json.dumps(_PIPELINE_SEED) + "\n", encoding="utf-8")
        return _PIPELINE_SEED["id"]
    return _ok(_wrapper(project_root, f"{store}-add.sh", [], json.dumps(record)))["id"]


def _stored(project_root: Path, store: str, rec_id: str) -> dict:
    path = project_root / _STORES[store][0]
    return next(r for r in _read_jsonl(path) if r["id"] == rec_id)


# --- every wrapper that sends a value ------------------------------------------------------------

@pytest.mark.parametrize("store", list(_STORES))
def test_a_wrapper_writes_a_value_past_the_old_ceiling(running_daemon, store):
    project_root, _ = running_daemon
    rec_id = _make_record(project_root, store)
    field = _STORES[store][1]
    assert len(BIG.encode()) >= 60_000 and len(urllib.parse.quote(BIG, safe="")) > CEILING

    result = _wrapper(project_root, _STORES[store][3], ["--value-stdin", rec_id, field], BIG)

    assert result.returncode == 0, result.stderr[-800:]
    assert _stored(project_root, store, rec_id)[field] == BIG


@pytest.mark.parametrize("store", ["reasoning-bank", "guardrails", "pipeline"])
def test_the_append_helper_appends_to_a_field_past_60_kb(running_daemon, store):
    project_root, _ = running_daemon
    rec_id = _make_record(project_root, store)
    field = _STORES[store][1]
    _ok(_wrapper(project_root, _STORES[store][3], ["--value-stdin", rec_id, field], BIG))

    result = _run(project_root, [sys.executable, str(SCRIPTS / "store-field-append.py"),
                                 "--store", store, rec_id, field, "long-note", "one more line"])

    assert result.returncode == 0, result.stderr[-800:]
    after = _stored(project_root, store, rec_id)[field]
    assert after.startswith(BIG) and "one more line" in after
    assert "[appended:long-note]" in after.splitlines()


# --- the endpoints themselves --------------------------------------------------------------------

def _post(port: int, path: str, query: str, body: str | None):
    """One raw request. Status None means the server dropped the connection mid-request."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request("POST", f"{path}?{query}", body=None if body is None else body.encode(),
                     headers={"X-Mind-Agent": "alpha"})
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8", "replace")
    except (ConnectionError, http.client.HTTPException):
        return None, ""
    finally:
        conn.close()


_ENDPOINTS = {
    "set-field": ("reasoning-bank", "/v1/store/set-field", "store=reasoning-bank&"),
    "pipeline": ("pipeline", "/v1/pipeline/update-field", ""),
}


@pytest.fixture(params=list(_ENDPOINTS))
def endpoint(running_daemon, request):
    project_root, port = running_daemon
    store, path, prefix = _ENDPOINTS[request.param]
    rec_id = _make_record(project_root, store)
    field = _STORES[store][1]
    query = f"{prefix}id={rec_id}&field={field}"

    def read() -> object:
        return _stored(project_root, store, rec_id).get(field)

    return port, path, query, read


def test_the_body_is_read_first_and_the_query_second(endpoint):
    port, path, query, read = endpoint

    assert _post(port, path, query + "&value=from-query", None)[0] == 200
    assert read() == "from-query", "a caller that still sends the query is served"
    assert _post(port, path, query, "from-body")[0] == 200
    assert read() == "from-body"
    assert _post(port, path, query + "&value=from-query", "both-given")[0] == 200
    assert read() == "both-given", "the body wins"


def test_a_request_with_no_value_is_refused_and_nothing_is_written(endpoint):
    port, path, query, read = endpoint
    before = read()

    status, answer = _post(port, path, query, None)

    assert status == 400 and "missing_param" in answer, (status, answer[:300])
    assert read() == before


def test_the_old_ceiling_is_real_for_the_query_and_absent_for_the_body(endpoint):
    port, path, query, read = endpoint
    # "POST " + path + "?" + query + " HTTP/1.1" + CR LF, filled up to exactly the ceiling.
    room = CEILING - len(f"POST {path}?{query}&value= HTTP/1.1\r\n")

    assert _post(port, path, f"{query}&value={'a' * room}", None)[0] == 200
    assert read() == "a" * room
    assert _post(port, path, f"{query}&value={'b' * (room + 1)}", None)[0] in (414, None)
    assert read() == "a" * room, "one byte more and the query form writes nothing"
    assert _post(port, path, query, "b" * (room + 1))[0] == 200
    assert read() == "b" * (room + 1)
