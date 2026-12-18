"""test_waiting_check_fixes_2026_12_17.py -- five waiting-check bugs found 2026-12-17.

The research repo's code findings (Agent-Design/Brainstorm/reviews/mind-code-findings.md,
entry "2026-12-17 (overnight ET)") listed five bugs, each confirmed on main e30b92c2.
One section per bug; each test fails on that main and passes with the fix.

1. The net-backoff override never reached the daemon. goal-precondition-set.py took
   --override-net-backoff and lifted its own client check, but sent no override to
   aspirations-update-goal.sh, which had no such flag and no header, so the daemon's
   Layer 0g refused the very write the client had let through.
2. The host-pin filing gate judged by the FILING box: any box filing a goal pinned to
   itself with executable_by_role=reducer passed, and a goal pinned to the reducer's box
   but filed elsewhere was refused. The reducer's box is known only where the reducer
   runs (a non-empty running-session-id); anywhere else the gate now warns.
3. The role-release stamp wrote executable_by_role=reducer onto a goal pinned to another
   host, the contradiction the filing gate refuses, by a door that gate never sees.
4. The recheck sweep's short floor REPLACED --max-age-hours instead of capping it, so
   --max-age-hours 0 (recheck everything now) still held a marked goal 15 minutes.
5. Re-storing a held wait kept its old unmet_at_store mark after the wait came to pass,
   so the goal kept the short recheck floor for a gate that had opened.

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_waiting_check_fixes_2026_12_17.py -q
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
for _p in (CORE_SCRIPTS, PROJECT_ROOT, SCRIPT_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from gates import stored_waits as _wait_hygiene  # noqa: E402
from gates import constraint_satisfiable as CS  # noqa: E402
import _session_telemetry as _telemetry  # noqa: E402  (the gate reads the box name from here)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PCS = _load("goal_precondition_set_1217", "goal-precondition-set.py")
SWEEP = _load("precondition_defer_recheck_1217", "precondition-defer-recheck.py")


def _iso(delta_hours=0.0):
    return (dt.datetime.now() + dt.timedelta(hours=delta_hours)).strftime("%Y-%m-%dT%H:%M:%S")


class _Res:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


class _Store:
    """A one-goal store behind the two wrappers goal-precondition-set.py calls.
    Keeps every update's argv and value."""

    def __init__(self, goal):
        self.goal = goal
        self.writes, self.update_argv = [], []

    def run(self, argv, input=None, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            return _Res(json.dumps([self.goal]))
        if "aspirations-update-goal.sh" in joined:
            self.update_argv.append([str(a) for a in argv])
            value = json.loads(input)
            self.writes.append(value)
            self.goal["verification"] = value
            return _Res(json.dumps(self.goal))
        raise AssertionError(f"unexpected call: {joined}")


def _main(monkeypatch, capsys, store, entry, *flags, passed=False):
    monkeypatch.setattr(PCS._gfa, "_run", store.run)
    monkeypatch.setattr(PCS, "_evaluate",
                        lambda e: {"passed": passed, "evaluable": True, "reason": "stubbed"})
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(entry)))
    try:
        rc = PCS.main(["--source", "world", store.goal["id"], "--entry-stdin", *flags])
    except SystemExit as exc:
        rc = exc.code
    out, err = capsys.readouterr()
    return rc, out, err


# ── 1. the net-backoff override reaches the daemon ──────────────────────────

WHY = "the release window is the real gate; nothing earlier can open it"


def _net_wait():
    """An after_time wait that opens one hour from now: inside a 24 h backoff."""
    return {"type": "after_time", "id": "pc-net", "anchor": _iso(1.0), "delay_seconds": 0,
            "description": "re-offer after the window"}


def _backed_off_goal():
    return {"id": "g-001-01", "status": "pending", "title": "t", "priority": "MEDIUM",
            "description": "d", "verification": {"outcomes": ["o"], "preconditions": []},
            "release_negatives": [{"kind": "not-due", "at": _iso(-1.0)}]}


def test_the_writer_hands_the_net_backoff_override_to_the_daemon(monkeypatch, capsys):
    store = _Store(_backed_off_goal())
    rc, out, err = _main(monkeypatch, capsys, store, _net_wait(), "--override-net-backoff", WHY)
    assert rc == 0, err
    (argv,) = store.update_argv
    assert "--override-net-backoff" in argv, "the override never reaches the daemon"
    i = argv.index("--override-net-backoff")
    assert argv[i + 1] == WHY and i < argv.index("g-001-01"), "the override rides before the goal id"


def test_no_override_sends_no_override(monkeypatch, capsys):
    goal = _backed_off_goal()
    goal["release_negatives"] = []
    store = _Store(goal)
    rc, _, err = _main(monkeypatch, capsys, store, _net_wait())
    assert rc == 0, err
    assert "--override-net-backoff" not in store.update_argv[0]


