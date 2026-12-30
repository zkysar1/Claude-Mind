"""groom.py — the B4 grooming engine (; goal-intake-management.md §5-6).

What the goal names, each pinned below: the promote cap is unexceedable by
construction, ledger rows carry the §5 schema and the read API samples them
reproducibly, move-on-touch moves exactly what §5 allows and moves BEFORE it
writes, and a fresh touch keeps a candidate out of every other groomer's bite.
The daemon half of the re-home (byte-identical adopted copy, pointer shape,
pointer-aware lookups over HTTP) is pinned in
mind_api/tests/test_rehome_goal_endpoint.py.
"""
import ast
import copy
import datetime
import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

import _paths
import aspirations
import coordination_merge
import groom
from _runtime_bash import bash_cmd
from _sweep_write_guard import PROV_AUTHORITATIVE, _find_goal as sweep_find_goal
from gates import candidate_transition as ct

SCRIPTS = Path(groom.__file__).resolve().parent

AGENT = "agent-a"
ROSTER = "agent-a,agent-b,agent-c"
NOW = datetime.datetime(2026, 10, 1, 12, 0, 0)
STAMP = "2026-10-01T12:00:00"


def _goal(gid, **kw):
    g = {"id": gid, "title": f"title {gid}", "status": "candidate",
         "recurring": False, "created": "2026-09-01"}
    g.update(kw)
    return g


class FakeDaemon:
    """The daemon reduced to what groom.py touches. update-goal enforces the §2
    table and appends B1c's ledger row on a committed candidate transition,
    exactly as the real write path does; lookups prefer the live copy over a
    rehome pointer, as aspirations_write._find_goal now does."""

    def __init__(self, asps, world):
        self.asps, self.world, self.calls = asps, world, []
        self.bodies = {}   # goal id -> the status body groom actually sent
        # : False models a daemon that predates the progress_note
        # companion: it ignores the key and still answers 200 (guard-5505).
        self.knows_progress = True
        self.fallback_fails = False

    def find(self, gid):
        pointer = None
        for a in self.asps:
            for g in a["goals"]:
                if g["id"] == gid:
                    if g["status"] != "superseded":
                        return a, g
                    pointer = pointer or (a, g)
        return pointer

    def read(self, source):
        return copy.deepcopy(self.asps)

    def reread(self, source, gid):
        hit = self.find(gid)
        return (copy.deepcopy(hit[1]) if hit else None), PROV_AUTHORITATIVE

    def update_goal(self, gid, field, value, source="world"):
        self.calls.append(("update", gid, field))
        _asp, g = self.find(gid)
        if field != "status":
            g[field] = value
            return {"ok": True, "goal": copy.deepcopy(g)}
        new, note = value["value"], value.get("outcome_note")
        progress = value.get("progress_note") if self.knows_progress else None
        self.bodies[gid] = dict(value)
        prev = g["status"]
        prev_note = g.get("outcome_note")
        if prev == "candidate" and not ct.evaluate(prev, new)["allowed"]:
            raise groom._rt.RtError("refused", status=400,
                                    body=json.dumps({"error": "candidate_transition_forbidden"}))
        g["status"] = new
        if note is not None:
            g["outcome_note"] = note
        if progress is not None:
            # the companion APPENDS, through the same helpers both real write paths use
            text, err = ct.progress_companion(progress)
            assert err is None, err
            g["progress_note"], err = ct.append_progress(g.get("progress_note"), text)
            assert err is None, err
        if prev == "candidate":
            # : the real write path validates the writer's half of the
            # row with ct.caller_channel and merges it, so the verdict groom names
            # reaches the ledger. Mirror that, or this fake could never see it.
            cc_verdict, cc_evidence, cc_err = ct.caller_channel(
                new, value.get("ledger_evidence"), value.get("ledger_verdict"))
            assert cc_err is None, cc_err
            # the real row records the note the goal holds once the write lands
            evidence = {"outcome_note": note if note is not None else prev_note,
                        **cc_evidence}
            if progress is not None:
                evidence["progress_note"] = progress
            ct.append_ledger(self.world, goal_id=gid, new_status=new, agent=AGENT,
                             verdict=cc_verdict, evidence=evidence)
        return {"ok": True, "goal": copy.deepcopy(g)}

    def rehome(self, gid, to_asp, reason=None, source="world", dry_run=False):
        self.calls.append(("rehome", gid, to_asp))
        src, g = self.find(gid)
        target = next(a for a in self.asps if a["id"] == to_asp)
        target["goals"].append(dict(g, rehomed_from=src["id"]))
        g["status"], g["rehomed_to"] = "superseded", to_asp
        return {"ok": True, "goal_id": gid, "from_asp": src["id"], "to_asp": to_asp,
                "adopted_new": True}

    def survivor_pointer(self, survivor, source, goal, evidence, ts):
        self.calls.append(("pointer", survivor, goal["id"]))
        return True, ""

    def progress_fallback(self, source, goal_id, marker, text):
        """goal-field-append reduced to its contract: PRE, a blank line, TEXT, then
        the marker's sentinel line. Never a subprocess, so no test reaches a store."""
        self.calls.append(("append", goal_id, marker))
        if self.fallback_fails:
            return False, "refused by the fake"
        _asp, g = self.find(goal_id)
        pre = g.get("progress_note") or ""
        g["progress_note"] = ((pre + "\n\n" if pre else "") + text + "\n"
                              + groom._gfa().sentinel_for(marker))
        return True, ""


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")  # let ct.append_ledger write (to tmp)
    monkeypatch.setattr(groom, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(_paths, "agents_root", lambda: tmp_path / "agents")  # no real agent ledger
    monkeypatch.setattr(groom, "AGENT_NAME", AGENT)
    monkeypatch.setattr(groom, "_now", lambda: NOW)
    monkeypatch.setattr(groom, "load_config", lambda: (dict(groom.SPEC_DEFAULTS), "test"))
    monkeypatch.setattr(groom, "load_role_multipliers", lambda: {
        "agent-a": {"framework": 1.5, "research": 1.5, "product": 0.8, "unclassified": 0.3},
        "agent-b": {"product": 1.5, "framework": 1.0},
        "agent-c": {"hygiene": 1.5}})
    # every bite reads the focus to order on: no focus unless a test names one, and no daemon
    monkeypatch.setattr(groom, "focus_directive", lambda: ([], {}))
    # the promote door resolves each cited id against the board, the queues' archives and the rb and
    # guard stores (): no test here builds those, so every cite resolves unless a test
    # names its own resolver
    monkeypatch.setattr(groom, "live_cite_resolver",
                        lambda source, asps, now=None: (lambda ids: ([], [])))

    def install(asps):
        d = FakeDaemon(asps, tmp_path)
        monkeypatch.setattr(groom, "read_aspirations", d.read)
        monkeypatch.setattr(groom, "reread", d.reread)
        monkeypatch.setattr(groom, "append_survivor_pointer", d.survivor_pointer)
        monkeypatch.setattr(groom, "append_progress_block", d.progress_fallback)
        monkeypatch.setattr(groom._rt, "aspirations_update_goal", d.update_goal)
        monkeypatch.setattr(groom._rt, "aspirations_rehome_goal", d.rehome)
        return d
    return install


#: a valid necessity for the tests about caps, pressure and relief, which are not about it
NEED = ("--necessity", "owner", "--cites", "msg-20261001-110000-agent-b-1")
#: the line that necessity puts at the head of a promote's block
NEED_LINE = "NECESSITY owner cites msg-20261001-110000-agent-b-1. "


def verdict(*argv):
    """A promote here names an owner necessity unless the test names its own: the tests that
    are ABOUT the necessity test call groom.main directly."""
    argv = list(argv)
    if "promote" in argv and "--necessity" not in argv:
        argv += NEED
    return groom.main(["verdict", *argv])


# --- (a) the promote cap ------------------------------------------------------

def test_promote_cap_is_unexceedable_by_construction(daemon):
    d = daemon([{"id": "asp-200", "status": "active",
                 "goals": [_goal(f"g-200-0{i}") for i in range(1, 6)]}])
    rcs = [verdict("--goal", f"g-200-0{i}", "--verdict", "promote", "--evidence", "real work")
           for i in range(1, 6)]
    assert rcs == [0, 0, 0, groom.RC_CAP, groom.RC_CAP]
    assert [g["id"] for g in d.asps[0]["goals"] if g["status"] == "pending"] == [
        "g-200-01", "g-200-02", "g-200-03"]
    rows, malformed = groom.read_ledger()
    assert [r["verdict"] for r in rows] == ["promote"] * 3 and malformed == 0
    # a refused promote writes NOTHING
    assert not [c for c in d.calls if c[1] in ("g-200-04", "g-200-05")]


def test_an_agent_store_promote_spends_the_cap(daemon, tmp_path):
    """A promote made with --source agent is ledgered by the daemon in the agent's own store
    (agents/<name>/candidate-grooming-ledger.jsonl), not the world file. The caps count it
    (finding 2026-12-09 evening, item 2: 12 such rows read as used 0)."""
    agent_store = tmp_path / "agents" / AGENT
    agent_store.mkdir(parents=True)
    for i in range(1, 4):
        assert ct.append_ledger(agent_store, goal_id=f"g-201-0{i}", new_status="pending",
                                agent=AGENT, verdict="promote", evidence={"note": "agent store"})
    assert groom.read_ledger()[0] == []   # the world file holds none of them
    assert groom.promote_budget(dict(groom.SPEC_DEFAULTS), AGENT, NOW)["used"] == 3
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]}])
    assert _promote("g-200-01") == groom.RC_CAP
    assert d.asps[0]["goals"][0]["status"] == "candidate" and not d.calls


def test_no_argument_can_mint_a_fresh_budget(daemon):
    daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]}])
    with pytest.raises(SystemExit) as exc:
        verdict("--goal", "g-200-01", "--verdict", "promote", "--evidence", "x",
                "--firing-id", "a-fresh-one")
    assert exc.value.code == 2  # there is no firing id to supply


def test_the_window_counts_only_this_agents_grooming_promotes():
    since = NOW - datetime.timedelta(hours=20)
    rows = [
        {"verdict": "promote", "agent": AGENT, "ts": "2026-10-01T11:00:00"},     # counts
        {"verdict": "promote", "agent": AGENT, "ts": "2026-09-30T10:00:00"},     # before window
        {"verdict": "promote", "agent": "agent-b", "ts": "2026-10-01T11:00:00"},  # other agent
        {"verdict": "promote", "agent": AGENT, "ts": "2026-10-01T11:00:00",
         "evidence": {"promoted_by": "starvation-failsafe"}},                     # §4, not grooming
        {"verdict": "promote", "agent": AGENT, "ts": "2026-10-01T11:00:00",
         "evidence": {"promoted_by": "kill-switch-drain"}},                       # §9, not grooming
        {"verdict": "keep", "agent": AGENT, "ts": "2026-10-01T11:00:00"},
        {"verdict": "promote", "agent": f"{AGENT}@env-1", "ts": "not-a-time"},   # fails CLOSED
    ]
    assert groom.promotes_in_window(rows, AGENT, since) == 2


# --- (a2) intake pressure caps non-HIGH promotes (§3a) --------------------------

PRESSURED = {"state": "pressured", "depth_days": 62.9, "reason": "age 1.0h < 24h",
             "cfg": {"target_depth_days": 2.0}}
#: what the refusal of a non-HIGH promote says while the queue holds its target
HELD = "the queue already holds its target of ready work"


def _pressure(monkeypatch, state):
    monkeypatch.setattr(groom, "pressure_state", lambda now: state)


def _five(**kw):
    return [{"id": "asp-200", "status": "active",
             "goals": [_goal(f"g-200-0{i}", **kw) for i in range(1, 6)]}]


def _promote(gid):
    return verdict("--goal", gid, "--verdict", "promote", "--evidence", "real work")


def test_while_the_queue_holds_its_target_a_non_high_promote_is_held(daemon, monkeypatch, capsys):
    _pressure(monkeypatch, PRESSURED)
    d = daemon(_five(priority="MEDIUM"))
    assert _promote("g-200-01") == groom.RC_CAP
    assert d.asps[0]["goals"][0]["status"] == "candidate" and not d.calls
    err = json.loads(capsys.readouterr().err)["error"]
    assert f"{HELD} (62.9 days of work queued, target 2): keep it parked." in err
    # HIGH is the one word that walks past the cap, so the refusal says what the word means
    assert err.endswith(groom.intake_route.HIGH_MEANS)


def test_an_unbounded_depth_is_named_in_the_held_message(daemon, monkeypatch, capsys):
    """depth_days is None when nothing completed in the window (intake_pressure.measure)."""
    _pressure(monkeypatch, dict(PRESSURED, depth_days=None))
    daemon(_five(priority="MEDIUM"))
    assert _promote("g-200-01") == groom.RC_CAP
    err = json.loads(capsys.readouterr().err)["error"]
    assert f"{HELD} (unbounded: nothing completed in the window, target 2)" in err and "None" not in err


@pytest.mark.parametrize("state", [PRESSURED, None])
def test_a_high_promote_is_never_capped(daemon, monkeypatch, state):
    """Owner 2026-10-28: HIGH is never hidden for budget, pressured or not."""
    _pressure(monkeypatch, state)
    d = daemon(_five(priority="HIGH"))
    assert [_promote(f"g-200-0{i}") for i in range(1, 6)] == [0] * 5
    assert all(g["status"] == "pending" for g in d.asps[0]["goals"])
    rows, _ = groom.read_ledger()
    assert [r["verdict"] for r in rows] == ["promote"] * 5


def test_a_high_promote_passes_a_full_queue_and_is_still_counted(daemon, monkeypatch):
    _pressure(monkeypatch, PRESSURED)
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01"), _goal("g-200-02", priority="LOW"), _goal("g-200-03", priority="HIGH"),
        _goal("g-200-04", priority="high"), _goal("g-200-05", priority="HIGH")]}])
    assert [_promote(f"g-200-0{i}") for i in range(1, 6)] == [groom.RC_CAP, groom.RC_CAP, 0, 0, 0]
    assert groom.promote_budget(dict(groom.SPEC_DEFAULTS), AGENT, NOW)["used"] == 3


def test_without_pressure_high_promotes_fill_the_cap_non_high_work_meets(daemon, monkeypatch):
    _pressure(monkeypatch, None)
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", priority="HIGH"), _goal("g-200-02", priority="HIGH"),
        _goal("g-200-03", priority="HIGH"), _goal("g-200-04"), _goal("g-200-05")]}])
    assert [_promote(f"g-200-0{i}") for i in range(1, 6)] == [
        0, 0, 0, groom.RC_CAP, groom.RC_CAP]


@pytest.mark.parametrize("state", [None, {"state": "normal", "depth_days": 9.0,
                                          "reason": "age 1.0h < 24h"}])
def test_without_pressure_the_firings_cap_is_unchanged(daemon, monkeypatch, state):
    _pressure(monkeypatch, state)
    daemon(_five(priority="MEDIUM"))
    assert [_promote(f"g-200-0{i}") for i in range(1, 5)] == [0, 0, 0, groom.RC_CAP]


# --- (a2b) the cap follows what the queue is short of (owner 2026-12-09, 2026-12-26) ----------

#: 6 goals finished a day and a target of 2 days make a target of 12 ready goals: 7 were ready at
#: 09:00, so the queue is 5 short, above the floor of 3
FLOW = {"state": "normal", "depth_days": 1.2, "reason": "age 3.0h < 24h",
        "completions_per_day": 6.0, "executable": 7, "computed_at": "2026-10-01T09:00:00",
        "cfg": {"target_depth_days": 2.0}}


def _goals(n, **kw):
    return [{"id": "asp-200", "status": "active",
             "goals": [_goal(f"g-200-0{i}", **kw) for i in range(1, n + 1)]}]


def test_the_cap_rises_to_what_the_queue_is_short_of(daemon, monkeypatch):
    _pressure(monkeypatch, FLOW)
    daemon(_goals(7, priority="MEDIUM"))
    assert [_promote(f"g-200-0{i}") for i in range(1, 8)] == [0] * 5 + [groom.RC_CAP] * 2


def test_goals_filed_straight_into_the_queue_use_the_room_up():
    """Until 2026-12-26 the cap was the completions alone: a queue the filings had already filled
    still licensed a promote for every goal finished, which is growth by design."""
    cfg = dict(groom.SPEC_DEFAULTS)
    caps = [groom.flow_cap(cfg, dict(FLOW, executable=ready), [], 0)[0]
            for ready in (0, 7, 9, 12, 900)]
    assert caps == [12, 5, 3, 3, 3]                      # 3 is the floor
    assert [groom.queue_short(dict(FLOW, executable=ready), []) for ready in (0, 7, 12, 900)] == [
        12, 5, 0, 0]
    # a faster fleet has a bigger target, so the same queue is shorter of it; a part of a goal is one
    assert groom.queue_short(dict(FLOW, completions_per_day=60.0), []) == 113
    assert groom.queue_short(dict(FLOW, completions_per_day=6.1), []) == 6


def _made(n, ts, agent="agent-b", **evidence):
    return [{"verdict": "promote", "agent": agent, "ts": ts, "evidence": evidence}] * n


def test_a_promote_since_the_reading_closes_the_gap_and_an_older_one_is_already_counted():
    """The first version subtracted a 20 h window of promotes from a reading that held most of
    them, so a short queue read as full."""
    cfg = dict(groom.SPEC_DEFAULTS)
    flow = dict(FLOW, completions_per_day=12.0, executable=14)  # 10 short of 24 at 09:00
    before, at = _made(9, "2026-10-01T08:59:59"), _made(4, "2026-10-01T09:00:00")
    assert groom.queue_short(flow, before) == 10
    assert groom.queue_short(flow, before + at) == 6
    # whoever made it, a promote is work in the queue; a time nobody can read counts (fails closed)
    assert groom.queue_short(flow, _made(1, STAMP, promoted_by="starvation-failsafe")
                             + _made(1, "not-a-time") + [{"verdict": "keep", "ts": STAMP}]) == 8
    # the firing's own promotes are spent already, so what is left of the gap comes on top of them
    assert groom.flow_cap(cfg, flow, before + at, 7) == (
        13, {"completions_per_day": 12.0, "executable": 14, "short_of_target": 6})
    assert groom.flow_cap(cfg, flow, at * 3, 0)[0] == 3         # the floor holds


@pytest.mark.parametrize("reading", [
    *({"completions_per_day": rate} for rate in (None, True, 0, -4.0, "70", float("nan"), float("inf"))),
    *({"executable": ready} for ready in (None, True, "7", 7.5)),
    *({"computed_at": at} for at in (None, "not-a-time")),
])
def test_without_a_usable_reading_the_floor_is_the_cap_and_the_queue_is_not_short(reading):
    cfg = dict(groom.SPEC_DEFAULTS)
    assert groom.queue_short(dict(FLOW, **reading), []) is None
    assert groom.flow_cap(cfg, dict(FLOW, **reading), [], 0) == (3, None)
    assert groom.flow_cap(cfg, None, [], 0) == (3, None)


def test_pressure_still_holds_a_non_high_promote_whatever_the_flow(daemon, monkeypatch):
    _pressure(monkeypatch, dict(PRESSURED, completions_per_day=500.0, executable=31450))
    daemon(_five(priority="MEDIUM"))
    assert _promote("g-200-01") == groom.RC_CAP


def test_the_bite_reports_the_flow_budget(daemon, monkeypatch, capsys):
    _pressure(monkeypatch, FLOW)
    daemon(_five())
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    budget = json.loads(capsys.readouterr().out)["promote_budget"]
    assert (budget["cap"], budget["remaining"]) == (5, 5)
    assert budget["flow"] == {"completions_per_day": 6.0, "executable": 7, "short_of_target": 5}


def test_pressure_holds_promotes_only(daemon, monkeypatch):
    _pressure(monkeypatch, PRESSURED)
    d = daemon(_five(priority="MEDIUM"))
    assert verdict("--goal", "g-200-01", "--verdict", "keep", "--evidence", "still wanted") == 0
    assert "groom_touched_at" not in d.asps[0]["goals"][0]  # a keep writes no goal field ()
    assert groom.read_ledger()[0][-1]["evidence"]["groom_touched_at"] == STAMP


def test_the_bite_reports_the_pressure_budget(daemon, monkeypatch, capsys):
    _pressure(monkeypatch, PRESSURED)
    daemon(_five())
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    budget = json.loads(capsys.readouterr().out)["promote_budget"]
    assert (budget["cap"], budget["remaining"], budget["high_uncapped"]) == (3, 3, True)
    assert budget["pressure"] == {"depth_days": 62.9, "non_high_cap": 0,
                                  "non_high_remaining": 0, "reason": "age 1.0h < 24h"}


def test_the_bite_carries_no_pressure_key_without_pressure(daemon, monkeypatch, capsys):
    _pressure(monkeypatch, None)
    daemon(_five())
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    assert "pressure" not in json.loads(capsys.readouterr().out)["promote_budget"]


def test_pressure_state_reads_the_shared_reading(daemon, monkeypatch, tmp_path):
    import intake_pressure as ip
    cfg = ip.parse_config({"pressure": {
        "enabled": True, "target_depth_days": 21, "recompute_hours": 6,
        "stale_after_hours": 24}}, {"age_days": 3})
    monkeypatch.setattr(groom.intake_pressure, "load_config", lambda root: cfg)
    assert groom.pressure_state(NOW)["state"] == "normal"          # no reading yet
    path = ip.reading_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema": ip.SCHEMA, "computed_at": STAMP, "controls_pass": True,
                                "config": ip.meaning(cfg), "state": "pressured",
                                "depth_days": 62.9, "completions_per_day": 10.0,
                                "executable": 629}), encoding="utf-8")
    st = groom.pressure_state(NOW)
    assert (st["state"], st["depth_days"]) == ("pressured", 62.9)
    assert (st["completions_per_day"], st["executable"], st["computed_at"]) == (10.0, 629, STAMP)  # for queue_short
    assert st["cfg"] is cfg                          # relief reads its knobs from here, and the target
    monkeypatch.setattr(groom.intake_pressure, "load_config", lambda root: dict(ip.OFF))
    assert groom.pressure_state(NOW) is None


# --- (a2b) focus-lane relief lifts the pressure cap off a boosted lane () -------

RELIEF_CFG = {"target_depth_days": 21.0, "window_hours": 72.0,
              "focus_lane_relief": {"enabled": True, "lane_floor": 3}}


def _ready(goal, completed_ids, now):
    return all(b in completed_ids for b in goal.get("blocked_by") or [])


def _active(asps):
    return [a for a in asps if a.get("status") == "active"]


def _terminal(goal):
    return groom.parse_naive_iso(goal.get("completed_at"))


def _focus(monkeypatch, lanes, cfg=RELIEF_CFG):
    """Pressured with relief configured, strategic_focus naming `lanes`, stand-in predicates."""
    _pressure(monkeypatch, dict(PRESSURED, cfg=cfg))
    monkeypatch.setattr(groom, "focus_directive", lambda: (list(lanes), {}))
    monkeypatch.setattr(groom.intake_pressure, "predicates", lambda: (_ready, _active, _terminal))


def _lane(num, candidates, pending=0, done=0, priority="MEDIUM", **extra):
    """asp-<num>: `candidates` candidates of agent-a (g-<num>-01..), `pending` ready goals and
    `done` goals completed inside the 72 hours before NOW."""
    goals = [_goal(f"g-{num}-0{i}", priority=priority, intended_agent=AGENT)
             for i in range(1, candidates + 1)]
    goals += [_goal(f"g-{num}-p{i}", status="pending") for i in range(pending)]
    goals += [_goal(f"g-{num}-d{i}", status="completed", completed_at="2026-10-01T10:00:00")
              for i in range(done)]
    return {"id": f"asp-{num}", "status": "active", "goals": goals, **extra}


def _status(d, gid):
    return d.find(gid)[1]["status"]


def _last_error(capsys):
    return json.loads(capsys.readouterr().err.strip().splitlines()[-1])["error"]


def test_a_focus_lane_candidate_promotes_under_pressure_while_a_framework_one_is_held(
        daemon, monkeypatch, capsys):
    """: the queue-wide brake keeps holding the framework lane's candidate and lets
    the boosted lane's through. The boosted lane completes nothing and holds one ready goal, so
    it is starved, and a lane that completes nothing while it is starved is not overloaded."""
    _focus(monkeypatch, ["asp-300"])
    d = daemon([_lane(300, 2, pending=1), _lane(200, 2, pending=50, done=3)])
    assert _promote("g-300-01") == 0
    assert _status(d, "g-300-01") == "pending"
    capsys.readouterr()
    assert _promote("g-200-01") == groom.RC_CAP
    assert _status(d, "g-200-01") == "candidate"
    assert f"{HELD} (62.9 days of work queued, target 21)" in _last_error(capsys)
    rows, _ = groom.read_ledger()
    assert [(r["goal_id"], r["verdict"]) for r in rows] == [("g-300-01", "promote")]


