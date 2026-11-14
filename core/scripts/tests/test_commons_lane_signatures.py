"""Tests for the pattern-signature source of commons_lane.py (, unit U4b).

A pattern signature is a regularity a world measured: when its conditions hold, its expected
outcome follows, and counters record how often that was confirmed. It is a lesson for the commons
only once those counters have settled, and what leaves says how well it held in WORDS, so a counter
that moves with every recorded outcome does not mint a new record in the commons each time. These
tests pin:

  - which signatures are candidates: enough recorded cases and a prediction that mostly held, read
    from the raw counters and never from the stored accuracy;
  - how a signature maps onto the record shape, and that its evidence survives the cuts;
  - that volatile fields (usage counters, match dates, retrieval aids) never move the content hash;
  - that classification, generalization and the ledger treat the new source exactly like the
    others, and that nothing about it reaches a world whose dial is private;
  - that the store is read through its reader script as the bound agent, and no other way.

Every gate has a positive control beside its negative. Every string here is invented.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_commons_lane_signatures.py -q
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import commons_lane as lane  # noqa: E402
import commons_screen as screen  # noqa: E402

SOURCE = "pattern-signature"
BASE = "2026-11-12T13:00:00.000001"      # the baseline a first sweep writes in these tests
OLD = "2026-11-12T12:00:00"             # created before the baseline: not admitted
NEW = "2026-11-12T14:00:00"             # created after it: admitted
T1, T2, T3 = "2026-11-12T15:00:00.000001", "2026-11-12T16:00:00.000001", "2026-11-12T17:00:00.000001"
# A key-shaped fixture assembled so this file holds no token-shaped literal for the commit-time
# secret scanner to mistake for one.
FAKE_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    # A call that forgets world_dir falls back to the process-global world; make that fallback
    # "no world" so a slip raises instead of writing to the production ledger (guard-1039).
    monkeypatch.setattr(lane, "_default_world_dir", lambda: None)
    monkeypatch.setattr(lane, "_default_env_id", lambda: None)
    monkeypatch.setattr(lane, "_agent_names_from_disk", lambda: [])
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("allow", "selective"))
    for var in ("MIND_AGENT", "MIND_SID", "COMMONS_POLICY"):
        monkeypatch.delenv(var, raising=False)


def cfg_for(**over):
    cfg = {"never_leave": {"categories": [], "tags": []}, "private_terms": [], "redact": [],
           "agent_names": [], "since": None, "daily_cap": 20, "present": True}
    cfg.update(over)
    return cfg


def sig(ident="sig-7", total=12, held=10, **over):
    """A settled, shareable signature in the store's own shape, with the volatile fields a live one
    carries. 10 of 12 is the band 'most of the time' at the scale 'ten or more cases'."""
    entry = {"id": ident, "status": "active", "name": "retry storm after a partial outage",
             "category": "verification", "tags": ["verification", "ops-gotcha"],
             "conditions": ["a dependency came back only partly", "callers retry without a shared budget"],
             "expected_outcome": "Load climbs after recovery instead of falling.",
             "description": "When a service returns partly, every caller retries at once.\n\nA shared budget stops it.",
             "outcome_stats": {"total": total, "confirmed": held, "accuracy": round(held / total, 4) if total else 0.0},
             "utilization": {"retrieval_count": 3, "last_retrieved": "2026-11-01"},
             "last_matched": "2026-11-01", "confidence": 0.8, "sample_size": 4, "validation_status": "validated",
             "retrieval_cues": ["cue one"], "separation_markers": ["marker one"], "amended_fields": {},
             "created": NEW}
    entry.update(over)
    return entry


def cand_of(entry):
    cand = lane.make_candidate(SOURCE, entry)
    assert cand is not None
    return cand


def gen(entry, audience="agent-operations", cfg=None, env_id="world-1"):
    return lane.generalize(cand_of(entry), audience, cfg or cfg_for(), env_id=env_id)


def sweep(world, entries, now, **kw):
    kw.setdefault("cfg", cfg_for())
    kw.setdefault("env_id", "world-1")
    return lane.sweep(world, {SOURCE: entries}, now=now, **kw)


def entry_rows(world):
    return [r for r in lane.read_rows(world) if r.get("op") == "entry"]


def write_config(world, text):
    (Path(world) / lane.CONFIG_NAME).write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ the source is wired --

def test_the_source_is_registered_with_a_reader_that_exists_and_takes_the_active_flag():
    assert lane.SOURCES == ("reasoning-bank", "guardrail", "pattern-signature")
    assert lane.READERS[SOURCE] == "pattern-signatures-read.sh"
    for name in lane.READERS.values():
        text = (SCRIPTS / name).read_text(encoding="utf-8")
        assert "--active" in text, name


def test_the_store_is_read_through_its_reader_script_as_the_bound_agent(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["env"] = list(argv), kw["env"]
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps([sig()]), stderr="")

    monkeypatch.setattr(lane.subprocess, "run", fake_run)
    out = lane.read_store(SOURCE, "alpha")
    assert out == [sig()]
    assert Path(seen["argv"][-2]).name == "pattern-signatures-read.sh" and seen["argv"][-1] == "--active"
    assert seen["env"]["MIND_AGENT"] == "alpha"


def test_a_reader_that_fails_or_answers_with_a_non_list_is_an_error_not_an_empty_store(monkeypatch):
    def fail(argv, **kw):
        return subprocess.CompletedProcess(argv, 3, stdout="", stderr="no daemon")

    monkeypatch.setattr(lane.subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="rc=3"):
        lane.read_store(SOURCE, "alpha")

    def wrong_shape(argv, **kw):
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"count": 1}), stderr="")

    monkeypatch.setattr(lane.subprocess, "run", wrong_shape)
    with pytest.raises(RuntimeError, match="not a list"):
        lane.read_store(SOURCE, "alpha")


# ----------------------------------------------------------------------- candidates --

def test_a_settled_signature_maps_onto_the_record_shape():
    cand = cand_of(sig())
    assert cand["key"] == "pattern-signature:sig-7" and cand["src_id"] == "sig-7" and cand["source"] == SOURCE
    assert cand["lesson"] == "retry storm after a partial outage"
    assert cand["conditions"] == ["a dependency came back only partly", "callers retry without a shared budget"]
    assert cand["outcome"] == "unknown" and cand["etype"] == "pattern" and cand["applies_to"] == ""
    assert cand["category"] == "verification" and cand["tags"] == ["verification", "ops-gotcha"]
    assert cand["created"] == NEW and cand["origin"] == ""
    assert cand["body"].split("\n\n") == [
        "Recorded outcomes (10 or more cases): this pattern held most of the time.",
        "Load climbs after recovery instead of falling.",
        "When a service returns partly, every caller retries at once.",
        "A shared budget stops it."]


def test_a_slug_name_is_read_as_words_and_a_spaced_name_is_kept_as_written():
    assert cand_of(sig(name="retry-storm_after-outage"))["lesson"] == "retry storm after outage"
    assert cand_of(sig(name="Retry storm - after an outage"))["lesson"] == "Retry storm - after an outage"


def test_the_origin_is_the_signatures_own_source_field():
    assert cand_of(sig(source="execution-reflection"))["origin"] == "execution-reflection"
    assert cand_of(sig(source=["not", "text"]))["origin"] == ""


def test_the_evidence_leads_and_the_expected_outcome_is_one_paragraph_so_the_description_keeps_its_room():
    cand = cand_of(sig(expected_outcome="First sentence.\n\nSecond paragraph.\n\n\nThird   spaced   one."))
    paras = cand["body"].split("\n\n")
    assert paras[0].startswith("Recorded outcomes")
    assert paras[1] == "First sentence. Second paragraph. Third spaced one."
    assert paras[2:] == ["When a service returns partly, every caller retries at once.", "A shared budget stops it."]


@pytest.mark.parametrize("bad", [
    {"status": "retired"}, {"status": "contradicted"}, {"name": ""}, {"name": "   "}, {"expected_outcome": ""},
    {"expected_outcome": None}, {"id": ""}, {"id": None},
], ids=lambda d: next(iter(d)) + "=" + repr(next(iter(d.values()))))
def test_inactive_and_textless_signatures_are_not_candidates(bad):
    assert lane.make_candidate(SOURCE, sig(**bad)) is None
    assert lane.make_candidate(SOURCE, sig()) is not None      # positive control


def test_a_record_that_is_not_a_dict_is_not_a_candidate():
    for junk in (None, "sig-7", ["sig-7"], 7):
        assert lane.make_candidate(SOURCE, junk) is None


def test_a_signature_without_a_description_or_conditions_is_still_a_candidate():
    cand = cand_of(sig(description="", conditions=[]))
    assert cand["body"].split("\n\n") == ["Recorded outcomes (10 or more cases): this pattern held most of the time.",
                                           "Load climbs after recovery instead of falling."]
    out = gen(sig(description="", conditions=[]))
    assert out["record"]["pattern"]["context"] == "verification"      # the category in words


# ------------------------------------------------------------------- the settled gate --

@pytest.mark.parametrize("total, held, settled", [
    (5, 3, True),       # exactly the floor on both axes: five cases, three fifths
    (5, 5, True),
    (4, 4, False),      # one case short, however perfect
    (1, 1, False),
    (0, 0, False),
    (5, 2, False),      # two fifths
    (10, 5, False),     # exactly half
    (10, 6, True),      # exactly three fifths
    (100, 59, False),
    (100, 60, True),
    (5, 6, False),      # more confirmed than recorded: a corrupt counter
    (6, 7, False),
], ids=lambda v: str(v))
def test_a_signature_is_settled_at_five_cases_and_three_fifths_held(total, held, settled):
    entry = sig(total=total, held=held)
    assert (lane.make_candidate(SOURCE, entry) is not None) is settled
    assert (lane.signature_evidence(entry) != "") is settled


@pytest.mark.parametrize("stats", [
    None, "12 of 10", [12, 10], {}, {"total": 12}, {"confirmed": 10}, {"total": None, "confirmed": None},
    {"total": True, "confirmed": True}, {"total": 12, "confirmed": True}, {"total": 12.0, "confirmed": 10.0},
    {"total": "12", "confirmed": "10"}, {"total": -12, "confirmed": -10}, {"total": 12, "confirmed": -1},
    {"total": [12], "confirmed": [10]},
], ids=lambda s: repr(s)[:40])
def test_a_counter_that_is_not_a_count_is_not_settled(stats):
    assert lane.make_candidate(SOURCE, sig(outcome_stats=stats)) is None
    assert lane.make_candidate(SOURCE, sig(outcome_stats={"total": 12, "confirmed": 10})) is not None   # control


@pytest.mark.parametrize("value, ok", [
    (0, True), (7, True), (True, False), (False, False), (-1, False), (7.0, False), ("7", False), (None, False),
    ([7], False), ({"n": 7}, False),
], ids=lambda v: repr(v))
def test_a_count_is_a_non_negative_whole_number_and_nothing_else(value, ok):
    got = lane._count(value)
    assert (got == value and got is not None) if ok else got is None


def test_a_signature_with_no_outcome_stats_key_at_all_is_not_settled():
    entry = sig()
    del entry["outcome_stats"]
    assert lane.make_candidate(SOURCE, entry) is None


def test_the_stored_accuracy_is_ignored_in_both_directions():
    liar_high = sig(total=10, held=2)
    liar_high["outcome_stats"]["accuracy"] = 0.99
    assert lane.make_candidate(SOURCE, liar_high) is None
    liar_low = sig(total=10, held=9)
    liar_low["outcome_stats"]["accuracy"] = 0.0
    assert lane.make_candidate(SOURCE, liar_low) is not None


@pytest.mark.parametrize("total, held, text", [
    (5, 3, "Recorded outcomes (5 or more cases): this pattern held more often than not."),
    (10, 6, "Recorded outcomes (10 or more cases): this pattern held more often than not."),
    (20, 14, "Recorded outcomes (20 or more cases): this pattern held more often than not."),   # 0.70
    (20, 15, "Recorded outcomes (20 or more cases): this pattern held most of the time."),      # exactly 0.75
    (50, 44, "Recorded outcomes (50 or more cases): this pattern held most of the time."),      # 0.88
    (50, 45, "Recorded outcomes (50 or more cases): this pattern held almost every time."),     # exactly 0.90
    (9, 8, "Recorded outcomes (5 or more cases): this pattern held most of the time."),
    (7, 7, "Recorded outcomes (5 or more cases): this pattern held almost every time."),
    (19, 19, "Recorded outcomes (10 or more cases): this pattern held almost every time."),
    (49, 49, "Recorded outcomes (20 or more cases): this pattern held almost every time."),
    (500, 450, "Recorded outcomes (50 or more cases): this pattern held almost every time."),
])
def test_the_evidence_is_words_in_bands_at_a_scale(total, held, text):
    assert lane.signature_evidence(sig(total=total, held=held)) == text


def test_the_evidence_never_states_the_exact_count_or_share():
    text = lane.signature_evidence(sig(total=37, held=31))
    assert "37" not in text and "31" not in text and "%" not in text and "0." not in text


@pytest.mark.parametrize("band", [w for _, _, w in lane.SIG_BANDS])
@pytest.mark.parametrize("scale", lane.SIG_SCALES)
def test_every_evidence_sentence_passes_the_local_screen(scale, band):
    sentence = f"Recorded outcomes ({scale} or more cases): this pattern held {band}."
    pattern = {"context": "x", "approach": [sentence], "outcome": "unknown", "lesson": "a retry storm lesson",
               "tags": [], "signature": "", "sourceTraceIds": [], "contributorIds": []}
    assert screen.leakage_test(pattern) == (True, [])


# ------------------------------------------------ the text moves only when the evidence does --

def test_the_text_is_stable_while_the_band_and_scale_hold_and_moves_when_either_changes():
    a, same_band = cand_of(sig(total=12, held=10)), cand_of(sig(total=13, held=11))
    assert a["src_hash"] == same_band["src_hash"]
    assert gen(sig(total=12, held=10))["content_hash"] == gen(sig(total=13, held=11))["content_hash"]
    better_band = cand_of(sig(total=12, held=11))                 # 0.92: almost every time
    bigger_scale = cand_of(sig(total=20, held=17))                # 0.85 at twenty cases
    assert len({a["src_hash"], better_band["src_hash"], bigger_scale["src_hash"]}) == 3
    assert gen(sig(total=12, held=10))["content_hash"] != gen(sig(total=12, held=11))["content_hash"]


@pytest.mark.parametrize("field, value", [
    ("utilization", {"retrieval_count": 999, "last_retrieved": "2026-12-01"}), ("last_matched", "2026-12-01"),
    ("confidence", 0.1), ("sample_size", 400), ("validation_status", "unvalidated"),
    ("retrieval_cues", ["another cue", "and a third"]), ("separation_markers", ["other marker"]),
    ("amended_fields", {"confidence": "2026-12-01T00:00:00"}), ("last_updated", "2026-12-01"),
    ("created", OLD), ("id", "sig-8"),
])
def test_volatile_fields_and_the_id_do_not_move_the_source_hash(field, value):
    assert cand_of(sig(**{field: value}))["src_hash"] == cand_of(sig())["src_hash"]


@pytest.mark.parametrize("field, value", [
    ("name", "a different pattern name"), ("expected_outcome", "A different thing to expect."),
    ("description", "A different mechanism."), ("conditions", ["another condition"]),
    ("category", "coordination"), ("tags", ["other-tag"]), ("source", "execution-reflection"),
])
def test_every_field_the_record_is_made_from_moves_the_source_hash(field, value):
    assert cand_of(sig(**{field: value}))["src_hash"] != cand_of(sig())["src_hash"]


# -------------------------------------------------------------------- classification --

@pytest.mark.parametrize("over, expected", [
    ({"category": "framework-hygiene", "tags": []}, ("agent-operations", "operations")),
    ({"category": "coordination", "tags": []}, ("agent-operations", "operations")),
    ({"category": "garden-notes", "tags": ["verification"]}, ("agent-operations", "operations")),
    ({"category": "database", "tags": []}, ("developer-tool", "developer_topic")),
    ({"category": "garden-notes", "tags": ["deploy"]}, ("developer-tool", "developer_topic")),
    ({"category": "garden-notes", "tags": []}, ("domain", "unclassified_domain")),
    ({"category": "", "tags": []}, ("domain", "unclassified_domain")),
    ({"category": None, "tags": None}, ("domain", "unclassified_domain")),
])
def test_a_signature_earns_its_audience_from_its_category_and_tags_and_the_default_is_domain(over, expected):
    assert lane.classify(cand_of(sig(**over)), cfg_for()) == expected


def test_the_worlds_never_leave_rules_beat_every_other_rule_for_a_signature():
    ops = sig(category="verification", tags=["secret-project"])
    assert lane.classify(cand_of(ops), cfg_for())[0] == "agent-operations"           # control
    by_category = cfg_for(never_leave={"categories": ["verification"], "tags": []})
    by_tag = cfg_for(never_leave={"categories": [], "tags": ["secret-project"]})
    assert lane.classify(cand_of(ops), by_category) == ("domain", "never_leave_category")
    assert lane.classify(cand_of(ops), by_tag) == ("domain", "never_leave_tag")


def test_a_signature_whose_source_names_a_person_who_directed_it_never_leaves():
    assert lane.classify(cand_of(sig(source="execution-reflection")), cfg_for())[0] == "agent-operations"   # control
    for origin in ("owner directive", "customer report", "operator request", "stakeholder ask"):
        assert lane.classify(cand_of(sig(source=origin)), cfg_for()) == ("domain", "user_origin"), origin


# ----------------------------------------------------------------------- generalization --

@pytest.mark.parametrize("field", ["name", "conditions", "expected_outcome", "description"])
def test_every_mapped_field_is_cleaned_before_it_leaves(field):
    leak = "alpha wrote it after rb-12 and g-123-4 failed in /opt/svc/run.log on build-box.example.com"
    value = [leak] if field == "conditions" else leak
    out = gen(sig(**{field: value}), cfg=cfg_for(agent_names=["alpha"]))
    blob = json.dumps(out["record"])
    for token in ("alpha", "rb-12", "g-123-4", "/opt/svc", "run.log", "build-box", "example.com"):
        assert token not in blob, f"{token!r} survived in {field}"
    assert screen.leakage_test(out["record"]["pattern"]) == (True, [])
    assert {"agent", "id", "path"} <= set(out["notes"])


def test_the_negative_control_a_signature_with_the_same_text_raw_trips_the_screen():
    leak = "see rb-12 and /opt/svc/run.log or write to someone@example.com or https://example.com/x"
    raw = {"context": "", "approach": [leak], "outcome": "unknown", "lesson": "x", "tags": [],
           "signature": "", "sourceTraceIds": [], "contributorIds": []}
    ok, reasons = screen.leakage_test(raw)
    assert not ok and len(reasons) >= 3


def test_the_record_shape_signature_tags_and_outcome_of_a_signature():
    out = gen(sig(), env_id="world-1")
    rec, pattern = out["record"], out["record"]["pattern"]
    assert rec["signature"] == pattern["signature"] == out["signature"]
    assert re.fullmatch(r"mind-ops-[a-z]{16}", rec["signature"]) and screen.is_opaque_signature(rec["signature"])
    assert {"agent-operations", "members-only"} <= set(pattern["tags"])
    assert pattern["outcome"] == "unknown" and pattern["lesson"] == "retry storm after a partial outage"
    assert pattern["context"] == "a dependency came back only partly; callers retry without a shared budget"
    assert pattern["approach"][0] == "Recorded outcomes (10 or more cases): this pattern held most of the time."
    assert pattern["approach"][1] == "Load climbs after recovery instead of falling."
    assert pattern["sourceTraceIds"] == [] and pattern["contributorIds"] == [lane.world_token("world-1")]
    assert rec["emittedAt"] == NEW[:10] + "T00:00:00Z" and rec["provenance"] == lane.PROVENANCE


def test_a_developer_tool_signature_uses_the_developer_prefix_and_is_not_members_only():
    out = gen(sig(category="database", tags=[]), audience="developer-tool")
    tags = out["record"]["pattern"]["tags"]
    assert re.fullmatch(r"mind-dev-[a-z]{16}", out["signature"])
    assert "developer-tool" in tags and "members-only" not in tags


def test_the_evidence_survives_the_cuts_when_the_description_is_enormous():
    # Some 18,000 characters in all: far past every cut, and under MAX_SOURCE_CHARS, past which an entry is refused
    # and not cut (test_commons_lane.py).
    long_description = "\n\n".join(f"Paragraph {chr(97 + i % 26)} of the mechanism. " + "It goes on at length. " * 30
                                   for i in range(20))
    for expected in ("An outcome. " * 400, "A short outcome."):       # an over-long step ends the approach
        out = gen(sig(description=long_description, expected_outcome=expected))
        steps = out["record"]["pattern"]["approach"]
        assert len(steps) <= lane.MAX_STEPS and sum(len(s) for s in steps) <= lane.MAX_APPROACH_CHARS
        assert steps[0] == "Recorded outcomes (10 or more cases): this pattern held most of the time."
        assert steps[1].startswith("An outcome." if len(expected) > 100 else "A short outcome.")
        assert "truncated" in out["notes"]


def test_a_credential_in_the_signature_refuses_it_outright():
    for field in ("description", "expected_outcome"):
        cand = cand_of(sig(**{field: f"Copy the value {FAKE_KEY} into the request header."}))
        with pytest.raises(lane.Refused) as exc:
            lane.generalize(cand, "agent-operations", cfg_for(), env_id="world-1")
        assert exc.value.reason == "secret_in_source", field
    assert gen(sig())["signature"]        # positive control: the same signature without it passes


def test_a_domain_signature_cannot_be_generalized_at_all():
    with pytest.raises(lane.Refused) as exc:
        lane.generalize(cand_of(sig()), "domain", cfg_for(), env_id="world-1")
    assert exc.value.reason == "not_shareable"


def test_the_record_is_remade_identically_from_the_live_entry_and_differs_when_the_evidence_does():
    # The send stage remakes each queued lesson from the store and refuses a row whose hash moved.
    assert gen(sig())["content_hash"] == gen(sig())["content_hash"]
    assert gen(sig())["record"] == gen(sig())["record"]
    assert gen(sig())["content_hash"] != gen(sig(total=12, held=11))["content_hash"]


# ------------------------------------------------------------------------------ ledger --

def test_signatures_are_queued_under_their_own_key_and_a_second_sweep_is_a_no_op(tmp_path):
    sweep(tmp_path, [], BASE)                                             # the baseline
    first = sweep(tmp_path, [sig("sig-7"), sig("sig-8", name="a second distinct pattern name")], T1)
    assert first["summary"]["screened"] == 2 and first["summary"]["evaluated"] == 2
    rows = entry_rows(tmp_path)
    assert sorted(r["key"] for r in rows) == ["pattern-signature:sig-7", "pattern-signature:sig-8"]
    assert {r["source"] for r in rows} == {SOURCE} and {r["audience"] for r in rows} == {"agent-operations"}
    assert all(re.fullmatch(r"mind-ops-[a-z]{16}", r["signature"]) for r in rows)
    again = sweep(tmp_path, [sig("sig-7"), sig("sig-8", name="a second distinct pattern name")], T2)
    assert again["rows"] == [] or [r["op"] for r in again["rows"]] == []
    assert again["summary"]["unchanged"] == 2 and len(entry_rows(tmp_path)) == 2


def test_an_unsettled_signature_gets_no_row_and_is_queued_once_it_settles(tmp_path):
    sweep(tmp_path, [], BASE)
    young = sweep(tmp_path, [sig(total=4, held=4)], T1)
    assert young["summary"]["inactive"] == 1 and young["summary"]["evaluated"] == 0 and entry_rows(tmp_path) == []
    grown = sweep(tmp_path, [sig(total=5, held=4)], T2)
    assert grown["summary"]["screened"] == 1 and len(entry_rows(tmp_path)) == 1


def test_a_move_inside_a_band_writes_nothing_and_a_band_crossing_is_a_new_row_that_wins(tmp_path):
    sweep(tmp_path, [], BASE)
    sweep(tmp_path, [sig(total=12, held=10)], T1)
    inside = sweep(tmp_path, [sig(total=13, held=11)], T2)
    assert inside["summary"]["unchanged"] == 1 and len(entry_rows(tmp_path)) == 1
    crossing = sweep(tmp_path, [sig(total=14, held=13)], T3)                # 0.93: almost every time
    assert crossing["summary"]["screened"] == 1 and len(entry_rows(tmp_path)) == 2
    latest, _, _ = lane.ledger_state(tmp_path)
    assert latest["pattern-signature:sig-7"]["ts"] == T3
    assert latest["pattern-signature:sig-7"]["content_hash"] == gen(sig(total=14, held=13))["content_hash"]


def test_a_signature_created_before_the_baseline_is_not_admitted_and_a_later_one_is(tmp_path):
    sweep(tmp_path, [], BASE)
    out = sweep(tmp_path, [sig("sig-1", created=OLD), sig("sig-2", created=NEW)], T1)
    assert out["summary"]["before_cutoff"] == 1 and out["summary"]["screened"] == 1
    assert [r["key"] for r in entry_rows(tmp_path)] == ["pattern-signature:sig-2"]


def test_a_signature_that_stops_being_settled_keeps_its_row_and_is_not_withdrawn_by_the_sweep(tmp_path):
    sweep(tmp_path, [], BASE)
    sweep(tmp_path, [sig(total=12, held=10)], T1)
    slipped = sweep(tmp_path, [sig(total=20, held=8)], T2)                   # 0.4 now
    assert slipped["summary"]["inactive"] == 1 and slipped["rows"] == []
    latest, _, _ = lane.ledger_state(tmp_path)
    assert latest["pattern-signature:sig-7"]["status"] == "screened"        # the send stage refuses it on a remake


def test_a_domain_signature_gets_no_row_and_is_counted_by_reason(tmp_path):
    sweep(tmp_path, [], BASE)
    out = sweep(tmp_path, [sig(category="garden-notes", tags=[])], T1)
    assert entry_rows(tmp_path) == [] and out["summary"]["not_shared"] == {"unclassified_domain": 1}


def test_two_signatures_that_generalize_to_the_same_content_queue_once(tmp_path):
    sweep(tmp_path, [], BASE)
    out = sweep(tmp_path, [sig("sig-1"), sig("sig-2")], T1)
    assert out["summary"]["screened"] == 1 and out["summary"]["duplicate"] == 1
    assert {r["status"] for r in entry_rows(tmp_path)} == {"screened", "duplicate"}


def test_a_signature_with_a_private_term_is_refused_with_its_reason_and_never_dropped(tmp_path):
    sweep(tmp_path, [], BASE)
    out = sweep(tmp_path, [sig(description="This is about the Zebrafish project.")], T1,
                cfg=cfg_for(private_terms=["zebrafish"]))
    assert out["summary"]["refused"] == {"residual:PRIVATE_TERM": 1}
    assert [r["status"] for r in entry_rows(tmp_path)] == ["refused"]


# ----------------------------------------------------------------------------- CLI --

@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    """main() against a tmp world with the three stores faked; `reads` records every store read, so
    'nothing was read' is an assertion and not a hope."""
    reads = []
    long_ago = "2000-01-01T00:00:00"
    stores = {"reasoning-bank": [], "guardrail": [], SOURCE: [sig(created=long_ago)]}

    def fake_read(source, agent):
        reads.append(source)
        return stores[source]

    monkeypatch.setattr(lane, "_default_world_dir", lambda: tmp_path)
    monkeypatch.setattr(lane, "_default_env_id", lambda: "world-1")
    monkeypatch.setattr(lane, "read_store", fake_read)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    write_config(tmp_path, "since: 1990-01-01\n")

    def run(*argv):
        capsys.readouterr()
        rc = lane.main(list(argv))
        out = capsys.readouterr()
        return rc, out.out, out.err

    run.stores, run.reads, run.world = stores, reads, tmp_path
    return run


def test_queue_reads_every_store_by_default_and_only_the_named_one_when_told(cli):
    rc, out, err = cli("queue", "--dry-run", "--json")
    assert rc == 0 and cli.reads == list(lane.SOURCES) and json.loads(out)["evaluated"] == 1
    cli.reads.clear()
    rc, out, err = cli("queue", "--dry-run", "--json", "--source", SOURCE)
    assert rc == 0 and cli.reads == [SOURCE] and json.loads(out)["screened"] == 1
    cli.reads.clear()
    rc, out, err = cli("queue", "--dry-run", "--json", "--source", "guardrail")
    assert rc == 0 and cli.reads == ["guardrail"] and json.loads(out)["evaluated"] == 0


def test_a_real_run_queues_a_signature_and_a_dry_run_writes_nothing(cli):
    rc, out, err = cli("queue", "--dry-run")
    assert rc == 0 and not (cli.world / lane.LEDGER_NAME).exists()
    rc, out, err = cli("queue", "--source", SOURCE)
    assert rc == 0 and [r["key"] for r in entry_rows(cli.world)] == ["pattern-signature:sig-7"]


def test_an_unknown_source_is_refused_by_the_parser_and_the_help_names_the_new_one(cli, capsys):
    with pytest.raises(SystemExit) as exc:
        lane.main(["queue", "--source", "journal"])
    assert exc.value.code == 2
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        lane.main(["queue", "--help"])
    assert exc.value.code == 0 and SOURCE in capsys.readouterr().out


def test_an_unreadable_signature_store_does_not_hide_the_others_and_the_exit_code_says_so(cli, monkeypatch):
    def half(source, agent):
        if source == SOURCE:
            raise RuntimeError("signature reader down")
        return [{"id": "rb-1", "status": "active", "type": "failure", "applies_to": "framework",
                 "title": "Read a write back instead of trusting the exit code",
                 "content": "The file on disk was stale after the writer reported success. Read it back.",
                 "category": "verification", "created": "2000-01-01T00:00:00"}]

    monkeypatch.setattr(lane, "read_store", half)
    rc, out, err = cli("queue")
    assert rc == 1 and "pattern-signature" in err and "screened 1" in out


def test_a_private_dial_reads_no_signature_store_and_writes_nothing(cli, monkeypatch):
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("deny", "private"))
    rc, out, err = cli("queue")
    assert rc == 0 and "OFF" in out and cli.reads == [] and not (cli.world / lane.LEDGER_NAME).exists()


def test_status_counts_the_queued_signature_with_the_other_lessons(cli):
    cli("queue", "--source", SOURCE)
    rc, out, err = cli("status", "--json")
    data = json.loads(out)
    assert rc == 0 and data["queued"] == 1 and data["screened"] == 1


def test_only_three_stores_are_sources_and_journals_and_experience_never_are():
    for source in ("journal", "experience", "hypothesis", "tree"):
        assert source not in lane.SOURCES
        assert lane.make_candidate(source, sig()) is None