def test_update_goal_wrapper_sends_the_override_header_and_the_daemon_lifts_the_gate():
    """End to end: aspirations-update-goal.sh against the fixture daemon. Without the
    override the daemon refuses the wait; with it the write lands."""
    from _bash_helpers import BASH
    from _daemon_fixture import DaemonFixture

    goal = _backed_off_goal()
    goal.update({"participants": ["alpha"], "category": "framework-architecture",
                 "created": "2026-12-17T00:00:00"})
    value = json.dumps({"outcomes": ["o"], "preconditions": [_net_wait()]})
    with tempfile.TemporaryDirectory() as tmpd:
        world = Path(tmpd) / "world"
        world.mkdir()
        asp = {"id": "asp-001", "title": "net backoff fixture", "motivation": "m",
               "scope": "project", "priority": "MEDIUM", "status": "active",
               "created": "2026-12-17T00:00:00", "goals": [goal]}
        (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
        (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
        with DaemonFixture(world, agent="alpha") as df:
            env = dict(os.environ, STORAGE_BACKEND="local", MIND_WORLD=str(world),
                       MIND_AGENT="alpha", MIND_SID="11111111-1111-1111-1111-111111111111",
                       RT_DIR=str(df.runtime_dir))

            def run(*flags):
                return subprocess.run(
                    [BASH, str(CORE_SCRIPTS / "aspirations-update-goal.sh"), *flags,
                     "--source", "world", "g-001-01", "verification", value],
                    capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT), timeout=120)

            refused = run()
            assert refused.returncode != 0, "the daemon must refuse the wait without an override"
            assert "net_backoff" in (refused.stdout + refused.stderr)
            lifted = run("--override-net-backoff", WHY)
            assert lifted.returncode == 0, lifted.stdout + lifted.stderr
            stored = json.loads((world / "aspirations.jsonl").read_text().splitlines()[0])
            pcs = stored["goals"][0]["verification"]["preconditions"]
            assert [p["id"] for p in pcs] == ["pc-net"]


# ── 2. the host-pin gate judges by the reducer's box, not the filing box ────

def _pinned(host, role="reducer"):
    return {"id": "g-001-02", "executable_by_role": role,
            "verification": {"preconditions": [{"id": "pc-host", "type": "host_is", "host": host}]}}


def test_a_box_where_the_reducer_does_not_run_cannot_vouch_for_its_own_pin(tmp_path, monkeypatch):
    """main e30b92c2 passed this: the filing box's name matched the pin, so the gate read
    the filing box as the reducer's. It warns now: this box cannot know where the reducer runs."""
    monkeypatch.setattr(_telemetry, "_machine_id", lambda: "worker-box")
    agent_dir = tmp_path / "alpha"
    (agent_dir / "session").mkdir(parents=True)  # no running-session-id: the reducer is elsewhere
    v = CS.evaluate(_pinned("worker-box"), agent_dir=str(agent_dir))
    assert v["would_block"] is False
    assert v["decision"] == "warn"
    assert "host_pin_reducer_box_unknown" in v["violations"]


def test_a_pin_to_the_reducers_box_filed_elsewhere_is_not_refused(tmp_path, monkeypatch):
    """main e30b92c2 refused this: the pin named the reducer's box, but the filing box
    had another name."""
    monkeypatch.setattr(_telemetry, "_machine_id", lambda: "worker-box")
    agent_dir = tmp_path / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    v = CS.evaluate(_pinned("reducer-box"), agent_dir=str(agent_dir))
    assert v["would_block"] is False


def test_on_the_reducers_box_a_pin_to_another_box_still_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(_telemetry, "_machine_id", lambda: "reducer-box")
    agent_dir = tmp_path / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "session" / "running-session-id").write_text("sid-1\n", encoding="utf-8")
    blocked = CS.evaluate(_pinned("worker-box"), agent_dir=str(agent_dir))
    assert blocked["would_block"] is True
    assert "host_pin_reducer_contradiction" in blocked["violations"]
    own = CS.evaluate(_pinned("reducer-box"), agent_dir=str(agent_dir))
    assert own["would_block"] is False


# ── 3. the role-release stamp skips a host-pinned goal ──────────────────────

def _import_stamp():
    import ast
    daemon = PROJECT_ROOT / "mind_api" / "src" / "endpoints" / "aspirations_write.py"
    src = daemon.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.FunctionDef) and node.name == "_role_release_stamp":
            ns: dict = {"sys": sys}
            exec(compile(ast.get_source_segment(src, node), str(daemon), "exec"), ns)
            return ns["_role_release_stamp"]
    raise RuntimeError("_role_release_stamp not found")


