"""test_goal_duplication_gate_post_id_twin.py -- -a.

ONE BOARD POST, ONE GOAL. A board post that cc's several agents tells each of
them to file or cover, so the second filer exact-matches the first by
origin_signal. Strategy 1 of the pending_queue check demotes a shared origin with
no file-path or identifier co-signal to an advisory (g-115-6334: shared
provenance is not duplication), and that demotion let g-374-766 land 51 s after
g-374-765 on the same post. For a board-post id it is the defect, so a goal whose
origin_signal is board_post:<id> or insight_trigger:<id> is now refused when a
goal in ANY status, in ANY queue, carries the same id under EITHER prefix, with or
without a co-signal, unless the proposal's `names_task` names a task different from
every earlier goal on the post.

Cases (the numbers are the outcomes of g-115-12248-a):
  1. same id refused in every status, in the world queue and in an agent queue,
     under either prefix on either side, with a reason that names the first goal;
     accepted with a non-empty names_task that differs from the first goal's title
     (outcome 1)
  2. a different id, a decomposition sibling, a bare-tag origin and a non-post
     origin are not refused; the structural check still blocks the same ask
     arriving through a different origin (outcome 2)
  3. the id notion matches insight-trigger-sweep's _CONVERTED_ID_RE, and the sweep's
     own override-all still files (outcome 3)
  4. a copy+tombstone move does not double the match or name the tombstone

Isolation: MIND_AGENTS_ROOT points the agent-queue scan at a tmp dir, the world
is a tmp dir, and the project root is a tmp git repo, so no live queue is read.

Run: py -3 -m pytest core/scripts/tests/test_goal_duplication_gate_post_id_twin.py
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _goal_fields  # noqa: E402
from gates.goal_duplication import (  # noqa: E402
    _POST_ID_ORIGIN_PREFIXES,
    _check_pending_queue,
    _extract_signals,
    _post_id_of,
    _post_id_twin_verdict,
    evaluate,
)
from gates.origin_signal import ALLOWED_PREFIXES  # noqa: E402

POST = "msg-29990101-000000-peer-001"
OTHER_POST = "msg-29990101-000000-peer-002"
FIRST_ID = "g-9001-01"
FIRST_TITLE = "Measure the receipt gap on coordination replies"
FIRST_DESC = "Count reply posts against receipt rows for each agent."
# Vocabulary shares nothing with FIRST_*: a block can only come from the post id.
NEW_TITLE = "Rename the staging bucket lifecycle rule"
NEW_DESC = "The lifecycle rule name no longer matches the naming scheme."

ALL_STATUSES = ["pending", "in-progress", "completed", "candidate", "blocked",
                "skipped", "expired", "decomposed", "superseded"]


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


def _goal_row(goal_id=FIRST_ID, title=FIRST_TITLE, desc=FIRST_DESC,
              origin=f"board_post:{POST}", status="pending",
              created_at="2099-01-01T00:00:01", **extra):
    row = {"id": goal_id, "title": title, "description": desc, "status": status,
           "origin_signal": origin, "created_at": created_at,
           "filed_by_agent": "peer", "participants": ["agent"]}
    row.update(extra)
    return row


def _seed(env, goals, where="world", asp_id="asp-9001"):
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
        _goal_row(f"g-9002-0{i}", t, d, origin=f"idea:post-id-twin-fill-{i}")
        for i, (t, d) in enumerate([
            ("Database migration for user preferences table",
             "Alter the preferences schema and backfill rows."),
            ("Refactor authentication middleware session handling",
             "Rework the session middleware token lifecycle."),
            ("Optimize rendering pipeline shader compilation",
             "Cache compiled shaders across render passes."),
            ("Investigate memory leak in websocket connection pool",
             "Trace the leaking connection pool allocations."),
        ], 1)], asp_id="asp-9002")


def _proposal(origin=f"board_post:{POST}", title=NEW_TITLE, desc=NEW_DESC, **extra):
    goal = {"title": title, "description": desc, "participants": ["agent"],
            "source": "world", "origin_signal": origin}
    goal.update(extra)
    return goal


def _pending_queue(env, goal):
    fp, kw, src = _extract_signals(goal)
    return _check_pending_queue(goal, fp, kw, src, env["world"], env["agents"].parent)


def _strategies(check):
    return {m.get("match_strategy") for m in check.get("matches") or []}


# ---------------------------------------------------------------------------
# 1. Same post id: refused in any status, under either prefix, in any queue
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("where", ["world", "agent"])
@pytest.mark.parametrize("status", ALL_STATUSES)
def test_same_post_second_goal_refused_in_every_status(env, status, where):
    _seed(env, [_goal_row(status=status)], where=where)
    check = _pending_queue(env, _proposal())
    assert check["passed"] is False, check["reason"]
    assert _strategies(check) == {"post_id_twin"}
    match = check["matches"][0]
    assert match["goal_id"] == FIRST_ID
    assert match["status"] == status
    assert FIRST_ID in check["reason"], "the reason must name the first goal"
    assert "names_task" in check["reason"], "the reason must say how to proceed"


@pytest.mark.parametrize("first_prefix", ["board_post:", "review_request:", "insight_trigger:"])
@pytest.mark.parametrize("second_prefix", ["board_post:", "review_request:", "insight_trigger:"])
def test_same_post_refused_under_either_prefix_on_either_side(env, first_prefix,
                                                              second_prefix):
    _seed(env, [_goal_row(origin=first_prefix + POST)])
    check = _pending_queue(env, _proposal(origin=second_prefix + POST))
    assert check["passed"] is False, check["reason"]
    assert check["matches"][0]["goal_id"] == FIRST_ID


def test_control_other_shared_provenance_keys_still_pass_with_an_advisory(env):
    """The same fixture with a directive or alert key in place of the post id
    passes: g-115-6334 still holds for them, so the block above comes from the
    post-id rule and from nothing else in the fixture."""
    for origin in ("user_directed:post-id-twin-control", "alert-email:post-id-twin-control"):
        env["world"].joinpath("aspirations.jsonl").unlink(missing_ok=True)
        _seed(env, [_goal_row(origin=origin)])
        check = _pending_queue(env, _proposal(origin=origin))
        assert check["passed"] is True, (origin, check["reason"])
        assert any(a.get("origin_only_no_cosignal") for a in check["advisories"]), origin


def test_the_block_needs_no_co_signal_and_overrides_the_strategy_1_demotion(env):
    """Strategy 1 alone demotes this pair to an advisory; the post-id rule blocks
    it and the twin is listed once, not once per rule."""
    _seed(env, [_goal_row()])
    check = _pending_queue(env, _proposal())
    assert check["passed"] is False
    assert len(check["matches"]) == 1
    assert not any(a.get("origin_only_no_cosignal") for a in check["advisories"])


@pytest.mark.parametrize("status,label", [("pending", "origin_signal"),
                                          ("completed", "origin_signal_completed")])
@pytest.mark.parametrize("names_task", [None, "rename the lifecycle rule"])
def test_a_twin_strategy_1_already_blocks_keeps_its_own_label(env, status, label, names_task):
    """The rule supplements Strategy 1. A twin that shares a work target is blocked
    by the older, more specific rule (origin_signal_completed says the twin is DONE,
    g-115-3048), and a names_task does not lift that block: a shared work target on
    one post is real duplicate evidence, not a second task."""
    shared = "core/scripts/postidtwin-shared-target.py"
    _seed_fillers(env)
    _seed(env, [_goal_row(status=status, desc=f"Already handled in {shared}.")])
    extra = {} if names_task is None else {"names_task": names_task}
    check = _pending_queue(env, _proposal(desc=f"Rework {shared} again.", **extra))
    assert check["passed"] is False, check["reason"]
    assert _strategies(check) == {label}, check["matches"]
    assert "one post is one request" not in check["reason"]


def test_a_mixed_post_lists_each_twin_under_the_rule_that_caught_it(env):
    shared = "core/scripts/postidtwin-mixed-target.py"
    _seed_fillers(env)
    _seed(env, [_goal_row("g-9001-01", desc=f"Handled in {shared}."),
                _goal_row("g-9001-02", "Unrelated second goal", "No shared words at all.",
                          created_at="2099-01-01T00:00:02")])
    check = _pending_queue(env, _proposal(desc=f"Rework {shared} again."))
    by_goal = {m["goal_id"]: m["match_strategy"] for m in check["matches"]}
    assert by_goal == {"g-9001-01": "origin_signal", "g-9001-02": "post_id_twin"}


def test_names_task_naming_a_different_task_is_accepted_with_an_advisory(env):
    _seed(env, [_goal_row()])
    check = _pending_queue(env, _proposal(names_task="rename the lifecycle rule"))
    assert check["passed"] is True, check["reason"]
    named = [a for a in check["advisories"] if a.get("post_id_twin_named_task")]
    assert named and named[0]["goal_id"] == FIRST_ID
    assert named[0]["post_id_twin_named_task"] == "rename the lifecycle rule"


@pytest.mark.parametrize("names_task", [
    pytest.param("", id="empty"),
    pytest.param("   ", id="blank"),
    pytest.param(None, id="null"),
    pytest.param(["rename the lifecycle rule"], id="list-is-not-a-name"),
    pytest.param(FIRST_TITLE, id="equals-first-title"),
    pytest.param("  " + FIRST_TITLE.upper() + "  ", id="equals-first-title-case-and-space"),
])
def test_names_task_empty_or_equal_to_the_first_title_is_refused(env, names_task):
    _seed(env, [_goal_row()])
    check = _pending_queue(env, _proposal(names_task=names_task))
    assert check["passed"] is False, check["reason"]
    assert FIRST_ID in check["reason"]


def test_a_third_goal_cannot_reuse_the_second_goals_names_task(env):
    _seed(env, [_goal_row(),
                _goal_row("g-9001-02", "Rename the lifecycle rule", "d2",
                          created_at="2099-01-01T00:00:02",
                          names_task="rename the lifecycle rule")])
    reuse = _pending_queue(env, _proposal(names_task="Rename The Lifecycle Rule"))
    assert reuse["passed"] is False
    assert {m["goal_id"] for m in reuse["matches"]} == {FIRST_ID, "g-9001-02"}
    fresh = _pending_queue(env, _proposal(names_task="a task neither earlier goal names"))
    assert fresh["passed"] is True, fresh["reason"]


def test_the_reason_names_the_earliest_goal_not_the_first_listed_or_lowest_id(env):
    # The earlier goal is listed SECOND and carries the HIGHER id, so neither list
    # order nor id order can name it; only created_at can.
    _seed(env, [_goal_row("g-9001-03", "Later goal", "x", created_at="2099-01-01T09:00:00"),
                _goal_row("g-9001-09", "Earlier goal", "y", created_at="2099-01-01T01:00:00")])
    check = _pending_queue(env, _proposal())
    assert check["matches"][0]["goal_id"] == "g-9001-09"
    assert "g-9001-09" in check["reason"].split("and 1 more")[0]


def test_filing_the_same_goal_again_does_not_block_on_itself(env):
    """An idempotent re-file carries its own id; the scan skips it."""
    _seed(env, [_goal_row()])
    check = _pending_queue(env, _proposal(id=FIRST_ID))
    assert check["passed"] is True, check["reason"]


# ---------------------------------------------------------------------------
# 2. What the rule leaves alone
# ---------------------------------------------------------------------------

def test_a_different_message_id_is_not_refused(env):
    _seed(env, [_goal_row()])
    check = _pending_queue(env, _proposal(origin=f"board_post:{OTHER_POST}"))
    assert check["passed"] is True, check["reason"]


def test_a_post_id_that_only_prefixes_another_is_not_refused(env):
    _seed(env, [_goal_row(origin=f"board_post:{POST}-b")])
    check = _pending_queue(env, _proposal())
    assert check["passed"] is True, check["reason"]


@pytest.mark.parametrize("origin", [
    pytest.param("decomposition:g-9000-01", id="decomposition-sibling"),
    pytest.param("parent_aspiration:asp-9001", id="parent-aspiration-sibling"),
    pytest.param("user_directive", id="bare-tag"),
    pytest.param(f"investigate:{POST}", id="non-post-prefix-with-the-same-string"),
])
def test_siblings_bare_tags_and_non_post_origins_are_not_refused(env, origin):
    _seed(env, [_goal_row(origin=origin)])
    check = _pending_queue(env, _proposal(origin=origin))
    assert check["passed"] is True, (origin, check["reason"])
    assert "post_id_twin" not in _strategies(check)


def test_a_non_post_origin_still_reads_only_the_three_statuses_it_always_did(env):
    """A skipped goal with the same non-post origin was never a match; the
    all-status scan is switched on only for a board_post:/insight_trigger: proposal."""
    _seed(env, [_goal_row(origin="investigate:post-id-twin-skip", status="skipped")])
    check = _pending_queue(env, _proposal(origin="investigate:post-id-twin-skip"))
    assert check["passed"] is True, check["reason"]


def test_the_structural_check_still_blocks_the_same_ask_through_another_origin(env):
    """Outcome 2: a different origin shares no post id, so only the structural
    check can catch it, and it still does."""
    synthetic = "core/scripts/postidtwin-synthetic-probe.py"
    _seed_fillers(env)
    _seed(env, [_goal_row(
        "g-9001-05", f"Investigate: postidtwin work in {synthetic}",
        f"Existing pending goal references {synthetic} and cache layering.",
        origin=f"board_post:{POST}")])
    check = _pending_queue(env, _proposal(
        origin="investigate:post-id-twin-other-origin",
        title=f"Investigate: new work touching {synthetic}",
        desc=f"Refactor {synthetic} cache handling with attention to postidtwin."))
    assert check["passed"] is False, check["reason"]
    assert "structural_overlap" in _strategies(check)
    assert "post_id_twin" not in _strategies(check)


def test_the_completed_maintain_carve_out_keeps_its_own_exact_matching(env):
    """A completed Maintain record returns before the post-id rule: a skipped twin
    is not a match for it, a pending twin on the same origin is (its own rule)."""
    maintain = _proposal(title="Maintain: tidy the receipt notes", status="completed")
    _seed(env, [_goal_row(status="skipped")])
    assert _pending_queue(env, maintain)["passed"] is True
    env["world"].joinpath("aspirations.jsonl").unlink()
    _seed(env, [_goal_row(status="pending")])
    blocked = _pending_queue(env, maintain)
    assert blocked["passed"] is False
    assert "post_id_twin" not in _strategies(blocked)


# ---------------------------------------------------------------------------
# 3. insight-trigger-sweep keeps filing and skipping as now
# ---------------------------------------------------------------------------

def _load_sweep():
    spec = importlib.util.spec_from_file_location(
        "its_post_id_twin_under_test", CORE_SCRIPTS / "insight-trigger-sweep.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["its_post_id_twin_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_id_notion_matches_the_sweeps_converted_id_regex():
    sweep = _load_sweep()
    for prefix in _POST_ID_ORIGIN_PREFIXES:
        assert prefix in ALLOWED_PREFIXES, f"{prefix} must stay a sanctioned origin prefix"
        for ident in (POST, "msg-1", "msg-2-x_y.z"):
            m = sweep._CONVERTED_ID_RE.search(f'"origin_signal": "{prefix}{ident}"')
            assert m and m.group(1) == ident
            assert _post_id_of(prefix + ident) == ident
            assert _post_id_of("  " + prefix + ident + "  ") == ident
    for other in ("investigate:msg-1", "user_directive", "", None, "board_post:"):
        assert _post_id_of(other) == ""
        assert not sweep._CONVERTED_ID_RE.search(f'"origin_signal": "{other}"') \
            or other == "board_post:"


def test_the_sweeps_override_all_still_clears_the_gate_and_is_audited(env):
    """The sweep dedups by message id upstream and files with an override-all
    justification that names no goal id; that justification clears a twin, as it
    clears any other match, so the sweep's filing path is unchanged."""
    _seed(env, [_goal_row(origin=f"insight_trigger:{POST}")])
    goal = _proposal(origin=f"insight_trigger:{POST}", title="Investigate: " + NEW_TITLE)
    justification = (f"insight-trigger conversion (sweep): {POST} from peer "
                     "(msg-id dedup'd; source post is the investigation artifact)")
    result = evaluate(goal, override_duplication=justification, agent_name="zulu",
                      world_dir=env["world"], project_root=env["repo"])
    assert result["would_block"] is False
    assert result["failing_count"] == 1
    assert result["override_logged_to"], "the override must land in the audit ledger"


