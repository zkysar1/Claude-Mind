"""Daemon endpoint -> gate wiring tests (PR 7b).

These verify the daemon CALLS each gate with the right inputs and HONORS its
verdict. They do NOT re-test the gate logic — that lives in core/tests/gates/.

We monkeypatch the gate references bound at module load in
mind_api.src.endpoints.aspirations_write so we can deterministically force
block/pass/override outcomes regardless of repo state or filesystem fixtures
(which can't easily simulate dirty git, partner in_flight claims, or
agent-provisionable capability matches).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _post(port: int, path: str, query: dict, body: bytes,
          *, agent: str = "alpha", headers: dict | None = None,
          timeout: float = 5):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}" if qs else f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


@pytest.fixture
def aspirations_write_module():
    """Direct handle to the daemon's aspirations_write module so we can
    monkeypatch the gate references bound at import time."""
    from mind_api.src.endpoints import aspirations_write
    return aspirations_write


def _add_goal(port, goal, **kwargs):
    return _post(port, "/v1/aspirations/add-goal",
                 {"asp_id": "asp-001", "source": "world"},
                 json.dumps(goal).encode("utf-8"), **kwargs)


def _update_goal(port, goal_id, field, value, **kwargs):
    return _post(port, "/v1/aspirations/update-goal",
                 {"id": goal_id, "field": field, "source": "world"},
                 json.dumps(value).encode("utf-8"), **kwargs)


# ---------------------------------------------------------------------------
# origin-signal gate
# ---------------------------------------------------------------------------

def test_origin_signal_blocks_when_agent_lacks_signal(running_daemon):
    """Agent-sourced goal without origin_signal must be blocked. Uses the
    REAL gate (no monkeypatch) so we verify import + invocation, not just
    the daemon's plumbing."""
    _, port = running_daemon
    goal = {"title": "Missing signal", "status": "pending"}
    code, body = _add_goal(port, goal, agent="alpha")
    assert code == 400
    err = json.loads(body)
    assert err["error"] == "origin_signal_blocked"
    assert err["gate"] == "origin-signal-gate"
    assert err["gate_output"]["would_block"] is True


def test_origin_signal_pass_with_valid_signal(running_daemon):
    """user_directive is a canonical valid signal — must pass."""
    _, port = running_daemon
    goal = {"title": "With signal", "status": "pending",
            "origin_signal": "user_directive"}
    code, body = _add_goal(port, goal, agent="alpha")
    assert code == 200
    assert json.loads(body)["ok"] is True


def test_origin_signal_override_header(running_daemon):
    """X-Mind-Override-Signal bypasses the block and writes to the audit
    log (audit-log assertion is out of scope — the gate's own tests cover
    it). Verified here: 200 response despite missing signal."""
    _, port = running_daemon
    goal = {"title": "Override path", "status": "pending"}
    code, body = _add_goal(
        port, goal,
        headers={"X-Mind-Override-Signal": "explicit justification"},
    )
    assert code == 200
    assert json.loads(body)["ok"] is True


def test_origin_signal_auto_derive_unblock_prefix(running_daemon):
    """Title 'Unblock: X' triggers Layer-D auto-derive. Goal must land with
    its origin_signal patched to 'unblock:<slug>' (gate-computed)."""
    project_root, port = running_daemon
    goal = {"title": "Unblock: efs reconnect", "status": "pending"}
    code, body = _add_goal(port, goal, agent="alpha")
    assert code == 200

    # Verify the persisted record was patched
    live = project_root / "world" / "aspirations.jsonl"
    items = [json.loads(l) for l in live.read_text(encoding="utf-8").splitlines() if l.strip()]
    new_goal = next(g for asp in items if asp["id"] == "asp-001"
                    for g in asp["goals"] if g["title"] == "Unblock: efs reconnect")
    sig = new_goal.get("origin_signal", "")
    assert sig.startswith("unblock:"), f"expected auto-derived unblock signal, got {sig!r}"


# ---------------------------------------------------------------------------
# goal-duplication gate
# ---------------------------------------------------------------------------

