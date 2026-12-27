"""hypothesis-form.py: one call forms a hypothesis (LLM-reduction item 320).

The sq-009 handler and decompose's companion hypothesis built the pipeline record and the goal
by hand, read the goal's windows from a YAML comment and made up to six writes in order. These
tests pin the script that replaces that: every gap named before any write, the windows from
their config, the writes in order through the wrappers, the worker Body's hand-off, and a re-run
that skips what landed. The wrappers are an injected fake that keeps its own little stores, so
nothing here reaches a daemon or a governed store.
"""
from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("hypothesis_form", CORE_SCRIPTS / "hypothesis-form.py")
hf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hf)

TODAY = date(2026, 12, 20)
HID = "2026-12-20_cache-refactor-needs-health-interval"
WINDOWS = {"session": (None, "session_end"), "short": (12, 7), "long": (24, 90)}
BASE = ["--asp", "asp-042", "--source", "world", "--from-goal", "g-042-07",
        "--origin", "idea:sq-009-cache-refactor-needs-health-interval"]


def formation(**over):
    f = {
        "slug": "cache-refactor-needs-health-interval",
        "title": "Cache refactor needs a health-check interval change",
        "claim": "Refactoring the auth cache will require changing the health-check interval",
        "position": "YES - the interval change will be needed",
        "confidence": 0.6, "horizon": "short", "type": "calibration", "category": "infrastructure",
        "resolution_criteria": "Read the next deploy diff for an interval change",
        "measurement_channel": "deploy diff of the auth service",
        "experience": {"tree_nodes_related": ["auth-cache"],
                       "verbatim_anchors": [{"key": "interval-note", "content": "interval is 30s"}]},
    }
    f.update(over)
    return {k: v for k, v in f.items() if v is not None}


class Fake:
    """The wrappers, with just enough store behaviour to read back what they were sent."""

    def __init__(self, fail=None, worker=False):
        self.calls, self.fail, self.worker = [], dict(fail or {}), worker
        self.pipeline, self.goals, self.exps, self.notes, self.log = {}, [], {}, {}, []

    def names(self):
        return [c[0] for c in self.calls]

    def writes(self):
        return [n for n in self.names() if not n.endswith("-read.sh")]

    def __call__(self, script, args, stdin):
        self.calls.append((script, list(args), stdin))
        if script in self.fail:
            return self.fail.pop(script), "", "refused by the fake"
        return self.handle(script, args, stdin)

    def handle(self, script, args, stdin):
        missing = (1, "", '{"error": "not_found", "detail": "Record x not found"}')
        if script == "pipeline-read.sh":
            rec = self.pipeline.get(args[1])
            return (0, json.dumps(rec), "") if rec else missing
        if script == "experience-read.sh":
            rec = self.exps.get(args[1])
            return (0, json.dumps(rec), "") if rec else missing
        if script == "aspirations-read.sh":
            return 0, json.dumps({"id": "asp-042", "goals": self.goals}), ""
        if script == "pipeline-add.sh":
            rec = json.loads(stdin)
            self.pipeline[rec["id"]] = rec
            return 0, stdin, ""
        if script == "aspirations-add-goal.sh":
            goal = dict(json.loads(stdin), id=f"g-042-{len(self.goals) + 10}")
            self.goals.append(goal)
            return 0, json.dumps(goal), ""
        if script == "pipeline-move.sh":
            self.pipeline[args[0]]["stage"] = args[1]
            return 0, "{}", ""
        if script == "experience-add.sh":
            if self.worker:
                return 3, "", "[experience-add] REFUSED rc=3 — BODY=worker"
            rec = json.loads(stdin)
            self.exps[rec["id"]] = rec
            return 0, stdin, ""
        if script == "pipeline-update-field.sh":
            self.pipeline[args[0]][args[1]] = args[2]
            return 0, "{}", ""
        if script == "goal-field-append.sh":
            self.notes.setdefault(args[2], {})[args[4]] = stdin
            return 0, "{}", ""
        if script == "evolution-log-append.sh":
            self.log.append(json.loads(stdin))
            return 0, stdin, ""
        raise AssertionError(f"unexpected wrapper {script}")


