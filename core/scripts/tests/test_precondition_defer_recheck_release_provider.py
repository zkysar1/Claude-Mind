"""Tests for the world release provider stage of precondition-defer-recheck.py ().

The sweep re-tests structured predicates and skips a prose defer as free-form, so a defer whose premise the world's own records end (a wait
on an announced freeze that a later post lifts) stayed deferred for hours. A world file, scripts/defer_release_provider.py, may now judge
those defers; the sweep applies its verdicts under guards that do not depend on the domain. What these tests pin:
  - an absent, unloadable or raising provider is a reported no-op and the sweep's own work stands;
  - a verdict is applied only to a candidate goal, only when it was judged on the defer text the goal still carries, and only with its
    note text and marker;
  - a note lands once per marker, through the field's compare-and-swap (the sha256 header), in the block goal-field-append.py composes;
  - a clear is written only after the note that keeps the defer text is on the goal, and then ONCE (defer_reason -> None);
  - a note write that raises fails that one goal, writes nothing for it, and the sweep goes on with the next;
  - a goal the structured path cleared, and a goal with a future deferred_until, never reach the provider;
  - dry-run writes nothing and reports would_*.

Hermetic: _rt.aspirations_read, _rt.aspirations_update_goal and _rt.rt_call are monkeypatched; the world is a tmp dir holding a stub
provider; the metrics log is a tmp file. No daemon, no store write.

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_precondition_defer_recheck_release_provider.py -q
"""
import hashlib
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _rt  # noqa: E402

_spec = importlib.util.spec_from_file_location("precondition_defer_recheck_g12256", SCRIPT_DIR / "precondition-defer-recheck.py")
SWEEP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SWEEP)

HEADER = "X-Mind-Expect-Field-Sha256"
OLD = (datetime.now() - timedelta(hours=5)).isoformat(timespec="seconds")
DEFER = "precondition_unmet: waits for freeze notice n-1 to be lifted"

# A provider that records what it was given, mutates its copy of every goal (the sweep must have handed it copies) and returns the
# verdicts a test wrote to verdicts.json next to it.
STUB = '''
import json
from pathlib import Path
HERE = Path(__file__).resolve().parent


def release_verdicts(goals, context):
    (HERE / "seen.json").write_text(json.dumps({"ids": [g["id"] for g in goals], "statuses": context["statuses"],
                                                "board_rows": context["board_rows"], "has_now": context["now"] is not None}))
    for g in goals:
        g["defer_reason"] = "mutated by the provider"
    spec = json.loads((HERE / "verdicts.json").read_text())
    if spec == "raise":
        raise RuntimeError("provider exploded")
    return spec
'''


def goal(gid="g-9-1", defer=DEFER, **over):
    g = {"id": gid, "status": "pending", "defer_reason": defer, "defer_reason_set_at": OLD, "progress_note": "earlier note",
         "verification": {}}
    g.update(over)
    return g


def verdict(g, action="clear", **over):
    v = {"goal_id": g["id"], "action": action, "defer_reason": g["defer_reason"], "reason": "the freeze is lifted",
         "holds": ["n-1"], "lift_posts": ["n-2"], "other_premises": [], "marker": "release-test-1",
         "note": "The freeze notice n-1 was lifted by n-2. Defer text before this note: " + g["defer_reason"]}
    v.update(over)
    return v


