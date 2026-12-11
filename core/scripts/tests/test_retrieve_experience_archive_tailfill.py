""" — experience retrieval reads experience-archive.jsonl as a
READ-ONLY tail-fill, and the g-115-8750 no_claim guard stays NARROW.

Shape (b) of g-115-4970, DECIDED 2026-08-12 and landed here: 45 experience
categories return ZERO on retrieval today because every record in them has aged
into the archive. `load_experiences` now derives the archive path from EXP_PATH
at CALL time (guard-130: the daemon twin re-binds `_r.EXP_PATH` per request and
calls this function, so a derived path follows the re-bind for free; a second
module-level constant would need its own re-bind line) and appends archive
records AFTER the live sort — stable sort, archive retrieval_count==0, so
tail-fill never displaces a proven live record.

Three contract families pinned here:

  * TAIL-FILL: an archive-only category returns non-zero (was 0); a saturated
    category (live >= depth limit) is UNCHANGED — archive records only fill the
    remainder; a retired_reason record is skipped at read (g-115-11646
    contract, experience.md § Retiring a Record); a same-id record that exists
    in both files appears once.
  * READ-ONLY: a non-read-only retrieval that selects archive records never
    writes the archive — the bump is _locked_bump_jsonl(EXP_PATH, ...), a
    hardcoded LIVE path that no-ops on ids absent from it (shape (c) was
    rejected: never re-arm the one-way door, guard-731).
  * NO_CLAIM GUARD NARROWNESS (ADJACENT_GAP_2026_09_04T1333, from the
    g-115-8750 close): the bump's `except _no_claim_error_types()` catches ONLY
    the backend's no_claim type — empty tuple on local, so a local-backend call
    that raises a NON-no_claim error must still PROPAGATE. A careless widening
    to `except Exception` would destroy that narrowness while every happy-path
    test stayed green. The EMPTY-list assertion is the load-bearing one: it
    proves the guard is SELECTIVE, not skipping unconditionally.

Reachable-red (guard-1475): with the archive read absent,
test_archive_only_category_returns_nonzero and
test_retired_reason_record_is_skipped FAIL; with the bump guard widened to
`except Exception`, test_non_no_claim_error_still_propagates FAILS.
"""

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _experience_stats_spool as es  # noqa: E402

QUERY_CAT = "target-cat"
ARCHIVE_NAME = "experience-archive.jsonl"


@pytest.fixture(autouse=True)
def _local_backend(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "local")


def _rec(rid, category, created, retrieval_count=0, archived=False, **extra):
    r = {"id": rid, "type": "goal_execution", "category": category,
         "summary": "seed " + rid, "created": created,
         "archived": archived,
         "retrieval_stats": {"retrieval_count": retrieval_count,
                             "times_useful": 0, "times_noise": 0,
                             "utility_ratio": 0.0, "last_retrieved": None}}
    r.update(extra)
    return r


def _write_store(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records),
                    encoding="utf-8")


def _ids(rows):
    return [r["id"] for r in rows]