class RoutingFake(Fake):
    """The wrappers with the agent-queue routing refusal modelled on the add.

    `source` is the filing source hypothesis-form was run with. When an
    `--source agent` filing carries an `intended_agent` that routes AWAY from the
    queue owner, the daemon's Phase D.6 blocker refuses the row exactly as
    mind_api's `_agent_queue_routing_violation` does: 400,
    `agent_queue_routing_blocked`, named remedy `--source world`. Without the
    fake the test cannot tell "the filer names its executor" from "the filer does
    not and the goal silently lands nowhere" — a control that is refused without
    the default is the other half of outcome 2 (g-306-815).
    """

    def __init__(self, source, owner="alpha", router_picks=None, **kw):
        super().__init__(**kw)
        self.source, self.owner, self.router_picks = source, owner, dict(router_picks or {})
        self.refused = []

    def handle(self, script, args, stdin):
        if script == "aspirations-add-goal.sh" and self.source == "agent":
            goal = json.loads(stdin)
            # The daemon's Phase D mutator: an unset intended_agent on an
            # agent-queue filing can be stamped by the capability router — for a
            # cross-routing category that stamp names ANOTHER agent, and the
            # Phase D.6 blocker then refuses the row ().
            intended = goal.get("intended_agent")
            if intended is None and goal.get("category") in self.router_picks:
                intended = self.router_picks[goal["category"]]
            if intended not in (None, "either", self.owner) and _routes_away(intended, self.owner):
                self.refused.append(goal)
                return 1, "", json.dumps({
                    "error": "agent_queue_routing_blocked",
                    "gate": "agent-queue-routing-gate",
                    "gate_output": {"would_block": True, "source": "agent",
                                    "queue_owner": self.owner, "intended_agent": intended,
                                    "message": f"REMEDY: file with --source world instead."},
                })
        return super().handle(script, args, stdin)


def _routes_away(intended, owner):
    """The Phase D.6 predicate's shape: a valid foreign agent routes away."""
    return intended is not None and intended != owner and intended != "either"


@pytest.fixture
def env(tmp_path):
    agent = tmp_path / "agents" / "alpha"
    (agent / "experience").mkdir(parents=True)
    (agent / "experience" / f"exp-{HID}.md").write_text("formation context\n", encoding="utf-8")
    meta = tmp_path / "meta"
    meta.mkdir()
    return {"agent_dir": agent, "meta_dir": meta}


def run(env, fake, form, extra=(), capsys=None):
    rc = hf.main(BASE + list(extra), stdin=json.dumps(form), runner=fake, today=TODAY,
                 windows=WINDOWS, agent_dir=env["agent_dir"], meta_dir=env["meta_dir"])
    out = json.loads(capsys.readouterr().out) if capsys else None
    return rc, out


def test_a_formation_missing_two_fields_is_refused_naming_both_with_no_call(env, capsys):
    fake = Fake()
    rc, out = run(env, fake, formation(position=None, claim=None), capsys=capsys)
    assert rc == 2 and fake.calls == []
    joined = "\n".join(out["errors"])
    assert "position: required by pipeline-add" in joined
    assert "claim: required at stage active" in joined


def test_script_owned_fields_and_a_missing_resolution_are_named_together(env, capsys):
    fake = Fake()
    rc, out = run(env, fake, formation(stage="active", formed_date="2026-12-01",
                                       resolution_criteria=None, measurement_channel=None),
                  capsys=capsys)
    joined = "\n".join(out["errors"])
    assert rc == 2 and fake.calls == []
    for name in ("stage: script-owned", "formed_date: script-owned",
                 "resolution_criteria|resolution_method|rationale", "measurement_channel:"):
        assert name in joined


def test_bare_string_anchors_are_refused_before_any_call(env, capsys):
    fake = Fake()
    form = formation(experience={"tree_nodes_related": [], "verbatim_anchors": ["interval is 30s"]})
    rc, out = run(env, fake, form, capsys=capsys)
    assert rc == 2 and fake.calls == []
    assert any("verbatim_anchors" in e for e in out["errors"])


