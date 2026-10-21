""" — experience records must reach the ENFORCED utilization writer.

Before this lane existed, `retrieval_stats.times_useful` had no enforced writer
at all. Its only two writers were honor-system SKILL.md pseudocode lines
(replay:517, reflect-on-outcome:1160), and empirically neither fired: measured
2026-08-11 (echo, hostname cc-03, uname -r 6.8.0-137-generic), the 40
MOST-retrieved experience records — `retrieval_count` 26 through 38 — all read
`times_useful` 0 and `utility_ratio` 0.0. Two consumers were silently disabled by
that: the encoding-weight adaptation (no high/low bucket exists when every record
is 0.0) and the archive sweep's never-archive-high-value guard
(`retrieval_count >= 5 AND utility_ratio >= 0.5`), which cannot qualify any
record and so archives valuable experiences on the same timer as noise.

The cause was a store-coverage asymmetry, not a forgetful LLM: tree nodes,
reasoning-bank entries and guardrails are classified by `utilization-feedback.py`
(wired into iteration-close, gated by phase-4-26-gate), and the experience store
was never a type it knew about.

These tests pin the pieces that a future refactor would silently drop.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _experience_stats_spool as es  # noqa: E402


def _load_ufb():
    """utilization-feedback.py is hyphenated, so import it by path."""
    spec = importlib.util.spec_from_file_location(
        "ufb_under_test", SCRIPTS / "utilization-feedback.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def ufb():
    return _load_ufb()


@pytest.fixture(autouse=True)
def _tmp_exp_path(ufb, monkeypatch, tmp_path):
    """EXP_PATH resolves from the bound agent at import, i.e. the LIVE agent dir
    under the Bash hook. The writer now SPOOLS beside that store (g-358-216), so
    every test gets a tmp store — no test may append to a live agent's spool."""
    monkeypatch.setattr(ufb, "EXP_PATH", tmp_path / "experience.jsonl")


# --------------------------------------------------------------------------
# The counter-name mapping
# --------------------------------------------------------------------------

def test_helpful_maps_to_times_useful(ufb):
    """The rb/guardrail counter is `times_helpful`; the experience counter is
    `times_useful`. A refactor that assumes one name for both silently writes a
    key nothing reads."""
    assert ufb.EXPERIENCE_STAT_FOR_FIELD["times_helpful"] == "times_useful"


def test_noise_keeps_its_name(ufb):
    assert ufb.EXPERIENCE_STAT_FOR_FIELD["times_noise"] == "times_noise"


def test_inferred_does_not_fold_into_times_useful(ufb):
    """THE load-bearing assertion of this file.

    `utility_ratio` is derived from `times_useful` alone, and both live
    consumers read that ratio as evidence a judgement marked the record useful.
    Folding heuristic `--infer` hits into it would change what the ratio means
    with no consumer being told — the vacuous-signal trap the goal's own caution
    names (rb-7404). Inferred hits get their own key instead.
    """
    mapped = ufb.EXPERIENCE_STAT_FOR_FIELD["times_inferred_helpful"]
    assert mapped == "times_inferred_useful"
    assert mapped != "times_useful"


def test_unmapped_counters_are_absent(ufb):
    """`times_active` / `times_skipped` / `times_cited` are rb/guardrail-only
    signals. They must not acquire an experience-side mapping by accident —
    absence here is what makes the writer no-op rather than invent a counter."""
    # `times_inferred_unknown` is pinned deliberately ( part 2): the
    # C.3 loop calls it for every unclassified supplementary item, but for
    # experiences both halves of the loop are absent — adding the counter
    # alone would be a write with no reader (guard-1176). The omission is a
    # choice, not an accident; do not give it a mapping without a consumer.
    for field in ("times_active", "times_skipped", "times_cited",
                  "retrieval_count", "times_inferred_unknown"):
        assert field not in ufb.EXPERIENCE_STAT_FOR_FIELD


# --------------------------------------------------------------------------
# Dispatch: experiences must NOT go through /v1/store/increment
# --------------------------------------------------------------------------

def test_experience_type_routes_to_its_own_writer(ufb, monkeypatch):
    """/v1/store/increment takes a dotted `utilization.*` path against a store
    registered with the rb/guardrail schema, so it cannot reach a counter that
    lives under `retrieval_stats`. Routing an experience there would fail
    silently-ish rather than write."""
    called = {}
    monkeypatch.setattr(ufb, "_increment_experience_stat",
                        lambda i, f: called.setdefault("exp", (i, f)))
    monkeypatch.setattr(ufb._rt, "store_increment",
                        lambda *a, **k: called.setdefault("store", a))

    ufb.increment_supplementary("exp-abc", "experience", "times_helpful")

    assert called.get("exp") == ("exp-abc", "times_helpful")
    assert "store" not in called, "experience must not hit /v1/store/increment"