class Daemon:
    """The two daemon calls the sweep makes, recorded in one ordered list."""

    def __init__(self, goals, note_error=None, confirm=True, clear_error=False, clear_raises=None, confirm_clear=True, note_raises=None):
        self.goals, self.events = goals, []
        self.note_error, self.confirm, self.clear_error = note_error, confirm, clear_error
        self.clear_headers, self.clear_raises, self.confirm_clear, self.stderr = [], clear_raises or {}, confirm_clear, ""
        self.note_raises = note_raises or {}

    def read(self, source="world", active=False, **kw):
        asps = [{"id": "asp-9", "goals": self.goals}] if source == "world" else []
        return json.dumps({"aspirations": asps})

    def update_goal(self, goal_id, field, value, source="world"):
        if self.clear_error:
            raise _rt.RtError("refused", status=409, body='{"error":"gate_refused"}')
        self.events.append(("clear" if field == "defer_reason" else field, goal_id, value, source))
        return {"ok": True}

    def rt_call(self, method, path, query=None, body=None, headers=None):
        assert (method, path) == ("POST", "/v1/aspirations/update-goal"), (method, path)
        if query["field"] == "defer_reason":  # the release stage's clear carries the compare on the judged defer text (item c)
            if query["id"] in self.clear_raises:
                raise self.clear_raises[query["id"]]  # a reply the typed client cannot parse escapes as a plain exception, not RtError
            if self.clear_error:
                raise _rt.RtError("refused", status=409, body='{"error":"gate_refused"}')
            self.clear_headers.append(dict(headers or {}))
            self.events.append(("clear", query["id"], json.loads(body), query["source"]))
            if not self.confirm_clear:     # a daemon that predates the field precondition ignores the header and answers 200 (guard-5505)
                return json.dumps({"ok": True})
            return json.dumps({"ok": True, "precondition": {"checked": True, "sha256": headers[HEADER]}})
        if query["id"] in self.note_raises:
            raise self.note_raises[query["id"]]  # as clear_raises does for the clear: a plain exception out of the client, not an RtError
        if self.note_error:
            raise _rt.RtError("refused", status=409, body=json.dumps({"error": "field_precondition_failed", "detail": "stale"}))
        self.events.append(("note", query["id"], json.loads(body), dict(query), dict(headers)))
        if not self.confirm:
            return json.dumps({"ok": True})
        return json.dumps({"ok": True, "precondition": {"checked": True, "sha256": headers[HEADER]}})


def run(monkeypatch, capsys, tmp_path, goals, verdicts, apply=True, stub=STUB, **daemon_kw):
    """One main() pass over goals with a provider that returns verdicts. -> (result, daemon, metrics rows, what the provider saw)"""
    (tmp_path / "scripts").mkdir(exist_ok=True)
    if stub is not None:
        (tmp_path / "scripts" / "defer_release_provider.py").write_text(stub)
    (tmp_path / "scripts" / "verdicts.json").write_text(json.dumps(verdicts))
    daemon = Daemon(goals, **daemon_kw)
    metrics = tmp_path / "metrics.jsonl"
    monkeypatch.setattr(SWEEP, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(_rt, "aspirations_read", daemon.read)
    monkeypatch.setattr(_rt, "aspirations_update_goal", daemon.update_goal)
    monkeypatch.setattr(_rt, "rt_call", daemon.rt_call)
    monkeypatch.setattr(sys, "argv", ["precondition-defer-recheck.py", "--metrics-log", str(metrics)] + (["--apply"] if apply else []))
    assert SWEEP.main() == 0
    captured = capsys.readouterr()
    daemon.stderr = captured.err      # kept for the loud-failure assertions: this read consumes both streams
    result = json.loads(captured.out)
    rows = [json.loads(ln) for ln in metrics.read_text().splitlines()] if metrics.exists() else []
    seen_path = tmp_path / "scripts" / "seen.json"
    return result, daemon, rows, (json.loads(seen_path.read_text()) if seen_path.exists() else None)


# --- the provider itself: absent, broken, raising ---------------------------------------------------

def test_an_absent_provider_is_a_no_op(monkeypatch, capsys, tmp_path):
    g = goal()
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g], [], stub=None)
    assert result["release_provider"]["status"] == "absent" and result["release_provider"]["error"] is None
    assert result["cleared"] == 0 and result["would_clear"] == [] and daemon.events == []
    assert result["eligible"] == 1 and result["skipped_free_form"] == 1       # the sweep's own accounting is untouched
    assert [r for r in rows if r["type"] == "run_summary"][0]["release_provider"] == "absent"


@pytest.mark.parametrize("stub,expect", [
    ("def release_verdicts(:\n", "error: SyntaxError"),
    ("x = 1\n", "defines no release_verdicts()"),
    (STUB, "RuntimeError: provider exploded"),
])
def test_a_broken_or_raising_provider_is_reported_and_the_sweep_goes_on(monkeypatch, capsys, tmp_path, stub, expect):
    g = goal()
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g], "raise", stub=stub)
    rel = result["release_provider"]
    assert rel["status"] == "error" and expect in rel["error"]
    assert result["cleared"] == 0 and daemon.events == [] and result["eligible"] == 1
    assert [r for r in rows if r["type"] == "run_summary"][0]["release_provider"] == "error"


# --- what reaches the provider ----------------------------------------------------------------------

