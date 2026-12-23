#!/usr/bin/env python3
"""booked_run -- a run with a booked length that works one stated goal for all of it.

A launcher that books such a run writes <project root>/booking/booking.json:
what to learn, the booked length in seconds and the launch time. While that
booking is live, one idempotent tick (the precheck always-run lane) keeps a
plan, keeps a next learning step queued and keeps the current day's progress
note up to date, and the productivity gate neither slows nor ends the run. When
the host ships a skill check, studying waits until it is fixed.

Contract, file locations and every way the run can still end early:
core/config/conventions/booked-run.md.

    active-until   print the booked end and exit 0 while the booking holds the
                   run's own brakes; otherwise exit 1
    tick [--apply] [--final] [--reason TEXT] [--json]
                   one pass. --final (the graceful stop) finishes today's note
                   and releases the hold; a later run's tick resumes the booking
                   while its window is open. Without --apply nothing is written.

An absent, unreadable or malformed booking means there is no booked run, and
every brake works as usual.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

BOOKING_ENV = "BOOKED_RUN_FILE"  # test seam: an explicit booking file path
BOOKING_RELPATH = Path("booking") / "booking.json"  # under the project root; _owner_cite reads it too
STATE_NAME = "state.json"  # beside the booking; only this module writes it
PLAN_ROOT = "learning-plan"  # under the world directory
DAY_S = 86400
MAX_BOOKED_S = 31 * DAY_S
CLOCK_SKEW_S = 300
LAST_STEP_MARGIN_MAX_S = 900
STUCK_AFTER = 3
LOG_LINES_IN_NOTE = 8
OPEN_STATUSES = ("pending", "in-progress")
DEAD_STATUSES = ("blocked", "skipped", "expired")
SKILL_CHECK_MARKER = "[skill-check]"  # a description starting with it is a skill check
SKILL_CHECK_TITLE = "Fix the skill check before studying"
TAG = "booked-run"
LESSON_CATEGORY = "learning"  # a registered label (world/config/categories.yaml)
LESSON_APPLIES_TO = "any"  # the exposure cut reads applies_to in {domain, any}
PLAN_TITLE = "Plan what to learn: split it into areas with practice tasks and checks"
_STEP_RE = re.compile(r"^Learning step (\d+):")
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ASP_WHY = "booked run (core/config/conventions/booked-run.md): one learning aspiration per booking"
_GOAL_WHY = ("booked run: a learning step is filed only when no goal of the booking is open "
             "(core/config/conventions/booked-run.md)")
_TIMEOUT_S = 120


@dataclass(frozen=True)
class Booking:
    key: str
    statement: str
    launched_at: datetime
    booked_seconds: int
    examples: tuple = ()
    check_tasks: tuple = ()

    @property
    def end(self) -> datetime:
        return self.launched_at + timedelta(seconds=self.booked_seconds)

    @property
    def days(self) -> int:
        return max(1, math.ceil(self.booked_seconds / DAY_S))


# -- the booking and this module's state ------------------------------------

def parse_time(value) -> datetime | None:
    """An ISO 8601 time as UTC (a naive one is read as UTC), else None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text[-1] in "Zz":
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _strings(value) -> tuple:
    if not isinstance(value, list):
        return ()
    return tuple(v.strip() for v in value if isinstance(v, str) and v.strip())


