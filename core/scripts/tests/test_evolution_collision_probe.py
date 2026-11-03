"""test_evolution_collision_probe.py -- the clock and the consumer for .

The census (test_evolution_collision_census.py) decides WHAT is a colliding
family. This file proves the other two halves of the outcome: that it runs on a
named cadence, and that a hit reaches a goal an agent's selector can see -- an
event alone reaches only a box-local log nobody reads (g-115-11717).

The harness is a full chain: the REAL census reads real stream files in a tmp
root and feeds the REAL probe; only the process boundary and the goal queue are
faked. guard-1094: nothing here writes production queue or board state, and a
subprocess that is not an add-goal call raises, so a stray call is loud.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import types
from collections import namedtuple
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import evolution_collision_census as ec  # noqa: E402
import pointer_freshness as pf  # noqa: E402
from gates import origin_signal as osig  # noqa: E402


def _load_watchdog():
    # agent-watchdog.py is hyphenated -- load via importlib for its symbols.
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_evolution_collision", CORE_SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WD = _load_watchdog()
KEY = WD.EvolutionCollisionProbe.GOAL_ORIGIN_SIGNAL
_Proc = namedtuple("_Proc", "returncode stdout stderr")


class _Ctx:
    def __init__(self, root: Path) -> None:
        self.agent_name = "testagent"
        self.project_root_path = root
        self.agent_dir = root


def _row(rid, reasoning="r"):
    return {"revision_id": rid, "ts": "2026-08-01T00:00:00", "status": "final",
            "reasoning": reasoning}


def _twin(of, row):
    """The additive rescue's shape: the new id is derived from the CONTENT, so two
    different contents never share a rescue id (a fixed tag made them collide)."""
    t = {k: v for k, v in row.items() if k != "revision_id"}
    tag = hashlib.sha256(json.dumps(t, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    t.update(revision_id="%s-rescue-%s" % (of, tag), _collision_rescue_of=of)
    return t


class _World:
    """The goal queue and the process boundary behind the probe."""

    OPEN = {"pending", "in-progress", "blocked"}

    def __init__(self) -> None:
        self.goals: list = []
        self.calls: list = []
        self.add_rc = 0

    def open_goal_exists(self, origin_signal, world_dir, agent_dir):
        return any(g["origin_signal"] == origin_signal and g["status"] in self.OPEN
                   for g in self.goals)

    def run(self, argv, **kw):
        if "aspirations-add-goal.sh" not in [Path(str(a)).name for a in argv]:
            raise AssertionError("unexpected subprocess in a probe test: %r" % (argv,))
        self.calls.append({"argv": list(argv), "input": kw.get("input"), "cwd": kw.get("cwd")})
        if self.add_rc != 0:
            return _Proc(self.add_rc, "", "Could not acquire lock")
        body = json.loads(kw["input"])
        gid = "g-filed-%03d" % (len(self.goals) + 1)
        self.goals.append({"id": gid, "status": "pending", "origin_signal": body["origin_signal"]})
        return _Proc(0, json.dumps({"id": gid}), "")


class _Chain:
    def __init__(self, monkeypatch, tmp_path):
        self.tmp = tmp_path
        self.root = tmp_path / "world"
        self.root.mkdir()
        self.world = _World()
        monkeypatch.setattr(ec, "default_roots", lambda: [self.root])
        monkeypatch.setattr(pf, "open_goal_exists", self.world.open_goal_exists)
        monkeypatch.setattr(WD, "subprocess", types.SimpleNamespace(run=self.world.run))
        # The chain stubs the boundary itself, so it opts out of the probe's refusal
        # to write under pytest; test_refuses_to_write_under_pytest restores it.
        monkeypatch.setattr(WD.EvolutionCollisionProbe, "REFUSE_WRITES_UNDER_PYTEST", False)
        self.probe = WD.EvolutionCollisionProbe(_Ctx(tmp_path))

    def streams(self, *rows, name="rule-evolution.jsonl"):
        (self.root / name).write_text("\n".join(json.dumps(r) for r in rows) + "\n",
                                      encoding="utf-8")

    def poll(self):
        self.probe.last_polled = None      # the 60-minute pacing is not under test here
        return self.probe.check()

    def body(self, i=0):
        return json.loads(self.world.calls[i]["input"])


# -- OUTCOME: a hit reaches a goal; a clean reading and a rescued family do not --

def test_a_colliding_family_reaches_a_goal(monkeypatch, tmp_path):
    c = _Chain(monkeypatch, tmp_path)
    c.streams(_row("fam", "one"), _row("fam", "two"), _row("other"))
    events = c.poll()

    assert [e.event for e in events] == ["evolution_collision"]
    assert events[0].severity == "critical"
    assert len(c.world.calls) == 1, "exactly one goal for one family"
    argv = c.world.calls[0]["argv"]
    assert argv[1] == "core/scripts/aspirations-add-goal.sh"
    assert argv[2] == WD.ESCALATION_ASP and argv[3:5] == ["--source", WD.ESCALATION_SOURCE]
    assert argv[5] == "--override-duplication" and argv[6].strip()
    assert c.world.calls[0]["cwd"] == str(c.tmp)

    body = c.body()
    assert body["origin_signal"] == KEY and body["priority"] == "HIGH"
    assert body["participants"] == ["agent"] and body["category"] == "framework-infrastructure"
    assert "intended_agent" not in body, "the remedy is fleet-wide, any Body may take it"
    assert body["title"].startswith("Investigate: 1 evolution-stream revision_id family")
    assert "rule-evolution.jsonl::fam" in body["title"] and "because" not in body["title"].lower()
    desc = body["description"]
    assert "rule-evolution.jsonl :: fam (2 rows, 2 distinct contents, 2 with no rescue twin" in desc
    assert "differs in reasoning" in desc
    assert "py -3 core/scripts/evolution_collision_census.py" in desc and "SNAPSHOT" in desc
    assert "inferred, not verified" in desc          # the cause is labelled, not asserted
    gid = c.world.goals[0]["id"]
    assert events[0].payload["goal"] == {"filed": True, "goal_id": gid, "error": None}
    assert events[0].payload["unrescued_contents"] == 2


def test_a_clean_reading_files_nothing(monkeypatch, tmp_path):
    c = _Chain(monkeypatch, tmp_path)
    c.streams(_row("a"), _row("b"))
    assert c.poll() == [] and c.world.calls == []


def test_a_rescued_family_files_nothing(monkeypatch, tmp_path):
    c = _Chain(monkeypatch, tmp_path)
    a, b = _row("fam", "one"), _row("fam", "two")
    c.streams(a, b, _twin("fam", a), _twin("fam", b))
    assert c.poll() == [] and c.world.calls == []


def test_a_half_rescued_family_files(monkeypatch, tmp_path):
    c = _Chain(monkeypatch, tmp_path)
    a, b = _row("fam", "one"), _row("fam", "two")
    c.streams(a, b, _twin("fam", a))
    assert [e.event for e in c.poll()] == ["evolution_collision"]
    assert "1 with no rescue twin" in c.body()["description"]


# -- the episode: an open goal is the dedup, a failure is the retry ------------

def test_a_standing_family_files_once_while_its_goal_is_open(monkeypatch, tmp_path):
    c = _Chain(monkeypatch, tmp_path)
    c.streams(_row("fam", "one"), _row("fam", "two"))
    assert len(c.poll()) == 1
    for _ in range(3):
        assert c.poll() == [], "an open goal covers the episode: no event, no second goal"
    assert len(c.world.calls) == 1


def test_a_family_that_outlives_its_closed_goal_files_again(monkeypatch, tmp_path):
    """Level-triggered: nothing about the probe remembers an episode."""
    c = _Chain(monkeypatch, tmp_path)
    c.streams(_row("fam", "one"), _row("fam", "two"))
    c.poll()
    c.world.goals[0]["status"] = "completed"
    assert [e.event for e in c.poll()] == ["evolution_collision"]
    assert len(c.world.calls) == 2


def test_a_failed_filing_is_reported_and_retried(monkeypatch, tmp_path):
    c = _Chain(monkeypatch, tmp_path)
    c.streams(_row("fam", "one"), _row("fam", "two"))
    c.world.add_rc = 1
    (event,) = c.poll()
    assert event.payload["goal"]["filed"] is False
    assert "Could not acquire lock" in event.payload["goal"]["error"]
    assert "NOT filed" in event.summary and "retrying next poll" in event.summary
    c.world.add_rc = 0
    (event,) = c.poll()
    assert event.payload["goal"]["filed"] is True and len(c.world.goals) == 1


def test_refuses_to_write_under_pytest(monkeypatch, tmp_path):
    """guard-1094: a test that ticks every probe against the real tree must not
    file a real goal. The default is the refusal."""
    c = _Chain(monkeypatch, tmp_path)
    monkeypatch.setattr(WD.EvolutionCollisionProbe, "REFUSE_WRITES_UNDER_PYTEST", True)
    c.streams(_row("fam", "one"), _row("fam", "two"))
    (event,) = c.poll()
    assert c.world.calls == []
    assert "refused: running under pytest" in event.payload["goal"]["error"]


# -- the cadence ---------------------------------------------------------------

def test_the_census_runs_at_most_once_per_interval(monkeypatch, tmp_path):
    c = _Chain(monkeypatch, tmp_path)
    reads = []
    real = ec.census
    monkeypatch.setattr(ec, "census", lambda *a, **k: reads.append(1) or real(*a, **k))
    c.streams(_row("a"))
    c.probe.check()
    c.probe.check()
    assert len(reads) == 1, "the second tick inside the interval must not re-read the streams"
    assert WD.EvolutionCollisionProbe.INTERVAL_MIN == 60
    c.probe.last_polled -= WD.EvolutionCollisionProbe.INTERVAL_MIN * 60 + 1
    c.probe.check()
    assert len(reads) == 2
    c.probe.last_polled += 10 ** 6       # the clock moved backwards: re-poll, do not trust it
    c.probe.check()
    assert len(reads) == 3


# -- a reading that read nothing is not a clean one ----------------------------

def test_a_blind_census_files_nothing_and_says_so(monkeypatch, tmp_path, capsys):
    c = _Chain(monkeypatch, tmp_path)         # an empty root: nothing enumerated
    assert c.poll() == [] and c.world.calls == []
    assert "BLIND" in capsys.readouterr().err


def test_a_failing_census_never_escapes_the_tick(monkeypatch, tmp_path, capsys):
    c = _Chain(monkeypatch, tmp_path)
    monkeypatch.setattr(ec, "census", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert c.poll() == []
    assert "census failed: boom" in capsys.readouterr().err


# -- the key, the body, the emitter, the routing -------------------------------

def test_the_key_is_sanctioned_and_fleet_scoped():
    assert osig.is_valid(KEY), "gates/origin_signal.py rewrites a non-sanctioned prefix"
    assert "testagent" not in KEY and WD._box_id() not in KEY      # guard-2107


def test_the_filed_body_passes_the_real_goal_validator(monkeypatch, tmp_path):
    import aspirations
    c = _Chain(monkeypatch, tmp_path)
    c.streams(_row("fam", "one"), _row("fam", "two"))
    c.poll()
    aspirations.validate_goal(dict(c.body(), id="g-999-99", status="pending"))
    assert c.world.calls[0]["input"].isascii()


def test_the_filed_goal_is_routed_to_pending_not_parked_as_a_candidate(monkeypatch, tmp_path):
    from gates import intake_route
    cfg = intake_route.load_config(CORE_SCRIPTS.parent.parent)
    if not cfg["enabled"]:
        pytest.skip("the candidate tier is off in this tree: nothing to route around")
    c = _Chain(monkeypatch, tmp_path)
    c.streams(_row("fam", "one"), _row("fam", "two"))
    c.poll()
    assert intake_route.route_intake(c.body(), config=cfg, user_context=False) == "pending"


def test_many_families_are_elided_in_the_title_and_capped_in_the_description(monkeypatch, tmp_path):
    c = _Chain(monkeypatch, tmp_path)
    rows = []
    for i in range(14):
        rows += [_row("fam%02d" % i, "x"), _row("fam%02d" % i, "y")]
    c.streams(*rows)
    c.poll()
    body = c.body()
    assert "(+12 more)" in body["title"] and body["title"].count("rule-evolution.jsonl::fam") == 2
    assert "(+2 more not listed; the census names them all)" in body["description"]
    assert "fam11 (" in body["description"] and "fam12 (" not in body["description"]


def test_the_event_serialises_through_the_real_emitter(monkeypatch, tmp_path):
    c = _Chain(monkeypatch, tmp_path)
    c.streams(_row("fam", "one"), _row("fam", "two"))
    ctx = WD.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    log = tmp_path / "watchdog-testagent.jsonl"
    for e in c.poll():
        WD.emit_event(ctx, log, e)
    (row,) = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()]
    assert row["probe"] == "evolution-collision" and row["payload"]["goal"]["filed"] is True


def test_state_round_trips_and_tolerates_garbage(tmp_path):
    p = WD.EvolutionCollisionProbe(_Ctx(tmp_path))
    p.last_polled = 123.0
    q = WD.EvolutionCollisionProbe(_Ctx(tmp_path))
    q.from_dict(json.loads(json.dumps(p.to_dict())))
    assert q.last_polled == 123.0
    for bad in ({}, {"last_polled": None}, {"last_polled": "x"}, {"last_polled": [1]}):
        r = WD.EvolutionCollisionProbe(_Ctx(tmp_path))
        r.from_dict(bad)
        assert r.last_polled is None
