"""convention-gap-candidates: the mechanical half of /aspirations-evolve Step 3.5c.

Every test injects the guardrail reader and a tmp convention-changes.jsonl, so
none reads the live store or writes the world.
"""
import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "convention-gap-candidates.py"
CMD_SH = SCRIPTS / "convention-gap-candidates.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md"

spec = importlib.util.spec_from_file_location("convention_gap_candidates", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def g(gid, n, rule="Do the thing", hint="", when=None):
    return {"id": gid, "rule": rule, "action_hint": hint, "utilization": {"times_active": n},
            "when_to_use": when if when is not None else {"conditions": [], "category": ""}}


GUARDS = [
    g("guard-1", 50, when="editing a framework file", hint="Read it first"),
    g("guard-2", 40, when={"conditions": ["a", "b"], "category": ""}),
    g("guard-3", 30, when={"conditions": [], "category": "infra"}),
    g("guard-4", 20),  # empty shell
    g("guard-5", 10, when="late"),
]


def test_fields_follow_the_three_when_to_use_shapes_and_the_action_fallback():
    assert m.fields(GUARDS[0]) == {"title": "Do the thing", "condition": "IF editing a framework file:",
                                   "action": "Read it first"}
    assert m.fields(GUARDS[1])["condition"] == "IF a, b:"
    assert m.fields(GUARDS[2])["condition"] == "IF category=infra:"
    assert m.fields(GUARDS[2])["action"] == "Do the thing"
    assert m.fields(GUARDS[3])["condition"] is None
    long = m.fields(g("x", 1, rule="r" * 90, when="w"))["title"]
    assert long == "r" * 80 + "…"


def test_ranks_first_then_drops_the_already_proposed(tmp_path):
    changes = tmp_path / "convention-changes.jsonl"
    changes.write_text(json.dumps({"source_guardrails": ["guard-1"]}) + "\n\nnot json\n")
    rc, r = m.cmd_list(read=lambda: GUARDS[::-1], path=changes, n=4)
    assert rc == 0
    assert r["line"] == "CONVENTION GAP SCAN: top 4 of 5 active by times_active (range 50x..20x)"
    # guard-5 is outside the top 4 and must NOT refill the slot guard-1 left
    assert [c["id"] for c in r["candidates"]] == ["guard-2", "guard-3"]
    assert [x["id"] for x in r["refused"]] == ["guard-4"]
    assert r["already_proposed"] == ["guard-1"]


def test_unreadable_store_exits_3_not_empty(tmp_path):
    def boom():
        raise m.Unreadable("guardrails-read.sh --active exit 1, 0 bytes")
    rc, r = m.cmd_list(read=boom, path=tmp_path / "c.jsonl", n=10)
    assert rc == 3 and "exit 1" in r["error"]


def test_append_writes_the_3_5d_shape(tmp_path):
    changes = tmp_path / "conventions" / "convention-changes.jsonl"
    rc, r = m.cmd_append("guard-2", "post-execution", read=lambda: GUARDS, path=changes,
                         today=date(2026, 12, 19))
    assert rc == 0
    row = json.loads(changes.read_text().splitlines()[0])
    assert row == {"date": "2026-12-19", "type": "promote_guardrail", "target": "post-execution",
                   "proposed_step": {"title": "Do the thing", "condition": "IF a, b:", "action": "Do the thing"},
                   "source": "evolve-health-audit", "source_hypothesis": None,
                   "source_guardrails": ["guard-2"], "reinforcement_count": 1, "confidence": 0.7,
                   "status": "pending"}
    rc, r = m.cmd_append("guard-2", "post-execution", read=lambda: GUARDS, path=changes)
    assert rc == 1 and "already proposed" in r["why"]


def test_append_refuses_empty_fields_unknown_ids_and_bad_targets(tmp_path):
    p = tmp_path / "c.jsonl"
    assert m.cmd_append("guard-4", "pre-execution", read=lambda: GUARDS, path=p)[0] == 1
    assert m.cmd_append("guard-9", "pre-execution", read=lambda: GUARDS, path=p)[0] == 1
    assert m.cmd_append("guard-1", "middle", read=lambda: GUARDS, path=p)[0] == 2
    assert not p.exists()


def test_top_n_reads_the_config_at_run_time():
    assert m.top_n() == 10
    seen = []
    def get(f, keys):
        seen.append((f, keys))
        return {"values": {keys[0]: 7}}
    assert m.top_n(get=get) == 7
    assert seen == [("aspirations.yaml", ["modifiable.convention_learning.promotion_top_n.default"])]
    assert m.top_n(get=lambda f, k: {"values": {k[0]: None}}) == 10


def test_wrapper_runs_help_and_append_needs_both_flags():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "append" in proc.stdout
    assert m.main(["append", "--guard", "guard-1"]) == 2


def test_skill_3_5c_calls_the_command_and_keeps_the_judgment():
    text = SKILL.read_text(encoding="utf-8")
    s = text[text.index("3.5c"):text.index("# 3.5d")]
    assert "bash core/scripts/convention-gap-candidates.sh" in s
    assert "convention-gap-candidates.sh append --guard" in s
    assert "universal" in s and "procedural" in s
    assert "promotion_top_n" in s and "audit-schema-gate.sh" in s
    assert "FOR EACH guardrail where utilization.times_active >= 5" not in s
    assert "{guard.description}" not in s and "{guard.title}" not in s
