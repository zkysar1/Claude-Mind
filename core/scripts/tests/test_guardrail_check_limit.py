"""test_guardrail_check_limit.py - : guardrail-check.py --limit caps the PRINTED list.

The testing and infrastructure consults matched thousands of entries on a grown store (3165 entries,
5.9 MB measured 2026-11-24), which no caller can read. --limit N prints at most N entries, entries that
carry an action_hint first, while matched_count stays the TOTAL. 0 (the default) is the old behaviour.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_ORIG_WORLD = os.environ.get("MIND_WORLD")
_ORIG_AGENT = os.environ.get("MIND_AGENT")
os.environ["MIND_WORLD"] = tempfile.mkdtemp(prefix="guardrail-check-limit-")
os.environ.pop("MIND_AGENT", None)
_spec = importlib.util.spec_from_file_location("guardrail_check_limit_mod", CORE_SCRIPTS / "guardrail-check.py")
_gc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_gc)
if _ORIG_WORLD is not None:
    os.environ["MIND_WORLD"] = _ORIG_WORLD
else:
    os.environ.pop("MIND_WORLD", None)
if _ORIG_AGENT is not None:
    os.environ["MIND_AGENT"] = _ORIG_AGENT


def _rec(gid, rule):
    return {"id": gid, "status": "active", "rule": rule, "category": "framework-maintenance",
            "trigger_condition": "any", "when_to_use": {}, "tags": []}


@pytest.fixture
def store(monkeypatch, tmp_path):
    # g-1..g-3 plain, g-4 and g-5 carry a script hint: five matches under context any
    rows = [_rec("guard-1", "plain rule one"), _rec("guard-2", "plain rule two"),
            _rec("guard-3", "plain rule three"),
            _rec("guard-4", "run domain-check.sh to verify"), _rec("guard-5", "run infra-check.sh now")]
    p = tmp_path / "guardrails.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    monkeypatch.setattr(_gc, "GUARD_PATH", str(p))
    return p


def test_default_prints_every_match_and_adds_no_cap_keys(store):
    out = _gc.check_guardrails("any", None, None, True)
    assert out["matched_count"] == 5 and len(out["matched"]) == 5
    assert "truncated" not in out and "returned_count" not in out


def test_limit_cuts_the_list_hinted_first_and_keeps_the_total(store):
    out = _gc.check_guardrails("any", None, None, True, limit=2)
    assert out["matched_count"] == 5
    assert out["returned_count"] == 2 and out["truncated"] is True
    assert [e["id"] for e in out["matched"]] == ["guard-4", "guard-5"]
    assert all(e.get("action_hint") for e in out["matched"])


def test_limit_at_or_above_the_total_is_not_truncated(store):
    for lim in (5, 9):
        out = _gc.check_guardrails("any", None, None, True, limit=lim)
        assert len(out["matched"]) == 5 and "truncated" not in out


def test_negative_limit_is_refused_by_the_cli(monkeypatch, store):
    monkeypatch.setattr(sys, "argv", ["guardrail-check.py", "--context", "any", "--dry-run", "--limit", "-1"])
    with pytest.raises(SystemExit) as ei:
        _gc.main()
    assert ei.value.code == 2
