"""Tests for _competence.py — the competence-assessment SSOT ().

Covers the assess() formula, the refresh-before-evaluate glue
(refresh_competence_for_gates), write-side field preservation, and the
CLI/daemon wiring parity (sibling to test_curriculum.py's
test_cli_daemon_cross_queue_parity — guard-742 half-fix class).
"""
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _competence  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CLI_FILE = PROJECT_ROOT / "core" / "scripts" / "curriculum.py"
DAEMON_FILE = PROJECT_ROOT / "mind_api" / "src" / "endpoints" / "curriculum.py"
WRAPPER_FILE = PROJECT_ROOT / "core" / "scripts" / "competence-assess.py"

METRIC_GATE = {
    "type": "metric_threshold",
    "metric": _competence.COMPETENCE_METRIC,
    "operator": ">=",
    "threshold": 0.25,
}


def _write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def _seed_world(world: Path, tree_nodes=2, resolved=1, active=2, rb=4, guards=2, completed=3,
                completed_by=None, archived=0, archived_by=None):
    tree = {"nodes": {f"n{i}": {"file": f"n{i}.md"} for i in range(tree_nodes)}}
    tree_path = world / "knowledge" / "tree" / "_tree.yaml"
    tree_path.parent.mkdir(parents=True, exist_ok=True)
    tree_path.write_text(yaml.safe_dump(tree), encoding="utf-8")
    _write_jsonl(world / "pipeline.jsonl",
                 [{"stage": "resolved"}] * resolved + [{"stage": "active"}] * active)
    _write_jsonl(world / "reasoning-bank.jsonl", [{"status": "active"}] * rb)
    _write_jsonl(world / "guardrails.jsonl", [{"status": "active"}] * guards)
    def _goal(by):
        g = {"status": "completed"}
        if by is not None:
            g["completed_by"] = by
        return g
    _write_jsonl(world / "aspirations.jsonl",
                 [{"goals": [_goal(completed_by) for _ in range(completed)]}])
    if archived:
        _write_jsonl(world / "aspirations-archive.jsonl",
                     [{"goals": [_goal(archived_by) for _ in range(archived)]}])


# --- assess() formula -------------------------------------------------------

def test_assess_identity_is_the_caller_s_name_not_the_dir_basename(tmp_path):
    """assess() must key completed_by on the agent name the CALLER resolved.

    Both production callers hold an authoritative identity (AGENT_NAME from
    MIND_AGENT on the CLI; ctx.paths.agent_name on the daemon) and pass it
    explicitly. Deriving it from agent_dir.name instead is a silent-zero bug:
    a caller whose agent_dir basename is not the agent name scores 0 attributed
    completions, which is indistinguishable from an agent that has completed
    nothing. Caught live by mind_api's byte-compat harness, whose two agent dirs
    are named cli-agent/dae-agent while both sides resolve "alpha".

    Both legs are asserted deliberately (guard-1220 two-way proof): the
    explicit-name leg alone would stay green against a function that ignored the
    parameter entirely, so the basename-fallback leg is what gives this test its
    discriminating power.
    """
    world = tmp_path / "world"
    agent = tmp_path / "not-the-agent-name"   # basename deliberately != identity
    agent.mkdir()
    _seed_world(world, completed=7, completed_by="alpha")

    # Leg 1 — explicit name wins over the basename.
    got = _competence.assess(world, agent, "alpha")
    assert got["evidence"]["completed_goals_agent_attributed"] == 7
    assert got["average_competence"] == round(7 / _competence.N_COMPLETION_AGENT, 4)

    # Leg 2 — omitting it falls back to the basename, which matches nothing here.
    fell_back = _competence.assess(world, agent)
    assert fell_back["evidence"]["completed_goals_agent_attributed"] == 0
    assert fell_back["average_competence"] == 0.0


