"""Reducer selection policy — the owner directive of 2026-09-03 ().

With three or more live worker Bodies the reducer stops competing for ordinary
goals and takes reducer-only work instead, leaving the rest claimable.

WHAT THESE TESTS ARE ACTUALLY FOR. `decide()` is four branches and would be
trivially correct in isolation; guard-2783 says that is precisely the trap —
"the decision function is correct in isolation, the defect lives at the CALL
SITE, in the population it is applied to, and every branch test passes with or
without the role guard." So the load-bearing cases here are the ones that pin
the POPULATION and the ORDERING:

  * a WORKER's selection is byte-identical, even at a live count that would fire
    (`test_worker_selection_is_byte_identical_even_above_threshold`)
  * so is an OBSERVER's, which is the role that has neither signal and is the
    easy one to forget (`test_observer_session_is_not_the_reducer`)
  * the role guard runs BEFORE the decision, not after
    (`test_role_guard_precedes_the_decision`)
  * below the threshold nothing moves (`test_below_threshold_is_a_no_op`)

The count tests matter for a second reason: the live store had a 27-day-stale
in_flight_bodies row when this shipped, so "count the rows" and "count the live
workers" were already different numbers on the day it was written.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import reducer_selection_policy as R  # noqa: E402


def _load(alias, filename):
    path = CORE_SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Distinct alias so this file's monkeypatching cannot leak into the other
# goal-selector test modules through a shared module object.
gs = _load("goal_selector_rsp", "goal-selector.py")

NOW = datetime.datetime(2026, 9, 3, 12, 0, 0)
SID = "sid-reducer"


def _ts(hours_ago):
    return (NOW - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _team_state(*rows):
    """rows: (agent, sid, hours_ago | None) — None means no claimed_at."""
    agents = {}
    for agent, sid, hours in rows:
        body = {} if hours is None else {"claimed_at": _ts(hours)}
        agents.setdefault(agent, {}).setdefault("in_flight_bodies", {})[sid] = body
    return {"agent_status": agents}


def _rows(*specs):
    """specs: (goal_id, skill, executable_by_role)."""
    return [{"goal_id": g, "skill": s, "executable_by_role": r, "score": 10.0 - i}
            for i, (g, s, r) in enumerate(specs)]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """No diary write, no team-state file read, no residency surprise.

    The diary stub is not tidiness: `_append_policy_diary` shells out to
    execution-diary.sh, which writes the LIVE agent's append-only store. A test
    that let it run would put fabricated policy rows into the running fleet's
    audit trail — the same class of mistake as pointing a test at a real store.
    """
    monkeypatch.setattr(gs, "_append_policy_diary", lambda entry, agent_dir: None)
    gs._TEAM_STATE_CACHE = None
    yield
    gs._TEAM_STATE_CACHE = None


# ─── role_of: the predicate, and the roles that are NEITHER ──────────────────

def test_worker_is_decided_by_BODY_ROLE_alone_and_first():
    """A Body carrying BODY_ROLE=worker is never the reducer whatever else holds.

    The second assertion is the real one: even when the sid MATCHES
    running-session-id, worker still wins. A worker box's agent dir can carry a
    synced running-session-id pointing at the reducer's SID, so the sid test
    alone would misclassify it — and mislabelling a worker as the reducer is the
    direction that changes a worker's selection.
    """
    assert R.role_of("worker", "a", "b") == R.ROLE_WORKER
    assert R.role_of("worker", "same", "same") == R.ROLE_WORKER
    assert R.role_of("WORKER", "a", "b") == R.ROLE_WORKER   # case-insensitive
    assert R.role_of(" worker ", "a", "b") == R.ROLE_WORKER  # whitespace


def test_reducer_requires_the_positive_identity_not_merely_absent_BODY_ROLE():
    assert R.role_of(None, SID, SID) == R.ROLE_REDUCER
    assert R.role_of("", SID, SID) == R.ROLE_REDUCER
    assert R.role_of(None, SID, "other-sid") == R.ROLE_UNKNOWN


def test_observer_session_is_not_the_reducer():
    """The role that is easy to forget, and the reason BODY_ROLE-unset alone is
    not reducer-hood. A reader/assistant observer forks no Body, so it has no
    BODY_ROLE — and its SID is not running-session-id. It must land in UNKNOWN,
    which does nothing, rather than inheriting the reducer branch."""
    assert R.role_of(None, "observer-sid", "reducer-sid") == R.ROLE_UNKNOWN
    assert R.role_of(None, None, None) == R.ROLE_UNKNOWN
    assert R.role_of(None, "", "") == R.ROLE_UNKNOWN
    # and an UNKNOWN never prefers, however many workers are live
    assert R.decide(role=R.ROLE_UNKNOWN, live_workers=99).prefer_reducer_only is False


# ─── live_worker_count: the population ───────────────────────────────────────

def test_counts_live_bodies_across_every_agent():
    """Fleet-wide, not same-agent. Every Body selects from the same
    world/aspirations.jsonl, so every live Body is competition."""
    ts = _team_state(("alpha", "s1", 1), ("bravo", "s2", 2), ("zeta", "s3", 0.5))
    assert R.live_worker_count(ts, NOW, 6.0)["live"] == 3


def test_a_stale_row_is_not_a_live_worker():
    """The measured case. On 2026-09-03 bravo carried an in_flight_bodies row
    claimed 2026-08-07 — 27 days — for a long-terminal goal. Counting rows
    instead of live claims reports phantom workers and stands the reducer down
    against a fleet that is not there."""
    ts = _team_state(("alpha", "s1", 1), ("bravo", "s2", 27 * 24))
    detail = R.live_worker_count(ts, NOW, 6.0)
    assert detail["live"] == 1 and detail["stale"] == 1


def test_an_uncountable_row_makes_the_count_SMALLER():
    """The fail-safe direction, stated as a test because it is a choice.

    A row with a missing or unparseable claimed_at is NOT counted. That biases
    toward the reducer KEEPING today's behaviour; the opposite default would
    stand it down on unreadable data.
    """
    ts = _team_state(("alpha", "s1", 1), ("alpha", "s2", None))
    detail = R.live_worker_count(ts, NOW, 6.0)
    assert detail["live"] == 1 and detail["undated"] == 1
    ts["agent_status"]["alpha"]["in_flight_bodies"]["s3"] = {"claimed_at": "not-a-date"}
    assert R.live_worker_count(ts, NOW, 6.0)["live"] == 1


def test_the_reducer_does_not_count_itself():
    ts = _team_state(("alpha", SID, 1), ("alpha", "s2", 1))
    detail = R.live_worker_count(ts, NOW, 6.0, exclude_sid=SID)
    assert detail["live"] == 1 and detail["excluded_self"] == 1


def test_a_malformed_team_state_counts_zero_and_does_not_raise():
    for bad in ({}, {"agent_status": None}, {"agent_status": []},
                {"agent_status": {"alpha": None}},
                {"agent_status": {"alpha": {"in_flight_bodies": "nope"}}}):
        assert R.live_worker_count(bad, NOW, 6.0)["live"] == 0


# ─── decide: the four branches ───────────────────────────────────────────────

def test_below_threshold_is_a_no_op():
    """Outcome 4's named property."""
    d = R.decide(role=R.ROLE_REDUCER, live_workers=2, config={"worker_threshold": 3})
    assert d.branch == R.BRANCH_BELOW_THRESHOLD and d.prefer_reducer_only is False


def test_at_the_threshold_it_fires():
    """>= not >. Three is the directive's number and three must be enough."""
    d = R.decide(role=R.ROLE_REDUCER, live_workers=3, config={"worker_threshold": 3})
    assert d.branch == R.BRANCH_PREFER_REDUCER_ONLY and d.prefer_reducer_only is True


def test_disabled_is_a_no_op_at_any_count():
    d = R.decide(role=R.ROLE_REDUCER, live_workers=99, config={"enabled": False})
    assert d.branch == R.BRANCH_DISABLED and d.prefer_reducer_only is False


def test_a_malformed_threshold_falls_back_rather_than_raising():
    d = R.decide(role=R.ROLE_REDUCER, live_workers=3,
                 config={"worker_threshold": "three"})
    assert d.prefer_reducer_only is True  # fell back to the default 3


