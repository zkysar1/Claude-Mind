"""test_goal_selector_malformed_goal.py — one bad goal record costs one warning, not the
fleet's selection (2026-08-29).

Measured on coach (zc-03): a Body rewrote asp-002's ``goals`` as ``{"goal_id", "status"}``
stubs (no ``id``), and every ``goal-selector.sh select`` on the fleet died on
``KeyError: 'id'`` while building the cross-aspiration dependency sets — five Bodies
unable to pick a goal because of one malformed record. The daemon now refuses such a
write (test_runtime_aspirations_update.py::TestGoalsFieldGuard); this pins the reader
side: the three identical id-set loops are one builder, ``global_goal_id_sets``, which
skips a record without an id and warns once.

The second half pins the same rule for a wrong VALUE in a record that has its id
(2026-12-24): "24h" in ``interval_hours``, a list in ``category``, null in an aspiration's
``cooldown_days``. The daemon stores such values, and each ended ``select`` or ``blocked``
for every agent. ``readable_queue`` reads them as not set, or as text where "not set" would
free a goal that is held.

Harness mirrors test_goal_selector_completability.py: capture/restore MIND_AGENT
around the module import; call the builder directly. The cases that name a command run the
real one, on a queue file in a home of its own.
"""
from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "bravo")

gs = importlib.import_module("goal-selector")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


def _asp(asp_id, goals, status="active"):
    return {"id": asp_id, "status": status, "goals": goals}


def test_well_formed_goals_build_the_done_and_live_sets():
    done, live = gs.global_goal_id_sets([
        _asp("asp-001", [
            {"id": "g-001-01", "status": "completed"},
            {"id": "g-001-02", "status": "pending"},
            {"id": "g-001-03", "status": "decomposed"},
            {"id": "g-001-04", "status": "skipped"},
        ]),
        _asp("asp-002", [{"id": "g-002-01", "status": "in-progress"}]),
        _asp("asp-009", [{"id": "g-009-01", "status": "pending"}], status="retired"),
    ])
    assert done == {"g-001-01", "g-001-03"}
    assert live == {"g-001-02", "g-002-01"}  # the retired aspiration contributes nothing


def test_a_record_without_an_id_is_skipped_with_one_warning(capsys):
    gs._MALFORMED_GOALS_WARNED.clear()
    stubs = [
        {"id": "g-002-01", "title": "real", "status": "completed"},
        {"goal_id": "g-002-02", "status": "completed"},  # the measured shape
        {"goal_id": "g-002-03", "status": "pending"},
        "g-002-04",  # a bare string ref (legacy shape)
        {"id": "", "status": "pending"},
    ]
    done, live = gs.global_goal_id_sets([_asp("asp-002", stubs)])
    assert done == {"g-002-01"}
    assert live == set()
    err = capsys.readouterr().err
    assert err.count("[goal-selector] WARN") == 4
    assert "asp-002" in err and "goal_id" in err and "string ref" in err
    # Warned once per record: a second build of the same records is silent.
    gs.global_goal_id_sets([_asp("asp-002", stubs)])
    assert capsys.readouterr().err == ""


def test_collect_candidates_skips_a_string_ref_and_an_id_less_stub(capsys):
    """Back-port of a downstream Body's own patch (2026-08-28, 'skip string-ref goals in raw
    JSONL'): a string ref used to raise AttributeError in collect_candidates, and a PENDING
    stub without an id would have become a candidate with goal_id None."""
    gs._MALFORMED_GOALS_WARNED.clear()
    asp = _asp("asp-007", [
        "g-007-01",
        {"goal_id": "g-007-02", "status": "pending"},
        {"id": "g-007-03", "title": "the real one", "status": "pending",
         "participants": ["agent"]},
    ])
    candidates = gs.collect_candidates([asp])
    assert [c["goal"]["id"] for c in candidates] == ["g-007-03"]
    err = capsys.readouterr().err
    assert err.count("[goal-selector] WARN") == 2


