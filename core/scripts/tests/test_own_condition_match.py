"""test_own_condition_match.py -- a query equal to one of an entry's own authored
when_to_use conditions retrieves that entry even when the condition's words are
all shorter than the 5-char text-fallback floor (g-115-11661).

The floor itself is pinned by test_relevance_floor.py and is NOT loosened: only an
EXACT token-list match of an authored condition (>= 2 tokens) is admitted.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_ORIG_WORLD = os.environ.get("MIND_WORLD")
os.environ["MIND_WORLD"] = tempfile.mkdtemp(prefix="own-condition-test-")
_spec = importlib.util.spec_from_file_location("retrieve_owncond_mod", CORE_SCRIPTS / "retrieve.py")
_r = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_r)
if _ORIG_WORLD is None:
    os.environ.pop("MIND_WORLD", None)
else:
    os.environ["MIND_WORLD"] = _ORIG_WORLD

COND = "deciding bid/no-bid"


def _rb(rid="rb-x", when=None, **extra):
    e = {"id": rid, "status": "active", "category": "other", "title": "Zzz qqq",
         "when_to_use": when if when is not None else {"conditions": [COND, "reviewing an RFI"]}}
    e.update(extra)
    return e


def test_floor_alone_misses_the_condition_query():
    """The defect: the same query against an entry with NO condition match scores 1."""
    e = {"id": "rb-y", "status": "active", "title": "deciding"}
    assert _r._query_overlap(e, [COND]) == 1
    assert _r._entry_matches_text(e, [COND]) is False


def test_exact_own_condition_query_is_admitted_and_reserved():
    e = _rb()
    assert _r._entry_matches_text(e, [COND]) is True
    assert _r._query_overlap(e, [COND]) > _r._TEXT_FALLBACK_MIN_OVERLAP


@pytest.mark.parametrize("query", ["bid", "deciding bid", "no-bid", "deciding bid/no-bid now",
                                   "bid/no-bid deciding"])
def test_subset_superset_and_reordered_queries_are_not_admitted(query):
    assert _r._entry_matches_text(_rb(), [query]) is False


def test_case_and_punctuation_are_normalised_like_the_floor():
    assert _r._entry_matches_text(_rb(), ["Deciding BID/No-Bid"]) is True


def test_legacy_bare_string_when_to_use_is_matched():
    assert _r._entry_matches_text(_rb(when="reviewing an RFI"), ["reviewing an RFI"]) is True


def test_conditions_given_as_one_string_is_matched():
    assert _r._entry_matches_text(_rb(when={"conditions": "sla breach"}), ["sla breach"]) is True


def test_single_token_condition_is_not_admitted():
    e = _rb(when={"conditions": ["deploy"]})
    assert _r._entry_matches_text(e, ["deploy"]) is False


def test_non_string_conditions_are_ignored_without_raising():
    e = _rb(when={"conditions": [None, 7, {"x": 1}, COND]})
    assert _r._entry_matches_text(e, [COND]) is True
    assert _r._entry_matches_text(_rb(when=12), [COND]) is False
    assert _r._entry_matches_text({"id": "rb-z"}, [COND]) is False


def test_alternative_queries_take_the_best_one():
    assert _r._query_overlap(_rb(), ["unrelated words", COND]) > _r._TEXT_FALLBACK_MIN_OVERLAP


def test_property_every_authored_condition_returns_its_own_entry():
    conds = ["deciding bid/no-bid", "reviewing an RFI", "sla breach", "nda signature", "jv terms",
             "far clause check", "sow scope review", "pws read"]
    entries = [_rb(rid=f"rb-{i}", when={"conditions": [c]}) for i, c in enumerate(conds)]
    for e in entries:
        c = e["when_to_use"]["conditions"][0]
        assert _r._entry_matches_text(e, [c]) is True, c
        # and no other entry in the sample is admitted by this query
        others = [o["id"] for o in entries if o is not e and _r._entry_matches_text(o, [c])]
        assert others == [], (c, others)


def test_condition_tokens_are_memoised_per_record_object():
    e = _rb(rid="rb-memo")
    first = _r._entry_condition_token_lists(e)
    assert _r._entry_condition_token_lists(e) is first
    fresh = _rb(rid="rb-memo")  # a reloaded store hands out a new object: recompute
    assert _r._entry_condition_token_lists(fresh) is not first
