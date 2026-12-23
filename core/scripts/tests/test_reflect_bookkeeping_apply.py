"""Pins for reflect-bookkeeping.py batch-micro --apply and micro-settle ().

Before this change the caller carried batch-micro's stats_delta into pipeline meta
by hand, edited last_session_stats, wrote the pending-only slot back and read both
back. Each hand step could undo the counted-once contract (g-115-2439) or the
outcome-case normalisation (guard-4695); two incidents left a counted micro in the
slot to be counted twice (guard-5959). --apply is that procedure as one command and
micro-settle is the settle step before it.

Every store the section touches (pipeline meta, the micro slot, the slot's write
counter) is reached through a seam, so these tests drive the whole flow against an
in-memory fake and then pin the real wrappers' call shapes separately.
"""

from __future__ import annotations

import copy
import importlib.util
import io
import json
import sys
import types
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS_DIR / "reflect-bookkeeping.py"
SKILL = SCRIPTS_DIR.parent.parent / ".claude" / "skills" / "reflect-on-outcome" / "SKILL.md"
# The skill routes to its mode files, which carry the procedures this file pins.
MODES = [SCRIPTS_DIR.parent.parent / "core" / "config" / "reflect-modes" / f"outcome-{m}.md"
         for m in ("hypothesis-1", "hypothesis-2", "execution", "batch-micro")]