def test_the_role_stamp_does_not_put_reducer_on_a_goal_pinned_to_a_host():
    stamp = _import_stamp()
    goal = _pinned("zc-05", role=None)
    goal.pop("executable_by_role")
    result, note = stamp("role", goal, "worker")
    assert result.get("executable_by_role") is None
    assert note is not None and "host_is" in note and "g-001-02" in note
    assert result["verification"]["preconditions"][0]["host"] == "zc-05"


def test_the_role_stamp_still_stamps_an_unpinned_goal():
    stamp = _import_stamp()
    result, note = stamp("role", {"id": "g-001-03"}, "worker")
    assert result.get("executable_by_role") == "reducer"


# ── 4. the short recheck floor caps --max-age-hours ─────────────────────────

def _marked_goal(minutes_old):
    set_at = (dt.datetime.now() - dt.timedelta(minutes=minutes_old)).strftime("%Y-%m-%dT%H:%M:%S")
    pc = {"type": "after_time", "id": "pc-open", "anchor": _iso(-1.0), "delay_seconds": 0,
          "unmet_at_store": True}
    return {"id": "g-001-04", "title": "t", "status": "pending", "priority": "HIGH",
            "skill": None, "category": "test", "defer_reason": "precondition_unmet: fixture gate",
            "defer_reason_set_at": set_at, "verification": {"preconditions": [pc]}}


def _sweep(monkeypatch, capsys, goals, max_age_hours):
    monkeypatch.setattr(SWEEP, "_read_goals", lambda source: (
        [dict(g, _source="world", _aspiration_id="asp-test") for g in goals]
        if source == "world" else []))
    monkeypatch.setattr(SWEEP, "_clear_defer", lambda source, gid: (True, None))
    monkeypatch.setattr(sys, "argv", ["precondition-defer-recheck.py", "--max-age-hours",
                                      str(max_age_hours), "--metrics-log", ""])
    assert SWEEP.main() == 0
    return json.loads(capsys.readouterr().out)


def test_max_age_zero_rechecks_a_marked_goal_at_once(monkeypatch, capsys):
    """main e30b92c2 held this goal: the 15-minute short floor replaced the 0 h the caller asked for."""
    report = _sweep(monkeypatch, capsys, [_marked_goal(1.0)], 0)
    assert report["eligible"] == 1 and report["would_clear"] == ["g-001-04"], report


def test_the_short_floor_still_lowers_a_long_max_age(monkeypatch, capsys):
    report = _sweep(monkeypatch, capsys, [_marked_goal(20.0)], 2.0)
    assert report["eligible"] == 1 and report["would_clear"] == ["g-001-04"], report


# ── 5. re-storing a wait that now passes drops the stale unmet mark ─────────

def _held_wait(marked):
    w = {"type": "after_time", "id": "pc-held", "anchor": _iso(-1.0), "delay_seconds": 0,
         "description": "held wait", "stored_at": _iso(-2.0)}
    if marked:
        w[_wait_hygiene.UNMET_AT_STORE] = True
    return w


def _held_goal(marked):
    return {"id": "g-001-05", "status": "pending", "title": "t", "priority": "MEDIUM",
            "description": "d",
            "verification": {"outcomes": ["o"], "preconditions": [_held_wait(marked)]}}


def _given(wait):
    return {k: v for k, v in wait.items() if k not in ("stored_at", _wait_hygiene.UNMET_AT_STORE)}


def test_a_held_marked_wait_that_now_passes_is_stored_without_the_mark(monkeypatch, capsys):
    """main e30b92c2 reported this unchanged and kept the mark."""
    store = _Store(_held_goal(marked=True))
    rc, out, err = _main(monkeypatch, capsys, store, _given(_held_wait(True)), passed=True)
    assert rc == 0, err
    assert json.loads(out)["action"] == "refreshed"
    (written,) = store.writes
    (pc,) = written["preconditions"]
    assert _wait_hygiene.UNMET_AT_STORE not in pc


def test_a_held_marked_wait_still_unmet_keeps_its_mark(monkeypatch, capsys):
    store = _Store(_held_goal(marked=True))
    rc, out, err = _main(monkeypatch, capsys, store, _given(_held_wait(True)), passed=False)
    assert rc == 0, err
    assert store.writes == [] or _wait_hygiene.UNMET_AT_STORE in store.writes[-1]["preconditions"][0]


def test_a_held_unmarked_wait_that_passes_is_left_unchanged(monkeypatch, capsys):
    store = _Store(_held_goal(marked=False))
    rc, out, err = _main(monkeypatch, capsys, store, _given(_held_wait(False)), passed=True)
    assert rc == 0, err
    assert json.loads(out)["action"] == "unchanged" and store.writes == []
