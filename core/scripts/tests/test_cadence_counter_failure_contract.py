"""Regression test for : the completed-goal counter must NOT return
0 on a failure path.

THE DEFECT. The cadence rituals (l1-skew-check, scar-tissue-check,
completed-not-closed-triage, guardrail-protocol-conflict-check,
felt-sense-cadence-check) each carried a local counter that shelled out to
fresh-eyes-cadence-check.py --print-current and returned 0 on EVERY failure
path: subprocess rc != 0, TimeoutExpired, OSError, and unparseable stdout. A
failed read was therefore indistinguishable from a real zero count, and the
zero-guard (guard-1091) in each gate was the ONLY defense — it could not tell
a failure from a genuinely empty store. Worse, the 10s timeout straddled the
producer's real runtime under load (measured 5.79-12.05s at load 33), so a
loaded box made every cadence lane report FAILED MEASUREMENT and starve.

THE FIX. core/scripts/_cadence_counter.py is now the ONE counter:
  * count_current() RAISES CadenceCountError on every failure path; a real
    zero returns 0. It never returns 0 as a sentinel.
  * TIMEOUT is 30s, above the measured worst-case under load.
  * Each gate treats a None (failed read) as FAILED MEASUREMENT and noops
    WITHOUT re-stamping.

This test pins BOTH halves of the contract:
  1. _cadence_counter.count_current() raises on timeout/rc/OSError/parse and
     returns a real int (including 0) on success.
  2. Each consumer's counter returns None on failure (never 0), and its gate
     noops WITHOUT re-stamping on None.

Mutation note: a test that only asserts "the counter raises" would still pass
if the counter silently returned 0 on timeout (the old defect) as long as SOME
path raised. The per-consumer None assertions are what pin the rewiring; the
direct count_current() assertions are what pin the module.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _load(stem: str, modname: str):
    spec = importlib.util.spec_from_file_location(modname, str(SCRIPT_DIR / f"{stem}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def cc():
    return _load("_cadence_counter", "cc_under_test")


# ══════════════════ 1. _cadence_counter.count_current() contract ══════════════════

def _fake_run(monkeypatch, cc, *, returncode=0, stdout="", stderr="", timeout_exc=None):
    """Replace subprocess.run with a scripted outcome."""
    def run(cmd, **kw):
        if timeout_exc is not None:
            raise timeout_exc
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr=stderr)
    monkeypatch.setattr(cc.subprocess, "run", run)


def test_count_current_raises_on_timeout(cc, monkeypatch):
    _fake_run(monkeypatch, cc, timeout_exc=subprocess.TimeoutExpired(cmd="x", timeout=30))
    with pytest.raises(cc.CadenceCountError):
        cc.count_current()


def test_count_current_raises_on_oserror(cc, monkeypatch):
    _fake_run(monkeypatch, cc, timeout_exc=OSError("spawn failed"))
    with pytest.raises(cc.CadenceCountError):
        cc.count_current()


def test_count_current_raises_on_nonzero_rc(cc, monkeypatch):
    _fake_run(monkeypatch, cc, returncode=2, stdout="", stderr="boom")
    with pytest.raises(cc.CadenceCountError):
        cc.count_current()


def test_count_current_raises_on_empty_stdout(cc, monkeypatch):
    _fake_run(monkeypatch, cc, returncode=0, stdout="")
    with pytest.raises(cc.CadenceCountError):
        cc.count_current()


def test_count_current_raises_on_unparseable_stdout(cc, monkeypatch):
    _fake_run(monkeypatch, cc, returncode=0, stdout="not-a-number\n")
    with pytest.raises(cc.CadenceCountError):
        cc.count_current()


def test_count_current_returns_real_zero_on_success(cc, monkeypatch):
    """A GENUINE zero must be returned as 0, NOT raised. The fix separates
    failure (raise) from an empty store (0); conflating them would re-break the
    first-fire path."""
    _fake_run(monkeypatch, cc, returncode=0, stdout="0\n")
    assert cc.count_current() == 0


def test_count_current_returns_real_count_on_success(cc, monkeypatch):
    _fake_run(monkeypatch, cc, returncode=0, stdout="24084\n")
    assert cc.count_current() == 24084


def test_count_current_timeout_is_above_measured_runtime(cc):
    """The 10s timeout straddled the producer's measured tail (5.79-12.05s at
    load 33). The fix sizes the timeout above that; assert it is >= 30 so a
    regression to 10 fails here, not in production."""
    assert cc.TIMEOUT_SECONDS >= 30


# ══════════════════ 2. consumer counters return None on failure ══════════════════

@pytest.fixture
def l1_mod():
    return _load("l1-skew-check", "l1_counter_contract")


@pytest.fixture
def scar_mod():
    return _load("scar-tissue-check", "scar_counter_contract")


@pytest.fixture
def cnc_mod():
    return _load("completed-not-closed-triage", "cnc_counter_contract")


@pytest.fixture
def conflict_mod():
    return _load("guardrail-protocol-conflict-check", "conflict_counter_contract")


@pytest.fixture
def fs_mod():
    return _load("felt-sense-cadence-check", "fs_counter_contract")


def _patch_counter_to_raise(monkeypatch, cc):
    """Make the shared module raise, so each consumer's wrapper must map it to
    None rather than 0.

    The consumers do `from _cadence_counter import count_current` INSIDE the
    wrapper, so the name is resolved from sys.modules at call time. Patching a
    separately-loaded module object would NOT reach them; patching the module
    registered under the canonical import name does.
    """
    def boom():
        raise cc.CadenceCountError("simulated read failure")
    monkeypatch.setitem(sys.modules, "_cadence_counter", cc)
    monkeypatch.setattr(cc, "count_current", boom)


@pytest.mark.parametrize("mod_attr,modname", [
    ("_count_completed_goals", "l1-skew-check"),
    ("_count_completed_goals", "scar-tissue-check"),
    ("_count_completed_goals", "completed-not-closed-triage"),
    ("_count_completed_goals", "guardrail-protocol-conflict-check"),
    ("count_completed_goals", "felt-sense-cadence-check"),
])
def test_consumer_counter_maps_failure_to_none_not_zero(monkeypatch, cc, mod_attr, modname):
    """THE LOAD-BEARING ASSERTION. Each consumer's counter must map a failed
    read to None, NEVER to 0. The old shape returned 0 on every failure path,
    which the zero-guard could only infer from a sentinel indistinguishable
    from an empty store."""
    mod = _load(modname, f"contract_{modname.replace('-', '_')}")
    _patch_counter_to_raise(monkeypatch, cc)
    result = getattr(mod, mod_attr)()
    assert result is None, (
        f"{modname}.{mod_attr} must return None on a failed read, got {result!r}. "
        "A 0 here is the OLD defect: a failed read indistinguishable from empty."
    )


def test_consumer_counter_passes_through_real_zero(monkeypatch, cc):
    """POSITIVE CONTROL. A genuine zero must pass through as 0, not None. If
    this fails the counter swallowed a real empty store into the failure path.

    Registers the stub under the canonical import name so the consumer's
    in-function `from _cadence_counter import count_current` resolves to it
    (a separately-loaded fixture module would not be reached).
    """
    mod = _load("l1-skew-check", "l1_zero_passthrough")
    monkeypatch.setitem(sys.modules, "_cadence_counter", cc)
    monkeypatch.setattr(cc, "count_current", lambda: 0)
    assert mod._count_completed_goals() == 0


# ══════════════════ 3. gates noop WITHOUT re-stamp on a None count ══════════════════

def _wire_gate(monkeypatch, mod, *, current, last_count, cadence_key, cadence_default):
    """Wire a gate so the counter returns `current` and the WM slot holds
    `last_count`. Returns the list of (slot, value) re-stamp writes."""
    cfg = {cadence_key: cadence_default, "wm_slot": "test_slot"}
    monkeypatch.setattr(mod, "_load_cadence_config", lambda: cfg)
    monkeypatch.setattr(mod, "_count_completed_goals", lambda: current)
    monkeypatch.setattr(mod, "_wm_read", lambda _slot: {
        "timestamp": "2026-07-11T12:05:14", "goals_count_at_last_fire": last_count})
    writes = []
    monkeypatch.setattr(mod, "_wm_set", lambda slot, value: writes.append((slot, value)))
    return writes


def test_l1_skew_gate_noops_without_stamp_on_none(l1_mod, monkeypatch, capsys):
    writes = _wire_gate(monkeypatch, l1_mod, current=None, last_count=5664,
                        cadence_key="goal_cadence", cadence_default=50)
    fire, current, _cfg, _last = l1_mod._cadence_gate()
    err = capsys.readouterr().err
    assert fire is False, "a failed read must not fire"
    assert writes == [], (
        "THE LOAD-BEARING ASSERTION: a None count must NOT re-stamp the slot. "
        "Persisting a failed read as the new basis corrupts the cadence."
    )
    assert "FAILED" in err, "the refusal must be LOUD on stderr"


def test_scar_tissue_gate_noops_without_stamp_on_none(scar_mod, monkeypatch, capsys):
    writes = _wire_gate(monkeypatch, scar_mod, current=None, last_count=5664,
                        cadence_key="goal_cadence", cadence_default=100)
    fire, current, _cfg, _last = scar_mod._cadence_gate()
    err = capsys.readouterr().err
    assert fire is False
    assert writes == []
    assert "FAILED" in err


def test_cnc_gate_noops_without_stamp_on_none(cnc_mod, monkeypatch, capsys):
    writes = _wire_gate(monkeypatch, cnc_mod, current=None, last_count=5664,
                        cadence_key="goal_cadence", cadence_default=50)
    fire, current, _cfg, _last = cnc_mod._cadence_gate()
    err = capsys.readouterr().err
    assert fire is False
    assert writes == []
    assert "FAILED" in err


def test_conflict_gate_noops_without_stamp_on_none(conflict_mod, monkeypatch, capsys):
    writes = _wire_gate(monkeypatch, conflict_mod, current=None, last_count=5664,
                        cadence_key="goal_cadence", cadence_default=100)
    fire, current, _cfg, _last = conflict_mod._cadence_gate()
    err = capsys.readouterr().err
    assert fire is False
    assert writes == []
    assert "FAILED" in err


def test_l1_skew_positive_control_real_count_still_fires(l1_mod, monkeypatch):
    """POSITIVE CONTROL. A gate that swallowed None too broadly would never
    fire — re-introducing the starvation this fix exists to remove. A real
    count above cadence MUST still fire."""
    writes = _wire_gate(monkeypatch, l1_mod, current=60, last_count=0,
                        cadence_key="goal_cadence", cadence_default=50)
    fire, current, _cfg, _last = l1_mod._cadence_gate()
    assert fire is True, (
        "a real count of 60 against cadence 50 MUST fire. If this fails, the "
        "None-handling swallowed the normal fire path."
    )