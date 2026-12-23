"""Every _gate_log decision is a member of the valid set ().

THE DEFECT. _gate_log coerces any decision outside its enum
(noop, pass, block, override, fail_open, declined_bad_input) to fail_open,
keeping the original only in extra._invalid_decision_received. Two warn-only
advisories passed non-canonical strings — proving_lane_serves.py emitted
"advisory_proving_lane_without_serves_outcome" and outcome_proof.py emitted
"advisory_empty_ledger" — so a gate that fired its warning read as a gate
FAULT in gate-stats (measured 2026-12-13..18: 100 rows, 7.2% of 1383
fail_open rows). The same class was met by gates/origin_signal.py's
auto_derive branch, which now emits decision "pass" with
extra.decision_path="auto_derive" (rb-921; g-115-8801 records the class on
domain-suite-gate).

THE FIX. Both call sites emit "pass" and name the advisory on
extra.decision_path. This test is the census guard: it AST-scans every
core/scripts/**/*.py file for _gate_log(...) call sites whose second
positional argument statically determines a string — a bare literal, or a
ternary whose branches are literals (recursively) — and asserts every
reachable string is a member of _VALID_DECISIONS. A pure variable-held
decision (like origin_signal.py's computed `decision`) is runtime-held and
skipped — the coercion guard in _gate_log stays as the runtime backstop for
those.

Run:
    STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_gate_log_valid_decision.py -q
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from _gate_log import _VALID_DECISIONS  # the enum the logger coerces against

GATE_LOG_ALIASES = {"_gate_log", "gate_log"}  # import aliases seen in call sites


def _static_decision_strings(node):
    """Every string constant statically reachable in a decision argument:
    bare constants plus both branches of a ternary, recursively. A Name or a
    call is runtime-held — the coercion guard in _gate_log covers those, not
    the census. Checking every reachable branch is what makes this cover "any
    call site whose decision is determinable from source" (g-306-798 re-read).
    """
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    if isinstance(node, ast.IfExp):
        return (_static_decision_strings(node.body)
                + _static_decision_strings(node.orelse))
    return []


def _iter_gate_log_calls(path: Path):
    """Yield (node, [decision strings]) for every _gate_log(...) call whose
    second positional argument statically determines at least one string.
    Skips keyword-form calls and pure variable-held decisions (the runtime
    coercion guard's job)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = None
        if isinstance(func, ast.Name):
            name = func.id
        elif isinstance(func, ast.Attribute):
            name = func.attr
        if name not in GATE_LOG_ALIASES:
            continue
        if len(node.args) < 2:
            continue  # decision may be keyword-form; the runtime guard covers it
        strings = _static_decision_strings(node.args[1])
        if strings:
            yield node, strings


def _iter_script_files():
    for p in sorted(SCRIPT_DIR.rglob("*.py")):
        # tests/__pycache__ and venv-style dirs never live under core/scripts
        if "__pycache__" in p.parts:
            continue
        # Another suite's scratch repo (tests/_tmp_*, gitignored) can vanish mid-walk.
        if any(part.startswith("_tmp_") for part in p.relative_to(SCRIPT_DIR).parts):
            continue
        yield p


def test_every_literal_decision_is_a_valid_decision():
    offenders = []
    checked = 0
    self_path = Path(__file__).resolve()
    for path in _iter_script_files():
        # This file's own fixtures pass deliberately-bad strings (the runtime
        # coercion test); the census must not flag its own test code.
        if path.resolve() == self_path:
            continue
        try:
            for node, strings in _iter_gate_log_calls(path):
                checked += 1
                for s in strings:
                    if s not in _VALID_DECISIONS:
                        offenders.append(
                            f"{path.relative_to(SCRIPT_DIR)}:{node.lineno}: "
                            f"decision {s!r} not in _VALID_DECISIONS")
        except SyntaxError:
            continue  # a file this scan cannot parse is not a gate call site
    assert not offenders, (
        "non-canonical _gate_log decisions coerce to fail_open and hide "
        "advisories as faults (g-306-798):\n" + "\n".join(offenders))
    # A census that scanned nothing is a vacuous pass — fail loudly instead.
    assert checked >= 2, f"only {checked} statically-determined call sites scanned; scan shape is broken"


def test_the_two_repaired_advisories_now_emit_pass_with_a_decision_path(tmp_path):
    """Targeted regression: the proving-lane advisory (the goal's named outcome
    1) and the empty-ledger advisory both emit "pass" and name the advisory on
    extra.decision_path, so a fired warning is countable and never a fault."""
    import gates.proving_lane_serves as pls
    import gates.outcome_proof as op
    import _outcome_ledger as ol

    class _Capture:
        def __init__(self):
            self.rows = []

        def __call__(self, gate_id, decision, **kw):
            self.rows.append((gate_id, decision, kw))

    # ── proving_lane_serves: drive the warning branch with a real ledger ──
    world = tmp_path / "world"
    ledger_path = ol.ledger_path(world)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger = {
        "outcomes": [{"id": "oc-1", "open": True, "queue": "world",
                      "proven_by": ["asp-9"]}],
    }
    ledger_path.write_text(__import__("json").dumps(ledger), encoding="utf-8")

    cap = _Capture()
    orig = pls._gate_log
    pls._gate_log = cap
    try:
        goal = {"id": "g-test-1", "title": "test"}
        res = pls.evaluate(goal, asp_id="asp-9", world_dir=world, source="world")
        assert res["warned"] is True
    finally:
        pls._gate_log = orig

    assert cap.rows, "the advisory fired but logged nothing"
    gate_id, decision, kw = cap.rows[-1]
    assert gate_id == "proving-lane-serves-advisory"
    assert decision == "pass", f"warn-only advisory logged {decision!r}, not pass"
    assert kw.get("extra", {}).get("decision_path") == \
        "advisory_proving_lane_without_serves_outcome"

    # ── outcome_proof: the empty-ledger advisory emits the same shape ──
    empty_world = tmp_path / "empty"
    empty_ledger_path = ol.ledger_path(empty_world)
    empty_ledger_path.parent.mkdir(parents=True, exist_ok=True)
    empty_ledger_path.write_text('{"outcomes": []}', encoding="utf-8")
    cap2 = _Capture()
    orig2 = op._gate_log
    op._gate_log = cap2
    try:
        adv = op.empty_ledger_advisory(empty_world, asp_id="asp-9")
    finally:
        op._gate_log = orig2
    assert adv is not None, "empty-ledger advisory returned nothing"
    gate_id2, decision2, kw2 = cap2.rows[-1]
    assert decision2 == "pass", f"empty-ledger advisory logged {decision2!r}, not pass"
    assert kw2.get("extra", {}).get("decision_path") == "advisory_empty_ledger"


def test_runtime_coercion_still_folds_a_non_canonical_decision_into_fail_open(monkeypatch):
    """The coercion guard in _gate_log is the runtime backstop for decisions
    held in variables (the census guard only checks literals): a bad string is
    folded to fail_open and the original kept on extra._invalid_decision_received."""
    from _gate_log import log as gate_log
    import _gate_log as gl

    # _gate_log suppresses under pytest (PYTEST_CURRENT_TEST, ); the
    # coercion guard runs before that, but this test exercises the real path.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")

    rows = []
    orig_append = gl.locked_append_jsonl

    def _fake_append(path, record):
        rows.append(record)

    gl.locked_append_jsonl = _fake_append
    try:
        gate_log("fixture-gate", "not-a-valid-decision", extra={"k": 1})
    finally:
        gl.locked_append_jsonl = orig_append

    assert rows, "logger recorded nothing"
    rec = rows[-1]
    assert rec["decision"] == "fail_open"
    assert rec.get("extra", {}).get("_invalid_decision_received") == "not-a-valid-decision"