def test_goal_duplication_blocks_when_gate_says_block(running_daemon,
                                                     aspirations_write_module,
                                                     monkeypatch):
    """Force the goal-duplication gate to return would_block=True and verify
    the daemon honors it. Doesn't test gate's own decision logic — that's
    in core/tests/gates/test_goal_duplication_gate.py."""
    _, port = running_daemon

    fake = {"would_block": True,
            "blocking_checks": [{"check": "test", "reason": "synthetic"}],
            "passing_checks": []}
    monkeypatch.setattr(aspirations_write_module,
                        "_goal_duplication_eval",
                        lambda *a, **kw: fake)

    goal = {"title": "Should be blocked", "status": "pending",
            "origin_signal": "user_directive"}
    code, body = _add_goal(port, goal, agent="alpha")
    assert code == 400
    err = json.loads(body)
    assert err["error"] == "goal_duplication_blocked"
    assert err["gate"] == "goal-duplication-gate"
    assert err["gate_output"] == fake


def test_goal_duplication_override_header_forwarded(running_daemon,
                                                   aspirations_write_module,
                                                   monkeypatch):
    """X-Mind-Override-Duplication value must be forwarded to the gate as
    override_duplication kwarg. We capture the call and assert."""
    _, port = running_daemon
    captured = {}

    def _capture(goal, **kw):
        captured.update(kw)
        return {"would_block": False, "blocking_checks": [], "passing_checks": []}

    monkeypatch.setattr(aspirations_write_module,
                        "_goal_duplication_eval",
                        _capture)

    goal = {"title": "Override goal", "status": "pending",
            "origin_signal": "user_directive"}
    code, _ = _add_goal(
        port, goal,
        headers={"X-Mind-Override-Duplication": "intentional overlap"},
    )
    assert code == 200
    assert captured.get("override_duplication") == "intentional overlap"


# ---------------------------------------------------------------------------
# uncommitted-work gate (update-goal status -> completed)
# ---------------------------------------------------------------------------

def _seed_goal(port):
    """Seed a goal we can update in update_goal tests."""
    goal = {"id": "g-001-50", "title": "Seed",
            "status": "pending", "origin_signal": "user_directive"}
    code, _ = _add_goal(port, goal, agent="alpha")
    assert code == 200


def test_uncommitted_work_only_fires_on_completed(running_daemon,
                                                  aspirations_write_module,
                                                  monkeypatch):
    """Setting status to in-progress (not completed) must NOT call the
    uncommitted-work gate."""
    _, port = running_daemon
    _seed_goal(port)

    called = {"n": 0}

    def _track(*a, **kw):
        called["n"] += 1
        return {"would_block": False, "dirty_framework_files": []}

    monkeypatch.setattr(aspirations_write_module,
                        "_uncommitted_work_eval", _track)

    code, _ = _update_goal(port, "g-001-50", "status", "in-progress")
    assert code == 200
    assert called["n"] == 0, "uncommitted gate must not fire for non-completed transitions"


def test_uncommitted_work_blocks_completed_when_dirty(running_daemon,
                                                     aspirations_write_module,
                                                     monkeypatch):
    """Force the gate to report dirty files; daemon must return 400 with
    gate_output."""
    _, port = running_daemon
    _seed_goal(port)

    fake = {"would_block": True,
            "dirty_framework_files": ["core/scripts/foo.py"],
            "repo_path": "/x", "goal_id": "g-001-50",
            "override_applied": None}
    monkeypatch.setattr(aspirations_write_module,
                        "_uncommitted_work_eval",
                        lambda **kw: fake)

    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 400
    err = json.loads(body)
    assert err["error"] == "uncommitted_work_blocked"
    assert err["gate"] == "uncommitted-work-gate"
    assert err["gate_output"] == fake


def test_uncommitted_work_refusal_leads_with_verdict_and_counts_the_census(
        running_daemon, aspirations_write_module, monkeypatch):
    """: the caller reads a summary, not evaluate()'s census. Each
    blocking commit once, the stale lists as counts, and the verdict first."""
    _, port = running_daemon
    _seed_goal(port)
    sha = "a434fa57de3c09e1b2f4d5a6b7c8d9e0f1a2b3c4"
    stale = [f"{i:040x}" for i in range(40)]
    fake = {"would_block": True, "dirty_framework_files": [],
            "repo_path": "/x", "goal_id": "g-001-50", "override_applied": None,
            "stranded_would_block": True,
            "stranded_repos": [{"repo": f"/nonexistent/r{i}",
                                "default_ref": "origin/dev", "dirty_tracked": [],
                                "stranded_commits": [sha],
                                "stale_stranded_commits": stale[i * 20:i * 20 + 20]}
                               for i in range(2)]}
    monkeypatch.setattr(aspirations_write_module, "_uncommitted_work_eval",
                        lambda **kw: fake)

    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 400, body
    err = json.loads(body)
    assert list(err)[:3] == ["error", "gate", "verdict"]
    assert err["verdict"].startswith("REFUSED: g-001-50 status was NOT changed.")
    assert body.count(sha[:10]) == 1
    assert not any(s in body for s in stale)
    assert err["not_blocking"]["stale_stranded_commits"] == 40
    assert "stranded_repos" not in err["gate_output"]