def test_a_goal_the_sweep_has_not_converted_files_clean(env):
    _seed(env, [_goal_row(origin=f"insight_trigger:{OTHER_POST}")])
    goal = _proposal(origin=f"insight_trigger:{POST}", title="Investigate: " + NEW_TITLE)
    result = evaluate(goal, agent_name="zulu", world_dir=env["world"],
                      project_root=env["repo"])
    assert result["would_block"] is False, result["reason"]


# ---------------------------------------------------------------------------
# 4. Whole-gate behaviour: reason, remedy, override scope
# ---------------------------------------------------------------------------

def test_evaluate_refuses_names_the_first_goal_and_classifies_the_remedy(env):
    _seed(env, [_goal_row()])
    goal = _proposal(title="Investigate: " + NEW_TITLE)
    result = evaluate(goal, agent_name="zulu", world_dir=env["world"],
                      project_root=env["repo"])
    assert result["would_block"] is True
    assert FIRST_ID in result["reason"] and "names_task" in result["reason"]
    assert result["remedy"]["shape"] == "identifier-overlap"
    assert "post_id_twin" in result["remedy"]["signals"]["match_strategies"]


def test_evaluate_accepts_a_goal_that_names_its_task(env):
    _seed(env, [_goal_row()])
    goal = _proposal(title="Investigate: " + NEW_TITLE, names_task="rename the lifecycle rule")
    result = evaluate(goal, agent_name="zulu", world_dir=env["world"],
                      project_root=env["repo"])
    assert result["would_block"] is False, result["reason"]


