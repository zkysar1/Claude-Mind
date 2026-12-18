"""The dispatcher starts a child whose registry entry declares min_interval_s at most once per that window, per session and event.

presence-tick.sh ran before and after every tool call, and on a loaded Windows desktop it ran out of its 5 s timeout 22,012 times in
one day (2026-12-13). It is a recorder: it answers nothing, so leaving a start out changes no decision. Pinned here:

  * THE WINDOW. throttle_window reads only a positive finite number, and never on a child that declares needles or path needles.
  * THE STAMP. A first call starts the child; a second inside the window does not; one at or past it does and re-anchors; another
    session, the other event or another command keeps its own window; a stamp dated in the future is re-anchored; anything the
    throttle cannot decide runs the child; a day-old stamp is removed when the next new one is made.
  * THE DISPATCHER. Under both harness semantics a throttled child is left out of the next call and its siblings still run, and a
    gate that declares needles is judged on every call even with a window.
  * THE REGISTRY. presence-tick carries the window on both of its blocks, and every window in the registry is one the dispatcher applies.
  * THE LIVENESS TICK. A call left out at PreToolUse (a long call's start, g-375-80) starts with a worker's carrier under
    SHARED_HEARTBEAT_INTERVAL_S plus the window old (660 s), because the call that started the window already ran the same tick decision.
"""
import json
import os
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_dispatch as hd  # noqa: E402
import hook_registry as hr  # noqa: E402
from test_hook_dispatcher import Rig, payload_for  # noqa: E402

REGISTRY = json.loads((ROOT / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))
SID = "0f0e0d0c-1111-2222-3333-444455556666"
SPEC = {"command": "bash $CLAUDE_PROJECT_DIR/core/scripts/recorder.sh", "timeout": 5, "min_interval_s": 60}
T0 = 1_800_000_000.0


@pytest.fixture
def project(tmp_path):
    (tmp_path / "core" / "logs").mkdir(parents=True)
    return tmp_path


def _payload(sid=SID):
    return {"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": "Bash"}


def _stamps(project):
    folder = project / "core" / "logs" / "hook-throttle"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


# --------------------------------------------------------------------------- the window


@pytest.mark.parametrize("value,expected", [
    (60, 60.0), (0.5, 0.5), (None, None), (0, None), (-5, None), ("60", None), (True, None),
    (float("nan"), None), (float("inf"), None), ([60], None),
])
def test_the_window_is_only_a_positive_finite_number(value, expected):
    spec = {"command": "bash $CLAUDE_PROJECT_DIR/x.sh"}
    if value is not None:
        spec["min_interval_s"] = value
    assert hd.throttle_window(spec) == expected


@pytest.mark.parametrize("key", ["needles", "path_needles"])
def test_a_child_that_declares_needles_has_no_window(key):
    assert hd.throttle_window(dict(SPEC, **{key: ["git"]})) is None


# --------------------------------------------------------------------------- the stamp


def test_inside_the_window_the_child_is_left_out_and_at_its_end_it_runs_and_re_anchors(project):
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0) is False
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0 + 59.9) is True
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0 + 60) is False
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0 + 119) is True
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0 + 120) is False
    assert len(_stamps(project)) == 1


def test_another_session_the_other_event_and_another_command_keep_their_own_windows(project):
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0) is False
    assert hd.throttled(SPEC, "PostToolUse", _payload(sid="another-session"), str(project), now=T0 + 1) is False
    assert hd.throttled(SPEC, "PreToolUse", _payload(), str(project), now=T0 + 2) is False
    other = dict(SPEC, command=SPEC["command"] + " --other")
    assert hd.throttled(other, "PostToolUse", _payload(), str(project), now=T0 + 3) is False
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0 + 4) is True
    assert len(_stamps(project)) == 4


def test_a_stamp_dated_in_the_future_is_re_anchored_and_the_child_runs(project):
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0 + 3600) is False
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0) is False  # the clock stepped back an hour
    assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project), now=T0 + 30) is True


@pytest.mark.parametrize("sid", [None, "", 7, "../escape", "a/b", "a b", "a.b", "x" * 200])
def test_a_session_id_that_is_not_a_plain_name_runs_the_child_and_writes_nothing(project, sid):
    for _ in range(2):
        assert hd.throttled(SPEC, "PostToolUse", _payload(sid=sid), str(project)) is False
    assert _stamps(project) == []


