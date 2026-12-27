"""A close-review REJECT must not leave its goal hidden behind the review wait ().

The 2026-12-17 shape: the releasing Body held a pending goal behind a `precondition_unmet` defer
naming a close-review APPROVE, and a hand-written wait script that opened only on an APPROVE. The
REJECT landed, nothing opened, and the rework reached no seat for hours. The replay below runs the
real setter, predicate, verdict writer, defer sweep, not-due hold and selector on one in-memory
goal; only store I/O is faked. STORAGE_BACKEND=local and CLOSE_REVIEW_LEDGER_DIR=tmp_path keep
every verdict in tmp (guard-955).
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import importlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector.py needs MIND_AGENT to load; restore so it cannot leak (rb-1096, guard-588).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

import predicate  # noqa: E402
import reducer_selection_policy as policy  # noqa: E402


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SETTER = _load("goal_precondition_set_rvw", "goal-precondition-set.py")
VERDICT = _load("close_review_verdict_rvw", "close-review-verdict.py")
SWEEP = _load("precondition_defer_recheck_rvw", "precondition-defer-recheck.py")
RELEASE = _load("worker_release_rvw", "worker-release.py")

GID = "g-900-01"
DEFER = "precondition_unmet: a close review APPROVE by a seat that is not the author"


def _iso(hours_ago):
    return (dt.datetime.now() - dt.timedelta(hours=hours_ago)).isoformat(timespec="seconds")


@pytest.fixture(autouse=True)
def _ledger(monkeypatch, tmp_path):
    monkeypatch.setenv("CLOSE_REVIEW_LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setattr(gs, "AGENT_NAME", "bravo")
    monkeypatch.setattr(gs, "routes_away_from",
                        lambda ia, me: ia not in (None, "", "either", "any", me))
    return tmp_path


class _Store:
    """One goal record: the setter's read and write seam, the sweep's queue and clear."""

    def __init__(self, goal):
        self.goal = goal
        self.routed = []

    def setter_run(self, argv, input=None, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            return subprocess.CompletedProcess(argv, 0, json.dumps([self.goal]), "")
        if "aspirations-update-goal.sh" in joined:
            self.goal["verification"] = json.loads(input)
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.goal), "")
        raise AssertionError(f"unexpected setter call: {joined}")

    def clear_defer(self, source, goal_id, expect_defer_reason=None):
        assert goal_id == self.goal["id"]
        self.goal.pop("defer_reason", None)
        self.goal.pop("defer_reason_set_at", None)
        return True, None

    def verdict_run(self, argv, **kw):
        """The verdict writer's two subprocess calls: the sweep (run for real, in this
        process, against this goal) and goal-field-append (captured)."""
        paths = [str(a) for a in argv]
        sweep = [i for i, a in enumerate(paths) if a.endswith("precondition-defer-recheck.sh")]
        if sweep:
            out = io.StringIO()
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(sys, "argv", ["precondition-defer-recheck.py", *paths[sweep[0] + 1:]])
                mp.setattr(SWEEP, "_read_goals",
                           lambda s: [dict(self.goal, _source=s)] if s == "world" else [])
                mp.setattr(SWEEP, "_clear_defer", self.clear_defer)
                mp.setattr(SWEEP, "_append_metric", lambda *a, **k: None)
                mp.setattr(SWEEP, "_run_release_provider", lambda *a, **k: {
                    "details": [], "would_clear": [], "cleared": [], "noted": [], "status": "absent"})
                with contextlib.redirect_stdout(out):
                    rc = SWEEP.main()
            return subprocess.CompletedProcess(argv, rc, out.getvalue().encode("utf-8"), b"")
        if any(a.endswith("goal-field-append.sh") for a in paths):
            self.routed.append(kw["input"].decode("utf-8"))
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        raise AssertionError(f"unexpected verdict call: {paths}")


def _goal(**extra):
    """A pending, claimed goal that excludes its author from the read (check C)."""
    g = {"id": GID, "title": "Parked behind a close review", "status": "pending",
         "priority": "HIGH", "skill": None, "category": "test", "not_by": ["alpha"],
         "claimed_by": "alpha", "claimed_at": _iso(2),
         "verification": {"outcomes": ["a close review by a seat that is not the author"],
                          "checks": []}}
    g.update(extra)
    return g


def _store_wait(monkeypatch, capsys, store, entry):
    monkeypatch.setattr(SETTER._gfa, "_run", store.setter_run)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(entry)))
    try:
        rc = SETTER.main(["--source", "world", GID, "--entry-stdin"])
    except SystemExit as exc:
        rc = exc.code
    out, err = capsys.readouterr()
    assert rc == 0, out + err
    return out


def _release(store, *, defer=True):
    """The releasing Body's two writes after the stored wait: the defer, then the release."""
    if defer:
        store.goal.update(defer_reason=DEFER, defer_reason_set_at=_iso(1))
    store.goal.pop("claimed_by")
    store.goal.pop("claimed_at")
    store.goal["release_negatives"] = [{"kind": "not-due", "at": _iso(1)}]