def test_uncommitted_work_refusal_that_fails_to_build_still_refuses(
        running_daemon, aspirations_write_module, monkeypatch):
    """guard-3803: a failure while COMPOSING the deny must not become an
    approval. The mutation raises inside the builder; the close stays refused
    and the raw payload is returned instead."""
    _, port = running_daemon
    _seed_goal(port)
    fake = {"would_block": True,
            "dirty_framework_files": ["core/scripts/foo.py"],
            "repo_path": "/x", "goal_id": "g-001-50",
            "override_applied": None}
    monkeypatch.setattr(aspirations_write_module, "_uncommitted_work_eval",
                        lambda **kw: fake)

    def _boom(goal_id, result):
        raise RuntimeError("summary builder broke")

    monkeypatch.setattr(aspirations_write_module, "_uncommitted_work_refusal", _boom)

    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 400, f"a broken summary turned the refusal into {code}: {body}"
    err = json.loads(body)
    assert err["error"] == "uncommitted_work_blocked"
    assert err["gate_output"] == fake
    assert err["summary_error"] == "RuntimeError: summary builder broke"


def test_uncommitted_work_override_header_forwarded(running_daemon,
                                                   aspirations_write_module,
                                                   monkeypatch):
    """X-Mind-Override-Uncommitted must reach the gate as override kwarg."""
    _, port = running_daemon
    _seed_goal(port)
    captured = {}

    def _capture(**kw):
        captured.update(kw)
        return {"would_block": False, "dirty_framework_files": []}

    monkeypatch.setattr(aspirations_write_module,
                        "_uncommitted_work_eval", _capture)

    code, _ = _update_goal(
        port, "g-001-50", "status", "completed",
        headers={"X-Mind-Override-Uncommitted": "partner mid-flight"},
    )
    assert code == 200
    assert captured.get("override") == "partner mid-flight"


def test_a_refusal_on_a_slow_scan_reaches_the_caller_inside_its_ceiling(
        running_daemon, aspirations_write_module, monkeypatch, tmp_path):
    """: the cross-repo scan ran past the client's 90 s ceiling, so
    the caller read "WRITE OUTCOME UNKNOWN" and the daemon's 400 went to a closed
    socket (BrokenPipe in the access log). Through the REAL gate and refusal
    builder, with the ceiling scaled down: 40 checkouts at 0.3 s is a 12 s scan
    against a 6 s client, and the budget is moved to 1 s. The refusal must
    arrive inside the ceiling and say the census was cut short. With the bound
    removed this request times out in the client, which is the UNKNOWN."""
    import importlib
    uw = importlib.import_module(
        aspirations_write_module._uncommitted_work_eval.__module__)
    _, port = running_daemon
    _seed_goal(port)
    roots = [tmp_path / f"product-{i:02d}" for i in range(40)]

    def _probe(repo, fresh_hours, goal_id="", world_dir=None, *a, **kw):
        time.sleep(0.3)
        return {"repo": str(repo), "default_ref": "refs/remotes/origin/main",
                "dirty_tracked": ["app.py"] if repo == roots[0] else [],
                "stale_dirty_tracked": [],
                "stranded_commits": [], "stale_stranded_commits": ["a" * 40],
                "unattributed_unmerged": [], "content_free_stranded_commits": [],
                "landed_stranded_commits": [], "landed_via": {},
                "refspec_complete": True}

    monkeypatch.setattr(uw, "_delivery_repo_roots", lambda world_dir: roots)
    monkeypatch.setattr(uw, "_check_one_repo", _probe)
    monkeypatch.setattr(uw, "SCAN_BUDGET_S", 1.0)

    t0 = time.monotonic()
    code, body = _update_goal(port, "g-001-50", "status", "completed", timeout=6)
    elapsed = time.monotonic() - t0
    assert code == 400, body
    assert elapsed < 6, f"the refusal took {elapsed:.1f}s against a 6 s ceiling"
    err = json.loads(body)
    assert err["error"] == "uncommitted_work_blocked"
    assert "stopped at its 1.0s budget" in err["verdict"], err["verdict"]
    assert err["blocking"]["dirty_tracked"] == {str(roots[0]): ["app.py"]}