@pytest.mark.parametrize("item_type,store", [
    ("reasoning_bank", "reasoning-bank"),
    ("guardrail", "guardrails"),
])
def test_existing_types_unchanged(ufb, monkeypatch, item_type, store):
    """Regression pin: adding the experience branch must not perturb the two
    types that already worked."""
    seen = []
    monkeypatch.setattr(ufb._rt, "store_increment",
                        lambda s, i, f: seen.append((s, i, f)))
    ufb.increment_supplementary("x-1", item_type, "times_helpful")
    assert seen == [(store, "x-1", "utilization.times_helpful")]


def test_pattern_signature_still_noops(ufb, monkeypatch):
    """pattern_signatures have no utilization increment path and must stay a
    no-op — the `else: return` branch is deliberate, not an oversight."""
    seen = []
    monkeypatch.setattr(ufb._rt, "store_increment",
                        lambda *a: seen.append(a))
    monkeypatch.setattr(ufb, "_increment_experience_stat",
                        lambda *a: seen.append(a))
    ufb.increment_supplementary("sig-1", "pattern_signature", "times_helpful")
    assert seen == []


# --------------------------------------------------------------------------
# The writer: SPOOL first (), the daemon RMW only as the fallback
# --------------------------------------------------------------------------

def test_writer_spools_and_never_calls_the_daemon(ufb, monkeypatch, tmp_path):
    """Each bump used to be a whole-object rewrite of the agent's experience
    store (~4 GiB/day of live-store PUTs fleet-wide). The writer now appends one
    delta line beside the store; the flush folds deltas in one write."""
    def rt_call(*a, **k):
        raise AssertionError("a spooled bump must not touch the daemon")
    monkeypatch.setattr(ufb._rt, "rt_call", rt_call)

    ufb._increment_experience_stat("exp-x", "times_helpful")

    lines = (tmp_path / es.SPOOL_DIR_NAME / es.SPOOL_NAME).read_text(
        encoding="utf-8").splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert (rec["id"], rec["counter"], rec["delta"]) == ("exp-x", "times_useful", 1)


def test_writer_falls_back_when_the_spool_append_fails(ufb, monkeypatch):
    """A lost spool append must not become a lost increment (: the
    fallback now writes the store in-lock instead of a daemon round-trip)."""
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    import _experience_stats_spool as es
    monkeypatch.setattr(es, "record", lambda *a, **k: False)
    _write_store(ufb.EXP_PATH,
                 [{"id": "exp-x", "retrieval_stats":
                   {"retrieval_count": 2, "times_useful": 0}}])

    ufb._increment_experience_stat("exp-x", "times_helpful")

    stats = _read_store(ufb.EXP_PATH)["exp-x"]["retrieval_stats"]
    assert stats["times_useful"] == 1
    assert stats["retrieval_count"] == 2


def test_unmapped_field_neither_spools_nor_writes(ufb, monkeypatch, tmp_path):
    def rt_call(*a, **k):
        raise AssertionError("unmapped field must not write")
    monkeypatch.setattr(ufb._rt, "rt_call", rt_call)
    ufb._increment_experience_stat("exp-x", "times_active")
    assert not (tmp_path / es.SPOOL_DIR_NAME / es.SPOOL_NAME).exists()


def _write_store(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records),
                    encoding="utf-8")


def _read_store(path):
    return {json.loads(line)["id"]: json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()}


def test_fallback_writes_in_lock_and_never_touches_the_daemon(ufb, monkeypatch):
    """THE load-bearing assertion of the  fix.

    The old fallback was a daemon round-trip whose UNLOCKED GET could read a
    stale baseline: the fold (g-358-216) and the daemon write both hold the
    store lock, and the read was the only unlocked step, and it was the clobber
    (the daemon locked_rmw / client locked_modify_jsonl lock-identity, both
    path.with_suffix('.lock'), was measured in g-115-5859). The fix takes the
    fold's own path (g-115-5859): ONE locked_modify_jsonl with the read
    INSIDE the lock — and since the fold itself goes through
    locked_modify_jsonl, routing the fallback through the same function IS the
    identity proof; the test below pins it.
    Pin both halves: the daemon must not be touched at all, and the store write
    must go through the lock exactly once.
    """
    import _fileops
    monkeypatch.setenv("STORAGE_BACKEND", "local")

    def rt_call(*a, **k):
        raise AssertionError("the in-lock fallback must not touch the daemon")
    monkeypatch.setattr(ufb._rt, "rt_call", rt_call)

    calls = []
    real = _fileops.locked_modify_jsonl

    def counting(path, modifier, **kw):
        calls.append(path)
        return real(path, modifier, **kw)
    monkeypatch.setattr(_fileops, "locked_modify_jsonl", counting)

    _write_store(ufb.EXP_PATH,
                 [{"id": "exp-x", "retrieval_stats":
                   {"retrieval_count": 4, "times_useful": 0, "times_noise": 0,
                    "utility_ratio": 0.0}}])

    ufb._increment_experience_stat_fallback("exp-x", "times_helpful")

    assert calls == [ufb.EXP_PATH], "exactly one locked RMW of the store"
    stats = _read_store(ufb.EXP_PATH)["exp-x"]["retrieval_stats"]
    assert stats["times_useful"] == 1
    assert stats["utility_ratio"] == 0.25, \
        "apply_to_record's recompute must fire in-lock (times_useful/rc)"


