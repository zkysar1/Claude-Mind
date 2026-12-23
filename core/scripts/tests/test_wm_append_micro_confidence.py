""" -- the micro append refuses a confidence that is not a number (CLI twin).

One text value in the micro slot ("0.85" from a tab-separated file) made every later
batch-micro raise before any write. The daemon copy (the live path) is tested in
mind_api/tests/test_runtime_wm_write.py.

Run:
  STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_wm_append_micro_confidence.py -q
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wm  # noqa: E402


@pytest.fixture
def body_wm(monkeypatch, tmp_path):
    """A Body-shaped WM through BODY_WM_PATH (guard-862: patching wm.WM_PATH would hit the live WM)."""
    path = tmp_path / "agents" / "alpha" / "sessions" / "sid-1" / "working-memory.yaml"
    path.parent.mkdir(parents=True)
    monkeypatch.setenv("BODY_WM_PATH", str(path))
    wm.cmd_init(SimpleNamespace())
    return path


def _append(monkeypatch, item):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(item)))
    wm.cmd_append(SimpleNamespace(slot="micro_hypotheses"))


def _micros(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))["slots"].get("micro_hypotheses") or []


@pytest.mark.parametrize("value", ["0.85", "high", True])
def test_cli_append_refuses_a_non_number_micro_confidence(body_wm, monkeypatch, capsys, value):
    capsys.readouterr()
    with pytest.raises(SystemExit) as e:
        _append(monkeypatch, {"claim": "a claim", "confidence": value})
    assert e.value.code == 1
    assert "confidence" in capsys.readouterr().err
    assert _micros(body_wm) == []


@pytest.mark.parametrize("extra", [{"confidence": 0.85}, {"confidence": None}, {}])
def test_cli_append_accepts_a_numeric_or_omitted_micro_confidence(body_wm, monkeypatch, extra):
    """POSITIVE CONTROL for the refusal above."""
    _append(monkeypatch, {"claim": "a claim", **extra})
    assert [m.get("confidence") for m in _micros(body_wm)] == [extra.get("confidence")]