def test_assess_formula_components(tmp_path):
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    _seed_world(world, tree_nodes=2, resolved=1, active=2, rb=4, guards=2, completed=3,
                completed_by="agent")
    result = _competence.assess(world, agent)
    c = result["components"]
    # The three world-scoped components are still COMPUTED and REPORTED ...
    assert c["knowledge_density"] == round(2 / 50, 4)
    assert c["pipeline_activity"] == round((1 + 0.5 * 2) / 5, 4)
    assert c["encoded_lessons"] == round((4 + 0.5 * 2) / 20, 4)
    # ... but only completion_breadth is agent-attributable, so it ALONE is the
    # gate metric (). Its basis is N_COMPLETION_AGENT, not N_COMPLETION.
    assert c["completion_breadth"] == round(3 / _competence.N_COMPLETION_AGENT, 4)
    assert result["average_competence"] == c["completion_breadth"]
    assert result["gate_component"] == "completion_breadth"
    assert result["component_scope"]["completion_breadth"] == "agent"
    assert result["component_scope"]["knowledge_density"] == "world"


def test_assess_completion_is_agent_attributed(tmp_path):
    """A peer's completions must NOT raise this agent's score.

    This is the defect g-115-5153 was filed against: every component was
    world-scoped, so all five agents read an identical value and the metric
    could not discriminate. Asserting the happy path alone would stay green
    against the original bug -- the peer-attributed leg is what gives this
    suite discriminating power (guard-1220 two-way proof).
    """
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    _seed_world(world, completed=40, completed_by="somebody-else")
    assert _competence.assess(world, agent)["average_competence"] == 0.0

    world2 = tmp_path / "world2"
    agent2 = tmp_path / "agent"          # same basename -> same agent identity
    _seed_world(world2, completed=40, completed_by="agent")
    mine = _competence.assess(world2, agent2)["average_competence"]
    assert mine == round(40 / _competence.N_COMPLETION_AGENT, 4)
    assert mine > 0.0


def test_assess_counts_the_archive(tmp_path):
    """Archived completions count (guard-2347 / guard-1881).

    aspirations-archive.jsonl holds the large majority of completed goals
    (measured 2,372 archived against 555 live). Reading only the live store
    would make the score SAWTOOTH DOWNWARD every time archival ran -- the
    agent would lose competence by doing housekeeping.
    """
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    _seed_world(world, completed=10, completed_by="agent", archived=30, archived_by="agent")
    result = _competence.assess(world, agent)
    assert result["evidence"]["completed_goals_agent_attributed"] == 40
    assert result["components"]["completion_breadth"] == round(40 / _competence.N_COMPLETION_AGENT, 4)


def _id_goal(gid, by="agent", status="completed"):
    return {"id": gid, "status": status, "completed_by": by}


def test_a_goal_id_in_both_world_files_counts_once(tmp_path):
    """: one goal id held in the live file AND the archive is ONE completion.

    The pre-fix sum read 2 here. Distinct ids, a peer's completion, a non-completed copy
    and id-less goals are the controls that keep the dedup from over-collapsing.
    """
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    _write_jsonl(world / "aspirations.jsonl", [{"goals": [
        _id_goal("g-1"), _id_goal("g-2"), _id_goal("g-9", by="peer"),
        _id_goal("g-5", status="pending"), {"status": "completed", "completed_by": "agent"}]}])
    _write_jsonl(world / "aspirations-archive.jsonl", [{"goals": [
        _id_goal("g-1"), _id_goal("g-3"), {"status": "completed", "completed_by": "agent"}]}])
    got = _competence.count_agent_completions(world, agent, "agent")
    # ids g-1 (both files), g-2, g-3 = 3; two id-less goals stay one each = 2.
    assert got == 3 + 2
    plain_sum = (_competence.count_completed_goals_by(world / "aspirations.jsonl", "agent")
                 + _competence.count_completed_goals_by(world / "aspirations-archive.jsonl", "agent"))
    assert plain_sum == got + 1   # the pre-fix sum double-counted exactly g-1


def test_dedup_does_not_lose_archive_only_completions(tmp_path):
    """Archival must still not sawtooth: moving a goal live -> archive keeps the count."""
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    _write_jsonl(world / "aspirations.jsonl", [{"goals": [_id_goal("g-1"), _id_goal("g-2")]}])
    before = _competence.count_agent_completions(world, agent, "agent")
    _write_jsonl(world / "aspirations.jsonl", [{"goals": [_id_goal("g-2")]}])
    _write_jsonl(world / "aspirations-archive.jsonl", [{"goals": [_id_goal("g-1")]}])
    assert _competence.count_agent_completions(world, agent, "agent") == before == 2