def test_only_candidates_the_structured_path_left_reach_the_provider_and_they_are_copies(monkeypatch, capsys, tmp_path):
    left = goal("g-9-1")
    future = goal("g-9-2", deferred_until=(datetime.now() + timedelta(days=3)).isoformat(timespec="seconds"))
    fresh = goal("g-9-3", defer_reason_set_at=datetime.now().isoformat(timespec="seconds"))     # younger than the sweep's minimum age
    plain = goal("g-9-4", defer="a prose defer without the prefix")
    cleared = goal("g-9-5", verification={"preconditions": [{"type": "stub_pass", "id": "pc-1"}]})
    monkeypatch.setattr(SWEEP, "_evaluate_goals",
                        lambda pcs, workers: [[SimpleNamespace(passed=True, type="stub_pass", predicate_id="pc-1", reason="ok")] if p else []
                                              for p in pcs])
    result, daemon, rows, seen = run(monkeypatch, capsys, tmp_path, [left, future, fresh, plain, cleared], [], apply=False)
    assert "g-9-5" in result["would_clear"]                        # the structured path's own clear
    assert seen["ids"] == ["g-9-1"]                                # and only the goal it left goes to the provider
    assert seen["has_now"] is True and seen["board_rows"] is None
    assert seen["statuses"] == {g["id"]: "pending" for g in (left, future, fresh, plain, cleared)}
    assert left["defer_reason"] == DEFER                           # the provider mutated its copy, not the sweep's goal


# --- clear ------------------------------------------------------------------------------------------

def test_a_clear_verdict_in_dry_run_writes_nothing(monkeypatch, capsys, tmp_path):
    g = goal()
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g)], apply=False)
    rel = result["release_provider"]
    assert rel["status"] == "ok" and rel["would_clear"] == ["g-9-1"] and rel["cleared"] == []
    assert result["would_clear"] == ["g-9-1"] and result["cleared"] == 0 and daemon.events == []
    assert [d["action"] for d in result["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")] == ["release_would_clear"]
    assert not [r for r in rows if r["type"] == "precondition_defer_cleared"]


def test_a_clear_verdict_writes_the_note_first_then_clears_once_and_logs_the_before_state(monkeypatch, capsys, tmp_path):
    g = goal()
    v = verdict(g)
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g], [v])
    assert [e[0] for e in daemon.events] == ["note", "clear"]                       # the before-state is on the goal before the defer goes
    note = daemon.events[0]
    assert note[1] == "g-9-1" and note[3] == {"id": "g-9-1", "field": "progress_note", "source": "world"}
    assert note[4] == {HEADER: hashlib.sha256(b"earlier note").hexdigest()}          # compare-and-swap on the text this read held
    assert note[2] == "earlier note\n\n" + v["note"] + "\n[appended:release-test-1]"  # goal-field-append's block: its compose() and sentinel
    assert daemon.events[1] == ("clear", "g-9-1", None, "world")                     # ONE write, null (guard-5211, )
    assert daemon.clear_headers == [{HEADER: hashlib.sha256(DEFER.encode("utf-8")).hexdigest()}]  # the compare on the judged defer text (item c)
    assert result["cleared"] == 1 and result["would_clear"] == ["g-9-1"] and result["release_provider"]["cleared"] == ["g-9-1"]
    logged = [r for r in rows if r["type"] == "precondition_defer_cleared"]
    assert len(logged) == 1 and logged[0]["goal_id"] == "g-9-1"
    assert logged[0]["clear_reason"] == "release_provider" and logged[0]["release_marker"] == "release-test-1"
    assert logged[0]["defer_reason_before"] == DEFER and logged[0]["age_hours_at_clear"] > 4
    summary = [r for r in rows if r["type"] == "run_summary"][0]
    assert summary["cleared"] == 1 and summary["release_cleared"] == 1 and summary["release_provider"] == "ok"
    assert [d["action"] for d in result["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")] == ["release_cleared"]


def test_a_clear_whose_note_is_already_on_the_goal_clears_without_a_second_note(monkeypatch, capsys, tmp_path):
    g = goal(progress_note="earlier note\n\nthe note\n[appended:release-test-1]")
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g)])
    assert [e[0] for e in daemon.events] == ["clear"] and result["cleared"] == 1


def test_a_clear_that_fails_is_loud_and_not_logged(monkeypatch, capsys, tmp_path):
    g = goal()
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g)], clear_error=True)
    rel = result["release_provider"]
    assert rel["failed"] == ["g-9-1"] and rel["cleared"] == [] and result["cleared"] == 0
    row = [d for d in result["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")][0]
    assert row["action"] == "release_clear_failed" and "gate_refused" in row["error"]
    assert not [r for r in rows if r["type"] == "precondition_defer_cleared"]
    assert "release clear FAILED for g-9-1" in daemon.stderr      # this line ended in "or True" and could not fail


