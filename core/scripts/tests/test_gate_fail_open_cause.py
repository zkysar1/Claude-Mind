"""Every fail_open firing names its cause ().

THE DEFECT. gate-retirement-eval recommends `investigate` on any recent fail_open
and tells the reader to "inspect the gate_error field on those firings and fix".
Measured 2026-11-24 over 30 days with gate-stats (g-115-9677): 3,695 of 4,432 fail_open rows had
gate_error null, from two different causes:

  * domain-suite-gate (231), closure-evidence-gate (110), close-review-gate (3):
    each prints {"decision": "error", "reason": ...} for its caller and handed the
    bare word "error" to the logger, whose enum has no such value. The logger
    coerced it to fail_open and the reason never reached the row.
  * scorer-sovereignty-claim-gate (3,278): a designed branch (a stale or absent
    scorer verdict lets the claim proceed), named on every row by
    extra.decision_path, with no exception behind it. The evaluator never read that
    field, so its reason text asserted an exception that did not exist (guard-7077).

Every refusal below is paired with a control on the same fixture (guard-1082).

Run:
    STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_gate_fail_open_cause.py -q
"""
from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))


def _load(name: str):
    """Load a hyphen-named script as an importable module object."""
    path = SCRIPT_DIR / name
    spec = importlib.util.spec_from_file_location("g9677_" + name.replace("-", "_")[:-3], path)
    assert spec and spec.loader, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── the three gates whose own word for "could not complete" is "error" ──────────

# (script, a call that emits `decision` the way the gate's own code does)
EMITTERS = [
    ("close-review-gate.py", lambda m, d, **kw: m._emit(d, "g-1", "tier", None, **kw)),
    ("closure-evidence-gate.py", lambda m, d, **kw: m._emit(d, "g-1", None, **kw)),
    ("domain-suite-gate.py", lambda m, d, **kw: m._emit(d, "g-1", None, **kw)),
]
IDS = [e[0] for e in EMITTERS]


def _capture_log(monkeypatch, mod):
    seen = []
    monkeypatch.setattr(mod, "_gate_log",
                        lambda gate_id, decision, **kw: seen.append((decision, kw)))
    return seen


@pytest.mark.parametrize("script,emit", EMITTERS, ids=IDS)
def test_error_decision_is_logged_as_fail_open_with_its_reason(script, emit, monkeypatch, capsys):
    mod = _load(script)
    seen = _capture_log(monkeypatch, mod)
    emit(mod, "error", reason="goal record unavailable, fail-open")
    (decision, kw), = seen
    assert decision == "fail_open"  # a valid enum value, not the bare word the logger coerced
    assert kw["gate_error"] == "goal record unavailable, fail-open"
    # The gate's own caller still reads its own word for it.
    printed = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert printed["decision"] == "error"
    assert printed["reason"] == "goal record unavailable, fail-open"


@pytest.mark.parametrize("script,emit", EMITTERS, ids=IDS)
def test_other_decisions_are_logged_unchanged_with_no_gate_error(script, emit, monkeypatch, capsys):
    mod = _load(script)
    seen = _capture_log(monkeypatch, mod)
    emit(mod, "block", reason="a refusal, not a fault")
    (decision, kw), = seen
    assert decision == "block"
    assert kw.get("gate_error") is None


# ── the retirement evaluator reads what the row carries ─────────────────────────

GATE = {"id": "fixture-gate", "instrumented": True, "keyword_bias": "balanced",
        "retirement_eligible": False, "dominant_risk": None, "asymmetry_magnitude": None}


def _causes(fault=(), named=(), unattributed=0):
    return {"fault": Counter(fault), "named": Counter(named), "unattributed": unattributed}


def _score(n, **kw):
    ev = _load("gate-retirement-eval.py")
    counts = Counter({"pass": 40, "fail_open": n})
    return ev._score_gate(GATE, counts, 10, recent_fail_open=n,
                          latest_fail_open_ts="2026-11-24T00:00:00", **kw)


def test_designed_paths_alone_do_not_raise_an_investigation():
    out = _score(12, recent_fail_open_causes=_causes(
        named=["stale_verdict"] * 11 + ["no_verdict"]))
    assert out["recommendation"] == "keep"
    split = out["evidence"]["fail_open_recent_causes"]
    assert split["named"] == 12 and split["fault"] == 0 and split["unattributed"] == 0
    assert split["named_top"] == {"stale_verdict": 11, "no_verdict": 1}


def test_a_fault_beside_designed_paths_still_investigates_and_names_both():
    out = _score(12, recent_fail_open_causes=_causes(
        named=["stale_verdict"] * 11, fault=["OSError: disk full"]))
    assert out["recommendation"] == "investigate"
    assert "1 carry gate_error (OSError: disk full x1)" in out["reason"]
    assert "11 name a path and record no exception (stale_verdict x11)" in out["reason"]