def test_a_shallow_focus_lane_promotes_even_when_it_is_full(daemon, monkeypatch):
    _focus(monkeypatch, ["asp-300"])
    d = daemon([_lane(300, 2, pending=40, done=300)])             # 40 ready, 100 a day
    assert _promote("g-300-01") == 0 and _status(d, "g-300-01") == "pending"


def test_a_focus_lane_that_is_full_and_deep_is_held_like_any_other(daemon, monkeypatch, capsys):
    _focus(monkeypatch, ["asp-300"])
    d = daemon([_lane(300, 2, pending=40, done=3)])               # 40 ready, 1 a day: 40 days
    assert _promote("g-300-01") == groom.RC_CAP
    assert not d.calls and _status(d, "g-300-01") == "candidate"
    assert HELD in _last_error(capsys)


def test_a_closing_lane_promotes_its_closing_work_and_holds_the_rest(daemon, monkeypatch, capsys):
    _focus(monkeypatch, ["asp-300"])
    lane = _lane(300, 3, pending=60, closing_set=["g-300-p0"])
    lane["goals"][2]["description"] = "WHICH CLOSING-SET OUTCOME THIS UNBLOCKS: g-300-p0 outcome 1"
    d = daemon([lane])
    assert _promote("g-300-01") == groom.RC_CAP                  # not closing work: the cap holds
    assert HELD in _last_error(capsys)
    assert _promote("g-300-03") == 0 and _status(d, "g-300-03") == "pending"


def test_a_high_candidate_never_asks_for_relief(daemon, monkeypatch):
    _focus(monkeypatch, ["asp-300"])
    monkeypatch.setattr(groom, "focus_directive", lambda: pytest.fail("a HIGH promote needs no relief"))
    d = daemon([_lane(300, 2, pending=1, priority="HIGH")])
    assert [_promote("g-300-01"), _promote("g-300-02")] == [0, 0]
    assert _status(d, "g-300-02") == "pending"


@pytest.mark.parametrize("state", [None, {"state": "normal", "depth_days": 9.0,
                                          "reason": "age 1.0h < 24h", "cfg": RELIEF_CFG}])
def test_without_pressure_relief_is_never_asked_and_the_firings_cap_is_unchanged(
        daemon, monkeypatch, state):
    _pressure(monkeypatch, state)
    monkeypatch.setattr(groom, "focus_directive", lambda: pytest.fail("no pressure, no relief"))
    daemon([_lane(300, 5, pending=1)])
    assert [_promote(f"g-300-0{i}") for i in range(1, 5)] == [0, 0, 0, groom.RC_CAP]


def test_a_starved_lane_is_topped_up_to_its_floor_and_then_held_again(daemon, monkeypatch, capsys):
    """Each promote adds a ready goal, so a lane that completes nothing is relieved only while
    it holds fewer than lane_floor of them: 1 ready + 2 promoted reaches the floor of 3, and
    from then on the queue-wide cap, not the firing's, is what refuses. One groomer at a time:
    each verdict reads the lane afresh, but calls whose reads overlap see the same count, so
    across groomers the floor is soft (goal-intake-management.md, focus-lane relief)."""
    _focus(monkeypatch, ["asp-300"])
    d = daemon([_lane(300, 5, pending=1)])
    assert [_promote(f"g-300-0{i}") for i in range(1, 6)] == [
        0, 0, groom.RC_CAP, groom.RC_CAP, groom.RC_CAP]
    assert HELD in _last_error(capsys)
    assert sorted(g["id"] for g in d.asps[0]["goals"] if g["status"] == "pending") == [
        "g-300-01", "g-300-02", "g-300-p0"]


def test_a_relieved_promote_still_meets_the_firings_own_cap(daemon, monkeypatch, capsys):
    _focus(monkeypatch, ["asp-300"])
    daemon([_lane(300, 5, pending=1, done=30)])                   # shallow: 10 a day
    assert [_promote(f"g-300-0{i}") for i in range(1, 6)] == [0, 0, 0, groom.RC_CAP, groom.RC_CAP]
    err = _last_error(capsys)
    assert "promote cap reached: 3/3" in err and "focus-lane relief (asp-300" in err
    assert "only this firing's own cap binds" in err and HELD not in err


def test_a_dry_run_promote_names_the_relief_it_was_admitted_on(daemon, monkeypatch, capsys):
    _focus(monkeypatch, ["asp-300"])
    d = daemon([_lane(300, 1, pending=1)])
    assert verdict("--goal", "g-300-01", "--verdict", "promote", "--evidence", "real work",
                   "--dry-run") == 0
    budget = json.loads(capsys.readouterr().out)["promote_budget"]
    assert budget["cap"] == 3 and "starved" in budget["focus_lane_relief"]
    assert "pressure" not in budget and not d.calls and _status(d, "g-300-01") == "candidate"


def test_a_relieved_promote_names_its_relief_on_the_goal_and_on_its_ledger_row(daemon, monkeypatch):
    """The §5 row's evidence.progress_note is what a count of relief-attributed promotes reads,
    so the sentence rides it; a HIGH promote never asks for relief and carries none."""
    _focus(monkeypatch, ["asp-300"])
    d = daemon([_lane(300, 1, pending=1), _lane(301, 1, pending=1, priority="HIGH")])
    assert [_promote("g-300-01"), _promote("g-301-01")] == [0, 0]
    rows = {r["goal_id"]: r for r in groom.read_ledger()[0]}
    sentence = "Focus-lane relief (asp-300): "
    assert sentence in d.find("g-300-01")[1]["progress_note"]
    assert sentence in rows["g-300-01"]["evidence"]["progress_note"]
    assert "Focus-lane relief" not in d.find("g-301-01")[1]["progress_note"]
    assert "Focus-lane relief" not in rows["g-301-01"]["evidence"]["progress_note"]


def test_a_promote_asks_only_about_the_lane_that_holds_the_candidate(daemon, monkeypatch):
    _focus(monkeypatch, ["asp-300", "asp-301"])
    asked, real = [], groom.intake_pressure.focus_verdicts
    monkeypatch.setattr(groom.intake_pressure, "focus_verdicts",
                        lambda lanes, *a, **k: asked.append(list(lanes)) or real(lanes, *a, **k))
    daemon([_lane(300, 1, pending=1), _lane(301, 1, pending=1)])
    assert _promote("g-300-01") == 0
    assert asked == [["asp-300"]]


def test_the_bite_marks_the_relieved_candidates_and_reports_each_lanes_verdict(
        daemon, monkeypatch, capsys):
    _focus(monkeypatch, ["asp-300", "asp-301"])
    daemon([_lane(300, 1, pending=1), _lane(301, 1, pending=40, done=3), _lane(200, 1, pending=1)])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    rows = {r["goal_id"]: r for r in out["bite"]}
    assert "starved" in rows["g-300-01"]["lane_relief"]
    assert "lane_relief" not in rows["g-301-01"]                  # held: full and deep
    assert "lane_relief" not in rows["g-200-01"]                  # not a focus lane
    lanes = out["promote_budget"]["pressure"]["focus_lane_relief"]
    assert {lane: v["relieved"] for lane, v in lanes.items()} == {"asp-300": True, "asp-301": False}
    assert out["promote_budget"]["pressure"]["non_high_cap"] == 0   # the queue-wide cap is as it was


def test_the_bite_does_not_mark_a_high_candidate_as_relieved(daemon, monkeypatch, capsys):
    """HIGH is never capped, so a lane's relief is nothing to it: a promote names no relief for
    it (test_a_relieved_promote_names...) and its bite row says none either."""
    _focus(monkeypatch, ["asp-300"])
    lane = _lane(300, 2, pending=1)
    lane["goals"][1]["priority"] = "HIGH"                         # 
    daemon([lane])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    rows = {r["goal_id"]: r for r in json.loads(capsys.readouterr().out)["bite"]}
    assert "starved" in rows["g-300-01"]["lane_relief"]
    assert "lane_relief" not in rows["g-300-02"]


def test_with_relief_off_the_bite_and_the_verdict_are_as_they_were(daemon, monkeypatch, capsys):
    _focus(monkeypatch, ["asp-300"], cfg=dict(RELIEF_CFG, focus_lane_relief={"enabled": False}))
    # the bite reads the focus to ORDER on (focus lanes first); relief is never computed
    monkeypatch.setattr(groom.intake_pressure, "predicates", lambda: pytest.fail("relief is off"))
    daemon([_lane(300, 2, pending=1)])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert "focus_lane_relief" not in out["promote_budget"]["pressure"]
    assert not any("lane_relief" in r for r in out["bite"])
    assert _promote("g-300-01") == groom.RC_CAP


@pytest.mark.parametrize("broken", ["focus", "predicates"])
def test_relief_that_cannot_be_computed_leaves_the_pressure_cap_in_force(
        daemon, monkeypatch, capsys, broken):
    """Fail open to the brake, never to a promote: relief is the extension, the cap the base."""
    _focus(monkeypatch, ["asp-300"])

    def boom(*args, **kwargs):
        raise RuntimeError("daemon down")

    monkeypatch.setattr(*((groom, "focus_directive") if broken == "focus"
                          else (groom.intake_pressure, "predicates")), boom)
    d = daemon([_lane(300, 2, pending=1)])
    assert _promote("g-300-01") == groom.RC_CAP
    err = capsys.readouterr().err
    assert "focus-lane relief unavailable (RuntimeError: daemon down)" in err
    assert HELD in err and not d.calls
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert "focus_lane_relief" not in out["promote_budget"]["pressure"]
    assert not any("lane_relief" in r for r in out["bite"])


FOCUS = {"primary": "Boost asp-376 and asp-363", "secondary": "",
         "rationale": "moved work out of asp-115", "set_by": "owner"}


def test_focus_lanes_reads_the_focus_prose_through_the_selectors_own_extractor(monkeypatch):
    """Asked for JSON (the endpoint's json=1: otherwise a dict comes back as YAML and a string
    as bare text). The rationale names the lanes the directive moved work OUT of, so only
    primary and secondary are scanned (g-115-10389)."""
    seen = []

    def rt_call(method, path, query=None, **kwargs):
        seen.append((method, path, query))
        return json.dumps(FOCUS)

    monkeypatch.setattr(groom._rt, "rt_call", rt_call)
    assert groom.focus_lanes() == ["asp-363", "asp-376"]
    assert seen == [("GET", "/v1/team-state/read", {"field": "strategic_focus", "json": "1"})]
    monkeypatch.setattr(groom._rt, "rt_call", lambda *a, **k: "null")
    assert groom.focus_lanes() == []                             # no focus is no lane


@pytest.mark.parametrize("focus", ["Boost asp-376 and asp-363", "PRODUCT FOCUS: boost asp-376",
                                   "asp-376 #1 then asp-363", ["asp-376"], 7])
def test_a_focus_that_is_not_a_mapping_boosts_no_lane_so_it_relieves_none(monkeypatch, focus):
    """The selector's load_strategic_focus() reads a dict and nothing else, so a string focus
    boosts nothing; directive_mix_check keeps its own reading of one for its report."""
    monkeypatch.setattr(groom._rt, "rt_call", lambda *a, **k: json.dumps(focus))
    assert groom.focus_lanes() == []


def test_a_focus_the_daemon_answers_in_another_shape_is_unreadable_not_empty(monkeypatch, capsys):
    """A daemon that ignores json=1 answers a dict as YAML: that raises, and the one fail-open
    edge turns it into the queue-wide cap with a stderr line, not into 'no lane'."""
    monkeypatch.setattr(groom._rt, "rt_call", lambda *a, **k: "primary: 'asp-376'\n")
    with pytest.raises(ValueError):
        groom.focus_lanes()
    assert groom.relief_verdicts([], dict(PRESSURED, cfg=RELIEF_CFG), NOW) == {}
    assert "focus-lane relief unavailable (JSONDecodeError" in capsys.readouterr().err


# --- (a3) the promote window is its own key () -------------------------

def _stamp_at(hours_before):
    return (NOW - datetime.timedelta(hours=hours_before)).strftime("%Y-%m-%dT%H:%M:%S")


def _promote_rows(*hours_before):
    return [{"verdict": "promote", "agent": AGENT, "ts": _stamp_at(h)} for h in hours_before]


def test_the_split_changed_no_default():
    d = groom.SPEC_DEFAULTS
    assert d["promote_window_hours"] == d["touch_stale_hours"] == 20


def test_each_window_reads_its_own_key(monkeypatch):
    base = dict(groom.SPEC_DEFAULTS)
    cap = base["promote_cap_per_firing"]
    monkeypatch.setattr(groom, "read_ledger", lambda: (_promote_rows(10, 10, 10), 0))
    # three promotes 10 h ago stay in a 20 h budget window whatever the re-entry timer says
    narrow_touch = groom.promote_budget(dict(base, touch_stale_hours=1), AGENT, NOW)
    assert (narrow_touch["used"], narrow_touch["window_hours"]) == (3, 20)
    # and leave a 5 h window whatever it says the other way
    wide_touch = groom.promote_budget(dict(base, promote_window_hours=5, touch_stale_hours=1000),
                                      AGENT, NOW)
    assert (wide_touch["used"], wide_touch["remaining"]) == (0, cap)
    # the bite fence reads touch_stale_hours: touched 10 h ago, fenced at 20 h, free at 5 h
    asps = [{"id": "asp-200", "goals": [_goal("g-200-01", intended_agent=AGENT,
                                               groom_touched_at=_stamp_at(10))]}]
    fenced = groom.build_bite(asps, AGENT, [AGENT], {}, dict(base, promote_window_hours=1), NOW)
    assert fenced["bite"] == [] and fenced["skipped_fresh_touch"] == 1
    free = groom.build_bite(asps, AGENT, [AGENT], {},
                            dict(base, touch_stale_hours=5, promote_window_hours=1000), NOW)
    assert [r["goal_id"] for r in free["bite"]] == ["g-200-01"] and free["skipped_fresh_touch"] == 0


@pytest.mark.parametrize("cadence, window", [(16, 15), (24, 20)])
def test_a_16h_and_a_24h_cadence_each_get_a_full_budget_per_firing(monkeypatch, cadence, window):
    """The window sits below the cadence, so none of the last firing's promotes is
    inside it when the next one starts. The touch key stays at its default throughout."""
    cap = groom.SPEC_DEFAULTS["promote_cap_per_firing"]
    cfg = dict(groom.SPEC_DEFAULTS, promote_window_hours=window)
    spent = []
    monkeypatch.setattr(groom, "read_ledger", lambda: (list(spent), 0))
    for firing in range(5):
        now = NOW + datetime.timedelta(hours=cadence * firing)
        budget = groom.promote_budget(cfg, AGENT, now)
        assert (budget["used"], budget["remaining"]) == (0, cap), (firing, budget)
        spent.extend({"verdict": "promote", "agent": AGENT, "ts": now.strftime("%Y-%m-%dT%H:%M:%S")}
                     for _ in range(cap))


def test_a_16h_cadence_against_the_20h_window_starts_a_firing_with_the_budget_spent(monkeypatch):
    # the shape the split removes: the window outlasts the cadence (zeta's firings at
    # 16-18 h gaps promoted 3, 0, 2, 1, 1), so this is the control that proves the test above can fail
    cap = groom.SPEC_DEFAULTS["promote_cap_per_firing"]
    monkeypatch.setattr(groom, "read_ledger", lambda: (_promote_rows(*[16] * cap), 0))
    budget = groom.promote_budget(dict(groom.SPEC_DEFAULTS), AGENT, NOW)
    assert (budget["used"], budget["remaining"]) == (cap, 0)


def test_the_hard_cap_reads_the_promote_window_too(daemon, monkeypatch):
    # three promotes 16 h ago: the default 20 h window still counts them, a 15 h window does not
    daemon([{"id": "asp-200", "status": "active",
             "goals": [_goal("g-200-01"), _goal("g-200-02")]}])
    monkeypatch.setattr(groom, "read_ledger", lambda: (_promote_rows(16, 16, 16), 0))
    assert verdict("--goal", "g-200-01", "--verdict", "promote", "--evidence", "real work") == groom.RC_CAP
    monkeypatch.setattr(groom, "load_config",
                        lambda: (dict(groom.SPEC_DEFAULTS, promote_window_hours=15), "test"))
    assert verdict("--goal", "g-200-02", "--verdict", "promote", "--evidence", "real work") == 0


def test_the_live_config_declares_the_promote_window():
    import yaml
    block = yaml.safe_load(Path(groom.CONFIG_PATH).read_text(encoding="utf-8"))["candidate_tier"]
    assert isinstance(block.get("promote_window_hours"), int)   # a value, not its number: rb-3469
    assert groom.load_config()[1] == "core/config/aspirations.yaml"


# --- (b) ledger schema + read API ---------------------------------------------