# ---------------------------------------------------------------------------
# completion-artifact gate (update-goal status -> completed)
# ---------------------------------------------------------------------------

def test_completion_artifact_only_fires_on_completed(running_daemon,
                                                    aspirations_write_module,
                                                    monkeypatch):
    """Setting status to in-progress must NOT call the artifact gate."""
    _, port = running_daemon
    _seed_goal(port)
    called = {"n": 0}

    def _track(**kw):
        called["n"] += 1
        return {"would_block": False, "missing_artifacts": [],
                "near_misses": {}, "checked_paths": 0,
                "goal_id": kw.get("goal_id"), "override_applied": None,
                "skipped_reason": None}

    monkeypatch.setattr(aspirations_write_module,
                        "_completion_artifact_eval", _track)

    code, _ = _update_goal(port, "g-001-50", "status", "in-progress")
    assert code == 200
    assert called["n"] == 0, "artifact gate must not fire for non-completed transitions"


def test_completion_artifact_blocks_when_missing(running_daemon,
                                                 aspirations_write_module,
                                                 monkeypatch):
    """Force the artifact gate to report would_block; daemon must return 400."""
    _, port = running_daemon
    _seed_goal(port)
    # Force uncommitted-work gate to pass — it runs before us.
    monkeypatch.setattr(aspirations_write_module,
                        "_uncommitted_work_eval",
                        lambda **kw: {"would_block": False,
                                       "dirty_framework_files": []})
    fake = {"would_block": True,
            "missing_artifacts": ["core/scripts/missing.sh"],
            "near_misses": {}, "checked_paths": 1,
            "goal_id": "g-001-50", "override_applied": None,
            "skipped_reason": None}
    monkeypatch.setattr(aspirations_write_module,
                        "_completion_artifact_eval",
                        lambda **kw: fake)

    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 400
    err = json.loads(body)
    assert err["error"] == "missing_artifact_blocked"
    assert err["gate"] == "completion-artifact-gate"
    assert err["gate_output"] == fake


def test_completion_artifact_override_header_forwarded(running_daemon,
                                                      aspirations_write_module,
                                                      monkeypatch):
    """X-Mind-Override-Missing-Artifact reaches the gate as override kwarg."""
    _, port = running_daemon
    _seed_goal(port)
    monkeypatch.setattr(aspirations_write_module,
                        "_uncommitted_work_eval",
                        lambda **kw: {"would_block": False,
                                       "dirty_framework_files": []})
    captured = {}

    def _capture(**kw):
        captured.update(kw)
        return {"would_block": False, "missing_artifacts": [],
                "near_misses": {}, "checked_paths": 0,
                "goal_id": kw.get("goal_id"),
                "override_applied": kw.get("override"),
                "skipped_reason": None}

    monkeypatch.setattr(aspirations_write_module,
                        "_completion_artifact_eval", _capture)

    code, _ = _update_goal(
        port, "g-001-50", "status", "completed",
        headers={"X-Mind-Override-Missing-Artifact": "path was renamed"},
    )
    assert code == 200
    assert captured.get("override") == "path was renamed"


# ---------------------------------------------------------------------------
# capability gate (update-goal defer_reason -> non-empty)
# ---------------------------------------------------------------------------

def test_capability_only_fires_on_nonempty_defer_reason(running_daemon,
                                                       aspirations_write_module,
                                                       monkeypatch):
    """defer_reason updates with empty/null value must NOT call the
    capability gate (clearing a defer is always allowed)."""
    _, port = running_daemon
    _seed_goal(port)
    called = {"n": 0}

    def _track(*a, **kw):
        called["n"] += 1
        return {"would_block": False, "reason": "noop"}

    monkeypatch.setattr(aspirations_write_module,
                        "_capability_eval", _track)

    # Set to empty string and to null — both should bypass the gate
    for value in ("", None):
        code, _ = _update_goal(port, "g-001-50", "defer_reason", value)
        assert code == 200, f"clearing defer_reason ({value!r}) should pass"
    assert called["n"] == 0


