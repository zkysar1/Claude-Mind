"""Daemon wiring for the aspiration plan check ().

Verifies the add endpoint CALLS gates.aspiration_plan.evaluate for a
project-sized record and reports (never blocks, while plan_check.enforce is
false) what the check would refuse:

  - a project filed without a plan lands with a warning naming plan_missing
    and ONE telemetry row in world/telemetry/plan-check-blocked-<date>.jsonl;
  - a project with a complete plan lands clean — no warning, no telemetry;
  - a sprint (not a checked scope) and a record with no scope are never
    checked, even when they carry no plan;
  - with plan_check.enforce true the same no-plan project is refused with a
    structured 400 and nothing is written.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def _post(port, path, query, body, *, agent="alpha", headers=None):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _project(asp_id: str, **over) -> dict:
    """A project-shaped record. origin_signal is user_directive so the supply
    gate (self-generated origins only) stays out of this test's way."""
    asp = {
        "id": asp_id,
        "title": "Wire the nightly digest into the morning briefing",
        "motivation": "The digest exists but nobody reads it; the briefing is where the user looks.",
        "priority": "MEDIUM", "status": "active", "scope": "project",
        "origin_signal": "user_directive",
        "goals": [],
    }
    asp.update(over)
    return asp


def _add(port, asp, **kw):
    return _post(port, "/v1/aspirations/add", {"source": "world"}, asp, **kw)


def _telemetry(root: Path):
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return _read_jsonl(root / "world" / "telemetry" / f"plan-check-blocked-{day}.jsonl")


def _write_config(root: Path, enforce: bool):
    cfg = root / "core" / "config" / "aspirations.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        "plan_check:\n"
        "  enabled: true\n"
        f"  enforce: {'true' if enforce else 'false'}\n"
        "  scopes: [project, initiative]\n",
        encoding="utf-8",
    )


def test_no_scope_record_never_reaches_the_gate_endpoint(running_daemon, monkeypatch):
    """The endpoint guard, not the gate's own scope check, is what keeps a
    no-scope record unchecked: the daemon reads a missing scope as project, and
    the check must not inherit that reading. With evaluate() instrumented, a
    no-scope record must still produce NO call (guard skips it), while a project
    record does reach evaluate()."""
    from mind_api.src.endpoints import aspirations_write as aw

    calls = []
    real_eval = aw._aspiration_plan_eval  # capture BEFORE patching: aw._aspiration_plan_eval

    def probe(asp, **kw):
        calls.append(asp.get("scope"))
        return real_eval(asp, **kw)  # real evaluate, but record the call

    monkeypatch.setattr(aw, "_aspiration_plan_eval", probe)
    root, port = running_daemon
    # no-scope record: guard must skip it -> evaluate never called
    noscope = _project("asp-910")
    del noscope["scope"]
    status, _ = _add(port, noscope)
    assert status == 200
    assert calls == [], calls
    calls.clear()
    # project record: guard lets it through -> evaluate called with scope project
    status, _ = _add(port, _project("asp-911"))
    assert status == 200
    assert calls == ["project"], calls


def test_project_without_plan_warns_and_telemeters(running_daemon):
    root, port = running_daemon
    before = len(_read_jsonl(root / "world" / "aspirations.jsonl"))
    status, body = _add(port, _project("asp-900"))
    assert status == 200, body  # report-only: the record still lands
    assert len(_read_jsonl(root / "world" / "aspirations.jsonl")) == before + 1
    warns = [w for w in body.get("warnings", []) if "aspiration-plan-check" in w]
    assert warns, body
    assert "plan_missing" in warns[0], warns
    rows = _telemetry(root)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["asp_id"] == "asp-900" or row["asp_id"] is None  # id may be minted after the check
    assert row["scope"] == "project"
    assert row["checks"] == ["plan_missing"]
    assert row["enforce"] is False


def test_project_with_complete_plan_lands_clean(running_daemon):
    root, port = running_daemon
    asp = _project("asp-901", plan={
        "done_when": "One morning briefing carries the digest and the user reads it there.",
        "seen_by": "The user, in the morning briefing, where the digest is in use.",
        "leans_on": ["nothing: no program risk line holds this project up"],
    })
    status, body = _add(port, asp)
    assert status == 200, body
    assert not any("aspiration-plan-check" in w for w in body.get("warnings", [])), body
    assert _telemetry(root) == []


def test_sprint_without_plan_is_not_checked(running_daemon):
    root, port = running_daemon
    status, body = _add(port, _project("asp-902", scope="sprint"))
    assert status == 200, body
    assert not any("aspiration-plan-check" in w for w in body.get("warnings", [])), body
    assert _telemetry(root) == []


def test_record_without_scope_is_not_checked(running_daemon):
    root, port = running_daemon
    asp = _project("asp-903")
    del asp["scope"]  # the daemon reads a missing scope as project; the check must not
    status, body = _add(port, asp)
    assert status == 200, body
    assert not any("aspiration-plan-check" in w for w in body.get("warnings", [])), body
    assert _telemetry(root) == []


def test_enforce_true_refuses_the_planless_project(running_daemon):
    root, port = running_daemon
    _write_config(root, enforce=True)
    before = len(_read_jsonl(root / "world" / "aspirations.jsonl"))
    status, body = _add(port, _project("asp-904"))
    assert status == 400, body
    assert body["error"] == "aspiration_plan_blocked"
    assert body["gate"] == "aspiration-plan-check"
    assert {f["check"] for f in body["gate_output"]["failures"]} >= {"plan_missing"}
    assert len(_read_jsonl(root / "world" / "aspirations.jsonl")) == before  # nothing written