def test_ledger_rows_carry_the_section5_schema_and_sample_reproducibly(daemon, capsys):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01"), _goal("g-200-02", outcome_note="earlier finding"), _goal("g-200-03")]}])
    assert verdict("--goal", "g-200-01", "--verdict", "keep") == 0
    assert verdict("--goal", "g-200-02", "--verdict", "close-moot", "--evidence", "done elsewhere") == 0
    assert verdict("--goal", "g-200-03", "--verdict", "promote", "--evidence", "real work") == 0
    rows, _ = groom.read_ledger()
    assert all({"ts", "agent", "goal_id", "verdict", "evidence"} <= set(r) for r in rows)
    keep = next(r for r in rows if r["verdict"] == "keep")
    assert keep["goal_id"] == "g-200-01" and keep["evidence"]["groom_touched_at"] == STAMP
    g1, g2, _g3 = d.asps[0]["goals"]
    assert g1["status"] == "candidate" and "groom_touched_at" not in g1  # keep never transitions or writes
    # the verdict note APPENDS (guard-5228)
    assert g2["outcome_note"] == f"earlier finding\n\nGROOM close-moot ({STAMP}, {AGENT}): done elsewhere"
    capsys.readouterr()
    assert groom.main(["ledger", "--sample", "2"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["matched"] == 3 and len(first["rows"]) == 2
    assert first["verdict_counts"] == {"keep": 1, "close-moot": 1, "promote": 1}
    assert groom.main(["ledger", "--sample", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"] == first["rows"]
    assert groom.main(["ledger", "--verdict", "keep", "--agent", AGENT]) == 0
    assert [r["goal_id"] for r in json.loads(capsys.readouterr().out)["rows"]] == ["g-200-01"]


def _row(gid, ts, agent=AGENT, verdict="keep"):
    return {"ts": ts, "agent": agent, "goal_id": gid, "verdict": verdict, "evidence": {}}


def _put_ledger(tmp_path, rows):
    (tmp_path / ct.LEDGER_NAME).write_text("".join(json.dumps(r) + "\n" for r in rows),
                                           encoding="utf-8")


def _hours_in(i):
    """The i-th hour of the census window below, which opens 2026-10-04T00:00:00."""
    return (datetime.datetime(2026, 10, 4) + datetime.timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M:%S")


def test_a_ledger_page_shorter_than_matched_says_so_on_the_payload_and_on_stderr(tmp_path, daemon, capsys):
    """: a cut page dropped the OLDEST rows and nothing on the payload said so."""
    daemon([])
    _put_ledger(tmp_path, [_row(f"g-200-{i:02d}", f"2026-10-01T10:{i:02d}:00") for i in range(1, 8)])
    capsys.readouterr()
    assert groom.main(["ledger", "--limit", "3"]) == 0     # an explicit limit below matched cuts too
    cut = capsys.readouterr()
    out = json.loads(cut.out)
    assert (out["matched"], len(out["rows"]), out["truncated"]) == (7, 3, True)
    assert [r["goal_id"] for r in out["rows"]] == ["g-200-05", "g-200-06", "g-200-07"]
    assert cut.err.count("\n") == 1 and "--limit 7" in cut.err   # ONE line, and it names the remedy
    assert groom.main(["ledger", "--limit", "7"]) == 0     # a page as long as matched: whole, silent
    whole = capsys.readouterr()
    assert json.loads(whole.out)["truncated"] is False and whole.err == ""
    assert groom.main(["ledger", "--sample", "2"]) == 0    # a sample was asked for: marked, not announced
    sample = capsys.readouterr()
    assert json.loads(sample.out)["truncated"] is True and sample.err == ""
    # the page nobody passed a limit to is the same cut, at the default
    _put_ledger(tmp_path, [_row(f"g-201-{i:02d}", f"2026-10-01T11:{i:02d}:00") for i in range(55)])
    assert groom.main(["ledger"]) == 0
    default = capsys.readouterr()
    out = json.loads(default.out)
    assert (out["matched"], len(out["rows"]), out["truncated"]) == (55, groom.LEDGER_DEFAULT_LIMIT, True)
    assert "--limit 55" in default.err


def test_the_ledger_wrapper_lets_the_truncation_line_reach_its_caller(tmp_path):
    """guard-3474: a line added to a script's stderr is inert when its wrapper swallows the channel."""
    env = dict(os.environ, MIND_WORLD=str(tmp_path), STORAGE_BACKEND="local")
    _put_ledger(tmp_path, [_row("g-200-01", "2026-10-01T10:00:00"), _row("g-200-02", "2026-10-01T10:01:00")])
    r = subprocess.run(bash_cmd(str(SCRIPTS / "groom-ledger.sh"), "--limit", "1"), capture_output=True,
                       text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["truncated"] is True
    assert "--limit 2" in r.stderr


def test_the_coverage_census_counts_past_the_page_cap_and_splits_the_box_local_snapshots(
        tmp_path, daemon, capsys):
    goals = [_goal(f"g-300-{i:02d}", priority="HIGH") for i in range(1, 61)]    # ruled inside the window
    goals += [_goal("g-300-61", priority="HIGH"),                               # never ruled
              _goal("g-300-62", priority="HIGH",                                # box-local, by its signal
                    origin_signal="investigate:git-drift-detected-agent-a-on-box-1"),
              _goal("g-300-63", priority="HIGH",                                # box-local, by its title
                    title="Investigate: git/capacity drift on agent-b's box [box-2] - ahead=3"),
              _goal("g-300-64", priority="HIGH"),                               # ruled, but BEFORE the window
              _goal("g-300-65", priority="MEDIUM"),                             # not HIGH
              _goal("g-300-66", priority="HIGH", status="pending")]             # not a candidate
    daemon([{"id": "asp-300", "status": "active", "goals": goals}])
    window = "2026-10-04T00:00:00"
    _put_ledger(tmp_path, [_row("g-300-64", "2026-09-01T00:00:00")] + [
        _row(f"g-300-{i:02d}", _hours_in(i), agent="agent-b" if i % 2 else AGENT) for i in range(1, 61)])
    capsys.readouterr()
    # the capped page of the same window loses the ten oldest ruled ids: the census must not inherit that
    assert groom.main(["ledger", "--since", window]) == 0
    page = json.loads(capsys.readouterr().out)
    assert (page["matched"], len(page["rows"]), page["truncated"]) == (60, 50, True)
    assert "g-300-01" not in {r["goal_id"] for r in page["rows"]}
    assert groom.main(["ledger", "--coverage", "--since", window]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["high_candidates"], out["zero_row"], out["zero_row_box_local"]) == (64, 4, 2)
    assert out["zero_row_ids"] == ["g-300-61", "g-300-64"]
    assert out["zero_row_box_local_ids"] == ["g-300-62", "g-300-63"]
    assert (out["matched"], out["rows_read"], out["rows_equal_matched"]) == (60, 60, True)
    assert out["old_id_control"] == {"goal_id": "g-300-01", "ts": "2026-10-04T01:00:00", "ok": True}
    assert out["verdict"] == "CONTROLLED"
    assert out["candidates_read"] == 65        # the 64 HIGH and the MEDIUM one; the pending goal is no candidate
    assert out["summary"] == (f"4 of 64 HIGH candidates have no ledger row since {window} "
                              f"(2 of them box-local snapshots; candidates read, any priority: 65)")


def test_a_coverage_census_whose_control_cannot_read_is_uncontrolled_and_its_shape_is_fixed(
        tmp_path, daemon, capsys):
    daemon([{"id": "asp-300", "status": "active", "goals": [_goal("g-300-01", priority="HIGH")]}])
    _put_ledger(tmp_path, [_row("g-300-02", "2026-10-01T10:00:00")])
    capsys.readouterr()
    # a window that holds no row has nothing to control with: the count prints, and is not a finding
    assert groom.main(["ledger", "--coverage", "--since", "2027-01-01T00:00:00"]) == groom.RC_ERROR
    bad = capsys.readouterr()
    out = json.loads(bad.out)
    assert out["verdict"] == "UNCONTROLLED" and out["old_id_control"]["ok"] is False
    assert "UNCONTROLLED, not a finding" in out["summary"] and "NOT a finding" in bad.err
    assert "(old_id_control)" in bad.err       # the one control that failed is the one named
    # the census fixes its own shape: every knob that changes the population or the page is refused
    for flag in (["--agent", AGENT], ["--verdict", "keep"], ["--sample", "3"], ["--limit", "9"]):
        assert groom.main(["ledger", "--coverage", *flag]) == groom.RC_INVALID
        assert flag[0] in json.loads(capsys.readouterr().err)["error"]


def test_a_census_whose_queue_read_returned_no_candidate_is_uncontrolled_not_a_zero(
        tmp_path, daemon, capsys):
    """read_aspirations answers [] for an empty body, so a `0 of 0` has to be told apart from a queue
    holding no HIGH candidate (live, 2026-11-18: 2906 world candidates read, none HIGH)."""
    _put_ledger(tmp_path, [_row("g-400-01", "2026-10-05T10:00:00"), _row("g-400-02", "2026-10-05T11:00:00")])
    census = ["ledger", "--coverage", "--since", "2026-10-04T00:00:00"]
    daemon([{"id": "asp-400", "status": "active", "goals": [_goal("g-400-03", priority="MEDIUM")]}])
    capsys.readouterr()
    assert groom.main(census) == 0             # candidates were read and none is HIGH: a measured zero
    out = json.loads(capsys.readouterr().out)
    assert (out["candidates_read"], out["high_candidates"], out["zero_row"]) == (1, 0, 0)
    assert out["verdict"] == "CONTROLLED" and "0 of 0 HIGH candidates" in out["summary"]
    daemon([])                                 # the same census over an EMPTY read; the ledger controls hold
    assert groom.main(census) == groom.RC_ERROR
    bad = capsys.readouterr()
    out = json.loads(bad.out)
    assert (out["candidates_read"], out["rows_equal_matched"], out["old_id_control"]["ok"]) == (0, True, True)
    assert out["verdict"] == "UNCONTROLLED" and "(candidates_read)" in bad.err and "NOT a finding" in bad.err


def _code_literals(source):
    """The string literals of `source` that are CODE: a comment never reaches the AST and a docstring is
    dropped, so words that only an explanation carries do not count (guard-1099)."""
    tree = ast.parse(source)
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    return " ".join(n.value for n in ast.walk(tree)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs)


def test_the_census_keys_a_box_local_snapshot_on_what_the_watchdog_files_it_under():
    literals = _code_literals((SCRIPTS / "agent-watchdog.py").read_text(encoding="utf-8"))
    assert groom.BOX_LOCAL_SNAPSHOT_SIGNAL in literals and groom.BOX_LOCAL_SNAPSHOT_TITLE in literals
    # the instrument tells code from explanation: a docstring and a comment that still name the markers do not pass
    decoy = _code_literals(f'"""{groom.BOX_LOCAL_SNAPSHOT_TITLE}"""\nx = 1  # {groom.BOX_LOCAL_SNAPSHOT_SIGNAL}\n')
    assert groom.BOX_LOCAL_SNAPSHOT_TITLE not in decoy and groom.BOX_LOCAL_SNAPSHOT_SIGNAL not in decoy


# --- (c) move-on-touch --------------------------------------------------------

def _inbox_world(triage=True):
    return [
        {"id": "asp-115", "status": "active",
         "goals": [_goal("g-115-01"), _goal("g-115-02", recurring=True)]},
        {"id": "asp-300", "status": "active",
         "goals": [_goal("g-300-01", status="pending"), _goal("g-300-02")]},
        {"id": "asp-301", "status": "active", "triage_inbox": triage, "goals": []},
        {"id": "asp-302", "status": "completed", "goals": []},
    ]


def test_move_on_touch_moves_first_then_writes_onto_the_moved_copy(daemon):
    d = daemon(_inbox_world())
    assert verdict("--goal", "g-115-01", "--verdict", "merge", "--survivor", "g-300-01",
                   "--evidence", "same scope") == 0
    assert [c[0] for c in d.calls] == ["rehome", "update", "pointer"]
    moved = next(g for g in d.asps[2]["goals"] if g["id"] == "g-115-01")
    assert moved["rehomed_from"] == "asp-115" and moved["status"] == "superseded"
    assert "merged into survivor g-300-01" in moved["outcome_note"]


def test_move_on_touch_moves_only_what_section5_allows(daemon):
    d = daemon(_inbox_world())
    assert verdict("--goal", "g-115-01", "--verdict", "keep") == 0             # keep never moves
    assert verdict("--goal", "g-115-02", "--verdict", "close-moot", "--evidence", "moot") == 0
    assert not [c for c in d.calls if c[0] == "rehome"]                          # recurring never moves
    before = list(d.calls)
    assert verdict("--goal", "g-300-02", "--verdict", "close-moot", "--evidence", "x",
                   "--rehome-to", "asp-301") == groom.RC_INVALID                 # not in the legacy inbox
    for bad in ("asp-302", "asp-115", "asp-999"):                                 # dead, self, absent
        assert verdict("--goal", "g-115-01", "--verdict", "close-moot", "--evidence", "x",
                       "--rehome-to", bad) == groom.RC_INVALID
    assert d.calls == before                                                      # refused before any write


def test_a_laneless_move_without_a_triage_inbox_is_deferred_not_guessed(daemon, capsys):
    d = daemon(_inbox_world(triage=False))
    assert verdict("--goal", "g-115-01", "--verdict", "close-moot", "--evidence", "moot") == 0
    assert json.loads(capsys.readouterr().out)["rehome"] == {"deferred": "no-triage-inbox"}
    assert not [c for c in d.calls if c[0] == "rehome"]
    assert d.asps[0]["goals"][0]["status"] == "skipped"


def test_a_failed_move_is_partial_and_the_verdict_still_lands(daemon, monkeypatch):
    d = daemon(_inbox_world())

    def broken(*a, **kw):
        raise groom._rt.RtError("route missing", status=404, body='{"error":"not_found"}')
    monkeypatch.setattr(groom._rt, "aspirations_rehome_goal", broken)
    assert verdict("--goal", "g-115-01", "--verdict", "close-moot", "--evidence", "moot") == groom.RC_PARTIAL
    assert d.asps[0]["goals"][0]["status"] == "skipped"


# --- (d) touch collision + affinity --------------------------------------------

def test_a_fresh_touch_keeps_a_candidate_out_of_the_bite(daemon, capsys):
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", work_class="framework", groom_touched_at="2026-10-01T11:00:00"),  # 1h
        _goal("g-200-02", work_class="framework", groom_touched_at="2026-09-30T10:00:00"),  # 26h
        _goal("g-200-03", work_class="framework")]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    # the 26 h stamp is out of the fence but still marks a kept goal: the unread one leads ()
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-03", "g-200-02"]
    assert out["skipped_fresh_touch"] == 1


def _ledger_rows(*rows):
    with open(groom.ledger_path(), "a", encoding="utf-8") as f:
        for gid, verdict_, stamp in rows:
            f.write(json.dumps({"ts": "2026-11-23T00:00:00", "agent": AGENT, "goal_id": gid,
                                "verdict": verdict_, "evidence": {"groom_touched_at": stamp}}) + "\n")


def test_a_ledger_touch_fences_and_marks_a_candidate_like_the_goal_field(daemon, capsys):
    """A keep or demote stamps only its ledger row (): the bite reads the newest
    keep/demote row per goal, and the later of that and a legacy goal-field stamp wins."""
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", work_class="framework"),                                          # keep 1h
        _goal("g-200-02", work_class="framework"),                                          # demote 26h
        _goal("g-200-03", work_class="framework"),                                          # unread
        _goal("g-200-04", work_class="framework", groom_touched_at="2026-09-30T10:00:00"),  # +keep 1h
        _goal("g-200-05", work_class="framework")]}])                                       # promote row
    _ledger_rows(("g-200-01", "keep", "2026-10-01T11:00:00"),
                 ("g-200-02", "demote", "2026-09-30T10:00:00"),
                 ("g-200-01", "demote", "2026-09-30T06:00:00"),  # an older row later never wins
                 ("g-200-04", "keep", "2026-10-01T11:30:00"),
                 ("g-200-05", "promote", "2026-10-01T11:00:00"))  # not a touch
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-03", "g-200-05", "g-200-02"]
    assert out["skipped_fresh_touch"] == 2


def test_a_day_segment_touch_marks_a_candidate_like_a_single_file_one(daemon, capsys):
    """World rows land in telemetry/ day segments (): the bite must read them."""
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", work_class="framework"), _goal("g-200-02", work_class="framework")]}])
    segment = ct.segment_path(Path(groom.WORLD_DIR), datetime.date(2026, 10, 1))
    segment.parent.mkdir(parents=True)
    segment.write_text(json.dumps(
        {"ts": "2026-10-01T11:00:00", "agent": AGENT, "goal_id": "g-200-01", "verdict": "keep",
         "evidence": {"groom_touched_at": "2026-10-01T11:00:00"}}) + "\n", encoding="utf-8")
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-02"]
    assert out["skipped_fresh_touch"] == 1


def test_tiers_counts_a_keep_that_sits_in_a_day_segment(daemon, capsys):
    """World rows land in telemetry/ day segments (): the tier census must see them."""
    daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01"), _goal("g-200-02")]}])
    segment = ct.segment_path(Path(groom.WORLD_DIR), datetime.date(2026, 10, 1))
    segment.parent.mkdir(parents=True)
    segment.write_text(json.dumps(
        {"ts": "2026-10-01T11:00:00", "agent": AGENT, "goal_id": "g-200-01", "verdict": "keep",
         "evidence": {"groom_touched_at": "2026-10-01T11:00:00"}}) + "\n", encoding="utf-8")
    assert groom.main(["tiers"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["ledger_rows"], out["tier2_kept"], out["unread"]) == (1, 1, 1)


def test_a_keep_whose_ledger_row_failed_is_an_error(daemon, monkeypatch):
    """The ledger row is a keep's only effect now, so losing it must not read as success."""
    daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]}])
    monkeypatch.setattr(groom.ct, "append_ledger", lambda *a, **kw: False)
    assert verdict("--goal", "g-200-01", "--verdict", "keep") == groom.RC_ERROR


def test_bite_orders_by_affinity_then_age_and_partitions_the_rest(daemon, capsys, monkeypatch):
    unclassified = [f"g-201-{n:02d}" for n in range(1, 31)]
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", intended_agent="agent-b"),
        _goal("g-200-02", intended_agent="agent-a@env-1", created="2026-09-20"),
        _goal("g-200-03", work_class="product"),
        _goal("g-200-04", work_class="research", created="2026-08-01"),
    ] + [_goal(gid) for gid in unclassified]}])
    hashed = {}
    for agent in ROSTER.split(","):
        monkeypatch.setattr(groom, "AGENT_NAME", agent)
        assert groom.main(["bite", "--roster", ROSTER]) == 0
        out = json.loads(capsys.readouterr().out)
        ids = [r["goal_id"] for r in out["bite"]]
        if agent == "agent-a":
            assert ids[:2] == ["g-200-02", "g-200-04"]  # intent, then role class; tier beats age
            assert "g-200-01" not in ids and "g-200-03" not in ids
        hashed[agent] = {r["goal_id"] for r in out["bite"] if r["tier"] == "hash_partition"}
    # a partition: disjoint across groomers, and together it covers every unowned goal
    assert sum(len(s) for s in hashed.values()) == len(set().union(*hashed.values()))
    assert set().union(*hashed.values()) == set(unclassified)


def _production_goal(gid, created_at, **kw):
    """A candidate as the store writes it: created_at, and no `created` key at all."""
    g = _goal(gid, created_at=created_at, **kw)
    del g["created"]
    return g


def test_bite_orders_by_created_at_when_no_candidate_carries_a_created_key(daemon, capsys):
    """. The goal records the store writes carry created_at and never `created`,
    so a bite keyed on `created` ordered on one constant and fell through to the goal id
    as a string: a low id came first whatever its age. The tests above give their goals
    `created`, a key production never sets, which is how that stayed green."""
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _production_goal("g-100-01", "2026-09-30T08:00:00", work_class="framework"),  # lowest id, newest
        _production_goal("g-200-01", "2026-09-10T08:00:00", work_class="framework"),
        _production_goal("g-300-01", "2026-09-01T08:00:00", work_class="framework"),  # highest id, oldest
    ]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-300-01", "g-200-01", "g-100-01"]
    assert [r["created"] for r in out["bite"]] == [  # each row prints the stamp it sorted on
        "2026-09-01T08:00:00", "2026-09-10T08:00:00", "2026-09-30T08:00:00"]


def test_created_is_the_fallback_age_and_an_undated_candidate_is_never_oldest(daemon, capsys):
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _production_goal("g-100-01", None, work_class="framework"),                  # undated
        _production_goal("g-300-01", "2026-09-20T08:00:00", work_class="framework"),
        _goal("g-400-01", work_class="framework", created="2026-09-05"),             # predates created_at
    ]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-400-01", "g-300-01", "g-100-01"]
    assert [r["created"] for r in out["bite"]] == ["2026-09-05", "2026-09-20T08:00:00", None]


def test_product_outcome_is_a_registered_goal_field():
    """. groom.py reads `product_outcome` off every candidate. Until it was registered in
    _goal_fields, the add-goal allowlist refused every filing that carried it (400
    unknown_goal_field, measured 2026-11-25 in the candidate lane and in both exempt lanes), so no
    goal could carry it and the promotion criterion below was inert (guard-3625)."""
    from _goal_fields import is_known
    assert is_known("product_outcome") is True
    assert is_known("product_outcomes") is False  # negative control: the allowlist is not simply open


def test_promote_order_leads_with_the_candidates_that_name_a_product_outcome(daemon, capsys):
    """ (b), the generation-brake promotion criterion (goal-intake-management.md section 5).
    A candidate that names the product outcome it serves is offered for promotion ahead of one that
    does not, whatever its age; inside each group the bite's own order holds. The bite itself is
    unchanged, so the criterion shows as the difference between `bite` and `promote_order`, and
    nothing is refused: every candidate stays in the bite."""
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _production_goal("g-100-01", "2026-09-01T08:00:00", work_class="framework"),  # oldest, names none
        _production_goal("g-200-01", "2026-09-10T08:00:00", work_class="framework",
                         product_outcome="shortens the time from a change to a measured effect"),
        _production_goal("g-300-01", "2026-09-20T08:00:00", work_class="framework"),
        _production_goal("g-400-01", "2026-09-30T08:00:00", work_class="framework",
                         product_outcome="removes a manual step from onboarding"),
    ]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-100-01", "g-200-01", "g-300-01", "g-400-01"]
    assert [r["product_outcome"] for r in out["bite"]] == [False, True, False, True]
    assert out["promote_order"] == ["g-200-01", "g-400-01", "g-100-01", "g-300-01"]


@pytest.mark.parametrize("named", [None, ""])
def test_a_bite_naming_no_product_outcome_promotes_in_its_own_order(daemon, capsys, named):
    """The criterion only ever moves a candidate up: with nobody naming an outcome `promote_order`
    is the bite, and an empty value does not count as naming one."""
    extra = {} if named is None else {"product_outcome": named}
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _production_goal("g-100-01", "2026-09-01T08:00:00", work_class="framework", **extra),
        _production_goal("g-200-01", "2026-09-10T08:00:00", work_class="framework")]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["product_outcome"] for r in out["bite"]] == [False, False]
    assert out["promote_order"] == [r["goal_id"] for r in out["bite"]]


def _pinned_backlog():
    """Twenty-five candidates pinned to agent-a, all older than any focus-lane one below:
    enough to fill an oldest-first bite of twenty on their own."""
    return {"id": "asp-200", "status": "active", "goals": [
        _goal(f"g-200-{n:02d}", intended_agent=AGENT, created=f"2026-08-{n:02d}")
        for n in range(1, 26)]}


def test_bite_puts_focus_lane_candidates_first_ahead_of_older_and_closer_owned_ones(
        daemon, capsys, monkeypatch):
    """An oldest-first bite showed a focus lane's newer candidates to no groomer (a live bite
    held 0 of 20 while three focus lanes parked 93). The focus lane now sorts first, ahead of
    a closer affinity tier and of age; inside it, and for the rest, tier, age and id hold."""
    monkeypatch.setattr(groom, "focus_directive", lambda: (["asp-300"], {}))
    daemon([_pinned_backlog(), {"id": "asp-300", "status": "active", "goals": [
        _goal("g-300-01", work_class="research", created="2026-09-28"),   # role class tier
        _goal("g-300-02", intended_agent=AGENT, created="2026-09-29")]}])  # intent tier
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    ids = [r["goal_id"] for r in out["bite"]]
    assert ids[:2] == ["g-300-02", "g-300-01"]
    assert ids[2:] == [f"g-200-{n:02d}" for n in range(1, 19)]   # then the oldest, as before
    assert [r["focus_lane"] for r in out["bite"][:3]] == [True, True, False]
    assert out["focus_lanes"] == ["asp-300"]


def test_a_scoped_focus_lane_leads_the_bite_with_its_covered_candidates_only(
        daemon, capsys, monkeypatch):
    """strategic_focus asp-NNN[tag:x] (owner 2026-11-13): an untagged candidate of the lane
    loses the lead and takes its age place with everything else."""
    monkeypatch.setattr(groom, "focus_directive",
                        lambda: (["asp-300"], {"asp-300": {"one-body"}}))
    daemon([_pinned_backlog(), {"id": "asp-300", "status": "active", "goals": [
        _goal("g-300-01", intended_agent=AGENT, created="2026-09-29"),
        _goal("g-300-02", intended_agent=AGENT, created="2026-09-30", tags=["one-body"])]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    ids = [r["goal_id"] for r in out["bite"]]
    assert ids[0] == "g-300-02" and out["bite"][0]["focus_lane"] is True
    assert ids[1:] == [f"g-200-{n:02d}" for n in range(1, 20)]   #  is not led
    assert out["focus_scope"] == {"asp-300": ["one-body"]}


def test_a_focus_that_cannot_be_read_leaves_the_oldest_first_bite(daemon, capsys, monkeypatch):
    """Fail open to the old order, never to no bite. This is also the control for the test
    above: without the focus, the same world's bite is twenty old rows and no focus row."""
    def boom():
        raise RuntimeError("daemon down")

    monkeypatch.setattr(groom, "focus_directive", boom)
    daemon([_pinned_backlog(), {"id": "asp-300", "status": "active", "goals": [
        _goal("g-300-01", intended_agent=AGENT, created="2026-09-29")]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert [r["goal_id"] for r in out["bite"]] == [f"g-200-{n:02d}" for n in range(1, 21)]
    assert not any(r["focus_lane"] for r in out["bite"]) and out["focus_lanes"] == []
    assert "focus lanes unreadable (RuntimeError: daemon down)" in captured.err


def _kept_and_unread():
    """Two goals a groomer kept (stamps older than the 20 h fence) that are the oldest and
    the closest-owned, and two nobody has read that are newer and no closer."""
    return [{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", intended_agent=AGENT, created="2026-08-01", groom_touched_at=_stamp_at(26)),
        _goal("g-200-02", work_class="research", created="2026-08-02", groom_touched_at=_stamp_at(30)),
        _goal("g-200-03", work_class="research", created="2026-09-20"),
        _goal("g-200-04", intended_agent=AGENT, created="2026-09-28")]}]


def test_bite_offers_an_unread_candidate_before_a_kept_one(daemon, capsys):
    """. A keep leaves the goal a candidate and its stamp leaves the 20 h fence
    before the next claim, so an age-ordered bite put every goal the groomer had kept back
    in front of the goals nobody had read (99 of 100 rows at the next claim, 2026-11-07).
    Unread leads, ahead of a closer tier and an older age; tier, age and id order each half."""
    daemon(_kept_and_unread())
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-04", "g-200-03", "g-200-01", "g-200-02"]
    # control: the same four goals with no stamps come out tier then age, so it is the stamp
    # that moved  and , not the fixture's ages or tiers
    unstamped = _kept_and_unread()
    for goal in unstamped[0]["goals"]:
        goal.pop("groom_touched_at", None)
    daemon(unstamped)
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-01", "g-200-04", "g-200-02", "g-200-03"]


def test_the_focus_lane_still_leads_and_unread_leads_inside_it(daemon, capsys, monkeypatch):
    """The focus lane stays the first key (): a kept focus-lane row is offered
    before an unread row of another lane, because the lane is the owner's boost and a keep
    there can reopen when the lane's cap does. Inside the lane, unread leads."""
    monkeypatch.setattr(groom, "focus_directive", lambda: (["asp-300"], {}))
    daemon([{"id": "asp-200", "status": "active", "goals": [
                _goal("g-200-01", intended_agent=AGENT, created="2026-08-01")]},      # unread, no lane
            {"id": "asp-300", "status": "active", "goals": [
                _goal("g-300-01", intended_agent=AGENT, created="2026-08-02",
                      groom_touched_at=_stamp_at(26)),                                # kept, in the lane
                _goal("g-300-02", intended_agent=AGENT, created="2026-09-20")]}])     # unread, in the lane
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-300-02", "g-300-01", "g-200-01"]


def test_the_bite_leaves_out_exactly_what_the_verdict_door_refuses(daemon, capsys):
    """. Unread first would pin a candidate that can never take a stamp to the front
    of every bite: a verdict on it exits 4 and writes none. So the bite drops what groom-verdict
    refuses and counts it, and keeps what the door takes: the five shapes of
    test_an_intake_stamped_outcome_class_alone_is_not_a_close, offered or left out as the door
    answers them, in both directions."""
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", intended_agent=AGENT, outcome_class="deep"),
        _goal("g-200-02", intended_agent=AGENT, outcome_class="deep"),
        _goal("g-200-03", intended_agent=AGENT, outcome_class="deep", completed_by="agent-b"),
        _goal("g-200-04", intended_agent=AGENT, outcome_class="deep", outcome_note="closed elsewhere"),
        _goal("g-200-05", intended_agent=AGENT, outcome_class="deep",
              claimed_by="agent-b", claimed_by_sid="sid-1")]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-01", "g-200-02"]
    assert out["visible_to_agent"] == 5 and out["skipped_in_flight"] == 3
    for gid in ("g-200-01", "g-200-02"):  # what the bite offers, the door takes
        assert verdict("--goal", gid, "--verdict", "keep") == 0, gid
    for gid in ("g-200-03", "g-200-04", "g-200-05"):  # what the bite drops, the door refuses
        assert verdict("--goal", gid, "--verdict", "keep") == groom.RC_STALE, gid


def test_either_is_the_routers_no_opinion_value_not_another_agents_pin(daemon, capsys, monkeypatch):
    """B6 canary (alpha, 2026-10-02): the capability router stamps
    intended_agent="either" on ~87% of Investigate/Idea/Maintain filings. It names
    no agent, so it falls through to the class and partition tiers; read as a pin
    it left every such candidate in no agent's bite."""
    unclassified = [f"g-202-{n:02d}" for n in range(1, 31)]
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", intended_agent="either", work_class="research"),
        _goal("g-200-02", intended_agent="either", work_class="product"),
    ] + [_goal(gid, intended_agent="either") for gid in unclassified]}])
    hashed = {}
    for agent in ROSTER.split(","):
        monkeypatch.setattr(groom, "AGENT_NAME", agent)
        assert groom.main(["bite", "--roster", ROSTER]) == 0
        out = json.loads(capsys.readouterr().out)
        tiers = {r["goal_id"]: r["tier"] for r in out["bite"]}
        if agent == "agent-a":
            assert tiers["g-200-01"] == "role_top_class"  # research is agent-a's top class
            assert "g-200-02" not in tiers                # product is another agent's class
        hashed[agent] = {gid for gid, tier in tiers.items() if tier == "hash_partition"}
    # owned exactly once: disjoint across groomers, and together every unowned goal
    assert sum(len(s) for s in hashed.values()) == len(set().union(*hashed.values()))
    assert set().union(*hashed.values()) == set(unclassified)


# --- refusals ------------------------------------------------------------------

def test_a_stale_bite_never_writes(daemon):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", status="pending"),
        _goal("g-200-02", claimed_by="agent-b", claimed_by_sid="sid-1")]}])
    assert verdict("--goal", "g-200-01", "--verdict", "close-moot", "--evidence", "x") == groom.RC_STALE
    assert verdict("--goal", "g-200-02", "--verdict", "promote", "--evidence", "x") == groom.RC_STALE
    assert verdict("--goal", "g-404-01", "--verdict", "keep") == groom.RC_STALE
    assert d.calls == []


def test_an_intake_stamped_outcome_class_alone_is_not_a_close(daemon):
    """ it332: relay filings stamp outcome_class at intake and the sweep guard
    read it as a close, so every verdict (keep included) on that id exited 4. Alone it
    passes; beside a close stamp or a live claim the refusal stands."""
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", outcome_class="deep"),
        _goal("g-200-02", outcome_class="deep"),
        _goal("g-200-03", outcome_class="deep", completed_by="agent-b"),
        _goal("g-200-04", outcome_class="deep", outcome_note="closed elsewhere"),
        _goal("g-200-05", outcome_class="deep", claimed_by="agent-b", claimed_by_sid="sid-1")]}])
    assert verdict("--goal", "g-200-01", "--verdict", "keep") == 0
    assert verdict("--goal", "g-200-02", "--verdict", "promote", "--evidence", "x") == 0
    assert d.asps[0]["goals"][1]["status"] == "pending"
    for gid in ("g-200-03", "g-200-04", "g-200-05"):
        assert verdict("--goal", gid, "--verdict", "keep") == groom.RC_STALE, gid
    assert [c for c in d.calls if c[1] in ("g-200-03", "g-200-04", "g-200-05")] == []