def test_a_scoped_override_must_name_every_twin(env):
    _seed(env, [_goal_row(), _goal_row("g-9001-02", "Second", "d", created_at="2099-01-01T00:00:02")])
    goal = _proposal(title="Investigate: " + NEW_TITLE)
    kw = dict(agent_name="zulu", world_dir=env["world"], project_root=env["repo"])
    both = evaluate(goal, override_duplication=f"distinct from {FIRST_ID} and g-9001-02", **kw)
    assert both["would_block"] is False
    one = evaluate(goal, override_duplication=f"distinct from {FIRST_ID}", **kw)
    assert one["would_block"] is True
    assert one["override_scope"]["blocks"] is True
    none = evaluate(goal, override_duplication="reviewed, distinct work", **kw)
    assert none["would_block"] is False


# ---------------------------------------------------------------------------
# 5. A copy+tombstone move must not double or mislead the match
# ---------------------------------------------------------------------------

def _twin(goal_id, status, created_at="2099-01-01T00:00:01", moved_as="", names_task="",
          title=FIRST_TITLE):
    return {"source": "world", "asp_id": "asp-9001", "goal_id": goal_id, "title": title,
            "status": status, "origin_signal": f"board_post:{POST}",
            "created_at": created_at, "filed_by": "peer", "names_task": names_task,
            "moved_as": moved_as}


