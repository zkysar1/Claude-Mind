"""gate-parity-check.py: registry-vs-telemetry parity ().

Proves the parity check exits non-zero when a gate id fires but is
registered in neither gates: nor pending_audit:, and exits zero when
every fired id is covered.

Run:
    STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_gate_parity_check.py -q
"""
from __future__ import annotations

import importlib.util
import json
import sys
import textwrap
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))


def _load():
    path = SCRIPT_DIR / "gate-parity-check.py"
    spec = importlib.util.spec_from_file_location("gate_parity_check", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mod(monkeypatch, tmp_path):
    """Load the module with GATES_YAML and META_DIR pointed at tmp_path."""
    m = _load()
    # Write a minimal gates.yaml with one registered gate.
    yaml_content = textwrap.dedent("""\
        schema_version: 1
        last_updated: "2026-12-19"
        gates:
          - id: known-gate
            script: core/scripts/known-gate.py
            embedded: false
            instrumented: true
            sites: []
            dominant_risk: FN
            asymmetry_magnitude: medium
            keyword_bias: balanced
            override_flag: null
            fp_cost: low
            fn_cost: medium
            fp_description: "test"
            fn_description: "test"
            rb_evidence: []
            tuning_notes: "test"
            retirement_eligible: false
        pending_audit:
          - pending-one.py
    """)
    yaml_path = tmp_path / "gates.yaml"
    yaml_path.write_text(yaml_content, encoding="utf-8")
    monkeypatch.setattr(m, "GATES_YAML", yaml_path)

    # Write a firings file with two records: one known, one unknown.
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir()
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    rec_known = {"ts": now, "gate_id": "known-gate", "decision": "pass"}
    rec_unknown = {"ts": now, "gate_id": "synthetic-unregistered-gate", "decision": "block"}
    firings_path = meta_dir / "gate-firings.jsonl"
    firings_path.write_text(
        json.dumps(rec_known) + "\n" + json.dumps(rec_unknown) + "\n",
        encoding="utf-8",
    )
    # Patch _load_fired_ids to use our tmp firings.
    original_load = m._load_fired_ids

    def patched_load(since):
        return original_load.__wrapped__ if hasattr(original_load, "__wrapped__") else original_load
    # Actually, simpler: patch META_DIR and firings_paths via monkeypatch.
    monkeypatch.setattr(m, "META_DIR", meta_dir)
    # Patch firings_paths to return our tmp file.
    monkeypatch.setattr(m, "firings_paths", lambda d: [firings_path])
    return m


def test_parity_fails_on_unregistered_id(mod, capsys):
    """Exit 1 when a fired id is in neither gates: nor pending_audit:."""
    rc = mod.main(["--days", "30", "--output", "json"])
    assert rc == 1, f"Expected exit 1 (drift), got {rc}"
    out = capsys.readouterr().out
    data = json.loads(out)
    assert not data["parity"]
    assert "synthetic-unregistered-gate" in data["unregistered"]
    assert "known-gate" not in data["unregistered"]


def test_parity_passes_when_all_registered(mod, monkeypatch, capsys):
    """Exit 0 when every fired id is registered."""
    # Rewrite firings to only have the known gate.
    meta_dir = mod.META_DIR
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    rec_known = {"ts": now, "gate_id": "known-gate", "decision": "pass"}
    firings_path = meta_dir / "gate-firings.jsonl"
    firings_path.write_text(json.dumps(rec_known) + "\n", encoding="utf-8")

    rc = mod.main(["--days", "30", "--output", "json"])
    assert rc == 0, f"Expected exit 0 (parity), got {rc}"
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["parity"]
    assert data["unregistered"] == []


def test_pending_audit_entry_counts_as_registered(mod, monkeypatch, capsys):
    """An id matching a pending_audit: entry (basename sans extension) is registered."""
    meta_dir = mod.META_DIR
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    # pending-one.py is in pending_audit; fire it as "pending-one".
    rec = {"ts": now, "gate_id": "pending-one", "decision": "noop"}
    firings_path = meta_dir / "gate-firings.jsonl"
    firings_path.write_text(json.dumps(rec) + "\n", encoding="utf-8")

    rc = mod.main(["--days", "30", "--output", "json"])
    assert rc == 0, f"Expected exit 0 (parity via pending_audit), got {rc}"


def test_human_output_readable(mod, capsys):
    """Human output mentions UNREGISTERED when drift exists."""
    rc = mod.main(["--days", "30", "--output", "human"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "UNREGISTERED" in out
    assert "synthetic-unregistered-gate" in out