def _import():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("reflect_bookkeeping_apply", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["reflect_bookkeeping_apply"] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = _import()

TODAY = "2026-12-17"


def micro(claim, outcome=None, conf=0.6, ts="2026-12-10T10:00:00", **extra):
    m = {"claim": claim, "confidence": conf, "outcome": outcome, "_item_ts": ts,
         "category": "cat-a", "surprise": 0}
    m.update(extra)
    return m


def base_slot():
    return [
        micro("settled yes", "confirmed", 0.8, "2026-12-10T10:00:01"),
        micro("settled no", "corrected", 0.6, "2026-12-10T10:00:02"),
        micro("pending alpha", None, 0.5, "2026-12-10T10:00:03"),
        micro("pending beta", None, 0.6, "2026-12-10T10:00:04"),
    ]


def base_stats():
    return {
        "confirmed_all_time": 201,
        "corrected_all_time": 137,
        "total_all_time": 361,
        "accuracy_all_time": 0.595,
        "sessions_with_micros": 178,
        "last_session_stats": {"date": "2026-12-01", "total": 9, "confirmed": 1,
                               "corrected": 0, "accuracy_pct": 100.0,
                               "promoted_to_encoding": 0, "by_category": {}},
    }


class FakeStores:
    """In-memory stand-ins for pipeline meta, the micro slot and its write counter."""

    def __init__(self, stats="default", slot=None, agent="agent-a"):
        self.meta = {"last_updated": "t0"}
        if stats == "default":
            stats = base_stats()
        if stats is not None:
            self.meta["micro_hypothesis_stats"] = copy.deepcopy(stats)
        self.slot = copy.deepcopy(base_slot() if slot is None else slot)
        self.update_count = 7
        self.agent = agent
        self.calls = []
        self.fail_slot_write = False
        self.fail_stats_write = False
        self.drop_slot_writes = False
        self.meta_unreadable = False
        self.store_stats_as = None      # callable: what the store really keeps
        self.in_stats_write = None      # callable(self): runs inside the stats write
        self.before_slot_write = None   # callable(self): runs just before a slot write

    def read_meta(self):
        self.calls.append("meta-read")
        if self.meta_unreadable:
            raise MOD._ApplyError("meta_unreadable", "injected")
        return copy.deepcopy(self.meta)

    def write_stats(self, stats):
        self.calls.append("stats-write")
        if self.fail_stats_write:
            raise MOD._ApplyError("stats_write_failed", "injected")
        if self.in_stats_write:
            self.in_stats_write(self)
        kept = copy.deepcopy(stats)
        if self.store_stats_as:
            kept = self.store_stats_as(kept)
        self.meta["micro_hypothesis_stats"] = kept

    def slot_token(self):
        self.calls.append("slot-token")
        return self.update_count

    def read_slot(self):
        return copy.deepcopy(self.slot)

    def write_slot(self, items, token):
        self.calls.append("slot-write")
        if self.before_slot_write:
            self.before_slot_write(self)
        if self.fail_slot_write:
            raise MOD._ApplyError("slot_write_failed", "injected")
        if token != self.update_count:
            return "stale"
        if not self.drop_slot_writes:
            self.slot = copy.deepcopy(items)
        self.update_count += 1
        return "ok"

    def writes(self):
        return [c for c in self.calls if c in ("stats-write", "slot-write")]

    @property
    def stats(self):
        return self.meta.get("micro_hypothesis_stats")


def install(monkeypatch, stores):
    monkeypatch.setattr(MOD, "_read_pipeline_meta", stores.read_meta)
    monkeypatch.setattr(MOD, "_write_micro_stats", stores.write_stats)
    monkeypatch.setattr(MOD, "_micro_slot_update_count", stores.slot_token)
    monkeypatch.setattr(MOD, "_read_micro_hypotheses", stores.read_slot)
    monkeypatch.setattr(MOD, "_write_micro_slot", stores.write_slot)
    monkeypatch.setattr(MOD, "_apply_agent", lambda: stores.agent)
    monkeypatch.setattr(MOD, "_today", lambda: TODAY)
    monkeypatch.setattr(MOD, "_now_iso", lambda: TODAY + "T12:00:00")


def _capture_emit(monkeypatch):
    out = {}

    def fake_emit(payload, rc=0):
        out.update(payload)
        out["_rc"] = rc
        raise SystemExit(rc)

    monkeypatch.setattr(MOD, "_emit", fake_emit)
    return out


def run_batch(monkeypatch, stores, apply=True, cycle_id="cyc-1", init_stats=False):
    install(monkeypatch, stores)
    out = _capture_emit(monkeypatch)
    args = types.SimpleNamespace(apply=apply, cycle_id=cycle_id, init_stats=init_stats)
    with pytest.raises(SystemExit):
        MOD.cmd_batch_micro(args)
    return out


def run_settle(monkeypatch, stores, decisions):
    install(monkeypatch, stores)
    out = _capture_emit(monkeypatch)
    raw = decisions if isinstance(decisions, str) else json.dumps(decisions)
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    with pytest.raises(SystemExit):
        MOD.cmd_micro_settle(None)
    return out


def claims(items):
    return [m["claim"] for m in items]


# -- --apply: the counted-once flow --------------------------------------------

def test_apply_counts_settled_derives_the_total_and_prunes_the_slot(monkeypatch):
    s = FakeStores()
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 0, out
    st = s.stats
    assert st["confirmed_all_time"] == 202 and st["corrected_all_time"] == 138
    # DERIVED total: confirmed + corrected + pending now, never += total ()
    assert st["total_all_time"] == 202 + 138 + 2
    # accuracy is recomputed at the 3-decimal precision merge_pipeline_meta uses
    assert st["accuracy_all_time"] == round(202 / 340, 3) == 0.594
    assert st["sessions_with_micros"] == 179
    lss = st["last_session_stats"]
    assert lss["date"] == TODAY and lss["total"] == 4
    assert (lss["confirmed"], lss["corrected"], lss["accuracy_pct"]) == (1, 1, 50.0)
    assert claims(s.slot) == ["pending alpha", "pending beta"]
    ap = out["applied"]
    assert ap["stats"] == "written" and ap["sessions_bumped"] is True
    assert ap["counted_now"] == {"confirmed": 1, "corrected": 1, "voided": 0}
    assert ap["slot"] == {"before": 4, "pruned": 2, "after": 2, "verified": True}


def test_stats_are_written_before_the_slot_is_pruned(monkeypatch):
    # guard-5959: counting first and pruning second is what makes a half-done
    # apply recoverable. The reverse order loses the counts for good.
    s = FakeStores()
    run_batch(monkeypatch, s)
    assert s.writes() == ["stats-write", "slot-write"]


def test_unknown_stats_keys_and_other_agents_tokens_survive(monkeypatch):
    stats = base_stats()
    stats["future_key"] = {"keep": [1, 2]}
    stats["last_apply_by_agent"] = {"agent-b": {"cycle_id": "other", "counted": ["abc123abc123"]}}
    s = FakeStores(stats=stats)
    run_batch(monkeypatch, s)
    assert s.stats["future_key"] == {"keep": [1, 2]}
    assert s.stats["last_apply_by_agent"]["agent-b"] == {"cycle_id": "other", "counted": ["abc123abc123"]}
    assert s.stats["last_apply_by_agent"]["agent-a"]["cycle_id"] == "cyc-1"


def test_next_micro_stats_does_not_mutate_the_stored_object():
    stats = base_stats()
    before = copy.deepcopy(stats)
    payload = {"stats_delta": {"pending_now": 2}, "total": 4, "confirmed": 1, "corrected": 1,
               "accuracy_pct": 50.0, "promoted_to_encoding": 0, "by_category": {}}
    MOD._next_micro_stats(stats, payload, [("i1", "confirmed")], "agent-a", "c1", False)
    assert stats == before


def test_same_cycle_second_pass_does_not_bump_sessions(monkeypatch):
    # A cycle that settles a micro at close runs batch-micro twice. The bump is
    # once per CYCLE, not once per pass (gap-248).
    s = FakeStores()
    run_batch(monkeypatch, s, cycle_id="cyc-1")
    s.slot[0]["outcome"] = "confirmed"      # a micro settled after the first pass
    out = run_batch(monkeypatch, s, cycle_id="cyc-1")
    assert s.stats["sessions_with_micros"] == 179
    assert out["applied"]["sessions_bumped"] is False
    assert s.stats["confirmed_all_time"] == 203   # the new settlement is still counted


def test_a_new_cycle_bumps_sessions_again(monkeypatch):
    s = FakeStores()
    run_batch(monkeypatch, s, cycle_id="cyc-1")
    run_batch(monkeypatch, s, cycle_id="cyc-2")
    assert s.stats["sessions_with_micros"] == 180


def test_nothing_settled_still_counts_the_cycle_but_writes_no_slot(monkeypatch):
    s = FakeStores(slot=[micro("p1"), micro("p2", ts="2026-12-10T10:00:09")])
    out = run_batch(monkeypatch, s)
    assert s.writes() == ["stats-write"]
    assert s.stats["sessions_with_micros"] == 179
    assert s.stats["total_all_time"] == 201 + 137 + 2
    assert out["applied"]["slot"]["pruned"] == 0


def test_an_unchanged_stats_object_is_not_rewritten(monkeypatch):
    s = FakeStores(slot=[micro("p1")])
    run_batch(monkeypatch, s)
    out = run_batch(monkeypatch, s)
    assert s.calls.count("stats-write") == 1
    assert out["applied"]["stats"] == "unchanged"


def test_accuracy_is_left_alone_while_nothing_has_ever_resolved(monkeypatch):
    stats = {"confirmed_all_time": 0, "corrected_all_time": 0, "total_all_time": 0,
             "accuracy_all_time": 0.0, "sessions_with_micros": 0}
    s = FakeStores(stats=stats, slot=[micro("p1")])
    run_batch(monkeypatch, s)
    assert s.stats["accuracy_all_time"] == 0.0


def test_apply_off_by_default_writes_nothing(monkeypatch):
    s = FakeStores()
    out = run_batch(monkeypatch, s, apply=False, cycle_id=None)
    assert s.writes() == [] and "applied" not in out
    assert out["stats_delta"]["confirmed_delta"] == 1


def test_an_empty_slot_with_apply_touches_no_store(monkeypatch):
    s = FakeStores(slot=[])
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 0 and out["applied"] is None
    assert s.calls == []


def test_a_flagged_pass_still_applies_and_exits_one(monkeypatch):
    slot = [micro("sure and wrong", "corrected", 0.95, "2026-12-10T10:00:01"), micro("p1")]
    s = FakeStores(slot=slot)
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 1 and "overconfident_misses" in out["flags"]
    assert out["applied"]["stats"] == "written" and claims(s.slot) == ["p1"]


# -- --apply: the case contract (guard-4695) and the residual bucket (rb-7837) --

def test_uppercase_outcomes_are_counted_and_pruned(monkeypatch):
    slot = [micro("up yes", "CONFIRMED", 0.8, "2026-12-10T10:00:01"),
            micro("up no", "CORRECTED", 0.6, "2026-12-10T10:00:02"), micro("p1")]
    s = FakeStores(slot=slot)
    run_batch(monkeypatch, s)
    assert (s.stats["confirmed_all_time"], s.stats["corrected_all_time"]) == (202, 138)
    assert claims(s.slot) == ["p1"]


def test_unrecognised_outcomes_are_kept_flagged_and_the_buckets_sum(monkeypatch):
    slot = [micro("yes", "confirmed", 0.8, "2026-12-10T10:00:01"),
            micro("gone stale", "EXPIRED", 0.6, "2026-12-10T10:00:02"),
            micro("typo", "confrimed", 0.6, "2026-12-10T10:00:03"),
            micro("blank", "", 0.6, "2026-12-10T10:00:04"),
            micro("p1", None, 0.6, "2026-12-10T10:00:05")]
    s = FakeStores(slot=slot)
    out = run_batch(monkeypatch, s)
    assert out["unrecognised"] == 3
    assert (out["confirmed"] + out["corrected"] + out["unresolved"] + out["unrecognised"]
            == out["total"])
    assert "unrecognised_outcomes" in out["flags"] and out["_rc"] == 1
    assert claims(out["micro_hypotheses_writeback"]) == ["gone stale", "typo", "blank", "p1"]
    assert claims(s.slot) == ["gone stale", "typo", "blank", "p1"]
    # only the pending micro belongs in the derived total
    assert s.stats["total_all_time"] == 202 + 137 + 1


# -- --apply: refusals write nothing ------------------------------------------

@pytest.mark.parametrize("cycle_id", [None, "", "has space", "x" * 81, "semi;colon"])
def test_apply_without_a_valid_cycle_id_is_refused_before_any_read(monkeypatch, cycle_id):
    s = FakeStores()
    out = run_batch(monkeypatch, s, cycle_id=cycle_id)
    assert out["_rc"] == 2 and out["error"] == "cycle_id_required"
    assert s.calls == []


@pytest.mark.parametrize("kw", [{"cycle_id": "c1"}, {"init_stats": True}])
def test_apply_flags_without_apply_are_refused_not_ignored(monkeypatch, kw):
    # A caller who types --cycle-id and forgets --apply must not believe a count happened.
    s = FakeStores()
    install(monkeypatch, s)
    out = _capture_emit(monkeypatch)
    args = types.SimpleNamespace(apply=False, cycle_id=kw.get("cycle_id"),
                                 init_stats=kw.get("init_stats", False))
    with pytest.raises(SystemExit):
        MOD.cmd_batch_micro(args)
    assert out["_rc"] == 2 and out["error"] == "apply_flag_without_apply"
    assert s.calls == []


def test_unreadable_meta_refuses_before_any_write(monkeypatch):
    s = FakeStores()
    s.meta_unreadable = True
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 3 and out["error"] == "meta_unreadable"
    assert s.writes() == [] and len(s.slot) == 4


def test_a_missing_stats_object_is_refused_not_started_from_zero(monkeypatch):
    s = FakeStores(stats=None)
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 3 and out["error"] == "stats_key_absent"
    assert out["applied"]["stats"] == "unwritten"
    assert s.writes() == []


def test_an_empty_stats_object_needs_init_stats(monkeypatch):
    s = FakeStores(stats={})
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 3 and out["error"] == "stats_empty" and s.writes() == []
    out = run_batch(monkeypatch, s, init_stats=True)
    assert out["_rc"] == 0
    assert (s.stats["confirmed_all_time"], s.stats["corrected_all_time"],
            s.stats["sessions_with_micros"]) == (1, 1, 1)
    assert s.stats["total_all_time"] == 4


@pytest.mark.parametrize("broken", [
    {"confirmed_all_time": 5, "sessions_with_micros": 2},                          # a counter absent
    {"confirmed_all_time": "5", "corrected_all_time": 1, "sessions_with_micros": 2},  # a string
    {"confirmed_all_time": True, "corrected_all_time": 1, "sessions_with_micros": 2},  # a bool
    {"confirmed_all_time": -1, "corrected_all_time": 1, "sessions_with_micros": 2},    # negative
])
def test_a_counter_that_cannot_be_read_is_refused(monkeypatch, broken):
    s = FakeStores(stats=broken)
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 3 and out["error"] == "stats_counter_unreadable"
    assert s.writes() == []


# -- --apply: partial failure and the retry -------------------------------------

def test_a_failed_stats_write_leaves_the_slot_alone(monkeypatch):
    s = FakeStores()
    s.fail_stats_write = True
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 3 and out["error"] == "stats_write_failed"
    assert out["applied"]["stats"] == "write-attempted"
    assert len(s.slot) == 4 and s.stats == base_stats()


def test_a_stats_readback_mismatch_does_not_prune(monkeypatch):
    s = FakeStores()
    s.store_stats_as = lambda stats: {k: v for k, v in stats.items() if k != "last_session_stats"}
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 3 and out["error"] == "stats_readback_mismatch"
    assert "slot-write" not in s.calls and len(s.slot) == 4


def test_retry_after_a_failed_prune_counts_each_micro_once(monkeypatch):
    s = FakeStores()
    s.fail_slot_write = True
    first = run_batch(monkeypatch, s)
    assert first["_rc"] == 3 and first["error"] == "slot_write_failed"
    assert first["applied"]["stats"] == "written" and len(s.slot) == 4
    assert (s.stats["confirmed_all_time"], s.stats["corrected_all_time"]) == (202, 138)
    s.fail_slot_write = False
    second = run_batch(monkeypatch, s)
    assert second["_rc"] == 0
    assert (s.stats["confirmed_all_time"], s.stats["corrected_all_time"]) == (202, 138)
    assert s.stats["sessions_with_micros"] == 179
    assert second["applied"]["already_counted"] == 2
    assert second["applied"]["counted_now"] == {"confirmed": 0, "corrected": 0, "voided": 0}
    assert second["applied"]["stats"] == "unchanged"
    assert claims(s.slot) == ["pending alpha", "pending beta"]


def test_retry_with_one_more_settlement_counts_only_the_new_one(monkeypatch):
    # The set a fingerprint of the whole settled set would have missed: after a
    # failed prune a THIRD micro settles, so the settled set is a superset.
    s = FakeStores()
    s.fail_slot_write = True
    run_batch(monkeypatch, s)
    s.fail_slot_write = False
    s.slot[2]["outcome"] = "confirmed"
    out = run_batch(monkeypatch, s)
    assert out["applied"]["counted_now"] == {"confirmed": 1, "corrected": 0, "voided": 0}
    assert (s.stats["confirmed_all_time"], s.stats["corrected_all_time"]) == (203, 138)
    assert claims(s.slot) == ["pending beta"]


def test_retry_counts_an_identical_extra_entry_the_token_did_not_cover(monkeypatch):
    # The token is a multiset, as the prune is: two identical settled entries were
    # counted before the prune failed, and a third identical one has settled since.
    twin = micro("twin", "confirmed", 0.8, "2026-12-10T10:00:01")
    s = FakeStores(slot=[copy.deepcopy(twin), copy.deepcopy(twin), micro("p1")])
    s.fail_slot_write = True
    first = run_batch(monkeypatch, s)
    assert first["_rc"] == 3 and first["applied"]["counted_now"] == {"confirmed": 2, "corrected": 0, "voided": 0}
    assert s.stats["confirmed_all_time"] == 203
    s.fail_slot_write = False
    s.slot.append(copy.deepcopy(twin))
    second = run_batch(monkeypatch, s)
    assert second["_rc"] == 0
    assert second["applied"]["already_counted"] == 2
    assert second["applied"]["counted_now"] == {"confirmed": 1, "corrected": 0, "voided": 0}
    assert s.stats["confirmed_all_time"] == 204
    assert claims(s.slot) == ["p1"]


# -- --apply: the prune re-reads the slot and is fenced ------------------------

def test_a_micro_appended_during_the_apply_survives_the_prune(monkeypatch):
    s = FakeStores()

    def append_once(st):
        if not getattr(st, "_appended", False):
            st._appended = True
            st.slot.append(micro("appended meanwhile", None, 0.5, "2026-12-17T11:59:59"))
            st.update_count += 1          # an append is a write: the counter moves

    s.before_slot_write = append_once
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 0
    assert s.calls.count("slot-write") == 2          # the first was refused as stale
    assert claims(s.slot) == ["pending alpha", "pending beta", "appended meanwhile"]


def test_a_micro_appended_before_the_prune_read_survives_it(monkeypatch):
    s = FakeStores()

    def append_during_stats_write(st):
        st.slot.append(micro("late arrival", None, 0.5, "2026-12-17T11:59:59"))
        st.update_count += 1

    s.in_stats_write = append_during_stats_write
    run_batch(monkeypatch, s)
    assert claims(s.slot) == ["pending alpha", "pending beta", "late arrival"]


def test_the_prune_removes_a_counted_identity_no_more_often_than_it_was_counted(monkeypatch):
    twin = micro("twin", "confirmed", 0.8, "2026-12-10T10:00:01")
    s = FakeStores(slot=[copy.deepcopy(twin), micro("p1")])

    def a_third_identical_settlement(st):
        st.slot.append(copy.deepcopy(twin))
        st.update_count += 1

    s.in_stats_write = a_third_identical_settlement
    run_batch(monkeypatch, s)
    # one twin was counted, so one twin goes; the other settled copy waits for the next pass
    assert claims(s.slot) == ["p1", "twin"]
    assert s.stats["confirmed_all_time"] == 202


def test_a_slot_that_keeps_changing_is_busy_not_overwritten(monkeypatch):
    s = FakeStores()

    def always_move(st):
        st.update_count += 1

    s.before_slot_write = always_move
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 3 and out["error"] == "slot_busy"
    assert out["applied"]["stats"] == "written"
    assert len(s.slot) == 4 and s.calls.count("slot-write") == 3


def test_a_slot_write_the_daemon_drops_is_caught_by_the_readback(monkeypatch):
    s = FakeStores()
    s.drop_slot_writes = True
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 3 and out["error"] == "slot_readback_mismatch"


# -- the real wrappers' call shapes ----------------------------------------------

class _Run:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def _fake_subprocess(monkeypatch, by_script):
    calls = []

    def fake_run(argv, **kw):
        calls.append({"argv": argv, "input": kw.get("input"), "kw": kw})
        script = Path(argv[1]).name
        reply = by_script[script]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(MOD.subprocess, "run", fake_run)
    return calls


def test_the_wrappers_are_called_with_the_shapes_they_accept(monkeypatch):
    stats = {"confirmed_all_time": 1}
    calls = _fake_subprocess(monkeypatch, {
        "pipeline-read.sh": _Run(0, json.dumps({"micro_hypothesis_stats": stats})),
        "pipeline-meta-update.sh": _Run(0, "{}"),
        "wm-ages.sh": _Run(0, json.dumps({"micro_hypotheses": {"update_count": 144, "item_count": 30}})),
        "wm-set.sh": _Run(0, "ok"),
    })
    assert MOD._read_pipeline_meta() == {"micro_hypothesis_stats": stats}
    MOD._write_micro_stats({"confirmed_all_time": 2, "x": "é"})
    assert MOD._micro_slot_update_count() == 144
    assert MOD._write_micro_slot([{"claim": "c"}], 144) == "ok"
    root = Path(MOD.PROJECT_ROOT) / "core" / "scripts"
    argvs = [c["argv"] for c in calls]
    assert argvs[0] == [MOD.BASH, (root / "pipeline-read.sh").as_posix(), "--meta"]
    assert argvs[1][:3] == [MOD.BASH, (root / "pipeline-meta-update.sh").as_posix(), "micro_hypothesis_stats"]
    assert json.loads(argvs[1][3]) == {"confirmed_all_time": 2, "x": "é"}   # one JSON positional
    assert " " in argvs[1][3]   # Git Bash on Windows empties an unquoted (space-free) argument
    assert calls[1]["input"] is None
    assert argvs[2] == [MOD.BASH, (root / "wm-ages.sh").as_posix(), "--json"]
    assert argvs[3] == [MOD.BASH, (root / "wm-set.sh").as_posix(), "micro_hypotheses", "--expect-update-count", "144"]
    assert json.loads(calls[3]["input"]) == [{"claim": "c"}]                 # the slot rides stdin
    assert all(c["kw"].get("cwd") == str(MOD.PROJECT_ROOT) for c in calls)


def test_a_stale_slot_write_is_distinguished_from_a_failed_one(monkeypatch):
    _fake_subprocess(monkeypatch, {"wm-set.sh": _Run(9, "", "stale_write")})
    assert MOD._write_micro_slot([], 3) == "stale"
    _fake_subprocess(monkeypatch, {"wm-set.sh": _Run(1, "", "daemon down")})
    with pytest.raises(MOD._ApplyError) as e:
        MOD._write_micro_slot([], 3)
    assert e.value.code == "slot_write_failed"


@pytest.mark.parametrize("reply, code", [
    (_Run(1, "", "boom"), "meta_unreadable"),
    (_Run(0, "not json at all"), "meta_unparsable"),
    (_Run(0, "[1, 2]"), "meta_unparsable"),
    (OSError("no bash"), "wrapper_failed"),
])
def test_an_unreadable_meta_names_why(monkeypatch, reply, code):
    _fake_subprocess(monkeypatch, {"pipeline-read.sh": reply})
    with pytest.raises(MOD._ApplyError) as e:
        MOD._read_pipeline_meta()
    assert e.value.code == code


@pytest.mark.parametrize("reply", [
    _Run(1, "", "down"),
    _Run(0, "{}"),
    _Run(0, json.dumps({"micro_hypotheses": {"update_count": "7"}})),
    _Run(0, json.dumps({"micro_hypotheses": {"update_count": True}})),
])
def test_an_unreadable_slot_counter_refuses(monkeypatch, reply):
    _fake_subprocess(monkeypatch, {"wm-ages.sh": reply})
    with pytest.raises(MOD._ApplyError) as e:
        MOD._micro_slot_update_count()
    assert e.value.code == "slot_token_unreadable"


def test_a_failed_stats_write_names_the_wrapper(monkeypatch):
    _fake_subprocess(monkeypatch, {"pipeline-meta-update.sh": _Run(1, "", "daemon unreachable")})
    with pytest.raises(MOD._ApplyError) as e:
        MOD._write_micro_stats({"confirmed_all_time": 1})
    assert e.value.code == "stats_write_failed"


# -- micro-settle ---------------------------------------------------------------

def test_settle_marks_outcome_surprise_and_resolution_and_touches_nothing_else(monkeypatch):
    s = FakeStores()
    before = copy.deepcopy(s.slot)
    out = run_settle(monkeypatch, s, [
        {"claim_prefix": "pending alpha", "outcome": "Confirmed", "evidence": "read the file: it is there"}])
    assert out["_rc"] == 0, out
    got = s.slot[2]
    assert got["outcome"] == "confirmed"
    assert got["resolved_via"] == MOD.SETTLE_VIA and got["resolved_at"] == TODAY + "T12:00:00"
    assert got["resolution_evidence"] == "read the file: it is there"
    assert got["surprise"] == MOD.compute_surprise("confirmed", 0.5)
    assert got["_item_ts"] == before[2]["_item_ts"] and got["claim"] == "pending alpha"
    assert [s.slot[i] for i in (0, 1, 3)] == [before[i] for i in (0, 1, 3)]
    assert out["pending_after"] == 1 and out["slot_total"] == 4
    assert out["settled"] == [{"claim_prefix": "pending alpha", "outcome": "confirmed",
                               "surprise": got["surprise"]}]


def test_settle_handles_several_decisions_in_one_write(monkeypatch):
    s = FakeStores()
    run_settle(monkeypatch, s, [
        {"claim_prefix": "pending al", "outcome": "confirmed", "evidence": "e1"},
        {"claim_prefix": "pending be", "outcome": "CORRECTED", "evidence": "e2"}])
    assert [m["outcome"] for m in s.slot] == ["confirmed", "corrected", "confirmed", "corrected"]
    assert s.calls.count("slot-write") == 1


@pytest.mark.parametrize("decisions, code", [
    ([{"claim_prefix": "nothing like this", "outcome": "confirmed", "evidence": "e"}], "no_match"),
    ([{"claim_prefix": "pending", "outcome": "confirmed", "evidence": "e"}], "ambiguous"),
    ([{"claim_prefix": "settled yes", "outcome": "corrected", "evidence": "e"}], "already_settled"),
    ([{"claim_prefix": "pending al", "outcome": "maybe", "evidence": "e"}], "outcome_invalid"),
    ([{"claim_prefix": "pending al", "outcome": "confirmed", "evidence": "  "}], "evidence_required"),
    ([{"claim_prefix": "pending al", "outcome": "confirmed"}], "evidence_required"),
    ([{"claim_prefix": "  ", "outcome": "confirmed", "evidence": "e"}], "decision_malformed"),
    (["a string"], "decision_malformed"),
    ([], "stdin_not_a_list"),
    ({"claim_prefix": "pending al"}, "stdin_not_a_list"),
    ("{not json", "stdin_not_json"),
    ("", "stdin_empty"),
    ([{"claim_prefix": "pending al", "outcome": "confirmed", "evidence": "e"},
      {"claim_prefix": "pending alpha", "outcome": "corrected", "evidence": "e2"}], "already_settled"),
])
def test_settle_refusals_write_nothing(monkeypatch, decisions, code):
    s = FakeStores()
    before = copy.deepcopy(s.slot)
    out = run_settle(monkeypatch, s, decisions)
    assert out["_rc"] == 2 and out["error"] == code, out
    assert s.slot == before and "slot-write" not in s.calls


def test_settle_retries_when_the_slot_moved_and_keeps_the_concurrent_append(monkeypatch):
    s = FakeStores()

    def append_once(st):
        if not getattr(st, "_appended", False):
            st._appended = True
            st.slot.append(micro("appended meanwhile", None, 0.5, "2026-12-17T11:59:59"))
            st.update_count += 1

    s.before_slot_write = append_once
    out = run_settle(monkeypatch, s, [
        {"claim_prefix": "pending al", "outcome": "confirmed", "evidence": "e"}])
    assert out["_rc"] == 0 and s.calls.count("slot-write") == 2
    assert claims(s.slot)[-1] == "appended meanwhile" and s.slot[2]["outcome"] == "confirmed"


def test_settle_that_the_daemon_drops_is_caught_by_the_readback(monkeypatch):
    s = FakeStores()
    s.drop_slot_writes = True
    out = run_settle(monkeypatch, s, [
        {"claim_prefix": "pending al", "outcome": "confirmed", "evidence": "e"}])
    assert out["_rc"] == 3 and out["error"] == "slot_readback_mismatch"


def test_settle_then_apply_counts_and_prunes_what_was_settled(monkeypatch):
    s = FakeStores(slot=[micro("alpha claim", None, 0.7, "2026-12-10T10:00:01"),
                         micro("beta claim", None, 0.7, "2026-12-10T10:00:02"),
                         micro("gamma claim", None, 0.7, "2026-12-10T10:00:03")])
    run_settle(monkeypatch, s, [
        {"claim_prefix": "alpha", "outcome": "confirmed", "evidence": "e1"},
        {"claim_prefix": "beta", "outcome": "corrected", "evidence": "e2"}])
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 0
    assert (s.stats["confirmed_all_time"], s.stats["corrected_all_time"]) == (202, 138)
    assert claims(s.slot) == ["gamma claim"]


# -- wiring ---------------------------------------------------------------------

def test_main_registers_the_flags_and_the_subcommand(monkeypatch):
    assert MOD.DISPATCH["micro-settle"] is MOD.cmd_micro_settle
    seen = {}
    monkeypatch.setitem(MOD.DISPATCH, "batch-micro", lambda a: seen.update(vars(a)))
    monkeypatch.setattr(MOD, "log_script_decision", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", ["rb", "batch-micro", "--apply", "--cycle-id", "c-1", "--init-stats"])
    MOD.main()
    assert seen["apply"] is True and seen["cycle_id"] == "c-1" and seen["init_stats"] is True
    monkeypatch.setattr(sys, "argv", ["rb", "batch-micro"])
    MOD.main()
    assert seen["apply"] is False and seen["cycle_id"] is None and seen["init_stats"] is False


def test_the_real_emit_carries_a_refusal_as_json_and_exit_two(monkeypatch, capsys):
    monkeypatch.setattr(MOD, "log_script_decision", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", ["rb", "batch-micro", "--apply"])
    with pytest.raises(SystemExit) as e:
        MOD.main()
    assert e.value.code == 2
    assert json.loads(capsys.readouterr().out)["error"] == "cycle_id_required"


def test_the_reflect_skill_points_at_the_commands_not_the_hand_procedure():
    text = "\n".join(f.read_text(encoding="utf-8") for f in [SKILL, *MODES])
    assert "batch-micro --apply --cycle-id" in text
    assert "reflect-bookkeeping.sh micro-settle" in text
    assert "pipeline-meta-update.sh micro_hypothesis_stats" not in text   # the retired hand step


# -- --enqueue: Step 3's queue items --------------------------------------------

class FakeQueue:
    """encoding_queue, category-resolve.sh and wm-append.sh behind the module's seams."""

    def __init__(self, queued=None, nodes=None, fail_append_at=None):
        self.queue = list(queued or [])
        self.nodes = nodes or {}
        self.fail_append_at = fail_append_at
        self.appends = 0
        self.wrapper_calls = []

    def read_slot(self, name):
        assert name == "encoding_queue"
        return copy.deepcopy(self.queue)

    def run_wrapper(self, name, *argv, stdin=None):
        self.wrapper_calls.append((name, argv))
        if name == "category-resolve.sh":
            label = argv[1]
            node = self.nodes.get(label)
            row = {"label": label, "answer": "node", "tree_node": node} if node else \
                {"label": label, "answer": "no-node", "reason": "x"}
            return 0, json.dumps(row) + "\n", ""
        assert name == "wm-append.sh" and argv == ("encoding_queue",)
        self.appends += 1
        if self.fail_append_at == self.appends:
            return 1, "", "Error: write refused"
        self.queue.append(json.loads(stdin))
        return 0, "", ""


def surprising_slot():
    return [
        micro("wrong and sure", "corrected", 0.9, "2026-12-10T10:00:01", category="cat-a"),
        micro("right and doubtful", "confirmed", 0.2, "2026-12-10T10:00:02", category="cat-b"),
        micro("dull", "confirmed", 0.6, "2026-12-10T10:00:03"),
    ]


def run_enqueue(monkeypatch, stores, queue, apply=False):
    install(monkeypatch, stores)
    monkeypatch.setattr(MOD, "_read_wm_slot", queue.read_slot)
    monkeypatch.setattr(MOD, "_run_wrapper", queue.run_wrapper)
    out = _capture_emit(monkeypatch)
    args = types.SimpleNamespace(apply=apply, cycle_id="cyc-1" if apply else None,
                                 init_stats=False, enqueue=True)
    with pytest.raises(SystemExit):
        MOD.cmd_batch_micro(args)
    return out


def test_enqueue_queues_each_promoted_surprise_as_the_step3_item(monkeypatch):
    q = FakeQueue(nodes={"cat-a": "domain/cat-a-node"})
    out = run_enqueue(monkeypatch, FakeStores(slot=surprising_slot()), q)
    assert out["enqueue"]["enqueued"] == 2 and out["enqueue"]["already_queued"] == 0
    first, second = q.queue
    assert first == {"observation": "MICRO: wrong and sure — predicted 90% → corrected",
                     "encoding_score": 0.95, "target_article": "domain/cat-a-node",
                     "priority_class": "micro_surprise", "source_horizon": "micro",
                     "timestamp": TODAY + "T12:00:00"}
    assert second["observation"] == "MICRO: right and doubtful — predicted 20% → confirmed"
    assert second["target_article"] is None and second["encoding_score"] == 0.9


def test_a_second_run_enqueues_nothing(monkeypatch):
    q = FakeQueue()
    run_enqueue(monkeypatch, FakeStores(slot=surprising_slot()), q)
    q.queue[0]["observation"] = "  micro: WRONG and sure — predicted 90% → corrected "
    out = run_enqueue(monkeypatch, FakeStores(slot=surprising_slot()), q)
    assert out["enqueue"] == {"enqueued": 0, "already_queued": 2, "items": []}
    assert q.appends == 2


def test_no_surprises_makes_no_queue_call(monkeypatch):
    q = FakeQueue()
    out = run_enqueue(monkeypatch, FakeStores(slot=[micro("dull", "confirmed", 0.6)]), q)
    assert out["enqueue"]["enqueued"] == 0 and q.wrapper_calls == []
    out = run_enqueue(monkeypatch, FakeStores(slot=[]), q)
    assert out["enqueue"] == {"enqueued": 0, "already_queued": 0, "items": []}


def test_a_failed_append_is_rc3_and_names_what_landed(monkeypatch):
    q = FakeQueue(fail_append_at=2)
    out = run_enqueue(monkeypatch, FakeStores(slot=surprising_slot()), q)
    assert out["_rc"] == 3 and out["error"] == "enqueue_failed"
    assert out["enqueue"]["enqueued"] == 1 and "rc=1" in out["detail"]


def test_a_failed_append_is_before_the_apply_so_the_re_run_loses_nothing(monkeypatch):
    # The apply prunes the micros the items are made from: after it, a re-run had none left to queue.
    s, q = FakeStores(slot=surprising_slot()), FakeQueue(fail_append_at=2)
    out = run_enqueue(monkeypatch, s, q, apply=True)
    assert out["_rc"] == 3 and out["error"] == "enqueue_failed" and "applied" not in out
    assert "nothing is counted yet" in out["detail"] and "leave --enqueue out" in out["detail"]
    assert s.writes() == [] and len(s.slot) == 3
    out = run_enqueue(monkeypatch, s, q, apply=True)
    assert out["enqueue"]["already_queued"] == 1 and out["enqueue"]["enqueued"] == 1
    assert out["applied"]["stats"] == "written" and claims(s.slot) == [] and len(q.queue) == 2


def test_an_apply_that_does_not_finish_has_queued_its_surprises(monkeypatch):
    s, q = FakeStores(slot=surprising_slot()), FakeQueue()
    s.fail_stats_write = True
    out = run_enqueue(monkeypatch, s, q, apply=True)
    assert out["_rc"] == 3 and out["error"] == "stats_write_failed" and out["enqueue"]["enqueued"] == 2
    s.fail_stats_write = False
    out = run_enqueue(monkeypatch, s, q, apply=True)
    assert out["enqueue"] == {"enqueued": 0, "already_queued": 2, "items": []} and len(q.queue) == 2


def test_enqueue_with_the_apply_and_without_enqueue_nothing_is_queued(monkeypatch):
    s = FakeStores(slot=surprising_slot())
    q = FakeQueue()
    out = run_enqueue(monkeypatch, s, q, apply=True)
    assert out["applied"] and out["enqueue"]["enqueued"] == 2
    out = run_batch(monkeypatch, FakeStores(slot=surprising_slot()), apply=False)
    assert "enqueue" not in out


def test_the_mode_file_enqueues_through_the_script():
    text = (SCRIPTS_DIR.parent / "config" / "reflect-modes" / "outcome-batch-micro.md").read_text(encoding="utf-8")
    assert "batch-micro --apply --cycle-id <cycle-id> --enqueue" in text
    assert "wm-append.sh encoding_queue" not in text


# -- : a confidence that arrived as text -----------------------------

def test_apply_reads_a_numeric_string_confidence(monkeypatch):
    s = FakeStores(slot=[micro("said it was sure", "corrected", "0.85", "2026-12-10T10:00:01"),
                         micro("said it was unlikely", "confirmed", "0.3", "2026-12-10T10:00:02")])
    out = run_batch(monkeypatch, s)
    assert out["unreadable_confidence"] == [] and "unreadable_confidence" not in out["flags"]
    assert (out["overconfident_misses"], out["underconfident_hits"]) == (1, 1)
    assert [r["claim"] for r in out["surprises"]] == ["said it was sure", "said it was unlikely"]
    assert claims(s.slot) == []


@pytest.mark.parametrize("value", ["high", True, "nan"])
def test_apply_flags_a_confidence_that_holds_no_number(monkeypatch, value):
    s = FakeStores(slot=[micro("said nothing usable", "confirmed", value, "2026-12-10T10:00:01"),
                         micro("said it plainly", "corrected", 0.6, "2026-12-10T10:00:02")])
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 1 and "unreadable_confidence" in out["flags"], out
    assert out["unreadable_confidence"] == [
        {"index": 0, "claim": "said nothing usable", "confidence": value}]
    # left out of every confidence-based count: no underconfident hit, no surprise
    assert out["underconfident_hits"] == 0 and out["surprises"] == []
    # settled is settled: the row is still counted and leaves the slot
    assert (s.stats["confirmed_all_time"], s.stats["corrected_all_time"]) == (202, 138)
    assert claims(s.slot) == []


def test_settle_reads_a_string_confidence_and_the_batch_then_applies(monkeypatch):
    s = FakeStores(slot=[micro("alpha claim", None, "0.9", "2026-12-10T10:00:01"),
                         micro("beta claim", None, "high", "2026-12-10T10:00:02")])
    out = run_settle(monkeypatch, s, [
        {"claim_prefix": "alpha", "outcome": "corrected", "evidence": "e1"},
        {"claim_prefix": "beta", "outcome": "confirmed", "evidence": "e2"}])
    assert out["_rc"] == 0, out
    assert [m["outcome"] for m in s.slot] == ["corrected", "confirmed"]
    assert [m["surprise"] for m in s.slot] == [9, None]
    assert [r.get("unreadable_confidence") for r in out["settled"]] == [None, "high"]
    out = run_batch(monkeypatch, s)
    assert out["_rc"] == 1 and out["overconfident_misses"] == 1, out
    assert claims(s.slot) == []


# -- --journal: Step 5's journal block (LLM reduction item 410) -------------------

JOURNAL_FILE = "agent-a/journal/2026/12/2026-12-17.md"


class FakeJournal:
    """journal-append.sh --block behind the module's _run_wrapper seam, writing the day
    file the way the real wrapper does ("\\n## <title>\\n<body>\\n")."""

    def __init__(self, agent_dir, mode="ok"):
        self.agent_dir = agent_dir
        self.mode = mode
        self.calls = []

    def day(self):
        return self.agent_dir / "journal" / "2026" / "12" / "2026-12-17.md"

    def run_wrapper(self, name, *argv, stdin=None):
        assert name == "journal-append.sh", name
        self.calls.append((argv, stdin))
        if self.mode == "raise":
            raise MOD._ApplyError("wrapper_failed", "journal-append.sh: TimeoutExpired")
        if self.mode == "fail":
            return 1, "", "[journal-append] --block body is empty"
        if self.mode == "worker":
            return 0, "", "[journal-append] BODY=worker — SKIPPED agent-wide journal append"
        if self.mode != "lie":
            self.day().parent.mkdir(parents=True, exist_ok=True)
            with open(self.day(), "a", encoding="utf-8") as f:
                f.write(f"\n## {argv[1]}\n{stdin}\n")
        return 0, f"[journal-append] ok: block={argv[1]} file={JOURNAL_FILE}\n", ""


def run_journal(monkeypatch, stores, journal, cycle_id="cyc-1", apply=True, enqueue=False, queue=None):
    install(monkeypatch, stores)
    monkeypatch.setattr(MOD, "AGENT_DIR", str(journal.agent_dir))

    def route(name, *argv, stdin=None):
        if name == "journal-append.sh":
            return journal.run_wrapper(name, *argv, stdin=stdin)
        return queue.run_wrapper(name, *argv, stdin=stdin)

    monkeypatch.setattr(MOD, "_run_wrapper", route)
    if queue is not None:
        monkeypatch.setattr(MOD, "_read_wm_slot", queue.read_slot)
    out = _capture_emit(monkeypatch)
    args = types.SimpleNamespace(apply=apply, cycle_id=cycle_id if apply else None,
                                 init_stats=False, enqueue=enqueue, journal=True)
    with pytest.raises(SystemExit):
        MOD.cmd_batch_micro(args)
    return out


def test_journal_writes_one_block_with_the_counts_and_the_surprises(monkeypatch, tmp_path):
    j = FakeJournal(tmp_path)
    out = run_journal(monkeypatch, FakeStores(slot=surprising_slot()), j)
    assert out["_rc"] == 1 and out["applied"]["stats"] == "written"   # flagged pass, as without --journal
    assert out["journal"] == f"ok ({JOURNAL_FILE})"
    assert len(j.calls) == 1
    argv, body = j.calls[0]
    assert argv == ("--block", "Micro-Hypothesis Batch — cyc-1", "--body-file", "-")
    assert body == (
        "Total: 3 | Confirmed: 2/3 (66.67%)\n"
        "Promoted to encoding: 2\n"
        "Categories: cat-a 2, cat-b 1\n"
        "Notable surprises:\n"
        "- wrong and sure (confidence 0.9) → corrected\n"
        "- right and doubtful (confidence 0.2) → confirmed\n"
        "Self-model note: 1 high-confidence micro-predictions were wrong\n"
        "Self-model note: 1 low-confidence micro-predictions were right")
    assert j.day().read_text(encoding="utf-8") == f"\n## Micro-Hypothesis Batch — cyc-1\n{body}\n"


def test_journal_block_with_nothing_settled_or_surprising(monkeypatch, tmp_path):
    j = FakeJournal(tmp_path)
    slot = [micro("pending one\nsplit", None, 0.5, "2026-12-10T10:00:01")]
    out = run_journal(monkeypatch, FakeStores(slot=slot), j)
    assert out["journal"].startswith("ok (")
    assert j.calls[0][1] == ("Total: 1 | Confirmed: 0/0 (none settled)\nPromoted to encoding: 0\n"
                             "Categories: cat-a 1\nNotable surprises: none")


@pytest.mark.parametrize("mode, starts", [
    ("fail", "failed (journal-append.sh rc=1: [journal-append] --block body is empty"),
    ("raise", "failed (journal-append.sh: TimeoutExpired)"),
    ("worker", "skipped ([journal-append] BODY=worker — SKIPPED"),
    ("lie", f"failed (journal-append.sh said ok but the block is not in {JOURNAL_FILE})"),
])
def test_a_failed_journal_write_is_reported_and_changes_nothing_else(monkeypatch, tmp_path, mode, starts):
    plain = run_batch(monkeypatch, FakeStores(slot=surprising_slot()))
    s = FakeStores(slot=surprising_slot())
    out = run_journal(monkeypatch, s, FakeJournal(tmp_path, mode=mode))
    assert out["journal"].startswith(starts), out["journal"]
    assert out["_rc"] == plain["_rc"] and out["applied"] == plain["applied"]
    assert {k: v for k, v in out.items() if k != "journal"} == plain
    assert claims(s.slot) == []


def test_a_journal_that_raises_unexpectedly_is_reported_not_fatal(monkeypatch, tmp_path):
    monkeypatch.setattr(MOD, "_journal_body", lambda payload: 1 / 0)
    out = run_journal(monkeypatch, FakeStores(), FakeJournal(tmp_path))
    assert out["_rc"] == 0 and out["applied"]["stats"] == "written"
    assert out["journal"].startswith("failed (ZeroDivisionError")


def test_a_refused_apply_writes_no_block(monkeypatch, tmp_path):
    j = FakeJournal(tmp_path)
    s = FakeStores()
    s.fail_stats_write = True
    out = run_journal(monkeypatch, s, j)
    assert out["_rc"] == 3 and out["error"] == "stats_write_failed"
    assert out["journal"] == "skipped (the apply did not finish; no block for counts not applied)"
    assert j.calls == [] and not j.day().exists()


@pytest.mark.parametrize("counted_before, stats", [(False, "written"), (True, "unchanged")])
def test_an_rc_3_whose_counts_landed_says_when_the_block_is_yours(monkeypatch, tmp_path, counted_before, stats):
    # The prune lands but its read-back does not agree once: the re-run finds nothing left to count.
    pending = micro("still pending", None, 0.5, "2026-12-10T10:00:04")
    j, s = FakeJournal(tmp_path), FakeStores(slot=surprising_slot() + [pending])
    if counted_before:      # an earlier pass counted them and its prune was refused
        s.fail_slot_write = True
        assert run_journal(monkeypatch, s, j)["applied"]["stats"] == "written"
        s.fail_slot_write, s.calls = False, []
    real, first = s.read_slot, copy.deepcopy(s.slot)
    monkeypatch.setattr(s, "read_slot", lambda: first if s.writes()[-1:] == ["slot-write"] else real())
    out = run_journal(monkeypatch, s, j)
    assert out["_rc"] == 3 and out["error"] == "slot_readback_mismatch" and out["applied"]["stats"] == stats
    assert claims(s.slot) == ["still pending"]
    assert "the counts landed" in out["journal"] and "by hand from this payload" in out["journal"]
    s.calls = []
    monkeypatch.setattr(s, "read_slot", real)
    out = run_journal(monkeypatch, s, j)
    assert out["_rc"] == 0 and out["journal"].startswith("skipped (") and j.calls == []


def test_a_refused_prune_leaves_the_block_to_the_re_run_which_writes_it_once(monkeypatch, tmp_path):
    j, s = FakeJournal(tmp_path), FakeStores(slot=surprising_slot())
    s.fail_slot_write = True
    out = run_journal(monkeypatch, s, j)
    assert out["_rc"] == 3 and out["applied"]["stats"] == "written" and j.calls == []
    s.fail_slot_write = False
    out = run_journal(monkeypatch, s, j)      # already counted, now pruned
    assert out["applied"]["already_counted"] and out["journal"].startswith("ok (") and len(j.calls) == 1


def test_no_micros_writes_no_block(monkeypatch, tmp_path):
    j = FakeJournal(tmp_path)
    out = run_journal(monkeypatch, FakeStores(slot=[]), j)
    assert out["_rc"] == 0 and out["total"] == 0
    assert out["journal"].startswith("skipped (no micro-hypotheses")
    assert j.calls == []


def test_journal_without_apply_is_refused_before_any_read(monkeypatch, tmp_path):
    j = FakeJournal(tmp_path)
    s = FakeStores()
    out = run_journal(monkeypatch, s, j, apply=False)
    assert out["_rc"] == 2 and out["error"] == "journal_flag_without_apply"
    assert s.calls == [] and j.calls == []


def test_without_journal_the_payload_is_unchanged(monkeypatch, tmp_path):
    # No journal attribute at all (every caller before this change) and journal=False
    # give the same payload, with no "journal" key and no journal-append call.
    calls = []
    monkeypatch.setattr(MOD, "_run_wrapper", lambda *a, **k: calls.append(a) or (0, "", ""))
    old = run_batch(monkeypatch, FakeStores(slot=surprising_slot()))
    install(monkeypatch, FakeStores(slot=surprising_slot()))
    out = _capture_emit(monkeypatch)
    with pytest.raises(SystemExit):
        MOD.cmd_batch_micro(types.SimpleNamespace(apply=True, cycle_id="cyc-1", init_stats=False, journal=False))
    assert out == old and "journal" not in old and calls == []


def test_a_repeat_pass_that_counted_nothing_writes_no_second_block(monkeypatch, tmp_path):
    # The first pass already counted and pruned, so the second sees only the pending
    # micros and has no batch of its own to record.
    j = FakeJournal(tmp_path)
    s = FakeStores()
    assert run_journal(monkeypatch, s, j)["journal"].startswith("ok (")
    out = run_journal(monkeypatch, s, j)
    assert out["journal"] == "skipped (a repeat pass of cycle cyc-1 that counted nothing new)"
    assert len(j.calls) == 1
    s.slot[0]["outcome"] = "confirmed"          # a micro settled after the first pass
    assert run_journal(monkeypatch, s, j)["journal"].startswith("ok (")
    assert len(j.calls) == 2


def test_a_failed_enqueue_writes_no_block_and_the_re_run_writes_it_once(monkeypatch, tmp_path):
    j, s, q = FakeJournal(tmp_path), FakeStores(slot=surprising_slot()), FakeQueue(fail_append_at=1)
    out = run_journal(monkeypatch, s, j, enqueue=True, queue=q)
    assert out["_rc"] == 3 and out["error"] == "enqueue_failed"
    assert out["journal"] == "skipped (nothing is applied yet)" and j.calls == []
    out = run_journal(monkeypatch, s, j, enqueue=True, queue=q)
    assert out["enqueue"]["enqueued"] == 2 and out["journal"].startswith("ok (") and len(j.calls) == 1


def test_main_registers_the_journal_flag(monkeypatch):
    seen = {}
    monkeypatch.setitem(MOD.DISPATCH, "batch-micro", lambda a: seen.update(vars(a)))
    monkeypatch.setattr(MOD, "log_script_decision", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", ["rb", "batch-micro", "--apply", "--cycle-id", "c-1", "--journal"])
    MOD.main()
    assert seen["journal"] is True
    monkeypatch.setattr(sys, "argv", ["rb", "batch-micro"])
    MOD.main()
    assert seen["journal"] is False


def test_the_block_reads_back_through_the_real_journal_append(monkeypatch, tmp_path):
    # A sandbox copy of the real wrapper (its index scripts stubbed, as test_boot_report
    # does): proves the needle the script reads back is the form the wrapper stores.
    import os
    import shutil
    import subprocess
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _bash_helpers import BASH as REAL_BASH
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("journal-append.sh", "_paths.sh", "_platform.sh", "_value_framing.py", "_stdin_body.sh"):
        shutil.copy(SCRIPTS_DIR / name, scripts / name)
    for name in ("journal-read.sh", "journal-merge.sh", "journal-add.sh"):
        (scripts / name).write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8", newline="\n")
    agent = tmp_path / "agents" / "testagent"
    agent.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k not in ("MIND_SID", "MIND_AGENT_DIR", "JOURNAL_VIEW_FILE")}
    env.update(STORAGE_BACKEND="local", MIND_AGENT="testagent")

    def real(name, *argv, stdin=None):
        cp = subprocess.run([REAL_BASH, (scripts / name).as_posix(), *argv], input=stdin,
                            capture_output=True, text=True, env=env, timeout=60)
        return cp.returncode, cp.stdout, cp.stderr

    install(monkeypatch, FakeStores(slot=surprising_slot()))
    monkeypatch.setattr(MOD, "AGENT_DIR", str(agent))
    monkeypatch.setattr(MOD, "_run_wrapper", real)
    out = _capture_emit(monkeypatch)
    with pytest.raises(SystemExit):
        MOD.cmd_batch_micro(types.SimpleNamespace(apply=True, cycle_id="cyc-9", init_stats=False, journal=True))
    assert out["journal"].startswith("ok (testagent/journal/"), out["journal"]
    page = "".join(f.read_text(encoding="utf-8") for f in agent.glob("journal/*/*/*.md"))
    assert page.startswith("\n## Micro-Hypothesis Batch — cyc-9\nTotal: 3 | Confirmed: 2/3 (66.67%)\n")


def test_the_mode_file_journals_through_the_script():
    text = (SCRIPTS_DIR.parent / "config" / "reflect-modes" / "outcome-batch-micro.md").read_text(encoding="utf-8")
    assert "batch-micro --apply --cycle-id <cycle-id> --enqueue --journal" in text
    assert "Append to agents/<agent>/journal" not in text            # the retired hand template
    step6 = text[text.index("## Step 6: Actionable Work Check"):text.index("## Step 7:")]
    # checklist X2 item 7 names both counted rules; the script computes them now
    assert "3+ promotions in one category" in step6 and "2+ overconfident misses in one category" in step6
    assert "directly implies a fix, investigation, or research need" in step6