def test_resolved_hypotheses_count_archived_once(tmp_path):
    """Item 347: resolved_hypotheses counts resolved AND archived resolutions, once per id
    (g-115-4866).

    h-2 is a live tombstone with its archive copy (one hypothesis); h-4 is archive-only;
    h-3 is active and h-5 expired straight to archived (a non-resolution), so neither
    counts. The stage-resolved count this replaced read 2 here.
    """
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    _seed_world(world, resolved=0, active=0)
    _write_jsonl(world / "pipeline.jsonl", [
        {"id": "h-1", "stage": "resolved"}, {"id": "h-2", "stage": "archived", "outcome": "CONFIRMED"},
        {"id": "h-3", "stage": "active"}, {"stage": "resolved"}])
    _write_jsonl(world / "pipeline-archive.jsonl", [
        {"id": "h-2", "stage": "archived", "outcome": "CONFIRMED"},
        {"id": "h-4", "stage": "archived", "outcome": "CORRECTED"},
        {"id": "h-5", "stage": "archived", "outcome": "EXPIRED"},
        {"id": "h-6", "stage": "archived"},
        {"stage": "archived", "outcome": "UNRESOLVABLE"}])
    old = _competence.count_jsonl(world / "pipeline.jsonl", lambda r: r.get("stage") == "resolved")
    assert old == 2   # POSITIVE CONTROL: the old predicate drops h-2 and h-4
    # ids h-1, h-2 (both files), h-4 = 3; two id-less rows stay one each = 2.
    assert _competence.count_resolved_hypotheses(world) == 5
    result = _competence.assess(world, agent, "agent")
    assert result["evidence"]["pipeline_resolved"] == 5
    assert result["evidence"]["pipeline_active"] == 1
    _competence.write_developmental_stage(agent, result)
    doc = yaml.safe_load((agent / "developmental-stage.yaml").read_text(encoding="utf-8"))
    assert doc["current_assessment"]["resolved_hypotheses"] == 5


def test_archive_sweep_does_not_shrink_resolved_hypotheses(tmp_path):
    """Resolved -> tombstone + archive copy -> pruned tombstone keeps one count per id."""
    world = tmp_path / "world"
    world.mkdir()
    live, arch = world / "pipeline.jsonl", world / "pipeline-archive.jsonl"
    _write_jsonl(live, [{"id": "h-1", "stage": "resolved"}, {"id": "h-2", "stage": "resolved"}])
    assert _competence.count_resolved_hypotheses(world) == 2
    _write_jsonl(live, [{"id": "h-1", "stage": "archived", "outcome": "CONFIRMED"},
                        {"id": "h-2", "stage": "resolved"}])
    _write_jsonl(arch, [{"id": "h-1", "stage": "archived", "outcome": "CONFIRMED"}])
    assert _competence.count_resolved_hypotheses(world) == 2
    _write_jsonl(live, [{"id": "h-2", "stage": "resolved"}])
    assert _competence.count_resolved_hypotheses(world) == 2


def test_assess_caps_each_component_at_one(tmp_path):
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    _seed_world(world, tree_nodes=500, resolved=50, active=50, rb=100, guards=50,
                completed=_competence.N_COMPLETION_AGENT, completed_by="agent")
    result = _competence.assess(world, agent)
    assert result["average_competence"] == 1.0
    assert all(v == 1.0 for v in result["components"].values())


def test_assess_empty_world_is_zero(tmp_path):
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    world.mkdir()
    agent.mkdir()
    result = _competence.assess(world, agent)
    assert result["average_competence"] == 0.0


# --- write_developmental_stage ----------------------------------------------

def test_write_preserves_evolve_owned_fields(tmp_path):
    """The refresh only owns current_assessment.{avg,assessed_at,components,
    evidence,producer} — overall_stage / exploration / other current_assessment
    keys written by aspirations-evolve Step 0 must survive untouched."""
    agent = tmp_path / "agent"
    agent.mkdir()
    stage_path = agent / "developmental-stage.yaml"
    stage_path.write_text(yaml.safe_dump({
        "overall_stage": "applying",
        "current_assessment": {
            "stage": "applying",
            "average_competence": 0.6,
            "highest_capability": "EXPLOIT",
        },
        "exploration": {"epsilon": 0.4},
    }, sort_keys=False), encoding="utf-8")

    result = {"average_competence": 0.9, "components": {"k": 1}, "evidence": {"e": 1}}
    _competence.write_developmental_stage(agent, result)

    doc = yaml.safe_load(stage_path.read_text(encoding="utf-8"))
    assert doc["overall_stage"] == "applying"
    assert doc["exploration"] == {"epsilon": 0.4}
    ca = doc["current_assessment"]
    assert ca["average_competence"] == 0.9
    assert ca["assessed_at"]  # provenance stamped
    assert ca["producer"] == _competence.PRODUCER
    assert ca["stage"] == "applying"              # evolve-owned key preserved
    assert ca["highest_capability"] == "EXPLOIT"  # evolve-owned key preserved


