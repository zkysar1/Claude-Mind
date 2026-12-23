"""Tests for program-portfolio.py: the cross-agent aspiration portfolio that
/fresh-eyes-program Phase 2.4 used to tally by hand.

Pins:
  1. completion comes from progress.completed_goals / total_goals, never from
     the goals[] array (an elided or partial projection does not move it)
  2. completion_health is the mean over measured aspirations; no progress or a
     zero total is listed as unmeasured and left out of mean and histogram
  3. histogram buckets: below 0.2, 0.2 to 0.8 inclusive, above 0.8
  4. only status "active" aspirations count
  5. sources: by created_by_agent, then created_by, else "unrecorded"; by
     origin through _goal_source.infer, "unmapped" when it does not map
  6. category shares over pending and in-progress goals; goals_omitted makes
     categories_complete false and names the aspiration
  7. unreadable input (missing file, bad JSON, not a list) exits 2 with the
     portfolio UNMEASURED
  8. each row lists its first three open goals (pending, in-progress, blocked)
  9. --source picks the live queue passed to aspirations-read.sh
 10. the wrapper, and both skill steps (fresh-eyes-program 2.4 and
     fresh-eyes-review 2.2) call it instead of tallying by hand

Loaded by file path because the module name carries hyphens.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _bash_helpers import BASH

_SCRIPTS = Path(__file__).resolve().parents[1]
_SCRIPT = _SCRIPTS / "program-portfolio.py"
_spec = importlib.util.spec_from_file_location("program_portfolio", _SCRIPT)
pp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pp)

_SKILLS = _SCRIPTS.parents[1] / ".claude" / "skills"
_SKILL = _SKILLS / "fresh-eyes-program" / "SKILL.md"


def _asp(aid, done=None, total=None, status="active", goals=None, **extra):
    a = {"id": aid, "title": "T " + aid, "priority": "MEDIUM", "status": status,
         "goals": goals or []}
    if total is not None:
        a["progress"] = {"completed_goals": done, "total_goals": total}
    a.update(extra)
    return a


def _g(status, cat):
    return {"id": "g", "status": status, "category": cat}


def test_completion_reads_progress_not_goals():
    # goals[] says nothing is done; progress says 3 of 4. progress wins.
    a = _asp("asp-1", 3, 4, goals=[_g("pending", "x")])
    rep = pp.build([a])
    assert rep["rows"][0]["ratio"] == 0.75
    assert rep["completion_health"] == 0.75
    # an elided summary record keeps the same ratio
    b = _asp("asp-1", 3, 4, goals_omitted=12)
    assert pp.build([b])["completion_health"] == 0.75


def test_unmeasured_kept_out_of_mean_and_histogram():
    rep = pp.build([_asp("asp-1", 1, 2), _asp("asp-2"), _asp("asp-3", 0, 0),
                    _asp("asp-4", True, 3)])
    assert rep["completion_health"] == 0.5
    assert rep["measured"] == 1
    assert rep["unmeasured"] == ["asp-2", "asp-3", "asp-4"]
    assert sum(rep["completion_histogram"].values()) == 1


def test_histogram_bucket_edges():
    rep = pp.build([_asp("a", 1, 10), _asp("b", 2, 10), _asp("c", 8, 10), _asp("d", 9, 10)])
    assert rep["completion_histogram"] == {"below_20": 1, "20_to_80": 2, "above_80": 1}
    assert rep["completion_histogram_share"]["20_to_80"] == 0.5


def test_only_active_aspirations_count():
    rep = pp.build([_asp("a", 1, 2), _asp("b", 2, 2, status="completed"), "junk"])
    assert rep["aspirations"] == 3
    assert rep["active_aspirations"] == 1
    assert [r["id"] for r in rep["rows"]] == ["a"]


def test_sources_by_agent_and_origin():
    rep = pp.build([
        _asp("a", 1, 2, created_by_agent="alpha", origin_signal="user_directive"),
        _asp("b", 1, 2, created_by="bravo", origin_signal="all_blocked: queue empty"),
        _asp("c", 1, 2),
    ])
    assert rep["source_by_agent"] == {"alpha": 1, "bravo": 1, "unrecorded": 1}
    assert rep["source_by_origin"]["user"] == 1
    assert sum(rep["source_by_origin"].values()) == 3
    assert rep["source_by_origin"].get("unmapped", 0) >= 1


def test_category_shares_and_partial_flag():
    rep = pp.build([
        _asp("a", 1, 4, goals=[_g("pending", "x"), _g("in-progress", "x"),
                               _g("completed", "y"), _g("pending", "z")]),
        _asp("b", 0, 3, goals=[_g("pending", None)], goals_omitted=5),
    ])
    assert rep["open_goals"] == 4
    assert rep["category_distribution"]["x"] == {"count": 2, "share": 0.5}
    assert "y" not in rep["category_distribution"]
    assert rep["category_distribution"]["uncategorized"]["count"] == 1
    assert rep["categories_complete"] is False
    assert rep["goals_omitted_in"] == ["b"]


def test_empty_queue():
    rep = pp.build([])
    assert rep["completion_health"] is None
    assert rep["completion_histogram_share"] is None
    assert "none measured" in pp.render(rep)


@pytest.mark.parametrize("content", ["{not json", '{"id": "asp-1"}', None])
def test_unreadable_input_exits_2(tmp_path, capsys, content):
    p = tmp_path / "compact.json"
    if content is not None:
        p.write_text(content, encoding="utf-8")
    assert pp.main(["--path", str(p)]) == 2
    assert "portfolio UNMEASURED" in capsys.readouterr().err


def test_path_json_and_text_output(tmp_path, capsys):
    p = tmp_path / "compact.json"
    p.write_text(json.dumps([_asp("asp-7", 5, 10, created_by_agent="alpha")]), encoding="utf-8")
    assert pp.main(["--path", str(p), "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["completion_health"] == 0.5
    assert pp.main(["--path", str(p)]) == 0
    out = capsys.readouterr().out
    assert "completion_health 0.500 over 1" in out
    assert "asp-7 [MEDIUM] 5/10 (50%) agent=alpha" in out


def test_wrapper_runs_the_script(tmp_path):
    wrapper = _SCRIPTS / "program-portfolio.sh"
    assert os.access(wrapper, os.X_OK)
    p = tmp_path / "compact.json"
    p.write_text(json.dumps([_asp("asp-1", 1, 4)]), encoding="utf-8")
    proc = subprocess.run([BASH, wrapper.as_posix(), "--path", str(p), "--json"],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["completion_health"] == 0.25


def test_skill_step_calls_the_script():
    text = _SKILL.read_text(encoding="utf-8")
    start = text.index("# 2.4 Cross-agent aspiration portfolio")
    step = text[start:text.index("# 2.5 ", start)]
    assert "program-portfolio.sh --json" in step
    assert "Compute:" not in step
    assert "guard-3410" in step


def test_top_goals_first_three_open_in_store_order():
    goals = [_g("completed", "x"), _g("blocked", "x"), _g("pending", "y"),
             _g("skipped", "y"), _g("in-progress", "z"), _g("pending", "z")]
    for i, g in enumerate(goals):
        g["id"], g["title"] = "g-%d" % i, "goal %d" % i
    row = pp.build([_asp("a", 1, 6, goals=goals)])["rows"][0]
    assert [g["id"] for g in row["top_goals"]] == ["g-1", "g-2", "g-4"]
    assert row["top_goals"][0]["status"] == "blocked"
    assert "g-1 blocked: goal 1" in pp.render(pp.build([_asp("a", 1, 6, goals=goals)]))


def test_source_flag_reaches_the_read(monkeypatch):
    seen = {}

    class _P:
        returncode, stdout, stderr = 0, "[]", ""

    def fake_run(argv, **kw):
        seen["argv"] = argv
        return _P()

    monkeypatch.setattr(pp.subprocess, "run", fake_run)
    assert pp.main(["--source", "agent", "--json"]) == 0
    assert seen["argv"][-3:] == ["--source", "agent", "--active-compact"]
    assert pp.main(["--json"]) == 0
    assert seen["argv"][-3:] == ["--source", "world", "--active-compact"]


def test_review_step_calls_the_script():
    text = (_SKILLS / "fresh-eyes-review" / "SKILL.md").read_text(encoding="utf-8")
    start = text.index("# 2.2 Aspiration portfolio")
    step = text[start:text.index("# 2.2b ", start)]
    assert "program-portfolio.sh --json; program-portfolio.sh --source agent --json" in step
    assert "load-aspirations-compact.sh" not in step
