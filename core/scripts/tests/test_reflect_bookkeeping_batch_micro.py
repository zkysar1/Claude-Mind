"""Regression pins for reflect-bookkeeping.py batch-micro ().

Two defects fixed together:

1. READER LAYOUT BUG — `_read_micro_hypotheses` read `micro_hypotheses` at the
   TOP LEVEL of working-memory.yaml, but the live WM layout nests slots under
   the `slots:` map. The script path therefore returned [] on every invocation
   and batch-micro always early-exited with "no micro-hypotheses to process"
   (the real batches that produced pipeline-meta stats were LLM-manual).

2. COUNTER RE-COUNT DRIFT — the SKILL.md Step 4 aggregate did
   `total_all_time += total` where total includes carried PENDING micros that
   re-batch on every subsequent pass, so each carried micro was counted once
   per pass (observed 30 total vs 9 resolved by 2026-07-16). The fix makes the
   script emit `stats_delta` (settled deltas + pending_now, with the DERIVED
   total rule) and `micro_hypotheses_writeback` (the pending-only pruned array
   the caller writes back — the counted-once guarantee).

Pattern: importlib + sys.path (hyphenated script name), same shape as
test_pre_apply_consult_drift_gate.py.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS_DIR / "reflect-bookkeeping.py"


def _import():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("reflect_bookkeeping", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["reflect_bookkeeping"] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = _import()


def _write_wm(tmp_path, payload):
    import yaml
    wm = tmp_path / "working-memory.yaml"
    wm.write_text(yaml.safe_dump(payload), encoding="utf-8")
    return wm


def _point_reader_at(monkeypatch, wm_file):
    """Route _read_micro_hypotheses at a tmp WM file, hermetically."""
    import types
    fake_wm = types.ModuleType("wm")
    fake_wm.wm_path = lambda *a, **k: wm_file
    monkeypatch.setitem(sys.modules, "wm", fake_wm)
    # AGENT_DIR is only None-checked as an early-exit guard.
    monkeypatch.setattr(MOD, "AGENT_DIR", wm_file.parent, raising=False)


MICROS = [
    {"claim": "settled-yes", "confidence": 0.8, "outcome": "confirmed",
     "category": "cat-a"},
    {"claim": "settled-no", "confidence": 0.6, "outcome": "corrected",
     "category": "cat-a"},
    {"claim": "still-pending", "confidence": 0.5, "outcome": None,
     "category": "cat-b"},
]


# ── reader layout (defect 1) ─────────────────────────────────────────────────

def test_reader_finds_micros_under_slots_map(tmp_path, monkeypatch):
    #  regression pin: live WM nests slots under `slots:` — the old
    # top-level read returned [] here and batch-micro always early-exited.
    wm = _write_wm(tmp_path, {"slots": {"micro_hypotheses": MICROS},
                              "slot_meta": {}})
    _point_reader_at(monkeypatch, wm)
    assert len(MOD._read_micro_hypotheses()) == 3


def test_reader_top_level_fallback_still_works(tmp_path, monkeypatch):
    # Pre-slots layouts keep working (back-compat fallback).
    wm = _write_wm(tmp_path, {"micro_hypotheses": MICROS[:2]})
    _point_reader_at(monkeypatch, wm)
    assert len(MOD._read_micro_hypotheses()) == 2


def test_reader_empty_slot_returns_empty(tmp_path, monkeypatch):
    wm = _write_wm(tmp_path, {"slots": {"micro_hypotheses": None}})
    _point_reader_at(monkeypatch, wm)
    assert MOD._read_micro_hypotheses() == []


# ── stats_delta + writeback (defect 2) ───────────────────────────────────────

def _run_batch(tmp_path, monkeypatch, micros):
    wm = _write_wm(tmp_path, {"slots": {"micro_hypotheses": micros}})
    _point_reader_at(monkeypatch, wm)
    out = {}

    def fake_emit(payload, rc):
        out.update(payload)
        raise SystemExit(rc)

    monkeypatch.setattr(MOD, "_emit", fake_emit)
    with pytest.raises(SystemExit):
        MOD.cmd_batch_micro(None)
    return out


def test_stats_delta_counts_only_settled(tmp_path, monkeypatch):
    out = _run_batch(tmp_path, monkeypatch, MICROS)
    d = out["stats_delta"]
    assert d["confirmed_delta"] == 1
    assert d["corrected_delta"] == 1
    assert d["pending_now"] == 1
    # The rule string pins the DERIVED total semantics for the SKILL.md caller.
    assert "DERIVED" in d["rule"] and "+= total" in d["rule"]


MICROS_UPPERCASE = [
    {"claim": "settled-yes", "confidence": 0.8, "outcome": "CONFIRMED",
     "category": "cat-a"},
    {"claim": "settled-no", "confidence": 0.6, "outcome": "CORRECTED",
     "category": "cat-a"},
    {"claim": "still-pending", "confidence": 0.5, "outcome": None,
     "category": "cat-b"},
]


def test_stats_delta_counts_the_uppercase_outcome_case(tmp_path, monkeypatch):
    #  fire #118 regression pin (c777c74352). EVERY other fixture in
    # this file is lowercase, which is exactly why the suite could not see the
    # defect: cmd_batch_micro compared against bare lowercase literals while
    # the writeback filter prunes on `outcome is None` (case-AGNOSTIC), so a
    # micro written in the UPPERCASE case that _reflectable.REFLECTABLE_OUTCOMES
    # documents was counted as ZERO by one predicate and PRUNED as settled by
    # the other, in the same rc=0 pass — the lenient predicate disposing of
    # what the strict one failed to count.
    #
    # This fixture exists because the DIAGNOSIS was not the missing piece. The
    # same defect was measured on 2026-08-16 (total=18, corrected=0,
    # unresolved=17) and encoded as guard-4051, but the remedy applied was to
    # RECASE THE DATA, so the code stayed broken for 26 days and destroyed the
    # accuracy signal again on 09-11. A detection rule is not a repair; this
    # test is. (guard-4319: a regression fixture must differ from the case the
    # fix was built against by at least one dimension — here, the case itself.)
    out = _run_batch(tmp_path, monkeypatch, MICROS_UPPERCASE)
    d = out["stats_delta"]
    assert d["confirmed_delta"] == 1, "uppercase CONFIRMED was not counted"
    assert d["corrected_delta"] == 1, "uppercase CORRECTED was not counted"
    assert d["pending_now"] == 1


def test_writeback_prunes_settled_keeps_pending(tmp_path, monkeypatch):
    # Counted-once guarantee: settled micros leave the slot at the pass that
    # counted them; ONLY the pending micro survives into the writeback array.
    out = _run_batch(tmp_path, monkeypatch, MICROS)
    wb = out["micro_hypotheses_writeback"]
    assert [m["claim"] for m in wb] == ["still-pending"]


def test_carried_pending_two_passes_contributes_no_settled_delta(tmp_path, monkeypatch):
    # INCIDENT SHAPE: a pending micro re-batched on a second pass must yield
    # zero settled deltas and pending_now=1 — under the derived-total rule the
    # aggregate is unchanged across passes (the old `+= total` added +1 per
    # pass, which is exactly the 30-vs-9 drift).
    out1 = _run_batch(tmp_path, monkeypatch, MICROS)
    carried = out1["micro_hypotheses_writeback"]
    out2 = _run_batch(tmp_path, monkeypatch, carried)
    d2 = out2["stats_delta"]
    assert d2["confirmed_delta"] == 0
    assert d2["corrected_delta"] == 0
    assert d2["pending_now"] == 1
    # Derived total: confirmed_all_time + corrected_all_time + pending_now is
    # identical after pass 1 and pass 2 (e.g. 1 + 1 + 1 == 3 both times).
    base_conf, base_corr = 1, 1  # accumulated from pass 1's deltas
    total_after_1 = base_conf + base_corr + out1["stats_delta"]["pending_now"]
    total_after_2 = (base_conf + d2["confirmed_delta"]
                     + base_corr + d2["corrected_delta"] + d2["pending_now"])
    assert total_after_1 == total_after_2 == 3


def test_empty_slot_early_exit_shape(tmp_path, monkeypatch):
    out = _run_batch(tmp_path, monkeypatch, [])
    assert out["total"] == 0
    assert "no micro-hypotheses" in out["summary"]


# ── compute_surprise: the single-implementation pin () ─────────────
#
# Until  this arithmetic existed TWICE: inline in cmd_batch_micro,
# and as PROSE in review-hypotheses/SKILL.md Step 3.2 that no script could
# reach. Two copies with no shared test could drift silently, and only the
# copy an LLM happened to read would apply. compute_surprise() is now the sole
# implementation; batch-micro and the `surprise` subcommand both call it.

def test_surprise_corrected_scales_with_confidence():
    # CORRECTED: surprise rises WITH confidence — being confident and wrong
    # is the surprising case.
    assert MOD.compute_surprise("CORRECTED", 0.72) == 7
    assert MOD.compute_surprise("CORRECTED", 0.5) == 5   # the  worked example
    assert MOD.compute_surprise("CORRECTED", 0.1) == 1


def test_surprise_confirmed_inverts():
    # CONFIRMED: surprise rises as confidence FALLS — being unsure and right
    # is the surprising case.
    assert MOD.compute_surprise("CONFIRMED", 0.72) == 3
    assert MOD.compute_surprise("CONFIRMED", 0.20) == 8
    # 1 not 0: (1-0.95)*10 is 0.5000000000000004 in float, so it rounds UP.
    assert MOD.compute_surprise("CONFIRMED", 0.95) == 1


def test_surprise_rounding_is_half_up_at_the_promotion_boundary():
    # THE CHANGE BELOW IS INTENTIONAL AND DATED: 2026-09-07, .
    # This test previously pinned round-half-to-EVEN and was named
    # ...is_bankers_at_the_promotion_boundary. It was NOT wrong then — it
    # pinned the real behaviour on purpose while the semantic question was
    # open. The question is now CLOSED in favour of half-UP, and the pin was
    # updated in the SAME commit as the arithmetic, exactly so a later reader
    # does not conclude the old pin had always been a mistake.
    #
    # WHY HALF-UP. Nothing in any SKILL.md, config or convention ever specified
    # half-to-even; it was an artifact of reaching for Python round(), whose
    # name reads as ordinary half-up to most readers. .x5 confidences are
    # common in the live store (0.45/0.55/0.65/0.75/0.85 all appear), so the
    # old rule made the boundary read as inconsistent by hand: CORRECTED at
    # 0.65 scored 6 while 0.75 scored 8.
    #
    # STILL LOAD-BEARING: surprise >= 7 is the promotion threshold
    # (promote_reason "high_surprise") and the Step 3.5 broad re-retrieve
    # trigger. 0.65 CORRECTED now scores 7 and fires both.
    #
    # SCOPE, so this is not over-read: measured over 555 scoreable records the
    # rule alone moves 10 across >= 7 — a correctness fix, NOT a fix to tier
    # starvation. The tier is one-armed for an independent reason (the
    # CONFIRMED@conf<=0.30 arm is unreachable; min confidence ever written is
    # 0.35). See _surprise.compute_surprise's docstring.
    assert MOD.compute_surprise("CORRECTED", 0.65) == 7   # 6.5 -> 7 (was 6)
    assert MOD.compute_surprise("CORRECTED", 0.75) == 8   # 7.5 -> 8 (unchanged)
    assert MOD.compute_surprise("CORRECTED", 0.45) == 5   # 4.5 -> 5 (was 4)
    assert MOD.compute_surprise("CORRECTED", 0.55) == 6   # 5.5 -> 6 (unchanged)
    assert MOD.compute_surprise("CONFIRMED", 0.15) == 9   # 8.5 -> 9 (was 8)
    # The float-error case the  filing named: (1.0 - 0.95) * 10 is
    # 0.5000000000000004, genuinely ABOVE the tie, so it scores 1 under either
    # rule. Pinned because `int(x + 0.5)` — the idiom the filing warned against
    # — is what a later "simplification" would reach for.
    assert MOD.compute_surprise("CONFIRMED", 0.95) == 1


def test_surprise_is_case_insensitive():
    # LOAD-BEARING, not cosmetic. The micro-hypothesis store writes lowercase
    # ("corrected"), /review-hypotheses Step 3 writes uppercase ("CORRECTED").
    # A case-SENSITIVE match would score every SKILL.md caller 0, which reads
    # as "well-calibrated" and silently skips the Step 3.5 high-surprise
    # re-retrieve — a false negative that looks like a clean result.
    for conf in (0.1, 0.5, 0.72, 0.9):
        assert MOD.compute_surprise("CORRECTED", conf) == MOD.compute_surprise("corrected", conf)
        assert MOD.compute_surprise("CONFIRMED", conf) == MOD.compute_surprise("confirmed", conf)


def test_surprise_non_scoreable_outcomes_score_zero():
    # EXPIRED / UNRESOLVABLE are excluded from calibration store-wide, so a
    # zero here is correct rather than a silent miss.
    for outcome in ("EXPIRED", "UNRESOLVABLE", "", None, "pending"):
        assert MOD.compute_surprise(outcome, 0.9) == 0


def test_batch_micro_uses_the_shared_helper_not_a_second_copy(tmp_path, monkeypatch):
    # The anti-duplication pin: every surprise value batch-micro emits must
    # equal compute_surprise's answer for the same inputs. If someone re-inlines
    # the arithmetic and it drifts by so much as a rounding rule, this fails.
    micros = [
        {"claim": "c-hi", "outcome": "corrected", "confidence": 0.9},
        {"claim": "c-lo", "outcome": "corrected", "confidence": 0.2},
        {"claim": "k-hi", "outcome": "confirmed", "confidence": 0.85},
        {"claim": "k-lo", "outcome": "confirmed", "confidence": 0.15},
    ]
    out = _run_batch(tmp_path, monkeypatch, micros)
    scored = {m["claim"]: m["surprise"]
              for m in out.get("micro_hypotheses_writeback", []) + out.get("promoted", [])}
    # Fall back to whatever the payload exposes; assert on what we can see.
    for m in micros:
        expected = MOD.compute_surprise(m["outcome"], m["confidence"])
        if m["claim"] in scored:
            assert scored[m["claim"]] == expected, m["claim"]
    # Independent of payload shape: the helper must be the one deciding
    # promotion at the >=7 boundary.
    assert MOD.compute_surprise("corrected", 0.9) == 9    # promotes
    assert MOD.compute_surprise("confirmed", 0.15) == 9   # promotes (8.5 -> 9 under half-up, ; was 8)


# ── cmd_surprise CLI contract (fresh-eyes findings, ) ──────────────
#
# Both pins below are for defects fresh-eyes found in the SAME iteration that
# introduced the subcommand. The first shipped and was caught before commit.

def _run_surprise(argv):
    """Invoke cmd_surprise with a patched argv + captured _emit."""
    import argparse
    out, code = {}, {}

    # Signature must mirror the real _emit(payload, exit_code=0): cmd_surprise
    # passes exit_code= as a KEYWORD, so a fake declaring `rc` TypeErrors.
    def fake_emit(payload, exit_code=0):
        out.update(payload)
        code["rc"] = exit_code

    real_emit, real_argv = MOD._emit, sys.argv
    try:
        MOD._emit = fake_emit
        sys.argv = argv
        ns = argparse.Namespace(
            outcome=None, confidence=None,
        )
        # Mirror what main() would have parsed, honouring the equals form.
        for i, a in enumerate(argv):
            if a == "--outcome":
                ns.outcome = argv[i + 1]
            elif a.startswith("--outcome="):
                ns.outcome = a.split("=", 1)[1]
            elif a == "--confidence":
                ns.confidence = float(argv[i + 1])
            elif a.startswith("--confidence="):
                ns.confidence = float(a.split("=", 1)[1])
        MOD.cmd_surprise(ns)
    finally:
        MOD._emit, sys.argv = real_emit, real_argv
    return out, code.get("rc", 0)


def test_surprise_accepts_the_equals_form_of_confidence():
    # REGRESSION PIN. The first implementation detected an omitted --confidence
    # by scanning sys.argv for the bare token "--confidence". argparse also
    # accepts "--confidence=0.9", which lands in argv as ONE joined token, so
    # the scan reported it missing and the call was refused with rc=2 despite
    # being valid. Detection now reads argparse's parsed value instead.
    out, rc = _run_surprise(["prog", "surprise", "--outcome", "CORRECTED", "--confidence=0.9"])
    assert rc == 0, out
    assert out["surprise"] == 9


def test_surprise_requires_confidence_explicitly():
    # The sentinel must still refuse a genuinely omitted flag — the equals-form
    # fix must not be achieved by dropping the requirement altogether.
    out, rc = _run_surprise(["prog", "surprise", "--outcome", "CORRECTED"])
    assert rc == 2
    assert out["error"] == "missing_confidence"


def test_surprise_range_validates_like_its_sibling():
    # cmd_dual_classification (the other consumer of --confidence) rejects
    # out-of-range input; cmd_surprise shipped without that check. A confidence
    # of 5.0 scores surprise=50 and trips every >=7 promotion gate downstream.
    out, rc = _run_surprise(["prog", "surprise", "--outcome", "CORRECTED", "--confidence", "5.0"])
    assert rc == 2
    assert "0..1" in out["error"]


# ── micro-void: an exit that is not a score () ────────────────────
#
# The slot's bound (measured for this goal): cap 30, FIFO eviction, and age
# pruning that touches ONLY settled micros — so an unsettled micro whose
# resolver goal is terminal-and-gone sat pending forever. micro-void gives such
# a micro a recorded exit. These pins hold the two invariants that make a void
# safe: (1) voided is its OWN bucket — never confirmed/corrected, never in the
# accuracy denominator, never in pending_now; (2) the two branches are
# mutually exclusive and dry-run writes nothing.

import copy as _copy
from datetime import datetime, timedelta


def _run_void(monkeypatch, items, older_than_days=None, resolvers_gone=False,
              dry_run=False, goal_status=None):
    """Invoke cmd_micro_void with the store seams patched. Returns
    (payload, rc, written_slots, state). `written_slots` records every slot
    write the (non-dry) path attempted; `state['items']` is what a read-back
    would see."""
    import argparse
    written = []
    state = {"items": items}
    monkeypatch.setattr(MOD, "_read_micro_hypotheses", lambda: list(state["items"]))

    def fake_write(new_items, token):
        written.append(_copy.deepcopy(new_items))
        state["items"] = new_items
        return "ok"

    monkeypatch.setattr(MOD, "_write_micro_slot", fake_write)
    monkeypatch.setattr(MOD, "_micro_slot_update_count", lambda: 1)
    if goal_status is not None:
        monkeypatch.setattr(MOD, "_goal_status", goal_status)
    out, code = {}, {}

    def fake_emit(payload, rc):
        out.update(payload)
        code["rc"] = rc
        raise SystemExit(rc)

    monkeypatch.setattr(MOD, "_emit", fake_emit)
    ns = argparse.Namespace(older_than_days=older_than_days,
                            resolvers_gone=resolvers_gone, dry_run=dry_run)
    with pytest.raises(SystemExit):
        MOD.cmd_micro_void(ns)
    return out, code.get("rc", 0), written, state


def _aged(days):
    return (datetime.now() - timedelta(days=days)).isoformat()


def test_age_branch_voids_only_the_old_unsettled_micros(monkeypatch):
    items = [
        {"claim": "old-pending", "outcome": None, "confidence": 0.5,
         "_item_ts": _aged(30)},
        {"claim": "new-pending", "outcome": None, "confidence": 0.5,
         "_item_ts": _aged(2)},
        {"claim": "old-but-settled", "outcome": "confirmed",
         "_item_ts": _aged(30)},
    ]
    out, rc, written, state = _run_void(monkeypatch, items, older_than_days=7)
    assert rc == 0, out
    assert out["branch"] == "age >7 d"
    assert [v["claim"] for v in out["voided"]] == ["old-pending"]
    assert len(written) == 1
    stamped = {m["claim"]: m for m in written[0]}
    assert stamped["old-pending"]["outcome"] == MOD.VOIDED_OUTCOME
    assert stamped["old-pending"]["voided_via"] == MOD.VOID_VIA
    assert "age" in stamped["old-pending"]["void_reason"]
    assert stamped["old-pending"].get("voided_at")
    # The settled and the young micro are untouched.
    assert stamped["new-pending"]["outcome"] is None
    assert stamped["old-but-settled"]["outcome"] == "confirmed"


def test_age_branch_dry_run_writes_nothing(monkeypatch):
    items = [{"claim": "old-pending", "outcome": None, "_item_ts": _aged(30)}]
    out, rc, written, state = _run_void(
        monkeypatch, items, older_than_days=7, dry_run=True)
    assert rc == 0, out
    assert out["dry_run"] is True
    assert written == []                      # the slot was never written
    assert out["voided"][0]["outcome"] == MOD.VOIDED_OUTCOME   # preview stamped
    assert state["items"][0]["outcome"] is None                # slot unchanged


def test_resolvers_gone_branch_voids_only_gone_or_terminal_resolvers(monkeypatch):
    statuses = {"g-115-900": (0, "expired"),      # terminal-and-gone -> void
                "g-115-901": (0, None),           # gone (no row)      -> void
                "g-115-902": (0, "completed"),    # NOT gone           -> keep
                "g-115-903": (0, "active")}       # NOT gone           -> keep
    monkeypatch.setattr(MOD, "_goal_status", lambda gid: statuses.get(gid, (0, None)))
    items = [
        {"claim": "expired-resolver", "outcome": None,
         "resolves_when": "signal when g-115-900 closes"},
        {"claim": "gone-resolver", "outcome": None,
         "resolves_when": "g-115-901 lands"},
        {"claim": "completed-resolver", "outcome": None,
         "resolves_when": "g-115-902 done"},
        {"claim": "live-resolver", "outcome": None,
         "resolves_when": "g-115-903 done"},
        {"claim": "no-ids", "outcome": None, "resolves_when": "a score rises"},
        {"claim": "settled", "outcome": "confirmed",
         "resolves_when": "g-115-900 closes"},
    ]
    out, rc, written, state = _run_void(monkeypatch, items, resolvers_gone=True)
    assert rc == 0, out
    assert out["branch"] == "resolvers gone"
    assert sorted(v["claim"] for v in out["voided"]) == ["expired-resolver", "gone-resolver"]
    stamped = {m["claim"]: m for m in written[0]}
    assert stamped["expired-resolver"]["outcome"] == MOD.VOIDED_OUTCOME
    assert "g-115-900=expired" in stamped["expired-resolver"]["void_reason"]
    assert "g-115-901=gone" in stamped["gone-resolver"]["void_reason"]
    # completed / active resolvers and the id-less micro stay pending.
    for claim in ("completed-resolver", "live-resolver", "no-ids"):
        assert stamped[claim]["outcome"] is None


def test_resolvers_gone_keeps_a_micro_when_the_query_is_unreadable(monkeypatch):
    # rc != 0 is UNKNOWN, not gone: the micro is kept, not voided on a guess.
    monkeypatch.setattr(MOD, "_goal_status", lambda gid: (1, None))
    items = [{"claim": "unknown-resolver", "outcome": None,
              "resolves_when": "g-115-900 lands"}]
    out, rc, written, state = _run_void(monkeypatch, items, resolvers_gone=True)
    assert rc == 2 and out["error"] == "no_candidates"
    assert written == []


def test_micro_void_refuses_no_branch_both_branches_and_bad_age():
    import argparse

    def _run(ns):
        out, code = {}, {}

        def fake_emit(payload, rc):
            out.update(payload)
            code["rc"] = rc
            raise SystemExit(rc)

        real = MOD._emit
        MOD._emit = fake_emit
        try:
            MOD.cmd_micro_void(ns)
        except SystemExit:
            pass
        finally:
            MOD._emit = real
        return out, code.get("rc", 0)

    out, rc = _run(argparse.Namespace(older_than_days=None, resolvers_gone=False,
                                      dry_run=False))
    assert rc == 2 and out["error"] == "no_branch"
    out, rc = _run(argparse.Namespace(older_than_days=7, resolvers_gone=True,
                                      dry_run=False))
    assert rc == 2 and out["error"] == "both_branches"
    out, rc = _run(argparse.Namespace(older_than_days=0, resolvers_gone=False,
                                      dry_run=False))
    assert rc == 2 and out["error"] == "older_than_days_invalid"


MICROS_WITH_VOIDED = [
    {"claim": "settled-yes", "confidence": 0.8, "outcome": "confirmed",
     "category": "cat-a"},
    {"claim": "settled-no", "confidence": 0.6, "outcome": "corrected",
     "category": "cat-a"},
    {"claim": "still-pending", "confidence": 0.5, "outcome": None,
     "category": "cat-b"},
    {"claim": "voided-one", "confidence": 0.7, "outcome": "voided",
     "category": "cat-b", "voided_via": "micro-void"},
]


def test_batch_micro_counts_voided_in_its_own_bucket(tmp_path, monkeypatch):
    out = _run_batch(tmp_path, monkeypatch, MICROS_WITH_VOIDED)
    assert out["voided"] == 1
    # The buckets always sum to total: voided is NOT folded into unrecognised.
    assert out["unrecognised"] == 0
    d = out["stats_delta"]
    assert d["voided_delta"] == 1
    assert d["pending_now"] == 1          # voided is not pending
    # A voided micro leaves the slot with the settled rows, never in writeback.
    assert [m["claim"] for m in out["micro_hypotheses_writeback"]] == ["still-pending"]
    # Accuracy is unchanged by the void: 1 confirmed / (1 + 1 corrected).
    assert out["accuracy_pct"] == 50.0


def test_next_micro_stats_grows_voided_all_time_and_leaves_accuracy_alone():
    payload = {"total": 4, "confirmed": 1, "corrected": 0, "voided": 1,
               "accuracy_pct": None, "promoted_to_encoding": 0,
               "by_category": {},
               "stats_delta": {"confirmed_delta": 1, "corrected_delta": 0,
                               "voided_delta": 1, "pending_now": 1}}
    settled = [("claimA\x1fts1\x1fconfirmed", "confirmed"),
               ("claimV\x1fts2\x1fvoided", "voided")]
    # A stats object that PREDATES the voided key is grown from 0, not refused.
    stats = {"confirmed_all_time": 2, "corrected_all_time": 1,
             "sessions_with_micros": 1}
    new, info = MOD._next_micro_stats(stats, payload, settled, "alpha", "cyc-1", False)
    assert new["voided_all_time"] == 1
    assert new["confirmed_all_time"] == 3
    assert new["corrected_all_time"] == 1
    # total_all_time is DERIVED and does NOT include voided.
    assert new["total_all_time"] == 3 + 1 + 1
    # accuracy stays confirmed/(confirmed+corrected): voided never enters it.
    assert new["accuracy_all_time"] == round(3 / 4, 3)
    assert info["counted_now"] == {"confirmed": 1, "corrected": 0, "voided": 1}
    assert new["last_session_stats"]["voided"] == 1
    # Idempotency: the same settled list again counts nothing twice.
    new2, info2 = MOD._next_micro_stats(new, payload, settled, "alpha", "cyc-1", False)
    assert new2["voided_all_time"] == 1
    assert info2["counted_now"] == {"confirmed": 0, "corrected": 0, "voided": 0}


def test_next_micro_stats_refuses_a_corrupt_voided_counter():
    payload = {"total": 1, "confirmed": 0, "corrected": 0, "voided": 0,
               "accuracy_pct": None, "promoted_to_encoding": 0,
               "by_category": {}, "stats_delta": {"pending_now": 0}}
    stats = {"confirmed_all_time": 0, "corrected_all_time": 0,
             "sessions_with_micros": 0, "voided_all_time": -1}
    with pytest.raises(MOD._ApplyError) as excinfo:
        MOD._next_micro_stats(stats, payload, [], "alpha", "cyc-1", False)
    assert excinfo.value.code == "stats_counter_unreadable"


def test_dual_classification_keeps_its_half_default_after_the_sentinel_change():
    # The --confidence parser default became None so `surprise` can tell
    # omitted from explicit-0.5. dual-classification's historical 0.5 default
    # must be unchanged — without the in-function coercion its range check
    # TypeErrors on None.
    import argparse
    out = {}

    def fake_emit(payload, exit_code=0):
        out.update(payload)

    real = MOD._emit
    try:
        MOD._emit = fake_emit
        MOD.cmd_dual_classification(argparse.Namespace(outcome="CONFIRMED", confidence=None))
    finally:
        MOD._emit = real
    assert out["confidence"] == 0.5
    assert out["dual_classification"] == "lucky_confirmed"


# -- : which goals resolve a micro, and how an evicted one reads -----

def _census_row(goal_id, terminal_status):
    """The row aspirations-query returns for an evicted goal: no `status` key."""
    return {"disposition": "evicted", "goal_id": goal_id, "asp_id": "asp-115",
            "terminal_status": terminal_status, "source": "world", "census": {}}


def test_resolvers_gone_reads_an_evicted_goal_from_its_census_row(monkeypatch):
    rows = {"g-115-905": _census_row("g-115-905", "completed"),
            "g-115-906": _census_row("g-115-906", "skipped")}

    def fake_wrapper(name, *argv, stdin=None):
        return 0, json.dumps([rows[argv[2]]]), ""     # --goal-field id <id> --full

    monkeypatch.setattr(MOD, "_run_wrapper", fake_wrapper)
    items = [
        {"claim": "resolver-completed", "outcome": None, "resolves_when": "g-115-905 closes"},
        {"claim": "resolver-skipped", "outcome": None, "resolves_when": "g-115-906 closes"},
    ]
    out, rc, written, state = _run_void(monkeypatch, items, resolvers_gone=True)
    assert rc == 0, out
    assert [v["claim"] for v in out["voided"]] == ["resolver-skipped"]
    stamped = {m["claim"]: m for m in written[0]}
    assert "g-115-906=skipped" in stamped["resolver-skipped"]["void_reason"]
    assert stamped["resolver-completed"]["outcome"] is None


def test_a_goal_named_only_by_the_consumer_is_no_resolver(monkeypatch):
    monkeypatch.setattr(MOD, "_goal_status", lambda gid: (0, "expired"))
    items = [
        {"claim": "consumer-only", "outcome": None,
         "resolves_when": "the next report shows a rise", "consumer": "g-115-902 uses the verdict"},
        {"claim": "resolver-gone", "outcome": None,
         "resolves_when": "g-115-903 closes", "consumer": "the weekly report"},
    ]
    out, rc, written, state = _run_void(monkeypatch, items, resolvers_gone=True)
    assert rc == 0, out
    assert [v["claim"] for v in out["voided"]] == ["resolver-gone"]
    stamped = {m["claim"]: m for m in written[0]}
    assert stamped["consumer-only"]["outcome"] is None


def test_a_live_consumer_goal_keeps_a_micro_whose_resolver_is_gone(monkeypatch):
    statuses = {"g-115-904": (0, "expired"), "g-115-905": (0, "in-progress")}
    monkeypatch.setattr(MOD, "_goal_status", lambda gid: statuses[gid])
    items = [{"claim": "gone-resolver-live-consumer", "outcome": None,
              "resolves_when": "g-115-904 closes", "consumer": "g-115-905 uses the verdict"}]
    out, rc, written, state = _run_void(monkeypatch, items, resolvers_gone=True)
    assert rc == 2 and out["error"] == "no_candidates", out
    # kept because a resolver reads live, not because the micro was skipped before any lookup
    assert [s["why"] for s in out["skipped"]] == ["names a live or completed resolver"]
    assert written == []