# --- future-deferred candidates () -------------------------------------

LATER, EARLIER = "2026-10-02T09:00:00", "2026-09-30T09:00:00"  # either side of NOW


@pytest.mark.parametrize("priority", ["MEDIUM", "HIGH"])
def test_a_future_deferred_candidate_is_not_promoted_and_spends_no_slot(daemon, capsys, priority):
    """The selector leaves a goal out while now < deferred_until, so a promote of such a candidate
    would spend a slot of the cap on a pending goal nothing collects. HIGH is no exception: its
    promote still counts against the cap the others meet."""
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", deferred_until=LATER, priority=priority)]
        + [_goal(f"g-200-0{i}") for i in range(2, 5)]}])
    assert _promote("g-200-01") == groom.RC_DEFERRED
    err = json.loads(capsys.readouterr().err)["error"]
    assert LATER in err and "--override-deferred" in err
    assert d.asps[0]["goals"][0]["status"] == "candidate" and not d.calls
    # the refused promote spent nothing: all three of the firing's slots still land
    assert [_promote(f"g-200-0{i}") for i in range(2, 5)] == [0, 0, 0]


def test_a_dry_run_names_the_deferred_refusal_too(daemon, capsys):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01", deferred_until=LATER)]}])
    assert verdict("--goal", "g-200-01", "--verdict", "promote", "--evidence", "x", "--dry-run") == groom.RC_DEFERRED
    assert not d.calls


@pytest.mark.parametrize("until", [EARLIER, STAMP, "next week", ""])
def test_a_deferred_until_that_holds_nothing_does_not_hold_a_promote(daemon, until):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01", deferred_until=until)]}])
    assert _promote("g-200-01") == 0
    assert d.asps[0]["goals"][0]["status"] == "pending"


def test_the_date_holds_a_promote_only(daemon):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", deferred_until=LATER), _goal("g-200-02", deferred_until=LATER)]}])
    assert verdict("--goal", "g-200-01", "--verdict", "keep") == 0
    assert verdict("--goal", "g-200-02", "--verdict", "close-moot", "--evidence", "premise gone") == 0
    assert d.asps[0]["goals"][1]["status"] == "skipped"


def test_an_override_promotes_a_future_deferred_candidate_and_records_why(daemon, capsys):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01", deferred_until=LATER)]}])
    assert verdict("--goal", "g-200-01", "--verdict", "promote", "--evidence", "x",
                   "--override-deferred", "the owner asked") == 0
    recorded = f"Deferred-date override (deferred_until {LATER}): the owner asked."
    goal = d.asps[0]["goals"][0]
    assert goal["status"] == "pending" and recorded in goal["progress_note"]
    assert json.loads(capsys.readouterr().out)["deferred_override"] == recorded
    rows, _malformed = groom.read_ledger()
    assert recorded in rows[0]["evidence"]["progress_note"]


@pytest.mark.parametrize("until, extra, rc, decision", [
    (LATER, (), groom.RC_DEFERRED, "block"),
    (LATER, ("--override-deferred", "the owner asked"), 0, "override"),
    (EARLIER, (), 0, "noop")])
def test_each_promote_decision_on_the_date_is_logged_and_a_dry_run_is_not(
        daemon, monkeypatch, until, extra, rc, decision):
    logged = []
    monkeypatch.setattr(groom, "_gate_log", lambda gate, outcome, **kw: logged.append((gate, outcome)))
    daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01", deferred_until=until)]}])
    argv = ("--goal", "g-200-01", "--verdict", "promote", "--evidence", "x", *extra)
    assert verdict(*argv, "--dry-run") == rc and logged == []  # reached the door, wrote no firing
    assert verdict(*argv) == rc
    assert logged == [(groom.DEFERRED_GATE_ID, decision)]


@pytest.mark.parametrize("argv", [
    ("--verdict", "keep", "--override-deferred", "why"),
    ("--verdict", "promote", "--evidence", "x", "--override-deferred", "  ")])
def test_the_override_applies_only_to_promote_and_needs_a_reason(daemon, argv):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01", deferred_until=LATER)]}])
    assert verdict("--goal", "g-200-01", *argv) == groom.RC_INVALID
    assert not d.calls


def test_the_bite_carries_deferred_until_and_leaves_a_future_one_out_of_promote_order(daemon, capsys):
    """The future-dated row is still offered, for a keep or a close, and it names a product outcome, so
    an order that ignored the date would lead with it."""
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _production_goal("g-100-01", "2026-09-01T08:00:00", work_class="framework", deferred_until=LATER,
                         product_outcome="shortens a measured loop"),
        _production_goal("g-200-01", "2026-09-10T08:00:00", work_class="framework", deferred_until=EARLIER),
        _production_goal("g-300-01", "2026-09-20T08:00:00", work_class="framework")]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    rows = {r["goal_id"]: r for r in out["bite"]}
    assert [r["goal_id"] for r in out["bite"]] == ["g-100-01", "g-200-01", "g-300-01"]
    assert rows["g-100-01"]["deferred_until"] == LATER and rows["g-200-01"]["deferred_until"] == EARLIER
    assert "deferred_until" not in rows["g-300-01"]
    assert out["promote_order"] == ["g-200-01", "g-300-01"]


def _owing(**kw):
    return {"from_goal": "g-100-07", "outcome_index": 1, "text": "the live run was read",
            "deferred_at": "2026-09-30T10:00:00", "deferred_by": "agent-b", **kw}


ANSWERED = _owing(outcome_index=2, disposition="met", evidence="seen 2026-09-30")


def test_the_bite_shows_the_outcomes_a_goal_still_owes_to_other_goals(daemon, capsys):
    """Such a goal holds a piece of another goal's work, and a judge who cannot see it closes that too."""
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", work_class="framework", deferred_outcomes=[_owing(), ANSWERED]),
        _goal("g-200-02", work_class="framework", deferred_outcomes=[ANSWERED]),
        _goal("g-200-03", work_class="framework", deferred_outcomes="prose")]}])
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    rows = {r["goal_id"]: r for r in json.loads(capsys.readouterr().out)["bite"]}
    assert rows["g-200-01"]["owes"] == ["g-100-07: the live run was read"]
    assert "owes" not in rows["g-200-02"] and "owes" not in rows["g-200-03"]


@pytest.mark.parametrize("held", [[], [_owing(text="the same outcome, handed over earlier")]])
def test_a_merge_hands_what_the_candidate_owes_to_its_survivor(daemon, monkeypatch, capsys, held):
    """The survivor then answers it at its own close, half an answer included. What is answered stays where
    it was answered, and a survivor that already holds the outcome refuses it: the merge stands, and the
    output says so."""
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", deferred_outcomes=[_owing(evidence="read half of it"), ANSWERED]),
        _goal("g-200-02", deferred_outcomes=list(held))]}])
    write = d.update_goal

    def update(gid, field, value, source="world"):
        if field == groom.deferred_outcomes.FIELD:  # the daemon's own rule for an append
            value, problems = groom.deferred_outcomes.resolve_append(value, d.find(gid)[1].get(field))
            if problems:
                raise groom._rt.RtError("refused", status=400, body="; ".join(problems))
        return write(gid, field, value, source)

    monkeypatch.setattr(groom._rt, "aspirations_update_goal", update)
    assert verdict("--goal", "g-200-01", "--verdict", "merge", "--survivor", "g-200-02",
                   "--evidence", "same scope") == (groom.RC_PARTIAL if held else 0)
    assert d.find("g-200-01")[1]["status"] == "superseded"
    assert d.find("g-200-02")[1]["deferred_outcomes"] == (held or [_owing()])
    warnings = json.loads(capsys.readouterr().out)["warnings"]
    assert ["not handed to g-200-02" in w and "already holds" in w for w in warnings] == [True] * len(held)


def test_invalid_arguments_are_refused_before_any_write(daemon, monkeypatch):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01"), _goal("g-200-02", status="completed"), _goal("g-200-03", status="pending")]}])

    def rb_read(method, path, query=None, body=None, headers=None):
        if query == "id=rb-1":
            return json.dumps({"id": "rb-1"})
        raise groom._rt.RtError("not found", status=404, body='{"error":"not_found"}')
    monkeypatch.setattr(groom._rt, "rt_call", rb_read)
    for argv in (["--verdict", "merge", "--survivor", "g-200-02", "--evidence", "x"],   # terminal survivor
                 ["--verdict", "merge", "--survivor", "g-999-01", "--evidence", "x"],   # absent
                 ["--verdict", "merge", "--survivor", "g-200-01", "--evidence", "x"],   # itself
                 ["--verdict", "rb-route", "--rb-id", "rb-2", "--evidence", "x"],       # constructed id
                 ["--verdict", "rb-route", "--rb-id", "2", "--evidence", "x"],
                 ["--verdict", "promote"],                                              # no evidence
                 ["--verdict", "close-moot", "--survivor", "g-200-03", "--evidence", "x"]):
        assert verdict("--goal", "g-200-01", *argv) == groom.RC_INVALID, argv
    assert d.calls == []
    assert verdict("--goal", "g-200-01", "--verdict", "rb-route", "--rb-id", "rb-1",
                   "--evidence", "encoded") == 0
    assert d.asps[0]["goals"][0]["status"] == "skipped"
    assert "routed to rb-1" in d.asps[0]["goals"][0]["outcome_note"]


def test_rb_route_names_its_ledger_verdict_and_nothing_else_does(daemon, monkeypatch):
    """: skipped's table default is close-moot, so an rb-route row would
    read close-moot unless the writer names its verdict. groom passes it through
    the status write's ledger channel, and ONLY when it differs from the default:
    a grooming promote, merge or close-moot body carries no channel key, so its
    row is unchanged and carries no promoted_by."""
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01"), _goal("g-200-02"), _goal("g-200-03"), _goal("g-200-04")]}])
    monkeypatch.setattr(groom._rt, "rt_call",
                        lambda method, path, query=None, body=None, headers=None:
                        json.dumps({"id": "rb-1"}))
    assert verdict("--goal", "g-200-01", "--verdict", "rb-route", "--rb-id", "rb-1",
                   "--evidence", "x") == 0
    assert verdict("--goal", "g-200-02", "--verdict", "close-moot", "--evidence", "x") == 0
    assert verdict("--goal", "g-200-03", "--verdict", "promote", "--evidence", "x") == 0
    assert verdict("--goal", "g-200-04", "--verdict", "merge", "--survivor", "g-200-03",
                   "--evidence", "x") == 0
    assert d.bodies["g-200-01"]["ledger_verdict"] == "rb-route"
    for gid in ("g-200-02", "g-200-03", "g-200-04"):
        assert not {"ledger_verdict", "ledger_evidence"} & set(d.bodies[gid]), (
            gid, d.bodies[gid])
    rows, _ = groom.read_ledger()
    by_goal = {r["goal_id"]: r for r in rows}
    assert {g: r["verdict"] for g, r in by_goal.items()} == {
        "g-200-01": "rb-route", "g-200-02": "close-moot",
        "g-200-03": "promote", "g-200-04": "merge"}
    assert all("promoted_by" not in r["evidence"] for r in rows)


# --- (e) where the audit block goes () ---------------------------------
#
# A promote leaves the goal OPEN, and the completed-not-closed slate admits any open
# goal with a non-empty outcome_note, so a promote that wrote one fed the slate by
# construction. The block now rides the progress_note APPEND companion; a terminal
# verdict keeps outcome_note because those goals never enter the slate.

def _slate():
    spec = importlib.util.spec_from_file_location(
        "cnc_slate", SCRIPTS / "completed-not-closed-slate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_promote_writes_its_block_to_progress_note_and_leaves_outcome_note_alone(daemon):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01"),
        _goal("g-200-02", outcome_note="earlier finding", progress_note="earlier progress")]}])
    assert verdict("--goal", "g-200-01", "--verdict", "promote", "--evidence", "real work") == 0
    assert verdict("--goal", "g-200-02", "--verdict", "promote", "--evidence", "more work") == 0
    g1, g2 = d.asps[0]["goals"]
    for gid in ("g-200-01", "g-200-02"):  # the APPEND companion, never the REPLACE one
        assert "progress_note" in d.bodies[gid] and "outcome_note" not in d.bodies[gid], (
            gid, d.bodies[gid])
    assert "outcome_note" not in g1 and g2["outcome_note"] == "earlier finding"
    assert g1["progress_note"] == (
        f"GROOM promote ({STAMP}, {AGENT}): {NEED_LINE}real work\n[appended:groom-promote-g-200-01]")
    assert g2["progress_note"] == (
        f"earlier progress\n\nGROOM promote ({STAMP}, {AGENT}): {NEED_LINE}more work\n"
        f"[appended:groom-promote-g-200-02]")
    assert groom._gfa().has_sentinel_line(g1["progress_note"], "[appended:groom-promote-g-200-01]")
    # a daemon that took the companion needs no second write
    assert not [c for c in d.calls if c[0] == "append"]
    # the §5 row still carries the verdict and the groomer's text
    rows, _ = groom.read_ledger()
    by_goal = {r["goal_id"]: r for r in rows}
    assert {g: r["verdict"] for g, r in by_goal.items()} == {
        "g-200-01": "promote", "g-200-02": "promote"}
    assert by_goal["g-200-01"]["evidence"]["progress_note"] == d.bodies["g-200-01"]["progress_note"]
    assert by_goal["g-200-01"]["evidence"]["outcome_note"] is None
    assert by_goal["g-200-02"]["evidence"]["outcome_note"] == "earlier finding"


def test_a_promoted_goal_is_not_completed_not_closed_but_executed_work_still_is(daemon):
    """The consumer half. Positive controls (guard-2421): the slate's own predicate
    admits the pre-fix shape (the block in outcome_note) and a goal an executor wrote a
    completion note on, so it can fire; the promoted goal differs from the first only
    in where the text sits."""
    slate = _slate()
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]}])
    assert verdict("--goal", "g-200-01", "--verdict", "promote", "--evidence", "real work") == 0
    promoted = d.asps[0]["goals"][0]
    assert promoted["status"] == "pending" and not slate.is_drain_candidate(promoted)
    block = d.bodies["g-200-01"]["progress_note"].split("\n[appended:")[0]
    assert slate.is_drain_candidate(dict(promoted, outcome_note=block))           # the old shape
    assert slate.is_drain_candidate(dict(promoted, status="in-progress",
                                         outcome_note="OUTCOME 1: MET — measured."))  # executed work


def test_a_terminal_verdict_still_writes_outcome_note(daemon, monkeypatch):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01"), _goal("g-200-02"), _goal("g-200-03"),
        _goal("g-200-04", status="pending")]}])
    monkeypatch.setattr(groom._rt, "rt_call",
                        lambda method, path, query=None, body=None, headers=None:
                        json.dumps({"id": "rb-1"}))
    assert verdict("--goal", "g-200-01", "--verdict", "merge", "--survivor", "g-200-04",
                   "--evidence", "same scope") == 0
    assert verdict("--goal", "g-200-02", "--verdict", "close-moot", "--evidence", "moot") == 0
    assert verdict("--goal", "g-200-03", "--verdict", "rb-route", "--rb-id", "rb-1",
                   "--evidence", "encoded") == 0
    for gid in ("g-200-01", "g-200-02", "g-200-03"):
        assert "outcome_note" in d.bodies[gid] and "progress_note" not in d.bodies[gid], gid
        assert "progress_note" not in d.find(gid)[1], gid


def test_a_daemon_that_ignores_the_companion_gets_the_block_in_a_second_write(daemon, capsys):
    """guard-5505: an older daemon ignores the unknown body key and answers 200, so the
    status flips and the text does not land. groom reads the stored goal back and writes
    the block itself, above the same sentinel the companion would have used."""
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]}])
    d.knows_progress = False
    assert verdict("--goal", "g-200-01", "--verdict", "promote", "--evidence", "real work") == 0
    g = d.asps[0]["goals"][0]
    assert g["status"] == "pending" and "outcome_note" not in g
    assert [c[0] for c in d.calls] == ["update", "append"]
    assert d.calls[1] == ("append", "g-200-01", "groom-promote-g-200-01")
    assert g["progress_note"] == (
        f"GROOM promote ({STAMP}, {AGENT}): {NEED_LINE}real work\n[appended:groom-promote-g-200-01]")
    assert "did not store the progress_note companion" in capsys.readouterr().err
    rows, _ = groom.read_ledger()
    assert "progress_note" not in rows[0]["evidence"]  # the row an older daemon cannot enrich


def test_a_failed_second_write_is_partial_and_the_warning_carries_the_retry(daemon, capsys):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]}])
    d.knows_progress, d.fallback_fails = False, True
    assert verdict("--goal", "g-200-01", "--verdict", "promote",
                   "--evidence", "real work") == groom.RC_PARTIAL
    g = d.asps[0]["goals"][0]
    assert g["status"] == "pending" and "progress_note" not in g  # the verdict stands
    err = capsys.readouterr().err
    assert ("goal-field-append.sh --source world g-200-01 progress_note "
            "groom-promote-g-200-01 ") in err
    assert f"GROOM promote ({STAMP}, {AGENT}): {NEED_LINE}real work" in err


def test_a_drain_on_an_older_daemon_reports_each_block_it_could_not_store(daemon, capsys):
    d = daemon(_drain_world())
    d.knows_progress, d.fallback_fails = False, True
    assert drain("--apply") == groom.RC_PARTIAL
    out = json.loads(capsys.readouterr().out)
    assert sorted(out["promoted"]) == ["g-200-01", "g-200-02", "g-201-01"]  # the promotes landed
    retries = [w for w in out["warnings"] if "goal-field-append.sh" in w]
    assert len(retries) == 3 and all("groom-drain-" in w for w in retries)


def test_verdict_exit_codes_never_collide_with_python_or_argparse():
    assert {groom.RC_STALE, groom.RC_CAP, groom.RC_INVALID, groom.RC_PARTIAL}.isdisjoint({0, 1, 2})


def test_the_kit_readback_reads_day_segments_through_the_ledger_wrapper(tmp_path, monkeypatch):
    """World rows land in telemetry/ day segments (): groom-kit.sh readback reads
    them through groom-ledger.sh."""
    import groom_kit
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    segment = ct.segment_path(tmp_path, datetime.date(2026, 10, 1))
    segment.parent.mkdir(parents=True)
    segment.write_text(json.dumps(
        {"ts": STAMP, "agent": AGENT, "goal_id": "g-200-01", "verdict": "keep", "evidence": {}}) + "\n",
        encoding="utf-8")
    store = groom_kit.RealBackend().world_ledger()
    assert [r["goal_id"] for r in store["rows"]] == ["g-200-01"] and store["total_rows"] == 1


def test_the_wrappers_exec_the_engine_and_pass_its_exit_code_through(tmp_path):
    env = dict(os.environ, MIND_WORLD=str(tmp_path), STORAGE_BACKEND="local")
    (tmp_path / ct.LEDGER_NAME).write_text(json.dumps(
        {"ts": STAMP, "agent": AGENT, "goal_id": "g-200-01", "verdict": "keep", "evidence": {}}) + "\n")

    def run(wrapper, *argv):
        return subprocess.run(bash_cmd(str(SCRIPTS / wrapper), *argv), capture_output=True,
                              text=True, env=env, timeout=120)
    led = run("groom-ledger.sh", "--verdict", "keep")
    assert led.returncode == 0, led.stderr
    assert json.loads(led.stdout)["matched"] == 1
    for wrapper in ("groom-bite.sh", "groom-verdict.sh", "drain-candidates-to-pending.sh",
                    "groom-demote.sh", "groom-tiers.sh"):
        assert "usage: groom.py" in run(wrapper, "--help").stdout
    assert run("groom-verdict.sh", "--goal", "g-200-01").returncode == 2  # --verdict missing
    assert "--evidence" in run("groom-demote.sh", "--help").stdout
    assert run("groom-demote.sh").returncode == 2  # --goal missing


def test_the_verdict_wrapper_gives_the_engine_a_client_timeout_longer_than_the_clients_own_default(tmp_path):
    """The client's 30 s ceiling (_rt.py) is shorter than the daemon's slow writes under load, so the
    write commits and the client dies before a keep's ledger row (g-353-250, g-353-12044). The wrapper
    owns the engine's ceiling and a caller's own value still wins. Run on a COPY beside a fake engine
    that prints the value it inherits, with the ambient variable removed (an ambient export would make
    the line under test redundant, rb-5433), and with a positive control: the same harness reads a copy
    WITHOUT the line as unset, so the 150 below is the line's doing."""
    home = tmp_path / "scripts"
    home.mkdir()
    (home / "_paths.sh").write_text(f'PROJECT_ROOT="{tmp_path.as_posix()}"\n')
    (home / "groom.py").write_text("")
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").write_text('#!/bin/sh\nprintf "%s\\n" "${RT_CURL_TIMEOUT-unset}"\n')
    (shim / "python3").chmod(0o755)

    def inherited(wrapper_text, **extra):
        (home / "groom-verdict.sh").write_text(wrapper_text)
        env = {k: v for k, v in os.environ.items() if k != "RT_CURL_TIMEOUT"}
        env.update(PATH=f"{shim}{os.pathsep}{env['PATH']}", **extra)
        r = subprocess.run(bash_cmd(str(home / "groom-verdict.sh")), capture_output=True,
                           text=True, env=env, timeout=60)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    real = (SCRIPTS / "groom-verdict.sh").read_text()
    stripped = "".join(ln for ln in real.splitlines(True) if "RT_CURL_TIMEOUT" not in ln)
    assert stripped != real
    assert inherited(stripped) == "unset"
    assert inherited(real) == "150"
    assert inherited(real, RT_CURL_TIMEOUT="40") == "40"


# --- (d) the §9 kill-switch drain () -----------------------------------

def _drain_world():
    return [{"id": "asp-200", "status": "active", "goals": [
                _goal("g-200-01"), _goal("g-200-02", outcome_note="earlier finding"),
                _goal("g-200-03", status="pending")]},
            {"id": "asp-201", "status": "active", "goals": [_goal("g-201-01")]}]


def drain(*argv):
    return groom.main(["drain", "--source", "world", *argv])


def test_a_drain_dry_run_names_every_candidate_and_writes_nothing(daemon, capsys):
    d = daemon(_drain_world())
    assert drain() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True and out["candidates"] == 3
    assert sorted(out["would_promote"]) == ["g-200-01", "g-200-02", "g-201-01"]
    assert "promoted" not in out            # a dry run must never read as a finished drain
    assert out["by_aspiration"] == {"world:asp-200": 2, "world:asp-201": 1}
    assert d.calls == [] and groom.read_ledger() == ([], 0)
    assert [g["status"] for a in d.asps for g in a["goals"]] == [
        "candidate", "candidate", "pending", "candidate"]


def test_a_drain_promotes_every_candidate_through_the_status_write_and_stamps_the_row(daemon, capsys):
    d = daemon(_drain_world())
    assert drain("--apply") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is False and out["remaining"] == [] and out["refused"] == []
    assert sorted(out["promoted"]) == ["g-200-01", "g-200-02", "g-201-01"]
    assert {g["status"] for a in d.asps for g in a["goals"]} == {"pending"}
    assert ("update", "g-200-03", "status") not in d.calls   # a pending goal is never touched
    rows, malformed = groom.read_ledger()
    assert malformed == 0 and len(rows) == 3
    assert {r["verdict"] for r in rows} == {"promote"}
    assert {r["evidence"]["promoted_by"] for r in rows} == {groom.DRAIN_PROMOTER}
    assert d.bodies["g-200-01"]["ledger_evidence"] == {"promoted_by": "kill-switch-drain"}
    # : the drain leaves the goal open, so its block is APPENDED to
    # progress_note and outcome_note keeps what it held
    drained = d.asps[0]["goals"][1]
    assert drained["outcome_note"] == "earlier finding"
    assert drained["progress_note"].startswith("KILL-SWITCH DRAIN (" + STAMP)
    assert drained["progress_note"].endswith("\n[appended:groom-drain-g-200-02]")
    assert "outcome_note" not in d.bodies["g-200-02"]
    assert {r["goal_id"]: r["evidence"]["progress_note"] for r in rows} == {
        gid: d.bodies[gid]["progress_note"] for gid in ("g-200-01", "g-200-02", "g-201-01")}


def test_a_drain_is_not_a_grooming_promote_and_spends_no_cap(daemon, capsys):
    cap = groom.SPEC_DEFAULTS["promote_cap_per_firing"]
    d = daemon([{"id": "asp-200", "status": "active",
                 "goals": [_goal(f"g-200-{i:02d}") for i in range(1, cap + 3)]}])
    assert drain("--apply") == 0            # more candidates than the cap, in one pass
    capsys.readouterr()
    assert [g["status"] for g in d.asps[0]["goals"]] == ["pending"] * (cap + 2)
    budget = groom.promote_budget(dict(groom.SPEC_DEFAULTS), AGENT, NOW)
    assert budget["used"] == 0 and budget["remaining"] == cap   # the groomers' budget is whole