def test_without_a_log_folder_the_child_runs_every_time_and_nothing_is_made(tmp_path):
    for _ in range(2):
        assert hd.throttled(SPEC, "PostToolUse", _payload(), str(tmp_path)) is False
    assert not (tmp_path / "core").exists()


def test_a_stamp_folder_that_cannot_be_made_runs_the_child(project):
    (project / "core" / "logs" / "hook-throttle").write_text("a file where the folder goes", encoding="utf-8")
    for _ in range(2):
        assert hd.throttled(SPEC, "PostToolUse", _payload(), str(project)) is False


def test_a_child_with_no_window_is_never_stamped(project):
    spec = {k: v for k, v in SPEC.items() if k != "min_interval_s"}
    for _ in range(2):
        assert hd.throttled(spec, "PostToolUse", _payload(), str(project)) is False
    assert _stamps(project) == []


def test_a_day_old_stamp_is_removed_when_the_next_new_one_is_made_and_a_fresh_one_stays(project):
    assert hd.throttled(SPEC, "PostToolUse", _payload(sid="old"), str(project), now=T0) is False
    assert hd.throttled(SPEC, "PostToolUse", _payload(sid="recent"), str(project), now=T0 + hd.THROTTLE_KEEP_S - 10) is False
    assert hd.throttled(SPEC, "PostToolUse", _payload(sid="new"), str(project), now=T0 + hd.THROTTLE_KEEP_S + 1) is False
    names = _stamps(project)
    assert not any(n.startswith("old.") for n in names)
    assert any(n.startswith("recent.") for n in names) and any(n.startswith("new.") for n in names)


# --------------------------------------------------------------------------- the dispatcher


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path / "rig")
    (r.root / "core" / "logs").mkdir(parents=True)
    return r


def _dispatch(rig, hooks, semantics, windowed, sid=SID, needles=None):
    """Run the dispatcher over scripted children. windowed: the behaviours that get a 60 s window; needles: {behaviour: list}."""
    reg = rig.registry([("Bash", hooks)])
    for h, name in zip(reg["hooks"]["PreToolUse"][0]["hooks"], hooks):
        if name in windowed:
            h["min_interval_s"] = 60
        if name in (needles or {}):
            h["needles"] = needles[name]
    rig.reset()
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    payload = json.dumps(payload_for("Bash", {"command": "ls"}, cwd="/srv/acme-mind", session_id=sid)).encode()
    code, out, err, anomalies = hd.dispatch("pre", payload, reg, env, semantics)
    return code, (json.loads(out) if out else None), anomalies


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_a_throttled_child_is_left_out_of_the_next_call_and_its_siblings_still_run(rig, semantics):
    _dispatch(rig, ["ok", "ok2"], semantics, {"ok"})
    assert sorted(rig.names()) == ["ok", "ok2"]
    _dispatch(rig, ["ok", "ok2"], semantics, {"ok"})
    assert rig.names() == ["ok2"]
    _dispatch(rig, ["ok", "ok2"], semantics, {"ok"}, sid="another-session")
    assert sorted(rig.names()) == ["ok", "ok2"]


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_a_call_whose_every_child_is_throttled_answers_nothing(rig, semantics):
    _dispatch(rig, ["ok"], semantics, {"ok"})
    assert _dispatch(rig, ["ok"], semantics, {"ok"}) == (0, None, []) and rig.names() == []


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_a_gate_that_declares_needles_is_judged_on_every_call_even_with_a_window(rig, semantics):
    for _ in range(2):
        code, doc, _ = _dispatch(rig, ["deny"], semantics, {"deny"}, needles={"deny": ["ls"]})
        assert rig.names() == ["deny"]
        assert doc["hookSpecificOutput"]["permissionDecision"] == "deny"


# --------------------------------------------------------------------------- the registry


def _all_hooks():
    return [(event, b.get("matcher"), h) for event in REGISTRY["hooks"] for b in REGISTRY["hooks"][event] for h in b["hooks"]]


def test_presence_tick_is_throttled_on_both_of_its_blocks():
    windows = sorted((event, h.get("min_interval_s")) for event, _, h in _all_hooks() if h["command"].endswith("/presence-tick.sh"))
    assert windows == [("PostToolUse", 60), ("PreToolUse", 60)]


