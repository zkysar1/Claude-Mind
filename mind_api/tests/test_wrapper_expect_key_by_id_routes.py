"""The increment and replace wrappers against a REAL daemon over a displaced id ().

test_store_displacement_by_id_routes.py pins the daemon and test_increment_replace_expect_key.py pins
the wrappers against a stub; neither crosses the seam between them, where a renamed query parameter
or a changed echo shape would leave both green. These cases run the full wrapper -> daemon -> file
cycle in isolated tmp dirs (never the live world), over a pair the way a cross-box merge leaves it:
the author's record A moved to a fresh id and stamped displaced_from, and another record B holding
the id A was minted under. The author, citing the old id, writes with the key the add printed.
"""
from __future__ import annotations

import json

import pytest

from mind_api.tests.test_wrapper_content_key import _by_id, _records, _run_wrapper

COUNTER = "utilization.times_helpful"


@pytest.fixture(autouse=True)
def _embedded_counter_lane(monkeypatch):
    """The in-process daemon must write the content record, not the counter spool."""
    monkeypatch.delenv("UTILIZATION_COUNTERS_SPOOLED", raising=False)


def _add(project_root, script, rec):
    r = _run_wrapper(project_root, script, [], stdin_data=json.dumps(rec))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _re_id(path, moved_id, a_id, b_id):
    """The merge: A moves to a fresh id (stamped), B holds the id A was minted under."""
    lines = []
    for rec in _records(path):
        if rec["id"] == a_id:
            rec["id"], rec["displaced_from"] = moved_id, a_id
        elif rec["id"] == b_id:
            rec["id"] = a_id
        lines.append(json.dumps(rec, ensure_ascii=True))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _pair(project_root, add_script, fname, moved_id, recs):
    """Add A and B through the real add script and re-id A. Returns (path, A's add answer, B's)."""
    a, b = (_add(project_root, add_script, rec) for rec in recs)
    path = project_root / "world" / fname
    _re_id(path, moved_id, a["id"], b["id"])
    return path, a, b


INCREMENTS = [
    ("reasoning-bank-increment.sh", "reasoning-bank-add.sh", "reasoning-bank.jsonl", "rb-9001",
     [{"title": "author entry about herbs", "type": "success", "category": "test-cat",
       "content": "dry the basil first.", "applies_to": "framework"},
      {"title": "other entry about routers", "type": "success", "category": "test-cat",
       "content": "tune the run queue.", "applies_to": "framework"}]),
    ("guardrails-increment.sh", "guardrails-add.sh", "guardrails.jsonl", "guard-9001",
     [{"rule": "key probe: label every jar before storing it", "category": "test-guard",
       "trigger_condition": "before storing", "source": "g-115-15964-test", "when_to_use": "always"},
      {"rule": "key probe: read the whole diff before approving", "category": "test-guard",
       "trigger_condition": "before approving", "source": "g-115-15964-test",
       "when_to_use": "always"}]),
]


@pytest.mark.parametrize("wrapper,add,fname,moved,recs", INCREMENTS, ids=[i[0] for i in INCREMENTS])
def test_an_increment_by_the_old_id_is_refused_and_by_the_new_id_with_the_key_is_written(
        running_daemon, wrapper, add, fname, moved, recs):
    project_root, _ = running_daemon
    path, a, b = _pair(project_root, add, fname, moved, recs)
    before = path.read_bytes()

    # no key: the old id names two records, so the increment cannot choose
    r = _run_wrapper(project_root, wrapper, [a["id"], COUNTER])
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "displaced_id_unasserted" in r.stderr, r.stderr
    # the author's key on the old id: refused, and says where the record went
    r = _run_wrapper(project_root, wrapper, [a["id"], COUNTER, "--expect-key", a["content_key"]])
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "expect_key_mismatch" in r.stderr and moved in r.stderr, r.stderr
    assert path.read_bytes() == before, "a refusal changed the store"

    # the same key on the id the record moved to: written, with the proof the compare ran
    r = _run_wrapper(project_root, wrapper, [moved, COUNTER, "--expect-key", a["content_key"]])
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert "precondition_checked record-key=" + a["content_key"] in r.stderr, r.stderr
    assert _by_id(path, moved)["utilization"]["times_helpful"] == 1
    assert _by_id(path, a["id"])["utilization"]["times_helpful"] == 0, "the other record was credited"


