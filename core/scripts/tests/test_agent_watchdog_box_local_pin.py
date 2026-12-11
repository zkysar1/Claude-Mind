"""test_agent_watchdog_box_local_pin.py -- the host pin on the box-local filers.

MirrorWedgeProbe and LockStaleBreakProbe each file a goal whose remedy runs only
ON the box that filed it, and route it by `intended_agent`. One agent runs Bodies
on many boxes, so Bodies on other boxes claimed these goals and released them
unmoved: 93 of 111 claims of wedge goals in the 2026-12-06..08 census window came
from other boxes (g-115-16995). GitDriftProbe already carried the fix, a
structured `host_is` precondition the selector evaluates per box (g-115-14043).
These tests hold the two filers to it: the filer's own output, the real evaluator
the selector calls, and the store's own validator. Both filers close their own
goal on the box when the condition clears, which preconditions.md asks of any pin.
"""
import importlib.util
import json
import socket
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import pointer_freshness as pf  # noqa: E402
# Imported HERE, before any test stubs sys.modules["_paths"] for a filer: imported
# lazily under that stub, _session_telemetry fails on its own `from _paths import`.
import _session_telemetry  # noqa: E402
import predicate  # noqa: E402


@pytest.fixture(scope="module")
def wd():
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_box_local_pin", SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FILERS = ["wedge", "storm"]


def _file(wd, which, ctx):
    if which == "wedge":
        p = wd.MirrorWedgeProbe(ctx)
        p.consecutive_wedged = 2
        return p._file_wedge_goal({"wedged_count": 1, "files": {"a.md": 3}})
    assert which == "storm", which
    return wd.LockStaleBreakProbe(ctx)._file_storm_goal({
        "victim_self_24h": 7, "threshold": 5, "clear_below": 2, "window_hours": 24,
        "by_lock_key": {"acme/a.lock": 7}, "log": "/x/spawn.log",
        "control_token": "daemon-start:", "control_total": 913,
        "scanned_total": 3662565})


def _selector_on(monkeypatch, machine_id, hostname):
    """The two identities the selector's process can read for its box."""
    monkeypatch.setattr(_session_telemetry, "_machine_id", lambda: machine_id)
    monkeypatch.setattr(socket, "gethostname", lambda: hostname)


def _filed_body(wd, which, tmp_path, monkeypatch, box="box-a") -> dict:
    """The body the filer hands the goal writer, filed from a box named `box`."""
    monkeypatch.setitem(sys.modules, "_paths",
                        types.SimpleNamespace(WORLD_DIR=str(tmp_path / "world")))
    monkeypatch.setitem(sys.modules, "_runtime_bash", types.SimpleNamespace(BASH="bash"))
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a, **k: False)
    monkeypatch.setattr(wd, "_lane_pin_box_local_surface", lambda *a, **k: None)
    monkeypatch.setattr(wd, "_box_id", lambda: box)
    sent = []

    def run(argv, **kw):
        sent.append(json.loads(kw["input"]))
        return types.SimpleNamespace(returncode=0, stdout='{"id": "g-new"}', stderr="")

    monkeypatch.setattr(wd.subprocess, "run", run)
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    assert _file(wd, which, ctx)["filed"] is True
    assert len(sent) == 1
    return sent[0]


@pytest.mark.parametrize("which", FILERS)
def test_the_filed_goal_is_pinned_to_the_box_that_filed_it(wd, which, tmp_path, monkeypatch):
    body = _filed_body(wd, which, tmp_path, monkeypatch)
    assert body["verification"] == {"preconditions": [
        {"id": "pc-host-box-a", "type": "host_is", "host": "box-a", "box_local": True}]}
    assert body["intended_agent"] == "testagent" and "box-a" in body["title"]


@pytest.mark.parametrize("which", FILERS)
def test_the_pin_passes_on_its_own_box_and_fails_on_every_other(wd, which, tmp_path,
                                                                monkeypatch):
    """The filer's own output, through the real evaluator the selector calls."""
    pin = _filed_body(wd, which, tmp_path, monkeypatch)["verification"]["preconditions"][0]
    for here, want in (("box-a", True), ("BOX-A", True), ("box-b", False),
                       ("box-", False), ("unknown", False)):
        _selector_on(monkeypatch, here, here)
        r = predicate.evaluate(dict(pin))
        assert r.passed is want and r.evaluable is True, (which, here, r)


@pytest.mark.parametrize("which", FILERS)
def test_a_pin_filed_by_hostname_holds_where_the_selector_reads_machine_id(
        wd, which, tmp_path, monkeypatch):
    """One box, two processes: the watchdog ran without MACHINE_ID, so `_box_id()`
    named the hostname, and the selector runs with MACHINE_ID set to the box's
    configured name. The goal must still be offered on that box, and only there."""
    pin = _filed_body(wd, which, tmp_path, monkeypatch,
                      box="HOST-1")["verification"]["preconditions"][0]
    _selector_on(monkeypatch, "box-alias", "host-1")
    assert predicate.evaluate(dict(pin)).passed is True, which
    _selector_on(monkeypatch, "box-other", "host-2")
    assert predicate.evaluate(dict(pin)).passed is False, which


@pytest.mark.parametrize("which", FILERS)
def test_a_box_with_no_identity_files_unpinned(wd, which, tmp_path, monkeypatch):
    """"unknown" names no box. A pin to it would hide the goal from every box that
    CAN resolve a name, so it files as it did before the pin existed."""
    body = _filed_body(wd, which, tmp_path, monkeypatch, box="unknown")
    assert "verification" not in body


@pytest.mark.parametrize("which", FILERS)
def test_the_pinned_body_passes_the_stores_own_validator(wd, which, tmp_path, monkeypatch):
    import aspirations
    body = _filed_body(wd, which, tmp_path, monkeypatch)
    aspirations.validate_verification(body["verification"], "g-pin-01")