def test_capability_blocks_when_gate_says_block(running_daemon,
                                                aspirations_write_module,
                                                monkeypatch):
    """Force capability gate to block. Daemon must return 400 with the
    full gate_output (including unblock_suggested if present)."""
    _, port = running_daemon
    _seed_goal(port)

    fake = {
        "would_block": True,
        "matched_capability": {"keyword": "deploy", "skill": "deploy-runtime"},
        "reason": "deploy is agent-provisionable",
        "unblock_suggested": True,
        "unblock_title": "Unblock: deploy for g-001-50",
    }
    monkeypatch.setattr(aspirations_write_module,
                        "_capability_eval", lambda *a, **kw: fake)

    code, body = _update_goal(
        port, "g-001-50", "defer_reason",
        "blocked on user-initiated deploy",
    )
    assert code == 400
    err = json.loads(body)
    assert err["error"] == "capability_blocked"
    assert err["gate"] == "capability-gate"
    assert err["gate_output"] == fake


def test_capability_force_defer_header_forwarded(running_daemon,
                                                 aspirations_write_module,
                                                 monkeypatch):
    """X-Mind-Force-Defer reaches the gate as override_agent_match.

    PR 7e/3 added a separate blocker_ref requirement gate that fires
    after the capability gate. This test focuses on the capability
    gate's header-forwarding contract, so we also pass
    X-Mind-Force-Unstructured-Defer to bypass the downstream gate.
    Without it the request would 400 on blocker_ref_required and the
    capability-gate assertion below would never be reached."""
    _, port = running_daemon
    _seed_goal(port)
    captured = {}

    def _capture(failure_reason, **kw):
        captured["failure_reason"] = failure_reason
        captured.update(kw)
        return {"would_block": False, "reason": "override applied"}

    monkeypatch.setattr(aspirations_write_module,
                        "_capability_eval", _capture)

    code, _ = _update_goal(
        port, "g-001-50", "defer_reason",
        "blocked on user-initiated deploy",
        headers={
            "X-Mind-Force-Defer": "genuine human approval required",
            "X-Mind-Force-Unstructured-Defer": "test fixture - no real ref",
        },
    )
    assert code == 200
    assert captured.get("override_agent_match") == "genuine human approval required"
    assert captured.get("for_goal_id") == "g-001-50"
    assert captured.get("suggest_unblock") is True
    assert captured["failure_reason"] == "blocked on user-initiated deploy"


# ---------------------------------------------------------------------------
# Structured-prefix bypass (PR 7e/1) — capability gate must NOT fire on
# machine-written internal markers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("structured_defer", [
    "Circuit breaker: 3 consecutive failures",
    "circuit breaker: lowercase variant",
    "Circuit Breaker: titlecase drift",
    "precondition_unmet: g-001-01 status != pending",
    "blocked_on_dependency g-001-02",
])
def test_capability_skips_structured_defer_prefixes(running_daemon,
                                                   aspirations_write_module,
                                                   monkeypatch,
                                                   structured_defer):
    """Structured-prefix defers must bypass the capability gate. Without
    this, keyword scans collide with forged skill names (rb-246 pattern)
    and the framework's own protective mechanisms get blocked."""
    _, port = running_daemon
    _seed_goal(port)
    called = {"n": 0}

    def _track(*a, **kw):
        called["n"] += 1
        return {"would_block": True, "reason": "should not be invoked"}

    monkeypatch.setattr(aspirations_write_module,
                        "_capability_eval", _track)

    code, _ = _update_goal(port, "g-001-50", "defer_reason", structured_defer)
    assert code == 200, (
        f"structured defer {structured_defer!r} must pass without gate firing"
    )
    assert called["n"] == 0, (
        f"capability gate must NOT be invoked for structured prefix; "
        f"got {called['n']} invocation(s)"
    )


# ---------------------------------------------------------------------------
# residual-work gate (update-goal status -> completed,  Layer B/D)
# ---------------------------------------------------------------------------

def _pass_prior_completion_gates(aspirations_write_module, monkeypatch):
    """The uncommitted-work and completion-artifact gates run before the
    residual gate on the completed path — force both to pass so these tests
    exercise the residual gate alone (its own logic is covered in
    core/tests/gates/test_residual_work_gate.py)."""
    monkeypatch.setattr(
        aspirations_write_module, "_uncommitted_work_eval",
        lambda **kw: {"would_block": False, "dirty_framework_files": []})
    monkeypatch.setattr(
        aspirations_write_module, "_completion_artifact_eval",
        lambda **kw: {"would_block": False, "missing_artifacts": [],
                      "near_misses": {}, "checked_paths": 0,
                      "goal_id": kw.get("goal_id"),
                      "override_applied": None, "skipped_reason": None})