def test_role_guard_precedes_the_decision():
    """guard-2783: 'a guard that runs after the decision is no guard at all'.

    Pinned by construction rather than by inspection: a worker at a live count
    far above any threshold, with the policy enabled, still reports the ROLE
    branch — proving the role test short-circuits before the count is consulted.
    """
    d = R.decide(role=R.ROLE_WORKER, live_workers=999,
                 config={"enabled": True, "worker_threshold": 1})
    assert d.branch == R.BRANCH_NOT_REDUCER
    assert d.prefer_reducer_only is False


# ─── is_reducer_only_row: one routing implementation ─────────────────────────

def test_the_goal_level_declaration_is_honoured():
    assert R.is_reducer_only_row({"executable_by_role": "reducer"}) is True
    assert R.is_reducer_only_row({"executable_by_role": "REDUCER"}) is True
    assert R.is_reducer_only_row({"executable_by_role": "worker"}) is False
    assert R.is_reducer_only_row({"executable_by_role": None}) is False


def test_the_optional_second_source_is_honoured_but_unused_by_the_selector():
    """`is_reducer_only_row` accepts a caller-supplied bridge verdict, and the
    goal-selector deliberately passes NONE.

    `test_selection_stays_role_blind` forbids goal-selector.py from naming the
    worker-side eligibility module at all -- by raw source grep, comments
    included -- because that would put the worker's routing code inside the
    component both roles run. So the selector reads the FIELD only. The parameter
    stays because a non-selector caller (the worker loop already holds that
    verdict) can supply it without a second implementation of this predicate.

    CONSEQUENCE: the floor is INERT until g-115-7372's commit lands and goals are
    stamped. That is honest and it is the right trade -- shipping a mechanism
    ahead of its data is the close-review gate's pattern (g-357-40), while making
    a tested fence green by deleting it is guard-4618.
    """
    assert R.is_reducer_only_row({"skill": "/reflect"}, True) is True
    assert R.is_reducer_only_row({"skill": "/reflect"}, False) is False
    assert R.is_reducer_only_row({"executable_by_role": "reducer"}, False) is True


def test_a_non_dict_row_is_not_reducer_only():
    for bad in (None, "g-1-1", 7, []):
        assert R.is_reducer_only_row(bad) is False


# ─── the CALL SITE — where guard-2783 says the defect actually lives ─────────

def _floor(monkeypatch, *, body_role, sid, running_sid, team_state, rows,
           prior_hoist=False, config=None):
    monkeypatch.setattr(gs, "_reducer_policy_inputs",
                        lambda agent_dir: (body_role, sid, running_sid))
    monkeypatch.setattr(gs, "_load_team_state_cached", lambda: team_state)
    monkeypatch.setattr(gs, "REDUCER_SELECTION_CONFIG",
                        config or dict(R.DEFAULTS))
    # now=NOW is LOAD-BEARING, not tidiness. _team_state stamps `claimed_at`
    # relative to the frozen NOW above, and live_worker_count drops any row older
    # than claim_fresh_hours (6h). While the floor read the real wall clock, these
    # fixtures were fresh only while real-now sat within 6h of NOW -- so this file
    # passed 25/25 the morning it was written and went 4-red the same evening,
    # then stayed red, with no code change in between. Freeze both ends or the
    # freshness tests measure the calendar.
    return gs.apply_reducer_only_floor(rows, None, prior_hoist_fired=prior_hoist,
                                       now=NOW)


def test_worker_selection_is_byte_identical_even_above_threshold(monkeypatch):
    """THE load-bearing case, and the one a branch test cannot reach.

    Five live workers, policy enabled, a reducer-only row sitting second — every
    condition for the hoist is met except the role. The order must not move, no
    row may gain the marker key, and no score may change.
    LIFECYCLE_DISPOSITIONS["select"]: "A worker selects exactly like the reducer
    -- same scorer, same candidate set."
    """
    rows = _rows(("g-1-1", None, None), ("g-2-2", None, "reducer"))
    before = [dict(r) for r in rows]
    picked, status = _floor(
        monkeypatch, body_role="worker", sid="w", running_sid="w",
        team_state=_team_state(*[("alpha", f"s{i}", 1) for i in range(5)]),
        rows=rows)
    assert picked is None
    assert status["branch"] == R.BRANCH_NOT_REDUCER
    assert rows == before, "a worker's ranked output must be byte-identical"


def test_reducer_above_threshold_hoists_reducer_only_work(monkeypatch):
    rows = _rows(("g-1-1", None, None), ("g-2-2", None, "reducer"))
    scores_before = [r["score"] for r in rows]
    picked, status = _floor(
        monkeypatch, body_role=None, sid=SID, running_sid=SID,
        team_state=_team_state(*[("a", f"s{i}", 1) for i in range(4)]),
        rows=rows)
    assert picked is not None and picked["goal_id"] == "g-2-2"
    assert rows[0]["goal_id"] == "g-2-2"
    assert status["branch"] == R.BRANCH_PREFER_REDUCER_ONLY
    assert picked["reducer_only_pick"] is True
    assert sorted(r["score"] for r in rows) == sorted(scores_before), (
        "the floor REORDERS and must never rescore")


def test_reducer_below_threshold_leaves_the_order_alone(monkeypatch):
    rows = _rows(("g-1-1", None, None), ("g-2-2", None, "reducer"))
    before = [dict(r) for r in rows]
    picked, status = _floor(
        monkeypatch, body_role=None, sid=SID, running_sid=SID,
        team_state=_team_state(("a", "s1", 1), ("a", "s2", 1)), rows=rows)
    assert picked is None
    assert status["branch"] == R.BRANCH_BELOW_THRESHOLD
    assert rows == before


def test_the_floor_yields_to_a_prior_hoist(monkeypatch):
    """The drain lane and the strategic-focus floor both write index 0, so
    whichever runs last wins. This one carries no cadence bound and can take the
    very next invocation; a starving recurring goal and a standing user directive
    cannot. So it yields."""
    rows = _rows(("g-1-1", None, None), ("g-2-2", None, "reducer"))
    before = [dict(r) for r in rows]
    picked, status = _floor(
        monkeypatch, body_role=None, sid=SID, running_sid=SID,
        team_state=_team_state(*[("a", f"s{i}", 1) for i in range(4)]),
        rows=rows, prior_hoist=True)
    assert picked is None and status["yielded"] is True
    assert rows == before


def test_the_floor_yields_to_a_directive_pick_the_scorer_already_holds(monkeypatch):
    """, on the measured shape: a directive-lane row with the highest
    score, a reducer-only row below it, 4 live workers, the reducer role.

    The strategic-focus floor reports a pick the scorer already put at index 0 as
    `honored_by_merit` and returns no pick, so a caller reading only the pick
    passed prior_hoist_fired=False and the policy displaced the directive's goal
    with a lower-scoring reducer-only row (16.0 under 9.91 on 2026-10-14). This
    chains the REAL strategic floor into the REAL reducer floor, with the call
    site's own terms."""
    monkeypatch.setattr(gs, "load_strategic_focus",
                        lambda: {"aspirations": {"asp-376"}, "weight": 1.0})
    team = _team_state(*[("a", f"s{i}", 1) for i in range(4)])

    def pool():
        return [
            {"goal_id": "g-376-1", "aspiration_id": "asp-376", "score": 16.0,
             "recurring": False, "skill": None, "executable_by_role": None,
             "intended_agent": "either", "title": "a directive-lane goal"},
            {"goal_id": "g-001-1", "aspiration_id": "asp-001", "score": 9.9,
             "recurring": True, "skill": None, "executable_by_role": "reducer",
             "intended_agent": "either", "title": "a reducer-only goal"},
        ]

    rows = pool()
    sf_pick, sf_status = gs.apply_strategic_focus_floor(rows, "echo")
    assert sf_pick is None and sf_status["honored_by_merit"] is True
    picked, status = _floor(
        monkeypatch, body_role=None, sid=SID, running_sid=SID, team_state=team,
        rows=rows,
        prior_hoist=(sf_pick is not None
                     or bool(sf_status.get("honored_by_merit"))))
    assert picked is None and status["yielded"] is True
    assert rows[0]["goal_id"] == "g-376-1", "the directive's goal keeps index 0"

    # CONTROL (guard-2421, guard-1655): the pre-fix argument read only the pick.
    # On the same pool the same floor then displaces the directive's goal, so a
    # green arm above is the fix at work and not an inert floor.
    rows = pool()
    sf_pick, _ = gs.apply_strategic_focus_floor(rows, "echo")
    picked, status = _floor(
        monkeypatch, body_role=None, sid=SID, running_sid=SID, team_state=team,
        rows=rows, prior_hoist=(sf_pick is not None))
    assert picked is not None and picked["goal_id"] == "g-001-1"
    assert rows[0]["goal_id"] == "g-001-1"