def test_every_window_in_the_registry_is_one_the_dispatcher_applies():
    for event, matcher, h in _all_hooks():
        if "min_interval_s" in h:
            assert hd.throttle_window(h) is not None, (event, matcher, h["command"])


def test_select_children_carries_the_window():
    rows = [r for r in hr.select_children(REGISTRY, "PostToolUse", "Bash") if r["command"].endswith("/presence-tick.sh")]
    assert [r.get("min_interval_s") for r in rows] == [60]


# --------------------------------------------------------------------------- the liveness tick behind the window


def _presence_pre_spec():
    rows = [h for event, _, h in _all_hooks() if event == "PreToolUse" and h["command"].endswith("/presence-tick.sh")]
    assert len(rows) == 1
    return rows[0]


def _carrier_ages_at_call_starts(project, monkeypatch, gaps, carrier_age, windowed=True):
    """The carrier age each call STARTS with, for a worker Body whose PreToolUse calls come `gaps` seconds apart.

    The real throttle decides whether presence-tick starts; the real _shared_tick.maybe_tick decides whether it ticks.
    The tick's spawn is a no-op, and its stamp is moved onto the simulated clock, since touch() reads the real one."""
    import _shared_tick as st

    agent_session = project / "agents" / "worker" / "session"
    agent_session.mkdir(parents=True)
    (agent_session / f"body-heartbeat-{SID}.json").write_text("{}", encoding="utf-8")
    stamp = project / "core" / "logs" / "heartbeat-hook" / SID
    stamp.parent.mkdir(parents=True)
    stamp.touch()
    monkeypatch.setattr(st, "pytest_suppressed", lambda: False)
    monkeypatch.setattr(st, "spawn_detached", lambda *a, **k: None)
    clock = [T0]
    monkeypatch.setattr(st.time, "time", lambda: clock[0])
    os.utime(stamp, (T0 - carrier_age, T0 - carrier_age))
    spec = _presence_pre_spec() if windowed else {k: v for k, v in _presence_pre_spec().items() if k != "min_interval_s"}
    ages = []
    for gap in [0.0] + list(gaps):
        clock[0] += gap
        if not hd.throttled(spec, "PreToolUse", {"session_id": SID}, str(project), now=clock[0]):
            before = stamp.stat().st_mtime
            st.maybe_tick("worker", SID, agent_session, project, SCRIPTS, full_allowed=False, via="pre-tool")
            if stamp.stat().st_mtime != before:
                os.utime(stamp, (clock[0], clock[0]))
        ages.append(clock[0] - stamp.stat().st_mtime)
    return ages


def test_a_long_call_started_inside_the_window_starts_at_most_one_window_staler(project, monkeypatch):
    """Research desk, 2026-12-13: a long call (Agent, deep_think, an MCP tool) that starts within 60 s of another call gets no
    start tick, and the start tick exists for exactly such a call (g-375-80). Pinned: the call before it already ran the same
    600 s decision, so the long call starts with a carrier under 600 s + the window old. Desk's own case: 590 s at t=0, 640 at +50."""
    import _shared_tick as st

    window = _presence_pre_spec()["min_interval_s"]
    assert _carrier_ages_at_call_starts(project, monkeypatch, [50], 590) == [590, 640]
    assert window <= 60 and st.SHARED_HEARTBEAT_INTERVAL_S + window <= 660


@pytest.mark.parametrize("carrier_age", [0, 300, 540, 590, 599, 600, 601, 1200])
@pytest.mark.parametrize("gap", [1, 30, 59, 59.9, 60, 61, 120, 599, 601])
def test_no_call_starts_with_a_carrier_older_than_the_interval_plus_the_window(project, monkeypatch, carrier_age, gap):
    import _shared_tick as st

    bound = st.SHARED_HEARTBEAT_INTERVAL_S + _presence_pre_spec()["min_interval_s"]
    gaps = [gap, 50, 9, 600 - gap % 600, gap, 1, 58]
    ages = _carrier_ages_at_call_starts(project, monkeypatch, gaps, carrier_age)
    assert ages[0] < st.SHARED_HEARTBEAT_INTERVAL_S  # the first call is never throttled and ticks when due
    assert max(ages) < bound, ages