def test_residual_work_only_fires_on_completed(running_daemon,
                                               aspirations_write_module,
                                               monkeypatch):
    """Setting status to in-progress must NOT call the residual gate."""
    _, port = running_daemon
    _seed_goal(port)
    called = {"n": 0}

    def _track(**kw):
        called["n"] += 1
        return {"would_block": False, "matched_markers": []}

    monkeypatch.setattr(aspirations_write_module,
                        "_residual_work_eval", _track)

    code, _ = _update_goal(port, "g-001-50", "status", "in-progress")
    assert code == 200
    assert called["n"] == 0, "residual gate must not fire for non-completed transitions"


def test_residual_blocks_files_successor_then_citation_passes(
        running_daemon, aspirations_write_module, monkeypatch):
    """End-to-end Layer B + D against the REAL gate: a residual-marker
    outcome_note blocks the close AND files a successor atomically; a retry
    without citing dedups (no second successor); citing the filed id then
    passes accept path 1."""
    project_root, port = running_daemon
    _seed_goal(port)
    _pass_prior_completion_gates(aspirations_write_module, monkeypatch)

    code, _ = _update_goal(
        port, "g-001-50", "outcome_note",
        "Premises validated; verification criteria written. "
        "No product code was written this pass.")
    assert code == 200

    # First close attempt: 400 + successor filed under the same lock.
    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 400
    err = json.loads(body)
    assert err["error"] == "residual_work_blocked"
    assert err["gate"] == "residual-work-gate"
    assert "no_code_written" in err["gate_output"]["matched_markers"]
    filed_id = err["filed_successor_id"]
    assert filed_id, f"expected a filed successor, got: {err}"
    assert err["successor_filing_status"] == "filed"
    # The persisted carrier declares the clause that tripped the gate as its one
    # outcome, so its own close has a row to answer ().
    outcomes = _read_goal_field(project_root, filed_id, "verification")["outcomes"]
    assert len(outcomes) == 1 and "No product code was written" in outcomes[0], outcomes

    # Second attempt without citing: still 400, dedup skips a second filing.
    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 400
    err2 = json.loads(body)
    assert err2["filed_successor_id"] is None
    assert "idempotent skip" in err2["successor_filing_status"]
    assert filed_id in err2["successor_filing_status"]

    # Cite the filed carrier -> accept path 1 -> the close passes.
    code, _ = _update_goal(
        port, "g-001-50", "outcome_note",
        f"Premises validated; verification criteria written. No product "
        f"code was written this pass. Residual carried by {filed_id}.")
    assert code == 200
    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 200, f"citing the live successor must pass: {body}"


@pytest.mark.parametrize("note, status", [
    # A free-text follow-up files its successor parked: a candidate carrier
    # answers it ( item 2, 589897abb5).
    ("Premises validated; verification criteria written. "
     "No product code was written this pass.", "candidate"),
    # The same marker inside an OUTCOME row is the row's own claim, which only a
    # live carrier answers, so its successor files live. This arm is the control
    # for test_residual_candidate_carrier_names_promote_and_files_no_twin.
    ("OUTCOME 1: NOT MET \u2014 No product code was written this pass."
     "\n\nPremises validated.", "pending"),
], ids=["free-text", "outcome-row"])
def test_residual_successor_is_routed_like_a_filing(
        running_daemon, aspirations_write_module, monkeypatch, note, status):
    """The Layer-D successor passes the routing step an add-goal filing does
    (owner directive 2026-10-28): the intake route runs on it, and with
    residual: registered as a detector-lane origin it lands attributed
    (goal_source cycle-detector) instead of null. Its status follows where the
    marker sits (589897abb5), and the route keeps that status."""
    _, port = running_daemon
    _seed_goal(port)
    _pass_prior_completion_gates(aspirations_write_module, monkeypatch)
    routed = []
    real = aspirations_write_module._route_new_goal

    def _spy(ctx, goal, source):
        real(ctx, goal, source)
        routed.append(dict(goal))

    monkeypatch.setattr(aspirations_write_module, "_route_new_goal", _spy)
    code, _ = _update_goal(port, "g-001-50", "outcome_note", note)
    assert code == 200
    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 400
    err = json.loads(body)
    assert err["successor_filing_status"] == "filed"
    assert [g["id"] for g in routed] == [err["filed_successor_id"]]
    assert routed[0]["origin_signal"] == "residual:g-001-50"
    assert routed[0]["goal_source"] == "cycle-detector"
    assert routed[0]["status"] == status


