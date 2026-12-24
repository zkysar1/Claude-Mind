"""test_agent_watchdog_skip_kind.py - a probe retirement stores skip_kind ().

Nine agent-watchdog probes retire their own goal as `skipped` once the condition
ends. precheck-eval.py cycles counts a skipped goal with no skip_kind as failure
evidence (g-115-14131), so retiring three once-claimed probe goals in one
aspiration raised repeated_failure with no failed attempt behind it.

END TO END. Each retirement runs through the real wrapper
(aspirations-update-goal.sh) against an in-process daemon on a tmp world, and the
stored record is read back. Only the probe's own queue read is stubbed.

MUTANTS: dropping skip_kind from _retirement_writes reds every probe case; a
probe that builds its own status tuple again reds its case and the AST case.

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_agent_watchdog_skip_kind.py -v
"""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO = CORE_SCRIPTS.parent.parent
for _p in (str(SCRIPT_DIR), str(CORE_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _frontier  # noqa: E402
import pointer_freshness as pf  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402
from test_precheck_cycles_filter import _real_compact_aspiration, _run_cycles  # noqa: E402
from test_reopen_stamp_writers import AGENT, _goal, _make_world  # noqa: E402

WATCHDOG = CORE_SCRIPTS / "agent-watchdog.py"
SIGNAL = "drift_detected:skip-kind-fixture"


def _load_watchdog():
    spec = importlib.util.spec_from_file_location("watchdog_skip_kind", WATCHDOG)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def wd():
    return _load_watchdog()


@pytest.fixture(autouse=True)
def _no_session_env(monkeypatch):
    """The wrapper must not derive this session's paths for the fixture agent."""
    for var in ("MIND_SID", "BODY_ROLE", "BODY_WM_PATH"):
        monkeypatch.delenv(var, raising=False)


def _probe_goal(gid):
    """A probe goal a Body claimed and released: `started` survives the release,
    so cycles counts its skip (a skip with no `started` is dropped anyway)."""
    return _goal(id=gid, status="pending", completed_at=None, category="framework",
                 title=f"Investigate: a condition a probe saw ({gid})",
                 origin_signal=SIGNAL, started="2026-12-20T09:00:00")


def _world(tmp, ids):
    world = _make_world(Path(tmp), _probe_goal(ids[0]))
    path = world / "aspirations.jsonl"
    asp = json.loads(path.read_text(encoding="utf-8"))
    asp["goals"] = [_probe_goal(gid) for gid in ids]
    path.write_text(json.dumps(asp) + "\n", encoding="utf-8")
    return world


def _stored(world):
    asp = json.loads((world / "aspirations.jsonl").read_text(encoding="utf-8"))
    return {g["id"]: g for g in asp["goals"]}


def _ctx(tmp_path):
    return types.SimpleNamespace(agent_name=AGENT, agent_dir=tmp_path / "agent",
                                 project_root_path=REPO)


def _row(gid):
    return {"id": gid, "status": "pending", "_source": "world", "root": "g-root",
            "source": "world"}


def _writable(probe):
    probe.REFUSE_WRITES_UNDER_PYTEST = False
    return probe


def _funnel(wd, ctx, monkeypatch, gid):
    monkeypatch.setattr(_frontier, "load_goal_index", lambda *a, **k: ({}, [], {}))
    monkeypatch.setattr(_frontier, "open_funnel_goals", lambda index: [_row(gid)])
    return wd.DependencyFunnelProbe(ctx)._retire_funnel_goals(set())


def _capability(wd, ctx, monkeypatch, gid):
    bc = types.SimpleNamespace(feature=lambda key: types.SimpleNamespace(label=key))
    state = {"host": "box-a", "caps_at": datetime(2026, 12, 23, 10, 0, 0)}
    return _writable(wd.CapabilityAlertProbe(ctx))._close_goals(
        bc, [_row(gid)], "embedding", "box-a", state, "ok")


# One entry per retire site: the probe method that writes the retirement.
RETIRE = {
    "mirror-wedge": lambda wd, ctx, mp, gid: wd.MirrorWedgeProbe(ctx)._close_wedge_goal(),
    "pointer-loss": lambda wd, ctx, mp, gid: wd.PointerLossProbe(ctx)._close_pointer_loss_goal(),
    "lock-stale-break": lambda wd, ctx, mp, gid: wd.LockStaleBreakProbe(ctx)._close_storm_goal(0),
    "git-drift": lambda wd, ctx, mp, gid: wd.GitDriftProbe(ctx)._retire_drift_goals(
        [SIGNAL], "the drift this goal was filed for is gone"),
    "release-train": lambda wd, ctx, mp, gid: wd.ReleaseTrainProbe(ctx)._retire_release_goals(
        [_row(gid)], "the tag reached the branch"),
    "dependency-funnel": _funnel,
    "body-hold-cap": lambda wd, ctx, mp, gid: _writable(
        wd.BodyHoldCapProbe(ctx))._close_holder_probe_goal("sid-fixture", [gid], datetime.now()),
    "store-overcap": lambda wd, ctx, mp, gid: _writable(
        wd.StoreOvercapProbe(ctx))._close_overcap_goal({"line_bounded": 1, "threshold": 2}),
    "capability-alert": _capability,
}


def _retire(name, wd, ctx, monkeypatch, gid):
    monkeypatch.setattr(pf, "open_goal_records", lambda *a, **k: [_row(gid)])
    return RETIRE[name](wd, ctx, monkeypatch, gid)


@pytest.mark.parametrize("probe", sorted(RETIRE))
def test_a_retired_goal_is_stored_with_skip_kind_cleared(probe, wd, tmp_path, monkeypatch):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(tmpd, ["g-910-01"])
        with DaemonFixture(world, agent=AGENT):
            result = _retire(probe, wd, _ctx(tmp_path), monkeypatch, "g-910-01")
        g = _stored(world)["g-910-01"]
    assert (g["status"], g.get("skip_kind")) == ("skipped", "cleared"), result
    assert g["outcome_note"].strip(), result


def _reasons(goals):
    asp = _real_compact_aspiration()(
        {"id": "asp-910", "status": "active", "goals": goals}, "world")
    return [c.get("reason") for c in _run_cycles({"aspirations": [asp]}).get("cycles", [])]


def test_three_probe_retirements_are_not_a_failure_cycle(wd, tmp_path, monkeypatch):
    """The stored records, through the daemon's own projection into cmd_cycles.
    The same records with no kind still flag."""
    ids = ["g-910-01", "g-910-02", "g-910-03"]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(tmpd, ids)
        with DaemonFixture(world, agent=AGENT):
            for gid, probe in zip(ids, ("git-drift", "release-train", "mirror-wedge")):
                _retire(probe, wd, _ctx(tmp_path), monkeypatch, gid)
        goals = [_stored(world)[gid] for gid in ids]
    assert [g["status"] for g in goals] == ["skipped"] * 3
    assert _reasons(goals) == []
    assert _reasons([dict(g, skip_kind=None) for g in goals]) == ["repeated_failure"]


def test_only_the_helper_names_a_skipped_status_write():
    """A new retire path that writes status=skipped by hand would skip the kind."""
    offenders = []
    for fn in ast.walk(ast.parse(WATCHDOG.read_text(encoding="utf-8"))):
        if not isinstance(fn, ast.FunctionDef) or fn.name == "_retirement_writes":
            continue
        for node in ast.walk(fn):
            if isinstance(node, (ast.Tuple, ast.List)):
                words = [e.value for e in node.elts if isinstance(e, ast.Constant)]
                if ("status", "skipped") in zip(words, words[1:]):
                    offenders.append(f"{fn.name}:{node.lineno}")
    assert offenders == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
