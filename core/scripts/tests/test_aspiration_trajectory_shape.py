"""Trajectory shape classification (reflect-on-self Step 3).

The skill used to ask the model to sort each aspiration's learning curve into
front-loaded / back-loaded / uniform / spike-and-plateau by eye and then judge
which shape yields most. The script now classifies the settled per-goal yield
series and groups aspirations by shape, so two passes over the same data agree.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "aspiration-trajectory.py"
_SPEC = importlib.util.spec_from_file_location("aspiration_trajectory_shape", SCRIPT)
at = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(at)


def _s(*ys):
    return [{"total_artifacts": y} for y in ys]


def _shape(*ys):
    return at.classify_trajectory_shape(_s(*ys))["shape"]


def test_too_few_goals_has_no_shape():
    out = at.classify_trajectory_shape(_s(5, 1, 0))
    assert out["shape"] is None and out["goals"] == 3


def test_front_loaded():
    assert _shape(6, 5, 1, 0) == "front-loaded"


def test_back_loaded():
    assert _shape(1, 1, 4, 6) == "back-loaded"


def test_uniform():
    assert _shape(2, 3, 3, 2) == "uniform"


def test_spike_and_plateau_needs_two_yielding_goals():
    assert _shape(4, 0, 0, 3, 0, 0) == "spike-and-plateau"
    # one yielding goal among zeros is an edge-loaded curve, not spikes
    assert _shape(5, 0, 0, 0) == "front-loaded"


def test_no_learning_and_middle_only():
    assert _shape(0, 0, 0, 0) == "no-learning"
    assert _shape(0, 0, 7, 0, 0) == "spike-and-plateau"


def test_odd_middle_goal_left_out_of_halves():
    out = at.classify_trajectory_shape(_s(3, 3, 100, 1, 1))
    assert out["first_half_share"] == 0.75 and out["shape"] == "front-loaded"


def test_missing_or_none_yield_counts_as_zero():
    assert _shape(None, None, 0, 0) == "no-learning"


def _traj(shape, yields, pending=0):
    goals = [{"total_artifacts": y, "credit_pending": False} for y in yields]
    goals += [{"total_artifacts": 0, "credit_pending": True}] * pending
    return {"trajectory_shape": {"shape": shape}, "goals": goals}


def test_summarize_picks_best_learning_shape():
    out = at.summarize_shapes({
        "asp-1": _traj("front-loaded", [6, 2, 0, 0]),   # 2.0
        "asp-2": _traj("front-loaded", [4, 0, 0, 0]),   # 1.0
        "asp-3": _traj("uniform", [3, 3, 3, 3], pending=2),  # pending excluded: 3.0
        "asp-4": _traj("no-learning", [0, 0, 0, 0]),
        "asp-5": {"error": "not found"},
    })
    assert out["by_shape"]["front-loaded"] == {"aspirations": ["asp-1", "asp-2"],
                                               "mean_yield_per_goal": 1.5}
    assert out["by_shape"]["uniform"]["mean_yield_per_goal"] == 3.0
    assert out["best_shape"] == "uniform" and out["sample_size"] == 1


def test_summarize_needs_two_learning_shapes():
    out = at.summarize_shapes({"a": _traj("uniform", [1, 1, 1, 1]),
                               "b": _traj("no-learning", [0, 0, 0, 0])})
    assert out["best_shape"] is None and out["sample_size"] == 0


def test_summarize_tie_breaks_by_name():
    out = at.summarize_shapes({"a": _traj("uniform", [2, 2, 2, 2]),
                               "b": _traj("back-loaded", [0, 0, 4, 4])})
    assert out["best_shape"] == "back-loaded"


def test_with_shapes_cli_wraps_keyed_output(monkeypatch, capsys):
    monkeypatch.setattr(at, "load_shared_data", lambda: {})
    monkeypatch.setattr(at, "build_trajectory",
                        lambda a, shared=None: _traj("uniform" if a == "x" else "front-loaded", [2, 2, 2, 2]))
    monkeypatch.setattr(sys, "argv", ["aspiration-trajectory.py", "--with-shapes", "x", "y"])
    at.main()
    out = json.loads(capsys.readouterr().out)
    assert set(out["trajectories"]) == {"x", "y"}
    assert set(out["shapes"]["by_shape"]) == {"uniform", "front-loaded"}


def test_skill_reads_the_script_shapes():
    text = (ROOT / ".claude/skills/reflect-on-self/SKILL.md").read_text(encoding="utf-8")
    assert "aspiration-trajectory.sh --with-shapes" in text
    assert "out.shapes.best_shape" in text
    assert "Classify trajectories as:" not in text
