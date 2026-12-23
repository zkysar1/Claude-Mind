"""Pins for depth-estimate.py, the code behind aspirations-execute Phase 3.95.

Each pin restates one line of the tier rule in the script's docstring, so the
script and the skill's Phase 3.95 cannot drift apart silently.
"""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

SCRIPTS = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("depth_estimate", SCRIPTS / "depth-estimate.py")
de = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(de)


def _tier(**goal):
    return de.estimate(goal)["estimated_depth"]


# --- rule 1: a recurring goal repeats its last close -----------------------
def test_recurring_goal_takes_its_last_outcome_class():
    assert _tier(recurring=True, outcome_class="deep", title="Reflect and journal") == "deep"
    assert _tier(recurring=True, outcome_class="standard", title="Sweep") == "standard"


def test_routine_spark_counts_as_routine():
    assert _tier(recurring=True, outcome_class="routine_spark", title="Sweep") == "routine"


def test_last_class_beats_the_keyword_rule_for_recurring_goals():
    # The history is the better evidence: a recurring research sweep that has
    # closed routine stays routine.
    assert _tier(recurring=True, outcome_class="routine", title="Research inbox sweep") == "routine"


def test_an_unknown_outcome_class_falls_through_to_the_rule():
    assert _tier(recurring=True, outcome_class="weird", title="Sweep") == "routine"


# --- rule 2: research, design, investigate, or more than two checks --------
def test_research_design_and_investigate_goals_are_deep():
    assert _tier(title="Investigate: stale cache on the sync path") == "deep"
    assert _tier(title="Design the retry ledger") == "deep"
    assert _tier(title="Tidy configs", category="research") == "deep"


def test_more_than_two_checks_is_deep_and_two_is_not():
    three = {"checks": ["a", "b", "c"]}
    two = {"checks": ["a", "b"]}
    assert _tier(title="Add a flag", verification=three) == "deep"
    assert _tier(title="Add a flag", verification=two) == "standard"


# --- rules 3 and 4 ---------------------------------------------------------
def test_recurring_without_history_is_routine():
    assert _tier(recurring=True, title="Refresh the cost snapshot") == "routine"


def test_one_off_goal_is_standard():
    assert _tier(title="Add a flag to the wrapper") == "standard"


def test_seconds_are_the_tier_midpoints():
    assert de.estimate({"title": "x"})["estimated_seconds"] == 360
    assert de.estimate({"title": "x", "recurring": True})["estimated_seconds"] == 75
    assert de.estimate({"title": "Investigate x"})["estimated_seconds"] == 2100


def test_malformed_fields_do_not_raise():
    assert _tier(title=None, category=None, verification="none") == "standard"
    assert _tier(verification={"checks": "not a list"}) == "standard"


# --- the wrapper -----------------------------------------------------------
def _run(stdin):
    env = dict(os.environ, MIND_AGENT=os.environ.get("MIND_AGENT", "t"))
    return subprocess.run([BASH, (SCRIPTS / "depth-estimate.sh").as_posix()], input=stdin,
                          capture_output=True, text=True, env=env, timeout=30)


def test_wrapper_prints_the_estimate_json():
    r = _run(json.dumps({"recurring": True, "outcome_class": "deep", "title": "Reflect"}))
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"estimated_depth": "deep", "estimated_seconds": 2100,
                                    "basis": "recurring: last outcome_class"}


def test_wrapper_refuses_input_that_is_not_an_object():
    assert _run("[1, 2]").returncode == 2
    assert _run("not json").returncode == 2