def test_the_call_site_hands_honored_by_merit_to_the_policy():
    """The composition above is built from the call site's terms, so it cannot
    see the call site drift. Pin the wiring itself: the reducer-only floor's
    yield argument must read the strategic-focus floor's `honored_by_merit`
    (g-115-10696)."""
    src = (CORE_SCRIPTS / "goal-selector.py").read_text(encoding="utf-8")
    start = src.index("apply_reducer_only_floor(\n            scored, AGENT_DIR")
    assert '_sf_floor_status.get("honored_by_merit")' in src[start:start + 400]


def test_the_call_site_hands_yielded_to_outcome_proof_to_both_floors():
    """: the focus floor yields to an outcome-proof pick by returning (None,
    status), so every LATER floor must read the flag it sets or it hoists over the proving
    row. The reducer-only call is run end to end in test_outcome_ledger.py; the
    owned-redetection floor needs live recheck markers to fire, so pin both call sites."""
    src = (CORE_SCRIPTS / "goal-selector.py").read_text(encoding="utf-8")
    for opener in ("apply_owned_redetection_floor(\n            scored,",
                   "apply_reducer_only_floor(\n            scored, AGENT_DIR"):
        start = src.index(opener)
        assert '_sf_floor_status.get("yielded_to_outcome_proof")' in src[start:start + 600], opener


def test_no_reducer_only_row_in_the_pool_is_inert_not_an_error(monkeypatch):
    rows = _rows(("g-1-1", None, None), ("g-2-2", None, "worker"))
    before = [dict(r) for r in rows]
    picked, status = _floor(
        monkeypatch, body_role=None, sid=SID, running_sid=SID,
        team_state=_team_state(*[("a", f"s{i}", 1) for i in range(4)]),
        rows=rows)
    assert picked is None
    assert status["reducer_only_rows"] == 0
    assert rows == before


def test_an_already_top_reducer_only_row_is_not_reshuffled(monkeypatch):
    rows = _rows(("g-2-2", None, "reducer"), ("g-1-1", None, None))
    picked, _ = _floor(
        monkeypatch, body_role=None, sid=SID, running_sid=SID,
        team_state=_team_state(*[("a", f"s{i}", 1) for i in range(4)]),
        rows=rows)
    assert picked["goal_id"] == "g-2-2" and rows[0]["goal_id"] == "g-2-2"
    assert [r["goal_id"] for r in rows] == ["g-2-2", "g-1-1"]


def test_the_diary_records_the_count_and_branch_every_reducer_iteration(monkeypatch):
    """Outcome 1, including the branches that change nothing — a record that
    only appears when the policy fires cannot distinguish 'did not fire' from
    'did not run'."""
    seen = []
    monkeypatch.setattr(gs, "_append_policy_diary",
                        lambda entry, agent_dir: seen.append(entry))
    for n, branch in ((4, R.BRANCH_PREFER_REDUCER_ONLY), (1, R.BRANCH_BELOW_THRESHOLD)):
        _floor(monkeypatch, body_role=None, sid=SID, running_sid=SID,
               team_state=_team_state(*[("a", f"s{i}", 1) for i in range(n)]),
               rows=_rows(("g-1-1", None, "reducer")))
    assert len(seen) == 2
    assert [e["reducer_selection_policy"]["branch"] for e in seen] == \
        [R.BRANCH_PREFER_REDUCER_ONLY, R.BRANCH_BELOW_THRESHOLD]
    assert [e["reducer_selection_policy"]["live_workers"] for e in seen] == [4, 1]
    assert all(e["entry_type"] == "decision" for e in seen), (
        "execution-diary.py fails CLOSED on an unknown entry_type")


def test_a_worker_writes_no_diary_row(monkeypatch):
    """A worker must not pollute the reducer's audit trail with rows about a
    policy that never applies to it."""
    seen = []
    monkeypatch.setattr(gs, "_append_policy_diary",
                        lambda entry, agent_dir: seen.append(entry))
    _floor(monkeypatch, body_role="worker", sid="w", running_sid="w",
           team_state=_team_state(*[("a", f"s{i}", 1) for i in range(9)]),
           rows=_rows(("g-1-1", None, "reducer")))
    assert seen == []


def test_config_is_read_from_aspirations_yaml_not_hardcoded():
    """Outcome 4: the threshold is a config key. Read through the real loader so
    a rename in the YAML fails here rather than silently reverting to a default.
    """
    cfg = gs.load_reducer_selection_policy_config()
    assert set(cfg) == set(R.DEFAULTS)
    assert cfg["worker_threshold"] == 3
    assert cfg["enabled"] is True


# --- emitter (guard-1362): the ROW the floor actually filters ----------------
#
# Every test above builds its rows by hand via _rows(), so all of them passed
# while the shipped floor was inert on EVERY box. score_goal's emission never
# carried `executable_by_role`, so is_reducer_only_row read None for every real
# candidate and `nominees` was empty on every pass -- the documented "inert
# case" -- long after both preconditions the floor's own comment names were
# satisfied (e62c24033 on origin/main; 60 goals stamped). Measured 2026-09-03
# (echo, cc-03, Linux 6.8.0-138-generic): branch=prefer-reducer-only logged 3x
# at 6 live workers while 6 stamped goals sat at ranks 28/512/628/633/665/1102,
# none hoisted. Hand-built rows cannot catch that; only the emitter can.
# Same class as guard-920 (a regression test must replicate the production
# shape, not the contract-ideal one) and guard-2518 (a projection is a schema in
# its own right; filtering on a field it omits yields a silent zero).

def test_score_goal_emits_executable_by_role():
    """guard-1362: the EMITTER carries the field, not only the consumer."""
    gs._ACTIVE_DIRECTIVES = []
    goal = {"id": "g-x-1", "title": "t", "priority": "HIGH",
            "executable_by_role": "reducer"}
    cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
    result = gs.score_goal(cand, {}, [], [])
    assert result["executable_by_role"] == "reducer"
    # The end-to-end contract: the predicate must accept the row the emitter
    # produced. Asserting only the key would still pass if the VALUE shape drifted.
    assert R.is_reducer_only_row(result) is True


def test_score_goal_emits_executable_by_role_as_none_when_unstamped():
    """An unstamped goal emits the KEY with value None.

    Presence-with-None, not absence: the key being in the emission is what makes
    a future projection regression visible to a key-set assertion, and it keeps
    the unstamped path byte-equivalent for the predicate (False either way).
    """
    gs._ACTIVE_DIRECTIVES = []
    goal = {"id": "g-x-2", "title": "t", "priority": "HIGH"}
    cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
    result = gs.score_goal(cand, {}, [], [])
    assert "executable_by_role" in result
    assert result["executable_by_role"] is None
    assert R.is_reducer_only_row(result) is False


# ---- role releases as evidence () ---------------------------------
#
# Where a goal's author never stamped executable_by_role, the typed role entries
# in its release_negatives are the only evidence a Body declined it. The pure
# reader takes `now` (this module reads no clock) and score_goal emits the answer
# as a SPARSE row key, so the other ~4,000 rows keep their exact shape.

def _neg(kind, hours_ago, box="zc-11"):
    return {"box": box, "agent": "alpha", "kind": kind, "reason": "r",
            "at": _ts(hours_ago)}


def test_latest_role_release_is_the_newest_in_window_role_entry():
    negs = [_neg("role", 20), _neg("role", 3), _neg("role", 9)]
    assert R.latest_role_release_at(negs, NOW) == _ts(3)


def test_only_kind_role_counts():
    """An untyped, progress or not-due release says nothing about who may run
    the goal; counting one would hide a worker-eligible goal."""
    others = [_neg(k, 1) for k in ("progress", "not-due", "other", "capability",
                                   "locus")]
    others.append({"box": "x", "at": _ts(1)})          # legacy untyped entry
    assert R.latest_role_release_at(others, NOW) is None
    assert R.latest_role_release_at(others + [_neg("role", 1)], NOW) == _ts(1)


