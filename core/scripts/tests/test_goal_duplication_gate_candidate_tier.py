"""test_goal_duplication_gate_candidate_tier.py -- .

THE TWO OPEN TIERS A BODY CANNOT TAKE. The pending_queue check read only
pending / in-progress goals (plus completed goals by origin_signal), so a goal
re-filed while its twin still sat in the candidate tier (ungroomed) or the
blocked tier (deferred) was never compared with it: the twin was invisible to
the gate that exists to catch exactly that re-filing.

The decision (replayed over a frozen 4,336-goal queue; evidence in
world/audit-reports/g-115-12162): the candidate and blocked tiers are read by the
exact normalized TITLE alone. Structural overlap, the lineage checks and
origin_signal keep reading pending / in-progress only (completed: origin_signal
only). Widening those strategies to the tier blocked different defects, not
duplicates (rb-5055: extend only exact keys to a larger corpus; guard-3500:
origin_signal is provenance, not identity).

Cases (the numbers are the outcomes of g-115-12162):
  1. an identical-title twin in the candidate or the blocked tier is refused, in
     the world queue and in an agent queue, with and without a shared origin
     (outcome 2); the title is compared normalized; a queue holding only the twin
     is not mistaken for an empty one
  2. the other strategies do not read the tier: a shared origin_signal with a
     file-path co-signal and a structural overlap both refuse a PENDING twin and
     pass the same twin in the tier (outcome 1: the decision)
  3. a completed-Maintain filing is refused by an exact-title tier twin and by
     nothing else
  4. the hazard the decision rests on: an Unblock goal filed beside its blocked
     parent is not refused (outcome 1: the measured Unblock-lineage hazard)
  5. the tier is exactly candidate + blocked: completed, skipped, expired,
     decomposed and superseded twins do not title-block; a goal re-filed under its
     own id is not its own twin
  6. the scan reports how many tier goals it read; the whole gate refuses and the
     audited override clears

Isolation: MIND_AGENTS_ROOT points the agent-queue scan at a tmp dir, the world
is a tmp dir, and the project root is a tmp git repo, so no live queue is read.

Run: py -3 -m pytest core/scripts/tests/test_goal_duplication_gate_candidate_tier.py
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from gates.goal_duplication import (  # noqa: E402
    _check_pending_queue,
    _extract_signals,
    evaluate,
)

TWIN_ID = "g-9101-01"
TWIN_TITLE = "Measure the receipt gap on coordination replies"
TWIN_DESC = "Count reply posts against receipt rows for each agent."
# Vocabulary shares nothing with TWIN_*: a block can only come from the title.
NEW_TITLE = "Rename the render cache lease handle"
NEW_DESC = "The lease handle name no longer matches the naming scheme."

TIER_STATUSES = ["candidate", "blocked"]
OPEN_STATUSES = ["pending", "in-progress"]
NOT_SCANNED_STATUSES = ["skipped", "expired", "decomposed", "superseded"]

CACHE_PATH = "core/scripts/widgets/render_cache.py"
POOL_PATH = "core/scripts/widgets/render_pool.py"
SHARED_ORIGIN = "idea:render-cache-eviction"


# ---------------------------------------------------------------------------
# Fixtures and builders
# ---------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch):
    world = tmp_path / "world"
    world.mkdir()
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(agents))
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "--quiet"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "seed", "--quiet"], check=True)
    return {"world": world, "agents": agents, "repo": repo}


def _goal_row(goal_id=TWIN_ID, title=TWIN_TITLE, desc=TWIN_DESC, status="candidate",
              origin="idea:tier-twin-a", **extra):
    row = {"id": goal_id, "title": title, "description": desc, "status": status,
           "origin_signal": origin, "created_at": "2099-01-01T00:00:01",
           "filed_by_agent": "peer", "participants": ["agent"]}
    row.update(extra)
    return row


def _seed(env, goals, where="world", asp_id="asp-9101"):
    """Write one aspiration holding `goals` into the world queue or one agent's."""
    if where == "world":
        path = env["world"] / "aspirations.jsonl"
    else:
        (env["agents"] / "zulu").mkdir(exist_ok=True)
        path = env["agents"] / "zulu" / "aspirations.jsonl"
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": asp_id, "title": "t", "status": "active",
                            "goals": goals}) + "\n")


