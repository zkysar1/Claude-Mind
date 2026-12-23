""": a goal FILED with a defer_reason already set runs the update-path defer layer
set at add — the born-defer backdoor closed.

Before this change the add path ran no defer layers at all: defer_reason is an allowed field,
so a goal could be born deferred and skip every defer refusal the update path enforces
(guard-330's born-defer concern, add-path form). This file drives add-goal over HTTP through
the daemon against a hermetic project and pins three outcomes plus the wiring itself:

  1. a NARRATIVE born defer is refused (blocker_ref_required, Layer 2);
  2. a STRUCTURED born defer (the g-363-400 shape: precondition_unmet: + future
     deferred_until) is accepted and stored intact;
  3. X-Mind-Blocker-Ref lets a narrative born defer through with a persisted
     blocker_ref; X-Mind-Force-Defer alone does NOT (it bypasses only Layer 1);
  4. mutation proof: with the pipeline wiring stubbed out, the same payload is
     accepted — the refusal comes from the born-defer gates, not from anything
     else in the add path.

The file names are spelled out because the scoped suite runner selects a test by them.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import pytest

GID = "g-378-20"
GATE_BLOCKER = "blocker-ref-gate"
NARRATIVE = "waiting for the deploy window to open before proceeding"
STRUCTURED = ("precondition_unmet: PROD first run grades A and the grade post "
              "appears; recheck after 2099-01-05T08:00:00")
FUTURE_UNTIL = "2099-01-05T08:00:00"
VALID_REF = json.dumps({"type": "user_action", "external_id": "rfc-42-ack"})


@pytest.fixture(autouse=True)
def _allow_gate_log_under_pytest(monkeypatch):
    # _gate_log.log is a no-op under pytest unless this is set; the in-process daemon shares this
    # env and writes to the hermetic fixture's meta dir (as test_gate_firings_defer_family does).
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")


@pytest.fixture(autouse=True)
def cap_gate_passes(monkeypatch):
    # Same decoupling as test_runtime_update_goal_cascade.py: force the
    # capability gate (Layer 1) to a clean pass so the born-defer tests pin
    # LAYER 2 (blocker_ref) and the layer-order wiring, not forged-skill
    # keyword drift. The real capability interaction is pinned at the update
    # path (test_runtime_aspirations_gates.py) and via the mutation-proof
    # test below.
    from mind_api.src.endpoints import aspirations_write as aw
    monkeypatch.setattr(
        aw, "_capability_eval",
        lambda *a, **kw: {"would_block": False, "reason": "monkeypatched pass"},
    )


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


def _add(port, gid, title, *, extra=None, headers=None, asp_id="asp-001"):
    body = {"id": gid, "title": title, "status": "pending",
            "origin_signal": "user_directive"}
    body.update(extra or {})
    return _post(port, "/v1/aspirations/add-goal", {"asp_id": asp_id, "source": "world"},
                 json.dumps(body).encode("utf-8"), headers=headers)


def _goal(root, gid=GID):
    for line in (root / "world" / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals") or []:
                if g.get("id") == gid:
                    return g
    return None


# 1 — narrative born defer is refused (Layer 2: blocker_ref required).
def test_narrative_born_defer_is_refused(running_daemon):
    project_root, port = running_daemon
    code, body = _add(port, GID, "Born deferred narrative goal",
                      extra={"defer_reason": NARRATIVE})
    assert code == 400, body
    payload = json.loads(body)
    assert payload["error"] == "blocker_ref_required"
    assert payload["gate"] == GATE_BLOCKER
    # the refusal names the three escape routes the update path names
    assert "X-Mind-Blocker-Ref" in payload["reason"]
    assert "X-Mind-Force-Unstructured-Defer" in payload["reason"]
    # and the goal did NOT land
    assert _goal(project_root) is None


# 2 — structured born defer ( shape) is accepted, defer + clock intact.
def test_structured_born_defer_with_future_until_is_accepted(running_daemon):
    project_root, port = running_daemon
    code, body = _add(port, GID, "Born deferred structured goal",
                      extra={"defer_reason": STRUCTURED, "deferred_until": FUTURE_UNTIL})
    assert code == 200, body
    g = _goal(project_root)
    assert g is not None, "the born time gate must be stored"
    assert g["defer_reason"] == STRUCTURED
    assert g["deferred_until"] == FUTURE_UNTIL
    assert g["status"] == "pending"


# 3a — narrative born defer with a valid X-Mind-Blocker-Ref lands, ref persisted.
def test_narrative_born_defer_with_blocker_ref_is_accepted(running_daemon):
    project_root, port = running_daemon
    code, body = _add(port, GID, "Born deferred narrative goal with ref",
                      extra={"defer_reason": NARRATIVE},
                      headers={"X-Mind-Blocker-Ref": VALID_REF})
    assert code == 200, body
    g = _goal(project_root)
    assert g is not None
    assert g["defer_reason"] == NARRATIVE
    assert g.get("blocker_ref"), "the validated ref must persist alongside the defer"


# 3b — X-Mind-Force-Defer alone does NOT satisfy Layer 2 (same contract as update).
def test_force_defer_alone_does_not_bypass_blocker_ref(running_daemon):
    project_root, port = running_daemon
    code, body = _add(port, GID, "Born deferred narrative goal forced",
                      extra={"defer_reason": NARRATIVE},
                      headers={"X-Mind-Force-Defer": "audited: I know the rule"})
    assert code == 400, body
    assert json.loads(body)["error"] == "blocker_ref_required"
    assert _goal(project_root) is None


# 3c — the audited unstructured override lands (and is logged, not refused).
def test_force_unstructured_defer_is_accepted(running_daemon):
    project_root, port = running_daemon
    code, body = _add(port, GID, "Born deferred narrative goal unstructured",
                      extra={"defer_reason": NARRATIVE},
                      headers={"X-Mind-Force-Unstructured-Defer": "clock only, no signal"})
    assert code == 200, body
    g = _goal(project_root)
    assert g is not None
    assert g["defer_reason"] == NARRATIVE


# 4 — mutation proof: with the born-defer wiring stubbed out, the SAME narrative
# payload is accepted. The refusal in test 1 comes from the wiring, not from
# another gate in the add path (removing the wiring turns the suite red).
def test_refusal_comes_from_the_born_defer_wiring(running_daemon, monkeypatch):
    project_root, port = running_daemon
    from mind_api.src.endpoints import aspirations_write as aw
    monkeypatch.setattr(aw, "_run_born_defer_gates",
                        lambda ctx, goal, source: (None, None))
    code, body = _add(port, GID, "Born deferred narrative goal unguarded",
                      extra={"defer_reason": NARRATIVE})
    assert code == 200, body
    assert _goal(project_root) is not None