def test_a_missing_experience_md_is_named_with_its_path(env, capsys):
    (env["agent_dir"] / "experience" / f"exp-{HID}.md").unlink()
    fake = Fake()
    rc, out = run(env, fake, formation(), capsys=capsys)
    assert rc == 2 and fake.calls == []
    assert any(f"exp-{HID}.md" in e for e in out["errors"])


@pytest.mark.parametrize("horizon,rne,rby", [
    ("short", "2026-12-20T12:00:00", "2026-12-27T00:00:00"),
    ("long", "2026-12-21T00:00:00", "2027-03-20T00:00:00"),
    ("session", None, "session_end"),
])
def test_default_windows_come_from_formed_date(horizon, rne, rby):
    assert hf.default_windows(TODAY, horizon, WINDOWS) == (rne, rby)


def test_the_full_run_lands_every_write_in_order(env, capsys):
    fake = Fake()
    rc, out = run(env, fake, formation(), capsys=capsys)
    assert rc == 0 and out["result"] == "ok" and out["id"] == HID
    assert fake.names() == ["pipeline-read.sh", "pipeline-add.sh", "aspirations-add-goal.sh",
                            "pipeline-move.sh", "experience-add.sh", "pipeline-update-field.sh",
                            "evolution-log-append.sh"]
    rec = fake.pipeline[HID]
    assert rec["stage"] == "active" and rec["formed_date"] == "2026-12-20"
    assert rec["experience_ref"] == f"exp-{HID}"
    assert "resolves_by" not in json.loads(fake.calls[1][2])  # pipeline-add defaults its own
    goal = fake.goals[0]
    assert goal["resolves_no_earlier_than"] == "2026-12-20T12:00:00"
    assert goal["resolves_by"] == "2026-12-27T00:00:00"
    assert goal["skill"] == f"/review-hypotheses --hypothesis {HID}"
    assert goal["participants"] == ["agent"] and goal["hypothesis_id"] == HID
    assert goal["origin_signal"] == "idea:sq-009-cache-refactor-needs-health-interval"
    assert fake.calls[2][1] == ["--source", "world", "asp-042"]
    exp = fake.exps[f"exp-{HID}"]
    assert exp["goal_id"] == "g-042-07" and exp["type"] == "hypothesis_formation"
    assert exp["content_path"].endswith(f"experience/exp-{HID}.md")
    assert fake.log[0]["event"] == "spark" and f"formed {HID} from g-042-07" in fake.log[0]["details"]


def test_goal_fields_and_windows_from_the_formation_win(env, capsys):
    fake = Fake()
    form = formation(goal={"title": "Resolve the cache prediction", "priority": "HIGH",
                           "resolves_no_earlier_than": "2027-01-10", "resolves_by": "2027-02-14"})
    rc, _ = run(env, fake, form, capsys=capsys)
    goal = fake.goals[0]
    assert rc == 0 and goal["title"] == "Resolve the cache prediction" and goal["priority"] == "HIGH"
    assert (goal["resolves_no_earlier_than"], goal["resolves_by"]) == ("2027-01-10", "2027-02-14")


def test_a_worker_body_hands_the_experience_to_the_reducer(env, capsys):
    fake = Fake(worker=True)
    rc, out = run(env, fake, formation(), capsys=capsys)
    assert rc == 0
    appends = [c for c in fake.calls if c[0] == "goal-field-append.sh"]
    assert len(appends) == 1
    args, note = appends[0][1], appends[0][2]
    assert args[:5] == ["--source", "world", "g-042-07", "outcome_note", f"reducer-deferred-{HID}"]
    assert note.startswith(hf.DEFERRED_HEADING)
    assert json.loads(note.splitlines()[3])["id"] == f"exp-{HID}"
    assert note.splitlines()[-1] == (
        f'bash core/scripts/pipeline-update-field.sh {HID} experience_ref "exp-{HID}"')
    assert "pipeline-update-field.sh" not in fake.names()
    assert {"step": "experience", "status": "deferred-to-reducer"}.items() <= out["steps"][3].items()