def _seed_fillers(env):
    """Four distinct-topic pending goals so the structural check's IDF floor is
    positive, as test_goal_duplication_gate_pending_queue.py does."""
    _seed(env, [
        _goal_row(f"g-9102-0{i}", t, d, status="pending", origin=f"idea:tier-fill-{i}")
        for i, (t, d) in enumerate([
            ("Database migration for user preferences table",
             "Alter the preferences schema and backfill rows."),
            ("Refactor authentication middleware session handling",
             "Rework the session middleware token lifecycle."),
            ("Optimize rendering pipeline shader compilation",
             "Cache compiled shaders across render passes."),
            ("Investigate memory leak in websocket connection pool",
             "Trace the leaking connection pool allocations."),
        ], 1)], asp_id="asp-9102")


def _proposal(origin="idea:tier-twin-b", title=NEW_TITLE, desc=NEW_DESC, **extra):
    goal = {"title": title, "description": desc, "participants": ["agent"],
            "source": "world", "origin_signal": origin}
    goal.update(extra)
    return goal


def _pending_queue(env, goal):
    fp, kw, src = _extract_signals(goal)
    return _check_pending_queue(goal, fp, kw, src, env["world"], env["agents"].parent)


def _strategies(result):
    return {m["match_strategy"] for m in result["matches"]}


# ---------------------------------------------------------------------------
# 1. An identical-title twin in the tier is refused (outcome 2)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("where", ["world", "agent"])
@pytest.mark.parametrize("status", TIER_STATUSES)
def test_an_identical_title_twin_in_the_tier_is_refused(env, status, where):
    """The corpus holds ONLY the twin, so this also pins the early return: a queue
    whose only open goal sits in the tier is not an empty queue."""
    _seed(env, [_goal_row(status=status)], where=where)
    result = _pending_queue(env, _proposal(title=TWIN_TITLE))
    assert result["passed"] is False, result["reason"]
    assert [m["goal_id"] for m in result["matches"]] == [TWIN_ID]
    assert _strategies(result) == {"title_exact"}
    assert result["matches"][0]["source"] == ("world" if where == "world" else "agent:zulu")


@pytest.mark.parametrize("status", TIER_STATUSES)
def test_the_same_origin_and_the_same_title_is_refused_by_the_title(env, status):
    """The shape the goal names: a tier twin with the proposal's own origin_signal
    and title. The title decides; the origin is not what refuses it."""
    _seed(env, [_goal_row(status=status, origin=SHARED_ORIGIN)])
    result = _pending_queue(env, _proposal(origin=SHARED_ORIGIN, title=TWIN_TITLE))
    assert result["passed"] is False, result["reason"]
    assert _strategies(result) == {"title_exact"}


@pytest.mark.parametrize("status", TIER_STATUSES)
def test_the_title_is_compared_normalized(env, status):
    _seed(env, [_goal_row(status=status)])
    shouted = "  MEASURE the   receipt gap on\tcoordination replies "
    result = _pending_queue(env, _proposal(title=shouted))
    assert result["passed"] is False, result["reason"]
    assert _strategies(result) == {"title_exact"}


@pytest.mark.parametrize("status", TIER_STATUSES)
def test_a_different_title_in_the_tier_files_clean(env, status):
    _seed(env, [_goal_row(status=status)])
    result = _pending_queue(env, _proposal())
    assert result["passed"] is True, result["reason"]
    assert result["matches"] == []


# ---------------------------------------------------------------------------
# 2. The other strategies do not read the tier (outcome 1: the decision)
# ---------------------------------------------------------------------------