def _review(monkeypatch, store, *flags):
    monkeypatch.setattr(VERDICT._gate(), "load_goal", lambda gid, source: copy.deepcopy(store.goal))
    monkeypatch.setattr(VERDICT._gate(), "bound_agent", lambda: "bravo")
    monkeypatch.setattr(VERDICT, "subprocess", types.SimpleNamespace(
        run=store.verdict_run, SubprocessError=subprocess.SubprocessError))
    return VERDICT.main(["--goal", GID, "--reviewer", "bravo", "--source-text", "the report",
                         "--artifact-text", "the report", "--write", *flags])


def _offered(store):
    asps = [{"id": "asp-test", "title": "Test", "status": "active", "scope": "sprint",
             "goals": [copy.deepcopy(store.goal)]}]
    return GID in [c["goal"]["id"] for c in gs.collect_candidates(asps, source="world")]


def _wait(store):
    return store.goal["verification"]["preconditions"][0]


def _parked(monkeypatch, capsys, entry=None, **release):
    store = _Store(_goal())
    claimed = store.goal["claimed_at"]
    _store_wait(monkeypatch, capsys, store,
                entry or {"id": "pc-review-verdict", "type": "review_verdict"})
    _release(store, **release)
    return store, claimed


# ── the replay ───────────────────────────────────────────────────────────────

def test_a_reject_returns_the_goal_the_releasing_body_parked(monkeypatch, capsys):
    store, claimed = _parked(monkeypatch, capsys)
    stored = _wait(store)
    assert (stored["goal_id"], stored["since"], stored["unmet_at_store"]) == (GID, claimed, True)
    assert not _offered(store), "parked until a verdict arrives"

    rc = _review(monkeypatch, store, "--reject", "--finding", "outcome 2 is not met",
                 "--route-to-goal", "world")
    assert rc == 3  # a REJECT does not release the close
    assert "defer_reason" not in store.goal
    assert _offered(store), "the rework reaches a seat"
    assert policy.goal_not_due_release_at(store.goal, dt.datetime.now()) is None
    [note] = store.routed
    assert "outcome 2 is not met" in note and "its defer was cleared" in note


def test_an_approve_on_the_same_hold_lets_the_close_through(monkeypatch, capsys):
    store, _ = _parked(monkeypatch, capsys)
    rc = _review(monkeypatch, store, "--approve")
    assert rc == 0
    assert "defer_reason" not in store.goal and _offered(store)
    gate = VERDICT._gate()
    monkeypatch.setattr(gate, "bound_agent", lambda: "alpha")  # the excluded author closes
    monkeypatch.setattr(gate, "_emit", lambda *a, **k: None)
    assert gate.check_independent_read(store.goal, GID, "alpha") == 0


def test_a_hand_written_wait_keeps_the_goal_hidden_on_a_reject(monkeypatch, capsys):
    """The control: the pre-fix shape, whose script opens only on an APPROVE."""
    script = {"id": "pc-script", "type": "command_succeeds",  # exits 2: never opens here
              "command": "bash core/scripts/aspirations-query.sh --no-such-flag"}
    store, _ = _parked(monkeypatch, capsys, entry=script)
    _review(monkeypatch, store, "--reject", "--finding", "outcome 2 is not met")
    assert store.goal["defer_reason"] == DEFER
    assert not _offered(store)


