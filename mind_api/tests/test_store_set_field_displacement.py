"""set-field refuses to write by an id that names more than one record ().

THE DEFECT. When two boxes mint the same id the cross-box merge re-ids one of the two and
stamps it `displaced_from`. Nothing tells the author, whose citations of the old id now name
the OTHER record, and an update-by-id issued afterwards lands on it. Measured on a sibling
world 2026-09-28/29: one guardrail update overwrote the other record's `source` field, and a
content edit of an rb entry was stopped only because the caller happened to assert the old text
first. set-field took only store, id, field and value, so it could not notice; the rb and
guardrail READ paths already did (g-115-6704).

WHAT THESE PIN. Every case below that selects between two behaviours is tried on an input where
the two MUST disagree (guard-3292), and every refusal is checked by the bytes of the store, not
by the status alone: a 409 that still wrote would read as a pass.

  - an unasserted write on an id that has a displacer is refused and changes nothing;
  - the refusal names the record now holding the id, every record re-id'd off it, and the
    content key of each, so the caller can say which it means;
  - the key of the record the id holds lets the write through, and the answer echoes that the
    compare ran (a daemon that predates expect_key ignores it and answers 200, guard-5505);
  - the key of the re-id'd record on the OLD id is refused: that is the author's own mistake;
  - the re-id'd record is writable by ITS id with no key (nothing was displaced off it);
  - a key is enforced even where nothing was displaced, and a malformed, empty or unsupported
    key is a 400 that writes nothing;
  - the displacement notice rides the answer and is never stored.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from mind_api.src.store_registry import STORE_REGISTRY, content_key


def _post(port: int, path: str, query: dict = None, body: bytes = b"",
          *, agent: str = "alpha"):
    qs = urllib.parse.urlencode(query) if query else ""
    url = f"http://127.0.0.1:{port}{path}" + (f"?{qs}" if qs else "")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _set_field(port: int, store: str, rec_id: str, *, field: str = "status",
               value: str = "retired", **extra):
    query = {"store": store, "id": rec_id, "field": field, "value": value}
    query.update(extra)
    status, body = _post(port, "/v1/store/set-field", query)
    return status, json.loads(body)


def _world(project_root: Path, name: str) -> Path:
    return project_root / "world" / name


def _by_id(path: Path, rec_id: str) -> dict:
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.strip() and json.loads(ln).get("id") == rec_id:
            return json.loads(ln)
    raise AssertionError("%s not found on disk in %s" % (rec_id, path.name))


def _mark_displaced(path: Path, rec_id: str, from_id: str) -> None:
    """Stamp what the merge driver stamps on the record it re-ids: displaced_from."""
    out, hit = [], 0
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            rec = json.loads(ln)
            if rec.get("id") == rec_id:
                rec["displaced_from"] = from_id
                hit += 1
            ln = json.dumps(rec, ensure_ascii=True)
        out.append(ln)
    assert hit == 1, "expected exactly one %s to mark, saw %d" % (rec_id, hit)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _rb_rec(**kw) -> dict:
    base = {"title": "probe", "type": "success", "category": "test-cat",
            "content": "probe", "applies_to": "framework"}
    base.update(kw)
    return base


def _guard_rec(**kw) -> dict:
    base = {"rule": "probe", "category": "test-guard",
            "trigger_condition": "probe", "source": "g-115-11557-test"}
    base.update(kw)
    return base


def _rb_pair(running_daemon):
    """rb-700 kept the id; rb-701 was re-id'd OFF rb-700 by a collision. Returns
    (port, store path, key of rb-700, key of rb-701)."""
    project_root, port = running_daemon
    for rid, title, content in (
            ("rb-700", "holder entry about tomato soup", "simmer the tomatoes slowly"),
            ("rb-701", "successor entry about kernel scheduling", "tune the run queue depth")):
        status, body = _post(port, "/v1/store/append", {"store": "reasoning-bank"},
                             json.dumps(_rb_rec(id=rid, title=title, content=content)).encode())
        assert status == 200, body
    path = _world(project_root, "reasoning-bank.jsonl")
    _mark_displaced(path, "rb-701", "rb-700")
    spec = STORE_REGISTRY["reasoning-bank"]
    return (port, path, content_key(spec, _by_id(path, "rb-700")),
            content_key(spec, _by_id(path, "rb-701")))


# ===========================================================================
# The refusal
# ===========================================================================

def test_unasserted_write_on_a_displaced_id_is_refused_and_writes_nothing(running_daemon):
    port, path, _, _ = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _set_field(port, "reasoning-bank", "rb-700")

    assert status == 409, resp
    assert resp["error"] == "displaced_id_unasserted"
    assert "NOTHING WAS WRITTEN" in resp["detail"]
    assert path.read_bytes() == before, "the refused call still changed the store"
    assert _by_id(path, "rb-700").get("status") != "retired"


def test_the_refusal_names_who_holds_the_id_and_who_was_displaced_with_both_keys(running_daemon):
    port, path, key_holder, key_successor = _rb_pair(running_daemon)

    _, resp = _set_field(port, "reasoning-bank", "rb-700")

    detail = resp["detail"]
    assert "rb-701" in detail, detail                 # the record re-id'd off the id
    assert key_holder in detail and key_successor in detail, detail
    assert "expect_key" in detail, detail             # and how to say which one you mean


# ===========================================================================
# The assertion
# ===========================================================================

def test_the_key_of_the_holder_writes_it_echoes_the_check_and_stores_no_notice(running_daemon):
    port, path, key_holder, _ = _rb_pair(running_daemon)
    successor_before = _by_id(path, "rb-701")

    status, resp = _set_field(port, "reasoning-bank", "rb-700", expect_key=key_holder)

    assert status == 200, resp
    assert resp["precondition"] == {"checked": True, "expect_key": key_holder}
    assert resp["record"]["status"] == "retired"
    assert resp["record"]["_displacement_notice"].startswith("AMBIGUOUS ID: rb-700")
    on_disk = _by_id(path, "rb-700")
    assert on_disk["status"] == "retired"
    assert "_displacement_notice" not in on_disk, "the notice is advice, never stored"
    assert _by_id(path, "rb-701") == successor_before, "the other record was modified"


def test_the_key_of_the_displaced_record_on_the_old_id_is_refused(running_daemon):
    """The author's own mistake: they mean rb-701 (their record) but still cite rb-700."""
    port, path, _, key_successor = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _set_field(port, "reasoning-bank", "rb-700", expect_key=key_successor)

    assert status == 409, resp
    assert resp["error"] == "expect_key_mismatch"
    assert "rb-701" in resp["detail"], resp["detail"]   # where their record went
    assert path.read_bytes() == before