def test_rows_with_no_cause_investigate_and_say_the_emitter_dropped_it():
    out = _score(5, recent_fail_open_causes=_causes(unattributed=5))
    assert out["recommendation"] == "investigate"
    assert "5 carry neither gate_error nor a named path" in out["reason"]
    assert "raised an exception" not in out["reason"]  # no exception is on record


def test_without_a_cause_split_the_original_wording_is_unchanged():
    out = _score(5, recent_fail_open_causes=None)
    assert out["recommendation"] == "investigate"
    assert "raised an exception recently" in out["reason"]


def _row(ts, decision="fail_open", **kw):
    rec = {"schema_version": 1, "ts": ts, "gate_id": GATE["id"], "decision": decision,
           "agent": "alpha"}
    rec.update(kw)
    return json.dumps(rec)


def _evaluate(tmp_path, monkeypatch, capsys, rows):
    ev = _load("gate-retirement-eval.py")
    (tmp_path / "gate-firings.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
    monkeypatch.setattr(ev, "FIRINGS_JSONL", tmp_path / "gate-firings.jsonl")
    monkeypatch.setattr(ev, "_load_gates", lambda: [GATE])
    assert ev.main(["--days", "30", "--output", "json"]) == 0
    (row,) = json.loads(capsys.readouterr().out)["recommendations"]
    return row


def _recent_ts():
    return (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")


def test_aggregation_classifies_each_recent_fail_open_by_what_the_row_carries(
        tmp_path, monkeypatch, capsys):
    ts = _recent_ts()
    rows = [_row(ts, "pass") for _ in range(30)]
    rows.append(_row(ts, gate_error="OSError: disk full"))                     # a fault
    rows += [_row(ts, extra={"decision_path": "stale_verdict"}) for _ in range(3)]  # named
    rows.append(_row(ts, extra={"reason": "bad arguments (exit 2)"}))          # named
    rows.append(_row(ts, extra={"_invalid_decision_received": "error"}))       # no cause
    row = _evaluate(tmp_path, monkeypatch, capsys, rows)
    split = row["evidence"]["fail_open_recent_causes"]
    assert (split["fault"], split["named"], split["unattributed"]) == (1, 4, 1)
    assert row["recommendation"] == "investigate"


def test_aggregation_does_not_investigate_when_every_recent_row_names_its_path(
        tmp_path, monkeypatch, capsys):
    ts = _recent_ts()
    rows = [_row(ts, "pass") for _ in range(30)]
    rows += [_row(ts, extra={"decision_path": "stale_verdict"}) for _ in range(5)]
    row = _evaluate(tmp_path, monkeypatch, capsys, rows)
    assert row["recommendation"] != "investigate"
    split = row["evidence"]["fail_open_recent_causes"]
    assert (split["fault"], split["named"], split["unattributed"]) == (0, 5, 0)


# ── gate-stats shows the same cause fields ──────────────────────────────────────

def _stats_for(firings):
    st = _load("gate-stats.py")
    return st, st._build_stats(firings, [])


_BASE = {"ts": "2026-11-24T00:00:00", "decision": "fail_open", "caller": "c"}
_FIRINGS = [
    {**_BASE, "gate_id": "a", "gate_error": "OSError: disk full"},
    {**_BASE, "gate_id": "b", "extra": {"decision_path": "stale_verdict"}},
    {**_BASE, "gate_id": "c", "extra": {"reason": "bad arguments (exit 2)"}},
    {**_BASE, "gate_id": "d"},
]


def test_gate_stats_fail_open_records_carry_each_cause_field():
    _st, stats = _stats_for(_FIRINGS)
    recs = {r["gate_id"]: r for r in stats["fail_open_records"]}
    assert recs["a"]["gate_error"] == "OSError: disk full"
    assert recs["b"]["decision_path"] == "stale_verdict" and recs["b"]["gate_error"] is None
    assert recs["c"]["reason"] == "bad arguments (exit 2)"
    # control: a row that carries nothing reads as nothing, the fields are not invented
    assert (recs["d"]["gate_error"], recs["d"]["decision_path"], recs["d"]["reason"]) == \
        (None, None, None)


def test_gate_stats_human_view_shows_the_cause_wherever_the_gate_put_it():
    st, stats = _stats_for(_FIRINGS)
    text = st._human_dashboard(stats, 10)
    assert "cause:  OSError: disk full" in text
    assert "cause:  stale_verdict" in text
    assert "cause:  bad arguments (exit 2)" in text
    assert "cause:  (none recorded: the emitter dropped it)" in text
    assert "gate had a bug" not in text  # a named, designed path is not a bug
