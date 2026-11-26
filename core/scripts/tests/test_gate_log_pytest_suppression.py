"""test_gate_log_pytest_suppression.py — the  pytest guard.

Background:
  _gate_log.log() had no test-mode guard, so any test importing a gate module
  and exercising a classifier appended SYNTHETIC firings to the PRODUCTION
  meta/gate-firings.jsonl (test_target_state_check_positional.py leaked ~16
  read-intent-verbs records per suite run since 2026-05-17; the first run of
  test_target_state_removal_intent.py wrote 17 removal-intent-verbs records —
  discovered during g-248-101). The evaluator ratios those stores feed
  (gate-retirement-eval) then scored synthetic activity as production signal.

Contract pinned here:
  (a) Under pytest (PYTEST_CURRENT_TEST set), log() is a silent no-op.
  (b) GATE_LOG_ALLOW_PYTEST=1 opts back in (for tests that positively assert
      on firing records against a tmp meta_dir, e.g. test_layer_d_telemetry).
  (c) Outside pytest (PYTEST_CURRENT_TEST absent), log() writes — the
      production path is unchanged.
  (d) The never-raises contract survives the guard.
  (e) LIVENESS_PROBE_ENV (set by signal-liveness-canary.py on its probes) is a
      second suppression, independent of pytest (g-318-168).

All cases pass meta_dir=tmp_path so no case can touch the production store.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

GL_PATH = CORE_SCRIPTS / "_gate_log.py"
spec = importlib.util.spec_from_file_location("_gate_log_under_test", GL_PATH)
gl_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gl_mod)


def _records(tmp_path: Path) -> list[dict]:
    path = tmp_path / "gate-firings.jsonl"
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def test_suppressed_under_pytest(tmp_path, monkeypatch):
    """(a) PYTEST_CURRENT_TEST is set by pytest itself — log() must no-op."""
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    gl_mod.log("suppression-test-gate", "pass",
               caller="test_gate_log_pytest_suppression",
               trigger_matched="synthetic", meta_dir=tmp_path)
    assert _records(tmp_path) == []


def test_opt_out_env_restores_writes(tmp_path, monkeypatch):
    """(b) GATE_LOG_ALLOW_PYTEST=1 re-enables writes (tmp destination)."""
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    gl_mod.log("suppression-test-gate", "block",
               caller="test_gate_log_pytest_suppression",
               trigger_matched="synthetic", meta_dir=tmp_path)
    recs = _records(tmp_path)
    assert len(recs) == 1
    assert recs[0]["gate_id"] == "suppression-test-gate"
    assert recs[0]["decision"] == "block"


def test_writes_outside_pytest(tmp_path, monkeypatch):
    """(c) With PYTEST_CURRENT_TEST absent, the production path is unchanged."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    gl_mod.log("suppression-test-gate", "noop",
               caller="test_gate_log_pytest_suppression", meta_dir=tmp_path)
    recs = _records(tmp_path)
    assert len(recs) == 1
    assert recs[0]["decision"] == "noop"


def test_liveness_probe_env_suppresses_and_its_absence_writes(tmp_path, monkeypatch):
    """(e) : a canary's must-trip probe is not a production firing.
    Both arms in one process, the pytest guard held open by the opt-out: with
    LIVENESS_PROBE_ENV set nothing lands; with it removed the same call writes."""
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.setenv(gl_mod.LIVENESS_PROBE_ENV, "signal-liveness-canary")
    gl_mod.log("suppression-test-gate", "block",
               caller="test_gate_log_pytest_suppression",
               trigger_matched="synthetic", meta_dir=tmp_path)
    assert _records(tmp_path) == []

    monkeypatch.delenv(gl_mod.LIVENESS_PROBE_ENV)
    gl_mod.log("suppression-test-gate", "block",
               caller="test_gate_log_pytest_suppression",
               trigger_matched="synthetic", meta_dir=tmp_path)
    recs = _records(tmp_path)
    assert len(recs) == 1
    assert recs[0]["decision"] == "block"


def test_opt_out_never_writes_outside_the_temp_root(tmp_path, monkeypatch):
    """(f) : the opt-out re-enables writes to a TMP meta dir and to
    nothing else. A module that sets GATE_LOG_ALLOW_PYTEST at import leaves it on
    for the whole process, so without this a later test's firing landed in the
    real store. Matched pair, one variable: the same call with the same flag
    writes below the temp root and writes nothing to a dir outside it."""
    import tempfile
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    # A dir outside the temp root that this test owns: beside this test file.
    outside = SCRIPT_DIR / ".gate-log-outside-temp-root-probe"
    assert not str(outside.resolve()).lower().startswith(
        str(Path(tempfile.gettempdir()).resolve()).lower())
    outside.mkdir(exist_ok=True)
    try:
        gl_mod.log("suppression-test-gate", "block", caller="outside",
                   meta_dir=outside)
        assert _records(outside) == [], "a firing reached a dir outside the temp root"
    finally:
        for f in outside.iterdir():
            f.unlink()
        outside.rmdir()
    gl_mod.log("suppression-test-gate", "block", caller="inside", meta_dir=tmp_path)
    assert [r["caller"] for r in _records(tmp_path)] == ["inside"]


def test_a_child_of_a_test_writes_nothing_to_a_real_meta_dir(tmp_path):
    """(g) The measured leak shape: a test with the opt-out set runs a CLI child
    whose meta dir is not a tmp dir. The child inherits PYTEST_CURRENT_TEST, so the
    temp-root rule holds there too. Positive control in the same child: the same
    call with a tmp meta dir writes."""
    import os
    import subprocess
    outside = SCRIPT_DIR / ".gate-log-child-probe"
    outside.mkdir(exist_ok=True)
    env = dict(os.environ, GATE_LOG_ALLOW_PYTEST="1", STORAGE_BACKEND="local")
    code = (
        "import sys, importlib.util; from pathlib import Path; sys.path.insert(0, sys.argv[1]);"
        "s = importlib.util.spec_from_file_location('gl', sys.argv[2]);"
        "m = importlib.util.module_from_spec(s); s.loader.exec_module(m);"
        "m.log('suppression-test-gate', 'block', caller='child', meta_dir=Path(sys.argv[3]));"
        "m.log('suppression-test-gate', 'block', caller='child', meta_dir=Path(sys.argv[4]))"
    )
    try:
        r = subprocess.run([sys.executable, "-c", code, str(CORE_SCRIPTS), str(GL_PATH),
                            str(outside), str(tmp_path)],
                           env=env, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        assert _records(outside) == []
        assert [x["caller"] for x in _records(tmp_path)] == ["child"]
    finally:
        for f in outside.iterdir():
            f.unlink()
        outside.rmdir()


def test_never_raises_with_bad_payload(tmp_path, monkeypatch):
    """(d) Circular payload under opt-out: log() must swallow, not raise."""
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    circular = {}
    circular["self"] = circular
    gl_mod.log("suppression-test-gate", "pass",
               payload=circular, meta_dir=tmp_path)
    # No assertion on record presence — the contract is only "no exception".
