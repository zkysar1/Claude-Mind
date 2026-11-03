"""gates.paid_probe -- guard-7798 as a gate (, outcome 3).

guard-7798: a gate that reaches a paid or rate-limited service must carry a result cache, because the
selector evaluates preconditions and fire_when on every pass. These tests keep three populations apart,
because collapsing any pair defeats the gate:

  registered + no usable cache  -> REFUSE   the population the incident came from
  registered + cache >= floor   -> ALLOW    the fix has to be accepted, or the gate is a wall
  not registered                -> ALLOW    LOAD-BEARING NEGATIVE: the gate is not "every command_succeeds"

Commands and services here are fictional ("acme-billing-probe.sh"); what is really paid is the world's
registry, and core ships none.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from gates import paid_probe as pp  # noqa: E402

CMD = "bash world/scripts/acme-billing-probe.sh --days 3"
OTHER = "bash core/scripts/plain-local-check.sh"

REGISTRY = [{"id": "acme-billing", "regex": r"acme-billing-probe\.sh", "min_ttl_minutes": 60,
             "reason": "billed per request", "evidence": "g-000-01"}]
PATTERNS, _ = pp.parse_patterns(REGISTRY)


@pytest.fixture(autouse=True)
def _no_gate_firings(monkeypatch):
    """Keep evaluate()/introduced() out of the production firings store whichever module the session collected.

    _gate_log is silent under pytest, but test_candidate_transition_gate.py sets GATE_LOG_ALLOW_PYTEST=1 at
    import, which lifts that for every test collected in the same session, and these calls would then log
    into the production META_DIR."""
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)


def pc(command=CMD, ptype="command_succeeds", **extra):
    return {"id": "pc-x", "type": ptype, "command": command, **extra}


def goal(preconditions=None, fire_when=None, checks=None, gid="g-999-01"):
    g = {"id": gid, "verification": {"outcomes": ["x"], "checks": checks or [],
                                     "preconditions": preconditions or []}}
    if fire_when is not None:
        g["fire_when"] = fire_when
    return g


def verdict(g, patterns=PATTERNS):
    return pp.evaluate(g, patterns=patterns)


# -- the refusal: a registered command with no usable cache ------------------

def test_uncached_registered_precondition_is_refused():
    r = verdict(goal([pc()]))
    assert r["would_block"] is True
    (v,) = r["violations"]
    assert (v["where"], v["index"], v["pattern"], v["ttl_state"]) == ("preconditions", 0, "acme-billing", "missing")
    # the refusal is a template for the fix: it names the pattern, the command and the number to type
    assert "acme-billing" in r["message"] and "acme-billing-probe.sh" in r["message"]
    assert '"cache_ttl_minutes": 60' in r["message"]
    assert "no waiver" in r["message"]


def test_uncached_registered_fire_when_is_refused():
    r = verdict(goal(fire_when=pc()))
    assert r["would_block"] is True
    assert r["violations"][0]["where"] == "fire_when" and r["violations"][0]["index"] is None


@pytest.mark.parametrize("ttl", [60, 61, 720, 60.0, "60", "90.5"])
def test_a_cache_at_or_above_the_floor_is_accepted(ttl):
    assert verdict(goal([pc(cache_ttl_minutes=ttl)]))["would_block"] is False
    assert verdict(goal(fire_when=pc(cache_ttl_minutes=ttl)))["would_block"] is False


@pytest.mark.parametrize("ttl,state", [
    (0, "ok"), (1, "ok"), (59, "ok"), (59.99, "ok"),            # below the floor: 1 minute is not a waiver
    (-1, "invalid"), (True, "invalid"), (False, "invalid"),
    ("soon", "invalid"), (float("nan"), "invalid"), (float("inf"), "invalid"),
    ([], "invalid"), ({}, "invalid"),
])
def test_a_cache_below_the_floor_or_unusable_is_refused(ttl, state):
    r = verdict(goal([pc(cache_ttl_minutes=ttl)]))
    assert r["would_block"] is True
    assert r["violations"][0]["ttl_state"] == state


# -- the negatives: what the gate must NOT touch ------------------------------

def test_an_unregistered_command_is_never_judged():
    assert verdict(goal([pc(OTHER)]))["would_block"] is False
    assert verdict(goal(fire_when=pc(OTHER)))["would_block"] is False


@pytest.mark.parametrize("patterns", [[], None])
def test_an_empty_registry_is_inert(patterns, tmp_path, monkeypatch):
    if patterns is None:  # the real loader, over a world that has no registry file
        (tmp_path / "config").mkdir()
        monkeypatch.setenv("MIND_WORLD", str(tmp_path))
        r = pp.evaluate(goal([pc()]))
    else:
        r = pp.evaluate(goal([pc()]), patterns=patterns)
    assert r["would_block"] is False and r["warning"] is None


def test_verification_checks_are_out_of_scope():
    """A check runs once per close and the evaluator reads no memo for it (command_cache=False)."""
    r = verdict(goal(checks=[{"type": "command_succeeds", "command": CMD}]))
    assert r["would_block"] is False


def test_other_predicate_types_naming_the_script_are_ignored():
    r = verdict(goal([{"id": "pc-f", "type": "file_check", "path": "world/scripts/acme-billing-probe.sh",
                       "condition": "exists"}]))
    assert r["would_block"] is False


def test_a_gate_with_no_command_is_not_this_gates_business():
    assert verdict(goal([{"id": "pc-n", "type": "command_succeeds"}]))["would_block"] is False
    assert verdict(goal([{"id": "pc-n", "type": "command_succeeds", "command": 7}]))["would_block"] is False


@pytest.mark.parametrize("shape", [None, {}, {"verification": None}, {"verification": []},
                                   {"verification": {"preconditions": None}},
                                   {"verification": {"preconditions": ["a string precondition", 3, None]}},
                                   {"fire_when": "not a dict"}, "not a goal"])
def test_a_goal_without_structured_gates_never_raises(shape):
    assert verdict(shape)["would_block"] is False


# -- metric_threshold has no cache: a registered command can never be made safe there ---

def test_a_registered_command_in_metric_threshold_is_refused_even_with_a_ttl():
    r = verdict(goal([pc(ptype="metric_threshold", min=1, cache_ttl_minutes=720)]))
    assert r["would_block"] is True
    assert r["violations"][0]["ttl_state"] == "uncacheable"
    assert "no result cache" in r["message"] and "command_succeeds" in r["message"]
    assert '"cache_ttl_minutes": 60' in r["message"], "the refusal must name the number to type"


def test_an_unregistered_metric_threshold_is_allowed():
    assert verdict(goal([pc(OTHER, ptype="metric_threshold", min=1)]))["would_block"] is False


# -- listing ------------------------------------------------------------------

def test_every_offender_is_listed_with_its_own_index():
    r = verdict(goal([pc(cache_ttl_minutes=60), pc(), pc(cache_ttl_minutes=5)], fire_when=pc()))
    assert [(v["where"], v["index"]) for v in r["violations"]] == [
        ("preconditions", 1), ("preconditions", 2), ("fire_when", None)]
    assert r["message"].startswith("Goal g-999-01: 3 selector gate(s)")


def test_overlapping_patterns_take_the_highest_floor():
    patterns, _ = pp.parse_patterns([
        {"id": "low", "regex": "acme", "min_ttl_minutes": 5},
        {"id": "high", "regex": "billing", "min_ttl_minutes": 240}])
    r = pp.evaluate(goal([pc(cache_ttl_minutes=100)]), patterns=patterns)
    assert r["would_block"] is True and r["violations"][0]["pattern"] == "high"
    assert pp.evaluate(goal([pc(cache_ttl_minutes=240)]), patterns=patterns)["would_block"] is False


# -- the registry ----------------------------------------------------------------

@pytest.mark.parametrize("entry,why", [
    ("just a string", "not a mapping"),
    ({"regex": "x"}, "missing id"),
    ({"id": "  ", "regex": "x"}, "missing id"),
    ({"id": "a"}, "missing regex"),
    ({"id": "a", "regex": ""}, "missing regex"),
    ({"id": "a", "regex": "("}, "regex does not compile"),
    ({"id": "a", "regex": "x", "min_ttl_minutes": 0}, "min_ttl_minutes"),
    ({"id": "a", "regex": "x", "min_ttl_minutes": "soon"}, "min_ttl_minutes"),
    ({"id": "a", "regex": "x", "min_ttl_minutes": True}, "min_ttl_minutes"),
    ({"id": "a", "regex": "x", "min_ttl_minutes": -5}, "min_ttl_minutes"),
])
def test_a_broken_registry_entry_is_skipped_and_named_without_taking_the_rest_down(entry, why):
    good = {"id": "good", "regex": "acme", "min_ttl_minutes": 10}
    patterns, problems = pp.parse_patterns([entry, good])
    assert [p["id"] for p in patterns] == ["good"]
    assert len(problems) == 1 and why in problems[0]


@pytest.mark.parametrize("raw", ["oops", {"id": "a"}, 5])
def test_a_registry_that_is_not_a_list_is_inert_and_says_so(raw):
    patterns, problems = pp.parse_patterns(raw)
    assert patterns == [] and "must be a list" in problems[0]


def test_the_default_floor_is_any_positive_cache():
    patterns, _ = pp.parse_patterns([{"id": "a", "regex": "acme"}])
    assert patterns[0]["min_ttl_minutes"] == 1.0
    assert pp.evaluate(goal([pc(cache_ttl_minutes=1)]), patterns=patterns)["would_block"] is False
    assert pp.evaluate(goal([pc(cache_ttl_minutes=0)]), patterns=patterns)["would_block"] is True


def _world(tmp_path, body):
    world = tmp_path / "world"
    (world / "config").mkdir(parents=True)
    if body is not None:
        (world / "config" / "paid-probe-patterns.yaml").write_text(body, encoding="utf-8")
    return world


def test_the_registry_is_read_from_the_world_overlay_and_a_hot_edit_is_picked_up(tmp_path, monkeypatch):
    world = _world(tmp_path, "patterns:\n  - id: acme\n    regex: 'acme-billing-probe'\n    min_ttl_minutes: 30\n")
    monkeypatch.setenv("MIND_WORLD", str(world))
    r = pp.evaluate(goal([pc()]))
    assert r["would_block"] is True and r["violations"][0]["floor"] == 30

    # edit the file in place: a daemon-read overlay must not behave like code ()
    reg = world / "config" / "paid-probe-patterns.yaml"
    reg.write_text("patterns:\n  - id: acme\n    regex: 'acme-billing-probe'\n    min_ttl_minutes: 500\n",
                   encoding="utf-8")
    st = reg.stat()
    import os
    os.utime(reg, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert pp.evaluate(goal([pc(cache_ttl_minutes=100)]))["violations"][0]["floor"] == 500

    reg.unlink()  # deleting the file makes the gate inert again
    assert pp.evaluate(goal([pc()]))["would_block"] is False


def test_a_malformed_registry_file_is_inert_and_never_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("MIND_WORLD", str(_world(tmp_path, "patterns: [\n  - id: a\n")))
    r = pp.evaluate(goal([pc()]))
    assert r["would_block"] is False


def test_a_skipped_registry_entry_surfaces_as_a_warning_not_as_clean(tmp_path, monkeypatch):
    body = ("patterns:\n  - id: acme\n    regex: 'acme-billing-probe'\n    min_ttl_minutes: 30\n"
            "  - id: broken\n    regex: '('\n")
    monkeypatch.setenv("MIND_WORLD", str(_world(tmp_path, body)))
    r = pp.evaluate(goal([pc()]))
    assert r["would_block"] is True                       # the good entry still enforces
    assert "broken" in r["warning"] and "does not compile" in r["warning"]


# -- floor_minutes: the evaluator's seam -------------------------------------------

def test_floor_minutes_returns_the_registry_floor_or_zero():
    assert pp.floor_minutes(CMD, PATTERNS) == 60.0
    assert pp.floor_minutes(OTHER, PATTERNS) == 0.0
    assert pp.floor_minutes(CMD, []) == 0.0


@pytest.mark.parametrize("command", [None, "", 7, ["bash"], b"bytes"])
def test_floor_minutes_ignores_a_command_that_is_not_a_string(command):
    assert pp.floor_minutes(command, PATTERNS) == 0.0


def test_floor_minutes_fails_open_on_a_registry_fault(monkeypatch):
    broken = [{"id": "a", "regex": None, "min_ttl_minutes": 5}]
    assert pp.floor_minutes(CMD, broken) == 0.0
    monkeypatch.setattr(pp, "load_patterns", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert pp.floor_minutes(CMD) == 0.0


# -- the edit seam: INTRODUCED-only, never retroactive ----------------------------------

def edit(stored, fragment, patterns=PATTERNS):
    return pp.introduced(stored, fragment, patterns=patterns)


def test_an_edit_that_adds_an_uncached_registered_entry_is_refused():
    r = edit(goal(), {"verification": {"preconditions": [pc()]}})
    assert r["would_block"] is True
    assert "edit refused: it introduces 1 new uncached entry" in r["message"]


def test_an_edit_that_adds_a_cached_entry_is_accepted():
    assert edit(goal(), {"verification": {"preconditions": [pc(cache_ttl_minutes=60)]}})["would_block"] is False


def test_an_edit_that_strips_the_cache_from_a_good_entry_is_refused():
    stored = goal([pc(cache_ttl_minutes=60)])
    assert edit(stored, {"verification": {"preconditions": [pc()]}})["would_block"] is True


def test_a_legacy_offender_does_not_block_an_unrelated_verification_write():
    """The release/defer path writes the WHOLE verification object. A goal that already holds an uncached
    entry must still take it, or this gate wedges the very writes that park work (retroactive wedge)."""
    stored = goal([pc()])
    after_time = {"id": "pc-wait", "type": "after_time", "anchor": "2026-11-01T00:00:00", "delay_seconds": 3600}
    new = {"verification": {"outcomes": ["x"], "preconditions": [after_time, pc()]}}  # offender kept, reordered
    assert edit(stored, new)["would_block"] is False


def test_only_the_new_offender_is_named_when_a_legacy_one_stays():
    stored = goal([pc()])
    other = pc("bash world/scripts/acme-billing-probe.sh --other-flag")
    r = edit(stored, {"verification": {"preconditions": [pc(), other]}})
    assert r["would_block"] is True and [v["command"] for v in r["violations"]] == [other["command"]]


def test_a_fire_when_edit_is_judged_the_same_way():
    assert edit(goal(), {"fire_when": pc()})["would_block"] is True
    assert edit(goal(), {"fire_when": pc(cache_ttl_minutes=60)})["would_block"] is False
    assert edit(goal(fire_when=pc()), {"fire_when": pc()})["would_block"] is False   # legacy, unchanged
    assert edit(goal(fire_when=pc()), {"fire_when": None})["would_block"] is False   # clearing is always fine


def test_two_new_offenders_are_counted_in_the_message():
    r = edit(goal(), {"verification": {"preconditions": [pc(), pc("bash world/scripts/acme-billing-probe.sh -x")]}})
    assert "introduces 2 new uncached entries" in r["message"]


def test_an_edit_with_an_empty_registry_is_inert():
    assert edit(goal(), {"verification": {"preconditions": [pc()]}}, patterns=[])["would_block"] is False


# -- the gate's own faults fail OPEN and LOUD ----------------------------------------------

def test_an_absurd_ttl_is_unusable_and_never_raises():
    assert pp.ttl_minutes(10 ** 400) == ("invalid", None)   # float() of a 400-digit int overflows
    r = verdict(goal([pc(cache_ttl_minutes=10 ** 400)]))
    assert r["would_block"] is True and r["violations"][0]["ttl_state"] == "invalid"


def test_an_internal_fault_fails_open_and_says_the_write_was_not_checked(monkeypatch):
    """A refusal blocks work, so the gate's own dependency failure must not (guard-142), and must not read
    as a clean pass either (guard-3737)."""
    seen = []
    monkeypatch.setattr(pp, "_log", lambda decision, *a, **k: seen.append(decision))
    monkeypatch.setattr(pp, "scan", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    for result in (pp.evaluate(goal([pc()]), patterns=PATTERNS),
                   pp.introduced(goal(), {"verification": {"preconditions": [pc()]}}, patterns=PATTERNS)):
        assert result["would_block"] is False and result["violations"] == []
        assert "RuntimeError" in result["warning"] and "NOT checked" in result["warning"]
    assert seen == ["fail_open", "fail_open"]


# -- telemetry: the decision taxonomy the retirement evaluator reads ----------------

def test_gate_decisions_follow_the_taxonomy(monkeypatch):
    seen = []
    monkeypatch.setattr(pp, "_log", lambda decision, *a, **k: seen.append(decision))
    verdict(goal([pc()]))                              # registered, no cache
    verdict(goal([pc(cache_ttl_minutes=60)]))          # registered, satisfied
    verdict(goal([pc(OTHER)]))                         # not registered
    assert seen == ["block", "pass", "noop"]


# -- the TTL parser must agree with the evaluator it mirrors ----------------------------

@pytest.mark.parametrize("raw", [None, 0, 0.0, 1, 59.5, 720, "60", "abc", "", True, False, -1, -0.5,
                                 float("nan"), float("inf"), float("-inf"), [], {}, [5]])
def test_ttl_classification_agrees_with_predicate(raw, tmp_path, monkeypatch):
    import predicate
    agent_root = tmp_path / "agents" / "testag"
    (agent_root / "session").mkdir(parents=True)
    monkeypatch.setenv("MIND_AGENT", "testag")
    monkeypatch.setenv("MIND_WORLD", str(_world(tmp_path, None)))           # empty registry
    monkeypatch.setattr(predicate, "_agent_dir", lambda name: agent_root)
    monkeypatch.setattr(predicate.subprocess, "run",
                        lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=b"", stderr=b""))
    p = {"id": "pc-x", "type": "command_succeeds", "command": "bash core/scripts/widget-probe.sh"}
    if raw is not None:
        p["cache_ttl_minutes"] = raw
    evaluator_rejects = "invalid cache_ttl_minutes" in (predicate.evaluate(p).reason or "")
    assert (pp.ttl_minutes(raw)[0] == "invalid") == evaluator_rejects
