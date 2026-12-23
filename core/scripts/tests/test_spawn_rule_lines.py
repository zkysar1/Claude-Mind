"""Pins the claim/verify/close rule lines in the subagent primer ().

THE GOAL. Fix 4 of the 2026-10-15 owner directive: the parent keeps the claim,
the verification and the close, and a subagent's report is a claim the parent
re-derives from the stores. The rule's text has ONE source, SPAWN_RULE_LINES in
build-agent-context.py: the primer prints it for both roles, and
core/config/conventions/agent-spawning.md quotes it verbatim.

This suite pins three things. (1) The rule is at most four single lines and
names its load-bearing terms. (2) The REAL build_context prints every line, in
order, directly under its header, for both roles, at a roomy budget and at one
tight enough that the trim loops run (asserted, so the survival claim is not
vacuous). (3) The convention quotes the header and each line verbatim. The
expected lines are read from the builder, never copied into this file
(rb-8183), so a reword in one place without the other fails here.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

os.environ["STORAGE_BACKEND"] = "local"

_SCRIPTS = Path(__file__).resolve().parents[1]
_TARGET = _SCRIPTS / "build-agent-context.py"
_CONVENTION = _SCRIPTS.parent / "config" / "conventions" / "agent-spawning.md"
_HEADER = "── WHO CLAIMS, VERIFIES AND CLOSES ──"


def _load():
    """Import the hyphenated script as a module (no package path exists)."""
    sys.path.insert(0, str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location("_bac_rule_lines_under_test", _TARGET)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Category-matched fixture content, so the tight budget below has something to
# trim. Five lessons is MORE than LESSON_FLOOR (3), so a trim that ran is visible.
GUARDS = [{"id": f"g-test-{i}", "status": "active", "category": "testcat",
           "severity": "MEDIUM", "rule": "rule " + "z" * 150} for i in range(6)]
RB = [{"id": f"rb-test-{i}", "status": "active", "category": "testcat",
       "title": f"lesson {i}", "content": "x" * 120} for i in range(5)]
NODES = {f"node-testcat-{i}": {"summary": "summary " + "y" * 100, "confidence": 0.5,
                               "capability_level": "known"} for i in range(5)}


@pytest.fixture
def bac(tmp_path, monkeypatch):
    """The real builder over fixture stores in tmp_path, never a production
    store (guard-955). The utilization counter read is the one stubbed seam."""
    mod = _load()
    (tmp_path / "guards.jsonl").write_text("".join(json.dumps(g) + "\n" for g in GUARDS), encoding="utf-8")
    (tmp_path / "rb.jsonl").write_text("".join(json.dumps(r) + "\n" for r in RB), encoding="utf-8")
    (tmp_path / "tree-fixture.yaml").write_text(yaml.safe_dump({"nodes": NODES, "entity_index": {}}), encoding="utf-8")
    monkeypatch.setattr(mod, "GUARD_PATH", tmp_path / "guards.jsonl")
    monkeypatch.setattr(mod, "RB_PATH", tmp_path / "rb.jsonl")
    monkeypatch.setattr(mod, "TREE_PATH", tmp_path / "tree-fixture.yaml")
    monkeypatch.setattr(mod, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(mod, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(mod, "_load_all_counters", lambda world_dir=None: {})
    return mod


def test_rule_is_at_most_four_single_lines():
    lines = _load().SPAWN_RULE_LINES
    assert 1 <= len(lines) <= 4, len(lines)
    assert all(isinstance(l, str) and l.strip() and "\n" not in l for l in lines)


def test_rule_names_its_load_bearing_terms():
    """Who holds the claim, the verification and the close; no board posts;
    the report is a claim the parent re-derives; the two guardrails the goal
    names."""
    text = " ".join(_load().SPAWN_RULE_LINES)
    for term in ("keeps the claim, the verification and the close",
                 "never claim, close or mark a goal complete",
                 "never post to the board",
                 "re-derives what it uses from the stores",
                 "guard-7624", "guard-6737",
                 "Do not stop, kill or signal any process", "report it instead", "guard-7937"):
        assert term in text, term


@pytest.mark.parametrize("role", ["researcher", "executor"])
@pytest.mark.parametrize("budget", [100_000, 100])
def test_primer_prints_the_rule_for_both_roles(bac, role, budget):
    """Every line, in order, directly under the header, once."""
    out = bac.build_context(["testcat"], role, None, budget).split("\n")
    assert out.count(_HEADER) == 1
    i = out.index(_HEADER)
    lines = list(bac.SPAWN_RULE_LINES)
    assert out[i + 1:i + 1 + len(lines)] == lines
    if budget == 100:
        # Positive control: the tight budget really ran the trim loops, so the
        # lines above survived a trim rather than an untrimmed build.
        assert len(RB) > bac.LESSON_FLOOR
        assert f"── LESSONS ({bac.LESSON_FLOOR} from reasoning bank) ──" in out


def test_convention_quotes_the_one_source_verbatim():
    """agent-spawning.md quotes the header and then each line, one per line."""
    conv = _CONVENTION.read_text(encoding="utf-8").split("\n")
    assert conv.count(_HEADER) == 1
    i = conv.index(_HEADER)
    lines = list(_load().SPAWN_RULE_LINES)
    assert conv[i + 1:i + 1 + len(lines)] == lines


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