def test_a_same_key_tombstone_collapses_into_the_live_row():
    matches, _adv, reason = _post_id_twin_verdict(
        _proposal(), [_twin(FIRST_ID, "superseded"), _twin(FIRST_ID, "pending")])
    assert [m["goal_id"] for m in matches] == [FIRST_ID]
    assert matches[0]["status"] == "pending"
    assert "(pending," in reason


def test_a_moved_pointer_is_dropped_when_its_live_copy_is_present():
    matches, _adv, reason = _post_id_twin_verdict(
        _proposal(), [_twin("g-9001-01", "superseded", moved_as="g-9378-02"),
                      _twin("g-9378-02", "pending", created_at="2099-01-01T00:00:09")])
    assert [m["goal_id"] for m in matches] == ["g-9378-02"]
    assert "g-9378-02" in reason and "g-9001-01" not in reason


def test_a_lone_moved_pointer_still_blocks_when_its_target_left_the_store():
    matches, _adv, _reason = _post_id_twin_verdict(
        _proposal(), [_twin("g-9001-01", "superseded", moved_as="g-9999-99")])
    assert [m["goal_id"] for m in matches] == ["g-9001-01"]


def test_no_twins_means_no_verdict():
    assert _post_id_twin_verdict(_proposal(), []) == ([], [], "")


def test_names_task_is_a_registered_goal_field():
    """The add endpoint refuses an unregistered field before the duplication gate
    runs, so the escape is unusable unless the allowlist carries it."""
    assert _goal_fields.is_known("names_task")
    assert "names_task" not in _goal_fields.GOAL_STRAY_FIELDS
