"""test_recurring_precondition_sweep_wake_gate.py —  regression.

A Body releases a RECURRING goal not-due with a stored command_succeeds wait
(probe with --safety-after net). The sweep used to shelve it as soon as the wait
failed once: lastAchievedAt := now, so the goal read not-due for a full interval
even when the wait passed minutes later — the shelve DEFEATED the worker's wake.
Measured twice on g-370-09 (2026-11-29 and 2026-12-11: shelved 21:13:42 with
last_shelve_reason precondition:command_succeeds while a wait that passed at
13:58Z the next day had already landed).

Fix under test: a command_succeeds gate carries `wake: true` when the command is
the goal's release mechanism (its probe, its answer, its safety-after net), so a
failure means "still waiting", not "stale": the record stays untouched and the
goal is counted `waiting`, exactly like a closed after_time gate. A `wake_after`
field (a past ISO time) on such a gate re-arms the shelve as a safety net, the
way the opening-probe's --safety-after net bounds its own answer.

Matched pairs pin the shape both ways (guard-2319): the wake gate writes nothing
AND an unmarked command gate still shelves, so "wrote nothing" cannot be a
vacuous result of the goal never being evaluated.

Hermetic in the same way as test_recurring_precondition_sweep_time_gate.py: the
queue is a tmp file handed in through `_source_paths` and `_update_goal_field` is
monkeypatched, so no write reaches a store. The wake commands point at a tmp
sentinel that does not exist (fail closed), so no real probe runs.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
SWEEP_PY = CORE_SCRIPTS / "recurring-precondition-sweep.py"

sys.path.insert(0, str(CORE_SCRIPTS))
from predicate import TYPE_ALIASES  # noqa: E402

_ABSENT = str(Path(__file__).resolve().parent / "definitely-not-here-wake-gate.sentinel")


def _load_sweep_module():
    spec = importlib.util.spec_from_file_location("_rps_wake_gate_under_test", SWEEP_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _iso(delta_hours: float) -> str:
    return (datetime.now() + timedelta(hours=delta_hours)).replace(microsecond=0).isoformat()


def _command_gate(*, wake=False, wake_after=None, pid="pc-wake") -> dict:
    """A command gate whose command runs and fails with rc 1.

    The command must start with an ALLOWED_COMMAND_PREFIXES entry
    (predicate._command_allowed), so the shape is `bash core/scripts/<sentinel>
    || exit 1`: the sentinel never exists (rc 127 from bash) but the wrapper
    turns the whole command's rc into 1 — a MEASURED failure, not a launch
    failure (126/127), so the sweep reaches the shelve path. cwd is
    PROJECT_ROOT when the predicate evaluates, so the relative path resolves.
    """
    p = {"type": "command_succeeds",
         "command": "bash core/scripts/definitely-not-here-wake-gate.sentinel || exit 1",
         "id": pid}
    if wake:
        p["wake"] = True
    if wake_after is not None:
        p["wake_after"] = wake_after
    return p


def _recurring_goal(goal_id: str, *, preconditions=None, interval_hours: float = 24) -> dict:
    """A recurring goal past its time gate (48 h elapsed on a 24 h interval)."""
    return {
        "id": goal_id,
        "title": "Recurring, past gate",
        "status": "pending",
        "priority": "MEDIUM",
        "recurring": True,
        "interval_hours": interval_hours,
        "achievedCount": 3,
        "lastAchievedAt": _iso(-48),
        "verification": {"preconditions": preconditions},
    }


@pytest.fixture()
def run_sweep(monkeypatch, tmp_path):
    def _run(goals: list[dict], capsys):
        queue = tmp_path / "aspirations.jsonl"
        asp = {"id": "asp-test", "title": "Test", "status": "active",
               "scope": "maintenance", "goals": goals}
        queue.write_text(json.dumps(asp) + "\n", encoding="utf-8")
        mod = _load_sweep_module()
        writes: list[tuple] = []

        def fake_update(goal_id, source, field, value, dry_run):
            writes.append((goal_id, field, value))
            return True

        monkeypatch.setattr(mod, "_update_goal_field", fake_update)
        monkeypatch.setattr(mod, "_source_paths", lambda: iter([("world", queue)]))
        monkeypatch.setattr(sys, "argv", ["recurring-precondition-sweep.py"])
        rc = mod.main()
        out = capsys.readouterr().out.splitlines()
        return rc, writes, out

    return _run


def _fields_for(writes, goal_id) -> dict:
    return {f: v for g, f, v in writes if g == goal_id}


# ── a wake gate that is still pending leaves the record untouched ─────────────


def test_pending_wake_gate_on_a_never_answered_wait_writes_nothing(run_sweep, capsys):
    """The measured shape: recurring goal, command wait marked wake, wait still false."""
    rc, writes, out = run_sweep(
        [_recurring_goal("g-wake", preconditions=[_command_gate(wake=True)])], capsys)
    assert rc == 0
    # NON-VACUITY: the goal was found and its gate evaluated.
    assert any("waiting g-wake (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-wake") == {}, (
        f"a pending wake gate shelved the goal, defeating the worker's wake: {writes}"
    )


def test_a_failing_unmarked_command_gate_still_shelves(run_sweep, capsys):
    """Matched control: an unmarked command gate that fails shelves exactly as before."""
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-plain", preconditions=[_command_gate(wake=False, pid="pc-plain")])],
        capsys)
    fields = _fields_for(writes, "g-plain")
    assert {"lastAchievedAt", "last_shelved_at", "last_shelve_reason"} <= set(fields), writes
    assert fields["last_shelve_reason"] == "precondition:command_succeeds", fields
    assert not any("waiting" in ln for ln in out), out


def test_wake_gate_and_plain_gate_in_one_list_leave_the_goal_unshelved(run_sweep, capsys):
    """fail_fast stops at the first failure; a wake gate listed first must not shelve."""
    w, p = _command_gate(wake=True, pid="pc-w"), _command_gate(wake=False, pid="pc-p")
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-mix", preconditions=[w, p])], capsys)
    assert any("waiting g-mix (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-mix") == {}, writes


def test_wake_gate_in_fire_when_leaves_the_goal_unshelved(run_sweep, capsys):
    """fire_when carries the wake marker just like verification.preconditions do."""
    fw = _command_gate(wake=True, pid="ignored")
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-fw", preconditions=None)], capsys)  # placeholder, replaced below
    # Rebuild with fire_when (the goal helper only wires verification.preconditions).
    g = _recurring_goal("g-fw", preconditions=None)
    g["fire_when"] = fw
    _rc2, writes2, out2 = run_sweep([g], capsys)
    assert any("waiting g-fw (world)" in ln for ln in out2), out2
    assert _fields_for(writes2, "g-fw") == {}, writes2


def test_a_passing_wake_gate_lets_the_goal_fire(run_sweep, capsys, tmp_path):
    """A wake gate whose command succeeds is not a pending wait: the goal fires."""
    ok_test = tmp_path / "test_ok.py"
    ok_test.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    g = _recurring_goal("g-fires", preconditions=[
        {"type": "command_succeeds", "command": f"py -3 -m pytest {ok_test} -q",
         "wake": True, "id": "pc-ok"}])
    _rc, writes, out = run_sweep([g], capsys)
    assert _fields_for(writes, "g-fires") == {}, writes
    assert not any("waiting" in ln for ln in out), out


# ── wake_after is the safety net, not a free pass ────────────────────────────


def test_wake_gate_past_its_wake_after_is_shelved(run_sweep, capsys):
    """A wake whose safety-after net has PASSED is no longer waiting: shelve as before."""
    g = _recurring_goal("g-net", preconditions=[
        _command_gate(wake=True, wake_after=_iso(-1))])
    _rc, writes, out = run_sweep([g], capsys)
    fields = _fields_for(writes, "g-net")
    assert fields.get("last_shelve_reason") == "precondition:command_succeeds", writes
    assert not any("waiting" in ln for ln in out), out


def test_wake_gate_before_its_wake_after_still_waits(run_sweep, capsys):
    """The net lies in the future: the goal keeps waiting until it arrives."""
    g = _recurring_goal("g-future", preconditions=[
        _command_gate(wake=True, wake_after=_iso(24))])
    _rc, writes, out = run_sweep([g], capsys)
    assert any("waiting g-future (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-future") == {}, writes


def test_unreadable_wake_after_keeps_the_shelve(run_sweep, capsys):
    """A bad wake_after is not a known net time: it fails closed and shelves as before."""
    g = _recurring_goal("g-bad", preconditions=[
        _command_gate(wake=True, wake_after="not-a-time")])
    _rc, writes, out = run_sweep([g], capsys)
    fields = _fields_for(writes, "g-bad")
    assert fields.get("last_shelve_reason") == "precondition:command_succeeds", writes
    assert not any("waiting" in ln for ln in out), out


def test_a_plain_gate_past_its_wake_after_is_unaffected(run_sweep, capsys):
    """wake_after without the wake marker changes nothing: the gate shelves as before."""
    g = _recurring_goal("g-nomarker", preconditions=[
        _command_gate(wake=False, wake_after=_iso(-1), pid="pc-nm")])
    _rc, writes, out = run_sweep([g], capsys)
    fields = _fields_for(writes, "g-nomarker")
    assert fields.get("last_shelve_reason") == "precondition:command_succeeds", writes
    assert not any("waiting" in ln for ln in out), out


# ── output compatibility ───────────────────────────────────────────────────────


def test_summary_line_appends_waiting_and_keeps_the_battery_substring(run_sweep, capsys):
    """precheck-deferrable-battery greps `skipped_on_error=[1-9]`; `waiting=N` is appended only when N > 0."""
    _rc, _writes, out = run_sweep(
        [
            _recurring_goal("g-wait", preconditions=[_command_gate(wake=True)]),
            _recurring_goal("g-plain", preconditions=[_command_gate(wake=False, pid="pc-p2")]),
        ],
        capsys,
    )
    assert out[-1] == "[precondition-sweep] advanced=1 skipped_on_error=0 waiting=1", out

# ── a wake_after with a timezone, and gates with no id (research desk, 2026-12-13) ──


def _utc_iso(delta_hours: float, suffix: str = "Z") -> str:
    from datetime import timezone
    t = datetime.now(timezone.utc) + timedelta(hours=delta_hours)
    return t.replace(microsecond=0, tzinfo=None).isoformat() + suffix


def test_wake_after_with_a_timezone_is_compared_not_a_crash(run_sweep, capsys):
    """fromisoformat reads a trailing Z or +00:00 as an aware time; comparing it with a
    naive now() raised TypeError and aborted the whole sweep. A future net still waits
    and a past one shelves, whichever way the time is written."""
    ahead = _recurring_goal("g-tz-ahead", preconditions=[
        _command_gate(wake=True, wake_after=_utc_iso(24, "Z"), pid="pc-tz1")])
    past = _recurring_goal("g-tz-past", preconditions=[
        _command_gate(wake=True, wake_after=_utc_iso(-1, "+00:00"), pid="pc-tz2")])
    rc, writes, out = run_sweep([ahead, past], capsys)
    assert rc == 0
    assert any("waiting g-tz-ahead (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-tz-ahead") == {}, writes
    assert _fields_for(writes, "g-tz-past").get("last_shelve_reason") == \
        "precondition:command_succeeds", writes


def test_an_idless_failing_gate_is_not_read_as_an_idless_wake_gate(run_sweep, capsys):
    """With no ids, the failed result's predicate_id (None) matched the FIRST id-less gate,
    here a passing wake gate, so a goal whose failing gate is a plain stale gate was
    counted waiting and never shelved. An id that does not single out one gate is not
    resolved, and the shelve keeps its behaviour."""
    # Passes: the sentinel is absent, and the wrapper turns that into rc 0.
    wake_ok = {"type": "command_succeeds", "wake": True,
               "command": "bash core/scripts/definitely-not-here-wake-gate.sentinel || exit 0"}
    plain = _command_gate(wake=False)
    del plain["id"]
    g = _recurring_goal("g-noids", preconditions=[wake_ok, plain])
    _rc, writes, out = run_sweep([g], capsys)
    assert not any("waiting g-noids" in ln for ln in out), out
    assert _fields_for(writes, "g-noids").get("last_shelve_reason") == \
        "precondition:command_succeeds", writes


def test_a_lone_idless_wake_gate_still_waits(run_sweep, capsys):
    """Matched control: one id-less gate is resolved without an id, so a pending wake
    with no id keeps waiting as before."""
    w = _command_gate(wake=True)
    del w["id"]
    _rc, writes, out = run_sweep([_recurring_goal("g-lone", preconditions=[w])], capsys)
    assert any("waiting g-lone (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-lone") == {}, writes


# ── a gate stored under an aliased type ──────────────────────────────────────

_COMMAND_ALIASES = sorted(a for a, t in TYPE_ALIASES.items() if t == "command_succeeds")


@pytest.mark.parametrize("alias", _COMMAND_ALIASES)
@pytest.mark.parametrize("where", ["preconditions", "fire_when"])
def test_a_pending_wake_gate_stored_under_an_alias_still_waits(run_sweep, capsys, alias, where):
    """The evaluator reports the canonical type while the stored gate keeps its own
    spelling, so matching the two raw shelved every pending wake gate not stored as
    `command_succeeds`."""
    gate = dict(_command_gate(wake=True), type=alias)
    g = _recurring_goal("g-alias", preconditions=[gate] if where == "preconditions" else None)
    if where == "fire_when":
        g["fire_when"] = gate
    _rc, writes, out = run_sweep([g], capsys)
    assert any("waiting g-alias (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-alias") == {}, writes


def test_an_unmarked_gate_stored_under_an_alias_still_shelves(run_sweep, capsys):
    """Matched control: the alias alone is no wake marker."""
    gate = dict(_command_gate(wake=False, pid="pc-alias-plain"), type="command_check")
    _rc, writes, out = run_sweep([_recurring_goal("g-alias-plain", preconditions=[gate])], capsys)
    assert _fields_for(writes, "g-alias-plain").get("last_shelve_reason") == \
        "precondition:command_succeeds", writes
    assert not any("waiting" in ln for ln in out), out
