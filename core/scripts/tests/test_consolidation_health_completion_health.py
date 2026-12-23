"""completion_health in consolidation-health.py: the fresh-eyes figure, computed once.

Both fresh-eyes rituals used to compute it by hand, and two passes shipped the raw mean
with the single-goal asp-xw- imports still in (guard-2829). The snapshot now carries it
beside avg_completion, which keeps its old meaning for its three readers.
"""
import importlib.util
import json
import pathlib
import sys

_SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

_spec = importlib.util.spec_from_file_location("consolidation_health_ch", _SCRIPTS / "consolidation-health.py")
ch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ch)


def asp(aid, done, total):
    return {"id": aid, "status": "active", "progress": {"completed_goals": done, "total_goals": total}}


def test_single_goal_imports_are_left_out():
    value, excluded = ch.completion_health([asp("asp-1", 3, 4), asp("asp-xw-a1", 0, 1), asp("asp-xw-a2", 0, 1)])
    assert (value, excluded) == (0.75, 2)


def test_an_import_with_more_than_one_goal_counts():
    value, excluded = ch.completion_health([asp("asp-1", 1, 2), asp("asp-xw-big", 1, 4)])
    assert (value, excluded) == (0.375, 0)


def test_an_import_with_no_goals_is_left_out():
    assert ch.completion_health([asp("asp-xw-empty", 0, 0), asp("asp-2", 1, 1)]) == (1.0, 1)


def test_a_home_aspiration_with_no_goals_still_counts_as_zero():
    assert ch.completion_health([asp("asp-3", 0, 0), asp("asp-4", 1, 1)]) == (0.5, 0)


def test_nothing_left_is_zero_not_a_crash():
    assert ch.completion_health([]) == (0.0, 0)
    assert ch.completion_health([asp("asp-xw-only", 0, 1)]) == (0.0, 1)


def test_missing_progress_reads_as_zero():
    assert ch.completion_health([{"id": "asp-5"}, asp("asp-6", 2, 2)]) == (0.5, 0)


def test_rounded_to_four_places():
    assert ch.completion_health([asp("asp-7", 1, 3)])[0] == 0.3333


def test_journal_measurement_shape_reproduces():
    # 2026-08-06 shape: 27 active, 9 of them single-goal imports at 0.0. With the
    # 18 home aspirations at 0.7537 the raw mean is 0.5025 and the health 0.7537.
    home = [asp(f"asp-{i}", 7537, 10000) for i in range(18)]
    imports = [asp(f"asp-xw-{i}", 0, 1) for i in range(9)]
    raw = sum(ch._completion_ratio(a) for a in home + imports) / 27
    assert round(raw, 4) == 0.5025
    assert ch.completion_health(home + imports) == (0.7537, 9)


def test_snapshot_keeps_avg_completion_and_adds_the_health(monkeypatch, capsys):
    rows = {"world": [asp("asp-1", 3, 4), asp("asp-xw-a", 0, 1)], "agent": [asp("asp-2", 1, 4)]}
    monkeypatch.setenv("MIND_AGENT", "t")
    monkeypatch.setattr(ch, "_load_active", lambda source: rows[source])
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py"])
    assert ch.main() == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["active_count"] == 3
    assert snap["avg_completion"] == round((0.75 + 0.0 + 0.25) / 3, 4)
    assert snap["completion_health"] == 0.5 and snap["completion_health_excluded"] == 1