# --- assess_stage ( — script-enforced stage producer) ---------------

def _seed_tree_with_levels(world: Path, nodes: dict):
    """nodes: key -> (parent, depth, capability_level)."""
    tree = {"nodes": {
        k: {"file": f"{k}.md", "parent": p, "depth": d, "capability_level": lvl}
        for k, (p, d, lvl) in nodes.items()
    }}
    tree_path = world / "knowledge" / "tree" / "_tree.yaml"
    tree_path.parent.mkdir(parents=True, exist_ok=True)
    tree_path.write_text(yaml.safe_dump(tree), encoding="utf-8")


def test_assess_stage_leaf_mean_and_bands(tmp_path):
    """tree_maturity = mean mapped capability_level of depth>=2 LEAVES; a node
    that is another node's parent is NOT a leaf; depth<2 excluded."""
    world = tmp_path / "world"
    _seed_tree_with_levels(world, {
        "branch": (None, 2, "MASTER"),          # parent of leaf-a → NOT a leaf
        "leaf-a": ("branch", 3, "EXPLOIT"),     # 0.70
        "leaf-b": (None, 2, "CALIBRATE"),       # 0.45
        "shallow": (None, 1, "MASTER"),         # depth<2 → excluded
    })
    sa = _competence.assess_stage(world)
    assert sa["leaves_counted"] == 2
    assert sa["tree_maturity"] == round((0.70 + 0.45) / 2, 4)  # 0.575
    assert sa["stage"] == "applying"            # 0.55 <= 0.575 < 0.80
    assert sa["highest_capability"] == "EXPLOIT"
    assert sa["lowest_capability"] == "CALIBRATE"
    assert sa["exploration_budget"] == round(1.0 - 0.575, 4)


def test_assess_stage_unmapped_levels_skipped(tmp_path):
    """Levels absent from COMPETENCE_MAPPING (e.g. REFERENCE) are skipped from
    the mean, not treated as zero."""
    world = tmp_path / "world"
    _seed_tree_with_levels(world, {
        "leaf-a": (None, 2, "EXPLOIT"),     # 0.70
        "leaf-r": (None, 2, "REFERENCE"),   # unmapped → skipped
    })
    sa = _competence.assess_stage(world)
    assert sa["leaves_counted"] == 1
    assert sa["unmapped_skipped"] == 1
    assert sa["tree_maturity"] == 0.70
    assert sa["stage"] == "applying"


