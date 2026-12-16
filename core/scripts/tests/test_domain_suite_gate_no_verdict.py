"""Pins "a plan this box keeps failing to finish" in core/scripts/domain-suite-gate.py ().

A close that changed a world script runs the world's domain suite under a bound (DEFAULT_TIMEOUT). A run that hits the bound
is a gate fault: the close goes on with a "NOT verified" WARN, after waiting the whole bound for no verdict. On a box whose
units cannot run, or whose plan is larger than the bound, every such close pays the bound again. The gate now notes each run
that hit the bound in a box-local file (no-verdict.json beside the retained logs) and, when the newest two notes of the plan's
kind each project THIS plan to two bounds or more, does not start another: decision error (fail-open, rc 0) with the same
WARN, and a probe once the newest note is 72 h old. These tests pin what arms it, what never does, what ends it, and that
every doubt runs the suite as before. In-process: a fresh import of the gate with its telemetry captured and its notes
redirected into tmp, a tmp world, and a stand-in for run_suite that answers with runner-shaped output. No store, no daemon,
no real suite.
"""
from __future__ import annotations

import importlib.util
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
GATE = CORE_SCRIPTS / "domain-suite-gate.py"
BOUND = 120  # the bound these tests hand evaluate(); a note carries the bound its own run had
SWITCH = "DOMAIN_SUITE_SKIP_UNFINISHABLE"
STAMP = "2026-12-01T00:00:00"  # a fixed note stamp, for the tests that pass now= to the rule


