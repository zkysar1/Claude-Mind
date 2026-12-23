"""A capability stamp must not leave its goal fenced to one seat ().

A Body that cannot do a goal releases it with a requires_capability stamp. When the
goal's intended_agent names one seat and the stamping runner lacks the token, nothing
else widens the routing, so the goal reads routed-to-agent from one seat and
not-my-lane from the other. stamp_route_widening names that widening; the CLI update
path and the daemon update path both apply it (guard-2980).
"""
import pathlib
import sys

_CORE = pathlib.Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from gates.capability_vocab import stamp_route_widening  # noqa: E402

_ROOT = pathlib.Path(__file__).resolve().parents[3]


def _goal(seat="seat-a"):
    g = {"id": "g-000-01"}
    if seat is not None:
        g["intended_agent"] = seat
    return g


def test_routed_goal_stamped_from_a_runner_without_the_token_is_widened():
    out = stamp_route_widening(_goal("seat-a"), ["device-a"], runner_caps=set())
    assert out is not None
    assert out["missing"] == ["device-a"]
    assert out["was"] == "seat-a"
    assert "guard-2980" in out["message"] and "'either'" in out["message"]


def test_runner_that_provides_the_token_changes_nothing():
    assert stamp_route_widening(_goal("seat-a"), ["device-a"], runner_caps={"device-a"}) is None


def test_goal_already_routed_either_changes_nothing():
    assert stamp_route_widening(_goal("either"), ["device-a"], runner_caps=set()) is None


def test_goal_with_no_intended_agent_changes_nothing():
    assert stamp_route_widening(_goal(None), ["device-a"], runner_caps=set()) is None
    assert stamp_route_widening(_goal(""), ["device-a"], runner_caps=set()) is None


def test_partial_supply_names_only_the_missing_tokens():
    out = stamp_route_widening(_goal(), ["device-a", "device-b"], runner_caps={"device-a"})
    assert out is not None and out["missing"] == ["device-b"]


def test_json_text_list_is_read_like_the_list():
    out = stamp_route_widening(_goal(), '["device-a"]', runner_caps=set())
    assert out is not None and out["missing"] == ["device-a"]


def test_unreadable_value_or_goal_is_fail_open():
    assert stamp_route_widening(_goal(), 7, runner_caps=set()) is None
    assert stamp_route_widening(_goal(), [], runner_caps=set()) is None
    assert stamp_route_widening("not-a-goal", ["device-a"], runner_caps=set()) is None


def test_both_update_paths_apply_the_widening():
    """Wiring control: the helper is inert unless each write site calls it and sets either."""
    for rel in ("core/scripts/aspirations.py", "mind_api/src/endpoints/aspirations_write.py"):
        text = (_ROOT / rel).read_text(encoding="utf-8")
        assert "stamp_route_widening" in text, rel
        assert 'goal["intended_agent"] = "either"' in text, rel