def test_a_rerun_after_a_failed_move_skips_what_landed(env, capsys):
    fake = Fake(fail={"pipeline-move.sh": 1})
    rc, out = run(env, fake, formation(), capsys=capsys)
    assert rc == 3 and out["result"] == "partial"
    assert [s["status"] for s in out["steps"]] == ["landed", "landed", "failed"]
    assert out["steps"][2]["step"] == "move-active"
    fake.calls.clear()
    rc, out = run(env, fake, formation(slug=None, id=HID), capsys=capsys)
    assert rc == 0
    assert "pipeline-add.sh" not in fake.names() and "aspirations-add-goal.sh" not in fake.names()
    assert fake.writes() == ["pipeline-move.sh", "experience-add.sh", "pipeline-update-field.sh",
                             "evolution-log-append.sh"]
    assert len(fake.goals) == 1


def test_a_rerun_after_everything_landed_writes_nothing(env, capsys):
    fake = Fake()
    run(env, fake, formation(), capsys=capsys)
    (env["meta_dir"] / "evolution-log.jsonl").write_text(json.dumps(fake.log[0]) + "\n",
                                                         encoding="utf-8")
    fake.calls.clear()
    rc, out = run(env, fake, formation(slug=None, id=HID), capsys=capsys)
    assert rc == 0 and fake.writes() == []
    assert {s["status"] for s in out["steps"]} == {"already"}


def test_an_id_holding_another_hypothesis_is_refused(env, capsys):
    fake = Fake()
    fake.pipeline[HID] = {"id": HID, "title": "something else", "claim": "a different claim"}
    rc, out = run(env, fake, formation(), capsys=capsys)
    assert rc == 2 and fake.writes() == []
    assert "already holds a different hypothesis" in out["errors"][0]


def test_an_unreadable_read_back_writes_nothing(env, capsys):
    fake = Fake(fail={"pipeline-read.sh": 1})
    rc, out = run(env, fake, formation(), capsys=capsys)
    assert rc == 4 and out["result"] == "unreadable" and fake.writes() == []


def test_dry_run_makes_no_call(env, capsys):
    fake = Fake()
    rc, out = run(env, fake, formation(), extra=["--dry-run"], capsys=capsys)
    assert rc == 0 and fake.calls == []
    assert out["id"] == HID and out["goal"]["resolves_by"] == "2026-12-27T00:00:00"
    assert "write_first" not in out


def test_dry_run_names_the_note_that_is_still_to_write(env, capsys):
    """sq-009: `--dry-run` prints the id and the path, so it runs before the note exists."""
    note = env["agent_dir"] / "experience" / f"exp-{HID}.md"
    note.unlink()
    fake = Fake()
    rc, out = run(env, fake, formation(), extra=["--dry-run"], capsys=capsys)
    assert rc == 0 and out["id"] == HID and out["write_first"] == str(note) and fake.calls == []
    # the run that writes still refuses without it, and so does a dry run with another gap
    rc, out = run(env, fake, formation(), capsys=capsys)
    assert rc == 2 and str(note) in out["errors"][0] and fake.calls == []
    rc, out = run(env, fake, formation(claim=None), extra=["--dry-run"], capsys=capsys)
    assert rc == 2 and "claim" in out["errors"][0]


def test_decompose_shape_blocks_on_its_sub_goals_with_no_experience_or_log(env, capsys):
    fake = Fake()
    extra = ["--blocked-by", "g-042-07-a, g-042-07-b", "--no-spark-log"]
    rc, out = run(env, fake, formation(experience=None), extra=extra, capsys=capsys)
    assert rc == 0
    assert fake.goals[0]["blocked_by"] == ["g-042-07-a", "g-042-07-b"]
    assert fake.writes() == ["pipeline-add.sh", "aspirations-add-goal.sh", "pipeline-move.sh"]


@pytest.mark.parametrize("over,passes", [
    ({"claim": "x" * 20}, True), ({"claim": "x" * 19}, False),
    ({"resolution_criteria": "y" * 10}, True), ({"resolution_criteria": "y" * 9}, False),
    ({"measurement_channel": "z" * 5}, True), ({"measurement_channel": "z" * 4}, False),
])
def test_the_contract_copy_agrees_with_the_pipeline_validator(env, over, passes):
    """The script's own active-contract checks name every gap at once; pipeline.py's
    validate_formation_quality is the final word. At each threshold both must agree."""
    import pipeline
    args = hf.parse_args(BASE)
    plan, errors = hf.build(formation(experience=None, **over), args, TODAY, WINDOWS,
                            env["agent_dir"], pipeline)
    rec = pipeline.normalize_record(dict(formation(experience=None, slug=None, **over), id=HID,
                                         stage="discovered", formed_date="2026-12-20"))
    rec["stage"] = "active"  # added discovered (pipeline-add defaults resolves_by), then moved
    try:
        pipeline.validate_formation_quality(rec)
        validator_passes = True
    except ValueError:
        validator_passes = False
    assert (errors == []) is passes and validator_passes is passes