def test_a_drain_that_leaves_a_candidate_behind_is_partial_and_says_which(daemon, monkeypatch, capsys):
    d = daemon(_drain_world())
    real = d.update_goal

    def flaky(gid, field, value, source="world"):
        if gid == "g-200-02":               # a write the store of record refuses
            raise groom._rt.RtError("boom", status=500, body='{"error":"store_down"}')
        if gid == "g-201-01":               # another groomer promoted it first
            d.find(gid)[1]["status"] = "pending"
            raise groom._rt.RtError("refused", status=400,
                                    body=json.dumps({"error": "invalid_status_transition"}))
        return real(gid, field, value, source)
    monkeypatch.setattr(groom._rt, "aspirations_update_goal", flaky)
    assert drain("--apply") == groom.RC_PARTIAL
    out = json.loads(capsys.readouterr().out)
    assert out["promoted"] == ["g-200-01"]
    assert out["remaining"] == ["g-200-02"]   # the verdict is the fresh read, not the write answers
    assert {r["goal_id"]: r["rc"] for r in out["refused"]} == {
        "g-200-02": groom.RC_ERROR, "g-201-01": groom.RC_STALE}


def test_a_drain_walks_every_queue_and_reads_them_all_before_its_first_write(daemon, monkeypatch, capsys):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]},
                {"id": "asp-901", "status": "active", "goals": [_goal("g-901-01")]}])
    queues = {"world": "asp-200", "agent": "asp-901"}
    seen, real = [], d.update_goal

    def read(source):
        return [copy.deepcopy(a) for a in d.asps if a["id"] == queues[source]]

    def recording(gid, field, value, source="world"):
        seen.append((source, gid))
        return real(gid, field, value, source)
    monkeypatch.setattr(groom, "read_aspirations", read)
    monkeypatch.setattr(groom._rt, "aspirations_update_goal", recording)
    assert groom.main(["drain", "--apply"]) == 0           # the default source is `all`
    assert seen == [("world", "g-200-01"), ("agent", "g-901-01")]
    capsys.readouterr()

    seen.clear()
    d.asps[0]["goals"].append(_goal("g-200-02"))

    def agent_queue_down(source):
        if source == "agent":
            raise groom.GroomError(groom.RC_ERROR, "agent queue unreadable")
        return read(source)
    monkeypatch.setattr(groom, "read_aspirations", agent_queue_down)
    assert groom.main(["drain", "--apply"]) == groom.RC_ERROR
    assert seen == [] and d.find("g-200-02")[1]["status"] == "candidate"


@pytest.mark.parametrize("flag_on", [True, False])
def test_a_drain_says_when_the_flag_is_still_on(daemon, monkeypatch, capsys, flag_on):
    daemon(_drain_world())
    monkeypatch.setattr(groom.intake_route, "load_config", lambda root: {"enabled": flag_on})
    assert drain("--apply") == 0
    cap = capsys.readouterr()
    assert json.loads(cap.out)["flag_enabled"] is flag_on
    assert ("candidate_tier.enabled is still true" in cap.err) is flag_on


# --- the pointer a move leaves behind -------------------------------------------

POINTER = _goal("g-115-09", status="superseded", rehomed_to="asp-301", last_modified=STAMP)
LIVE = _goal("g-115-09", status="pending", rehomed_from="asp-115")


def test_every_write_path_lookup_prefers_the_live_copy_over_the_pointer():
    items = [{"id": "asp-115", "goals": [POINTER]}, {"id": "asp-301", "goals": [LIVE]}]
    assert sweep_find_goal(items, "g-115-09") is LIVE
    assert aspirations.find_goal_in_aspirations(items, "g-115-09")[2]["id"] == "asp-301"
    lone = [{"id": "asp-115", "goals": [POINTER]}]          # a lone pointer is still found
    assert sweep_find_goal(lone, "g-115-09") is POINTER
    assert aspirations.find_goal_in_aspirations(lone, "g-115-09")[2]["id"] == "asp-115"


def test_the_pointer_wins_the_cross_box_merge_because_superseded_is_merge_terminal():
    stale_peer = _goal("g-115-09", last_modified="2026-09-30T00:00:00")  # a box that never saw the move
    assert coordination_merge._merge_goal(POINTER, stale_peer)["status"] == "superseded"
    assert coordination_merge._merge_goal(stale_peer, POINTER)["status"] == "superseded"
    # `superseded` is merge-terminal (: the merge layer mirrors
    # aspirations.TERMINAL_GOAL_STATUSES), so terminal-dominance holds the pointer even
    # when it does not out-date the peer: the move stays moved, in either argument order
    unstamped = dict(POINTER, last_modified="2026-09-29T00:00:00")
    assert coordination_merge._merge_goal(unstamped, stale_peer)["status"] == "superseded"
    assert coordination_merge._merge_goal(stale_peer, unstamped)["status"] == "superseded"
    # positive control (guard-6913): with no terminal status on either side the older copy
    # loses to the newer peer, so the terminal rule above is what holds the pointer
    soft = dict(unstamped, status="pending")
    assert coordination_merge._merge_goal(soft, stale_peer)["status"] == "candidate"


# --- the necessity test on a promote (owner 2026-11-13) -------------------------

def _raw_promote(gid, *extra):
    return groom.main(["verdict", "--goal", gid, "--verdict", "promote",
                       "--evidence", "real work", *extra])


def test_a_non_high_promote_that_names_no_necessity_is_refused_and_writes_nothing(daemon, capsys):
    d = daemon(_five())
    assert _raw_promote("g-200-01") == groom.RC_INVALID
    err = capsys.readouterr().err
    assert "nice-to-have" in err and all(k in err for k in groom.NECESSITY_CLASSES)
    assert d.calls == [] and d.find("g-200-01")[1]["status"] == "candidate"
    assert groom.read_ledger() == ([], 0)


def test_a_high_promote_needs_no_necessity_class(daemon):
    d = daemon(_five(priority="HIGH"))
    assert _raw_promote("g-200-01") == 0
    assert d.find("g-200-01")[1]["status"] == "pending"
    assert "NECESSITY" not in d.find("g-200-01")[1]["progress_note"]


def test_a_promote_carries_its_necessity_on_the_goal_and_on_its_ledger_row(daemon, capsys):
    d = daemon(_five())
    assert _raw_promote("g-200-01", "--necessity", "defect",
                        "--cites", "rb-77,msg-20261001-110000-agent-b-1") == 0
    line = "NECESSITY defect cites rb-77,msg-20261001-110000-agent-b-1"
    assert json.loads(capsys.readouterr().out)["necessity"] == line
    assert line in d.find("g-200-01")[1]["progress_note"]
    rows, _ = groom.read_ledger()
    assert rows[-1]["verdict"] == "promote" and line in rows[-1]["evidence"]["progress_note"]


def test_a_blocker_promote_must_cite_a_live_goal_that_is_needed_now(daemon, capsys):
    world = _five()
    world[0]["goals"] += [
        _goal("g-200-06", status="pending", priority="HIGH", blocked_by=["g-200-01"]),
        _goal("g-200-07", status="in-progress", priority="LOW", blocked_by=["g-200-02"]),
        _goal("g-200-08", status="pending", priority="MEDIUM", blocked_by=["g-200-01"]),
        _goal("g-200-09", status="completed", priority="HIGH", blocked_by=["g-200-01"])]
    d = daemon(world)
    # a candidate, a finished goal, an unknown id and an open goal that can wait itself: what
    # those wait for can wait too
    for cite in ("g-200-02", "g-200-09", "g-999-01", "g-200-08"):
        assert _raw_promote("g-200-01", "--necessity", "blocker", "--cites", cite) == groom.RC_INVALID
        assert "HIGH or in progress" in _last_error(capsys)
    assert d.find("g-200-01")[1]["status"] == "candidate"
    for gid, cite in (("g-200-01", "g-200-06"), ("g-200-02", "g-200-07")):
        assert _raw_promote(gid, "--necessity", "blocker", "--cites", cite) == 0
        assert d.find(gid)[1]["status"] == "pending"


def test_a_blocker_promote_is_refused_until_the_goal_it_cites_records_the_wait(daemon, capsys):
    """2026-12-27: the claim was taken on trust, and of 8 blocker promotes whose two goals were both
    still open, 1 was recorded. The refusal names the list the write replaces."""
    world = _five()
    world[0]["goals"] += [_goal("g-200-06", status="pending", priority="HIGH", blocked_by=["g-200-01"]),
                          _goal("g-200-07", status="in-progress")]
    d = daemon(world)
    for cite, listed in (("g-200-06", '["g-200-01"]'), ("g-200-07", "[]")):
        blocker = ("--necessity", "blocker", "--cites", cite)
        assert _raw_promote("g-200-03", *blocker) == groom.RC_INVALID
        why = _last_error(capsys)
        assert f"{cite} does not record that it waits for g-200-03 (its blocked_by is {listed})" in why
        assert "write that list with g-200-03 added (a write replaces it)" in why
        assert d.find("g-200-03")[1]["status"] == "candidate" and d.calls == []
    d.find("g-200-07")[1]["blocked_by"] = ["g-200-03"]
    assert _raw_promote("g-200-03", *blocker) == 0
    assert d.find("g-200-03")[1]["status"] == "pending"


def test_a_closing_promote_must_cite_a_live_aspiration(daemon):
    world = _five() + [{"id": "asp-201", "status": "completed", "goals": []}]
    d = daemon(world)
    assert _raw_promote("g-200-01", "--necessity", "closing", "--cites", "asp-201") == groom.RC_INVALID
    assert _raw_promote("g-200-01", "--necessity", "closing", "--cites", "asp-200") == 0
    assert d.find("g-200-01")[1]["status"] == "pending"


@pytest.mark.parametrize("cites", ["", "see the board", "g-200-01", "rb-1,nonsense"])
def test_a_missing_malformed_or_self_cite_is_refused(daemon, cites):
    d = daemon(_five())
    assert _raw_promote("g-200-01", "--necessity", "owner", "--cites", cites) == groom.RC_INVALID
    assert d.calls == []


def test_an_unknown_necessity_class_is_an_argument_error(daemon):
    daemon(_five())
    with pytest.raises(SystemExit) as exc:
        _raw_promote("g-200-01", "--necessity", "nice-to-have", "--cites", "rb-1")
    assert exc.value.code == 2


def test_necessity_flags_apply_only_to_promote(daemon):
    d = daemon(_five())
    assert groom.main(["verdict", "--goal", "g-200-01", "--verdict", "close-moot",
                       "--evidence", "done elsewhere", "--necessity", "owner",
                       "--cites", "rb-1"]) == groom.RC_INVALID
    assert d.calls == []


# --- demote: the one ledgered way back (owner 2026-11-13) -----------------------

EXEMPT = frozenset({"unblock", "alert-email", "failing_test", "drift_detected",
                    "user_directive", "user_directed", "decomposition", "insight_trigger"})


@pytest.fixture
def tier_on(monkeypatch):
    monkeypatch.setattr(groom.intake_route, "load_config",
                        lambda root: {"enabled": True, "exempt_origins": EXEMPT})


def demote(*argv):
    return groom.main(["demote", *argv])


def _pending_world(**kw):
    first = {"status": "pending", "origin_signal": "idea:polish", **kw}
    return [{"id": "asp-200", "status": "active",
             "goals": [_goal("g-200-01", **first),
                       _goal("g-200-02", status="pending")]}]


def test_a_demote_parks_a_pending_goal_and_ledgers_it(daemon, tier_on, capsys):
    d = daemon(_pending_world())
    assert demote("--goal", "g-200-01", "--evidence", "optional polish, no user waits on it") == 0
    g = d.find("g-200-01")[1]
    assert g["status"] == "candidate" and "groom_touched_at" not in g  # one store write ()
    assert "GROOM demote" in g["progress_note"] and "optional polish" in g["progress_note"]
    assert "outcome_note" not in g  # an open goal never carries one ()
    rows, _ = groom.read_ledger()
    assert len(rows) == 1 and rows[0]["verdict"] == "demote" and rows[0]["agent"] == AGENT
    assert rows[0]["evidence"]["groom_touched_at"] == STAMP  # the touch the bite reads
    assert rows[0]["evidence"]["from"] == "pending" and rows[0]["evidence"]["to"] == "candidate"
    assert json.loads(capsys.readouterr().out)["aspiration_id"] == "asp-200"
    # the bite then holds it as a just-judged goal, and the ledger reader can filter on it
    assert groom.main(["ledger", "--verdict", "demote"]) == 0


def test_a_demote_resume_completes_the_row_a_timed_out_write_left_behind(daemon, tier_on, capsys):
    # : a demote whose status write landed but whose §5 row never did (a client
    # timeout between the two) is completed on retry instead of answering rc 4.
    world = [{"id": "asp-200", "status": "active",
              "goals": [_goal("g-200-01", status="candidate",
                              progress_note="polished earlier\n\nGROOM demote text\n"
                                            + groom._gfa().sentinel_for("groom-demote-g-200-01"))]}]
    d = daemon(world)
    assert groom.read_ledger()[0] == []  # the timed-out demote left no row
    assert demote("--goal", "g-200-01", "--evidence", "optional polish, no user waits on it") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["resumed"] is True
    rows, _ = groom.read_ledger()
    assert len(rows) == 1 and rows[0]["verdict"] == "demote" and rows[0]["agent"] == AGENT
    assert rows[0]["evidence"]["from"] == "pending" and rows[0]["evidence"]["to"] == "candidate"
    assert "groom_touched_at" in rows[0]["evidence"]  # the row IS the stamp ()
    assert d.calls == []  # no second goal-field write: the row completes it
    # a second retry finds the row already there and answers the honest stale refusal
    assert demote("--goal", "g-200-01", "--evidence", "again") == groom.RC_STALE
    assert len(groom.read_ledger()[0]) == 1


def test_a_demote_resume_refuses_a_parked_goal_whose_sentinel_is_another_markers(daemon, tier_on):
    # control: a candidate carrying a DIFFERENT marker's sentinel is still refused rc 4.
    world = [{"id": "asp-200", "status": "active",
              "goals": [_goal("g-200-01", status="candidate",
                              progress_note="other\n\nGROOM demote text\n"
                                            + groom._gfa().sentinel_for("groom-promote-g-200-01"))]}]
    daemon(world)
    assert demote("--goal", "g-200-01", "--evidence", "x") == groom.RC_STALE
    assert groom.read_ledger()[0] == []


@pytest.mark.parametrize("kw, why", [
    ({"priority": "HIGH"}, "HIGH"),
    ({"recurring": True}, "recurring"),
    ({"claimed_by": "agent-b"}, "claimed"),
    ({"participants": ["agent", "user"]}, "owner"),
    ({"hypothesis_id": "2026-10-01_x"}, "resolve goal"),
    ({"origin_signal": "user_directive:keep it"}, "never parks"),
    ({"origin_signal": "alert-email:inbox"}, "never parks"),
    ({"owner_ask_provenance": {"kind": "inherited", "reason": "a part or a leftover of g-1-1"}}, "the owner asked for"),
])
def test_a_demote_refuses_what_the_routing_gate_would_never_park(daemon, tier_on, capsys, kw, why):
    d = daemon(_pending_world(**kw))
    assert demote("--goal", "g-200-01", "--evidence", "x") == groom.RC_INVALID
    assert why in capsys.readouterr().err
    assert d.calls == [] and d.find("g-200-01")[1]["status"] == "pending"
    assert groom.read_ledger() == ([], 0)


def test_a_demote_refuses_a_goal_another_open_goal_waits_on(daemon, tier_on, capsys):
    world = _pending_world()
    world[0]["goals"].append(_goal("g-200-03", status="pending", blocked_by=["g-200-01"]))
    d = daemon(world)
    assert demote("--goal", "g-200-01", "--evidence", "x") == groom.RC_INVALID
    assert "g-200-03" in capsys.readouterr().err
    assert d.find("g-200-01")[1]["status"] == "pending"
    # control: a FINISHED goal that once waited on it does not hold it
    world[0]["goals"][-1]["status"] = "completed"
    d = daemon(world)
    assert demote("--goal", "g-200-01", "--evidence", "x") == 0


def test_a_demote_refuses_a_goal_an_open_goal_waits_on_through_a_precondition(daemon, tier_on, capsys):
    """: the refusal and the bite's holding lane read one waiters(), which also reads a
    goal_completed_after precondition, the selector's second sequencing edge (g-115-11884)."""
    world = _pending_world()
    world[0]["goals"].append(_goal("g-200-03", status="pending", verification={"preconditions": [
        {"type": "goal_completed_after", "goal_id": "g-200-01", "after_ref": "2026-09-01"}]}))
    d = daemon(world)
    assert demote("--goal", "g-200-01", "--evidence", "x") == groom.RC_INVALID
    assert "g-200-03" in capsys.readouterr().err
    assert d.find("g-200-01")[1]["status"] == "pending"


def test_a_demote_of_a_goal_that_is_no_longer_pending_is_stale(daemon, tier_on):
    d = daemon([{"id": "asp-200", "status": "active",
                 "goals": [_goal("g-200-01", status="in-progress"), _goal("g-200-02")]}])
    assert demote("--goal", "g-200-01", "--evidence", "x") == groom.RC_STALE
    assert demote("--goal", "g-200-02", "--evidence", "x") == groom.RC_STALE  # already a candidate
    assert d.calls == []


def test_a_demote_needs_evidence_and_a_live_tier(daemon, monkeypatch):
    d = daemon(_pending_world())
    monkeypatch.setattr(groom.intake_route, "load_config",
                        lambda root: {"enabled": False, "exempt_origins": EXEMPT})
    assert demote("--goal", "g-200-01") == groom.RC_INVALID
    assert demote("--goal", "g-200-01", "--evidence", "x") == groom.RC_INVALID  # tier off (I1)
    assert d.calls == [] and d.find("g-200-01")[1]["status"] == "pending"


def test_a_dry_run_demote_writes_nothing(daemon, tier_on):
    d = daemon(_pending_world())
    assert demote("--goal", "g-200-01", "--evidence", "x", "--dry-run") == 0
    assert d.calls == [] and d.find("g-200-01")[1]["status"] == "pending"
    assert groom.read_ledger() == ([], 0)


def test_a_demote_row_never_spends_a_promote_budget():
    rows = [{"verdict": "demote", "agent": AGENT, "ts": "2026-10-01T11:00:00"}]
    assert groom.promotes_in_window(rows, AGENT, NOW - datetime.timedelta(hours=20)) == 0


def _timeout_after(d, apply_first):
    """update-goal that times out on the STATUS write, after (apply_first) or before the
    store write; every other field writes normally."""
    real = d.update_goal

    def update(gid, field, value, source="world"):
        if field != "status":
            return real(gid, field, value, source)
        if apply_first:
            real(gid, field, value, source)
        raise groom._rt.RtError("daemon transport failure: TimeoutError('timed out')")
    return update


def test_a_demote_whose_write_timed_out_after_it_landed_still_gets_its_row(daemon, tier_on,
                                                                          monkeypatch):
    d = daemon(_pending_world())
    monkeypatch.setattr(groom._rt, "aspirations_update_goal", _timeout_after(d, True))
    assert demote("--goal", "g-200-01", "--evidence", "x") == groom.RC_PARTIAL
    g = d.find("g-200-01")[1]
    assert g["status"] == "candidate" and "groom_touched_at" not in g
    rows, _ = groom.read_ledger()
    assert [(r["goal_id"], r["verdict"]) for r in rows] == [("g-200-01", "demote")]


def test_a_demote_whose_write_never_landed_writes_no_row(daemon, tier_on, monkeypatch):
    d = daemon(_pending_world())
    monkeypatch.setattr(groom._rt, "aspirations_update_goal", _timeout_after(d, False))
    assert demote("--goal", "g-200-01", "--evidence", "x") == groom.RC_ERROR
    assert d.find("g-200-01")[1]["status"] == "pending"
    assert groom.read_ledger() == ([], 0)


# --- (a2c) owned-redetection: the repeat-detection lane and its relief () ------------
#
# The selector's owned-redetection floor reads PENDING goals only, so a detector's owner that sits
# at `candidate` is never hoisted however many agents re-detect it. Two independent gates held such
# an owner at the groomer: the bite (a groom_bite-row cut whose key has no repeat-detection term) and
# the intake-pressure cap (a non-HIGH promote: 0 per firing while pressured). Measured 2026-11-14
# before the change: 13 of 2,659 candidates met the lift, none inside any first-20 bite, and a
# dry-run promote of one returned rc 5, so a fix to one gate alone is inert. These tests pin BOTH,
# and every ranking assertion names the rows the lane must NOT displace (guard-5632: a ranking test
# is vacuous until it shows the loser still present).

LIFT_KNOBS = {"enabled": True, "min_agents": 2, "window_days": 7}
#: two distinct agents inside the 7 days before NOW (2026-10-01): the lift holds
TWO_AGENTS = (("agent-b", "2026-09-30"), ("agent-c", "2026-10-01"))
WHY_TWO = "agent-b, agent-c re-detected within 7 d"


def _marks(*stamps):
    """A progress_note carrying one recheck line per (agent, date), as the 0.5k disposal writes them."""
    return "\n".join(f"lane re-fired [recheck:{a} {d}]: nothing new" for a, d in stamps)


def _knobs(monkeypatch, **override):
    monkeypatch.setattr(groom, "owned_redetection_knobs", lambda: dict(LIFT_KNOBS, **override),
                        raising=False)


def _bite(monkeypatch, capsys, groom_bite=2):
    """The bite as JSON, cut at `groom_bite` rows (the fixture's own cut is 20)."""
    monkeypatch.setattr(groom, "load_config",
                        lambda: (dict(groom.SPEC_DEFAULTS, groom_bite=groom_bite), "test"))
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    return json.loads(capsys.readouterr().out)


def _repeat_world():
    """asp-300 is the focus lane with one candidate; asp-200 holds, oldest first, the candidates a
    2-row bite shows after it, then the owners. g-200-90 and g-200-94 (HIGH) are re-detected by two
    distinct agents inside the window; the next three are the near misses the lane must refuse."""
    def owner(gid, created, stamps, **kw):
        return _goal(gid, created=created, intended_agent=AGENT, progress_note=_marks(*stamps), **kw)
    return [_lane(300, 1), {"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", created="2026-08-01", intended_agent=AGENT),
        _goal("g-200-02", created="2026-08-02", intended_agent=AGENT),
        _goal("g-200-03", created="2026-08-03", intended_agent=AGENT),
        owner("g-200-90", "2026-09-29", TWO_AGENTS),
        owner("g-200-91", "2026-09-29", TWO_AGENTS[:1]),                              # one agent
        owner("g-200-92", "2026-09-29", (("agent-b", "2026-09-20"), ("agent-c", "2026-09-21"))),  # aged out
        owner("g-200-93", "2026-09-29", (("agent-b", "2026-10-05"), ("agent-c", "2026-10-06"))),  # future-dated
        owner("g-200-94", "2026-09-30", TWO_AGENTS, priority="HIGH")]}]


def test_a_repeat_detected_owner_reaches_the_bite_without_displacing_a_row(daemon, monkeypatch, capsys):
    _focus(monkeypatch, ["asp-300"])
    daemon(_repeat_world())
    # the premise, measured on the same pool: with the lane off the owner is behind the cut, and
    # the two rows that lead the bite are the ones the lane must leave in place
    _knobs(monkeypatch, enabled=False)
    old = [r["goal_id"] for r in _bite(monkeypatch, capsys)["bite"]]
    assert old == ["g-300-01", "g-200-01"]
    _knobs(monkeypatch)
    out = _bite(monkeypatch, capsys)
    ids = [r["goal_id"] for r in out["bite"]]
    assert ids == ["g-200-90", "g-200-94"] + old      # the lane leads; every old row stays, in its order
    rows = {r["goal_id"]: r for r in out["bite"]}
    assert rows["g-200-90"]["recheck_lift"] == {"agents_in_window": ["agent-b", "agent-c"],
                                                "latest": {"agent-b": "2026-09-30",
                                                           "agent-c": "2026-10-01"}}
    assert not {"g-200-91", "g-200-92", "g-200-93"} & set(ids)   # one agent, aged out, future-dated
    assert "recheck_lift" not in rows["g-300-01"] and "recheck_lift" not in rows["g-200-01"]
    assert out["owned_redetection"] == dict(LIFT_KNOBS, lane_rows=2)


def test_the_bite_marks_the_lane_rows_a_pressured_promote_will_pass(daemon, monkeypatch, capsys):
    _focus(monkeypatch, ["asp-300"])
    _knobs(monkeypatch)
    daemon(_repeat_world())
    rows = {r["goal_id"]: r for r in _bite(monkeypatch, capsys)["bite"]}
    assert rows["g-200-90"]["lift_relief"] == WHY_TWO
    assert "lift_relief" not in rows["g-200-94"]        # HIGH is never capped: it asks for nothing
    assert "recheck_lift" in rows["g-200-94"]           # but it is still a repeat-detection


def test_without_pressure_the_lane_still_leads_but_no_row_claims_relief(daemon, monkeypatch, capsys):
    _pressure(monkeypatch, None)
    _knobs(monkeypatch)
    daemon(_repeat_world())
    out = _bite(monkeypatch, capsys)
    assert [r["goal_id"] for r in out["bite"]][:2] == ["g-200-90", "g-200-94"]
    assert not any("lift_relief" in r for r in out["bite"]) and "pressure" not in out["promote_budget"]