def test_a_clear_the_daemon_does_not_confirm_is_reported_failed_not_cleared(monkeypatch, capsys, tmp_path):
    # review finding of : _clear_defer sent the compare header and never read the echo, so a daemon that ignored the header
    # would have wiped the defer unchecked and the sweep would have logged a clear
    g = goal()
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g)], confirm_clear=False)
    rel = result["release_provider"]
    assert rel["failed"] == ["g-9-1"] and rel["cleared"] == [] and result["cleared"] == 0
    row = [d for d in result["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")][0]
    assert row["action"] == "release_clear_failed" and "did not confirm its compare" in row["error"]
    assert not [r for r in rows if r["type"] == "precondition_defer_cleared"]
    assert "release clear FAILED for g-9-1" in daemon.stderr


def test_a_non_json_reply_on_the_clear_fails_one_goal_and_the_sweep_goes_on(monkeypatch, capsys, tmp_path):
    g1, g2 = goal("g-9-1"), goal("g-9-2")
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g1, g2], [verdict(g1), verdict(g2, marker="release-test-2")],
                                  clear_raises={"g-9-1": json.JSONDecodeError("Expecting value", "", 0)})
    rel = result["release_provider"]
    assert rel["failed"] == ["g-9-1"] and rel["cleared"] == ["g-9-2"]
    row = [d for d in result["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")][0]
    assert row["action"] == "release_clear_failed" and "JSONDecodeError" in row["error"]
    assert [r["goal_id"] for r in rows if r["type"] == "precondition_defer_cleared"] == ["g-9-2"]


# --- note -------------------------------------------------------------------------------------------

def test_a_note_verdict_keeps_the_defer_and_is_idempotent(monkeypatch, capsys, tmp_path):
    g = goal()
    v = verdict(g, "note", other_premises=["goal g-7-7"])
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g], [v])
    assert [e[0] for e in daemon.events] == ["note"]                                 # no clear
    rel = result["release_provider"]
    assert rel["noted"] == ["g-9-1"] and rel["cleared"] == [] and result["cleared"] == 0 and result["would_clear"] == []
    assert not [r for r in rows if r["type"] == "precondition_defer_cleared"]
    # the next pass reads the sentinel as a whole line of the field and writes nothing
    again = goal(progress_note=daemon.events[0][2])
    result2, daemon2, _, _ = run(monkeypatch, capsys, tmp_path, [again], [v])
    assert daemon2.events == [] and result2["release_provider"]["noted"] == []
    assert [d["action"] for d in result2["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")] == ["release_note_present"]


def test_a_note_verdict_in_dry_run_reports_would_note(monkeypatch, capsys, tmp_path):
    g = goal()
    result, daemon, _, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g, "note")], apply=False)
    assert result["release_provider"]["would_note"] == ["g-9-1"] and daemon.events == []


def test_a_note_on_a_goal_with_no_note_yet_starts_the_field(monkeypatch, capsys, tmp_path):
    g = goal()
    g.pop("progress_note")
    result, daemon, _, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g, "note")])
    assert daemon.events[0][2].startswith("The freeze notice") and daemon.events[0][4] == {HEADER: hashlib.sha256(b"").hexdigest()}


# --- refusals ---------------------------------------------------------------------------------------

def test_a_note_conflict_blocks_the_clear_and_nothing_is_written(monkeypatch, capsys, tmp_path):
    g = goal()
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g)], note_error=True)
    rel = result["release_provider"]
    assert rel["failed"] == ["g-9-1"] and rel["cleared"] == [] and rel["would_clear"] == []
    assert daemon.events == [] and not [r for r in rows if r["type"] == "precondition_defer_cleared"]
    row = [d for d in result["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")][0]
    assert row["action"] == "release_clear_failed" and "field_precondition_failed" in row["error"]