def test_census_effective_counts_ignores_a_non_record():
    census = importlib.import_module("_goal_census")
    asp = _asp("asp-008", [
        "g-008-01",
        {"id": "g-008-02", "title": "done", "status": "completed"},
        {"id": "g-008-03", "title": "open", "status": "pending"},
    ])
    total, completed = census.effective_counts(asp)
    assert (total, completed) == (2, 1)


def test_goal_record_id_never_raises():
    assert gs.goal_record_id({"id": "asp-x"}, {"id": "g-001-01"}) == "g-001-01"
    assert gs.goal_record_id({"id": "asp-x"}, {"goal_id": "g-001-01"}) is None
    assert gs.goal_record_id({"id": "asp-x"}, "g-001-01") is None
    assert gs.goal_record_id({"id": "asp-x"}, None) is None
    assert gs.goal_record_id(None, {"id": 7}) is None


# --- one wrong value in a record that has its id ------------------------------------------

def _goal(gid, **fields):
    return {"id": gid, "title": "Paint the fence at " + gid, "status": "pending", "priority": "MEDIUM",
            "category": "yard", "participants": ["agent"], **fields}


# field, the value as it is stored, the value the ranking reads (None: the field is not set)
_WRONG = [
    ("blocked_by", [{"id": "g-001-09"}], ["{'id': 'g-001-09'}"]),
    ("cadence_fallback_days", "soon", None),
    ("cadence_signal", ["hourly"], None),
    ("category", ["yard"], None),
    ("defer_reason", {"why": "rain"}, "{'why': 'rain'}"),
    ("handoff_to", ["bravo"], "['bravo']"),
    ("hypothesis_id", ["2026-12-24_rain"], None),
    ("interval_hours", "24h", None),
    ("participants", [{"name": "agent"}], ["{'name': 'agent'}"]),
    ("priority", ["HIGH"], None),
    ("remind_days", ["7"], None),
    ("skill", 7, None),
    ("status", ["pending"], "['pending']"),
    ("verification", ["the fence is green"], None),
    ("work_class", ["upkeep"], None),
]
_FIELDS = [w[0] for w in _WRONG]


@pytest.fixture()
def fresh_warnings(capsys):
    gs._MALFORMED_GOALS_WARNED.clear()
    yield capsys
    gs._MALFORMED_GOALS_WARNED.clear()


@pytest.mark.parametrize("field,stored,read", _WRONG, ids=_FIELDS)
def test_a_wrong_value_reads_as_not_set_or_as_text(fresh_warnings, field, stored, read):
    for _ in range(2):  # the all-blocked retry reads the queue a second time
        goal = _goal("g-001-01", **{field: copy.deepcopy(stored)})
        assert gs.readable_queue([_asp("asp-001", [goal])])[0]["goals"][0].get(field) == read
    err = fresh_warnings.readouterr().err
    assert err.count("[goal-selector] WARN") == 1, err
    assert f"g-001-01 holds {stored!r} in {field}" in err


@pytest.mark.parametrize("field", ["cadence_fallback_days", "interval_hours", "remind_days"])
def test_a_number_kept_as_text_reads_as_that_number(fresh_warnings, field):
    """The fallback days are read through float() further down, so "2" there has always worked.
    A whole number that no float can hold raised there, so it reads as not set."""
    spelt, endless = gs.readable_queue([_asp("asp-001", [
        _goal("g-001-01", **{field: "2.5"}), _goal("g-001-02", **{field: 10 ** 400})])])[0]["goals"]
    assert spelt[field] == 2.5 and field not in endless
    assert f"holds '2.5' in {field}, which the ranking cannot use, so it reads as 2.5." in fresh_warnings.readouterr().err