def test_fallback_reads_before_writing(ufb, monkeypatch):
    """In-lock read-modify-write, not blind set: an existing count must
    survive (the contract the old daemon writer's read pinned)."""
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    _write_store(ufb.EXP_PATH,
                 [{"id": "exp-x", "retrieval_stats": {
                     "retrieval_count": 9, "times_useful": 3, "times_noise": 1,
                     "utility_ratio": 0.33, "last_retrieved": "2026-08-01"}}])

    ufb._increment_experience_stat_fallback("exp-x", "times_helpful")

    blob = _read_store(ufb.EXP_PATH)["exp-x"]["retrieval_stats"]
    assert blob["times_useful"] == 4
    assert blob["retrieval_count"] == 9, "denominator must not be disturbed"
    assert blob["times_noise"] == 1
    assert blob["last_retrieved"] == "2026-08-01"
    assert blob["utility_ratio"] == round(4 / 9, 4)


def test_fallback_skips_record_without_stats_block(ufb, monkeypatch):
    """A record with no `retrieval_stats` was never bumped by retrieve.py
    either. Synthesising a block here would manufacture a denominator that no
    retrieval produced — so the fallback declines rather than invents
    (apply_to_record's no-synthesize contract, pinned on the direct path too)."""
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    _write_store(ufb.EXP_PATH, [{"id": "exp-x"}])

    ufb._increment_experience_stat_fallback("exp-x", "times_helpful")

    assert "retrieval_stats" not in _read_store(ufb.EXP_PATH)["exp-x"], \
        "must not synthesise a stats block"


def test_fallback_noops_on_unmapped_field(ufb, monkeypatch):
    """An unmapped field must not even open the store — the early return keeps
    the fallback a no-op, not a write-with-wrong-key."""
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    _write_store(ufb.EXP_PATH,
                 [{"id": "exp-x", "retrieval_stats":
                   {"retrieval_count": 1, "times_useful": 0}}])

    ufb._increment_experience_stat_fallback("exp-x", "times_active")

    assert _read_store(ufb.EXP_PATH)["exp-x"]["retrieval_stats"] == \
        {"retrieval_count": 1, "times_useful": 0}, \
        "an unmapped field must not touch the store"


def test_fallback_is_fail_soft_when_the_lock_write_fails(ufb, monkeypatch,
                                                        capsys):
    """Fail-soft in the same direction as its siblings: a write error prints to
    stderr and returns. Silence is the one behaviour to avoid — a swallowed
    write is how `times_inferred_helpful` once dropped for two sessions."""
    import _fileops
    monkeypatch.setenv("STORAGE_BACKEND", "local")

    def boom(path, modifier, **kw):
        raise RuntimeError("lock busy")
    monkeypatch.setattr(_fileops, "locked_modify_jsonl", boom)
    _write_store(ufb.EXP_PATH,
                 [{"id": "exp-x", "retrieval_stats":
                   {"retrieval_count": 2, "times_useful": 0}}])

    ufb._increment_experience_stat_fallback("exp-x", "times_helpful")  # must not raise

    assert "exp-x" in capsys.readouterr().err
    assert _read_store(ufb.EXP_PATH)["exp-x"]["retrieval_stats"][
        "times_useful"] == 0, "the failed increment must not land"


# --------------------------------------------------------------------------
# Producer side: the session must carry WHICH experiences, not just how many
# --------------------------------------------------------------------------

def test_producer_emits_experience_supplementary_items():
    """`counts.experiences` has been tallied since v1 while no loop appended the
    experiences themselves, so the session recorded HOW MANY were retrieved and
    never WHICH — and utilization-feedback classifies `supplementary_items`, not
    `counts`. Pinned structurally: all four sibling loops must be present
    (the experiences loop was added by g-115-5725)."""
    # SCRIPTS is core/scripts, so parents[1] is PROJECT_ROOT (parents[0] is core/).
    src = (SCRIPTS.parents[1] / "mind_api" / "src" / "endpoints"
           / "retrieve.py").read_text(encoding="utf-8")
    for bucket in ("meta_lessons", "guardrails", "pattern_signatures",
                   "experiences"):
        assert f"for item in {bucket}:" in src, \
            f"supplementary loop for {bucket} is missing"
    assert '{"id": iid, "type": "experience"}' in src


def test_experience_text_falls_through_to_summary():
    """`_item_text_for_tokens` has no experience branch and falls through to its
    `summary` default — which is exactly right, because that IS the experience
    record's text field. Pinned so the default is not "tightened" into a raise.
    """
    import importlib
    r = importlib.import_module("retrieve")
    rec = {"id": "exp-x", "summary": "a distinctive summary phrase"}
    assert r._item_text_for_tokens(rec, "experience") == \
        "a distinctive summary phrase"
