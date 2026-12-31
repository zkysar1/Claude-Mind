""": the three defer-family gates the daemon enforces write a gate-firings row.

defer-self-artifact (Layer 0b), defer-self-holder (Layer 0d) and precondition-self-artifact
(Layer 0e) were registered as uninstrumented, so a zero for any of them was unmeasured. The pure
gate modules stay pure (their docstrings promise no env reads and no paths), so update_goal logs
for them through _log_gate_verdict, labelled by what the gate DID. This file pins the label for
every verdict shape, then drives the three layers over HTTP and reads the row back from the tmp
project's own meta store. The script-side gates are in
core/scripts/tests/test_gate_firings_v1_instrumentation.py.

Pins mind_api/src/endpoints/aspirations_write.py against core/scripts/gates/defer_self_artifact.py
and core/scripts/gates/defer_self_holder.py. The file names are spelled out because the scoped
suite runner selects a test by them (a dotted package import is not a match).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from types import SimpleNamespace

import pytest

GID = "g-001-61"
NOTE = ("Fixes applied and committed (branch alpha/g-001-61-fix-reader, PR #1222 open, "
        "mergeable). Remaining: the merge after an independent read.")
OWN_WAIT = {"id": "pc-own-pr", "type": "pr_merged", "repo": "example-owner/example-repo", "pr": 1222}
OTHER_WAIT = dict(OWN_WAIT, id="pc-other-pr", pr=940)
WHY = {"X-Mind-Force-Defer": "the seat's batch lands it; no Body of this goal runs the merge"}
SELF_ARTIFACT_DEFER = "precondition_unmet: waiting for branch g-001-61-fix-reader, still open and unmerged."
# : the gate text a worker hand-back writes through worker-release.py, naming the goal's own
# branch as the state the defer awaits (the NOT_CHECKABLE suffix is that script's own).
AWAITED_LANDING_DEFER = ("precondition_unmet: PR for alpha/g-001-61-fix-reader exists and is merged to "
                         "origin/dev (not machine-checkable)")
HOLDER_DEFER = "precondition_unmet: waiting until the holder posts the cap"
BENIGN_DEFER = "precondition_unmet: waiting for the 2026-12-20 window to open"
UNCLAIMED = {"id": GID, "status": "pending", "claimed_by": None, "claimed_by_sid": None}
CLAIMED = {"id": GID, "status": "in-progress", "claimed_by": "alpha", "claimed_by_sid": "sid-1"}


@pytest.fixture(autouse=True)
def _allow_gate_log_under_pytest(monkeypatch):
    # _gate_log.log is a no-op under pytest unless this is set; the in-process daemon shares this
    # env and writes to the hermetic fixture's meta dir (the same escape test_closure_would_block_daemon uses).
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")


@pytest.fixture
def awm():
    from mind_api.src.endpoints import aspirations_write
    return aspirations_write


@pytest.fixture
def gates(awm):
    from gates.defer_self_artifact import evaluate as art, evaluate_precondition as wait
    from gates.defer_self_holder import evaluate as holder
    return SimpleNamespace(art=art, wait=wait, holder=holder)


def _rows(meta_dir, gate_id):
    import _gate_log
    out = []
    for path in _gate_log.firings_paths(meta_dir):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if r.get("gate_id") == gate_id:
                    out.append(r)
    return out


def _ctx(meta_dir, headers=None):
    return SimpleNamespace(paths=SimpleNamespace(meta=meta_dir, agent_name="alpha"),
                           headers={k.lower(): v for k, v in (headers or {}).items()})


# --- the label follows what the gate did, for every verdict shape --------------------------------

RECORD = {"progress_note": NOTE}
CASES = {
    "artifact refused": ("defer-self-artifact", lambda g: g.art(GID, SELF_ARTIFACT_DEFER), None, False, "block"),
    "artifact overridden": ("defer-self-artifact", lambda g: g.art(GID, SELF_ARTIFACT_DEFER), WHY, False, "override"),
    "artifact matched nothing": ("defer-self-artifact", lambda g: g.art(GID, BENIGN_DEFER), None, False, "noop"),
    "artifact empty text": ("defer-self-artifact", lambda g: g.art(GID, "  "), None, False, "declined_bad_input"),
    "artifact malformed goal id": ("defer-self-artifact", lambda g: g.art("not-a-goal", BENIGN_DEFER), None, False,
                                   "declined_bad_input"),
    "holder refused": ("defer-self-holder", lambda g: g.holder(GID, HOLDER_DEFER, goal_record=UNCLAIMED), None, False, "block"),
    "holder overridden": ("defer-self-holder", lambda g: g.holder(GID, HOLDER_DEFER, goal_record=UNCLAIMED), WHY, False,
                          "override"),
    "holder allowed by a live claimant": ("defer-self-holder", lambda g: g.holder(GID, HOLDER_DEFER, goal_record=CLAIMED),
                                          None, False, "pass"),
    "holder without the precondition prefix": ("defer-self-holder",
                                               lambda g: g.holder(GID, "waiting for the window", goal_record=UNCLAIMED),
                                               None, False, "noop"),
    "holder naming no holder": ("defer-self-holder", lambda g: g.holder(GID, BENIGN_DEFER, goal_record=UNCLAIMED),
                                None, False, "noop"),
    "holder with no goal record": ("defer-self-holder", lambda g: g.holder(GID, HOLDER_DEFER), None, False,
                                   "declined_bad_input"),
    "wait refused": ("precondition-self-artifact", lambda g: g.wait(GID, OWN_WAIT, goal_record=RECORD), None, True, "block"),
    "wait overridden": ("precondition-self-artifact", lambda g: g.wait(GID, OWN_WAIT, goal_record=RECORD), WHY, True,
                        "override"),
    "wait on another PR": ("precondition-self-artifact", lambda g: g.wait(GID, OTHER_WAIT, goal_record=RECORD), None, True,
                           "pass"),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_label_follows_what_the_gate_did(awm, gates, tmp_path, name):
    gate_id, make, headers, triggered, want = CASES[name]
    awm._log_gate_verdict(_ctx(tmp_path, headers), gate_id, make(gates), GID, "the defer text", triggered=triggered)
    [row] = _rows(tmp_path, gate_id)
    assert row["decision"] == want, name
    assert (row["caller"], row["agent"], row["extra"]["goal_id"]) == ("daemon:update_goal", "alpha", GID)
    if want == "override":
        assert row["override_reason"] == WHY["X-Mind-Force-Defer"]
    if want == "block":
        assert row["trigger_matched"]
    if want in ("noop", "pass") and "override_reason" in row:
        raise AssertionError("an allowed write carries no override reason")


def test_a_gate_that_could_not_run_is_a_fail_open_row_naming_the_fault(awm, tmp_path):
    awm._log_gate_verdict(_ctx(tmp_path), "defer-self-artifact", None, GID, "x", RuntimeError("boom"))
    [row] = _rows(tmp_path, "defer-self-artifact")
    assert (row["decision"], row["gate_error"]) == ("fail_open", "RuntimeError")


def test_a_gates_own_internal_failure_is_a_fail_open_row(awm, tmp_path):
    verdict = {"refuse": False, "skip_reason": "self-holder check failed internally; allowed"}
    awm._log_gate_verdict(_ctx(tmp_path), "defer-self-holder", verdict, GID, "x")
    [row] = _rows(tmp_path, "defer-self-holder")
    assert row["decision"] == "fail_open" and "failed internally" in row["gate_error"]


def test_the_helper_never_raises_on_a_context_it_cannot_use(awm):
    awm._log_gate_verdict(object(), "defer-self-artifact", {"refuse": True}, GID)


# --- the three layers over HTTP, through the daemon's own update_goal ------------------------------

def _post(port, path, query, body, *, headers=None, timeout=5):
    qs = urllib.parse.urlencode(query)
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}?{qs}", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _update_goal(port, field, value, headers=None):
    return _post(port, "/v1/aspirations/update-goal", {"id": GID, "field": field, "source": "world"},
                 json.dumps(value).encode("utf-8"), headers=headers)


def _verification(*waits):
    return {"outcomes": ["merged"], "checks": [], "preconditions": list(waits)}


@pytest.fixture
def goal(running_daemon):
    project_root, port = running_daemon
    code, _ = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                    json.dumps({"id": GID, "title": "Carrier", "status": "pending",
                                "origin_signal": "user_directive"}).encode("utf-8"))
    assert code == 200
    code, body = _update_goal(port, "progress_note", NOTE)
    assert code == 200, body
    return project_root, port


def test_layer_0b_leaves_a_block_row_and_then_an_override_row(goal):
    root, port = goal
    code, body = _update_goal(port, "defer_reason", SELF_ARTIFACT_DEFER)
    assert code == 400 and json.loads(body)["error"] == "defer_self_artifact", body
    [row] = _rows(root / "meta", "defer-self-artifact")
    assert (row["decision"], row["extra"]["goal_id"], row["agent"]) == ("block", GID, "alpha")
    assert GID in row["trigger_matched"]
    _update_goal(port, "defer_reason", SELF_ARTIFACT_DEFER, headers=WHY)
    got = _rows(root / "meta", "defer-self-artifact")
    assert [r["decision"] for r in got] == ["block", "override"]
    assert got[1]["override_reason"] == WHY["X-Mind-Force-Defer"]


def test_layer_0b_refuses_the_awaited_landing_a_worker_release_writes(goal):
    root, port = goal
    code, body = _update_goal(port, "defer_reason", AWAITED_LANDING_DEFER)
    assert code == 400 and json.loads(body)["error"] == "defer_self_artifact", body
    assert "states what is still awaited" in json.loads(body)["gate_output"]["reason"]
    [row] = _rows(root / "meta", "defer-self-artifact")
    assert (row["decision"], row["extra"]["goal_id"]) == ("block", GID)
    # the one override still admits it, with its reason on the row
    code, _ = _update_goal(port, "defer_reason", AWAITED_LANDING_DEFER, headers=WHY)
    assert code == 200
    assert [r["decision"] for r in _rows(root / "meta", "defer-self-artifact")] == ["block", "override"]


def test_layer_0d_leaves_a_block_row_and_layer_0b_its_noop_on_the_same_write(goal):
    root, port = goal
    code, body = _update_goal(port, "defer_reason", HOLDER_DEFER)
    assert code == 400 and json.loads(body)["error"] == "defer_self_holder", body
    [row] = _rows(root / "meta", "defer-self-holder")
    assert (row["decision"], row["trigger_matched"]) == ("block", "the holder")
    assert [r["decision"] for r in _rows(root / "meta", "defer-self-artifact")] == ["noop"]


def test_layer_0e_leaves_a_block_an_override_and_a_pass_row(goal):
    root, port = goal
    assert _update_goal(port, "verification", _verification(OWN_WAIT))[0] == 400
    assert _update_goal(port, "verification", _verification(OWN_WAIT), headers=WHY)[0] == 200
    # OWN_WAIT is stored now, so this write introduces only the other PR's wait. The daemon stored it with a
    # time limit that this block does not repeat ()
    assert _update_goal(port, "verification", _verification(OWN_WAIT, OTHER_WAIT))[0] == 200
    # nor does a limit of the writer's own make a new wait of a stored one
    assert _update_goal(port, "verification", _verification(
        dict(OWN_WAIT, net_at="2099-01-01T00:00:00"), OTHER_WAIT))[0] == 200
    got = _rows(root / "meta", "precondition-self-artifact")
    assert [r["decision"] for r in got] == ["block", "override", "pass"]
    assert got[0]["trigger_matched"] == "PR #1222" and got[1]["override_reason"] == WHY["X-Mind-Force-Defer"]


def _boom(*args, **kwargs):
    raise RuntimeError("boom")


def test_a_layer_0b_gate_that_raises_is_a_fail_open_row_and_the_write_goes_on(goal, monkeypatch):
    import gates.defer_self_artifact as art

    monkeypatch.setattr(art, "evaluate", _boom)
    root, port = goal
    code, body = _update_goal(port, "defer_reason", SELF_ARTIFACT_DEFER)
    assert not (code == 400 and json.loads(body).get("error") == "defer_self_artifact"), body
    [row] = _rows(root / "meta", "defer-self-artifact")
    assert (row["decision"], row["gate_error"]) == ("fail_open", "RuntimeError")


def test_a_layer_0d_gate_that_raises_is_a_fail_open_row_and_the_write_goes_on(goal, monkeypatch):
    import gates.defer_self_holder as holder

    monkeypatch.setattr(holder, "evaluate", _boom)
    root, port = goal
    code, body = _update_goal(port, "defer_reason", HOLDER_DEFER)
    assert not (code == 400 and json.loads(body).get("error") == "defer_self_holder"), body
    [row] = _rows(root / "meta", "defer-self-holder")
    assert (row["decision"], row["gate_error"]) == ("fail_open", "RuntimeError")


def test_a_layer_0e_gate_that_raises_is_a_fail_open_row_and_the_write_goes_on(goal, monkeypatch):
    import gates.defer_self_artifact as art

    monkeypatch.setattr(art, "evaluate_precondition", _boom)
    root, port = goal
    code, body = _update_goal(port, "verification", _verification(OWN_WAIT))
    assert code == 200, body
    [row] = _rows(root / "meta", "precondition-self-artifact")
    assert (row["decision"], row["gate_error"]) == ("fail_open", "RuntimeError")


def test_a_write_to_another_field_leaves_no_defer_family_row(goal):
    root, port = goal
    code, body = _update_goal(port, "progress_note", NOTE + " More.")
    assert code == 200, body
    for gate_id in ("defer-self-artifact", "defer-self-holder", "precondition-self-artifact"):
        assert _rows(root / "meta", gate_id) == [], gate_id