def test_assess_stage_empty_tree_is_initial_state(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    sa = _competence.assess_stage(world)
    assert sa["tree_maturity"] == 0.0
    assert sa["stage"] == "exploring"
    assert sa["exploration_budget"] == 0.85
    assert sa["highest_capability"] == "EXPLORE"
    assert sa["lowest_capability"] == "EXPLORE"


def test_assess_stage_budget_clamped_at_floor(tmp_path):
    world = tmp_path / "world"
    _seed_tree_with_levels(world, {"leaf-a": (None, 2, "MASTER")})  # 0.90
    sa = _competence.assess_stage(world)
    assert sa["stage"] == "mastering"
    assert sa["exploration_budget"] == 0.15  # clamp floor (1-0.9=0.1 < 0.15)


def test_write_with_stage_assessment_owns_full_block(tmp_path):
    """A full assess() result (carrying stage_assessment) writes the stage
    block: overall_stage + ca.{stage,tree_maturity,highest,lowest,budget,
    resolved_hypotheses(=pipeline_resolved)} + exploration.epsilon —
    schema_operations preserved; the producer stamp is honest (g-115-2624)."""
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    _seed_world(world, resolved=7)
    _seed_tree_with_levels(world, {"leaf-a": (None, 2, "EXPLOIT")})
    stage_path = agent / "developmental-stage.yaml"
    stage_path.write_text(yaml.safe_dump({
        "overall_stage": "exploring",
        "current_assessment": {"stage": "exploring", "resolved_hypotheses": 0},
        "schema_operations": {"equilibration_state": "balanced", "log": [{"op": "x"}]},
        "exploration": {"epsilon": 0.85, "category_allocation": {"a": 1}},
    }, sort_keys=False), encoding="utf-8")

    result = _competence.assess(world, agent)
    _competence.write_developmental_stage(agent, result)

    doc = yaml.safe_load(stage_path.read_text(encoding="utf-8"))
    ca = doc["current_assessment"]
    assert doc["overall_stage"] == "applying"          # 0.70 tree_maturity band
    assert ca["stage"] == "applying"
    assert ca["tree_maturity"] == 0.70
    assert ca["highest_capability"] == "EXPLOIT"
    assert ca["lowest_capability"] == "EXPLOIT"
    assert ca["exploration_budget"] == round(1.0 - 0.70, 4)
    assert ca["resolved_hypotheses"] == 7              # deduped to pipeline_resolved
    assert ca["resolved_hypotheses"] == ca["evidence"]["pipeline_resolved"]
    assert doc["exploration"]["epsilon"] == round(1.0 - 0.70, 4)
    assert doc["exploration"]["category_allocation"] == {"a": 1}   # preserved
    assert doc["schema_operations"]["log"] == [{"op": "x"}]        # preserved


# --- refresh_competence_for_gates --------------------------------------------

def test_refresh_skipped_when_no_metric_gate(tmp_path):
    agent = tmp_path / "agent"
    agent.mkdir()
    gates = [{"type": "count_check", "file": "aspirations.jsonl",
              "field": "goals[*].status", "value": "completed",
              "operator": ">=", "threshold": 3}]
    status = _competence.refresh_competence_for_gates(gates, tmp_path / "world", agent)
    assert status == "skipped"
    assert not (agent / "developmental-stage.yaml").exists()


def test_refresh_ok_writes_metric_and_provenance(tmp_path):
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    _seed_world(world)
    status = _competence.refresh_competence_for_gates([METRIC_GATE], world, agent)
    assert status == "ok"
    doc = yaml.safe_load((agent / "developmental-stage.yaml").read_text(encoding="utf-8"))
    ca = doc["current_assessment"]
    assert ca["producer"] == _competence.PRODUCER
    assert ca["assessed_at"]
    assert isinstance(ca["average_competence"], float)


def test_refresh_fail_open_on_unreadable_world(tmp_path):
    """A refresh failure returns 'failed: ...' and never raises — gate
    evaluation must proceed with the stored value."""
    world = tmp_path / "world"
    agent = tmp_path / "agent"
    agent.mkdir()
    # Poison the tree so yaml.safe_load raises inside assess().
    tree_path = world / "knowledge" / "tree" / "_tree.yaml"
    tree_path.parent.mkdir(parents=True, exist_ok=True)
    tree_path.write_text("{unclosed: [", encoding="utf-8")
    status = _competence.refresh_competence_for_gates([METRIC_GATE], world, agent)
    assert status.startswith("failed:")


def test_refresh_ignores_other_metric_dotpaths(tmp_path):
    agent = tmp_path / "agent"
    agent.mkdir()
    gates = [{"type": "metric_threshold",
              "metric": "developmental-stage.exploration.epsilon",
              "operator": "<=", "threshold": 0.5}]
    status = _competence.refresh_competence_for_gates(gates, tmp_path / "world", agent)
    assert status == "skipped"


# --- wiring parity (guard-742 half-fix class) ---------------------------------

def test_cli_daemon_competence_refresh_parity():
    """Both curriculum evaluate implementations MUST carry the 
    refresh wiring in sync — a fix to only one side is half a fix."""
    cli = CLI_FILE.read_text(encoding="utf-8")
    daemon = DAEMON_FILE.read_text(encoding="utf-8")
    for src, name in ((cli, "CLI"), (daemon, "daemon")):
        assert "refresh_competence_for_gates(" in src, f"{name} lost the refresh call"
        assert '"competence_refresh"' in src, f"{name} lost the output key"


def test_wrapper_delegates_to_ssot():
    """competence-assess.py must import from _competence, not re-implement
    the formula (split-brain regression guard)."""
    wrapper = WRAPPER_FILE.read_text(encoding="utf-8")
    assert "from _competence import assess, write_developmental_stage" in wrapper
    assert "def assess(" not in wrapper
    assert "N_KNOWLEDGE =" not in wrapper


# --- daemon round-trip () -------------------------------------------

def test_daemon_roundtrip_evaluate_refreshes_metric(tmp_path):
    """Live integration path (): POST /v1/curriculum/evaluate with a
    competence metric gate → the daemon-side refresh fires BEFORE gate
    evaluation → developmental-stage.yaml gains assessed_at/producer, the
    response carries competence_refresh=ok, and the gate reads the RECOMPUTED
    value (not the stale seeded one). Uses the in-process DaemonFixture (tmp
    project root) — NOT the daemon_integration subprocess pattern."""
    import json as _json
    import urllib.request
    from _daemon_fixture import DaemonFixture

    world = tmp_path / "world"
    _seed_world(world)  # deterministic nonzero competence inputs

    with DaemonFixture(world, agent="alpha") as df:
        agent_dir = df.project_root / "agents" / "alpha"
        expected = _competence.assess(world, agent_dir)["average_competence"]
        assert expected != 0.99  # the stale seed must be distinguishable

        (agent_dir / "curriculum.yaml").write_text(yaml.safe_dump({
            "current_stage": "cur-01",
            "stages": [{
                "id": "cur-01", "name": "Test",
                "graduation_gates": [{
                    "type": "metric_threshold", "id": "gate_competence",
                    "metric": _competence.COMPETENCE_METRIC,
                    "operator": ">=", "threshold": 0.0,
                }],
            }],
        }, sort_keys=False), encoding="utf-8")
        (agent_dir / "developmental-stage.yaml").write_text(yaml.safe_dump({
            "overall_stage": "applying",
            "current_assessment": {"average_competence": 0.99},
        }, sort_keys=False), encoding="utf-8")

        req = urllib.request.Request(
            f"http://127.0.0.1:{df.port}/v1/curriculum/evaluate",
            data=b"", method="POST",
            headers={"X-Mind-Agent": "alpha"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            assert resp.status == 200
            body = _json.loads(resp.read().decode("utf-8"))

        assert body["competence_refresh"] == "ok", f"refresh did not fire: {body}"
        gate = body["gates"][0]
        assert gate["current_value"] == expected, \
            f"gate read stale value: {gate} (expected recomputed {expected})"

        doc = yaml.safe_load((agent_dir / "developmental-stage.yaml").read_text(encoding="utf-8"))
        ca = doc["current_assessment"]
        assert ca["average_competence"] == expected
        assert ca["producer"] == _competence.PRODUCER
        assert ca["assessed_at"]
        # : the refresh now recomputes the stage block too (script is
        # the single producer). The seeded tree has no mappable depth>=2 leaves
        # → tree_maturity 0.0 → stage recomputed to "exploring" (stale seed
        # "applying" is corrected, not preserved).
        assert doc["overall_stage"] == "exploring"
        assert ca["stage"] == "exploring"
        assert ca["tree_maturity"] == 0.0


# --- competence-assess.py stage readout and schema log (item 356) -------------

def _cli():
    """Load competence-assess.py (hyphenated name) as a module."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("competence_assess_cli", WRAPPER_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CONFIG_FILE = PROJECT_ROOT / "core" / "config" / "developmental-stage.yaml"


def _seed_stage_file(agent: Path, stage="exploring", highest="EXPLORE", log=None):
    path = agent / "developmental-stage.yaml"
    path.write_text(yaml.safe_dump({
        "overall_stage": stage,
        "current_assessment": {"stage": stage, "highest_capability": highest,
                               "tree_maturity": 0.1, "assessed_at": "2026-12-01T00:00:00"},
        "schema_operations": {"equilibration_state": "balanced",
                              "log": list(log or [{"operation": "ASSIMILATION", "finding": "old"}])},
        "exploration": {"epsilon": 0.85},
    }, sort_keys=False), encoding="utf-8")
    return path


def test_assessment_reports_previous_and_change_across_a_promotion(tmp_path):
    world, agent = tmp_path / "world", tmp_path / "agent"
    agent.mkdir()
    _seed_world(world)
    _seed_tree_with_levels(world, {"leaf-a": (None, 2, "EXPLOIT")})   # 0.70 -> applying
    _seed_stage_file(agent, "exploring", "EXPLORE")
    rc, out = _cli().run([], world, agent, CONFIG_FILE, "alpha")
    assert rc == 0
    assert out["previous"] == {"stage": "exploring", "highest": "EXPLORE"}
    assert out["stage_changed"] is True and out["highest_changed"] is True
    assert out["stage_assessment"]["stage"] == "applying"
    assert out["stage_definition"]["behaviors"]["max_commitment"] == "LARGE"
    assert out["agent"] == "alpha"
    doc = yaml.safe_load((agent / "developmental-stage.yaml").read_text(encoding="utf-8"))
    assert doc["overall_stage"] == "applying"   # the write still happens


def test_assessment_reports_no_change_on_a_rerun(tmp_path):
    world, agent = tmp_path / "world", tmp_path / "agent"
    agent.mkdir()
    _seed_world(world)
    _seed_tree_with_levels(world, {"leaf-a": (None, 2, "EXPLOIT")})
    _seed_stage_file(agent, "applying", "EXPLOIT")
    rc, out = _cli().run(["--dry-run"], world, agent, CONFIG_FILE)
    assert rc == 0
    assert out["previous"] == {"stage": "applying", "highest": "EXPLOIT"}
    assert out["stage_changed"] is False and out["highest_changed"] is False
    assert "written_to" not in out


def test_read_writes_nothing_and_omits_schema_operations(tmp_path):
    agent = tmp_path / "agent"
    agent.mkdir()
    path = _seed_stage_file(agent, "developing", "CALIBRATE")
    before = path.read_bytes()
    rc, out = _cli().run(["--read"], None, agent, CONFIG_FILE)
    assert rc == 0
    assert out["stage"] == "developing"
    assert out["highest_capability"] == "CALIBRATE"
    assert out["exploration_epsilon"] == 0.85
    assert out["stage_definition"]["behaviors"]["max_commitment"] == "MEDIUM"
    assert "schema_operations" not in json.dumps(out)
    assert path.read_bytes() == before
    assert sorted(p.name for p in agent.iterdir()) == ["developmental-stage.yaml"]


def test_read_exits_1_on_a_missing_file(tmp_path):
    rc, out = _cli().run(["--read"], None, tmp_path, CONFIG_FILE)
    assert rc == 1 and "missing or unreadable" in out["error"]


def test_schema_op_appends_exactly_one_entry(tmp_path):
    agent = tmp_path / "agent"
    agent.mkdir()
    path = _seed_stage_file(agent)
    cli = _cli()
    rc, out = cli.run(["--schema-op", "ASSIMILATION", "--finding", "confirmed X"], None, agent, CONFIG_FILE)
    assert rc == 0
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    log = doc["schema_operations"]["log"]
    assert len(log) == 2 and log[0] == {"operation": "ASSIMILATION", "finding": "old"}
    assert log[1]["operation"] == "ASSIMILATION" and log[1]["finding"] == "confirmed X"
    assert doc["schema_operations"]["equilibration_state"] == "balanced"
    assert doc["overall_stage"] == "exploring"          # nothing else changed
    rc, out = cli.run(["--schema-op", "ACCOMMODATION", "--finding", "revised Y"], None, agent, CONFIG_FILE)
    assert rc == 0 and out["log_entries"] == 3
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert doc["schema_operations"]["equilibration_state"] == "disequilibrium"
    assert sorted(p.name for p in agent.iterdir()) == ["developmental-stage.yaml"]   # no tmp left


def test_schema_op_refuses_an_unreadable_file_and_an_empty_finding(tmp_path):
    import pytest
    agent = tmp_path / "agent"
    agent.mkdir()
    path = agent / "developmental-stage.yaml"
    path.write_text("{unclosed: [", encoding="utf-8")
    cli = _cli()
    rc, out = cli.run(["--schema-op", "ASSIMILATION", "--finding", "x"], None, agent, CONFIG_FILE)
    assert rc == 1 and path.read_text(encoding="utf-8") == "{unclosed: ["
    with pytest.raises(SystemExit):
        cli.run(["--schema-op", "ASSIMILATION", "--finding", "  "], None, agent, CONFIG_FILE)
    with pytest.raises(SystemExit):
        cli.run(["--read", "--dry-run"], None, agent, CONFIG_FILE)