def _origin_twin(status):
    return _goal_row(
        title="Harden the render cache eviction path", status=status, origin=SHARED_ORIGIN,
        desc=f"Evict stale entries from {CACHE_PATH} once the receipt window closes.")


def _origin_proposal():
    return _proposal(
        origin=SHARED_ORIGIN, title="Bound the retry loop in the cache writer",
        desc=f"The writer in {CACHE_PATH} drops entries on retry.")


def test_a_shared_origin_with_a_path_co_signal_refuses_a_pending_twin(env):
    """Control for the tier case below: the same twin, open, IS refused."""
    _seed(env, [_origin_twin("pending")])
    result = _pending_queue(env, _origin_proposal())
    assert result["passed"] is False, result["reason"]
    assert "origin_signal" in _strategies(result)


@pytest.mark.parametrize("status", TIER_STATUSES)
def test_a_shared_origin_with_a_path_co_signal_does_not_read_the_tier(env, status):
    """A provenance match is not an identity match (guard-3500). Replayed over the
    live queue, origin_signal on the tier produced only false blocks."""
    _seed(env, [_origin_twin(status)])
    result = _pending_queue(env, _origin_proposal())
    assert result["passed"] is True, result["reason"]
    assert result["matches"] == []


def _overlap_twin(status):
    return _goal_row(
        title="Stop the lease handle leak in the render workers", status=status,
        desc=f"{CACHE_PATH} and {POOL_PATH} both keep the lease handle after a failed "
             "render, so the handle count climbs.")


def _overlap_proposal():
    return _proposal(
        title="Release the held handle when a render fails",
        desc=f"Fix the held handle in {CACHE_PATH} and {POOL_PATH}: a failed render "
             "keeps the lease handle and the count climbs.")


def test_a_structural_overlap_refuses_a_pending_twin(env):
    """Control for the tier case below: the same twin, open, IS refused."""
    _seed_fillers(env)
    _seed(env, [_overlap_twin("pending")])
    result = _pending_queue(env, _overlap_proposal())
    assert result["passed"] is False, result["reason"]
    assert "structural_overlap" in _strategies(result)


@pytest.mark.parametrize("status", TIER_STATUSES)
def test_a_structural_overlap_does_not_read_the_tier(env, status):
    """Replayed over the live queue, structural overlap on the tier refused filings
    that were different defects sharing vocabulary, and let go of filings the open
    corpus refused (its IDF terms moved), so the tier stays out of that corpus."""
    _seed_fillers(env)
    _seed(env, [_overlap_twin(status)])
    result = _pending_queue(env, _overlap_proposal())
    assert result["passed"] is True, result["reason"]
    assert result["matches"] == []


@pytest.mark.parametrize("status", OPEN_STATUSES)
def test_an_identical_title_open_twin_is_still_refused(env, status):
    """The pending / in-progress behaviour this change leaves alone."""
    _seed(env, [_goal_row(status=status)])
    result = _pending_queue(env, _proposal(title=TWIN_TITLE))
    assert result["passed"] is False, result["reason"]
    assert _strategies(result) == {"title_exact"}


# ---------------------------------------------------------------------------
# 3. A completed-Maintain filing is refused by an exact-title tier twin
# ---------------------------------------------------------------------------

MAINTAIN_TITLE = "Maintain: re-ran the render cache eviction sweep"


@pytest.mark.parametrize("status", TIER_STATUSES)
def test_a_completed_maintain_filing_is_refused_by_an_exact_title_tier_twin(env, status):
    _seed(env, [_goal_row(title=MAINTAIN_TITLE, status=status)])
    result = _pending_queue(env, _proposal(title=MAINTAIN_TITLE, status="completed"))
    assert result["passed"] is False, result["reason"]
    assert [m["goal_id"] for m in result["matches"]] == [TWIN_ID]
    assert _strategies(result) == {"title_exact"}