def test_a_replace_by_the_old_id_is_refused_and_by_the_new_id_with_the_key_is_written(running_daemon):
    project_root, _ = running_daemon
    moved = "sig-9001"
    path, a, b = _pair(project_root, "pattern-signatures-add.sh", "pattern-signatures.jsonl", moved, [
        {"name": "author pattern about herbs", "description": "a probe", "conditions": ["c-a"],
         "expected_outcome": "o-z"},
        {"name": "other pattern about routers", "description": "another probe", "conditions": ["c-b"],
         "expected_outcome": "o-y"}])
    holder_before = _by_id(path, a["id"])
    authors = dict(_by_id(path, moved))
    authors["description"] = "replaced description"
    before = path.read_bytes()

    # the author writes from memory under the OLD id
    body = json.dumps(dict(authors, id=a["id"]))
    r = _run_wrapper(project_root, "pattern-signatures-update.sh", [a["id"]], stdin_data=body)
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "displaced_id_unasserted" in r.stderr, r.stderr
    r = _run_wrapper(project_root, "pattern-signatures-update.sh",
                     [a["id"], "--expect-key", a["content_key"]], stdin_data=body)
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "expect_key_mismatch" in r.stderr and moved in r.stderr, r.stderr
    assert path.read_bytes() == before, "a refusal changed the store"

    # the same record under the id it moved to, with its key: written
    r = _run_wrapper(project_root, "pattern-signatures-update.sh",
                     [moved, "--expect-key", a["content_key"]],
                     stdin_data=json.dumps(dict(authors, id=moved)))
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert "precondition_checked record-key=" + a["content_key"] in r.stderr, r.stderr
    assert _by_id(path, moved)["description"] == "replaced description"
    assert _by_id(path, a["id"]) == holder_before, "the other record was overwritten"


def test_a_record_outcome_by_the_old_id_is_refused_and_by_the_new_id_with_the_key_is_written(
        running_daemon):
    """record_outcome (pattern_signatures_write.py) is a by-id write outside store.py, and used to
    bump the outcome counters of whichever record kept the id, with no displacer check and no
    expect_key (mind-code-findings 2026-12-10 midday). It must refuse the same way."""
    project_root, _ = running_daemon
    moved = "sig-9002"
    path, a, b = _pair(project_root, "pattern-signatures-add.sh", "pattern-signatures.jsonl", moved, [
        {"name": "author outcome pattern about herbs", "description": "a probe",
         "conditions": ["c-a"], "expected_outcome": "o-z"},
        {"name": "other outcome pattern about routers", "description": "another probe",
         "conditions": ["c-b"], "expected_outcome": "o-y"}])
    holder_before = _by_id(path, a["id"])
    before = path.read_bytes()

    # no key: the old id names two records, so the outcome cannot choose
    r = _run_wrapper(project_root, "pattern-signatures-record-outcome.sh", [a["id"], "CONFIRMED"])
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "displaced_id_unasserted" in r.stderr, r.stderr
    # the author's key on the old id: refused, and says where the record went
    r = _run_wrapper(project_root, "pattern-signatures-record-outcome.sh",
                     [a["id"], "CONFIRMED", "--expect-key", a["content_key"]])
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "expect_key_mismatch" in r.stderr and moved in r.stderr, r.stderr
    assert path.read_bytes() == before, "a refusal changed the store"

    # the same key on the id the record moved to: written, with the proof the compare ran
    r = _run_wrapper(project_root, "pattern-signatures-record-outcome.sh",
                     [moved, "CONFIRMED", "--expect-key", a["content_key"]])
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert "precondition_checked record-key=" + a["content_key"] in r.stderr, r.stderr
    assert _by_id(path, moved)["outcome_stats"]["total"] == 1
    assert _by_id(path, a["id"]) == holder_before, "the other record was credited"