def test_the_lane_is_capped_at_the_bite_and_ordered_by_distinct_agents(daemon, monkeypatch, capsys):
    _pressure(monkeypatch, None)
    _knobs(monkeypatch)
    three = TWO_AGENTS + (("agent-d", "2026-09-29"),)
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", intended_agent=AGENT),
        _goal("g-200-81", intended_agent=AGENT, progress_note=_marks(*TWO_AGENTS)),
        _goal("g-200-82", intended_agent=AGENT, progress_note=_marks(*three)),
        _goal("g-200-83", intended_agent=AGENT, progress_note=_marks(*TWO_AGENTS))]}])
    ids = [r["goal_id"] for r in _bite(monkeypatch, capsys, groom_bite=2)["bite"]]
    # lane: 3 agents first, then id, cut at the bite ( is out); then the old rows not in it
    assert ids == ["g-200-82", "g-200-81", "g-200-01"]


def test_a_malformed_progress_note_is_no_repeat_detection_and_does_not_break_the_bite(
        daemon, monkeypatch, capsys):
    _pressure(monkeypatch, None)
    _knobs(monkeypatch)
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", intended_agent=AGENT, progress_note=["not", "a", "string"]),
        _goal("g-200-02", intended_agent=AGENT, progress_note=_marks(*TWO_AGENTS))]}])
    assert [r["goal_id"] for r in _bite(monkeypatch, capsys)["bite"]] == ["g-200-02", "g-200-01"]


@pytest.mark.parametrize("override", [{"enabled": False}, {"min_agents": 3}, {"window_days": 1}])
def test_the_lane_and_the_relief_follow_the_owned_redetection_knobs(daemon, monkeypatch, capsys,
                                                                    override):
    _focus(monkeypatch, ["asp-300"])
    _knobs(monkeypatch, **override)
    daemon(_repeat_world())
    out = _bite(monkeypatch, capsys)
    assert [r["goal_id"] for r in out["bite"]] == ["g-300-01", "g-200-01"]   # the bite as it was
    assert not any("recheck_lift" in r for r in out["bite"])
    assert _promote("g-200-90") == groom.RC_CAP
    assert HELD in _last_error(capsys)


def test_a_repeat_detected_owner_promotes_under_pressure_where_the_same_goal_without_the_lift_is_held(
        daemon, monkeypatch, capsys):
    _pressure(monkeypatch, PRESSURED)
    _knobs(monkeypatch)
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", progress_note=_marks(*TWO_AGENTS)),
        _goal("g-200-02", progress_note=_marks(*TWO_AGENTS[:1])),
        _goal("g-200-03")]}])
    # the controls first: one agent and no marker are held by the very cap the lift passes
    assert _promote("g-200-02") == groom.RC_CAP and _promote("g-200-03") == groom.RC_CAP
    assert HELD in _last_error(capsys)
    assert verdict("--goal", "g-200-01", "--verdict", "promote", "--evidence", "real work",
                   "--dry-run") == 0
    budget = json.loads(capsys.readouterr().out)["promote_budget"]
    assert budget["cap"] == 3 and budget["owned_redetection_relief"] == WHY_TWO
    assert "pressure" not in budget and "focus_lane_relief" not in budget and not d.calls
    assert _promote("g-200-01") == 0 and _status(d, "g-200-01") == "pending"


def test_a_relieved_lift_promote_still_meets_the_firings_own_cap(daemon, monkeypatch, capsys):
    _pressure(monkeypatch, PRESSURED)
    _knobs(monkeypatch)
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal(f"g-200-0{i}", progress_note=_marks(*TWO_AGENTS)) for i in range(1, 5)]}])
    assert [_promote(f"g-200-0{i}") for i in range(1, 5)] == [0, 0, 0, groom.RC_CAP]
    err = _last_error(capsys)
    assert "promote cap reached: 3/3" in err and f"owned-redetection relief ({WHY_TWO})" in err
    assert "only this firing's own cap binds" in err and HELD not in err


def test_a_lift_promote_names_its_relief_on_the_goal_and_on_its_ledger_row(daemon, monkeypatch):
    """The §5 row's evidence.progress_note is what a count of relief-attributed promotes reads, so
    the sentence rides it; a HIGH promote is never capped and carries none."""
    _pressure(monkeypatch, PRESSURED)
    _knobs(monkeypatch)
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", progress_note=_marks(*TWO_AGENTS)),
        _goal("g-200-02", priority="HIGH", progress_note=_marks(*TWO_AGENTS))]}])
    assert [_promote("g-200-01"), _promote("g-200-02")] == [0, 0]
    rows = {r["goal_id"]: r for r in groom.read_ledger()[0]}
    sentence = f"Owned-redetection relief ({WHY_TWO})."
    assert sentence in d.find("g-200-01")[1]["progress_note"]
    assert sentence in rows["g-200-01"]["evidence"]["progress_note"]
    assert "Owned-redetection relief" not in d.find("g-200-02")[1]["progress_note"]
    assert "Owned-redetection relief" not in rows["g-200-02"]["evidence"]["progress_note"]


def test_a_focus_lane_relief_is_named_before_the_lift(daemon, monkeypatch):
    _focus(monkeypatch, ["asp-300"])
    _knobs(monkeypatch)
    lane = _lane(300, 1, pending=1)
    lane["goals"][0]["progress_note"] = _marks(*TWO_AGENTS)
    d = daemon([lane])
    assert _promote("g-300-01") == 0
    note = d.find("g-300-01")[1]["progress_note"]
    assert "Focus-lane relief (asp-300): " in note and "Owned-redetection relief" not in note


def test_a_high_candidate_never_asks_for_the_lift(daemon, monkeypatch):
    _pressure(monkeypatch, PRESSURED)
    monkeypatch.setattr(groom, "owned_redetection_knobs",
                        lambda: pytest.fail("a HIGH promote needs no relief"), raising=False)
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01", priority="HIGH")]}])
    assert _promote("g-200-01") == 0 and _status(d, "g-200-01") == "pending"


def test_without_pressure_the_lift_is_never_asked_and_the_firings_cap_is_unchanged(daemon, monkeypatch):
    _pressure(monkeypatch, None)
    monkeypatch.setattr(groom, "owned_redetection_knobs",
                        lambda: pytest.fail("no pressure, no relief"), raising=False)
    daemon(_five(priority="MEDIUM"))
    assert [_promote(f"g-200-0{i}") for i in range(1, 5)] == [0, 0, 0, groom.RC_CAP]


def test_the_knobs_read_the_owned_redetection_block_through_the_selectors_overlay(monkeypatch):
    """The reader answers what goal-selector.load_owned_redetection_config answers: the block of
    aspirations.yaml, each value coerced to its default's type, an unset (null) key and an absent
    or non-mapping block on the defaults."""
    import _config_overlay
    asked = []

    def overlay(doc):
        monkeypatch.setattr(_config_overlay, "merged_config", lambda name: asked.append(name) or doc)

    overlay({"owned_redetection": {"enabled": False, "min_agents": "3", "window_days": None}})
    assert groom.owned_redetection_knobs() == {"enabled": False, "min_agents": 3, "window_days": 7}
    overlay({"owned_redetection": "not a mapping"})
    assert groom.owned_redetection_knobs() == {"enabled": True, "min_agents": 2, "window_days": 7}
    overlay({})   # an absent block runs on the defaults, as the selector's loader does
    assert groom.owned_redetection_knobs() == {"enabled": True, "min_agents": 2, "window_days": 7}
    assert set(asked) == {"aspirations.yaml"}


def test_an_unreadable_overlay_switches_the_lane_and_the_relief_off_loudly(monkeypatch, capsys):
    """Relief is the extension and the pressure cap the base: an overlay that cannot be read
    leaves the cap in force, and says so."""
    import _config_overlay

    def boom(name):
        raise OSError("overlay unreadable")

    monkeypatch.setattr(_config_overlay, "merged_config", boom)
    assert groom.owned_redetection_knobs()["enabled"] is False
    assert "owned_redetection config unreadable" in capsys.readouterr().err


# --- : a protect_class goal is not closed moot by a verdict ---------

@pytest.mark.parametrize("verdict_args", [
    ("close-moot", "--evidence", "premise gone"),
    ("merge", "--evidence", "same scope", "--survivor", "g-200-02"),
], ids=["close-moot", "merge"])
def test_a_protected_candidate_is_not_closed_moot_by_a_verdict(daemon, verdict_args):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", protect_class="money-path"), _goal("g-200-02", status="pending")]}])
    rc = verdict("--goal", "g-200-01", "--verdict", *verdict_args)
    assert rc == groom.RC_INVALID
    assert [g["status"] for g in d.asps[0]["goals"]] == ["candidate", "pending"]
    assert not [c for c in d.calls if c[1] == "g-200-01"]      # nothing was written, nothing re-homed


def test_a_protected_candidate_can_still_be_kept_or_promoted(daemon):
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01", protect_class="money-path"), _goal("g-200-03", protect_class="money-path")]}])
    assert verdict("--goal", "g-200-01", "--verdict", "keep", "--evidence", "still wanted") == 0
    assert verdict("--goal", "g-200-03", "--verdict", "promote", "--evidence", "real work") == 0


def test_an_unprotected_candidate_still_closes_moot(daemon):
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]}])
    assert verdict("--goal", "g-200-01", "--verdict", "close-moot", "--evidence", "premise gone") == 0
    assert d.asps[0]["goals"][0]["status"] == "skipped"


# --- (a2d) the holding lane: a candidate that holds other work leads the bite () ------
#
# A candidate holds work no other reader can release in two ways: an open goal waits on it (no
# selector sees a candidate, so that wait never ends), or it is the tail of a nearly done
# aspiration. Measured 2026-11-29 before the change: 86 of the 95 candidates of the four non-focus
# aspirations consolidation-health calls nearly done had no ledger row, because every focus-lane
# candidate sorts ahead of them, and 3 candidates sat in a live goal's blocked_by. Every ranking
# assertion names the rows the lane must not displace (guard-5632).

#: the 2-row bite before the change: the focus lane's two candidates
OLD_BITE = ["g-300-01", "g-300-02"]


def _plain_focus(monkeypatch, lanes):
    """strategic_focus names `lanes` and intake pressure is off: the lane orders, it relieves nothing."""
    _pressure(monkeypatch, None)
    monkeypatch.setattr(groom, "focus_directive", lambda: (list(lanes), {}))


def _held_world(waiter_status="pending", ratio=(9, 10), open_extra=0, tail=None, tail_asp=None,
                waiter_priority="HIGH", **edge):
    """asp-300 is the focus lane (OLD_BITE); asp-200 is young (2 of 10) and its candidate  is
    what g-200-p1 (agent-b's, so never in agent-a's bite) waits on, through `edge`; asp-250 is
    nearly done (`ratio`) and g-250-01 is its one candidate."""
    done, total = ratio
    return [_lane(300, 2), {
        "id": "asp-200", "status": "active", "progress": {"total_goals": 10, "completed_goals": 2},
        "goals": [_goal("g-200-05", created="2026-09-20", intended_agent=AGENT),
                  _goal("g-200-p1", status=waiter_status, intended_agent="agent-b",
                        priority=waiter_priority, **(edge or {"blocked_by": ["g-200-05"]}))]},
        dict({"id": "asp-250", "status": "active",
              "progress": {"total_goals": total, "completed_goals": done},
              "goals": ([_goal("g-250-01", created="2026-09-25", intended_agent=AGENT, **(tail or {}))]
                        + [_goal(f"g-250-p{i}", status="pending") for i in range(open_extra)]
                        + [_goal(f"g-250-d{i}", status="completed") for i in range(done)])},
             **(tail_asp or {}))]


def _hold_bite(monkeypatch, capsys, groom_bite=2, **cfg):
    """The bite as JSON, cut at `groom_bite` rows, with consolidation-health's threshold pinned at
    0.75 (its loader and its ratio stay the real ones)."""
    monkeypatch.setattr(groom._consolidation_health(), "_load_thresholds", lambda: (0.75, 0.25))
    monkeypatch.setattr(groom, "load_config",
                        lambda: (dict(groom.SPEC_DEFAULTS, groom_bite=groom_bite, **cfg), "test"))
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    return json.loads(capsys.readouterr().out)


def test_a_candidate_that_holds_other_work_leads_the_bite_and_displaces_no_row(daemon, monkeypatch,
                                                                               capsys):
    _plain_focus(monkeypatch, ["asp-300"])
    daemon(_held_world())
    # the premise, measured on the same pool: when no row holds anything, both are behind the cut
    real = groom.hold_reasons
    monkeypatch.setattr(groom, "hold_reasons", lambda asps, closing=None: ({}, []))
    assert [r["goal_id"] for r in _hold_bite(monkeypatch, capsys)["bite"]] == OLD_BITE
    monkeypatch.setattr(groom, "hold_reasons", real)
    out = _hold_bite(monkeypatch, capsys)
    # the waited-on candidate, then the closing tail, then the old bite, every row in its order
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-05", "g-250-01"] + OLD_BITE
    rows = {r["goal_id"]: r for r in out["bite"]}
    assert rows["g-200-05"]["holds"] == {"waited_on_by": ["g-200-p1"], "needed_by": ["g-200-p1"]}
    assert rows["g-250-01"]["holds"] == {"closing_tail": {"aspiration_ratio": 0.9, "open_goals": 1}}
    assert not any("holds" in rows[g] for g in OLD_BITE)
    assert out["holding_lane"] == {
        "room": 2, "waits_on": {"qualified": 1, "leading": 1},
        "closing_tail": {"enabled": True, "threshold": 0.75, "max_open": 80, "qualified": 1,
                         "leading": 1, "aspirations": [{"id": "asp-250", "candidates": 1,
                                                        "aspiration_ratio": 0.9, "open_goals": 1}]}}


@pytest.mark.parametrize("edge, leads", [
    ({"blocked_by": ["g-200-05"]}, True),
    ({"depends_on": ["g-200-05"]}, True),        # a string entry, as the demote refusal read it
    ({"verification": {"preconditions": [{"type": "goal_completed_after", "goal_id": "g-200-05",
                                          "after_ref": "2026-09-01"}]}}, True),
    ({"depends_on": [{"goal_id": "g-200-05", "expects": "a report"}]}, False),   # passes output
    ({"verification": {"preconditions": [{"type": "file_exists_after", "goal_id": "g-200-05"}]}},
     False),
])
def test_the_waits_on_kind_reads_three_edge_fields_and_no_other(daemon, monkeypatch, capsys, edge,
                                                                leads):
    _plain_focus(monkeypatch, ["asp-300"])
    daemon(_held_world(**edge))
    ids = [r["goal_id"] for r in _hold_bite(monkeypatch, capsys, closing_tail_max_open=0)["bite"]]
    assert ids == (["g-200-05"] + OLD_BITE if leads else OLD_BITE)


@pytest.mark.parametrize("status", ["completed", "skipped", "candidate"])
def test_a_waiter_that_is_not_open_holds_nothing(daemon, monkeypatch, capsys, status):
    _plain_focus(monkeypatch, ["asp-300"])
    daemon(_held_world(waiter_status=status))
    out = _hold_bite(monkeypatch, capsys, closing_tail_max_open=0)
    assert [r["goal_id"] for r in out["bite"]] == OLD_BITE
    assert out["holding_lane"]["waits_on"] == {"qualified": 0, "leading": 0}


@pytest.mark.parametrize("world, cfg, leads", [
    ({}, {}, True),                                              # 9 of 10 done, 1 open goal
    ({"ratio": (7, 10)}, {}, False),                             # 0.7: below the threshold
    ({"open_extra": 1}, {"closing_tail_max_open": 1}, False),    # 2 open goals over a max of 1
    ({"tail": {"recurring": True}}, {}, False),                  # a recurring candidate closes nothing
    ({"tail_asp": {"status": "completed"}}, {}, False),          # a dead aspiration is not closing
    ({}, {"closing_tail_max_open": 0}, False),                   # the kind switched off
])
def test_the_closing_tail_reads_consolidation_healths_predicate_and_its_own_cap(
        daemon, monkeypatch, capsys, world, cfg, leads):
    _plain_focus(monkeypatch, ["asp-300"])
    daemon(_held_world(waiter_status="completed", **world))
    out = _hold_bite(monkeypatch, capsys, **cfg)
    assert [r["goal_id"] for r in out["bite"]] == (["g-250-01"] + OLD_BITE if leads else OLD_BITE)
    if cfg.get("closing_tail_max_open") == 0:
        assert out["holding_lane"]["closing_tail"] == {
            "enabled": False, "why": "candidate_tier.closing_tail_max_open is 0"}


@pytest.mark.parametrize("bite, order", [
    # unread leads across both aspirations (asp-260 owes 2 open goals, asp-250 owes 4, so asp-260's
    # first); then the kept rows by the touch longest ago, whatever the aspiration: asp-260's kept
    # row comes last though its aspiration is the closer one
    (5, ["g-260-02", "g-250-02", "g-250-03", "g-250-01", "g-260-01"]),
    # a bite too short for all of them: the closer aspiration's kept row takes no lane slot from the
    # other aspiration's unread row (the same kept rows would otherwise lead every firing); the old
    # order's own third pick, , still follows the lane's three, displaced by none
    (3, ["g-260-02", "g-250-02", "g-250-03", "g-250-01"]),
    (2, ["g-260-02", "g-250-02"]),
])
def test_inside_the_lane_unread_leads_then_the_oldest_touch_whatever_the_aspiration(
        daemon, monkeypatch, capsys, bite, order):
    _pressure(monkeypatch, None)
    kept, kept_later = "2026-09-29T08:00:00", "2026-09-29T09:00:00"
    kept_longer, fresh = "2026-09-28T08:00:00", "2026-10-01T08:00:00"

    def nearly_done(num, candidates):
        return {"id": f"asp-{num}", "status": "active",
                "progress": {"total_goals": 10, "completed_goals": 9},
                "goals": candidates + [_goal(f"g-{num}-d{i}", status="completed") for i in range(9)]}
    daemon([nearly_done(250, [_goal("g-250-01", intended_agent=AGENT, groom_touched_at=kept),
                              _goal("g-250-02", intended_agent=AGENT),
                              _goal("g-250-03", intended_agent=AGENT, groom_touched_at=kept_longer),
                              _goal("g-250-04", intended_agent=AGENT, groom_touched_at=fresh)]),
            nearly_done(260, [_goal("g-260-01", intended_agent=AGENT, groom_touched_at=kept_later),
                              _goal("g-260-02", intended_agent=AGENT)])])
    out = _hold_bite(monkeypatch, capsys, groom_bite=bite)
    assert [r["goal_id"] for r in out["bite"]] == order
    assert out["skipped_fresh_touch"] == 1   #  is open, only fenced


def test_the_holding_lane_follows_the_lift_and_shares_its_cap(daemon, monkeypatch, capsys):
    _plain_focus(monkeypatch, ["asp-300"])
    _knobs(monkeypatch)
    world = _held_world()
    world[1]["goals"].append(_goal("g-200-90", intended_agent=AGENT,
                                   progress_note=_marks(*TWO_AGENTS)))
    daemon(world)
    out = _hold_bite(monkeypatch, capsys, groom_bite=2)
    # the lift row first, then the one holding row the room it leaves can take; the closing tail
    # is cut, and the summary counts it
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-90", "g-200-05"] + OLD_BITE
    lane = out["holding_lane"]
    assert lane["room"] == 1 and lane["waits_on"] == {"qualified": 1, "leading": 1}
    assert (lane["closing_tail"]["qualified"], lane["closing_tail"]["leading"]) == (1, 0)