def test_residual_override_header_passes(running_daemon,
                                         aspirations_write_module,
                                         monkeypatch):
    """X-Mind-Override-Residual lifts the block (real gate)."""
    _, port = running_daemon
    _seed_goal(port)
    _pass_prior_completion_gates(aspirations_write_module, monkeypatch)

    code, _ = _update_goal(
        port, "g-001-50", "outcome_note",
        "Spec only — the implementation phrase is quoted from the incident.")
    assert code == 200
    code, body = _update_goal(
        port, "g-001-50", "status", "completed",
        headers={"X-Mind-Override-Residual": "marker false-positive"})
    assert code == 200, body


def test_residual_clean_outcome_note_passes(running_daemon,
                                            aspirations_write_module,
                                            monkeypatch):
    """A fully-executed outcome_note sails through the real gate."""
    _, port = running_daemon
    _seed_goal(port)
    _pass_prior_completion_gates(aspirations_write_module, monkeypatch)

    code, _ = _update_goal(
        port, "g-001-50", "outcome_note",
        "Implemented, tested (36/36), committed as abc1234; suite green.")
    assert code == 200
    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 200, body


def _read_goal_field(project_root, goal_id, field):
    """Read one field of a goal from the LIVE world queue (the update-goal
    source these tests drive). Raises if the goal is absent — a silent None
    would make an outcome-1 assertion pass for the wrong reason."""
    live = project_root / "world" / "aspirations.jsonl"
    items = [json.loads(l) for l in live.read_text(
        encoding="utf-8").splitlines() if l.strip()]
    for asp in items:
        for g in asp.get("goals", []):
            if g.get("id") == goal_id:
                return g.get(field)
    raise AssertionError(f"{goal_id} not found in the live world queue")


def test_residual_refusal_does_not_persist_refused_companion(
        running_daemon, aspirations_write_module, monkeypatch):
    """: a residual-work REFUSAL must not persist the companion
    outcome_note it just refused. The g-358-36 RMW applies the companion
    before the gate (correct — the gate must evaluate the INCOMING note),
    but on would_block the Layer-D persist (`_atomic_write_jsonl`) commits
    the mutated `items` with the companion already applied, so the record
    lands carrying the very text the gate refused. The refusal then strands
    the agent: the retry has no pre-call note to revise against, and a later
    plain close is refused AGAIN for the persisted stale note (guard-3738
    carrier pollution — the refused note names undone work with no live
    carrier, forever).

    Outcomes pinned (all three must hold together):
      1. after the refusal the persisted record's outcome_note is the
         PRE-CALL value, not the refused companion — and the status flip
         was never committed; the successor IS filed (Layer D intact).
      2. a retry riding the SAME companion shape with a revised note citing
         the filed carrier passes and lands note + flip in one RMW.
      3. the refusal detail names the companion-note route
         (--outcome-note-file) so the caller knows where the note it passed
         actually went (nowhere — it is not on the record).
    """
    project_root, port = running_daemon
    _seed_goal(port)
    _pass_prior_completion_gates(aspirations_write_module, monkeypatch)

    prior_note = ("Premises validated; verification criteria written. No "
                  "product code was written this pass.")
    code, _ = _update_goal(port, "g-001-50", "outcome_note", prior_note)
    assert code == 200

    # The  shape: status write riding a companion outcome_note that
    # names undone work with no carrier — the gate's refusal case.
    refused_note = ("Implementation deferred to the next pass; no product "
                    "code was written this pass.")
    code, body = _update_goal(
        port, "g-001-50", "status",
        {"value": "completed", "outcome_note": refused_note})
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "residual_work_blocked", err
    filed_id = err["filed_successor_id"]
    assert filed_id, f"expected a filed successor, got: {err}"
    assert err["successor_filing_status"] == "filed"

    # outcome 1 — the record keeps the PRE-CALL note; the refused companion
    # did NOT land, and neither did the status flip.
    got_note = _read_goal_field(project_root, "g-001-50", "outcome_note")
    assert got_note == prior_note, (
        "the refused companion note persisted on the record it refused — "
        f"expected the pre-call note {prior_note!r}, got {got_note!r}")
    assert _read_goal_field(project_root, "g-001-50", "status") \
        == "pending", "the status flip of a REFUSED close was committed"

    # outcome 3 — the refusal names the companion route.
    assert "--outcome-note-file" in err["detail"], (
        "refusal detail must name the companion-note route "
        f"(--outcome-note-file): the caller cannot tell where the note it "
        f"passed went.\ndetail: {err['detail']}")

    # outcome 2 — retry with the same shape, revised note citing the filed
    # carrier: accept path 1 -> 200, note lands with the flip.
    revised_note = f"{refused_note} Residual carried by {filed_id}."
    code, body = _update_goal(
        port, "g-001-50", "status",
        {"value": "completed", "outcome_note": revised_note})
    assert code == 200, (
        f"retry citing the filed carrier must pass: {body}")
    assert _read_goal_field(project_root, "g-001-50", "status") \
        == "completed"
    assert _read_goal_field(project_root, "g-001-50", "outcome_note") \
        == revised_note


