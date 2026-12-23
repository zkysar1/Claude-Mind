"""GET /v1/spark-questions/read: the category= and brief=1 modifiers (item 379).

The spark step used to print every active question in full and keep, by eye, the
ones in seven named categories, reading only id, category and text. These
modifiers let the endpoint do that: category= narrows active / candidates / all,
brief=1 keeps the three fields. A filtered read never answers a blind read with
[]: an unknown category is a 400, a missing or empty store a 503.

Every test calls the endpoint function in-process on a temp META dir; no daemon,
no port, no live store.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from mind_api.src.meta import spark_questions

RECORDS = [
    {"id": "sq-003", "type": "question", "status": "active", "category": "transfer",
     "text": "Could this transfer?", "times_asked": 9, "sparks_generated": 2,
     "yield_rate": 0.22},
    {"id": "sq-004", "type": "question", "status": "active", "category": "surprise",
     "text": "Did it surprise us?", "times_asked": 4, "sparks_generated": 0,
     "yield_rate": 0.0},
    {"id": "sq-007", "type": "question", "status": "active",
     "category": "aspiration_generation", "text": "A new aspiration?",
     "times_asked": 3, "sparks_generated": 1, "yield_rate": 0.33},
    {"id": "sq-011", "type": "question", "status": "retired",
     "category": "forward_prediction", "text": "What would break?",
     "times_asked": 30, "sparks_generated": 0, "yield_rate": 0.0},
    {"id": "sq-c02", "type": "candidate", "status": "candidate",
     "category": "contradiction", "text": "Does this contradict a belief?"},
]


def _ctx(meta: Path, **query) -> SimpleNamespace:
    return SimpleNamespace(paths=SimpleNamespace(meta=meta), query=query)


def _store(tmp_path: Path, records=RECORDS) -> Path:
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "spark-questions.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return meta


def _body(resp):
    return json.loads(resp.body.decode("utf-8"))


def test_active_category_keeps_only_named_categories(tmp_path):
    resp = spark_questions.read(_ctx(_store(tmp_path), active="1",
                                     category="transfer,surprise"))
    assert resp.status == 200
    assert [r["id"] for r in _body(resp)] == ["sq-003", "sq-004"]


def test_active_category_drops_a_retired_question_in_a_named_category(tmp_path):
    # forward_prediction is known (sq-011 carries it) but sq-011 is retired, so
    # the answer is an honest [] with 200, not an error.
    resp = spark_questions.read(_ctx(_store(tmp_path), active="1",
                                     category="forward_prediction"))
    assert resp.status == 200
    assert _body(resp) == []


def test_brief_keeps_exactly_id_category_text(tmp_path):
    resp = spark_questions.read(_ctx(_store(tmp_path), active="1", brief="1"))
    rows = _body(resp)
    assert resp.status == 200
    assert [r["id"] for r in rows] == ["sq-003", "sq-004", "sq-007"]
    assert all(list(r) == ["id", "category", "text"] for r in rows)
    assert rows[2] == {"id": "sq-007", "category": "aspiration_generation",
                       "text": "A new aspiration?"}


def test_brief_and_category_compose_with_candidates(tmp_path):
    resp = spark_questions.read(_ctx(_store(tmp_path), candidates="1", brief="1",
                                     category="contradiction"))
    assert _body(resp) == [{"id": "sq-c02", "category": "contradiction",
                            "text": "Does this contradict a belief?"}]


def test_category_alone_filters_every_record(tmp_path):
    resp = spark_questions.read(_ctx(_store(tmp_path),
                                     category="forward_prediction,contradiction"))
    assert [r["id"] for r in _body(resp)] == ["sq-011", "sq-c02"]


def test_unknown_category_is_400_naming_it(tmp_path):
    resp = spark_questions.read(_ctx(_store(tmp_path), active="1",
                                     category="transfer,self_evolutoin"))
    assert resp.status == 400
    err = _body(resp)
    assert err["error"] == "unknown_category"
    assert "self_evolutoin" in err["detail"]
    assert "transfer" in err["detail"]  # the known list names the real ones


def test_missing_store_is_503_not_an_empty_list(tmp_path):
    meta = tmp_path / "meta"
    meta.mkdir()
    for query in ({"active": "1", "brief": "1"},
                  {"active": "1", "category": "transfer"}):
        resp = spark_questions.read(_ctx(meta, **query))
        assert resp.status == 503, query
        assert _body(resp)["error"] == "store_unreadable"


def test_store_with_no_readable_record_is_503(tmp_path):
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "spark-questions.jsonl").write_text("\n", encoding="utf-8")
    resp = spark_questions.read(_ctx(meta, active="1", brief="1"))
    assert resp.status == 503


def test_empty_category_list_is_400(tmp_path):
    resp = spark_questions.read(_ctx(_store(tmp_path), active="1", category=" , "))
    assert resp.status == 400
    assert _body(resp)["error"] == "bad_category"


def test_modifiers_refuse_id_and_summary(tmp_path):
    meta = _store(tmp_path)
    for query in ({"id": "sq-003", "brief": "1"}, {"summary": "1", "category": "transfer"}):
        resp = spark_questions.read(_ctx(meta, **query))
        assert resp.status == 400, query
        assert _body(resp)["error"] == "bad_combination"


def test_brief_without_a_population_is_missing_flag(tmp_path):
    resp = spark_questions.read(_ctx(_store(tmp_path), brief="1"))
    assert resp.status == 400
    assert _body(resp)["error"] == "missing_flag"


def test_plain_active_is_unchanged(tmp_path):
    # Without a modifier the full records come back, and a missing store still
    # answers [] as before: the new refusals cover only the new modifiers.
    resp = spark_questions.read(_ctx(_store(tmp_path), active="1"))
    assert _body(resp)[0] == RECORDS[0]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _body(spark_questions.read(_ctx(empty, active="1"))) == []