def test_a_consolidation_health_that_cannot_load_turns_off_only_the_closing_tail(daemon, monkeypatch,
                                                                                 capsys):
    _plain_focus(monkeypatch, ["asp-300"])

    def boom():
        raise ImportError("no consolidation-health here")
    monkeypatch.setattr(groom, "_consolidation_health", boom)
    daemon(_held_world())
    monkeypatch.setattr(groom, "load_config",
                        lambda: (dict(groom.SPEC_DEFAULTS, groom_bite=2), "test"))
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    cap = capsys.readouterr()
    out = json.loads(cap.out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-05"] + OLD_BITE   # waits-on needs no predicate
    assert out["holding_lane"]["closing_tail"] == {
        "enabled": False, "why": "consolidation-health unavailable: ImportError"}
    assert "closing-tail lane is off" in cap.err


def test_the_closing_tail_calls_consolidation_healths_own_threshold_and_ratio():
    ch = groom._consolidation_health()
    knobs = groom.closing_tail_knobs(dict(groom.SPEC_DEFAULTS))
    assert knobs["enabled"] is True and knobs["threshold"] == ch._load_thresholds()[0]
    assert knobs["ratio"] is ch._completion_ratio
    assert knobs["max_open"] == groom.SPEC_DEFAULTS["closing_tail_max_open"] == 80


# --- (a2e) the holding-lane relief: a hold the promote's necessity proves passes the pressure cap -------
#
# The pressure cap (0 per firing for a non-HIGH promote while intake is pressured) held the candidates the
# holding lane leads the bite with: a promote of one still met the cap, so the lane moved a row in front of
# a groomer who then had to keep it. The relief lifts ONLY that cap, and only for a promote that names the
# necessity its hold proves, so the firing's own cap and the necessity test bind as before. Every control
# below is a promote the relief must NOT pass, held by the very cap the relieved one passes (guard-5632).

BLOCKER = ("--necessity", "blocker", "--cites", "g-200-71")
CLOSING = ("--necessity", "closing", "--cites", "asp-250")


def _cited(world):
    """The world with _held_world's waiter renamed to an id a cite can carry: a cite is g-NNN-NN, and the
    bite tests' g-200-p1 is not one."""
    return json.loads(json.dumps(world).replace("g-200-p1", "g-200-71"))


def _own_queue(world, pending=0, done=0):
    """`world` with the own queue of asp-250, the aspiration holding the closing tail, shaped: `pending`
    ready goals (g-250-r*) and `done` goals completed inside the 72 hours before NOW (g-250-w*). Its stored
    progress, which the closing-tail predicate reads, stays 9 of 10. The default queue is empty, so starved."""
    asp = next(a for a in world if a["id"] == "asp-250")
    asp["goals"] += [_goal(f"g-250-r{i}", status="pending") for i in range(pending)]
    asp["goals"] += [_goal(f"g-250-w{i}", status="completed", completed_at="2026-10-01T10:00:00")
                     for i in range(done)]
    return world


def _pressured_holds(daemon, monkeypatch, world=None, focus=(), cfg=RELIEF_CFG):
    """_held_world under intake pressure (cap 0, no repeat-detection) with focus-lane relief configured, which
    the closing half judges a holder's own queue by, and strategic_focus naming `focus` (no lane by default):
    g-200-05 is waited on by g-200-71, g-250-01 is the tail of asp-250, which holds no ready goal and so is
    starved, and g-300-01 and g-300-02 hold nothing."""
    _focus(monkeypatch, focus, cfg)
    monkeypatch.setattr(groom._consolidation_health(), "_load_thresholds", lambda: (0.75, 0.25))
    return daemon(_cited(world or _held_world()))


def test_a_waited_on_candidate_promotes_under_pressure_when_it_names_its_waiter(daemon, monkeypatch, capsys):
    d = _pressured_holds(daemon, monkeypatch)
    # the controls: the same candidate under a necessity its hold does not prove meets the cap the
    # relieved promote passes, and one the cited goal does not wait for is no blocker at all
    assert _raw_promote("g-200-05", "--necessity", "owner", "--cites", "msg-20261001-110000-agent-b-1") \
        == groom.RC_CAP
    assert HELD in _last_error(capsys)
    assert _raw_promote("g-300-01", *BLOCKER) == groom.RC_INVALID
    assert "g-200-71 does not record that it waits for g-300-01" in _last_error(capsys)
    assert d.calls == [] and _status(d, "g-200-05") == "candidate"
    assert _raw_promote("g-200-05", *BLOCKER) == 0
    assert _status(d, "g-200-05") == "pending"


def test_a_closing_tail_candidate_promotes_under_pressure_when_it_cites_its_aspiration(
        daemon, monkeypatch, capsys):
    d = _pressured_holds(daemon, monkeypatch)
    # the controls: the closing necessity citing a live aspiration that does not hold the candidate, a tail
    # candidate under the waiter's necessity, and a waited-on candidate under the closing one
    assert _raw_promote("g-250-01", "--necessity", "closing", "--cites", "asp-200") == groom.RC_CAP
    assert _raw_promote("g-250-01", *BLOCKER) == groom.RC_INVALID      # nothing waits for it
    assert _raw_promote("g-200-05", *CLOSING) == groom.RC_CAP
    # citing the aspiration that holds it: the cap refuses it, since a waited-on candidate has no closing-tail
    # hold, and that is not a hold that could not be read
    assert _raw_promote("g-200-05", "--necessity", "closing", "--cites", "asp-200") == groom.RC_CAP
    assert "unavailable" not in capsys.readouterr().err
    assert d.calls == [] and _status(d, "g-250-01") == "candidate"
    assert _raw_promote("g-250-01", *CLOSING) == 0
    assert _status(d, "g-250-01") == "pending"


@pytest.mark.parametrize("status, priority, passes", [
    ("pending", "HIGH", True), ("in-progress", "LOW", True), ("blocked", "HIGH", True),
    ("pending", "MEDIUM", False), ("blocked", "LOW", False), ("pending", None, False)])
def test_a_hold_lifts_the_cap_only_for_a_waiter_that_is_needed_now(
        daemon, monkeypatch, capsys, status, priority, passes):
    """Read again blind on 2026-12-26: both blocker promotes that were needed now held a HIGH goal,
    and the five that could wait held a MEDIUM or a finished one."""
    world = _held_world(waiter_status=status, waiter_priority=priority)
    holds = groom.hold_reasons(world)[0]["g-200-05"]
    assert holds["waited_on_by"] == ["g-200-p1"] and ("needed_by" in holds) is passes
    d = _pressured_holds(daemon, monkeypatch, world)
    rc = _raw_promote("g-200-05", *BLOCKER)
    assert (rc, _status(d, "g-200-05")) == ((0, "pending") if passes else (groom.RC_INVALID, "candidate"))
    # the waiting goal still counts for the demote refusal: work waits on it whatever its priority
    assert groom.waiters(world) == {"g-200-05": ["g-200-p1"]}


def test_a_blocker_cite_must_be_a_goal_that_waits_on_the_candidate(daemon, monkeypatch, capsys):
    world = _held_world()
    world[1]["goals"].append(_goal("g-200-72", status="pending", priority="HIGH", intended_agent="agent-b"))
    d = _pressured_holds(daemon, monkeypatch, world)
    # a live HIGH goal that records no wait is no waiter, pressure or not
    assert _raw_promote("g-200-05", "--necessity", "blocker", "--cites", "g-200-72") == groom.RC_INVALID
    assert "g-200-72 does not record that it waits for g-200-05" in _last_error(capsys)
    # one waiter among the cites is enough, and the sentence names only the waiter
    assert _raw_promote("g-200-05", "--necessity", "blocker", "--cites", "g-200-72,g-200-71") == 0
    assert "Holding-lane relief (waited on by g-200-71)." in d.find("g-200-05")[1]["progress_note"]


def test_a_relieved_holding_promote_names_its_relief_on_the_goal_and_on_its_ledger_row(daemon, monkeypatch):
    """The section 5 row's evidence.progress_note is what a count of relief-attributed promotes reads."""
    d = _pressured_holds(daemon, monkeypatch)
    assert _raw_promote("g-200-05", *BLOCKER) == 0 and _raw_promote("g-250-01", *CLOSING) == 0
    rows = {r["goal_id"]: r for r in groom.read_ledger()[0]}
    for gid, sentence in (("g-200-05", "Holding-lane relief (waited on by g-200-71)."),
                          ("g-250-01", "Holding-lane relief (closing tail of asp-250 at ratio 0.9 with 1 open; "
                                       "starved: 0 executable goals, under lane_floor 3).")):
        assert sentence in d.find(gid)[1]["progress_note"]
        assert sentence in rows[gid]["evidence"]["progress_note"]


def test_a_dry_run_promote_names_the_holding_relief_it_was_admitted_on(daemon, monkeypatch, capsys):
    d = _pressured_holds(daemon, monkeypatch)
    assert _raw_promote("g-200-05", *BLOCKER, "--dry-run") == 0
    budget = json.loads(capsys.readouterr().out)["promote_budget"]
    assert budget["cap"] == 3 and budget["holding_lane_relief"] == "waited on by g-200-71"
    assert "pressure" not in budget and "focus_lane_relief" not in budget and not d.calls


def test_a_relieved_holding_promote_still_meets_the_firings_own_cap(daemon, monkeypatch, capsys):
    _pressure(monkeypatch, PRESSURED)
    daemon([{"id": "asp-200", "status": "active", "goals": [
        *(_goal(f"g-200-0{i}", intended_agent=AGENT) for i in range(1, 5)),
        _goal("g-200-71", status="pending", priority="HIGH",
              blocked_by=[f"g-200-0{i}" for i in range(1, 5)])]}])
    assert [_raw_promote(f"g-200-0{i}", *BLOCKER) for i in range(1, 5)] == [0, 0, 0, groom.RC_CAP]
    err = _last_error(capsys)
    assert "promote cap reached: 3/3" in err and "holding-lane relief (waited on by g-200-71)" in err
    assert "only this firing's own cap binds" in err and HELD not in err


def test_a_high_candidate_never_asks_for_the_holding_relief(daemon, monkeypatch):
    """A HIGH promote is never capped, so it never asks: with the necessity and the cite its hold would
    prove, the hold is still not read (the trap fires if it is) and the note names no relief. The default
    necessity (owner) never reaches the check, so it cannot stand in for this one."""
    _pressure(monkeypatch, PRESSURED)
    monkeypatch.setattr(groom, "hold_reasons",
                        lambda *a, **k: pytest.fail("a HIGH promote needs no relief"), raising=False)
    world = _held_world()
    world[1]["goals"][0]["priority"] = "HIGH"      # , the candidate  waits on
    d = daemon(_cited(world))
    assert _raw_promote("g-200-05", *BLOCKER) == 0 and _status(d, "g-200-05") == "pending"
    assert "Holding-lane relief" not in d.find("g-200-05")[1]["progress_note"]


def test_without_pressure_the_holding_relief_is_never_asked_and_the_firings_cap_is_unchanged(
        daemon, monkeypatch):
    """Each promote names what its hold proves and none is relieved (the trap fires if one asks): the
    firing's own cap binds on the fourth, and the note names no relief."""
    _pressure(monkeypatch, None)
    monkeypatch.setattr(groom, "hold_reasons",
                        lambda *a, **k: pytest.fail("no pressure, no relief"), raising=False)
    d = daemon([{"id": "asp-200", "status": "active", "goals": [
        *(_goal(f"g-200-0{i}", intended_agent=AGENT) for i in range(1, 5)),
        _goal("g-200-71", status="pending", priority="HIGH",
              blocked_by=[f"g-200-0{i}" for i in range(1, 5)])]}])
    assert [_raw_promote(f"g-200-0{i}", *BLOCKER) for i in range(1, 5)] == [0, 0, 0, groom.RC_CAP]
    assert "Holding-lane relief" not in d.find("g-200-01")[1]["progress_note"]


def test_a_hold_that_cannot_be_read_leaves_the_pressure_cap_in_force(daemon, monkeypatch, capsys):
    d = _pressured_holds(daemon, monkeypatch)

    def boom(asps, closing=None):
        raise RuntimeError("hold read failed")
    monkeypatch.setattr(groom, "hold_reasons", boom)
    assert _raw_promote("g-200-05", *BLOCKER) == groom.RC_CAP
    cap = capsys.readouterr()
    assert HELD in json.loads(cap.err.strip().splitlines()[-1])["error"]
    assert "holding-lane relief unavailable (RuntimeError: hold read failed)" in cap.err
    assert d.calls == [] and _status(d, "g-200-05") == "candidate"


def test_a_repeat_detection_relief_is_named_before_the_holding_relief(daemon, monkeypatch):
    _knobs(monkeypatch)
    world = _held_world()
    world[1]["goals"][0]["progress_note"] = _marks(*TWO_AGENTS)
    d = _pressured_holds(daemon, monkeypatch, world)
    assert _raw_promote("g-200-05", *BLOCKER) == 0
    note = d.find("g-200-05")[1]["progress_note"]
    assert "Owned-redetection relief" in note and "Holding-lane relief" not in note


@pytest.mark.parametrize("how", ["closing_tail_max_open 0", "consolidation-health cannot load"])
def test_the_closing_tail_relief_goes_with_its_kind_and_the_waits_on_relief_needs_no_knob(
        daemon, monkeypatch, capsys, how):
    d = _pressured_holds(daemon, monkeypatch)
    if how.startswith("closing_tail_max_open"):
        monkeypatch.setattr(groom, "load_config",
                            lambda: (dict(groom.SPEC_DEFAULTS, closing_tail_max_open=0), "test"))
    else:
        def boom():
            raise ImportError("no consolidation-health here")
        monkeypatch.setattr(groom, "_consolidation_health", boom)
    assert _raw_promote("g-250-01", *CLOSING) == groom.RC_CAP
    assert HELD in _last_error(capsys)
    assert _raw_promote("g-200-05", *BLOCKER) == 0
    assert _status(d, "g-250-01") == "candidate" and _status(d, "g-200-05") == "pending"


def test_the_bite_marks_the_hold_rows_a_pressured_promote_will_pass(daemon, monkeypatch, capsys):
    _focus(monkeypatch, [])      # relief configured: a tail row claims its relief where its holder's queue allows
    daemon(_held_world())
    out = _hold_bite(monkeypatch, capsys, groom_bite=2)
    rows = {r["goal_id"]: r for r in out["bite"]}
    assert rows["g-200-05"]["hold_relief"] == ["blocker"] and rows["g-250-01"]["hold_relief"] == ["closing"]
    assert not any("hold_relief" in rows[g] for g in OLD_BITE)   # the rows the lane does not flag claim nothing
    assert out["promote_budget"]["pressure"]["hold_relief_rows"] == 2


def test_a_row_that_holds_both_ways_names_both_necessities(daemon, monkeypatch, capsys):
    _focus(monkeypatch, [])
    daemon(_held_world(blocked_by=["g-200-05", "g-250-01"]))
    rows = {r["goal_id"]: r for r in _hold_bite(monkeypatch, capsys)["bite"]}
    assert rows["g-250-01"]["hold_relief"] == ["blocker", "closing"]
    assert rows["g-200-05"]["hold_relief"] == ["blocker"]


def test_a_high_row_claims_no_holding_relief_and_the_header_counts_only_what_a_row_claims(
        daemon, monkeypatch, capsys):
    _pressure(monkeypatch, PRESSURED)
    daemon(_held_world(tail={"priority": "HIGH"}))
    out = _hold_bite(monkeypatch, capsys)
    rows = {r["goal_id"]: r for r in out["bite"]}
    assert "holds" in rows["g-250-01"] and "hold_relief" not in rows["g-250-01"]
    assert rows["g-200-05"]["hold_relief"] == ["blocker"]
    assert out["promote_budget"]["pressure"]["hold_relief_rows"] == 1


def test_a_row_that_another_relief_already_passes_claims_no_holding_relief(daemon, monkeypatch, capsys):
    """A repeat-detected owner passes the cap on its own relief, which a promote names first, so its row
    claims one relief and the header counts only the rows that claim the holding one."""
    _knobs(monkeypatch)
    _focus(monkeypatch, [])
    world = _held_world()
    world[1]["goals"][0]["progress_note"] = _marks(*TWO_AGENTS)
    daemon(world)
    out = _hold_bite(monkeypatch, capsys)
    rows = {r["goal_id"]: r for r in out["bite"]}
    assert "lift_relief" in rows["g-200-05"] and "holds" in rows["g-200-05"]
    assert "hold_relief" not in rows["g-200-05"] and rows["g-250-01"]["hold_relief"] == ["closing"]
    assert out["promote_budget"]["pressure"]["hold_relief_rows"] == 1


def test_without_pressure_no_row_claims_the_holding_relief(daemon, monkeypatch, capsys):
    _pressure(monkeypatch, None)
    daemon(_held_world())
    out = _hold_bite(monkeypatch, capsys)
    assert [r["goal_id"] for r in out["bite"]][:2] == ["g-200-05", "g-250-01"]   # the lane still leads
    assert not any("hold_relief" in r for r in out["bite"]) and "pressure" not in out["promote_budget"]


# --- (a2f) the closing half is judged on the holder's own queue (alpha's follow-up, 2026-11-30) ---------
#
# A closing-tail hold proves the candidate sits in a nearly done aspiration. It proves nothing about how much
# that aspiration already queues, which is what the pressure cap bounds and what the focus-lane relief asks of
# a lane on its own queue. So the closing half asks the holder the same question: it passes while the holder
# holds fewer than lane_floor executable goals or is under target_depth_days deep, and is held while the holder
# is full AND deep. Before it asked, hold_relief decided after candidate_relief had answered None for a lane
# the focus-lane test had just held, and lifted the cap off that lane. Each control is a promote the relieved
# ones must NOT pass, held by the very cap they pass (guard-5632).


def test_a_closing_tail_promote_is_held_while_its_aspirations_own_queue_is_full_and_deep(
        daemon, monkeypatch, capsys):
    d = _pressured_holds(daemon, monkeypatch, _own_queue(_held_world(), pending=40))   # 40 ready, none done
    assert _raw_promote("g-250-01", *CLOSING) == groom.RC_CAP
    assert HELD in _last_error(capsys)
    assert d.calls == [] and _status(d, "g-250-01") == "candidate"
    # the waits-on half asks nothing of a lane: its hold is the open goal that waits, whatever else is queued
    assert _raw_promote("g-200-05", *BLOCKER) == 0 and _status(d, "g-200-05") == "pending"


@pytest.mark.parametrize("shape, open_goals, reading", [
    ({}, 1, "starved: 0 executable goals, under lane_floor 3"),
    ({"pending": 2}, 3, "starved: 2 executable goals, under lane_floor 3"),
    ({"pending": 40, "done": 300}, 41, "its own queue is 0.4 days deep, under 21 days"),
])
def test_a_closing_tail_promote_passes_while_its_aspirations_own_queue_is_starved_or_shallow(
        daemon, monkeypatch, shape, open_goals, reading):
    d = _pressured_holds(daemon, monkeypatch, _own_queue(_held_world(), **shape))
    assert _raw_promote("g-250-01", *CLOSING) == 0
    # the stamp carries the lane's own reading, so a count of relief-attributed promotes can tell why it was open
    assert (f"Holding-lane relief (closing tail of asp-250 at ratio 0.9 with {open_goals} open; {reading})."
            in d.find("g-250-01")[1]["progress_note"])


def test_a_focus_lane_the_candidate_tier_holds_is_held_for_its_closing_tail_too(daemon, monkeypatch, capsys):
    """The case that broke it: candidate_relief answers None for a lane the focus-lane test holds, and the
    closing relief, asked next, lifted the cap off the lane the test had just held."""
    d = _pressured_holds(daemon, monkeypatch, _own_queue(_held_world(), pending=40), focus=["asp-250"])
    assert _raw_promote("g-250-01", *CLOSING) == groom.RC_CAP
    assert HELD in _last_error(capsys)
    assert d.calls == [] and _status(d, "g-250-01") == "candidate"


@pytest.mark.parametrize("members, passes", [(["g-250-d0"], False), (["g-250-01"], True)])
def test_a_closing_lane_holder_relieves_its_closing_work_and_nothing_else(
        daemon, monkeypatch, capsys, members, passes):
    world = _held_world()
    world[2]["closing_set"] = members      # asp-250 freezes a closing set: relieved, for its closing work only
    d = _pressured_holds(daemon, monkeypatch, world)
    assert _raw_promote("g-250-01", *CLOSING) == (0 if passes else groom.RC_CAP)
    if passes:
        assert ("closing lane (1 in its frozen set): its closing work promotes)."
                in d.find("g-250-01")[1]["progress_note"])
    else:
        assert HELD in _last_error(capsys) and _status(d, "g-250-01") == "candidate"


@pytest.mark.parametrize("what", ["focus_directive", "predicates"])
def test_a_reading_of_the_holders_queue_that_cannot_be_made_leaves_the_pressure_cap_in_force(
        daemon, monkeypatch, capsys, what):
    d = _pressured_holds(daemon, monkeypatch)    # asp-250 is starved: a reading that could be made would relieve

    def boom(*a, **k):
        raise RuntimeError("no reading")
    monkeypatch.setattr(groom if what == "focus_directive" else groom.intake_pressure, what, boom)
    assert _raw_promote("g-250-01", *CLOSING) == groom.RC_CAP
    cap = capsys.readouterr()
    assert HELD in json.loads(cap.err.strip().splitlines()[-1])["error"]
    assert "focus-lane relief unavailable (RuntimeError: no reading)" in cap.err
    assert d.calls == [] and _status(d, "g-250-01") == "candidate"
    assert _raw_promote("g-200-05", *BLOCKER) == 0      # the waits-on kind reads no lane: its relief stands


@pytest.mark.parametrize("cfg", [
    dict(RELIEF_CFG, focus_lane_relief={"enabled": False}),
    {k: v for k, v in RELIEF_CFG.items() if k != "focus_lane_relief"},
])
def test_with_focus_lane_relief_off_the_closing_half_is_off_and_the_waits_on_half_is_not(
        daemon, monkeypatch, capsys, cfg):
    d = _pressured_holds(daemon, monkeypatch, cfg=cfg)     # asp-250 is starved, but nothing asks the lane test
    assert _raw_promote("g-250-01", *CLOSING) == groom.RC_CAP
    assert HELD in _last_error(capsys)
    assert _raw_promote("g-200-05", *BLOCKER) == 0
    assert _status(d, "g-250-01") == "candidate" and _status(d, "g-200-05") == "pending"


def test_a_closing_tail_promote_asks_only_about_the_aspiration_that_holds_the_candidate(daemon, monkeypatch):
    d = _pressured_holds(daemon, monkeypatch)
    asked, real = [], groom.intake_pressure.focus_verdicts
    monkeypatch.setattr(groom.intake_pressure, "focus_verdicts",
                        lambda lanes, *a, **k: asked.append(list(lanes)) or real(lanes, *a, **k))
    assert _raw_promote("g-250-01", *CLOSING) == 0 and _status(d, "g-250-01") == "pending"
    assert asked == [["asp-250"]]      # not the focus lanes, and not the aspiration that holds the waiter


def test_relief_verdicts_judges_a_lane_the_directive_does_not_name_only_when_asked_for_it_whole(monkeypatch):
    _focus(monkeypatch, ["asp-300"])
    asps, pressure = _held_world(), groom.pressure_state(NOW)
    assert set(groom.relief_verdicts(asps, pressure, NOW)) == {"asp-300"}                  # the focus lanes
    assert groom.relief_verdicts(asps, pressure, NOW, lanes=["asp-250"]) == {}             # not named: none
    whole = groom.relief_verdicts(asps, pressure, NOW, lanes=["asp-250"], whole=True)
    assert set(whole) == {"asp-250"} and whole["asp-250"]["relieved"] is True              # starved


@pytest.mark.parametrize("focus", [[], ["asp-250"]])
def test_the_bite_claims_the_closing_relief_only_for_a_tail_whose_aspirations_own_queue_lets_it_past(
        daemon, monkeypatch, capsys, focus):
    _focus(monkeypatch, focus)
    daemon(_own_queue(_held_world(), pending=40))      # asp-250 is full and deep: its tail row still holds
    out = _hold_bite(monkeypatch, capsys, groom_bite=2)
    rows = {r["goal_id"]: r for r in out["bite"]}
    assert "closing_tail" in rows["g-250-01"]["holds"] and "hold_relief" not in rows["g-250-01"]
    assert rows["g-200-05"]["hold_relief"] == ["blocker"]
    assert out["promote_budget"]["pressure"]["hold_relief_rows"] == 1


def test_a_row_that_holds_both_ways_claims_only_the_relief_its_holder_allows(daemon, monkeypatch, capsys):
    _focus(monkeypatch, [])
    daemon(_own_queue(_held_world(blocked_by=["g-200-05", "g-250-01"]), pending=40))
    rows = {r["goal_id"]: r for r in _hold_bite(monkeypatch, capsys)["bite"]}
    assert rows["g-250-01"]["hold_relief"] == ["blocker"]       # waited on, in a queue the lane test holds


def test_the_necessity_table_covers_exactly_the_holds_the_lane_writes():
    closing = {"enabled": True, "threshold": 0.75, "max_open": 80,
               "ratio": groom._consolidation_health()._completion_ratio}
    holds, _tails = groom.hold_reasons(_held_world(blocked_by=["g-200-05", "g-250-01"]), closing)
    # waited_on_by names every waiter; needed_by, the half a necessity proves, those needed now
    assert set().union(*holds.values()) == set(groom.HOLD_NECESSITY) | {"waited_on_by"}
    assert set(groom.HOLD_NECESSITY.values()) <= set(groom.NECESSITY_CLASSES)


# --- the supply class: worker Bodies parked for want of work (owner 2026-12-09) ----------

_NOW = datetime.datetime(2026, 12, 9, 14, 0, 0)
_PARK = "msg-20261209-125710-agent-a-1529"   # 1 h 3 min before _NOW, posted by agent-a


def _supply(goal, cites, now=_NOW, short=False):
    return groom.check_necessity(goal, "supply", cites, [], now=now, short=short)


def test_a_supply_promote_cites_a_fresh_park_post_and_names_it():
    assert _supply({"id": "g-200-01", "priority": "MEDIUM"}, _PARK) == f"NECESSITY supply cites {_PARK}"


@pytest.mark.parametrize("cites", [
    "msg-20261209-075959-agent-a-1",     # 6 h 0 min 1 s old
    "msg-20261209-150000-agent-a-1",     # in the future
    "g-200-02,rb-77",                    # no board message at all
])
def test_a_supply_promote_without_a_fresh_park_cite_is_refused(cites):
    with pytest.raises(groom.GroomError) as e:
        _supply({"id": "g-200-01"}, cites)
    assert e.value.rc == groom.RC_INVALID and "park post" in str(e.value)


@pytest.mark.parametrize("short", [False, True])
def test_a_supply_promote_of_a_reducer_only_goal_is_refused(short):
    with pytest.raises(groom.GroomError) as e:
        _supply({"id": "g-200-01", "executable_by_role": "reducer"}, _PARK, short=short)
    assert "executable_by_role=reducer" in str(e.value)


def test_a_routed_supply_promote_needs_a_park_post_by_that_agent():
    assert _supply({"id": "g-200-01", "intended_agent": "agent-a"}, _PARK)
    assert _supply({"id": "g-200-01", "intended_agent": "either"}, _PARK)
    with pytest.raises(groom.GroomError) as e:
        _supply({"id": "g-200-01", "intended_agent": "agent-b"}, _PARK)
    assert "routed to agent-b" in str(e.value)


def test_while_the_queue_is_short_a_supply_promote_needs_no_park_post(daemon, monkeypatch, capsys):
    """A groomer fills the gap before a worker parks, and only the gap: the promote that closes it
    is the last one without a park post. The cite still has to be an id."""
    goal = {"id": "g-200-01", "priority": "MEDIUM", "intended_agent": "agent-b"}
    assert _supply(goal, "asp-200", short=True) == "NECESSITY supply cites asp-200"
    with pytest.raises(groom.GroomError) as e:
        _supply(goal, "nothing in stock", short=True)
    assert e.value.rc == groom.RC_INVALID
    # through the verdict: one goal short of the target, on one reading for both promotes
    _pressure(monkeypatch, dict(FLOW, executable=11))
    d = daemon(_goals(2, priority="MEDIUM"))
    assert _raw_promote("g-200-01", "--necessity", "supply", "--cites", "asp-200") == 0
    assert _status(d, "g-200-01") == "pending"
    assert _raw_promote("g-200-02", "--necessity", "supply", "--cites", "asp-200") == groom.RC_INVALID
    assert "the queue is not short of ready work" in _last_error(capsys)
    assert _status(d, "g-200-02") == "candidate"


# --- a cite names a record that exists () -------------------------------------
# check_necessity takes a resolve seam and the promote door gives it live_cite_resolver. The daemon
# fixture swaps in a resolver that knows every id, so the tests below name their own.

_REAL_RESOLVER = groom.live_cite_resolver   # captured at import, before a fixture swaps it
_MADE_UP_GOAL = "g-999-99999"
_MADE_UP_MSG = "msg-20261209-130000-agent-a-9999"   # 1 h before _NOW: inside the supply window
_NEED_WORLD = [{"id": "asp-200", "status": "active",
                "goals": [_goal("g-200-08", status="pending", priority="HIGH", blocked_by=["g-200-01"])]}]


def _knows(*known):
    """A resolver that knows exactly these ids: the seam for stores the test does not build."""
    return lambda ids: ([i for i in ids if i not in known], [])


def _need(necessity, cites, resolve, asps=(), now=None):
    return groom.check_necessity({"id": "g-200-01", "priority": "MEDIUM"}, necessity, cites,
                                 list(asps), now=now, resolve=resolve)


@pytest.mark.parametrize("necessity, real", [
    ("owner", "msg-20261001-110000-agent-b-1"),
    ("blocker", "g-200-08"),
    ("defect", "rb-77"),
    ("closing", "asp-200"),
    ("supply", _PARK),
])
def test_a_cite_that_names_no_record_is_refused_in_every_class_and_named(necessity, real):
    with pytest.raises(groom.GroomError) as e:
        _need(necessity, f"{real},{_MADE_UP_GOAL}", _knows(real), _NEED_WORLD, _NOW)
    assert e.value.rc == groom.RC_INVALID
    assert f"--cites ['{_MADE_UP_GOAL}']" in str(e.value)      # the made-up id alone is named
    # the control: the real cite alone passes the same class through the same resolver
    assert _need(necessity, real, _knows(real), _NEED_WORLD, _NOW) == f"NECESSITY {necessity} cites {real}"


def test_a_cite_of_a_made_up_message_inside_the_supply_window_is_refused_and_a_park_post_passes():
    # the shape rule alone took it: a well-formed id, 1 h old, from an agent that posts
    assert _need("supply", _MADE_UP_MSG, None, now=_NOW) == f"NECESSITY supply cites {_MADE_UP_MSG}"
    with pytest.raises(groom.GroomError) as e:
        _need("supply", _MADE_UP_MSG, _knows(_PARK), now=_NOW)
    assert e.value.rc == groom.RC_INVALID and f"--cites ['{_MADE_UP_MSG}']" in str(e.value)
    assert _need("supply", _PARK, _knows(_PARK), now=_NOW) == f"NECESSITY supply cites {_PARK}"


def test_without_a_resolver_the_cite_check_is_shape_only():
    # precheck-eval's supply test and the direct callers pass none and keep the shape rule
    assert _need("owner", _MADE_UP_GOAL, None) == f"NECESSITY owner cites {_MADE_UP_GOAL}"


def test_a_cite_a_store_could_not_answer_is_an_error_not_a_refusal_or_a_pass():
    mixed = lambda ids: ([_MADE_UP_GOAL], [(_PARK, "the board channel list could not be read: down")])
    with pytest.raises(groom.GroomError) as e:
        _need("supply", f"{_PARK},{_MADE_UP_GOAL}", mixed, now=_NOW)
    assert e.value.rc == groom.RC_ERROR and _PARK in str(e.value) and "run the promote again" in str(e.value)


class RtStub:
    """groom._rt reduced to what the cite resolver asks the daemon, each call kept in calls: the queue
    archive read, the board channel list and channel reads, and the rb and guard readers. A value that
    is an exception is raised, a string is the raw body, a list of rows is JSONL, else the JSON body."""

    def __init__(self, monkeypatch, archives=None, channels=None, board=None, records=None):
        self.calls = []
        self.archives, self.channels = archives or {}, channels
        self.board, self.records = board or {}, records or {}
        monkeypatch.setattr(groom._rt, "aspirations_read", self.aspirations_read)
        monkeypatch.setattr(groom._rt, "rt_call", self.rt_call)

    @staticmethod
    def _body(got):
        if isinstance(got, Exception):
            raise got
        return got if isinstance(got, str) else json.dumps(got)

    def aspirations_read(self, source="world", active=False, archive=False, **kw):
        assert archive, "the resolver reads a live queue through read_aspirations"
        self.calls.append(("archive", source))
        return self._body(self.archives[source])

    def rt_call(self, method, path, query=None, body=None, headers=None):
        assert method == "GET"
        if path == "/v1/board/channels":
            self.calls.append(("channels",))
            return self._body(self.channels if isinstance(self.channels, Exception)
                              else {"ok": True, "channels": self.channels})
        if path == "/v1/board/read":
            self.calls.append(("read", query["channel"], query["since"], query["json"]))
            got = self.board[query["channel"]]
            if isinstance(got, list):
                got = "".join(json.dumps(r) + "\n" for r in got)
            return self._body(got)
        self.calls.append(("record", path, query))
        return self._body(self.records[(path, query.split("=", 1)[1])])


def _rows(*ids):
    return [{"id": i, "author": "agent-a", "channel": "c", "type": "status",
             "timestamp": "2026-12-09T13:00:00", "text": "t"} for i in ids]


_CHANNELS = [{"name": n} for n in ("coordination", "coordination-reads", "coordination-archive",
                                    "findings", "__guardtest__")]


def _boards(**held):
    """coordination and findings hold the rows given; a name no post can be made in answers 400."""
    return {"coordination": [], "findings": [], "__guardtest__": groom._rt.RtError("bad", status=400),
            **held}


def _queue_resolver(monkeypatch, live=(), other=(), archives=None, source="world"):
    reads = []
    monkeypatch.setattr(groom, "read_aspirations",
                        lambda s: (reads.append(s), copy.deepcopy(list(other)))[1])
    stub = RtStub(monkeypatch, archives=archives)
    return _REAL_RESOLVER(source, list(live), now=_NOW), stub, reads


def test_cite_resolver_finds_a_live_goal_and_aspiration_with_no_read(monkeypatch):
    live = [{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]}]
    resolve, stub, reads = _queue_resolver(monkeypatch, live=live)
    assert resolve(["g-200-01", "asp-200"]) == ([], []) and stub.calls == [] and reads == []