def test_the_displaced_record_is_writable_by_its_own_id_without_a_key(running_daemon):
    """Control: the refusal is specific to the id something was displaced OFF."""
    port, path, _, _ = _rb_pair(running_daemon)
    holder_before = _by_id(path, "rb-700")

    status, resp = _set_field(port, "reasoning-bank", "rb-701")

    assert status == 200, resp
    assert "_displacement_notice" not in resp["record"]
    assert "precondition" not in resp, "no key was sent, so no compare ran to echo"
    assert _by_id(path, "rb-701")["status"] == "retired"
    assert _by_id(path, "rb-700") == holder_before


def test_a_key_is_enforced_even_where_nothing_was_displaced(running_daemon):
    port, path, key_holder, _ = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _set_field(port, "reasoning-bank", "rb-701", expect_key=key_holder)

    assert status == 409, resp
    assert resp["error"] == "expect_key_mismatch"
    assert "No record was re-id'd off rb-701" in resp["detail"], resp["detail"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("bad", ["", "zz", "g" * 16, "0123456789abcde", "0123456789abcdef0"])
def test_a_malformed_or_empty_key_is_a_400_that_writes_nothing(running_daemon, bad):
    port, path, _, _ = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _set_field(port, "reasoning-bank", "rb-701", expect_key=bad)

    assert status == 400, resp
    assert resp["error"] == "invalid_expect_key"
    assert path.read_bytes() == before


def test_a_store_with_no_identity_fields_refuses_a_key(running_daemon):
    _, port = running_daemon

    status, resp = _set_field(port, "journal", "1", field="note", value="x",
                              expect_key="0" * 16)

    assert status == 400, resp
    assert resp["error"] == "expect_key_unsupported"


def test_a_write_by_id_where_nothing_was_displaced_is_unchanged(running_daemon):
    """Control for every refusal above: no displacer and no key behaves as it always did."""
    project_root, port = running_daemon
    status, body = _post(port, "/v1/store/append", {"store": "reasoning-bank"},
                         json.dumps(_rb_rec(id="rb-702", title="plain entry")).encode())
    assert status == 200, body

    status, resp = _set_field(port, "reasoning-bank", "rb-702")

    assert status == 200, resp
    assert set(resp) == {"ok", "record"}
    assert _by_id(_world(project_root, "reasoning-bank.jsonl"), "rb-702")["status"] == "retired"


# ===========================================================================
# The second store: guardrails (same endpoint, its own identity fields and validator)
# ===========================================================================

def test_guardrails_refuse_then_accept_the_key(running_daemon):
    project_root, port = running_daemon
    for gid, rule in (("guard-700", "check the oven timer before leaving the kitchen"),
                      ("guard-701", "read the whole diff before approving a merge")):
        status, body = _post(port, "/v1/store/append", {"store": "guardrails"},
                             json.dumps(_guard_rec(id=gid, rule=rule)).encode())
        assert status == 200, body
    path = _world(project_root, "guardrails.jsonl")
    _mark_displaced(path, "guard-701", "guard-700")
    key = content_key(STORE_REGISTRY["guardrails"], _by_id(path, "guard-700"))
    before = path.read_bytes()

    status, resp = _set_field(port, "guardrails", "guard-700")
    assert status == 409, resp
    assert resp["error"] == "displaced_id_unasserted"
    assert path.read_bytes() == before

    status, resp = _set_field(port, "guardrails", "guard-700", expect_key=key)
    assert status == 200, resp
    assert _by_id(path, "guard-700")["status"] == "retired"
    assert _by_id(path, "guard-701").get("status") != "retired"


# ===========================================================================
# content_key
# ===========================================================================

def test_content_key_names_the_record_not_its_id_its_counters_or_its_other_fields():
    spec = STORE_REGISTRY["reasoning-bank"]
    rec = {"id": "rb-1", "created": "2026-09-28T19:02:11", "title": "t", "content": "c",
           "utilization": {"times_helpful": 0}}
    key = content_key(spec, rec)

    assert len(key) == 16 and int(key, 16) >= 0
    moved = dict(rec, id="rb-9", displaced_from="rb-1", content="edited",
                 utilization={"times_helpful": 5})
    assert content_key(spec, moved) == key, "a re-id, a counter or a content edit changed the key"
    assert content_key(spec, dict(rec, title="other")) != key
    assert content_key(spec, dict(rec, created="2026-09-28T19:02:12")) != key
    assert content_key(STORE_REGISTRY["journal"], rec) is None


def test_the_key_fields_are_the_merge_identity_of_each_keyed_store():
    """Hand-kept mirror of coordination_merge's identity functions. The superset direction
    (every identity field is immutable) is pinned by test_identity_key_immutability; this pins
    the other one: a field added to immutable_fields that is NOT identity would change every
    key already issued, and a caller holding one would be refused."""
    assert {name: sorted(spec.immutable_fields) for name, spec in STORE_REGISTRY.items()
            if spec.immutable_fields} == {
        "reasoning-bank": ["created", "title"],
        "guardrails": ["created", "rule"],
        "pattern-signatures": ["created", "name"],
        "spark-questions": ["text"],
    }


# ===========================================================================
# The add side: the key rides the append answer
# ===========================================================================

def _reid_pair(path: Path, kept_id: str, moved_id: str, moved_to: str) -> None:
    """What the merge does when two boxes minted the same id: the record that LOST it
    (moved_id here, which its author still cites as kept_id) is moved to a fresh id and stamped
    displaced_from, and the other record holds the contested id."""
    out, hit = [], 0
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            rec = json.loads(ln)
            if rec.get("id") == kept_id:        # the author's record, moved off the id
                rec["id"], rec["displaced_from"] = moved_to, kept_id
                hit += 1
            elif rec.get("id") == moved_id:     # the other record takes the contested id
                rec["id"] = kept_id
                hit += 1
            ln = json.dumps(rec, ensure_ascii=True)
        out.append(ln)
    assert hit == 2
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def test_append_returns_the_content_key_of_the_record_it_stored(running_daemon):
    project_root, port = running_daemon
    for store, fname, rec in (
            ("reasoning-bank", "reasoning-bank.jsonl", _rb_rec(id="rb-720", title="stored entry")),
            ("guardrails", "guardrails.jsonl", _guard_rec(id="guard-720", rule="a stored rule"))):
        status, body = _post(port, "/v1/store/append", {"store": store}, json.dumps(rec).encode())
        assert status == 200, body
        resp = json.loads(body)
        stored = _by_id(_world(project_root, fname), rec["id"])
        assert resp["content_key"] == content_key(STORE_REGISTRY[store], stored)
        assert "content_key" not in stored, "the key is derived, never stored"
        assert "content_key" not in resp["record"]


def test_a_store_with_no_identity_fields_answers_append_exactly_as_before(running_daemon):
    _, port = running_daemon
    rec = {"session": 41, "date": "2026-05-15",
           "journal_file": "alpha/journal/2026/05/2026-05-15.md"}

    status, body = _post(port, "/v1/store/append", {"store": "journal"}, json.dumps(rec).encode())

    assert status == 200, body
    assert set(json.loads(body)) == {"ok", "record"}


def test_the_key_from_the_add_finds_the_authors_record_after_a_re_id(running_daemon):
    """The defect end to end. The author adds A and keeps its key; a merge re-ids A off the id and
    another record B holds it; the author, still citing the old id, writes."""
    project_root, port = running_daemon
    keys = {}
    for rid, title in (("rb-730", "author entry about herbs"), ("rb-731", "other entry about routers")):
        status, body = _post(port, "/v1/store/append", {"store": "reasoning-bank"},
                             json.dumps(_rb_rec(id=rid, title=title)).encode())
        assert status == 200, body
        keys[rid] = json.loads(body)["content_key"]
    path = _world(project_root, "reasoning-bank.jsonl")
    _reid_pair(path, kept_id="rb-730", moved_id="rb-731", moved_to="rb-732")
    before = path.read_bytes()

    # the author's key on the OLD id: that id is now somebody else's record
    status, resp = _set_field(port, "reasoning-bank", "rb-730", expect_key=keys["rb-730"])
    assert status == 409 and resp["error"] == "expect_key_mismatch", resp
    assert "rb-732" in resp["detail"], "the refusal must say where the author's record went"
    # no key at all: the id names two records, so the write cannot choose
    status, resp = _set_field(port, "reasoning-bank", "rb-730")
    assert status == 409 and resp["error"] == "displaced_id_unasserted", resp
    assert path.read_bytes() == before, "a refusal changed the store"

    # the same key on the id the record moved TO finds it
    status, resp = _set_field(port, "reasoning-bank", "rb-732", expect_key=keys["rb-730"])
    assert status == 200, resp
    assert _by_id(path, "rb-732")["status"] == "retired"
    assert _by_id(path, "rb-730").get("status") != "retired", "the other record was written"

    # and the other record's author, asserting their own key on the id they hold, is let through
    status, resp = _set_field(port, "reasoning-bank", "rb-730", expect_key=keys["rb-731"], field="tags", value="[\"x\"]")
    assert status == 200, resp
    assert _by_id(path, "rb-730")["tags"] == ["x"]