@pytest.mark.parametrize("status", TIER_STATUSES)
def test_a_completed_maintain_filing_ignores_a_tier_goal_with_another_title(env, status):
    _seed(env, [_goal_row(title="Maintain: re-ran the receipt gap sweep", status=status,
                          origin=SHARED_ORIGIN)])
    result = _pending_queue(env, _proposal(title=MAINTAIN_TITLE, status="completed",
                                           origin=SHARED_ORIGIN))
    assert result["passed"] is True, result["reason"]


# ---------------------------------------------------------------------------
# 4. The hazard the decision rests on: an Unblock goal beside its parent
# ---------------------------------------------------------------------------

def test_an_unblock_goal_beside_its_blocked_parent_files_clean(env):
    """CREATE_BLOCKER files the Unblock goal while its parent is `blocked`, and the
    two share vocabulary and identifiers by construction. Replayed over the 66
    Unblock goals in the live queue with the parent forced into the tier, none was
    refused. This pins that it stays so: it holds on HEAD and on the all-strategies
    variant too, so it guards the hazard and does not discriminate the decision."""
    parent = _goal_row(
        goal_id="g-9103-01", status="blocked", origin="idea:render-pool-rollout",
        title=f"Roll out the lease handle fix in {POOL_PATH}",
        desc=f"Ship the handle fix to {POOL_PATH} and {CACHE_PATH}.")
    _seed(env, [parent])
    unblock = _proposal(
        origin="unblock:g-9103-01",
        title=f"Unblock: restore the render pool credentials needed by {POOL_PATH}",
        desc=f"g-9103-01 is blocked: the rollout to {POOL_PATH} and {CACHE_PATH} "
             "cannot authenticate. Restore the credentials so g-9103-01 can resume.",
        discovered_by="g-9103-01")
    result = _pending_queue(env, unblock)
    assert result["passed"] is True, result["reason"]
    assert result["matches"] == []


# ---------------------------------------------------------------------------
# 5. The tier is exactly candidate + blocked
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["completed"] + NOT_SCANNED_STATUSES)
def test_a_terminal_status_twin_does_not_title_block(env, status):
    """Re-using a finished goal's title is follow-up work, not a race."""
    _seed(env, [_goal_row(status=status)])
    result = _pending_queue(env, _proposal(title=TWIN_TITLE))
    assert result["passed"] is True, result["reason"]


@pytest.mark.parametrize("status", TIER_STATUSES)
def test_a_goal_refiled_under_its_own_id_is_not_its_own_twin(env, status):
    """An idempotent re-file of a record that sits in the tier must not collide
    with itself now that the tier is read."""
    _seed(env, [_goal_row(status=status)])
    result = _pending_queue(env, _proposal(title=TWIN_TITLE, id=TWIN_ID))
    assert result["passed"] is True, result["reason"]


# ---------------------------------------------------------------------------
# 6. The scan report, and the whole gate
# ---------------------------------------------------------------------------

def test_the_pass_reason_counts_the_tier_goals_it_read(env):
    """A pass that reads `scanned=1 pending/in-progress` would otherwise say
    nothing about the two tier goals it also compared by title."""
    _seed(env, [
        _goal_row("g-9104-01", "Audit the retry budget of the sync worker", status="candidate"),
        _goal_row("g-9104-02", "Prune the expired lease records", status="blocked"),
        _goal_row("g-9104-03", "Document the heartbeat cadence", status="pending"),
    ])
    result = _pending_queue(env, _proposal())
    assert result["passed"] is True, result["reason"]
    assert "2 candidate/blocked" in result["reason"]


def test_evaluate_refuses_a_tier_twin_and_the_audited_override_clears_it(env):
    _seed(env, [_goal_row(status="candidate")])
    goal = _proposal(title=TWIN_TITLE)
    kw = dict(agent_name="zulu", world_dir=env["world"], project_root=env["repo"])
    refused = evaluate(goal, **kw)
    assert refused["would_block"] is True
    assert TWIN_ID in refused["reason"]
    cleared = evaluate(goal, override_duplication="reviewed: distinct work", **kw)
    assert cleared["would_block"] is False
    assert cleared["override_logged_to"], "the override must land in the audit ledger"