def test_windows_read_the_horizon_file_and_the_aspirations_key(tmp_path):
    (tmp_path / "cognitive-horizons.yaml").write_text(
        "horizons:\n  session: {re_probe_window_hours: 0}\n  short: {re_probe_window_hours: 6}\n"
        "  long: {re_probe_window_hours: 48}\n", encoding="utf-8")

    def config_get(name, keys):
        assert name == "aspirations.yaml"
        return {"values": {"hypothesis_resolves_by_days.short": 3,
                           "hypothesis_resolves_by_days.long": 30}}

    assert hf.load_windows(tmp_path, config_get) == {
        "session": (None, "session_end"), "short": (6, 3), "long": (48, 30)}
    with pytest.raises(ValueError, match="hypothesis_resolves_by_days.long"):
        hf.load_windows(tmp_path, lambda n, k: {"values": {"hypothesis_resolves_by_days.short": 3}})
    with pytest.raises(ValueError, match="not found"):
        hf.load_windows(tmp_path / "absent", config_get)


def test_the_shipped_config_holds_the_windows_the_old_comment_named():
    """The seed cognitive-horizons.yaml and aspirations.yaml give 12h/7d and 24h/90d."""
    from _yaml_load import safe_load
    config = PROJECT_ROOT / "core" / "config"
    spec = importlib.util.spec_from_file_location("config_get", CORE_SCRIPTS / "config-get.py")
    cg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cg)

    def base_only(name, keys):
        with open(config / name, encoding="utf-8") as f:
            return cg.get(name, keys, load=lambda _: (safe_load(f), False))

    assert hf.load_windows(config, base_only) == {
        "session": (None, "session_end"), "short": (12, 7), "long": (24, 90)}


def test_the_handler_and_decompose_call_the_script():
    sq009 = (PROJECT_ROOT / "core" / "config" / "spark-handlers" / "sq-009.md").read_text(encoding="utf-8")
    decompose = (PROJECT_ROOT / ".claude" / "skills" / "decompose" / "SKILL.md").read_text(encoding="utf-8")
    assert "bash core/scripts/hypothesis-form.sh" in sq009
    assert "pipeline-move.sh" not in sq009 and "echo '<experience-json>'" not in sq009
    assert "hypothesis-form.sh" in decompose and "--blocked-by" in decompose


# The claim-shape lane (): advice for an unchecked intervention claim above 0.5,
# and never a refusal.
INTERVENTION = {
    "title": "Gateway cache leaves dashboard first byte above 500 ms",
    "claim": ("After service PR 1409 (60 s cache of the list reply) is merged and deployed, "
              "dashboard first-byte p50 is at least 500 ms and under 2000 ms"),
}


def test_an_intervention_claim_above_the_shape_cap_is_advised_not_refused(env, capsys):
    fake = Fake()
    rc, out = run(env, fake, formation(confidence=0.65, **INTERVENTION), capsys=capsys)
    assert rc == 0 and out["result"] == "ok"
    assert any("confidence 0.65" in a and "guard-900" in a for a in out["advice"])
    assert fake.pipeline[HID]["confidence"] == 0.65  # the number stays the filer's


@pytest.mark.parametrize("over", [
    {"confidence": 0.5},
    {"confidence": 0.65, "decisive_check": "count reads served by one cache instance first"},
])
def test_no_advice_at_the_shape_cap_or_with_a_named_check(env, capsys, over):
    fake = Fake()
    rc, out = run(env, fake, formation(**INTERVENTION, **over), capsys=capsys)
    assert rc == 0 and "advice" not in out
    if "decisive_check" in over:  # the check rides on the pipeline record
        assert fake.pipeline[HID]["decisive_check"] == over["decisive_check"]


