"""Tests for decision-rules-coverage.py - the liveness gate of reflect-maintain Step 2.55 ()."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from _bash_helpers import BASH  # noqa: E402  (bare "bash" can hit the WSL launcher outside pytest)

SCRIPT = SCRIPTS / "decision-rules-coverage.py"
INCREMENT = SCRIPTS / "decision-rules-increment.py"
SKILL = SCRIPTS.parents[1] / "core" / "config" / "reflect-maintain-modes" / "curate-memory.md"  # moved out of reflect-maintain/SKILL.md (item 55)

_spec = importlib.util.spec_from_file_location("decision_rules_coverage", SCRIPT)
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

# Two stamped rules (2026-01-01 and 2026-03-01), two unstamped (one with a continuation line).
NODE_LIVE = """# Node A

## Decision Rules

- IF a THEN b \u2014 source: g-001-01 \u2014 applied: 2 (2026-01-01)
- IF c THEN d \u2014 source: g-001-02 \u2014 applied: 1 (2026-03-01)
- IF e THEN f \u2014 source: g-001-03
  continued line under the rule
- IF g THEN h \u2014 source: g-001-04

## Other

- not a rule
"""
NODE_NONE = "# Node C\n\n## Decision Rules\n\n- IF e THEN f \u2014 source: g-001-03\n"
LIVE_TODAY = "2026-03-05"   # counter age 63 days, last stamp 4 days ago


def census(tree, *extra, today=LIVE_TODAY):
    r = subprocess.run([sys.executable, str(SCRIPT), "--tree", str(tree), "--today", today, *extra],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def make_tree(tmp_path, nodes):
    for name, body in nodes.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            p.write_bytes(body)
        else:
            p.write_text(body, encoding="utf-8")
    return tmp_path


def test_counts_and_go_when_the_counter_is_live(tmp_path):
    tree = make_tree(tmp_path, {"a.md": NODE_LIVE, "b.md": "# B\nno rules\n", ".archive/x.md": NODE_LIVE})
    res = census(tree, "--floor", "25")
    assert (res["dr_files"], res["rules"], res["rules_with_stamp"], res["rules_applied_ge1"]) == (1, 4, 2, 2)
    assert res["coverage_pct"] == 50.0
    assert (res["earliest_stamp"], res["latest_stamp"]) == ("2026-01-01", "2026-03-01")
    assert (res["counter_age_days"], res["days_since_last_stamp"]) == (63, 4)
    assert res["verdict"] == "GO"


def test_low_coverage_skips(tmp_path):
    res = census(make_tree(tmp_path, {"a.md": NODE_LIVE}), "--floor", "60")
    assert res["verdict"] == "SKIP" and "below the 60.0% floor" in res["reason"]


def test_an_unstamped_tree_skips(tmp_path):
    res = census(make_tree(tmp_path, {"c.md": NODE_NONE}))
    assert res["verdict"] == "SKIP" and res["coverage_pct"] == 0.0 and res["earliest_stamp"] is None


def test_a_young_counter_skips(tmp_path):
    res = census(make_tree(tmp_path, {"a.md": NODE_LIVE}), today="2026-02-01")
    assert res["verdict"] == "SKIP" and "younger than the 60-day" in res["reason"]


def test_a_stale_writer_skips(tmp_path):
    res = census(make_tree(tmp_path, {"a.md": NODE_LIVE}), today="2026-04-01")
    assert res["verdict"] == "SKIP" and "has not written in the last 7 days" in res["reason"]


def test_a_stamp_on_a_continuation_line_counts_for_its_rule(tmp_path):
    body = "## Decision Rules\n\n- IF g THEN h \u2014 source: g-001-04\n  indented \u2014 applied: 1 (2026-01-02)\n"
    res = census(make_tree(tmp_path, {"d.md": body}), today="2026-03-05")
    assert (res["rules"], res["rules_with_stamp"], res["earliest_stamp"]) == (1, 1, "2026-01-02")


def test_a_dash_line_inside_a_code_fence_is_not_a_rule(tmp_path):
    body = ("## Decision Rules\n\n- IF a THEN b \u2014 applied: 1 (2026-03-01)\n\n"
            "```text\n- an example line inside a fence\n```\n")
    res = census(make_tree(tmp_path, {"f.md": body}))
    assert res["rules"] == 1


def test_a_loose_applied_mention_is_not_a_stamp(tmp_path):
    body = "## Decision Rules\n\n- IF a THEN b - applied: 3 times in g-1-01\n- IF c THEN d (applied: 2)\n"
    res = census(make_tree(tmp_path, {"l.md": body}))
    assert (res["rules"], res["rules_with_stamp"]) == (2, 0)


def test_a_missing_tree_is_unmeasured(tmp_path):
    res = census(tmp_path / "missing")
    assert res["verdict"] == "SKIP" and res["reason"].startswith("unmeasured")


def test_a_tree_with_no_rules_is_unmeasured(tmp_path):
    res = census(make_tree(tmp_path, {"b.md": "# B\nno rules\n"}))
    assert res["verdict"] == "SKIP" and "no Decision Rules found" in res["reason"]


def test_an_unreadable_node_file_blocks_the_gate(tmp_path):
    res = census(make_tree(tmp_path, {"a.md": NODE_LIVE, "bad.md": b"\xff\xfe## Decision Rules\n"}))
    assert res["unreadable_files"] == 1
    assert res["verdict"] == "SKIP" and "unreadable" in res["reason"]


def test_a_stamp_the_writer_makes_is_a_stamp_the_census_counts():
    """decision-rules-increment.py is the counter's only writer; its output must be what the census reads."""
    code = ("import importlib.util, sys; sys.path.insert(0, %r); "
            "s = importlib.util.spec_from_file_location('w', %r); m = importlib.util.module_from_spec(s); "
            "s.loader.exec_module(m); once = m.increment_line('- IF x THEN y \u2014 source: g-1-01', '2026-03-01'); "
            "print(once); print(m.increment_line(once, '2026-03-02'))") % (str(SCRIPTS), str(INCREMENT))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    once, twice = r.stdout.strip().splitlines()
    assert M.stamp_of([once]) == (1, "2026-03-01")
    assert M.stamp_of([twice]) == (2, "2026-03-02")


def test_the_wrapper_reaches_the_script(tmp_path):
    make_tree(tmp_path, {"a.md": NODE_LIVE})
    r = subprocess.run([BASH, str(SCRIPTS / "decision-rules-coverage.sh"), "--tree", str(tmp_path), "--today", LIVE_TODAY],
                       capture_output=True, text=True, timeout=120,
                       env=dict(__import__("os").environ, STORAGE_BACKEND="local"))
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout.strip().splitlines()[-1])["verdict"] == "GO"


def test_skill_step_2_55_gates_the_retire_command():
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("### Step 2.55")
    section = text[start:text.index("\n### ", start + 10)]
    assert "decision-rules-coverage.sh" in section
    assert section.index("decision-rules-coverage.sh") < section.index("decision-rule-retire.sh")
    assert '"verdict": "GO"' in section
