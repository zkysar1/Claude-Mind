"""The member-edit applier's guardrail mint through the designated-minter gate ().

The goal asks for the refusal to be exercised through EVERY path that reaches an id allocation. The daemon-level suite
(test_runtime_store_designated_minter.py) drives a raw POST and the wrapper suite (test_wrapper_designated_minter.py) drives
the two add scripts. The third caller is core/scripts/knowledge-edit-apply.py: a member's correction of a guardrail mints a
successor through POST /v1/store/append, so on a box that is not the designated minter it meets the same refusal.

These tests drive the applier's real store client and its real supersede writer against the in-process daemon, not the fake
store the applier's own suite uses: a fake cannot carry the gate. The positive control (the same call lands on the minter box
and with the setting unset) is what makes the refusal evidence rather than an artefact of the harness.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "core" / "scripts"
MINTER_ENV = "MIND_API_DESIGNATED_MINTER"
# Made-up vocabulary: a near-duplicate refusal must not be what stops a write.
SEED_RULE = "before the zorblax manifold is quindled always bleed the wumpus line"
SUCCESSOR_RULE = "before the zorblax manifold is quindled bleed the wumpus line and log the gauge reading"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _records(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture
def scene(running_daemon, monkeypatch):
    """The applier's store client pointed at the in-process daemon, one valid guardrail seeded, and a switch for the box.

    The seed is written while the gate is off, so it is a record the store itself accepted. ``set_box(machine_id, minter)``
    makes the daemon answer to that MACHINE_ID and designated minter (None unsets it); the daemon runs in this process,
    so the change reaches the next request.
    """
    import _rt
    import _session_telemetry
    from mind_api.src import lifecycle

    root, _ = running_daemon
    apply_mod = _load("knowledge_edit_apply_for_minter_tests", "knowledge-edit-apply.py")
    export_mod = _load("knowledge_export_for_minter_tests", "knowledge-export.py")

    # The fixture daemon publishes its port under lifecycle.runtime_dir, which honors an ambient RUNTIME_DIR (a
    # deployment-shaped run sets one); a client pointed at <root>/mind_api/state alone finds no port file there.
    rt_dir = lifecycle.runtime_dir(root)
    assert (rt_dir / "daemon.port").is_file(), f"fixture port file missing: {rt_dir}"
    monkeypatch.setenv("RT_DIR", str(rt_dir))
    monkeypatch.setenv("RT_PORT_FILE", str(rt_dir / "daemon.port"))
    monkeypatch.delenv("MIND_API_TOKEN", raising=False)
    monkeypatch.setattr(_rt, "_ENV_LOCAL_TOKEN", "")  # never read the real .env.local
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv(export_mod._GOAL_HANDLE_SECRET_VAR, "handle-secret-for-tests")
    monkeypatch.setenv("ENVIRONMENT_ID", "env-under-test")

    def set_box(machine_id, minter):
        monkeypatch.setenv("MACHINE_ID", machine_id)
        monkeypatch.setattr(_session_telemetry, "_MACHINE_ID", None)
        if minter is None:
            monkeypatch.delenv(MINTER_ENV, raising=False)
        else:
            monkeypatch.setenv(MINTER_ENV, minter)

    set_box("box-two", None)
    seed = {"rule": SEED_RULE, "category": "test-guard", "trigger_condition": "before any quindle",
            "source": "g-115-14785-applier-test", "tags": ["minter-test"]}
    resp = json.loads(_rt.rt_call("POST", "/v1/store/append", query="store=guardrails", body=json.dumps(seed)))
    old = resp.get("record") or resp
    assert old.get("id"), f"the seed did not land: {resp!r}"

    return SimpleNamespace(
        rt=_rt, apply=apply_mod, export=export_mod, world=root / "world",
        path=root / "world" / "guardrails.jsonl", set_box=set_box, old=old)


def _supersede(s):
    return s.apply._write_guardrail(s.export, s.world, s.old["id"], s.old, SUCCESSOR_RULE)


def test_the_appliers_store_client_meets_the_refusal(scene):
    s = scene
    s.set_box("box-two", "box-one")
    before = s.path.read_bytes()
    body = {"rule": SUCCESSOR_RULE, "category": "test-guard", "trigger_condition": "before any quindle",
            "source": "member-edit", "tags": ["member-edit"], "allow_near_dup": True}

    with pytest.raises(s.rt.RtError) as raised:
        s.apply._guard_store("/v1/store/append", "store=guardrails", body)

    assert raised.value.status == 403
    assert json.loads(raised.value.body)["error"] == "designated_minter_only"
    assert s.path.read_bytes() == before


def test_a_supersede_on_a_non_minter_box_writes_nothing(scene, capsys):
    s = scene
    s.set_box("box-two", "box-one")
    before = s.path.read_bytes()
    count = len(_records(s.path))
    capsys.readouterr()

    result = _supersede(s)

    assert result is None, f"a refused supersede reported success: {result!r}"
    assert f"write failed for guardrail {s.old['id']}" in capsys.readouterr().err
    assert s.path.read_bytes() == before
    rows = _records(s.path)
    assert len(rows) == count
    assert not [r for r in rows if r.get("rule") == SUCCESSOR_RULE], "a successor landed past the refusal"
    assert next(r for r in rows if r["id"] == s.old["id"])["status"] == "active", "the old rule was retired"


@pytest.mark.parametrize("machine_id,minter", [("box-one", "box-one"), ("box-two", None)],
                         ids=["the-minter-itself", "setting-unset"])
def test_the_same_supersede_lands_where_nothing_is_refused(scene, machine_id, minter):
    """The positive control: identical call, identical body, only the box configuration differs."""
    s = scene
    s.set_box(machine_id, minter)

    result = _supersede(s)

    assert result and result["superseded_by"], f"the supersede did not land: {result!r}"
    rows = _records(s.path)
    successors = [r for r in rows if r.get("rule") == SUCCESSOR_RULE]
    assert [r["id"] for r in successors] == [result["superseded_by"]]
    assert successors[0]["status"] == "active"
    old = next(r for r in rows if r["id"] == s.old["id"])
    assert old["status"] == "retired"
    assert old["retirement_reason"].startswith(f"superseded by {result['superseded_by']}")
