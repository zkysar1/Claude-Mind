"""A run with a booked length (core/config/conventions/booked-run.md, ).

The tick is driven with an in-memory queue and a fixed clock. The brake test runs
COPIES of the productivity gate and the wrapper in a sandbox with a stub
_paths.sh, so no assertion can reach a real agent's stop signal.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import booked_run as br  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


class FakeQueue:
    def __init__(self, aspirations=None):
        self.aspirations = aspirations or []
        self.filed = []
        self.lessons = []
        self.fail_reads = False

    def active_aspirations(self):
        if self.fail_reads:
            raise RuntimeError("daemon unreachable")
        return json.loads(json.dumps(self.aspirations))

    def add_aspiration(self, body):
        asp = dict(body, id=f"asp-{900 + len(self.aspirations)}", goals=[])
        self.aspirations.append(asp)
        return asp["id"]

    def add_goal(self, asp_id, goal):
        asp = next(a for a in self.aspirations if a["id"] == asp_id)
        goal_id = f"g-900-{len(self.filed) + 1:02d}"
        asp["goals"].append(dict(goal, id=goal_id, status="pending"))
        self.filed.append(goal_id)
        return goal_id

    def add_lesson(self, body):
        record = dict(body, id=f"rb-{900 + len(self.lessons)}")
        self.lessons.append(record)
        return record

    def goals(self):
        return [g for a in self.aspirations for g in a["goals"]]

    def finish(self, status="completed"):
        goal = next(g for g in self.goals() if g["status"] == "pending")
        goal["status"] = status
        return goal


def _booking(tmp_path, seconds=3600, launched=T0, **extra):
    path = tmp_path / "booking" / "booking.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"statement": "Learn what a bakery bookkeeper does", "booked_seconds": seconds,
            "launched_at": launched.strftime("%Y-%m-%dT%H:%M:%SZ"), **extra}
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def _tick(tmp_path, queue, now, **kw):
    kw.setdefault("apply", True)
    return br.tick(tmp_path / "booking" / "booking.json", tmp_path / "world", queue, now, **kw)


def _plan_dir(tmp_path):
    found = sorted((tmp_path / "world" / "learning-plan").iterdir())
    assert len(found) == 1, found
    return found[0]


def _done_section(path):
    return path.read_text(encoding="utf-8").split("## Done this day")[1].split("\n## ")[0]


# -- no booking, or a bad one -----------------------------------------------------

def test_no_booking_changes_nothing(tmp_path):
    queue = FakeQueue()
    report = _tick(tmp_path, queue, T0)
    assert report["status"] == "no-booking" and not report["failed"]
    assert not (tmp_path / "world").exists() and not queue.aspirations
    assert br.active_until(tmp_path / "booking" / "booking.json", T0) is None


@pytest.mark.parametrize("body", [
    "not json",
    '{"booked_seconds": 3600, "statement": "x"}',
    '{"launched_at": "2026-03-01T12:00:00Z", "booked_seconds": 0, "statement": "x"}',
    '{"launched_at": "2026-03-01T12:00:00Z", "booked_seconds": true, "statement": "x"}',
    '{"launched_at": "2026-03-01T12:00:00Z", "booked_seconds": 99999999, "statement": "x"}',
    '{"launched_at": "2026-03-01T12:00:00Z", "booked_seconds": 3600, "statement": " "}',
    '["a list"]',
])
def test_a_bad_booking_holds_nothing_and_says_so(tmp_path, body):
    path = tmp_path / "booking" / "booking.json"
    path.parent.mkdir(parents=True)
    path.write_text(body, encoding="utf-8")
    assert br.active_until(path, T0) is None
    report = _tick(tmp_path, FakeQueue(), T0)
    assert report["status"] == "invalid-booking" and report["failed"]


# -- outcome 1: the plan ------------------------------------------------------------

def test_first_tick_writes_a_plan_with_areas_practice_and_checks(tmp_path):
    _booking(tmp_path, examples=["reconcile the till"], check_tasks=["close a month"])
    queue = FakeQueue()
    report = _tick(tmp_path, queue, T0 + timedelta(minutes=1))
    assert report["status"] == "active" and report["plan_written"] and report["filed"] == 1
    plan = (_plan_dir(tmp_path) / "plan.md").read_text(encoding="utf-8")
    for piece in ("Learn what a bakery bookkeeper does", "## Areas", "- Practice:", "- Check:",
                  "reconcile the till", "close a month", "## Log"):
        assert piece in plan, piece
    [asp] = queue.aspirations
    assert f"booked-run:{_plan_dir(tmp_path).name}" in asp["tags"]
    [goal] = asp["goals"]
    assert goal["title"] == br.PLAN_TITLE and goal["priority"] == "HIGH"
    assert goal["origin_signal"] == "user_directive" and goal["verification"]["outcomes"]
    assert "world/learning-plan/" in goal["description"]
    again = _tick(tmp_path, queue, T0 + timedelta(minutes=2))
    assert again["filed"] == 0 and not again["plan_written"] and len(queue.goals()) == 1


def test_titles_never_use_the_word_the_product_bans(tmp_path):
    # Goal titles show on the person's task board.
    _booking(tmp_path, seconds=86400)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)
    queue.finish()
    _tick(tmp_path, queue, T0 + HOUR)
    titles = [a["title"] for a in queue.aspirations] + [g["title"] for g in queue.goals()]
    assert len(titles) == 3 and not [t for t in titles if "train" in t.lower()], titles


def test_an_existing_plan_is_never_overwritten(tmp_path):
    _booking(tmp_path)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)
    plan = _plan_dir(tmp_path) / "plan.md"
    plan.write_text("the resident's own plan\n", encoding="utf-8")
    (tmp_path / "booking" / "state.json").unlink()
    _tick(tmp_path, queue, T0 + HOUR / 2)
    assert plan.read_text(encoding="utf-8") == "the resident's own plan\n"
    assert len(queue.aspirations) == 1 and len(queue.goals()) == 1


# -- outcome 2: finishing work plans the next -----------------------------------------

def test_finishing_the_open_work_queues_the_next_step(tmp_path):
    _booking(tmp_path, seconds=86400)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)
    queue.finish()
    assert _tick(tmp_path, queue, T0 + HOUR)["filed"] == 1
    assert queue.goals()[-1]["title"].startswith("Learning step 1:")
    assert queue.goals()[-1]["priority"] == "MEDIUM"
    assert _tick(tmp_path, queue, T0 + HOUR)["filed"] == 0  # one open step at a time
    queue.finish("blocked")
    _tick(tmp_path, queue, T0 + 2 * HOUR)
    assert queue.goals()[-1]["title"].startswith("Learning step 2:")


def test_no_new_step_in_the_last_stretch(tmp_path):
    _booking(tmp_path, seconds=3600)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)
    queue.finish()
    assert _tick(tmp_path, queue, T0 + timedelta(minutes=51))["filed"] == 0  # 9 min left, margin 10
    assert _tick(tmp_path, queue, T0 + timedelta(minutes=49))["filed"] == 1


def test_a_dropped_aspiration_is_recreated_and_numbering_continues(tmp_path):
    _booking(tmp_path, seconds=86400)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)
    queue.finish()
    _tick(tmp_path, queue, T0 + HOUR)
    queue.finish()
    queue.aspirations.clear()  # completed and archived between ticks
    _tick(tmp_path, queue, T0 + 2 * HOUR)
    assert [g["title"].split(":")[0] for g in queue.goals()] == ["Learning step 2"]


def test_three_dead_steps_stop_the_planning_and_release_the_hold(tmp_path):
    path = _booking(tmp_path, seconds=86400)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)
    queue.finish()
    for hour in (1, 2, 3):
        _tick(tmp_path, queue, T0 + hour * HOUR)
        queue.finish("blocked")
    assert br.active_until(path, T0 + 4 * HOUR) is not None
    report = _tick(tmp_path, queue, T0 + 4 * HOUR)
    assert report["filed"] == 0 and "could not be done" in report["stuck"]
    assert br.active_until(path, T0 + 4 * HOUR) is None
    plan = (_plan_dir(tmp_path) / "plan.md").read_text(encoding="utf-8")
    assert "no further steps are planned" in plan
    next(g for g in queue.goals() if g["status"] == "blocked")["status"] = "pending"  # reopened
    assert _tick(tmp_path, queue, T0 + 5 * HOUR)["stuck"] == ""
    assert br.active_until(path, T0 + 5 * HOUR) is not None


def test_study_waits_for_an_open_skill_check(tmp_path):
    _booking(tmp_path)
    check = {"id": "g-001-07", "status": "pending", "title": "Fix the tasks",
             "description": "[skill-check] write the tasks down first"}
    queue = FakeQueue([{"id": "asp-001", "title": "other", "tags": [], "goals": [check]}])
    _tick(tmp_path, queue, T0)
    assert queue.aspirations[-1]["goals"][0]["blocked_by"] == ["g-001-07"]


def _host_skill_check(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "skill-check.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    return tmp_path / "workspace"  # the host's check sits beside the project root


def test_the_hosts_skill_check_comes_first_and_study_waits_for_it(tmp_path):
    ws = _host_skill_check(tmp_path)
    _booking(ws, seconds=86400)
    queue = FakeQueue()
    assert _tick(ws, queue, T0)["filed"] == 2
    check, plan = queue.goals()
    assert check["description"].startswith(br.SKILL_CHECK_MARKER) and check["priority"] == "HIGH"
    assert "skill-check.py fixed" in check["verification"]["outcomes"][0]
    assert "blocked_by" not in check and plan["blocked_by"] == [check["id"]]
    assert _tick(ws, queue, T0 + HOUR)["filed"] == 0  # filed once, and nothing else can be worked


def test_a_skill_check_that_cannot_be_done_does_not_freeze_study(tmp_path):
    ws = _host_skill_check(tmp_path)
    path = _booking(ws, seconds=86400)
    queue = FakeQueue()
    _tick(ws, queue, T0)
    queue.goals()[0]["status"] = "blocked"  # the plan goal behind it can never run
    assert _tick(ws, queue, T0 + HOUR)["filed"] == 1
    step = queue.goals()[-1]
    assert step["title"].startswith("Learning step 1:") and "blocked_by" not in step
    _tick(ws, queue, T0 + 2 * HOUR)
    plan = (_plan_dir(ws) / "plan.md").read_text(encoding="utf-8")
    assert plan.count("study goes on without it") == 1
    assert br.active_until(path, T0 + 2 * HOUR) is not None


def test_a_failed_queue_read_is_reported_and_retried(tmp_path):
    _booking(tmp_path)
    queue = FakeQueue()
    queue.fail_reads = True
    report = _tick(tmp_path, queue, T0)
    assert report["failed"] and report["filed"] == 0
    queue.fail_reads = False
    assert _tick(tmp_path, queue, T0 + timedelta(minutes=1))["filed"] == 1


def test_a_dry_run_writes_nothing(tmp_path):
    _booking(tmp_path)
    queue = FakeQueue()
    report = _tick(tmp_path, queue, T0, apply=False)
    assert report["would"] and not queue.aspirations
    assert not (tmp_path / "world").exists()
    assert not (tmp_path / "booking" / "state.json").exists()


# -- outcome 1/3: a learned run encodes its lesson; an unlearned run does not ---------

def _completed_lessons(queue):
    from knowledge_projection import exposure_candidate
    return [rec for rec in queue.lessons if exposure_candidate("lesson", rec)]


def test_a_learned_run_encodes_one_exposed_lesson(tmp_path):
    _booking(tmp_path, seconds=86400)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)
    queue.finish()  # complete the plan goal
    report = _tick(tmp_path, queue, T0 + HOUR)  # a learning step is filed
    assert queue.goals()[-1]["title"].startswith("Learning step 1:")
    step_id = queue.goals()[-1]["id"]
    assert report["lessons_minted"] == 0 and not queue.lessons
    queue.finish()  # the learning step completes -> this tick encodes its lesson
    report = _tick(tmp_path, queue, T0 + 2 * HOUR)
    assert report["lessons_minted"] == 1 and len(queue.lessons) == 1
    rec = queue.lessons[0]
    assert rec["category"] == br.LESSON_CATEGORY and rec["applies_to"] == "any"
    assert rec["type"] == "success" and rec["tags"][:2] == [br.TAG, f"booked-run:{queue_key(queue)}"]
    assert "id" in rec
    assert _completed_lessons(queue) == [rec], rec
    # the lesson is recorded once and never re-minted
    again = _tick(tmp_path, queue, T0 + 3 * HOUR)
    assert again["lessons_minted"] == 0 and len(queue.lessons) == 1
    assert json.loads((tmp_path / "booking" / "state.json").read_text())["lessons_minted"] == [
        step_id]


def queue_key(queue):
    return queue.aspirations[-1]["tags"][-1].split(":", 1)[1]


def test_an_unlearned_run_encodes_no_lesson(tmp_path):
    _booking(tmp_path)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)  # plan goal filed, nothing completed
    queue.goals()[0]["status"] = "blocked"  # nothing can be worked; the run learns nothing
    report = _tick(tmp_path, queue, T0 + HOUR)
    assert report["lessons_minted"] == 0 and not queue.lessons
    assert not _completed_lessons(queue)


def test_lesson_encoding_failure_is_reported_and_retried(tmp_path):
    _booking(tmp_path, seconds=86400)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)
    queue.finish()
    _tick(tmp_path, queue, T0 + HOUR)  # learning step filed
    queue.finish()  # the step completes; the next tick must encode its lesson

    def failing_lesson(body):
        raise RuntimeError("daemon unreachable")

    queue.add_lesson = failing_lesson
    report = _tick(tmp_path, queue, T0 + 2 * HOUR)
    assert report["lessons_minted"] == 0 and not queue.lessons
    assert any("lesson:" in f["reason"] for f in report["failed"])

    del queue.add_lesson  # the store is back
    report = _tick(tmp_path, queue, T0 + 3 * HOUR)
    assert report["lessons_minted"] == 1 and len(queue.lessons) == 1
    assert not [f for f in report["failed"] if "lesson:" in f["reason"]]


# -- outcome 3: a progress note for each day ---------------------------------------------

def test_each_day_of_a_three_day_booking_gets_a_note(tmp_path):
    _booking(tmp_path, seconds=3 * 86400)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0 + timedelta(minutes=1))
    queue.finish()
    _tick(tmp_path, queue, T0 + 5 * HOUR)
    notes = _plan_dir(tmp_path)
    day1 = notes / "progress-day-1.md"
    assert "day 1 of 3" in day1.read_text(encoding="utf-8") and br.PLAN_TITLE in _done_section(day1)
    _tick(tmp_path, queue, T0 + 25 * HOUR)
    _tick(tmp_path, queue, T0 + 49 * HOUR)
    assert sorted(p.name for p in notes.glob("progress-day-*.md")) == [
        "progress-day-1.md", "progress-day-2.md", "progress-day-3.md"]
    assert br.PLAN_TITLE not in _done_section(notes / "progress-day-3.md")


def test_a_missed_day_still_gets_its_note(tmp_path):
    _booking(tmp_path, seconds=3 * 86400)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0)
    _tick(tmp_path, queue, T0 + 49 * HOUR)
    missed = (_plan_dir(tmp_path) / "progress-day-2.md").read_text(encoding="utf-8")
    assert "No work was recorded on this day." in missed


def test_a_short_booking_stopped_early_keeps_its_note_and_releases_the_hold(tmp_path):
    path = _booking(tmp_path, seconds=3600)
    queue = FakeQueue()
    _tick(tmp_path, queue, T0 + timedelta(minutes=1))
    report = _tick(tmp_path, queue, T0 + timedelta(minutes=10), final=True,
                   reason="stopped by the person")
    note = (_plan_dir(tmp_path) / "progress-day-1.md").read_text(encoding="utf-8")
    assert report["notes_written"] == 1 and "The run is ending: stopped by the person." in note
    assert br.active_until(path, T0 + timedelta(minutes=11)) is None
    second = _tick(tmp_path, queue, T0 + timedelta(minutes=11), final=True)
    assert second["status"] == "ended" and second["notes_written"] == 0
    resumed = _tick(tmp_path, queue, T0 + timedelta(minutes=12))  # a later run, same booking
    assert resumed["status"] == "active" and resumed["notes_written"] == 1
    note = (_plan_dir(tmp_path) / "progress-day-1.md").read_text(encoding="utf-8")
    assert "The run is ending" not in note
    assert br.active_until(path, T0 + timedelta(minutes=13)) is not None
    _booking(tmp_path, seconds=3600, launched=T0 + timedelta(minutes=20))  # a new launch
    assert br.active_until(path, T0 + timedelta(minutes=21)) is not None


def test_an_expired_booking_does_nothing(tmp_path):
    path = _booking(tmp_path)
    queue = FakeQueue()
    assert _tick(tmp_path, queue, T0 + 2 * HOUR)["status"] == "over"
    assert br.active_until(path, T0 + 2 * HOUR) is None and not queue.aspirations


# -- outcome 2: the loop's own brake is held -------------------------------------------------

def _sandbox(tmp_path):
    """Copies of the gate, wrapper and module beside a stub _paths.sh (no real agent in reach)."""
    root = tmp_path / "sandbox"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("productivity-stop-gate.sh", "booked-run.sh", "booked_run.py"):
        shutil.copy(SCRIPTS / name, scripts / name)
    shim = root / "bin" / "python3"
    shim.parent.mkdir()
    shim.write_text(f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" "$@"\n',
                    encoding="utf-8", newline="\n")
    os.chmod(shim, 0o755)
    (scripts / "_paths.sh").write_text(
        'PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"\n'
        'export PATH="$PROJECT_ROOT/bin:$PATH"\n'
        'agent_dir() { echo "$PROJECT_ROOT/agents/$1"; }\n', encoding="utf-8", newline="\n")
    (scripts / "session-signal-exists.sh").write_text("exit 1\n", encoding="utf-8", newline="\n")
    return root


def _run(root, script, args, booking_file, **env_extra):
    env = {**os.environ, "BOOKED_RUN_FILE": Path(booking_file).as_posix() if booking_file else "",
           "MIND_AGENT": "", **env_extra}
    return subprocess.run([BASH, (root / "core" / "scripts" / script).as_posix(), *args],
                          capture_output=True, text=True, env=env, timeout=120)


def test_the_productivity_gate_holds_during_a_booking_only(tmp_path):
    root = _sandbox(tmp_path)
    live = _booking(tmp_path / "live", launched=datetime.now(timezone.utc))
    held = _run(root, "productivity-stop-gate.sh", [], live)
    assert held.returncode == 0, held.stderr
    assert "held: booked run" in held.stdout
    stale = _booking(tmp_path / "stale", launched=datetime.now(timezone.utc) - 3 * HOUR)
    free = _run(root, "productivity-stop-gate.sh", [], stale)
    assert free.returncode == 0, free.stderr
    assert "held" not in free.stdout


def test_the_wrapper_answers_under_msys_no_pathconv(tmp_path):
    root = _sandbox(tmp_path)
    live = _booking(tmp_path / "live", launched=datetime.now(timezone.utc))
    out = _run(root, "booked-run.sh", ["active-until"], live, MSYS_NO_PATHCONV="1")
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().endswith("Z")


def test_the_default_booking_is_the_file_the_launcher_writes(tmp_path):
    """No BOOKED_RUN_FILE: wrapper and module both read <project root>/booking/booking.json."""
    root = _sandbox(tmp_path)
    (root / "core" / "scripts" / "_paths.py").write_text(
        "from pathlib import Path\nPROJECT_ROOT = Path(__file__).resolve().parents[2]\n",
        encoding="utf-8")
    _booking(root, launched=datetime.now(timezone.utc))
    out = _run(root, "booked-run.sh", ["active-until"], None)
    assert out.returncode == 0, out.stdout + out.stderr
    assert out.stdout.strip().endswith("Z")


# -- the precheck lane ------------------------------------------------------------------------

def _battery():
    spec = importlib.util.spec_from_file_location("arb", SCRIPTS / "precheck-always-run-battery.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_lane_runs_the_tick_and_holds_routine_news():
    module = _battery()
    [lane] = [ln for ln in module.LANES if ln["name"] == "booked-run"]
    assert lane["script"] == "booked-run.sh" and lane["apply_flag"]
    assert tuple(lane["extra_args"]) == ("tick", "--json")
    assert set(lane["finds"]["counts"]) == {"filed", "notes_written"}
    routine = {"status": "active", "filed": 1, "notes_written": 1, "stuck": "", "failed": []}
    assert lane["holding"](routine)
    assert lane["holding"](dict(routine, stuck="the last 3 learning steps could not be done")) is None
    assert lane["holding"](dict(routine, failed=[{"reason": "queue: down"}])) is None