def test_a_sound_queue_comes_back_as_it_was_and_in_silence(fresh_warnings):
    """Every field that is looked at, each in a shape that writers store, null and a list
    kept as text included."""
    sound = [_asp("asp-001", [
        _goal("g-001-01", blocked_by=["g-001-02"], cadence_signal="hourly", interval_hours=0.2,
              hypothesis_id="2026-12-24_rain", skill="/tree read", handoff_to="bravo",
              defer_reason="precondition_unmet: dry", work_class="upkeep", tags=["fence"],
              verification={"outcomes": ["green"], "checks": [], "preconditions": []}),
        _goal("g-001-02", blocked_by=None, interval_hours=None, skill=None, verification=None),
        _goal("g-001-03", participants='["agent"]', blocked_by="", tags="fence", interval_hours=24),
    ]), {"id": "2026-12-24_rain", "status": "active"}]  # a pipeline record has no goals
    assert gs.readable_queue(copy.deepcopy(sound)) == sound
    assert fresh_warnings.readouterr().err == ""


def _rows(home, cmd):
    """({goal id: row} in the command's order, its stderr)."""
    from _hermetic_env import hermetic_env

    env = hermetic_env()
    env.update({"MIND_WORLD": str(home / "world"), "MIND_META": str(home / "meta"), "MIND_AGENT": "alpha",
                "MIND_AGENT_DIR": str(home / "agent"), "STORAGE_BACKEND": "local"})
    env.update({k: v for k, v in os.environ.items() if k == "TZ"})  # the stamps above are on this clock
    r = subprocess.run([sys.executable, str(CORE_SCRIPTS / "goal-selector.py"), cmd],
                       capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads(r.stdout)
    rows = out if isinstance(out, list) else out.get("blocked_goals") or []
    return {row["goal_id"]: row for row in rows}, r.stderr


def _home(tmp_path, *aspirations):
    for d in ("world", "meta", "agent/session"):
        (tmp_path / d).mkdir(parents=True)
    initial = yaml.safe_load((CORE_SCRIPTS.parent / "config" / "meta.yaml").read_text(encoding="utf-8"))
    (tmp_path / "meta" / "goal-selection-strategy.yaml").write_text(
        yaml.safe_dump(initial["initial_state"]["goal_selection_strategy"]), encoding="utf-8")
    (tmp_path / "world" / "aspirations.jsonl").write_text(
        "".join(json.dumps(a) + "\n" for a in aspirations), encoding="utf-8")
    for empty in ("agent/aspirations.jsonl", "world/pipeline.jsonl"):
        (tmp_path / empty).write_text("", encoding="utf-8")
    return tmp_path


def test_the_commands_answer_for_the_other_goals(tmp_path):
    """One goal per wrong value, an entry that is only an id, and a null cooldown, beside two
    sound goals: the sound ones are ranked, no goal that its wrong value holds is offered, and
    every wrong value is named once per command."""
    now = datetime.now().isoformat(timespec="seconds")
    beside = {"cadence_fallback_days": {"cadence_signal": "resolvable_hypotheses_present"}}  # absent here
    wrong = [_goal(f"g-001-{n:02d}", recurring=True, lastAchievedAt="2026-12-01T00:00:00",
                   defer_reason_set_at=now, **{field: stored}, **beside.get(field, {}))
             for n, (field, stored, _read) in enumerate(_WRONG, 1)]
    home = _home(tmp_path,
                 _asp("asp-001", [*wrong, "g-001-90"]),
                 {**_asp("asp-002", [_goal("g-002-01"), _goal("g-002-02", blocked_by=["g-002-01"])]),
                  "cooldown_days": None})
    held = {f"g-001-{_FIELDS.index(f) + 1:02d}" for f in ("blocked_by", "defer_reason", "participants", "status")}

    ranked, err = _rows(home, "select")
    assert "g-002-01" in ranked and "g-002-02" not in ranked
    assert not held & set(ranked)
    blocked, err_blocked = _rows(home, "blocked")
    assert "g-002-02" in blocked
    for text in (err, err_blocked):
        for n, field in enumerate(_FIELDS, 1):
            assert text.count(f"g-001-{n:02d} holds ") == 1 and f" in {field}, " in text, text
        assert text.count("string ref") == 1


def test_a_wrong_value_further_in_costs_its_own_goal_alone(tmp_path):
    """Inside a precondition or a list, and in the two stamps that a reader compares with the
    clock: each goal answers for itself, and `blocked` names what is wrong with it."""
    stamp = datetime.now().isoformat(timespec="seconds")
    check = {"type": "file_check", "path": "no/such/file", "condition": "exists"}
    pre = lambda c: {"verification": {"outcomes": ["green"], "preconditions": c}}  # noqa: E731
    cases = [  # the goal's fields, and a part of what `blocked` says of it (None: it is offered)
        (pre(5), None),
        (pre([{**check, "type": ["file_check"]}]), "(PERMANENT"),
        (pre([{**check, "id": 1}]), "Preconditions unmet: 1"),
        ({"fire_when": {**check, "type": 8, "id": 7}}, "fix the predicate): 7"),
        ({"requires_capability": ["{press}"]}, "NO RUNNER CAN EVER PROVIDE {press}"),
        ({"defer_reason": "precondition_unmet: dry", "defer_reason_set_at": stamp + "Z"}, None),  # expires as with no stamp
        ({"resolves_no_earlier_than": "2999-01-01T00:00:00Z"}, "2999-01-01"),
        ({"status": "blocked", "blocked_by": 7}, "No reason given"),
        ({"recurring": True, "remind_days": None, "lastAchievedAt": "2026-12-01T00:00:00"}, None),
    ]
    goals = [_goal(f"g-001-{n:02d}", **fields) for n, (fields, _said) in enumerate(cases, 1)]
    home = _home(tmp_path, _asp("asp-001", goals), _asp("asp-002", [_goal("g-002-01")]))
    ranked, _err = _rows(home, "select")
    blocked, _err = _rows(home, "blocked")
    assert "g-002-01" in ranked
    for n, (fields, said) in enumerate(cases, 1):
        gid = f"g-001-{n:02d}"
        assert (gid in ranked) == (said is None) and (gid in blocked) == (said is not None), (gid, fields)
        assert said is None or said in blocked[gid]["block_detail"], blocked[gid]


def test_a_wrong_handoff_keeps_its_goal_held(tmp_path):
    """A structured defer is kept from expiring by ``handoff_to``: read as not set, the wrong
    value would offer a goal that somebody else was asked to finish."""
    old = {"defer_reason": "precondition_unmet: the paint is dry", "defer_reason_set_at": "2026-01-01T00:00:00"}
    goals = [_goal("g-001-01", handoff_to=["bravo"], **old), _goal("g-001-02", handoff_to="bravo", **old),
             _goal("g-001-03", **old), _goal("g-001-04")]
    ranked, _err = _rows(_home(tmp_path, _asp("asp-001", goals)), "select")
    assert "g-001-04" in ranked
    assert ("g-001-01" in ranked) == ("g-001-02" in ranked) == False  # noqa: E712
    assert "g-001-03" in ranked  # without a handoff the same defer has expired


def test_the_quiescence_gate_reads_the_queues_the_same_way(monkeypatch, fresh_warnings):
    """quiescence-gate.py reads the two queues itself and hands them to the selector's functions."""
    spec = importlib.util.spec_from_file_location("quiescence_gate_malformed", CORE_SCRIPTS / "quiescence-gate.py")
    qg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(qg)
    monkeypatch.setitem(sys.modules, "goal-selector", gs)
    monkeypatch.setattr(qg, "_known_blockers", lambda: [])
    monkeypatch.setattr(qg, "_total_goal_count", lambda: 4)
    monkeypatch.setattr(qg, "_load_aspirations_from", lambda path: [_asp("asp-001", [
        _goal("g-001-01"), _goal("g-001-02", blocked_by=["g-001-01"]),
        _goal("g-001-03", recurring=True, interval_hours="24h", lastAchievedAt="2026-12-01T00:00:00"),
        _goal("g-001-04", skill=["/tree"])])] if path and path.parent == qg_world else [])
    qg_world = importlib.import_module("_paths").WORLD_DIR

    assert [e["goal_id"] for e in qg._collect_blocked_entries()] == ["g-001-02"]
    drifted = []
    qg._check_newly_arrived_work({"goal_count_at_entry": 0}, {}, drifted)
    assert [d["count"] for d in drifted] == [3]
    assert "selector check failed" not in fresh_warnings.readouterr().err