# The cross-routing filing lane (): an agent-queue filing must name its
# executor, or the daemon's capability router can stamp a foreign agent and the
# agent-queue routing blocker refuses the row — the pipeline record lands and the
# resolve goal does not (exit 3 partial). The default is the filer's own name.
AGENT_BASE = ["--asp", "asp-042", "--source", "agent", "--from-goal", "g-042-07",
              "--origin", "idea:sq-009-cache-refactor-needs-health-interval"]


def run_agent(env, fake, form, extra=(), capsys=None):
    rc = hf.main(AGENT_BASE + list(extra), stdin=json.dumps(form), runner=fake, today=TODAY,
                 windows=WINDOWS, agent_dir=env["agent_dir"], meta_dir=env["meta_dir"])
    out = json.loads(capsys.readouterr().out) if capsys else None
    return rc, out


def test_agent_source_filing_names_the_filer_as_intended_agent(env, capsys, monkeypatch):
    """An agent-queue filing sets intended_agent to the filer's own MIND_AGENT."""
    monkeypatch.setenv("MIND_AGENT", "bravo")
    fake = RoutingFake(source="agent", owner="bravo")
    rc, out = run_agent(env, fake, formation(), capsys=capsys)
    assert rc == 0 and out["result"] == "ok"
    goal = fake.goals[0]
    assert goal["intended_agent"] == "bravo", goal.get("intended_agent")


def test_agent_source_without_agent_env_falls_back_to_either(env, capsys, monkeypatch):
    """With no MIND_AGENT the default is 'either', which routes away from nobody."""
    monkeypatch.delenv("MIND_AGENT", raising=False)
    fake = RoutingFake(source="agent", owner="alpha")
    rc, out = run_agent(env, fake, formation(), capsys=capsys)
    assert rc == 0 and out["result"] == "ok"
    assert fake.goals[0]["intended_agent"] == "either"


def test_world_source_filing_leaves_intended_agent_unset(env, capsys, monkeypatch):
    """The world queue is writable from every box; the filer must not pin a router there."""
    monkeypatch.setenv("MIND_AGENT", "bravo")
    fake = Fake()
    rc, out = run(env, fake, formation(), capsys=capsys)
    assert rc == 0 and out["result"] == "ok"
    assert "intended_agent" not in fake.goals[0]


def test_agent_filing_lands_despite_a_foreign_router_pick(env, capsys, monkeypatch):
    """The control: without the default the router's foreign stamp is refused; with it,
    the filing names the filer and the goal lands (outcome 2 of g-306-815)."""
    monkeypatch.setenv("MIND_AGENT", "bravo")
    picks = {"infrastructure": "alpha"}  # the router would route this category away
    fake = RoutingFake(source="agent", owner="bravo", router_picks=picks)
    rc, out = run_agent(env, fake, formation(), capsys=capsys)
    assert rc == 0 and out["result"] == "ok"
    assert fake.refused == [] and fake.goals[0]["intended_agent"] == "bravo"


def test_agent_filing_without_the_default_is_refused_by_the_routing_gate(env, capsys,
                                                                        monkeypatch):
    """Control half: strip the default from the built goal and the same filing is
    refused agent_queue_routing_blocked — the row the defect left stranded."""
    monkeypatch.setenv("MIND_AGENT", "bravo")
    picks = {"infrastructure": "alpha"}
    fake = RoutingFake(source="agent", owner="bravo", router_picks=picks)
    orig_build = hf.build

    def stripped(formation, args, today, windows, agent_dir, pipeline):
        plan, errors = orig_build(formation, args, today, windows, agent_dir, pipeline)
        if plan:
            plan["goal"].pop("intended_agent", None)
        return plan, errors

    monkeypatch.setattr(hf, "build", stripped)
    rc, out = run_agent(env, fake, formation(), capsys=capsys)
    assert rc == 3 and out["result"] == "partial"
    # The routing gate refused the row the defect left stranded, and the run
    # reports the goal-add as the failed step (the pipeline record still landed).
    assert len(fake.refused) == 1
    assert "intended_agent" not in fake.refused[0]
    assert any(s["step"] == "goal-add" and s["status"] == "failed" for s in out["steps"])