def test_cite_resolver_reads_the_other_queue_then_each_archive_only_while_an_id_is_unplaced(monkeypatch):
    other = [{"id": "asp-300", "status": "active", "goals": [_goal("g-300-01")]}]
    archived = [{"id": "asp-100", "status": "completed",
                 "goals": [_goal("g-100-03", status="completed")]}]
    resolve, stub, reads = _queue_resolver(monkeypatch, other=other,
                                           archives={"world": archived, "agent": archived})
    assert resolve(["g-300-01"]) == ([], []) and reads == ["agent"] and stub.calls == []
    assert resolve(["g-100-03", "asp-100"]) == ([], []) and stub.calls == [("archive", "world")]
    stub.calls.clear()
    # the made-up id is named, and the real one beside it stays resolved
    assert resolve([_MADE_UP_GOAL, "g-100-03"]) == ([_MADE_UP_GOAL], [])
    assert stub.calls == [("archive", "world"), ("archive", "agent")]


def test_cite_resolver_of_an_agent_queue_reads_the_world_queue_as_the_other(monkeypatch):
    world = [{"id": "asp-300", "status": "active", "goals": [_goal("g-300-01")]}]
    resolve, _stub, reads = _queue_resolver(monkeypatch, other=world, source="agent")
    assert resolve(["g-300-01"]) == ([], []) and reads == ["world"]


def test_cite_resolver_says_unread_for_a_queue_archive_it_could_not_read(monkeypatch):
    down = groom._rt.RtError("down", status=500)
    for archives in ({"world": down, "agent": down},           # unreachable
                     {"world": "not json", "agent": "[]"},      # does not parse, answers nothing
                     {"world": [], "agent": []}):               # an archive holding no aspirations
        resolve, _stub, _reads = _queue_resolver(monkeypatch, archives=archives)
        unresolved, unread = resolve([_MADE_UP_GOAL])
        assert unresolved == [] and [i for i, _ in unread] == [_MADE_UP_GOAL]


def test_cite_resolver_finds_a_board_post_and_sizes_the_window_from_its_id(monkeypatch):
    stub = RtStub(monkeypatch, channels=_CHANNELS, board=_boards(coordination=_rows(_PARK)))
    assert _REAL_RESOLVER("world", [], now=_NOW)([_PARK]) == ([], [])
    # _PARK is 1 h 3 min before _NOW, so the window reaches 3 h past its hour; the first channel holds it
    assert stub.calls == [("channels",), ("read", "coordination", "5h", "1")]


def test_cite_resolver_names_a_made_up_post_only_after_reading_every_real_channel(monkeypatch):
    other_post = "msg-20261209-131500-agent-b-3"
    stub = RtStub(monkeypatch, channels=_CHANNELS,
                  board=_boards(coordination=_rows(_PARK), findings=_rows(other_post)))
    resolve = _REAL_RESOLVER("world", [], now=_NOW)
    assert resolve([_MADE_UP_MSG]) == ([_MADE_UP_MSG], [])
    # never a -reads or -archive sidecar; the underscore name is asked and its 400 skipped
    assert [c[1] for c in stub.calls if c[0] == "read"] == ["coordination", "findings", "__guardtest__"]
    # the control: a post that is on the board resolves through the same reads
    assert resolve([other_post, _PARK]) == ([], [])


def test_cite_resolver_cannot_call_a_post_unresolved_when_a_channel_failed_or_the_board_is_silent(monkeypatch):
    boom = groom._rt.RtError("down", status=500)
    resolve = _REAL_RESOLVER("world", [], now=_NOW)
    RtStub(monkeypatch, channels=_CHANNELS, board=_boards(coordination=_rows(_PARK), findings=boom))
    assert resolve([_PARK]) == ([], [])                        # found before the failed channel
    unresolved, unread = resolve([_MADE_UP_MSG])
    assert unresolved == [] and [i for i, _ in unread] == [_MADE_UP_MSG]
    # a line that is not a JSON row makes that channel unreadable too
    RtStub(monkeypatch, channels=_CHANNELS, board=_boards(coordination=_rows(_PARK), findings="not json"))
    unresolved, unread = resolve([_MADE_UP_MSG])
    assert unresolved == [] and [i for i, _ in unread] == [_MADE_UP_MSG]
    # a board that answers no rows at all (here the daemon's prose for an empty channel) did not look
    prose = "Channel 'x' is empty or does not exist."
    RtStub(monkeypatch, channels=_CHANNELS, board=_boards(coordination=prose, findings=prose))
    unresolved, unread = resolve([_MADE_UP_MSG])
    assert unresolved == [] and "no rows" in unread[0][1]
    # and so is a channel list that could not be read
    RtStub(monkeypatch, channels=boom)
    unresolved, unread = resolve([_MADE_UP_MSG])
    assert unresolved == [] and "channel list" in unread[0][1]


def test_cite_resolver_cannot_call_a_miss_older_than_the_live_files_unresolved(monkeypatch):
    old, gone = "msg-20261101-120000-agent-a-1", "msg-20261101-120001-agent-a-2"   # 38 days before _NOW
    RtStub(monkeypatch, channels=_CHANNELS, board=_boards(coordination=_rows(old, _PARK)))
    resolve = _REAL_RESOLVER("world", [], now=_NOW)
    assert resolve([old]) == ([], [])                          # a hit is a hit, however old
    unresolved, unread = resolve([gone])
    assert unresolved == [] and [i for i, _ in unread] == [gone]
    # an id that is no date at all names no post
    assert resolve(["msg-20261399-250000-agent-a-1"]) == (["msg-20261399-250000-agent-a-1"], [])


def test_cite_resolver_finds_rb_and_guard_ids_live_then_in_the_archive_shard(monkeypatch):
    nf = groom._rt.RtError("not found", status=404)
    RtStub(monkeypatch, records={("/v1/rb/read", "rb-77"): {"id": "rb-77"},
                                 ("/v1/rb/read", "rb-020"): nf, ("/v1/rb/read", "rb-999"): nf,
                                 ("/v1/guard/read", "guard-12"): {"id": "guard-12"},
                                 ("/v1/guard/read", "guard-002"): nf, ("/v1/guard/read", "guard-999"): nf})
    shards, read = {"reasoning-bank-archive.jsonl": [{"id": "rb-020"}, {"id": "rb-021"}],
                    "guardrails-archive.jsonl": [{"id": "guard-002"}]}, []
    monkeypatch.setattr(groom, "_read_archive_rows", lambda name: (read.append(name), shards[name])[1])
    resolve = _REAL_RESOLVER("world", [], now=_NOW)
    assert resolve(["rb-77", "guard-12"]) == ([], []) and read == []
    assert resolve(["rb-020", "guard-002"]) == ([], []) and sorted(read) == sorted(shards)
    assert resolve(["rb-999", "guard-999", "rb-020"]) == (["rb-999", "guard-999"], [])


def test_cite_resolver_cannot_call_an_rb_unresolved_when_the_store_or_its_archive_did_not_answer(monkeypatch):
    nf = groom._rt.RtError("not found", status=404)
    RtStub(monkeypatch, records={("/v1/rb/read", "rb-1"): groom._rt.RtError("boom", status=500),
                                 ("/v1/rb/read", "rb-2"): nf, ("/v1/rb/read", "rb-3"): "not json",
                                 ("/v1/rb/read", "rb-4"): {"id": "rb-other"}})
    resolve = _REAL_RESOLVER("world", [], now=_NOW)
    monkeypatch.setattr(groom, "_read_archive_rows", lambda name: [])       # the shard loads empty
    unresolved, unread = resolve(["rb-1", "rb-2", "rb-3", "rb-4"])
    assert [i for i, _ in unread] == ["rb-1", "rb-2", "rb-3"] and unresolved == ["rb-4"]

    def unreadable(name):
        raise OSError("unreadable")
    monkeypatch.setattr(groom, "_read_archive_rows", unreadable)
    unresolved, unread = resolve(["rb-2"])
    assert unresolved == [] and [i for i, _ in unread] == ["rb-2"]


def test_the_promote_door_refuses_a_cite_that_names_no_record_and_writes_nothing(daemon, monkeypatch, capsys):
    d = daemon(_five())
    monkeypatch.setattr(groom, "live_cite_resolver", _REAL_RESOLVER)         # the permissive one off
    archived = [{"id": "asp-100", "status": "completed",
                 "goals": [_goal("g-100-03", status="completed")]}]
    RtStub(monkeypatch, archives={"world": archived, "agent": archived})
    assert _raw_promote("g-200-01", "--necessity", "defect", "--cites", _MADE_UP_GOAL) == groom.RC_INVALID
    assert _MADE_UP_GOAL in capsys.readouterr().err
    assert d.calls == [] and d.find("g-200-01")[1]["status"] == "candidate"
    assert groom.read_ledger() == ([], 0)
    # the controls: a goal in the live queue and one in the archive pass through the same door
    assert _raw_promote("g-200-01", "--necessity", "defect", "--cites", "g-200-02") == 0
    assert d.find("g-200-01")[1]["status"] == "pending"
    assert _raw_promote("g-200-02", "--necessity", "defect", "--cites", "g-100-03") == 0
    assert d.find("g-200-02")[1]["status"] == "pending"


def test_the_promote_door_stops_with_an_error_when_a_cite_cannot_be_checked(daemon, monkeypatch):
    d = daemon(_five())
    monkeypatch.setattr(groom, "live_cite_resolver", _REAL_RESOLVER)
    down = groom._rt.RtError("down", status=500)
    RtStub(monkeypatch, archives={"world": down, "agent": down})
    assert _raw_promote("g-200-01", "--necessity", "defect", "--cites", _MADE_UP_GOAL) == groom.RC_ERROR
    assert d.calls == [] and d.find("g-200-01")[1]["status"] == "candidate"
    assert groom.read_ledger() == ([], 0)


def test_the_kit_lints_the_same_necessity_classes_the_engine_accepts():
    kit = importlib.util.spec_from_file_location("groom_kit", Path(groom.__file__).with_name("groom_kit.py"))
    mod = importlib.util.module_from_spec(kit)
    kit.loader.exec_module(mod)
    assert set(mod.NECESSITY) == set(groom.NECESSITY_CLASSES)


# --- (s) shelve and the three tiers (owner 2026-12-09) ------------------------

def test_a_shelve_writes_only_its_ledger_row_and_needs_a_reason(daemon):
    """A shelve moves a candidate to tier 3 by its ledger row alone: the goal stays a candidate and
    gains no field, and a shelve with no reason is refused (owner 2026-12-09, guard-7567)."""
    d = daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01")]}])
    assert verdict("--goal", "g-200-01", "--verdict", "shelve") == groom.RC_INVALID
    assert groom.read_ledger()[0] == []
    assert verdict("--goal", "g-200-01", "--verdict", "shelve", "--evidence",
                   "asks for a dashboard nobody reads yet; back when a reader asks") == 0
    rows, _ = groom.read_ledger()
    assert [(r["goal_id"], r["verdict"]) for r in rows] == [("g-200-01", "shelve")]
    assert rows[0]["evidence"]["groom_touched_at"] == STAMP
    assert rows[0]["evidence"]["note"].startswith("asks for a dashboard")
    goal = d.asps[0]["goals"][0]
    assert goal["status"] == "candidate" and "groom_touched_at" not in goal


def test_a_high_candidate_is_never_shelved(daemon):
    daemon([{"id": "asp-200", "status": "active", "goals": [_goal("g-200-01", priority="HIGH")]}])
    assert verdict("--goal", "g-200-01", "--verdict", "shelve", "--evidence",
                   "an idea with no near-term need; back when someone asks for it") == groom.RC_INVALID
    assert groom.read_ledger()[0] == []


def test_the_bite_offers_a_shelved_candidate_after_every_unread_and_kept_one(daemon, capsys, monkeypatch):
    """Tier 3 is read last (owner 2026-12-09): a candidate whose newest groom row is a shelve comes
    after an unread and a kept candidate, even from the focus lane, and a later keep takes it off
    the shelf."""
    monkeypatch.setattr(groom, "focus_directive", lambda: (["asp-300"], {}))
    daemon([{"id": "asp-200", "status": "active", "goals": [
                _goal("g-200-01", intended_agent=AGENT, created="2026-08-01"),      # unread, no lane
                _goal("g-200-02", intended_agent=AGENT, created="2026-08-03")]},    # kept, no lane
            {"id": "asp-300", "status": "active", "goals": [
                _goal("g-300-01", intended_agent=AGENT, created="2026-08-02")]}])   # shelved, in the lane
    _ledger_rows(("g-200-02", "keep", _stamp_at(26)),
                 ("g-300-01", "keep", _stamp_at(40)),
                 ("g-300-01", "shelve", _stamp_at(30)))
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-200-01", "g-200-02", "g-300-01"]
    assert [r.get("shelved", False) for r in out["bite"]] == [False, False, True]
    # control: a later keep takes  off the shelf, and the focus lane leads again
    _ledger_rows(("g-300-01", "keep", _stamp_at(25)))
    assert groom.main(["bite", "--roster", ROSTER]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["goal_id"] for r in out["bite"]] == ["g-300-01", "g-200-01", "g-200-02"]
    assert not any(r.get("shelved") for r in out["bite"])


def test_the_tier_census_counts_each_tier_by_its_newest_groom_row(daemon, capsys, monkeypatch, tmp_path):
    """Tier 1 is the committed open work (a recurring goal is in no tier), tier 2 a candidate whose
    newest keep, shelve or demote row is a keep (or that carries only the legacy stamp), tier 3 one
    whose newest such row is a shelve, and unread the rest. No age decides a tier."""
    cfg = tmp_path / "tiers-config.yaml"
    cfg.write_text("candidate_tier:\n  tier2_budget: 1\n", encoding="utf-8")
    monkeypatch.setattr(groom, "CONFIG_PATH", str(cfg))
    daemon([{"id": "asp-200", "status": "active", "goals": [
        _goal("g-200-01"),                                                 # unread
        _goal("g-200-02"),                                                 # keep: tier 2
        _goal("g-200-03", groom_touched_at="2026-09-01T00:00:00"),         # legacy stamp: tier 2
        _goal("g-200-04"),                                                 # keep, then shelve: tier 3
        _goal("g-200-05"),                                                 # shelve, then keep: tier 2
        dict(_goal("g-200-06"), status="pending"),                         # tier 1
        dict(_goal("g-200-07"), status="pending", recurring=True),         # recurring: no tier
        dict(_goal("g-200-08"), status="completed")]}])                    # terminal: no tier
    _ledger_rows(("g-200-02", "keep", _stamp_at(30)),
                 ("g-200-04", "keep", _stamp_at(40)), ("g-200-04", "shelve", _stamp_at(30)),
                 ("g-200-05", "shelve", _stamp_at(40)), ("g-200-05", "keep", _stamp_at(30)))
    with open(groom.ledger_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": "2026-10-01T06:00:00", "agent": AGENT, "goal_id": "g-200-09",
                            "verdict": "close-moot", "evidence": {}}) + "\n")
    assert groom.main(["tiers", "--list", "tier3"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["tier1_committed_open"], out["tier2_kept"], out["tier3_shelved"], out["unread"]) == (1, 3, 1, 1)
    assert out["candidates_total"] == 5
    assert out["tier2_budget"] == 1 and out["tier2_over_budget_by"] == 2
    assert [r["goal_id"] for r in out["list"]["rows"]] == ["g-200-04"]
    # the fixture's other rows carry a ts after NOW, so only the 06:00 row is in a window
    assert out["verdicts"] == {"24h": {"close-moot": 1}, "7d": {"close-moot": 1}}


def test_the_tier_census_refuses_an_empty_store_read(daemon):
    daemon([])
    assert groom.main(["tiers"]) == groom.RC_ERROR


# --- the work-stealing tier () ------------------------------------

def _steal_world():
    """agent-a's bite over a pool whose lanes it does not all own. NOW is 2026-10-01T12:00:00 and the
    window is 24 h. g-gone-old (a pin to an agent outside the roster), g-peer-old (another lane's pin)
    and the hash row (a peer's hash slice) are 30 days old and unread: stolen. g-gone-young is 3 h old,
    inside the window; g-gone-kept was kept 30 h ago and returns by its own lane's timer; g-gone-claimed
    is claimed, which the verdict door refuses."""
    roster = ROSTER.split(",")
    hashed = next(f"g-hash-{i}" for i in range(200)
                  if groom.partition_owner(f"g-hash-{i}", roster) != AGENT)
    old = _stamp_at(24 * 30)
    goals = [
        _goal("g-own-new", created=_stamp_at(48), intended_agent=AGENT),
        _goal("g-own-kept", created=old, intended_agent=AGENT),
        _goal("g-gone-old", created=old, intended_agent="agent-z"),
        _goal("g-peer-old", created=old, intended_agent="agent-b"),
        _goal(hashed, created=old),
        _goal("g-gone-young", created=_stamp_at(3), intended_agent="agent-z"),
        _goal("g-gone-kept", created=old, intended_agent="agent-z"),
        _goal("g-gone-claimed", created=old, intended_agent="agent-z",
              claimed_by="agent-z", claimed_by_sid="sid-z")]
    touches = {"g-own-kept": NOW - datetime.timedelta(hours=30),
               "g-gone-kept": NOW - datetime.timedelta(hours=30)}
    return [{"id": "asp-900", "status": "active", "goals": goals}], touches, roster, hashed


def _steal_bite(agent=AGENT, steal_after_hours=24):
    asps, touches, roster, hashed = _steal_world()
    cfg = dict(groom.SPEC_DEFAULTS, groom_bite=20, steal_after_hours=steal_after_hours)
    return groom.build_bite(asps, agent, roster, {}, cfg, NOW, touches=touches), hashed


def _hash_order(agent, ids):
    return sorted(ids, key=lambda g: hashlib.sha1(f"{agent}:{g}".encode("utf-8")).hexdigest())


def test_an_unread_candidate_no_lane_owns_is_stolen_after_the_window():
    out, hashed = _steal_bite()
    rows = {r["goal_id"]: r for r in out["bite"]}
    stolen = [r["goal_id"] for r in out["bite"] if r["tier"] == "steal"]
    assert set(stolen) == {"g-gone-old", "g-peer-old", hashed}
    assert stolen == _hash_order(AGENT, stolen)            # a per-agent order, not the age order
    # after the owned unread row, before the owned kept row
    assert [r["goal_id"] for r in out["bite"]] == ["g-own-new"] + stolen + ["g-own-kept"]
    assert rows["g-own-new"]["tier"] == rows["g-own-kept"]["tier"] == "intended_agent"
    assert out["stealable"] == 3 and out["visible_to_agent"] == 2    # visible counts the owned rows only
    assert out["skipped_in_flight"] == 1                   # g-gone-claimed: the door refuses it
    assert not {"g-gone-young", "g-gone-kept", "g-gone-claimed"} & set(rows)


def test_the_steal_tier_is_off_at_zero_and_in_a_cfg_that_predates_it():
    off, _ = _steal_bite(steal_after_hours=0)
    assert [r["goal_id"] for r in off["bite"]] == ["g-own-new", "g-own-kept"] and off["stealable"] == 0
    asps, touches, roster, _hashed = _steal_world()
    legacy = {k: v for k, v in groom.SPEC_DEFAULTS.items() if k != "steal_after_hours"}
    bite = groom.build_bite(asps, AGENT, roster, {}, legacy, NOW, touches=touches)
    assert [r["goal_id"] for r in bite["bite"]] == ["g-own-new", "g-own-kept"]


def test_peers_that_steal_in_one_window_start_on_different_rows():
    old = _stamp_at(24 * 30)
    asps = [{"id": "asp-900", "status": "active",
             "goals": [_goal(f"g-gone-{i}", created=old, intended_agent="agent-z") for i in range(8)]}]
    cfg = dict(groom.SPEC_DEFAULTS, groom_bite=20, steal_after_hours=24)
    order = {}
    for agent in ("agent-a", "agent-c"):
        out = groom.build_bite(asps, agent, ROSTER.split(","), {}, cfg, NOW)
        order[agent] = [r["goal_id"] for r in out["bite"]]
        assert out["stealable"] == 8 and order[agent] == _hash_order(agent, order[agent])
    assert sorted(order["agent-a"]) == sorted(order["agent-c"])      # the same eight rows...
    assert order["agent-a"] != order["agent-c"]                       # ...in a different order
    assert order["agent-a"][0] != order["agent-c"][0]                 # so the peers start on different rows


def test_the_shipped_config_sets_the_steal_window_at_three_cadences():
    cfg, source = groom.load_config()
    assert source == "core/config/aspirations.yaml"
    assert cfg["steal_after_hours"] == 24      # three 8-hour sweeps; 0 would turn the tier off