def _load_retrieve(tmp_path):
    """Load retrieve.py against a tmp world with no bound agent (the same env
    guard test_retrieve_experiences_goal_union uses), then the caller points
    EXP_PATH at a tmp store — the derived archive path follows it by name."""
    orig = {k: os.environ.get(k) for k in ("MIND_WORLD", "MIND_AGENT")}
    world = tmp_path / "world"
    world.mkdir()
    os.environ["MIND_WORLD"] = str(world)
    os.environ.pop("MIND_AGENT", None)
    try:
        spec = importlib.util.spec_from_file_location(
            "retrieve_exp_archive_tailfill_test", SCRIPTS / "retrieve.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in orig.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@pytest.fixture
def store(tmp_path):
    """A live file with one category-matched record, and an archive beside it
    (same directory — the derived path) with: a category-matched record, a
    retired_reason record (same category), and a same-id record that also
    lives in the live file."""
    path = tmp_path / "experience.jsonl"
    _write_store(path, [
        _rec("exp-live-1", QUERY_CAT, "2026-08-01T10:00:00",
             retrieval_count=7),
    ])
    archive = tmp_path / ARCHIVE_NAME
    _write_store(archive, [
        _rec("exp-arch-1", QUERY_CAT, "2026-07-01T10:00:00", archived=True),
        _rec("exp-arch-retired", QUERY_CAT, "2026-06-15T10:00:00",
             archived=True, retired_reason="superseded by exp-arch-1"),
        _rec("exp-live-1", QUERY_CAT, "2026-05-01T10:00:00", archived=True,
             retrieval_count=99),
    ])
    return path


@pytest.fixture
def r(tmp_path, store, monkeypatch):
    mod = _load_retrieve(tmp_path)
    monkeypatch.setattr(mod, "EXP_PATH", store)
    return mod


# --- tail-fill ---------------------------------------------------------------

def test_archive_only_category_returns_nonzero(tmp_path, monkeypatch):
    """The headline outcome: a category whose ONLY records are in the archive
    returns non-zero (was 0 before the widening). Built in its own directory
    so no other fixture's archive interferes with the derived path."""
    mod = _load_retrieve(tmp_path)
    d = tmp_path / "agent-x"
    d.mkdir()
    live = d / "experience.jsonl"
    _write_store(live, [])
    _write_store(d / ARCHIVE_NAME, [
        _rec("exp-arch-1", QUERY_CAT, "2026-07-01T10:00:00", archived=True),
        _rec("exp-arch-retired", QUERY_CAT, "2026-06-15T10:00:00",
             archived=True, retired_reason="superseded"),
    ])
    monkeypatch.setattr(mod, "EXP_PATH", live)
    got = _ids(mod.load_experiences([QUERY_CAT], "medium", read_only=True))
    assert got == ["exp-arch-1"], \
        "archive-only category must return the archive record, got %r" % got


def test_archive_records_tail_fill_only(r):
    """With live records present, the archive fills the REMAINDER below them —
    never displacing a proven live record."""
    got = _ids(r.load_experiences([QUERY_CAT], "medium", read_only=True))
    # live first (proven), archive after (tail-fill); the retired and the
    # same-id-from-live records are absent
    assert got == ["exp-live-1", "exp-arch-1"], \
        "live record must come first, archive tail-fills, got %r" % got


def test_saturated_category_is_unchanged(r, monkeypatch):
    """A category with live >= depth limit: the result set is EXACTLY the live
    records — archive tail-fill never displaces a proven live record. Built to
    exceed the limit so a trimmed result cannot hide."""
    mod = r
    limit = mod.EXP_LIMITS["shallow"]
    path = mod.EXP_PATH.parent / "full.jsonl"
    live = [_rec("exp-sat-%02d" % i, QUERY_CAT, "2026-08-%02dT00:00:00" % (i % 28),
                 retrieval_count=100 - i) for i in range(limit + 3)]
    _write_store(path, live)
    archive = path.parent / ARCHIVE_NAME
    _write_store(archive, [
        _rec("exp-sat-arch", QUERY_CAT, "2026-07-01T00:00:00", archived=True)])
    monkeypatch.setattr(mod, "EXP_PATH", path)

    got = _ids(mod.load_experiences([QUERY_CAT], "shallow", read_only=True))
    assert len(got) == limit
    assert got == ["exp-sat-%02d" % i for i in range(limit)], \
        "saturated category must return only the top live records, got %r" % got


def test_retired_reason_record_is_skipped(r):
    """ contract: a record carrying retired_reason was taken out of
    service by experience-retire.sh; serving it as tail-fill would undo the
    retire. It is dropped at read, before any matching."""
    got = _ids(r.load_experiences([QUERY_CAT], "medium", read_only=True))
    assert "exp-arch-retired" not in got
    assert "exp-arch-1" in got


def test_same_id_in_both_files_appears_once(r):
    """A record that exists in both the live and the archive file is returned
    exactly once (the live copy, with its live retrieval_count)."""
    got = _ids(r.load_experiences([QUERY_CAT], "medium", read_only=True))
    assert got.count("exp-live-1") == 1


def test_derived_path_follows_a_rebound_exp_path(tmp_path, monkeypatch):
    """guard-130: the archive path is DERIVED from EXP_PATH at CALL time, so a
    re-bound EXP_PATH (the daemon twin's per-request swap) reads the RIGHT
    agent's archive — not a module constant's."""
    mod = _load_retrieve(tmp_path)
    agent_a = tmp_path / "agent-a"
    agent_a.mkdir()
    agent_b = tmp_path / "agent-b"
    agent_b.mkdir()
    _write_store(agent_a / "experience.jsonl", [])
    _write_store(agent_a / ARCHIVE_NAME, [
        _rec("exp-a-1", QUERY_CAT, "2026-07-01T10:00:00", archived=True)])
    _write_store(agent_b / "experience.jsonl", [])
    _write_store(agent_b / ARCHIVE_NAME, [
        _rec("exp-b-1", QUERY_CAT, "2026-07-02T10:00:00", archived=True)])

    monkeypatch.setattr(mod, "EXP_PATH", agent_a / "experience.jsonl")
    got_a = _ids(mod.load_experiences([QUERY_CAT], "medium", read_only=True))
    monkeypatch.setattr(mod, "EXP_PATH", agent_b / "experience.jsonl")
    got_b = _ids(mod.load_experiences([QUERY_CAT], "medium", read_only=True))

    assert got_a == ["exp-a-1"], "agent A's archive must be read, got %r" % got_a
    assert got_b == ["exp-b-1"], "agent B's archive must be read, got %r" % got_b


def test_no_archive_file_is_not_an_error(r, monkeypatch):
    """A live file with no archive beside it (fresh deployment): the retrieval
    still works, returning only live records. Built in its own subdirectory —
    the derived path looks beside the live file, so a sibling archive elsewhere
    must not be picked up."""
    mod = r
    d = mod.EXP_PATH.parent / "lone-dir"
    d.mkdir()
    lone = d / "experience.jsonl"
    _write_store(lone, [_rec("exp-lone-1", QUERY_CAT, "2026-08-01T10:00:00")])
    monkeypatch.setattr(mod, "EXP_PATH", lone)
    got = _ids(mod.load_experiences([QUERY_CAT], "medium", read_only=True))
    assert got == ["exp-lone-1"]


# --- read-only: the archive is never written ---------------------------------

def _fresh_stamp(base):
    # Arm the spool's interval gate so the flush defers (see the model test,
    # test_experience_stats_spool._fresh_stamp): the drain is not under test.
    (base / es.SPOOL_DIR_NAME).mkdir(parents=True, exist_ok=True)
    (base / es.SPOOL_DIR_NAME / es.STAMP_NAME).write_text(str(time.time()))


def test_non_read_only_retrieval_never_writes_the_archive(r, store):
    """Outcome 3 of the goal: experience-archive.jsonl mtime and content are
    UNCHANGED across a NON-read-only retrieval that selects archive records —
    the archive is proven read-only, not assumed. The bump is
    _locked_bump_jsonl(EXP_PATH, ...), a hardcoded LIVE path; archive ids are
    absent from it and no-op."""
    _fresh_stamp(store.parent)
    archive = store.parent / ARCHIVE_NAME
    before_content = archive.read_bytes()
    before_mtime = archive.stat().st_mtime_ns

    got = r.load_experiences([QUERY_CAT], "medium", read_only=False)

    assert "exp-arch-1" in _ids(got), "the archive record must be selected"
    assert archive.read_bytes() == before_content, \
        "a retrieval wrote to the archive"
    assert archive.stat().st_mtime_ns == before_mtime, \
        "a retrieval touched the archive's mtime"


# --- the no_claim guard stays NARROW (ADJACENT_GAP pin) ----------------------

class _FakeNoClaim(Exception):
    """Stands in for the backend's no_claim_error type."""


class _GenuineIOError(Exception):
    """Stands in for a real I/O / lock failure that must still propagate."""


def _force_legacy_bump(mod, monkeypatch):
    """Force the spool to fail so the guarded legacy `_locked_bump_jsonl`
    branch runs (the bump is SPOOLED first; a fresh stamp defers the drain, so
    without this the guarded code is never reached)."""
    import _experience_stats_spool as _es_mod
    monkeypatch.setattr(_es_mod, "record",
                        lambda *a, **k: (_ for _ in ()).throw(
                            OSError("spool unavailable (test)")))
    monkeypatch.setattr(_es_mod, "flush",
                        lambda *a, **k: (_ for _ in ()).throw(
                            OSError("spool unavailable (test)")))


def test_non_no_claim_error_still_propagates(r, monkeypatch):
    """The narrowness pin. On the local backend `_no_claim_error_types()` is
    the EMPTY tuple, so `except ()` catches nothing and a genuine error
    propagates. If the guard is widened to `except Exception`, this test FAILS
    — the exact regression the ADJACENT_GAP entry warns a careless widening
    would introduce while every happy-path test stayed green."""
    mod = r
    _force_legacy_bump(mod, monkeypatch)
    monkeypatch.setattr(mod, "_no_claim_error_types", lambda: ())
    # A genuine failure on the legacy bump path must not be swallowed.
    monkeypatch.setattr(mod, "_locked_bump_jsonl",
                        lambda *a, **k: (_ for _ in ()).throw(_GenuineIOError("disk full")))
    with pytest.raises(_GenuineIOError):
        mod.load_experiences([QUERY_CAT], "medium", read_only=False)


def test_no_claim_error_is_caught_and_recorded_not_raised(r, monkeypatch):
    """The companion half: when the bump raises the backend's no_claim type,
    the retrieval STILL SUCCEEDS (returns the records) and the skip is RECORDED
    in TELEMETRY_SKIPS — never a silent fail-open, which would make the
    aspirations-learning-gate Phase 9.5b audit vacuous on every non-claim box."""
    mod = r
    _force_legacy_bump(mod, monkeypatch)
    monkeypatch.setattr(mod, "_no_claim_error_types", lambda: (_FakeNoClaim,))
    monkeypatch.setattr(mod, "_locked_bump_jsonl",
                        lambda *a, **k: (_ for _ in ()).throw(
                            _FakeNoClaim("no_claim: no runner claim here")))
    mod.TELEMETRY_SKIPS = []

    got = mod.load_experiences([QUERY_CAT], "medium", read_only=False)

    assert "exp-live-1" in _ids(got), "the retrieval must still return records"
    skips = [s for s in mod.TELEMETRY_SKIPS if s.get("reason") == "no_claim"]
    assert skips, "the no_claim skip must be recorded, not silent"
    assert skips[0]["records_not_bumped"] >= 1


def test_empty_no_claim_types_is_selective_not_unconditional(r, monkeypatch):
    """The EMPTY-list assertion (the load-bearing one per the ADJACENT_GAP
    entry): on the local backend the type tuple is EMPTY, so the guard skips
    NOTHING — a bump that raises is still an error, and no skip is recorded.
    This is what proves the guard is SELECTIVE rather than skipping
    unconditionally."""
    mod = r
    _force_legacy_bump(mod, monkeypatch)
    monkeypatch.setattr(mod, "_no_claim_error_types", lambda: ())
    mod.TELEMETRY_SKIPS = []
    raised = []

    def _boom(*a, **k):
        raised.append(True)
        raise _FakeNoClaim("no_claim")

    monkeypatch.setattr(mod, "_locked_bump_jsonl", _boom)
    with pytest.raises(_FakeNoClaim):
        mod.load_experiences([QUERY_CAT], "medium", read_only=False)
    assert raised, "the bump must have been attempted"
    assert not [s for s in mod.TELEMETRY_SKIPS if s.get("reason") == "no_claim"], \
        "an empty type tuple must record NO skip (selective, not unconditional)"