@pytest.mark.parametrize("action,done", [("clear", "cleared"), ("note", "noted")])
def test_a_note_write_that_raises_fails_one_goal_and_the_sweep_goes_on(monkeypatch, capsys, tmp_path, action, done):
    # review note D1 of : the apply half's catch covers the NOTE write as well as the clear, and only the clear had a test. The
    # exception is not an RtError, which _append_goal_note catches itself, so only the catch in _run_release_provider stands between one
    # goal's bad reply and a stopped sweep
    g1, g2 = goal("g-9-1"), goal("g-9-2")
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [g1, g2],
                                  [verdict(g1, action), verdict(g2, action, marker="release-test-2")],
                                  note_raises={"g-9-1": ConnectionResetError("reset by peer")})
    rel = result["release_provider"]
    assert rel["failed"] == ["g-9-1"] and rel[done] == ["g-9-2"]
    row = [d for d in result["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")][0]
    assert row["action"] == "release_%s_failed" % action and "ConnectionResetError" in row["error"]
    assert [e[:2] for e in daemon.events if e[1] == "g-9-1"] == []                  # nothing written for the goal whose note write raised
    assert "release %s NOT applied for g-9-1" % action in daemon.stderr
    assert [r["goal_id"] for r in rows if r["type"] == "precondition_defer_cleared"] == (["g-9-2"] if action == "clear" else [])


def test_a_compare_the_daemon_did_not_confirm_blocks_the_clear(monkeypatch, capsys, tmp_path):
    g = goal()
    result, daemon, _, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g)], confirm=False)
    assert result["release_provider"]["failed"] == ["g-9-1"] and [e[0] for e in daemon.events] == ["note"]


def test_a_field_at_the_rotation_bound_is_left_to_the_canonical_appender(monkeypatch, capsys, tmp_path):
    g = goal(progress_note="x" * 40000)
    result, daemon, _, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g)])
    assert daemon.events == [] and result["release_provider"]["failed"] == ["g-9-1"]
    row = [d for d in result["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")][0]
    assert "rotation bound" in row["error"] and "goal-field-append.sh" in row["error"]


def test_a_verdict_judged_on_another_defer_text_is_refused(monkeypatch, capsys, tmp_path):
    g = goal()
    result, daemon, _, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g, defer_reason="precondition_unmet: an older text")])
    assert daemon.events == [] and result["release_provider"]["refused"][0]["goal_id"] == "g-9-1"
    assert "no longer carries" in result["release_provider"]["refused"][0]["why"]


@pytest.mark.parametrize("bad", [
    {"goal_id": "g-0-0"},                      # not a candidate
    {"action": "delete"},                      # an action the sweep does not know
    {"note": ""},                              # a clear carries its note
    {"marker": None},                          # and its marker
    "not a dict",
])
def test_a_malformed_verdict_is_refused_and_nothing_is_written(monkeypatch, capsys, tmp_path, bad):
    g = goal()
    v = bad if isinstance(bad, str) else verdict(g, **bad)
    result, daemon, _, _ = run(monkeypatch, capsys, tmp_path, [g], [v])
    assert daemon.events == [] and len(result["release_provider"]["refused"]) == 1 and result["cleared"] == 0


def test_a_keep_verdict_is_reported_and_writes_nothing(monkeypatch, capsys, tmp_path):
    g = goal()
    result, daemon, _, _ = run(monkeypatch, capsys, tmp_path, [g], [verdict(g, "keep", marker=None, note=None, reason="the freeze is still in force")])
    rel = result["release_provider"]
    assert rel["kept"] == ["g-9-1"] and daemon.events == [] and result["cleared"] == 0
    assert [d["action"] for d in result["details"] if d["goal_id"] == "g-9-1" and d["action"].startswith("release")] == ["release_keep"]


def test_run_summary_carries_the_lane_wall_s(monkeypatch, capsys, tmp_path):
    """: the defer-recheck lane's wall on its own run_summary row.
    The ring reader in iteration-open reads cleared from this row; wall_s makes
    the lane's wall a read too, never a re-derivation. Monotonic-rounded, >= 0."""
    result, daemon, rows, _ = run(monkeypatch, capsys, tmp_path, [goal()], [], stub=None)
    summary = [r for r in rows if r["type"] == "run_summary"][0]
    assert "wall_s" in summary, "the run_summary row must carry the lane wall"
    wall = summary["wall_s"]
    assert isinstance(wall, (int, float)) and wall >= 0, \
        "wall_s is a monotonic-rounded elapsed seconds, never null/negative"


def test_the_result_names_every_release_key_the_battery_and_readers_rely_on(monkeypatch, capsys, tmp_path):
    result, _, _, _ = run(monkeypatch, capsys, tmp_path, [goal()], [], stub=None)
    assert set(result["release_provider"]) == {"status", "error", "would_clear", "cleared", "would_note", "noted", "kept", "failed", "refused"}
    for key in ("scanned", "eligible", "evaluated", "skipped_free_form", "skipped_uncovered_gate", "uncovered_gate_goals", "cleared",
                "would_clear", "details", "apply", "metrics_log"):
        assert key in result