def test_a_release_without_a_defer_is_offered_on_the_first_reject(monkeypatch, capsys):
    store, _ = _parked(monkeypatch, capsys, defer=False)
    assert not _offered(store)
    _review(monkeypatch, store, "--reject", "--finding", "outcome 2 is not met")
    assert _offered(store)
    assert policy.goal_not_due_release_at(store.goal, dt.datetime.now()) is None


# ── worker-release.py's own write order: the release first, the stored wait after it ──

def _worker_release(monkeypatch, capsys, tmp_path, store, *, before_release=lambda: None,
                    entry=None, extra=()):
    """The real worker-release.py main() on the in-memory goal. Its wait goes through the real
    writer; the release clears the claim, as the daemon's does."""
    monkeypatch.setattr(SETTER._gfa, "_run", store.setter_run)
    real_load = RELEASE._load_script
    monkeypatch.setattr(RELEASE, "_load_script",
                        lambda name: SETTER._gfa if name == "goal-field-append" else real_load(name))
    sent = []

    def run(script, args, stdin=None):
        if script == "aspirations-release.sh":
            before_release()
            store.goal.pop("claimed_by")
            store.goal.pop("claimed_at")
            store.goal["release_negatives"] = [{"kind": "not-due", "at": _iso(0)}]
        elif script == "goal-precondition-set.sh":
            sent.append(json.loads(stdin))
            out = io.StringIO()
            with pytest.MonkeyPatch.context() as mp, contextlib.redirect_stdout(out):
                mp.setattr(sys, "stdin", io.StringIO(stdin))
                try:
                    rc = SETTER.main(list(args))
                except SystemExit as exc:
                    rc = exc.code
            return subprocess.CompletedProcess(script, rc, out.getvalue(), "")
        else:
            store.goal[args[-2]] = args[-1]
            if args[-2] == "defer_reason":
                store.goal["defer_reason_set_at"] = _iso(0)
        return subprocess.CompletedProcess(script, 0, "{}", "")

    monkeypatch.setattr(RELEASE, "_run", run)
    f = tmp_path / "wait.json"
    f.write_text(json.dumps(entry or {"id": "pc-review-verdict", "type": "review_verdict"}))
    rc = RELEASE.main(["--goal", GID, "--source", "world", "--kind", "not-due", "--gate", "a close review",
                       "--reason", "the close waits for its review", "--predicate-file", str(f), *extra])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    return [s["step"] for s in out["steps"]], sent


def _reject_just_now(tmp_path):
    """A REJECT one second old: written while the claim was held, before the wait is stored."""
    at = (dt.datetime.now() - dt.timedelta(seconds=1)).isoformat(timespec="seconds")
    _ledger_file(tmp_path).write_text(json.dumps(
        [{"verdict": "REJECT", "reviewer": "bravo", "reviewed_at": at}]))


@pytest.mark.parametrize("extra", [(), ("--window", "short")])
def test_a_reject_written_during_the_release_returns_the_goal(monkeypatch, capsys, tmp_path, extra):
    store = _Store(_goal())
    claimed = store.goal["claimed_at"]
    steps, _ = _worker_release(monkeypatch, capsys, tmp_path, store, extra=extra,
                               before_release=lambda: _reject_just_now(tmp_path))
    assert steps == ["release", "predicate", "deferred_until"]
    assert _wait(store)["since"] == claimed, "the claim's own time, though the release cleared it"
    assert _offered(store), "the rejected goal reaches a seat"


def test_a_reject_before_the_release_opens_the_wait_the_sweep_reads(monkeypatch, capsys, tmp_path):
    """The verdict is there when the writer is asked, so the defer is written beside the wait. It
    is the sweep's to clear, and the sweep can: the wait counts from the claim."""
    store = _Store(_goal())
    _reject_just_now(tmp_path)
    steps, _ = _worker_release(monkeypatch, capsys, tmp_path, store)
    assert steps == ["release", "defer_reason", "predicate"]
    assert predicate.evaluate(_wait(store)).passed


def test_with_no_verdict_the_released_goal_stays_out(monkeypatch, capsys, tmp_path):
    store = _Store(_goal())
    _worker_release(monkeypatch, capsys, tmp_path, store)
    assert not _offered(store)