def load_booking(path: Path) -> tuple[Booking | None, str]:
    """(booking, "") when usable, else (None, why); why is "absent" for no file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None, "absent"
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return None, f"unreadable: {exc}"
    if not isinstance(data, dict):
        return None, "not a JSON object"
    launched = parse_time(data.get("launched_at"))
    if launched is None:
        return None, "launched_at is missing or not ISO 8601"
    seconds = data.get("booked_seconds")
    if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
            or not 0 < seconds <= MAX_BOOKED_S):
        return None, f"booked_seconds must be a number above 0 and at most {MAX_BOOKED_S}"
    statement = data.get("statement")
    if not isinstance(statement, str) or not statement.strip():
        return None, "statement is missing or empty"
    key = data.get("training_id")
    if not (isinstance(key, str) and _KEY_RE.match(key)):
        key = launched.strftime("%Y%m%d-%H%M%S")
    return Booking(key, statement.strip(), launched, int(seconds),
                   _strings(data.get("examples")), _strings(data.get("check_tasks"))), ""


def state_file(booking_file: Path) -> Path:
    return Path(booking_file).with_name(STATE_NAME)


def load_state(booking_file: Path, booking: Booking) -> dict:
    """This booking's own state. Another launch (key or time differs) starts fresh."""
    fresh = {"key": booking.key, "launched_at": booking.launched_at.isoformat(),
             "aspiration_id": "", "skill_check_filed": False, "plan_goal_filed": False,
             "steps_filed": 0, "notes": {}, "stuck": "", "dead_checks": "", "ended_at": "",
             "end_reason": "", "lessons_minted": []}
    try:
        data = json.loads(state_file(booking_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fresh
    if not isinstance(data, dict) or any(data.get(k) != fresh[k] for k in ("key", "launched_at")):
        return fresh
    return {**fresh, **data}


def in_window(booking: Booking, now: datetime) -> bool:
    return booking.launched_at - timedelta(seconds=CLOCK_SKEW_S) <= now < booking.end


def holds(booking: Booking, state: dict, now: datetime) -> bool:
    """True while the booking keeps the run's own brakes off."""
    return in_window(booking, now) and not state.get("ended_at") and not state.get("stuck")


def active_until(booking_file: Path, now: datetime) -> str | None:
    booking, _ = load_booking(booking_file)
    if booking is None or not holds(booking, load_state(booking_file, booking), now):
        return None
    return _stamp(booking.end)


def day_index(booking: Booking, now: datetime) -> int:
    elapsed = (now - booking.launched_at).total_seconds()
    return min(booking.days, max(1, int(elapsed // DAY_S) + 1))


# -- text -----------------------------------------------------------------------

def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _one_line(text, limit: int) -> str:
    line = " ".join(str(text).split())
    return line if len(line) <= limit else line[: limit - 3].rstrip() + "..."


def _duration(seconds: float) -> str:
    hours, minutes = divmod(int(seconds // 60), 60)
    return f"{hours} h {minutes:02d} min" if hours else f"{minutes} min"


def plan_markdown(booking: Booking) -> str:
    lines = [
        "# Learning plan", "",
        f"What was asked: {_one_line(booking.statement, 2000)}", "",
        f"Booked: {_duration(booking.booked_seconds)}, from {_stamp(booking.launched_at)} "
        f"to {_stamp(booking.end)}.", "",
        "## Areas", "",
        "Each area has practice tasks and a check. Area 1 is a starter: split what was asked into "
        "its real areas, each with its own practice tasks and check, then keep refining them.", "",
        "### Area 1: what this work involves",
        "- Practice: list the concrete tasks someone who does this performs, each with a source.",
        "- Check: can you name at least three of those tasks, each with a source?",
        "- Result: not tried yet", "",
    ]
    if booking.examples:
        lines += ["## Examples from the person who asked", ""]
        lines += [f"- {_one_line(e, 500)}" for e in booking.examples] + [""]
    if booking.check_tasks:
        lines += ["## Tasks to be checked on at the end", ""]
        lines += [f"- {_one_line(t, 500)}" for t in booking.check_tasks] + [""]
    lines += ["## Log", "",
              "(One dated entry per work step: the area, the practice done, the check result, "
              "what comes next.)", ""]
    return "\n".join(lines)


def _goal(booking: Booking, title, description, priority, outcome, blocked_by) -> dict:
    # owner_cites: the person's ask is the booking, and the add path files a goal under
    # an owner label as the owner's only when the cite resolves to a live booking
    # (P7, _owner_cite); without it this goal would wait in the candidate tier.
    goal = {"title": title, "description": description, "priority": priority,
            "participants": ["agent"], "origin_signal": "user_directive",
            "owner_cites": f"booking:{booking.key}",
            "verification": {"outcomes": [outcome], "checks": []}}
    if blocked_by:
        goal["blocked_by"] = list(blocked_by)
    return goal


def plan_goal(booking: Booking, plan_ref: str, blocked_by=()) -> dict:
    return _goal(
        booking,
        PLAN_TITLE,
        f"What was asked: {booking.statement}\n\nThe plan is {plan_ref}. Rewrite its Areas "
        "section with the real areas of what was asked (three or more), each with at least one "
        "practice task and one check you can run yourself. Research on the web unless this home "
        "forbids it, and read any files the person gave you; note your sources. Then write in the "
        "plan's Log which area comes first and why.",
        "HIGH",
        "The plan has at least three areas, each with a practice task and a check, and its Log "
        "names the first area to study.",
        blocked_by)


def step_goal(booking: Booking, number: int, plan_ref: str, blocked_by=()) -> dict:
    # MEDIUM, not HIGH: the person's other requests during the run must still get done.
    return _goal(
        booking,
        f"Learning step {number}: study, practise and check one area of the plan",
        f"What was asked: {booking.statement}\n\nThe plan is {plan_ref}. Pick the area whose "
        "check is untried or weakest. Study it (the web unless this home forbids it, and any files "
        "the person gave you), do its practice task, run its check and record the result "
        "honestly. Add or refine areas as you learn. Finish with a dated Log entry: the area, what "
        "you practised, the check result and what comes next. If you cannot go on (a tool fails "
        "every time, or something you need is missing), write why in the Log and mark this step "
        "blocked.",
        "MEDIUM",
        "The plan's Log has a new dated entry with the area, the practice done, the check result "
        "and what comes next.",
        blocked_by)


def skill_check_goal(booking: Booking, plan_ref: str) -> dict:
    return _goal(
        booking,
        SKILL_CHECK_TITLE,
        f"{SKILL_CHECK_MARKER} Before studying what was asked, run `python3 ../bin/skill-check.py "
        f"status` and do what it says. Study waits for this goal.\n\nWhat was asked: "
        f"{booking.statement}\n\nThe plan is {plan_ref}.",
        "HIGH",
        "`python3 ../bin/skill-check.py fixed` exits 0.",
        ())


def aspiration_body(booking: Booking, plan_ref: str) -> dict:
    return {
        "title": "Learn: " + _one_line(booking.statement, 70),
        "priority": "HIGH", "status": "active", "scope": "sprint",
        "motivation": ("A booked run to learn what was asked: keep studying, practising and "
                       "checking until the booked time is up."),
        "description": (f"What was asked: {booking.statement}\nPlan: {plan_ref}\n"
                        "Filed by core/scripts/booked_run.py "
                        "(core/config/conventions/booked-run.md)."),
        "tags": [TAG, f"{TAG}:{booking.key}"], "origin_signal": "user_directive", "goals": [],
    }


def log_tail(plan_path: Path) -> list:
    try:
        text = plan_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    _, found, after = text.partition("\n## Log")
    if not found:
        return []
    lines = [ln.rstrip() for ln in after.splitlines()[1:] if ln.strip() and not ln.startswith("(")]
    return lines[-LOG_LINES_IN_NOTE:]


def note_markdown(booking: Booking, day: int, now: datetime, done: list, goals: list,
                  tail: list, stuck: str, ending: str) -> str:
    queued = [f"- {g.get('title')}" for g in goals if g.get("status") in OPEN_STATUSES]
    lines = [f"# Progress note, day {day} of {booking.days}", "",
             f"Updated {_stamp(now)}. What was asked: {_one_line(booking.statement, 300)}", "",
             "## Done this day", ""]
    lines += [f"- {g.get('title')}" for g in done] or ["- Nothing finished yet."]
    lines += ["", "## From the plan's log", ""] + (tail or ["(No log entry yet.)"])
    lines += ["", "## Next", ""] + (queued or ["- Nothing queued."])
    lines += ["", f"Booked time left: {_duration(max(0.0, (booking.end - now).total_seconds()))}."]
    if stuck:
        lines.append(f"No further steps are planned: {stuck}.")
    if ending:
        lines.append(f"The run is ending: {_one_line(ending, 300)}.")
    return "\n".join(lines) + "\n"


# -- the queue ------------------------------------------------------------------

class DaemonQueue:
    """The world queue, through the add wrapper and the daemon client (guard-555)."""

    # The one store the three calls below share. A goal is filed into the aspiration this
    # queue read or created, so it always goes to the store that holds that id.
    SOURCE = "world"

    def active_aspirations(self) -> list:
        import _rt  # noqa: PLC0415 - lazy: dry reads and tests do not need it
        data = json.loads(_rt.aspirations_read(source=self.SOURCE, active=True) or "[]")
        if isinstance(data, dict):
            data = data.get("aspirations", [])
        if not isinstance(data, list):
            raise ValueError("active aspirations did not come back as a list")
        return [a for a in data if isinstance(a, dict)]

    def add_aspiration(self, body: dict) -> str:
        from _runtime_bash import BASH  # noqa: PLC0415 (guard-580: never a bare "bash")
        add = shlex.quote((SCRIPT_DIR / "aspirations-add.sh").as_posix())
        proc = subprocess.run(
            [BASH, "-c", f"{add} --source {self.SOURCE} --override-supply {shlex.quote(_ASP_WHY)}"],
            input=json.dumps(body, ensure_ascii=False), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=_TIMEOUT_S)
        try:
            record = json.loads(proc.stdout) if proc.returncode == 0 else {}
        except ValueError:
            record = {}
        asp_id = str(record.get("id") or "") if isinstance(record, dict) else ""
        if not asp_id:
            raise RuntimeError(f"aspirations-add rc={proc.returncode}: {proc.stderr.strip()[-300:]}")
        return asp_id

    def add_goal(self, asp_id: str, goal: dict) -> str:
        import _rt  # noqa: PLC0415
        try:
            resp = _rt.aspirations_add_goal(asp_id, goal, source=self.SOURCE,
                                            overrides={"Duplication": _GOAL_WHY})
        except Exception as exc:
            body = getattr(exc, "body", None)  # the daemon's own reason, not just the status
            raise RuntimeError(f"add-goal: {exc} {str(body or '')[:300]}") from exc
        return str((resp or {}).get("goal_id") or (resp or {}).get("id") or "")

    def add_lesson(self, body: dict) -> dict:
        """Append one reasoning-bank lesson record; the daemon allocates its id."""
        import _rt  # noqa: PLC0415
        try:
            resp = json.loads(_rt.rt_call("POST", "/v1/store/append", query="store=reasoning-bank",
                                          body=json.dumps(body, ensure_ascii=False)))
        except Exception as exc:
            detail = getattr(exc, "body", None)  # the daemon's own reason, not just the status
            raise RuntimeError(f"add-lesson: {exc} {str(detail or '')[:300]}") from exc
        record = resp.get("record") if isinstance(resp, dict) else None
        return record if isinstance(record, dict) else {}


def find_aspiration(aspirations: list, booking: Booking) -> dict | None:
    tag = f"{TAG}:{booking.key}"
    return next((a for a in aspirations if tag in (a.get("tags") or [])), None)


def skill_check_script(booking_file: Path) -> Path:
    """The host's skill check, when it ships one: ../bin/skill-check.py from the project root."""
    return Path(booking_file).resolve().parent.parent.parent / "bin" / "skill-check.py"


def _is_skill_check(goal: dict) -> bool:
    # Only a leading marker counts: other goals quote the person's own words further down.
    return str(goal.get("description") or "").lstrip().startswith(SKILL_CHECK_MARKER)


def skill_check_blockers(aspirations: list, statuses=OPEN_STATUSES) -> list:
    """Skill checks in these statuses; study waits for an open one."""
    return [g["id"] for a in aspirations for g in (a.get("goals") or [])
            if g.get("id") and g.get("status") in statuses and _is_skill_check(g)]


def _blockers(goal: dict) -> list:
    value = goal.get("blocked_by")  # a list, or a bare id string
    return [value] if isinstance(value, str) else list(value or [])


def _step_number(goal: dict) -> int:
    match = _STEP_RE.match(str(goal.get("title") or ""))
    return int(match.group(1)) if match else 0


def stuck_reason(goals: list) -> str:
    last = sorted((g for g in goals if _step_number(g)), key=_step_number)[-STUCK_AFTER:]
    if len(last) == STUCK_AFTER and all(g.get("status") in DEAD_STATUSES for g in last):
        return (f"the last {STUCK_AFTER} learning steps could not be done "
                f"({', '.join(str(g.get('id')) for g in last)})")
    return ""


# -- the tick -------------------------------------------------------------------

def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _file(queue, asp_id: str, goal: dict, apply: bool, report: dict, label: str) -> dict:
    if not apply:
        report["would"].append(label)
        return {**goal, "status": "pending"}
    goal_id = queue.add_goal(asp_id, goal)
    report["filed"] += 1
    return {**goal, "id": goal_id, "status": "pending"}


def _log(plan_path: Path, now: datetime, line: str, apply: bool) -> None:
    if apply and plan_path.exists():
        text = plan_path.read_text(encoding="utf-8")
        _write_atomic(plan_path, text.rstrip("\n") + f"\n- {_stamp(now)}: {line}\n")


def _keep_work_queued(booking, state, aspirations, asp, plan_ref, plan_path, check_script,
                      queue, now, apply, report) -> dict | None:
    """The host's skill check (when it ships one) and the plan goal first, then one learning
    step whenever nothing of the booking can be worked."""
    if asp is None:
        if not apply:
            report["would"].append("create the learning aspiration")
            return None
        asp = {"id": queue.add_aspiration(aspiration_body(booking, plan_ref)), "goals": []}
    state["aspiration_id"] = asp.get("id", "")
    goals = list(asp.get("goals") or [])
    blockers = skill_check_blockers(aspirations)
    if not state["skill_check_filed"] and check_script.is_file():
        if not any(_is_skill_check(g) for g in goals):
            check = _file(queue, asp["id"], skill_check_goal(booking, plan_ref), apply, report,
                          "file the skill-check goal")
            goals.append(check)
            blockers += [check["id"]] if check.get("id") else []
        state["skill_check_filed"] = True
    if not state["plan_goal_filed"]:
        if not any(g.get("title") == PLAN_TITLE for g in goals):
            goals.append(_file(queue, asp["id"], plan_goal(booking, plan_ref, blockers),
                               apply, report, "file the plan goal"))
        state["plan_goal_filed"] = True
    # A goal behind a dead skill check can never run (blocked_by clears only on completion),
    # so it is not queued work: study goes on without the check, and the Log says so once.
    dead = set(skill_check_blockers(aspirations, DEAD_STATUSES))
    marker = ",".join(sorted(dead))
    if dead and marker != state["dead_checks"]:
        _log(plan_path, now, f"the skill check could not be done ({marker}); study goes on "
             "without it.", apply)
    state["dead_checks"] = marker
    open_work = any(g.get("status") in OPEN_STATUSES and not dead.intersection(_blockers(g))
                    for g in goals)
    why = "" if open_work else stuck_reason(goals)  # re-read every tick: reopened work clears it
    if why and why != state["stuck"]:
        _log(plan_path, now, f"no further steps are planned: {why}.", apply)
    state["stuck"] = why
    margin = min(LAST_STEP_MARGIN_MAX_S, booking.booked_seconds // 6)
    if not open_work and not why and (booking.end - now).total_seconds() >= margin:
        number = max([state["steps_filed"]] + [_step_number(g) for g in goals]) + 1
        goals.append(_file(queue, asp["id"], step_goal(booking, number, plan_ref, blockers),
                           apply, report, f"file learning step {number}"))
        state["steps_filed"] = number
    return {**asp, "goals": goals}


def lesson_body(booking, goal, now) -> dict:
    """One reasoning-bank lesson for a learning step this run completed.

    The record carries no goal id anywhere (exposure_candidate("lesson", …) hides a
    lesson whose stored text cites one) and no id field (the daemon allocates it).
    """
    return {
        "type": "success",
        "title": f"Booked run lesson: {_one_line(goal.get('title') or '', 120)}",
        "category": LESSON_CATEGORY,
        "applies_to": LESSON_APPLIES_TO,
        "content": (f"Study step of the booked run {_one_line(booking.statement, 300)}: "
                    f"completed {_one_line(goal.get('title') or '', 200)} at {_stamp(now)}. "
                    "The plan's log holds the dated entry for this step."),
        "tags": [TAG, f"{TAG}:{booking.key}", "lesson"],
    }


def _encode_lessons(booking, state, queue, now, goals, apply, report, log_path=None) -> None:
    """Mint one reasoning-bank lesson for every learning step completed since the last
    tick; remember the ids so no step is taught twice. A failed mint is reported and
    retried next tick (its id was never recorded)."""
    minted = state.get("lessons_minted") or []
    for goal in goals:
        gid = goal.get("id")
        if not (gid and _step_number(goal) and goal.get("status") == "completed"
                and gid not in minted):
            continue
        body = lesson_body(booking, goal, now)
        if not apply:
            report["would"].append(f"encode the lesson for {gid}")
            continue
        record = queue.add_lesson(body)
        new_id = str((record or {}).get("id") or "")
        if not new_id:
            raise RuntimeError(f"reasoning-bank append returned no id for the lesson of {gid}")
        minted.append(gid)
        state["lessons_minted"] = list(minted)
        report["lessons_minted"] += 1
        if log_path is not None:
            _log(log_path, now, f"encoded a reasoning-bank lesson for {gid}", apply)


def _update_notes(booking, state, plan_dir, now, goals, ending, apply, report,
                  refresh=False) -> None:
    """Today's note is rewritten when a goal finishes or the booking resumes; a missed day
    says it was missed."""
    today = day_index(booking, now)
    reported = {gid for ids in state["notes"].values() for gid in ids}
    for day in range(1, today + 1):
        path = plan_dir / f"progress-day-{day}.md"
        ids = list(state["notes"].get(str(day), []))
        if day == today:
            fresh = [g for g in goals if g.get("status") == "completed"
                     and g.get("id") and g["id"] not in reported]
            if path.exists() and not fresh and not ending and not refresh:
                continue
            ids += [g["id"] for g in fresh]
            text = note_markdown(booking, day, now, [g for g in goals if g.get("id") in ids],
                                 goals, log_tail(plan_dir / "plan.md"), state["stuck"], ending)
        elif path.exists():
            continue
        else:
            text = (f"# Progress note, day {day} of {booking.days}\n\n"
                    "No work was recorded on this day.\n")
        if not apply:
            report["would"].append(f"write the progress note for day {day}")
            continue
        _write_atomic(path, text)
        state["notes"][str(day)] = ids
        report["notes_written"] += 1


def tick(booking_file: Path, world_dir: Path, queue, now: datetime, apply: bool = False,
         final: bool = False, reason: str = "") -> dict:
    report = {"status": "", "key": "", "filed": 0, "notes_written": 0, "lessons_minted": 0,
              "plan_written": False, "stuck": "", "failed": [], "would": []}
    booking, why = load_booking(booking_file)
    if booking is None:
        report["status"] = "no-booking" if why == "absent" else "invalid-booking"
        if why != "absent":
            report["failed"].append(
                {"reason": f"booking unusable, so this run is not held as a booked run: {why}"})
        return report
    report["key"] = booking.key
    state = load_state(booking_file, booking)
    saved = json.dumps(state, sort_keys=True)
    if state["ended_at"] and final:
        report["status"] = "ended"  # a second stop adds nothing
        return report
    if now < booking.launched_at - timedelta(seconds=CLOCK_SKEW_S):
        report["status"] = "not-started"
        return report
    if now >= booking.end and not final:
        report["status"] = "over"
        return report
    # A later tick after a graceful stop belongs to a later run of this booking (the launcher
    # moves booking.json away for any other run), so the booking resumes.
    resumed = bool(state["ended_at"])
    report["status"] = "ending" if final else "active"
    plan_dir = Path(world_dir) / PLAN_ROOT / booking.key
    plan_path = plan_dir / "plan.md"
    plan_ref = f"world/{PLAN_ROOT}/{booking.key}/plan.md"
    if not final and not plan_path.exists():
        if apply:
            _write_atomic(plan_path, plan_markdown(booking))
            report["plan_written"] = True
        else:
            report["would"].append("write the plan")
    goals = None
    try:
        aspirations = queue.active_aspirations()
        asp = find_aspiration(aspirations, booking)
        if not final:
            asp = _keep_work_queued(booking, state, aspirations, asp, plan_ref, plan_path,
                                    skill_check_script(booking_file), queue, now, apply, report)
        goals = list((asp or {}).get("goals") or [])
    except Exception as exc:  # noqa: BLE001 - reported, and the next tick retries
        report["failed"].append({"reason": f"queue: {type(exc).__name__}: {exc}"})
    ending = (reason or "graceful stop") if final else ""
    if goals is not None:
        if resumed:
            state["ended_at"] = state["end_reason"] = ""
        _update_notes(booking, state, plan_dir, now, goals, ending, apply, report, resumed)
        try:
            _encode_lessons(booking, state, queue, now, goals, apply, report, log_path=plan_path)
        except Exception as exc:  # noqa: BLE001 - reported, and the next tick retries
            report["failed"].append({"reason": f"lesson: {type(exc).__name__}: {exc}"})
    if final:
        state["ended_at"], state["end_reason"] = now.isoformat(), ending
    report["stuck"] = state["stuck"]
    if apply and json.dumps(state, sort_keys=True) != saved:
        _write_atomic(state_file(booking_file), json.dumps(state, indent=2) + "\n")
    return report


# -- command line ------------------------------------------------------------------

def booking_path() -> Path:
    override = os.environ.get(BOOKING_ENV)
    if override:
        return Path(override)
    import _paths  # noqa: PLC0415
    return Path(_paths.PROJECT_ROOT) / BOOKING_RELPATH


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("active-until")
    tick_args = sub.add_parser("tick")
    tick_args.add_argument("--apply", action="store_true")
    tick_args.add_argument("--final", action="store_true")
    tick_args.add_argument("--reason", default="")
    tick_args.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    if args.cmd == "active-until":
        until = active_until(booking_path(), now)
        if until is None:
            return 1
        print(until)
        return 0
    try:
        import _paths  # noqa: PLC0415
        report = tick(booking_path(), Path(_paths.WORLD_DIR), DaemonQueue(), now,
                      apply=args.apply, final=args.final, reason=args.reason)
    except Exception as exc:  # noqa: BLE001 - a lane must always answer in JSON
        report = {"status": "error", "filed": 0, "notes_written": 0,
                  "failed": [{"reason": f"{type(exc).__name__}: {exc}"}]}
    if args.json:
        print(json.dumps(report))
    else:
        print(f"[booked-run] {report.get('status')}: filed={report.get('filed', 0)} "
              f"notes={report.get('notes_written', 0)} lessons={report.get('lessons_minted', 0)} "
              f"stuck={report.get('stuck') or 'no'}")
        for item in report.get("failed", []):
            print(f"[booked-run] FAILED: {item['reason']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