def test_the_window_has_an_edge_and_is_a_parameter():
    assert R.ROLE_RELEASE_WINDOW_HOURS == 24.0
    assert R.latest_role_release_at([_neg("role", 23.9)], NOW) == _ts(23.9)
    assert R.latest_role_release_at([_neg("role", 24.1)], NOW) is None
    assert R.latest_role_release_at([_neg("role", 2)], NOW, window_hours=1) is None


def test_an_entry_that_cannot_be_dated_is_skipped_never_counted():
    """The consumer is the gate that EXCLUDES, and a release we cannot date cannot
    be shown to be recent."""
    junk = [{"kind": "role", "at": "not-a-date"}, {"kind": "role"},
            {"kind": "role", "at": None}, "prose", None, 7]
    assert R.latest_role_release_at(junk, NOW) is None
    for bad in (None, "x", {}, 5):
        assert R.latest_role_release_at(bad, NOW) is None


def test_is_role_released_row_reads_the_sparse_key():
    assert R.is_role_released_row({"role_release_at": _ts(1)}) is True
    assert R.is_role_released_row({"role_release_at": None}) is False
    assert R.is_role_released_row({}) is False
    assert R.is_role_released_row(None) is False


def test_score_goal_emits_role_release_at_only_for_a_recent_role_release():
    """guard-1362 / guard-5921: the EMITTER carries the key, and it is sparse. A
    goal with no recent role release keeps the exact key set it had before
    g-115-13107."""
    gs._ACTIVE_DIRECTIVES = []
    now = datetime.datetime.now()
    recent = (now - datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    old = (now - datetime.timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")

    def emit(**extra):
        goal = {"id": "g-x-3", "title": "t", "priority": "HIGH"}
        goal.update(extra)
        cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
        return gs.score_goal(cand, {}, [], [])

    plain = emit()
    declined = emit(release_negatives=[{"box": "zc-11", "agent": "alpha",
                                        "kind": "role", "reason": "r", "at": recent}])
    assert declined["role_release_at"] == recent
    assert R.is_role_released_row(declined) is True
    assert set(declined) - set(plain) == {"role_release_at"}
    assert set(plain) - set(declined) == set()

    for extra in ({},
                  {"release_negatives": [{"kind": "role", "at": old}]},
                  {"release_negatives": [{"kind": "progress", "at": recent}]}):
        row = emit(**extra)
        assert "role_release_at" not in row, extra
        assert R.is_role_released_row(row) is False


def test_a_recurring_goal_a_worker_closed_has_no_role_release():
    """:  held two role releases while worker Bodies closed
    occurrence after occurrence, and each hid it from every worker for a day. Every
    occurrence is the same work, so a worker close makes a role release moot."""
    negs = [_neg("role", 2)]
    for role in ("worker", " Worker "):
        assert R.latest_role_release_at(negs, NOW, recurring=True,
                                        completed_by_role=role) is None, role
    # Controls: either half alone keeps the release.
    assert R.latest_role_release_at(negs, NOW, recurring=False,
                                    completed_by_role="worker") == _ts(2)
    for role in (None, "", "reducer"):
        assert R.latest_role_release_at(negs, NOW, recurring=True,
                                        completed_by_role=role) == _ts(2), role
    assert R.latest_role_release_at(negs, NOW) == _ts(2)


def test_score_goal_drops_the_role_release_of_a_recurring_goal_a_worker_closed():
    """The emitter passes the goal's own fields, so neither the walk nor the
    reducer split sees a worker-closed recurring goal as role-released."""
    gs._ACTIVE_DIRECTIVES = []
    now = datetime.datetime.now()
    recent = (now - datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    negs = [{"box": "zc-11", "agent": "alpha", "kind": "role", "reason": "r", "at": recent}]

    def emit(**extra):
        goal = {"id": "g-x-4", "title": "t", "priority": "HIGH", "release_negatives": negs}
        goal.update(extra)
        cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
        return gs.score_goal(cand, {}, [], [])

    row = emit(recurring=True, interval_hours=2.67, completed_by_role="worker")
    assert "role_release_at" not in row
    assert R.is_role_released_row(row) is False
    # Controls: the release stands on a one-off goal a worker closed, and on a
    # recurring goal no worker has closed.
    assert emit(completed_by_role="worker")["role_release_at"] == recent
    assert emit(recurring=True, interval_hours=2.67)["role_release_at"] == recent


# ---- durable hold after a SECOND role release () ------------------
#
# The 24 h window alone re-offered a reducer-only goal forever:  shows
# gaps of 24.3/24.1/25.6/27.6 h between consecutive role releases, a 24 h re-claim
# loop. A goal a worker has declined on role grounds TWICE stays out of the worker
# walk until its record changes. "Record changed" is the goal's own last_modified
# strictly newer than the newest worker role release; the release write bumps
# last_modified to its own `at`, so it does NOT lift the hold, a later edit does.
# FAIL OPEN: an absent/unparseable last_modified never holds durably.

def _role_neg(hours_ago, role=None):
    entry = {"box": "zc-11", "agent": "alpha", "kind": "role", "reason": "r",
             "at": _ts(hours_ago)}
    if role is not None:
        entry["role"] = role
    return entry


def test_a_single_role_release_still_ages_out_at_the_window():
    """One release is the existing behavior: held in-window, visible after it. The
    durable hold needs TWO worker releases, so a single one never holds durably."""
    negs = [_role_neg(20)]
    # In-window: held (last_modified irrelevant with one release).
    assert R.latest_role_release_at(negs, NOW, last_modified=_ts(20)) == _ts(20)
    assert R.latest_role_release_at(negs, NOW, last_modified=_ts(40)) == _ts(20)
    # Aged out (30 h > 24 h window): the single release no longer holds -> visible.
    aged = [_role_neg(30)]
    assert R.latest_role_release_at(aged, NOW, last_modified=_ts(30)) is None


def test_a_second_role_release_holds_durably_past_the_window():
    """TWO worker releases and no record change: the hold survives the 24 h window.
    This is the defect the window alone could not close (g-374-2897's 24 h loop)."""
    negs = [_role_neg(30), _role_neg(2)]
    # last_modified == the newest release's own instant (the release write bumps it
    # to its own `at`): NOT a change, so the hold stands even past the window.
    assert R.latest_role_release_at(negs, NOW, last_modified=_ts(2)) == _ts(2)
    # older last_modified (nothing changed since): hold still stands.
    assert R.latest_role_release_at(negs, NOW, last_modified=_ts(40)) == _ts(2)


def test_a_record_change_lifts_the_durable_hold():
    """The anti-never-lifts guard, first-class: a substantive edit AFTER the newest
    release (last_modified strictly newer) lifts the hold back to the window read,
    so a goal that changed is re-offered. This is the whole point of the hold --
    durable, but not permanent."""
    negs = [_role_neg(30), _role_neg(2)]
    # A later edit than the newest release: record changed -> window read. The
    # newest worker release (2 h old) is still inside 24 h, so it stays held.
    assert R.latest_role_release_at(negs, NOW, last_modified=_ts(1)) == _ts(2)
    # Control: a record change on a goal whose release has AGED OUT (30 h) lifts it
    # fully -- the window read now finds nothing in-window, so the goal is visible.
    aged = [_role_neg(30), _role_neg(26)]
    assert R.latest_role_release_at(aged, NOW, last_modified=_ts(1)) is None
    # Control: without the change the same aged pair stays durably held.
    assert R.latest_role_release_at(aged, NOW, last_modified=_ts(30)) == _ts(26)


def test_the_durable_hold_fires_unless_the_record_changed():
    """The hold's changed-signal contract, measured: with >=2 worker releases the
    goal is held UNLESS `last_modified` is strictly NEWER than the newest worker
    release. That means None, a stale value, an unparseable value, and an empty
    string all read as "no record change" and HOLD; only a strictly-newer parseable
    last_modified lifts the hold back to the window read. (The module comment frames
    fail-open, but the implementation's changed-signal is "strictly newer or hold",
    so a broken changed-signal holds rather than strands -- the safe direction.)"""
    aged = [_role_neg(30), _role_neg(26)]  # newest 26 h > 24 h window
    # Not strictly newer -> durable hold fires (newest 26 h release kept).
    assert R.latest_role_release_at(aged, NOW, last_modified=None) == _ts(26)
    assert R.latest_role_release_at(aged, NOW, last_modified=_ts(30)) == _ts(26)
    assert R.latest_role_release_at(aged, NOW, last_modified="not-a-date") == _ts(26)
    assert R.latest_role_release_at(aged, NOW, last_modified="") == _ts(26)
    # Strictly newer -> record changed -> window read -> 26 h release is out -> None.
    assert R.latest_role_release_at(aged, NOW, last_modified=_ts(1)) is None
    # An in-window newest release is held regardless of the changed-signal.
    negs = [_role_neg(30), _role_neg(2)]
    assert R.latest_role_release_at(negs, NOW, last_modified=None) == _ts(2)
    assert R.latest_role_release_at(negs, NOW, last_modified="not-a-date") == _ts(2)


def test_a_reducer_release_creates_no_worker_hold():
    """ D2: an explicit non-worker releaser's decline says nothing about
    workers. Two reducer releases hold nothing; a mixed set counts only the worker."""
    reducer = [_role_neg(30, role="reducer"), _role_neg(2, role="reducer")]
    assert R.latest_role_release_at(reducer, NOW, last_modified=_ts(2)) is None
    assert R.latest_role_release_at(reducer, NOW) is None
    # Mixed: the reducer one is ignored, the worker one is the only release -> window.
    mixed = [_role_neg(30, role="reducer"), _role_neg(2, role="worker")]
    assert R.latest_role_release_at(mixed, NOW, last_modified=_ts(2)) == _ts(2)
    # A lone explicit reducer release never holds, even in-window.
    assert R.latest_role_release_at([_role_neg(2, role="reducer")], NOW) is None


def test_a_legacy_entry_with_no_role_counts_as_a_worker_release():
    """Constraint 3: an entry written before the role field reads None and must hold
    exactly as today, so no existing in-window goal suddenly becomes visible."""
    legacy = [{"box": "zc-11", "agent": "alpha", "kind": "role", "reason": "r",
               "at": _ts(2)}]                       # no "role" key
    assert R.latest_role_release_at(legacy, NOW) == _ts(2)
    # Two legacy releases hold durably too (None is worker-equivalent).
    legacy2 = [{"box": "a", "kind": "role", "at": _ts(30)},
               {"box": "b", "kind": "role", "at": _ts(2)}]
    assert R.latest_role_release_at(legacy2, NOW, last_modified=_ts(2)) == _ts(2)


def test_the_recurring_worker_close_escape_precedes_the_durable_hold():
    """Constraint 1: a recurring goal a worker closed is never held, even with three
    worker releases and an old last_modified. The escape runs FIRST."""
    negs = [_role_neg(30, role="worker"), _role_neg(20), _role_neg(2, role="worker")]
    assert R.latest_role_release_at(negs, NOW, recurring=True,
                                    completed_by_role="worker",
                                    last_modified=_ts(40)) is None


def test_score_goal_threads_last_modified_into_the_durable_hold():
    """The emitter passes the goal's own last_modified, so the walk sees the durable
    hold. A twice-released goal with no change stays held past the window; a record
    change lifts it."""
    gs._ACTIVE_DIRECTIVES = []
    negs = [_role_neg(30), _role_neg(2)]

    def emit(**extra):
        goal = {"id": "g-x-5", "title": "t", "priority": "HIGH", "release_negatives": negs}
        goal.update(extra)
        cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
        return gs.score_goal(cand, {}, [], [])

    # No record change: held durably (the newest release is 2 h old, in-window too,
    # but the point is the hold survives once last_modified is not newer).
    held = emit(last_modified=_ts(2))
    assert held["role_release_at"] == _ts(2)
    # A record change after the newest release lifts it; the release is now >24 h old.
    lifted = emit(last_modified=_ts(1))
    assert "role_release_at" not in lifted


# ---- locus releases, per box () -----------------------------------
#
# A Body that claims a goal its box cannot serve releases it with kind locus, and
# the entry's `box` is the releasing box. score_goal emits the in-window boxes as
# a SPARSE row key, so a worker's walk on one of THOSE boxes can skip the row.

def test_locus_release_boxes_names_each_in_window_box_once_sorted():
    negs = [_neg("locus", 2, box="box-b"), _neg("locus", 5, box="box-a"),
            _neg("locus", 9, box="box-b")]
    assert R.locus_release_boxes(negs, NOW) == ["box-a", "box-b"]


def test_only_kind_locus_counts_for_the_box_list():
    """A role release says this is not WORKER work; a progress or untyped one says
    nothing about the box. Neither is a statement that this box lacks a tool."""
    others = [_neg(k, 1) for k in ("progress", "not-due", "other", "capability", "role")]
    others.append({"box": "box-b", "at": _ts(1)})       # legacy untyped entry
    assert R.locus_release_boxes(others, NOW) == []
    assert R.locus_release_boxes(others + [_neg("locus", 1, box="box-b")], NOW) == ["box-b"]


def test_the_locus_window_has_an_edge_and_is_a_parameter():
    assert R.LOCUS_RELEASE_WINDOW_HOURS == 24.0
    assert R.locus_release_boxes([_neg("locus", 23.9, box="box-b")], NOW) == ["box-b"]
    assert R.locus_release_boxes([_neg("locus", 24.1, box="box-b")], NOW) == []
    assert R.locus_release_boxes([_neg("locus", 2, box="box-b")], NOW, window_hours=1) == []


def test_a_locus_entry_with_no_usable_box_or_date_is_skipped_never_counted():
    """'unknown' is the release writer's fallback when gethostname fails: it names no box."""
    junk = [_neg("locus", 1, box=""), _neg("locus", 1, box="unknown"),
            _neg("locus", 1, box=None), _neg("locus", 1, box="  "),
            {"kind": "locus", "box": "box-b", "at": "not-a-date"},
            {"kind": "locus", "box": "box-b"}, "prose", None, 7]
    assert R.locus_release_boxes(junk, NOW) == []
    for bad in (None, "x", {}, 5):
        assert R.locus_release_boxes(bad, NOW) == []


def test_score_goal_emits_locus_release_boxes_only_for_a_recent_locus_release():
    """guard-1362: the EMITTER carries the key, and it is sparse."""
    gs._ACTIVE_DIRECTIVES = []
    now = datetime.datetime.now()
    recent = (now - datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    old = (now - datetime.timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S")

    def emit(**extra):
        goal = {"id": "g-x-4", "title": "t", "priority": "HIGH"}
        goal.update(extra)
        cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
        return gs.score_goal(cand, {}, [], [])

    plain = emit()
    released = emit(release_negatives=[{"box": "box-a", "agent": "alpha",
                                        "kind": "locus", "reason": "r", "at": recent}])
    assert released["locus_release_boxes"] == ["box-a"]
    # : e8911fa148 () added the sparse durable key; this goal has no
    # last_modified, so the hold applies fail-open and both keys appear (guard-4223).
    assert set(released) - set(plain) == {"locus_release_boxes", "locus_durable_boxes"}
    assert set(plain) - set(released) == set()

    for extra in ({},
                  {"release_negatives": [{"kind": "locus", "box": "box-a", "at": old}]},
                  {"release_negatives": [{"kind": "role", "box": "box-a", "at": recent}]}):
        assert "locus_release_boxes" not in emit(**extra), extra


# ---- the frozen-clock seam ( follow-up; the time-bomb regression) ----

def test_the_floor_honours_an_injected_clock(monkeypatch):
    """`now=` must actually REACH live_worker_count's freshness comparison.

    THE DEFECT THIS PINS, measured on cc-08 2026-09-03: apply_reducer_only_floor
    hardcoded datetime.now() while this file anchors its fixture rows to the
    frozen NOW above. live_worker_count drops rows older than claim_fresh_hours
    (6h), so the fixtures were fresh only while real-now sat inside 6h of NOW --
    the file passed 25/25 the morning it was authored and went 4-red the same
    evening, then stayed red forever, with NO code change in between. A red that
    switches on by calendar reads as a genuine regression to whoever meets it
    next, and it cost a reducer a pristine-worktree baseline run to rule out.

    Dropping the parameter is already caught (the `now=NOW` call in _floor would
    raise TypeError). This pins the OTHER half -- accepting the parameter and
    then ignoring it, which is silent. Both rows below are 1h before NOW and
    therefore STALE against any real wall clock after NOW+7h; the count can only
    reach the threshold if the injected clock is the one being compared against.
    """
    picked, status = _floor(
        monkeypatch, body_role=None, sid=SID, running_sid=SID,
        team_state=_team_state(("a", "s0", 1), ("a", "s1", 1), ("a", "s2", 1)),
        rows=_rows(("g-1-1", None, "reducer"), ("g-1-2", None, None)))
    assert status["live_workers"] == 3, (
        "injected clock was ignored -- freshness compared against the wall clock")
    assert status["branch"] == R.BRANCH_PREFER_REDUCER_ONLY
    assert picked is not None and picked["goal_id"] == "g-1-1"


# ─── the SINGLE-EXIT emit: one record per call, on EVERY exit () ────
#
# These two pin the  shape. The defect they guard against is a single
# refactor: hoisting the `_append_policy_diary` call back ABOVE the four returns
# so it can be "unconditional" again. At that position `picked` and `yielded` do
# not exist yet, so the row names the BRANCH and never the CONSEQUENCE — which
# made six consecutive above-threshold iterations byte-identical between "the
# reducer took reducer-only work" and "the floor yielded and something else was
# picked" (, measured 2026-09-14). The existing tripwire at
# test_worker_skill_eligibility.py:284 is a source grep and cannot express the
# raise case, which is the one that discriminates.


def _record_sink(monkeypatch):
    """Capture emitted rows. Overrides the autouse `_isolate` no-op stub, which
    still guarantees nothing reaches the live agent's append-only store."""
    seen = []
    monkeypatch.setattr(gs, "_append_policy_diary",
                        lambda entry, agent_dir: seen.append(entry))
    return seen


def test_every_return_path_emits_exactly_one_record(monkeypatch):
    """All four returns, asserted after EACH call rather than once at the end.

    A single end-of-loop total would let a path that emits twice be cancelled by
    a path that emits none — the two failure modes this is meant to separate.
    """
    seen = _record_sink(monkeypatch)
    cases = (
        # label, live workers, rows, prior_hoist, branch, picked, yielded
        ("below-threshold", 1, _rows(("g-1-1", None, "reducer")), False,
         R.BRANCH_BELOW_THRESHOLD, None, False),
        ("not-scored", 4, [], False,
         R.BRANCH_PREFER_REDUCER_ONLY, None, False),
        ("no-nominees-inert", 4, _rows(("g-1-1", None, None)), False,
         R.BRANCH_PREFER_REDUCER_ONLY, None, False),
        ("prior-hoist-yielded", 4, _rows(("g-1-1", None, "reducer")), True,
         R.BRANCH_PREFER_REDUCER_ONLY, None, True),
        ("picked", 4, _rows(("g-1-1", None, "reducer")), False,
         R.BRANCH_PREFER_REDUCER_ONLY, "g-1-1", False),
    )
    for label, n, rows, prior, branch, picked, yielded in cases:
        del seen[:]
        _floor(monkeypatch, body_role=None, sid=SID, running_sid=SID,
               team_state=_team_state(*[("a", f"s{i}", 1) for i in range(n)]),
               rows=rows, prior_hoist=prior)
        assert len(seen) == 1, (
            f"{label}: expected exactly ONE record per call, got {len(seen)}")
        entry = seen[0]
        rsp = entry["reducer_selection_policy"]
        assert entry["entry_type"] == "decision", label
        assert rsp["branch"] == branch, label
        assert rsp["picked"] == picked, label
        assert rsp["yielded"] is yielded, label


def test_a_record_is_written_even_when_the_body_RAISES(monkeypatch):
    """THE discriminating case, and the reason a source grep will not do.

    On an early raise the locals (`detail`, `decision`, `nominees`, `picked`)
    never come into existence. An emit that read them would itself raise inside
    `finally`, destroying BOTH the record and the original traceback. Reading
    every value off the accumulated `status` dict is what makes the row
    survivable, and only this test can tell the two implementations apart.

    The raise PROPAGATES from this function by design: the call site wraps the
    whole block in `except Exception` and prints a defensive diagnostic, so
    fail-open is the CALLER's property, not this function's. Pinning the
    propagation here keeps a future in-function swallow from silently removing
    that diagnostic.
    """
    seen = _record_sink(monkeypatch)
    monkeypatch.setattr(gs, "_reducer_policy_inputs",
                        lambda agent_dir: (None, SID, SID))
    monkeypatch.setattr(gs, "REDUCER_SELECTION_CONFIG", dict(R.DEFAULTS))

    def _explode():
        raise RuntimeError("team-state read exploded")

    # _load_team_state_cached() runs AFTER status["role"] is assigned (so the
    # emit's role guard passes) and BEFORE any other status field is populated —
    # exactly the window where the row must fall back on initialised values.
    monkeypatch.setattr(gs, "_load_team_state_cached", _explode)

    with pytest.raises(RuntimeError, match="team-state read exploded"):
        gs.apply_reducer_only_floor(_rows(("g-1-1", None, "reducer")), None,
                                    now=NOW)

    assert len(seen) == 1, (
        "the finally-block emit must survive an escaping exception")
    entry = seen[0]
    rsp = entry["reducer_selection_policy"]
    assert entry["entry_type"] == "decision"
    assert rsp["branch"] is None, "no branch was decided before the raise"
    assert rsp["picked"] is None and rsp["yielded"] is False
    assert rsp["live_workers"] == 0
    assert rsp["stale_rows_ignored"] is None
    assert rsp["undated_rows_ignored"] is None
    assert rsp["reducer_only_rows_unclaimable"] == 0
    assert rsp["unclaimable"] == []


# ─── the claimable filter () ──────────────────────────────────────
#
# The floor's nominees used to be every reducer-only row in the pool. A routed-
# away row can be IN the pool (collect_candidates' idle-owner and cadence rescue
# doors), and measured 2026-09-23 (zeta, cc-02) the floor hoisted  --
# intended_agent=alpha -- into zeta's top slot while alpha alone held the live
# Bodies: claim -> takeover_refused -> release -> the same row next iteration.
# The filter reuses _strategic_focus_claimable, so these pin ROUTING OUTCOMES in
# both directions, not a second predicate.

ROSTER = ["alpha", "bravo", "echo", "foxtrot", "zeta"]


@pytest.fixture
def _pinned_roster(monkeypatch):
    """routes_away_from reads the LIVE roster on every call. Pin it, or a box
    whose team-state lacks a name answers these routing assertions differently."""
    import aspirations
    monkeypatch.setattr(aspirations, "_get_active_agents", lambda: list(ROSTER))


def _routed(*specs):
    """specs: (goal_id, executable_by_role, intended_agent)."""
    return [{"goal_id": g, "skill": None, "executable_by_role": r,
             "intended_agent": ia, "routed_to_me": False, "score": 10.0 - i}
            for i, (g, r, ia) in enumerate(specs)]


def _floor_as(monkeypatch, agent, rows, prior_hoist=False, team_state=None):
    """The floor as `agent`'s reducer with five live alpha Bodies unless
    `team_state` says otherwise. agent_dir is read only for its NAME:
    _reducer_policy_inputs is stubbed, so nothing on disk is touched."""
    monkeypatch.setattr(gs, "_reducer_policy_inputs",
                        lambda agent_dir: (None, SID, SID))
    monkeypatch.setattr(gs, "_load_team_state_cached", lambda: team_state or _team_state(
        *[("alpha", f"s{i}", 1) for i in range(5)]))
    monkeypatch.setattr(gs, "REDUCER_SELECTION_CONFIG", dict(R.DEFAULTS))
    return gs.apply_reducer_only_floor(
        rows, Path("/nonexistent/agents") / agent,
        prior_hoist_fired=prior_hoist, now=NOW)


def test_a_row_routed_to_another_agent_is_skipped_for_the_next_claimable_one(
        monkeypatch, _pinned_roster):
    """The measured case: zeta's reducer, alpha's carrier row ranked first."""
    rows = _routed(("g-1-1", None, None),
                   ("g-306-284", "reducer", "alpha"),
                   ("g-2-2", "reducer", "either"))
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is not None and picked["goal_id"] == "g-2-2"
    assert rows[0]["goal_id"] == "g-2-2"
    routed_away = next(r for r in rows if r["goal_id"] == "g-306-284")
    assert "reducer_only_pick" not in routed_away
    assert status["reducer_only_rows"] == 2
    assert status["reducer_only_rows_unclaimable"] == 1
    assert status["unclaimable"] == [
        {"goal_id": "g-306-284", "intended_agent": "alpha"}]


def test_when_every_reducer_only_row_is_routed_away_the_floor_is_inert(
        monkeypatch, _pinned_roster):
    """No claimable nominee returns the inert None and leaves the order alone.
    Before the fix the floor hoisted the refused row here."""
    rows = _routed(("g-1-1", None, None), ("g-306-284", "reducer", "alpha"))
    before = [dict(r) for r in rows]
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is None and status["picked"] is None
    assert rows == before
    assert status["reducer_only_rows"] == 1
    assert status["reducer_only_rows_unclaimable"] == 1


@pytest.mark.parametrize("ia", [None, "", "either", "zeta", "no-such-agent"])
def test_self_either_unset_and_off_roster_rows_are_still_nominated(
        monkeypatch, _pinned_roster, ia):
    """The other direction (guard-6106): the permissive values stay AVAILABLE.
    'no-such-agent' is off every roster (a real name like 'delta' sits on the
    conftest fixture roster, whose autouse pin of aspirations._valid_intended_agents
    sits above this test's own _get_active_agents pin), and a value naming nobody
    routes nowhere (g-115-3482), so it is claimable like 'either'."""
    rows = _routed(("g-1-1", None, None), ("g-2-2", "reducer", ia))
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is not None and picked["goal_id"] == "g-2-2"
    assert status["reducer_only_rows_unclaimable"] == 0
    assert status["unclaimable"] == []


def test_the_same_row_is_still_nominated_for_the_agent_it_is_routed_to(
        monkeypatch, _pinned_roster):
    """The filter keys on WHO is selecting:  stays alpha's floor pick."""
    rows = _routed(("g-1-1", None, None), ("g-306-284", "reducer", "alpha"))
    picked, status = _floor_as(monkeypatch, "alpha", rows)
    assert picked is not None and picked["goal_id"] == "g-306-284"
    assert status["reducer_only_rows_unclaimable"] == 0


def test_the_emitted_row_carries_the_routing_the_filter_reads(
        monkeypatch, _pinned_roster):
    """guard-920 / guard-5921: drive the REAL emitter. Hand-built rows prove the
    predicate, never that score_goal hands the floor intended_agent."""
    gs._ACTIVE_DIRECTIVES = []
    rows = []
    for gid, ia in (("g-306-284", "alpha"), ("g-2-2", "either")):
        goal = {"id": gid, "title": "t", "priority": "HIGH",
                "executable_by_role": "reducer", "intended_agent": ia}
        rows.append(gs.score_goal(
            {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"},
            {}, [], []))
    assert rows[0]["intended_agent"] == "alpha"
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is not None and picked["goal_id"] == "g-2-2"
    assert status["reducer_only_rows_unclaimable"] == 1


def test_the_diary_row_carries_the_exclusion_on_every_reducer_call(
        monkeypatch, _pinned_roster):
    """guard-3211: the excluded count is recorded when it is ZERO too, so a
    filter that excluded nothing and a missing filter read differently."""
    seen = _record_sink(monkeypatch)
    _floor_as(monkeypatch, "zeta", _routed(("g-2-2", "reducer", "either")))
    _floor_as(monkeypatch, "zeta", _routed(("g-306-284", "reducer", "alpha")))
    assert [e["reducer_selection_policy"]["reducer_only_rows_unclaimable"]
            for e in seen] == [0, 1]
    assert seen[1]["reducer_selection_policy"]["unclaimable"] == [
        {"goal_id": "g-306-284", "intended_agent": "alpha"}]
    assert seen[1]["reducer_selection_policy"]["picked"] is None
    assert "unclaimable=1" in seen[1]["content"]


# ─── agent-only rows while the agent runs no Body of its own () ───
#
# The threshold counts every agent's workers, but a row routed only to this agent
# has none of them as a taker: measured 2026-11-29, five HIGH rows routed to a
# reducer with no Bodies waited 24-35 h while the floor promoted reducer-only rows
# over them. These pin both directions.


def _starved(ia="zeta", source="world", **extra):
    """A higher-scored ordinary row above a lower-scored reducer-only row."""
    ordinary = {"goal_id": "g-9-1", "skill": None, "executable_by_role": None,
                "intended_agent": ia, "source": source, "score": 12.0, **extra}
    reducer = {"goal_id": "g-9-2", "skill": None, "executable_by_role": "reducer",
               "intended_agent": "either", "source": "world", "score": 9.0}
    return [ordinary, reducer]


def test_a_row_only_this_reducer_can_claim_is_not_displaced_by_the_floor(
        monkeypatch, _pinned_roster):
    seen = _record_sink(monkeypatch)
    rows = _starved()
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is not None and picked["goal_id"] == "g-9-1"
    assert rows[0]["goal_id"] == "g-9-1"
    assert status["own_live_workers"] == 0 and status["agent_only_nominees"] == 1
    record = seen[0]["reducer_selection_policy"]
    assert record["own_live_workers"] == 0 and record["agent_only_nominees"] == 1


def test_a_row_anyone_can_claim_still_gets_the_reducer_only_hoist(
        monkeypatch, _pinned_roster):
    """The control: the same pool with intended_agent either. Workers can take
    that row, so the floor promotes the reducer-only row as before."""
    rows = _starved(ia="either")
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is not None and picked["goal_id"] == "g-9-2"
    assert rows[0]["goal_id"] == "g-9-2"
    assert status["agent_only_nominees"] == 0


@pytest.mark.parametrize("own_row, expected", [
    (("zeta", "z1", 1), "g-9-2"),    # a live Body of its own can take the row
    (("zeta", "z1", 30), "g-9-1"),   # a stale row is not a live Body
    (("zeta", SID, 1), "g-9-1"),     # the reducer's own row is not a worker
])
def test_only_a_live_worker_body_of_its_own_keeps_the_old_nominee_set(
        monkeypatch, _pinned_roster, own_row, expected):
    team = _team_state(*[("alpha", f"s{i}", 1) for i in range(5)], own_row)
    picked, _status = _floor_as(monkeypatch, "zeta", _starved(), team_state=team)
    assert picked is not None and picked["goal_id"] == expected


def test_a_row_in_the_agents_own_queue_counts_as_its_own(monkeypatch, _pinned_roster):
    picked, status = _floor_as(monkeypatch, "zeta", _starved(ia=None, source="agent"))
    assert picked["goal_id"] == "g-9-1" and status["agent_only_nominees"] == 1


def test_a_row_routed_away_is_never_an_agent_only_nominee(monkeypatch, _pinned_roster):
    picked, status = _floor_as(monkeypatch, "zeta", _starved(ia="alpha", source="agent"))
    assert picked["goal_id"] == "g-9-2" and status["agent_only_nominees"] == 0


@pytest.mark.parametrize("marker, value", [
    ("not_due_release_at", "2026-09-03T11:00:00"),
    ("locus_release_boxes", ["box-1"]),
    ("other_release_boxes", ["box-1"]),
])
def test_a_just_released_row_is_not_handed_back(monkeypatch, _pinned_roster,
                                               marker, value):
    picked, status = _floor_as(monkeypatch, "zeta", _starved(**{marker: value}))
    assert picked["goal_id"] == "g-9-2" and status["agent_only_nominees"] == 0


def test_the_emitted_row_carries_what_the_agent_only_test_reads(
        monkeypatch, _pinned_roster):
    """guard-920 / guard-5921: drive the REAL emitter for routing and source."""
    gs._ACTIVE_DIRECTIVES = []
    rows = []
    for gid, ia, role, source in (("g-9-1", "zeta", None, "world"),
                                  ("g-9-3", None, None, "agent"),
                                  ("g-9-2", "either", "reducer", "world")):
        goal = {"id": gid, "title": "t", "priority": "HIGH",
                "executable_by_role": role, "intended_agent": ia}
        rows.append(gs.score_goal(
            {"goal": goal, "aspiration": {"id": "asp-x"}, "source": source},
            {}, [], []))
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked["goal_id"] == "g-9-1"
    assert status["agent_only_nominees"] == 2


def test_the_banner_says_when_agent_only_rows_competed(monkeypatch, _pinned_roster,
                                                       capsys):
    picked, status = _floor_as(monkeypatch, "zeta", _starved())
    gs.emit_reducer_only_floor_banner(picked, status)
    assert "1 row(s) only it can claim" in capsys.readouterr().err
    picked, status = _floor_as(monkeypatch, "zeta", _starved(ia="either"))
    gs.emit_reducer_only_floor_banner(picked, status)
    assert "only it can claim" not in capsys.readouterr().err


# ─── role-released rows: a worker's role hand-back has a taker () ───
#
# A worker Body that declines a row with kind role stamps nothing on the goal, so
# the row was no nominee here, yet every worker walk drops it for a day. Measured
# 2026-12-14:  sat pending and unclaimed through a morning in which
# seven worker Bodies parked, while this floor promoted declared rows over it.


def _handed_back(**extra):
    """A higher-scored ordinary row above a lower-scored row a worker released on
    role grounds; anyone may claim either (intended_agent either)."""
    ordinary = {"goal_id": "g-8-1", "skill": None, "executable_by_role": None,
                "intended_agent": "either", "source": "world", "score": 12.0}
    released = {"goal_id": "g-8-2", "skill": None, "executable_by_role": None,
                "intended_agent": "either", "source": "world", "score": 9.0,
                "role_release_at": _ts(2), **extra}
    return [ordinary, released]


def test_is_role_released_nominee_reads_the_release_keys():
    assert R.is_role_released_nominee({"role_release_at": _ts(1)}) is True
    assert R.is_role_released_nominee({"role_release_at": None}) is False
    assert R.is_role_released_nominee({}) is False
    assert R.is_role_released_nominee(None) is False
    for marker, value in (("not_due_release_at", _ts(1)),
                          ("locus_release_boxes", ["box-1"]),
                          ("other_release_boxes", ["box-1"])):
        assert R.is_role_released_nominee(
            {"role_release_at": _ts(1), marker: value}) is False, marker


def test_a_role_released_row_is_promoted_by_the_reducer_floor(
        monkeypatch, _pinned_roster):
    seen = _record_sink(monkeypatch)
    rows = _handed_back()
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is not None and picked["goal_id"] == "g-8-2"
    assert rows[0]["goal_id"] == "g-8-2" and picked["reducer_only_pick"] is True
    assert status["role_released_rows"] == 1 and status["reducer_only_rows"] == 0
    assert seen[0]["reducer_selection_policy"]["role_released_rows"] == 1


def test_without_the_role_release_the_same_pool_leaves_the_floor_inert(
        monkeypatch, _pinned_roster):
    """The control: the same pool minus role_release_at is the old inert case."""
    rows = _handed_back()
    del rows[1]["role_release_at"]
    before = [dict(r) for r in rows]
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is None and rows == before
    assert status["role_released_rows"] == 0


@pytest.mark.parametrize("marker, value", [
    ("not_due_release_at", "2026-09-03T11:00:00"),
    ("locus_release_boxes", ["box-1"]),
    ("other_release_boxes", ["box-1"]),
])
def test_a_role_released_row_also_let_go_otherwise_is_not_promoted(
        monkeypatch, _pinned_roster, marker, value):
    picked, status = _floor_as(monkeypatch, "zeta", _handed_back(**{marker: value}))
    assert picked is None and status["role_released_rows"] == 0


def test_declared_and_role_released_rows_compete_in_score_order(
        monkeypatch, _pinned_roster):
    declared = {"goal_id": "g-8-3", "skill": None, "executable_by_role": "reducer",
                "intended_agent": "either", "source": "world", "score": 10.0}
    rows = _handed_back()
    rows.insert(1, dict(declared))      # 12 ordinary, 10 declared, 9 role-released
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked["goal_id"] == "g-8-3"
    assert status["reducer_only_rows"] == 1 and status["role_released_rows"] == 1
    rows = _handed_back()
    rows[1]["score"] = 11.0
    rows.append(dict(declared))         # 12 ordinary, 11 role-released, 10 declared
    picked, _status = _floor_as(monkeypatch, "zeta", rows)
    assert picked["goal_id"] == "g-8-2"


def test_a_role_released_row_routed_away_is_not_promoted(monkeypatch, _pinned_roster):
    rows = _handed_back()
    rows[1]["intended_agent"] = "alpha"
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is None
    assert status["role_released_rows"] == 1
    assert status["reducer_only_rows_unclaimable"] == 1


def test_a_worker_never_promotes_a_role_released_row(monkeypatch):
    rows = _handed_back()
    before = [dict(r) for r in rows]
    picked, status = _floor(
        monkeypatch, body_role="worker", sid="w", running_sid="w",
        team_state=_team_state(*[("alpha", f"s{i}", 1) for i in range(5)]),
        rows=rows)
    assert picked is None and rows == before
    assert status["branch"] == R.BRANCH_NOT_REDUCER


def test_the_emitted_row_carries_what_the_role_released_test_reads(
        monkeypatch, _pinned_roster):
    """guard-920 / guard-5921: drive the REAL emitter from the goal's own
    release_negatives, as score_goal reads them at select time."""
    gs._ACTIVE_DIRECTIVES = []
    recent = (datetime.datetime.now() - datetime.timedelta(hours=2)).strftime(
        "%Y-%m-%dT%H:%M:%S")
    rows = []
    for gid, negs in (("g-8-1", []),
                      ("g-8-2", [{"box": "zc-07", "agent": "alpha", "kind": "role",
                                  "role": "worker", "reason": "r", "at": recent}])):
        goal = {"id": gid, "title": "t", "priority": "HIGH",
                "intended_agent": "either", "release_negatives": negs}
        rows.append(gs.score_goal(
            {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"},
            {}, [], []))
    picked, status = _floor_as(monkeypatch, "zeta", rows)
    assert picked is not None and picked["goal_id"] == "g-8-2"
    assert status["role_released_rows"] == 1


def test_the_banner_says_when_role_released_rows_competed(monkeypatch, _pinned_roster,
                                                          capsys):
    picked, status = _floor_as(monkeypatch, "zeta", _handed_back())
    gs.emit_reducer_only_floor_banner(picked, status)
    assert "1 row(s) a worker Body handed back on role grounds" in (
        capsys.readouterr().err)


# ─── the record the claim gate checks () ───

def _floor_in(monkeypatch, tmp_path, rows, body_role=None, prior_hoist=True):
    """The floor as alpha's reducer over an existing agent dir, so it writes its record."""
    agent_dir = tmp_path / "alpha"
    agent_dir.mkdir()
    monkeypatch.setattr(gs, "_agent_is_resident", lambda: True)
    monkeypatch.setattr(gs, "_reducer_policy_inputs", lambda d: (body_role, SID, SID))
    monkeypatch.setattr(gs, "_load_team_state_cached",
                        lambda: _team_state(*[("a", f"s{i}", 1) for i in range(4)]))
    monkeypatch.setattr(gs, "REDUCER_SELECTION_CONFIG", dict(R.DEFAULTS))
    picked, status = gs.apply_reducer_only_floor(rows, agent_dir,
                                                 prior_hoist_fired=prior_hoist, now=NOW)
    return picked, status, agent_dir / "sessions" / SID / "reducer-policy.json"


def test_a_yield_records_the_nominees_the_claim_gate_accepts(monkeypatch, tmp_path,
                                                            _pinned_roster, capsys):
    rows = _rows(("g-1-1", None, None), ("g-2-2", None, "reducer"))
    picked, status, record = _floor_in(monkeypatch, tmp_path, rows)
    assert picked is None and status["yielded"] is True
    doc = json.loads(record.read_text(encoding="utf-8"))
    assert (doc["branch"], doc["nominees"], doc["yielded"], doc["sid"]) == (
        R.BRANCH_PREFER_REDUCER_ONLY, ["g-2-2"], True, SID)
    # Round trip: the gate accepts the code for the nominee against this very record.
    svg = _load("scorer_verdict_gate_rsp", "scorer-verdict-gate.py")
    verdict = {"top_goal_id": "g-1-1", "ts": NOW.strftime(svg.TS_FMT)}
    assert svg._classify(verdict, "g-2-2", "reducer-policy", NOW,
                         reducer_policy=doc)[0] == "reducer_policy_pick"
    gs.emit_reducer_only_floor_banner(picked, status)
    assert "--deviation reducer-policy" in capsys.readouterr().err


def test_a_worker_writes_no_policy_record(monkeypatch, tmp_path):
    _, _, record = _floor_in(monkeypatch, tmp_path, _rows(("g-1-1", None, "reducer")),
                             body_role="worker")
    assert not record.exists()