def _gate(monkeypatch, tmp_path):
    monkeypatch.setenv("DOMAIN_SUITE_LOG_DIR", str(tmp_path / "retained"))
    for k in ("MIND_SID", "DOMAIN_TESTS_ONLY", SWITCH):
        monkeypatch.delenv(k, raising=False)
    spec = importlib.util.spec_from_file_location("domain_suite_gate_no_verdict_under_test", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    calls: list[dict] = []
    mod._gate_log = lambda *a, **k: calls.append({"args": a, "kwargs": k})
    mod._telemetry = calls
    mod._world_core_ref_advisory_call = lambda *a, **k: None  # the advisory has its own tests
    assert str(mod.RETAINED_LOG_DIR).startswith(str(tmp_path)), "the notes must never reach the live retained dir"
    return mod


def _world(tmp_path: Path) -> Path:
    """foo.sh is named by test_foo.sh and bar.py is imported by test_bar.py; test_other.py names neither."""
    world = tmp_path / "world"
    scripts = world / "scripts"
    tests = scripts / "tests"
    tests.mkdir(parents=True)
    (scripts / "foo.sh").write_text("#!/usr/bin/env bash\necho foo\n", encoding="utf-8")
    (scripts / "bar.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tests / "test_foo.sh").write_text('#!/usr/bin/env bash\nbash "$(dirname "$0")/../foo.sh"\n', encoding="utf-8")
    (tests / "test_bar.py").write_text("import bar\n\ndef test_bar():\n    assert bar.VALUE == 1\n", encoding="utf-8")
    (tests / "test_other.py").write_text("def test_other():\n    assert True\n", encoding="utf-8")
    (scripts / "run-domain-tests.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")  # never run: run_suite is stubbed
    old = time.time() - 7 * 24 * 3600
    for p in scripts.rglob("*"):
        if p.is_file():
            os.utime(p, (old, old))
    doc = {"recorded_at": "2026-11-20T00:00:00", "agent": "t", "runner": "scripts/run-domain-tests.sh", "rc": 0,
           "failing": [], "seconds": 1410}
    (world / "domain-suite-baseline.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    return world


def _change(world: Path, rel: str) -> None:
    p = world / "scripts" / rel
    p.write_text(p.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")


def _run_lines(planned: int, finished: int, *, scoped: bool = True, red: int = 0) -> list[str]:
    """The runner hook's own lines for a run that planned some units and got through the first ones; the first red FAIL."""
    lines = ["domain-tests: SCOPED by DOMAIN_TESTS_ONLY to 1 python + 1 shell file(s)"] if scoped else []
    lines.append(f"domain-tests: PLAN {planned} unit(s)")
    for i in range(1, finished + 1):
        lines.append(f"[{i}/{planned}] FAIL tests/test_unit{i}.sh (rc=1)" if i <= red
                     else f"[{i}/{planned}] PASS tests/test_unit{i}.sh (1s)")
    return lines


def _suite(mod, monkeypatch, *, rc, lines, log=None) -> list[dict]:
    """Stand in for run_suite: answer with this rc and output, and record every time the suite is started."""
    started: list[dict] = []

    def fake(scripts_dir, timeout, goal_id, only=None):
        started.append({"timeout": timeout, "only": list(only) if only else None})
        return rc, lines[-25:], set(), log, lines

    monkeypatch.setattr(mod, "run_suite", fake)
    return started


def _note(hours_ago: float = 1, **fields) -> dict:
    note = {"at": (datetime.now() - timedelta(hours=hours_ago)).isoformat(timespec="seconds"), "kind": "scoped",
            "selected": 1, "planned": 13, "finished": 2, "failed": 0, "new_failing": 0, "bound": BOUND}
    note.update(fields)
    return note


def _seed(mod, *notes: dict) -> None:
    path = mod._no_verdict_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"runs": list(notes)}), encoding="utf-8")


def _kept(mod) -> list[dict]:
    path = mod._no_verdict_path()
    return json.loads(path.read_text(encoding="utf-8"))["runs"] if path.exists() else []


def _close(mod, world: Path, capsys, monkeypatch, scoped: str = "1", **kw):
    monkeypatch.setenv(mod.SCOPE_SWITCH, scoped)
    since = datetime.now() - timedelta(hours=1)
    rc = mod.evaluate("g-999-01", "world", since, None, BOUND, world, ledger=world / "no-edit-log.jsonl", **kw)
    cap = capsys.readouterr()
    out = [ln for ln in cap.out.splitlines() if ln.strip()]
    assert len(out) == 1, out
    return rc, json.loads(out[0]), cap.err


# ── the wiring, through evaluate() ────────────────────────────────────────────────────────────────

def test_two_runs_that_hit_the_bound_far_from_done_stop_the_third_from_starting(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    before = (world / "domain-suite-baseline.json").read_bytes()
    _change(world, "foo.sh")
    started = _suite(mod, monkeypatch, rc=None, lines=_run_lines(13, 2), log="retained/run.log")
    for n in (1, 2):
        rc, doc, _ = _close(mod, world, capsys, monkeypatch)
        assert rc == 0 and doc["decision"] == "error" and f"exceeded {BOUND}s" in doc["reason"]
        assert len(started) == n, "the first two closes still start the suite"
    kept = _kept(mod)
    assert [(n["kind"], n["selected"], n["planned"], n["finished"], n["bound"]) for n in kept] == [("scoped", 1, 13, 2, BOUND)] * 2

    rc, doc, err = _close(mod, world, capsys, monkeypatch)
    assert len(started) == 2, "the third close must not start the suite"
    assert rc == 0 and doc["decision"] == "error"
    assert doc["reason"].startswith("scoped to 1 of 3 test files: not started, this box's last 2 runs")
    assert "fail-open" in doc["reason"] and len(doc["no_verdict"]) == 2
    assert "WARN the domain suite was NOT verified for g-999-01: it was not started" in err
    assert "2 of 13 and 2 of 13" in err and "6.5x the bound" in err
    assert (f"runs of a plan like this one (scoped to 1 of 3 test files), recorded {kept[0]['at']} and {kept[1]['at']}, "
            f"each hit the {BOUND}s bound") in err
    assert f"{SWITCH}=0" in err
    probe = (datetime.fromisoformat(kept[-1]["at"]) + timedelta(hours=72)).strftime("%Y-%m-%dT%H:%M:%S")
    assert f"The first close after {probe} runs the suite as a probe" in err
    last = mod._telemetry[-1]
    assert last["args"][1] == "fail_open" and last["kwargs"]["extra"]["no_verdict_notes"] == 2
    assert last["kwargs"]["gate_error"] == doc["reason"]
    assert _kept(mod) == kept, "a close that did not start the suite adds no note"
    assert (world / "domain-suite-baseline.json").read_bytes() == before


def test_a_verdict_ends_the_notes_and_a_pytest_fault_leaves_them(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _change(world, "foo.sh")
    monkeypatch.setenv(SWITCH, "0")  # start the suite whatever the notes say
    seeded = [_note(), _note()]
    _seed(mod, *seeded)
    for fault in (3, 4):
        started = _suite(mod, monkeypatch, rc=fault, lines=_run_lines(13, 2))  # a plan on a fault is still no timeout
        rc, doc, _ = _close(mod, world, capsys, monkeypatch)
        assert len(started) == 1 and rc == 0 and doc["decision"] == "error"
        assert _kept(mod) == seeded, "an internal or usage error says nothing about whether a plan can finish"
    started = _suite(mod, monkeypatch, rc=0, lines=_run_lines(13, 13))
    rc, doc, _ = _close(mod, world, capsys, monkeypatch)
    assert len(started) == 1 and rc == 0 and doc["decision"] == "pass"
    assert not mod._no_verdict_path().exists(), "a run that answered ends the notes"


def test_pre_suite_exit_answers_with_the_verdict_when_armed_and_lets_the_suite_run_when_not(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _change(world, "foo.sh")
    started = _suite(mod, monkeypatch, rc=0, lines=_run_lines(13, 13))
    monkeypatch.setenv(mod.SCOPE_SWITCH, "1")
    since = datetime.now() - timedelta(hours=1)

    def ask():
        rc = mod.evaluate("g-999-01", "world", since, None, BOUND, world, ledger=world / "no-edit-log.jsonl",
                          pre_suite_exit=True)
        cap = capsys.readouterr()
        return rc, [ln for ln in cap.out.splitlines() if ln.strip()], cap.err

    rc, out, err = ask()
    assert rc == mod.PRE_SUITE_EXIT and out == [] and "would run" in err, "not armed: the close is told the suite would run"
    _seed(mod, _note(), _note())
    rc, out, err = ask()
    assert rc == 0 and len(out) == 1 and json.loads(out[0])["decision"] == "error", "armed: the close's whole verdict, logged"
    assert "NOT verified" in err
    assert started == [], "neither call starts the suite"


def test_a_run_the_runner_did_not_scope_is_noted_as_the_whole_run_it_was(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _change(world, "foo.sh")
    _suite(mod, monkeypatch, rc=None, lines=_run_lines(13, 2, scoped=False))  # no SCOPED line: a runner that ran everything
    _close(mod, world, capsys, monkeypatch)
    assert [(n["kind"], n["selected"]) for n in _kept(mod)] == [("whole", 0)]


def test_a_run_whose_output_names_no_plan_leaves_no_note(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _change(world, "foo.sh")
    lines = ["domain-tests: SCOPED by DOMAIN_TESTS_ONLY to 1 python + 1 shell file(s)", "starting"]
    started = _suite(mod, monkeypatch, rc=None, lines=lines)
    for _ in range(3):
        rc, doc, _ = _close(mod, world, capsys, monkeypatch)
        assert rc == 0 and doc["decision"] == "error"
    assert len(started) == 3 and _kept(mod) == [], "no plan, no pace: nothing to hold against the next close"


def test_a_whole_close_is_judged_by_whole_notes_only(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _change(world, "foo.sh")
    started = _suite(mod, monkeypatch, rc=0, lines=_run_lines(13, 13, scoped=False))
    _seed(mod, _note(), _note())  # two scoped notes
    rc, doc, _ = _close(mod, world, capsys, monkeypatch, scoped="0")
    assert len(started) == 1 and doc["decision"] == "pass", "scoped notes never stop a whole close"
    _seed(mod, _note(kind="whole", selected=0), _note(kind="whole", selected=0))
    rc, doc, err = _close(mod, world, capsys, monkeypatch, scoped="0")
    assert len(started) == 1 and doc["decision"] == "error" and "NOT verified" in err
    assert doc["reason"].startswith("the whole suite: not started, this box's last 2 runs")


def test_the_warning_names_the_reds_the_newest_run_finished_and_its_log(tmp_path, monkeypatch, capsys):
    mod = _gate(monkeypatch, tmp_path)
    world = _world(tmp_path)
    _change(world, "foo.sh")
    started = _suite(mod, monkeypatch, rc=None, lines=[])
    _seed(mod, _note(), _note(failed=3, new_failing=1, log="retained/newest.log"))
    _, _, err = _close(mod, world, capsys, monkeypatch)
    assert "3 unit(s) FAILED among those it finished (1 not in this box's baseline)" in err
    assert "Full run log of the newest (retained): retained/newest.log" in err
    _seed(mod, _note(), _note(failed=2, new_failing=None))
    _, _, err = _close(mod, world, capsys, monkeypatch)
    assert "2 unit(s) FAILED among those it finished (this box has no baseline)" in err and "Full run log" not in err
    _seed(mod, _note(), _note())
    _, _, err = _close(mod, world, capsys, monkeypatch)
    assert "FAILED among" not in err
    assert started == []


# ── the rule, directly ────────────────────────────────────────────────────────────────────────────

def test_a_single_note_never_arms_and_two_do(tmp_path, monkeypatch):
    mod = _gate(monkeypatch, tmp_path)
    assert mod.known_unfinishable("scoped", 1, BOUND) is None, "no notes"
    _seed(mod, _note())
    assert mod.known_unfinishable("scoped", 1, BOUND) is None
    _seed(mod, _note(), _note())
    notes, need = mod.known_unfinishable("scoped", 1, BOUND)
    assert len(notes) == 2 and need == pytest.approx(BOUND * 13 / 2)


def test_the_newest_notes_decide_not_any_two(tmp_path, monkeypatch):
    mod = _gate(monkeypatch, tmp_path)
    _seed(mod, _note(finished=2), _note(finished=2), _note(finished=12))
    assert mod.known_unfinishable("scoped", 1, BOUND) is None, "the newest run nearly finished"
    _seed(mod, _note(finished=12), _note(finished=2), _note(finished=2))
    assert mod.known_unfinishable("scoped", 1, BOUND) is not None, "the newest two did not"


@pytest.mark.parametrize("finished, armed", [(0, True), (2, True), (6, True), (7, False), (11, False), (13, False)])
def test_a_plan_arms_only_at_two_bounds_or_more_at_the_pace_the_notes_kept(tmp_path, monkeypatch, finished, armed):
    mod = _gate(monkeypatch, tmp_path)
    _seed(mod, _note(finished=finished), _note(finished=finished))
    assert (mod.known_unfinishable("scoped", 1, BOUND) is not None) is armed  # 13 units at 6 done need 260 s, at 7 done 223 s


def test_the_pace_is_the_notes_bound_and_the_threshold_is_this_closes(tmp_path, monkeypatch):
    mod = _gate(monkeypatch, tmp_path)
    _seed(mod, _note(), _note())  # these runs had a 120 s bound and kept a pace that needs 780 s
    assert mod.known_unfinishable("scoped", 1, 300) is not None
    assert mod.known_unfinishable("scoped", 1, 600) is None, "a bound this close lifted past half the need lets it run"


@pytest.mark.parametrize("now, armed", [("2026-12-01T00:00:00", True), ("2026-12-03T23:59:59", True),
                                        ("2026-12-04T00:00:00", False), ("2026-12-20T00:00:00", False)])
def test_the_newest_note_arms_it_for_72_hours_then_a_probe_runs(tmp_path, monkeypatch, now, armed):
    mod = _gate(monkeypatch, tmp_path)
    _seed(mod, _note(at="2026-11-30T00:00:00"), _note(at=STAMP))
    assert (mod.known_unfinishable("scoped", 1, BOUND, now=datetime.fromisoformat(now)) is not None) is armed


def test_a_plan_is_judged_by_its_own_size(tmp_path, monkeypatch):
    mod = _gate(monkeypatch, tmp_path)
    _seed(mod, _note(selected=2, finished=5), _note(selected=2, finished=5))  # a 2-file plan needs 312 s here
    assert mod.known_unfinishable("scoped", 2, BOUND) is not None
    assert mod.known_unfinishable("scoped", 4, BOUND) is not None, "a bigger plan needs more"
    assert mod.known_unfinishable("scoped", 1, BOUND) is None, "half the size needs 156 s: it may finish"
    assert mod.known_unfinishable("scoped", 0, BOUND) is None, "a size that is not a size is a doubt"
    _seed(mod, _note(selected=0), _note(selected=0))
    assert mod.known_unfinishable("scoped", 1, BOUND) is None, "a note with no size cannot size another plan"


def test_a_whole_plan_and_a_scoped_plan_are_judged_by_their_own_kind_of_run(tmp_path, monkeypatch):
    mod = _gate(monkeypatch, tmp_path)
    _seed(mod, _note(kind="whole", selected=0), _note(kind="whole", selected=0))
    assert mod.known_unfinishable("scoped", 1, BOUND) is None
    notes, need = mod.known_unfinishable("whole", 0, BOUND)
    assert len(notes) == 2 and need == pytest.approx(BOUND * 13 / 2), "a whole plan is not scaled by a size"
    _seed(mod, _note(), _note())
    assert mod.known_unfinishable("whole", 0, BOUND) is None
    _seed(mod, _note(), _note(kind="whole", selected=0), _note())
    assert mod.known_unfinishable("scoped", 1, BOUND) is not None, "a note of the other kind between them is not one of them"


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"runs": "x"}', '{"runs": [1, "a", null]}',
                                  '{"runs": [{"kind": "scoped"}, {"kind": "scoped"}]}'])
def test_unreadable_notes_never_arm(tmp_path, monkeypatch, text):
    mod = _gate(monkeypatch, tmp_path)
    path = mod._no_verdict_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    assert mod.known_unfinishable("scoped", 1, BOUND) is None


# Every note of the pair is read for its numbers; only the NEWEST note's stamp is read (the horizon), so a bad stamp on the older one is no doubt.
@pytest.mark.parametrize("position, field, value", [(p, f, v) for p in (0, 1) for f, v in (("planned", "x"), ("finished", None),
                                                                                           ("bound", "x"), ("selected", "x"))]
                         + [(1, "at", "yesterday"), (1, "at", None)])
def test_a_note_that_cannot_be_read_as_numbers_and_a_stamp_is_a_doubt(tmp_path, monkeypatch, position, field, value):
    mod = _gate(monkeypatch, tmp_path)
    notes = [_note(), _note()]
    notes[position][field] = value
    _seed(mod, *notes)
    assert mod.known_unfinishable("scoped", 1, BOUND) is None
    _seed(mod, _note(), _note())
    assert mod.known_unfinishable("scoped", 1, BOUND) is not None, "the control: the same notes unbroken arm"


def test_the_switch_set_to_zero_runs_the_suite_whatever_the_notes_say(tmp_path, monkeypatch):
    mod = _gate(monkeypatch, tmp_path)
    _seed(mod, _note(), _note())
    assert mod.known_unfinishable("scoped", 1, BOUND) is not None
    monkeypatch.setenv(SWITCH, "0")
    assert mod.known_unfinishable("scoped", 1, BOUND) is None
    monkeypatch.setenv(SWITCH, "1")
    assert mod.known_unfinishable("scoped", 1, BOUND) is not None, "only 0 turns it off"


# ── the notes, directly ───────────────────────────────────────────────────────────────────────────

def test_the_notes_hold_what_the_run_kept_and_only_the_newest_four(tmp_path, monkeypatch):
    mod = _gate(monkeypatch, tmp_path)
    for i in range(6):
        mod.note_no_verdict("scoped", i + 1, {"planned": 13, "finished": i, "failed": 0, "new_failing": []}, BOUND, None)
    assert [n["selected"] for n in _kept(mod)] == [3, 4, 5, 6]
    assert sorted(os.listdir(mod._no_verdict_path().parent)) == ["no-verdict.json"], "no temp file is left behind"
    mod.note_no_verdict("whole", 0, {"planned": 13, "finished": 4, "failed": 2, "new_failing": ["a", "b"]}, 900, "x.log")
    last = _kept(mod)[-1]
    assert (last["kind"], last["selected"], last["planned"], last["finished"], last["failed"], last["new_failing"],
            last["bound"], last["log"]) == ("whole", 0, 13, 4, 2, 2, 900, "x.log")
    assert datetime.fromisoformat(last["at"]) <= datetime.now()
    mod.note_no_verdict("scoped", 7, {"planned": 13, "finished": 1, "failed": 0, "new_failing": None}, BOUND, None)
    last = _kept(mod)[-1]
    assert last["new_failing"] is None and "log" not in last, "no baseline is None, and no log is no key"


@pytest.mark.parametrize("partial", [None, {}, {"planned": 0, "finished": 0}, {"planned": "13"}, {"finished": 3}])
def test_a_run_with_no_plan_notes_nothing(tmp_path, monkeypatch, partial):
    mod = _gate(monkeypatch, tmp_path)
    mod.note_no_verdict("scoped", 1, partial, BOUND, None)
    assert not mod._no_verdict_path().exists()