def test_the_release_leaves_a_given_since_and_other_waits_alone(monkeypatch, capsys, tmp_path):
    since = _iso(1)
    _, sent = _worker_release(monkeypatch, capsys, tmp_path, _Store(_goal()), entry={
        "id": "pc-review-verdict", "type": "review_verdict", "since": since})
    assert {e["since"] for e in sent} == {since}
    entry = {"id": "pc-file", "type": "file_check", "path": "/no/such/file", "condition": "exists"}
    _, sent = _worker_release(monkeypatch, capsys, tmp_path, _Store(_goal()), entry=entry)
    assert all(e == entry for e in sent)


def test_the_release_passes_the_wait_on_when_the_goal_cannot_be_read(monkeypatch):
    def unreadable(name):
        raise SystemExit(3)
    monkeypatch.setattr(RELEASE, "_load_script", unreadable)
    text = json.dumps({"id": "pc-review-verdict", "type": "review_verdict"})
    assert RELEASE._with_claim_since(types.SimpleNamespace(goal=GID, source="world"), text) == text


# ── the predicate ────────────────────────────────────────────────────────────

def _ledger_file(tmp_path):
    """Where CLOSE_REVIEW_LEDGER_DIR=tmp_path puts a goal's verdicts (the gate nests it)."""
    path = tmp_path / "audit-reports" / "close-reviews" / f"{GID}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _ledger_write(tmp_path, *entries):
    _ledger_file(tmp_path).write_text(json.dumps(list(entries)), encoding="utf-8")


def _verdict(v, hours_ago):
    return {"verdict": v, "reviewer": "bravo", "reviewed_at": _iso(hours_ago)}


def _eval(since_hours_ago):
    return predicate.evaluate({"id": "pc", "type": "review_verdict", "goal_id": GID,
                               "since": _iso(since_hours_ago)})


@pytest.mark.parametrize("verdict", ["APPROVE", "APPROVE_WITH_NOTES", "REJECT"])
def test_any_verdict_written_after_since_passes(_ledger, verdict):
    _ledger_write(_ledger, _verdict("REJECT", 5), _verdict(verdict, 1))
    r = _eval(2)
    assert r.passed and r.observed_value["verdict"] == verdict
    assert verdict in r.reason


def test_the_wait_holds_without_a_newer_verdict(_ledger):
    r = _eval(2)
    assert not r.passed and r.evaluable and r.reason == "no close-review verdict on file yet"
    _ledger_write(_ledger, _verdict("REJECT", 5))
    r = _eval(2)
    assert not r.passed and "does not answer" in r.reason


def test_an_unreadable_ledger_holds_and_stays_evaluable(_ledger):
    _ledger_file(_ledger).write_text("not json", encoding="utf-8")
    r = _eval(2)
    assert not r.passed and r.evaluable and r.reason == "verdict ledger unreadable"


def test_an_entry_with_no_goal_cannot_be_evaluated():
    r = predicate.evaluate({"id": "pc", "type": "review_verdict"})
    assert not r.passed and not r.evaluable


def test_the_setter_waits_from_the_claim_else_from_now():
    entry = {"id": "pc", "type": "review_verdict"}
    claimed = SETTER.review_wait_defaults(entry, GID, {"claimed_at": "2026-12-01T00:00:00"}, "N")
    assert claimed == {**entry, "goal_id": GID, "since": "2026-12-01T00:00:00"}
    assert SETTER.review_wait_defaults(entry, GID, {}, "N")["since"] == "N"
    named = SETTER.review_wait_defaults({**entry, "goal_id": "g-1-1", "since": "S"}, GID, {}, "N")
    assert (named["goal_id"], named["since"]) == ("g-1-1", "S")


def test_only_a_wait_shut_when_stored_lifts_the_not_due_hold():
    now = dt.datetime.now()
    release = [{"kind": "not-due", "at": _iso(1)}]
    shut = {"id": "a", "type": "review_verdict", "unmet_at_store": True}
    assert policy.latest_not_due_release_at(release, now, preconditions=[shut]) is None
    open_at_store = {"id": "a", "type": "review_verdict"}
    assert policy.latest_not_due_release_at(release, now, preconditions=[open_at_store])
