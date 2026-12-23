"""Tests for core/scripts/blocker-pattern-candidates.py (aspirations-all-blocked B6.7 Target 1)."""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "blocker-pattern-candidates.py"


def row(gid, ext=None, typ="resource"):
    ref = {"type": typ}
    if ext is not None:
        ref["external_id"] = ext
    return {"goal_id": gid, "aspiration_id": "asp-1", "title": gid,
            "blocker_ref": ref, "block_reason": "blocker"}


def run(tmp_path, rows, world=(), agent=(), exclusions="", cap=None, blocked_raw=None):
    b = tmp_path / "blocked.json"
    b.write_text(blocked_raw if blocked_raw is not None
                 else json.dumps({"blocked_goals": rows, "blocked_count": len(rows)}))
    a = tmp_path / "asps.json"
    a.write_text(json.dumps({"world": list(world), "agent": list(agent)}))
    cmd = [sys.executable, str(SCRIPT), "--blocked-json", str(b),
           "--aspirations-json", str(a), "--exclusions", exclusions]
    if cap is not None:
        cmd += ["--cap", str(cap)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def test_groups_by_class_prefix_and_gates_singletons(tmp_path):
    out = run(tmp_path, [row("g-1", "studio:a"), row("g-2", "studio:b"),
                         row("g-3", "lonely:x")])
    assert out["patterns"] == {"studio": 2, "lonely": 1}
    assert [c["pattern"] for c in out["candidates"]] == ["studio"]
    assert out["candidates"][0]["goal_ids"] == ["g-1", "g-2"]
    assert out["degraded"] is False


def test_id_without_colon_is_its_own_group(tmp_path):
    out = run(tmp_path, [row("g-1", "whole-id"), row("g-2", "whole-id"),
                         row("g-3", "other-id")])
    assert out["patterns"] == {"whole-id": 2, "other-id": 1}
    assert out["candidates"][0]["pattern"] == "whole-id"


def test_missing_external_id_is_unkeyed_not_grouped_by_type(tmp_path):
    out = run(tmp_path, [row("g-1"), row("g-2"), row("g-3", "a:1")])
    assert out["unkeyed"] == 2
    assert out["patterns"] == {"a": 1}
    assert out["candidates"] == []


def test_covered_pattern_is_skipped(tmp_path):
    asp = {"id": "asp-9", "origin_signal": "blocker_pattern:studio"}
    out = run(tmp_path, [row("g-1", "studio:a"), row("g-2", "studio:b")], agent=[asp])
    assert out["covered"] == ["studio"]
    assert out["candidates"] == []


def test_other_origin_signals_do_not_cover(tmp_path):
    asp = {"id": "asp-9", "origin_signal": "parent_aspiration:studio"}
    out = run(tmp_path, [row("g-1", "studio:a"), row("g-2", "studio:b")], world=[asp])
    assert out["covered"] == []
    assert len(out["candidates"]) == 1


def test_excluded_pattern_is_skipped(tmp_path):
    out = run(tmp_path, [row("g-1", "time-gate:a"), row("g-2", "time-gate:b")],
              exclusions="time-gate,precondition")
    assert out["excluded"] == ["precondition", "time-gate"]
    assert out["candidates"] == []


def test_largest_first_then_name_and_cap(tmp_path):
    rows = ([row("a%d" % i, "aa:%d" % i) for i in range(2)]
            + [row("b%d" % i, "bb:%d" % i) for i in range(4)]
            + [row("c%d" % i, "cc:%d" % i) for i in range(3)]
            + [row("d%d" % i, "dd:%d" % i) for i in range(2)])
    out = run(tmp_path, rows)
    assert [c["pattern"] for c in out["candidates"]] == ["bb", "cc", "aa"]
    out = run(tmp_path, rows, cap=1)
    assert [c["pattern"] for c in out["candidates"]] == ["bb"]


def test_duplicate_goal_rows_count_once(tmp_path):
    out = run(tmp_path, [row("g-1", "s:a"), row("g-1", "s:b")])
    assert out["patterns"] == {"s": 1}
    assert out["candidates"] == []


def test_aspiration_data_matches_the_skill_shape(tmp_path):
    out = run(tmp_path, [row("g-1", "studio:a"), row("g-2", "studio:b")])
    data = out["candidates"][0]["aspiration_data"]
    assert data["title"] == "Unblock: studio (2 goals waiting)"
    assert data["priority"] == "HIGH"
    assert data["origin_signal"] == "blocker_pattern:studio"
    assert data["description"] == ("Blocker pattern: studio. Affected goals: g-1, g-2. "
                                   "Synthesized by MW#5 Target 1 from blocker_ref signal.")
    ev = data["supply_evidence"]
    assert ev["checked"] == ["g-1", "g-2"]
    assert ev["gap"].startswith("No outstanding Unblock covers the studio class; 2 goals")
    assert ev["needle"] == "Those 2 goals become executable once the class is cleared"


def test_unreadable_blocked_list_fails_closed(tmp_path):
    out = run(tmp_path, [], blocked_raw="not json")
    assert out["degraded"] is True
    assert out["read_failed"] == ["blocked"]
    assert out["candidates"] == []


def test_answer_without_list_fails_closed(tmp_path):
    out = run(tmp_path, [], blocked_raw=json.dumps({"by_reason": {}}))
    assert out["degraded"] is True
    assert out["candidates"] == []


def test_bare_list_answer_is_accepted(tmp_path):
    rows = [row("g-1", "s:a"), row("g-2", "s:b")]
    out = run(tmp_path, [], blocked_raw=json.dumps(rows))
    assert out["blocked_count"] == 2
    assert out["candidates"][0]["pattern"] == "s"


def test_wrapper_is_executable_and_execs_the_script():
    sh = SCRIPT.with_suffix(".sh")
    text = sh.read_text()
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/blocker-pattern-candidates.py" "$@"' in text