def test_residual_candidate_carrier_names_promote_and_files_no_twin(
        running_daemon, aspirations_write_module, monkeypatch):
    """ outcome 3, end to end against the REAL gate: the only cited
    carrier is a CANDIDATE (not live) and the marker sits inside an OUTCOME row,
    so the close stays refused, the refusal detail names the groom promote exit,
    and Layer D files NO twin of the candidate. A free-text marker no longer
    refuses here: a candidate carrier answers it since 589897abb5 (g-115-16777
    item 2), and test_residual_candidate_carrier_answers_a_free_text_marker
    below pins that end to end. The control is
    test_residual_successor_is_routed_like_a_filing[outcome-row]: the same row
    citing nothing files its successor."""
    project_root, port = running_daemon
    _seed_goal(port)
    _pass_prior_completion_gates(aspirations_write_module, monkeypatch)
    code, _ = _add_goal(port, {"id": "g-001-60", "title": "Idea: carrier",
                               "status": "candidate",
                               "origin_signal": "idea:g-001-50"},
                        agent="alpha")
    assert code == 200
    assert _read_goal_field(project_root, "g-001-60", "status") == "candidate"
    code, _ = _update_goal(
        port, "g-001-50", "outcome_note",
        "OUTCOME 1: NOT MET \u2014 No product code was written this pass. "
        "Residual carried by g-001-60.\n\nPremises validated.")
    assert code == 200

    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "residual_work_blocked"
    assert err["gate_output"]["marker_in_outcome_row"] is True
    assert err["gate_output"]["candidate_carriers"] == ["g-001-60"]
    assert err["filed_successor_id"] is None
    assert err["successor_filing_status"].startswith("no successor filed"), err
    assert ("groom-verdict.sh --goal g-001-60 --verdict promote --source world"
            in err["detail"]), err["detail"]

    live = project_root / "world" / "aspirations.jsonl"
    twins = [g["id"]
             for asp in (json.loads(l) for l in live.read_text(
                 encoding="utf-8").splitlines() if l.strip())
             for g in asp.get("goals", [])
             if g.get("origin_signal") == "residual:g-001-50"]
    assert twins == [], f"a twin of the candidate carrier was filed: {twins}"


def test_residual_candidate_carrier_answers_a_free_text_marker(
        running_daemon, aspirations_write_module, monkeypatch):
    """ item 2, end to end against the REAL gate: the note above with
    its marker in free text instead of an OUTCOME row is answered by the
    candidate carrier, which is parked for grooming, so the close passes. The
    daemon is the live path (guard-2323); the gate-level twin is
    core/tests/gates/test_residual_work_candidate_carrier.py."""
    project_root, port = running_daemon
    _seed_goal(port)
    _pass_prior_completion_gates(aspirations_write_module, monkeypatch)
    code, _ = _add_goal(port, {"id": "g-001-60", "title": "Idea: carrier",
                               "status": "candidate",
                               "origin_signal": "idea:g-001-50"},
                        agent="alpha")
    assert code == 200
    code, _ = _update_goal(
        port, "g-001-50", "outcome_note",
        "Premises validated; verification criteria written. No product code "
        "was written this pass. Residual carried by g-001-60.")
    assert code == 200

    code, body = _update_goal(port, "g-001-50", "status", "completed")
    assert code == 200, body
    assert _read_goal_field(project_root, "g-001-50", "status") == "completed"
    assert _read_goal_field(project_root, "g-001-60", "status") == "candidate"
