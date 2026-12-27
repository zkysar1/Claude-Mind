"""spark-record: a spark pass's counters and answers in one call.

Every test injects the wrapper runner, so none calls the daemon or writes a store.
"""
import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "spark-record.py"
CMD_SH = SCRIPTS / "spark-record.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-spark" / "SKILL.md"

spec = importlib.util.spec_from_file_location("spark_record", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

RECS = [{"id": "exp-g-1-01-old", "created": "2026-12-18T09:00:00"},
        {"id": "exp-g-1-01", "created": "2026-12-19T10:05:00"}]


class Fake:
    def __init__(self, recs=RECS, rc=None):
        self.calls, self.recs, self.rc = [], recs, rc or {}

    def __call__(self, script, *args):
        self.calls.append((script, args))
        rc = self.rc.get(script, 0)
        if script == "experience-read.sh":
            return rc, "" if rc else json.dumps(self.recs), ""
        return rc, "{}", "refused" if rc else ""


def test_one_increment_call_counts_asked_and_fired():
    f = Fake()
    r = m.record("g-1-01", ["sq-1", "sq-2"], ["sq-2", "sq-9"], answers=False, run=f)
    assert f.calls == [("spark-questions-increment.sh",
                        ("sq-1", "times_asked", "sq-2", "times_asked", "sq-9", "times_asked",
                         "sq-2", "sparks_generated", "sq-9", "sparks_generated"))]
    assert r["answers"] == "skipped" and r["increment"] == "ok"
    assert m.line(r) == "spark: asked=3 fired=2 increment=ok answers=skipped"


def test_iso_floor_keeps_this_iterations_record():
    f = Fake()
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], floor="2026-12-19T10:00:00", run=f)
    assert r["answers"] == "kept" and r["experience"] == "exp-g-1-01"
    assert f.calls[-1] == ("experience-update-field.sh",
                           ("exp-g-1-01", "spark_answers", '{"asked": ["sq-1"], "fired": ["sq-1"]}'))


def test_epoch_floor_is_read_as_utc():
    epoch = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    r = m.record("g-1-01", ["sq-1"], [], floor=str(int(epoch)), run=Fake())
    assert r["answers"] == "kept" and r["experience"] == "exp-g-1-01"
    later = datetime(2026, 12, 19, 10, 6, 0, tzinfo=timezone.utc).timestamp()
    r = m.record("g-1-01", ["sq-1"], [], floor=str(int(later)), run=Fake())
    assert r["answers"] == "not-kept" and r["why"] == "no current record"


def test_no_floor_and_an_earlier_runs_record_are_never_written():
    f = Fake()
    r = m.record("g-1-01", ["sq-1"], [], floor=None, run=f)
    assert r == {"goal": "g-1-01", "asked": ["sq-1"], "fired": [], "increment": "ok",
                 "answers": "not-kept", "why": "no floor"}
    assert [s for s, _ in f.calls] == ["spark-questions-increment.sh"]
    f = Fake(recs=RECS[:1])
    r = m.record("g-1-01", ["sq-1"], [], floor="2026-12-19T00:00:00", run=f)
    assert r["why"] == "no current record"
    assert "experience-update-field.sh" not in [s for s, _ in f.calls]


def test_refused_write_and_failed_reads_are_fail_open():
    r = m.record("g-1-01", ["sq-1"], [], floor="2026-12-19T00:00:00",
                 run=Fake(rc={"experience-update-field.sh": 1}))
    assert r["answers"] == "not-kept" and r["why"] == "write refused"
    assert m.line(r) == "spark: asked=1 fired=0 increment=ok answers=not-kept (write refused)"
    r = m.record("g-1-01", ["sq-1"], [], floor="2026-12-19T00:00:00",
                 run=Fake(rc={"experience-read.sh": 3, "spark-questions-increment.sh": 1}))
    assert r["increment"] == "failed" and r["why"].startswith("experience read failed")


def test_parse_floor_forms():
    assert m.parse_floor("2026-12-19T10:00:00Z") == datetime(2026, 12, 19, 10, 0, 0)
    assert m.parse_floor("") is None and m.parse_floor("soon") is None


def test_cli_needs_a_question_and_help_runs():
    assert m.main(["--goal", "g-1-01"]) == 2
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--no-answers" in proc.stdout


def test_skill_uses_the_script_on_both_paths():
    text = SKILL.read_text(encoding="utf-8")
    assert "pairs +=" not in text and "<all pairs>" not in text
    assert "spark-record.sh --goal {goal.id}" in text
    assert text.count("spark-record.sh --goal") == 2 and "--no-answers" in text
    assert "spark-questions-increment.sh" in text and "spark_answers" in text


# ── --floor auto (item 388): the script finds this iteration's start ──────────
EXECUTE = REPO / ".claude" / "skills" / "aspirations-execute" / "SKILL.md"
NULL = (0, "null\n", "")


class AutoFake(Fake):
    """Fake that also answers the three floor sources; each is (rc, stdout, stderr)."""

    def __init__(self, slot=NULL, checkpoint=(1, "null", ""), diary=(0, "[]", ""), **kw):
        super().__init__(**kw)
        self.src = {"wm-read.sh": slot, "loop-state-save.sh": checkpoint, "execution-diary.sh": diary}

    def __call__(self, script, *args):
        if script in self.src:
            self.calls.append((script, args))
            return self.src[script]
        return super().__call__(script, *args)


def _j(obj):
    return 0, json.dumps(obj), ""


SLOT = _j({"goal_id": "g-1-01", "outcome": "deep", "occurrence_started_at": "2026-12-19T10:01:00",
           "set_at": "2026-12-19T10:30:00"})
CKPT = _j({"goal_id": "g-1-01", "selected_at": "2026-12-19T10:02:00", "phase": "execute"})
DIARY = _j([{"entry_type": "phase_start", "phase": "phase-4-execute", "goal_id": "g-1-01",
             "timestamp": "2026-12-18T08:00:00"},
            {"entry_type": "phase_start", "phase": "phase-4-execute", "goal_id": "g-1-01",
             "timestamp": "2026-12-19T10:03:00"},
            {"entry_type": "phase_end", "phase": "phase-4-execute", "goal_id": "g-1-01",
             "timestamp": "2026-12-19T10:04:00"},
            {"entry_type": "phase_start", "phase": "phase-5-verify", "goal_id": "g-1-01",
             "timestamp": "2026-12-19T10:04:30"}])


def test_auto_the_slots_time_wins_for_its_goal():
    f = AutoFake(slot=SLOT, checkpoint=CKPT, diary=DIARY)
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], floor="auto", run=f)
    assert (r["floor_source"], r["floor"]) == ("occurrence_started_at", "2026-12-19T10:01:00")
    assert r["answers"] == "kept" and r["experience"] == "exp-g-1-01"
    assert f.calls[1] == ("wm-read.sh", ("pending_phase_6_spark", "--json"))
    assert "loop-state-save.sh" not in [s for s, _ in f.calls]
    assert m.line(r).endswith("answers=kept exp-g-1-01 floor=occurrence_started_at 2026-12-19T10:01:00")


def test_auto_a_slot_naming_another_goal_is_passed_over_and_the_checkpoint_wins():
    other = _j({"goal_id": "g-9-09", "occurrence_started_at": "2026-12-19T09:00:00"})
    f = AutoFake(slot=other, checkpoint=CKPT, diary=DIARY)
    r = m.record("g-1-01", ["sq-1"], [], floor="auto", run=f)
    assert (r["floor_source"], r["floor"]) == ("selected_at", "2026-12-19T10:02:00")
    assert f.calls[2] == ("loop-state-save.sh", ("read",))
    assert "execution-diary.sh" not in [s for s, _ in f.calls]
    # The slot's own goal with an empty claim time falls through as well.
    empty = _j({"goal_id": "g-1-01", "occurrence_started_at": ""})
    r = m.record("g-1-01", ["sq-1"], [], floor="auto", run=AutoFake(slot=empty, checkpoint=CKPT))
    assert r["floor_source"] == "selected_at"


def test_auto_the_newest_phase_4_marker_is_the_last_resort():
    ck_other = _j({"goal_id": "g-9-09", "selected_at": "2026-12-19T09:00:00"})
    f = AutoFake(checkpoint=ck_other, diary=DIARY)
    r = m.record("g-1-01", ["sq-1"], [], floor="auto", run=f)
    assert (r["floor_source"], r["floor"]) == ("phase-4-execute", "2026-12-19T10:03:00")
    assert ("execution-diary.sh", ("read", "--goal", "g-1-01", "--json")) in f.calls
    assert r["answers"] == "kept" and r["experience"] == "exp-g-1-01"
    # The floor still protects: a marker after the only record keeps nothing.
    late = _j([{"entry_type": "phase_start", "phase": "phase-4-execute", "goal_id": "g-1-01",
                "timestamp": "2026-12-19T11:00:00"}])
    r = m.record("g-1-01", ["sq-1"], [], floor="auto", run=AutoFake(diary=late))
    assert r["answers"] == "not-kept" and r["why"] == "no current record"


def test_auto_with_nothing_readable_keeps_no_floor_and_never_reads_experience():
    f = AutoFake()
    r = m.record("g-1-01", ["sq-1"], [], floor="auto", run=f)
    assert r["answers"] == "not-kept" and r["why"] == "no floor" and "floor_source" not in r
    assert [s for s, _ in f.calls] == ["spark-questions-increment.sh", "wm-read.sh",
                                       "loop-state-save.sh", "execution-diary.sh"]
    assert m.line(r) == "spark: asked=1 fired=0 increment=ok answers=not-kept (no floor)"


def test_auto_read_errors_are_named_never_guessed():
    f = AutoFake(slot=(3, "", "daemon down"), checkpoint=(0, "{not json", ""), diary=(1, "", "boom"))
    r = m.record("g-1-01", ["sq-1"], [], floor="auto", run=f)
    assert r["answers"] == "not-kept" and "experience-read.sh" not in [s for s, _ in f.calls]
    assert r["why"] == ("no floor: pending_phase_6_spark read failed (rc=3); iteration checkpoint "
                        "unreadable; execution diary read failed (rc=1)")
    # A failed source does not hide a later one that names the goal.
    r = m.record("g-1-01", ["sq-1"], [], floor="auto", run=AutoFake(slot=(3, "", ""), checkpoint=CKPT))
    assert r["floor_source"] == "selected_at" and r["answers"] == "kept"


def test_explicit_floor_and_the_routine_path_read_no_floor_source():
    f = AutoFake(slot=SLOT, checkpoint=CKPT, diary=DIARY)
    m.record("g-1-01", ["sq-1"], [], floor="2026-12-19T10:00:00", run=f)
    m.record("g-1-01", ["sq-1"], [], floor="auto", answers=False, run=f)
    assert not {"wm-read.sh", "loop-state-save.sh", "execution-diary.sh"} & {s for s, _ in f.calls}


def test_cli_defaults_to_auto(monkeypatch, capsys):
    f = AutoFake(checkpoint=CKPT)
    monkeypatch.setattr(m, "_run", f)
    assert m.main(["--goal", "g-1-01", "--asked", "sq-1"]) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first == ("spark: asked=1 fired=0 increment=ok answers=kept exp-g-1-01 "
                     "floor=selected_at 2026-12-19T10:02:00")


def test_skills_carry_no_floor_by_hand():
    assert "phase_4_started_at" not in EXECUTE.read_text(encoding="utf-8")
    text = SKILL.read_text(encoding="utf-8")
    assert "phase_4_started_at" not in text and "spark-record.sh --goal {goal.id}" in text
    assert "--floor" not in text


# ── --log (item 403): the script writes the spark evolution-log row ───────────
class LogFake(Fake):
    """Fake that also takes the evolution-log-append.sh body on stdin and keeps the rows."""

    def __init__(self, log=(0, "{}", ""), **kw):
        super().__init__(**kw)
        self.log, self.rows = log, []

    def __call__(self, script, *args, stdin=None):
        if script == "evolution-log-append.sh":
            self.calls.append((script, args))
            self.rows.append(json.loads(stdin))
            if isinstance(self.log, Exception):
                raise self.log
            return self.log
        return super().__call__(script, *args)


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def test_log_writes_the_deep_row_the_skill_typed_and_keeps_the_answers():
    f = LogFake()
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], floor="2026-12-19T10:00:00", run=f, log="added a source")
    # The shape and key order of the hand-typed call: event, details, date.
    assert f.rows == [{"event": "spark", "details": "Goal g-1-01 sparked: added a source", "date": _today()}]
    assert list(f.rows[0]) == ["event", "details", "date"]
    assert f.calls[1] == ("evolution-log-append.sh", ())      # after the increment, no flags
    assert r["log"] == "ok" and r["answers"] == "kept" and r["increment"] == "ok"
    assert m.line(r) == "spark: asked=1 fired=1 increment=ok answers=kept exp-g-1-01 log=ok"


def test_log_on_the_routine_path_writes_the_routine_row():
    f = LogFake()
    r = m.record("g-1-01", ["sq-1", "sq-2"], ["sq-2"], answers=False, run=f, log="new hypothesis")
    assert f.rows == [{"event": "routine_spark", "details": "Goal g-1-01 routine-sparked: new hypothesis",
                       "date": _today()}]
    assert r["log"] == "ok" and r["answers"] == "skipped"
    assert m.line(r) == "spark: asked=2 fired=1 increment=ok answers=skipped log=ok"


def test_nothing_fired_or_no_log_writes_no_row():
    f = LogFake()
    r = m.record("g-1-01", ["sq-1"], [], answers=False, run=f, log="nothing")
    assert f.rows == [] and r["log"] == "none" and m.line(r).endswith("answers=skipped log=none")
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], answers=False, run=f)
    assert f.rows == [] and "log" not in r and "log_error" not in r
    assert m.line(r) == "spark: asked=1 fired=1 increment=ok answers=skipped"


def test_a_refused_or_raising_log_hides_neither_the_counters_nor_the_answers():
    f = LogFake(log=(1, "", "Validation error: bad date"))
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], floor="2026-12-19T10:00:00", run=f, log="x")
    assert r["log"] == "failed" and r["log_error"] == "Validation error: bad date"
    assert r["increment"] == "ok" and r["answers"] == "kept"
    assert [s for s, _ in f.calls] == ["spark-questions-increment.sh", "evolution-log-append.sh",
                                       "experience-read.sh", "experience-update-field.sh"]
    assert m.line(r).endswith("answers=kept exp-g-1-01 log=failed (Validation error: bad date)")
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], answers=False, run=LogFake(log=(3, "", "")), log="x")
    assert r["log"] == "failed" and r["log_error"] == "rc=3"
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], answers=False,
                 run=LogFake(log=subprocess.TimeoutExpired("bash", 120)), log="x")
    assert r["log"] == "failed" and r["log_error"].startswith("TimeoutExpired")
    # A failed increment still logs, and the log never rewrites the increment result.
    f = LogFake(rc={"spark-questions-increment.sh": 1})
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], answers=False, run=f, log="x")
    assert r["increment"] == "failed" and r["log"] == "ok" and len(f.rows) == 1


def test_cli_log_exit_codes_and_output(monkeypatch, capsys):
    f = LogFake()
    monkeypatch.setattr(m, "_run", f)
    assert m.main(["--goal", "g-1-01", "--asked", "sq-1", "--fired", "sq-1", "--no-answers",
                   "--log", "  a new idea  "]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "spark: asked=1 fired=1 increment=ok answers=skipped log=ok"
    assert json.loads(out[1])["log"] == "ok" and f.rows[0]["details"] == "Goal g-1-01 routine-sparked: a new idea"
    calls = len(f.calls)
    assert m.main(["--goal", "g-1-01", "--fired", "sq-1", "--log", "  "]) == 2   # bad argument: no write
    assert len(f.calls) == calls
    f = LogFake(log=(1, "", "refused"))
    monkeypatch.setattr(m, "_run", f)
    assert m.main(["--goal", "g-1-01", "--fired", "sq-1", "--no-answers", "--log", "x"]) == 0   # fail-open


def test_skill_has_the_script_write_the_spark_rows():
    text = SKILL.read_text(encoding="utf-8")
    assert "routine-sparked:" not in text and "sparked: {description" not in text
    # Single quotes: in double quotes bash drops a $N and runs a backtick pair.
    assert text.count("[--log '<what changed, no apostrophe>']") == 2 and '--log "' not in text
    # The counters and spark_answers have one writer, so the text must not ask for a second.
    assert "spark-questions-increment.sh <id>" not in text
    assert text.count("spark-record.sh --goal") == 2


def test_the_real_runner_pipes_the_row_on_stdin(monkeypatch, tmp_path):
    # Stand-in wrappers in a temp dir: the increment succeeds, the log wrapper keeps its stdin.
    sink = tmp_path / "row.json"
    (tmp_path / "spark-questions-increment.sh").write_text("exit 0\n", encoding="utf-8")
    (tmp_path / "evolution-log-append.sh").write_text('cat > "%s"\n' % sink.as_posix(), encoding="utf-8")
    monkeypatch.setattr(m, "SCRIPT_DIR", tmp_path)
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], answers=False, log="tied two ideas")
    assert r["log"] == "ok" and r["increment"] == "ok"
    assert json.loads(sink.read_text(encoding="utf-8")) == {
        "event": "routine_spark", "details": "Goal g-1-01 routine-sparked: tied two ideas", "date": _today()}


def test_an_increment_that_hangs_costs_the_counters_not_the_row(monkeypatch, tmp_path):
    # The timeout ended the script with a traceback before the row was written.
    sink = tmp_path / "row.json"
    (tmp_path / "spark-questions-increment.sh").write_text("exec sleep 30\n", encoding="utf-8")
    (tmp_path / "evolution-log-append.sh").write_text('cat > "%s"\n' % sink.as_posix(), encoding="utf-8")
    monkeypatch.setattr(m, "SCRIPT_DIR", tmp_path)
    monkeypatch.setattr(m, "TIMEOUT", 1)
    r = m.record("g-1-01", ["sq-1"], ["sq-1"], answers=False, log="tied two ideas")
    assert r["increment"].startswith("failed") and r["log"] == "ok" and sink.is_file()


# ── --asked active (item 521): the script reads the active set itself ─────────
ACTIVE_ROWS = [{"id": "sq-001", "category": "a", "text": "x"},
               {"id": "sq-002", "category": "b", "text": "y"},
               {"id": "sq-050", "category": "a", "text": "z"}]


class ActiveFake(LogFake):
    """LogFake whose spark-questions-read.sh answers `read` = (rc, stdout, stderr)."""

    def __init__(self, read=(0, json.dumps(ACTIVE_ROWS), ""), **kw):
        super().__init__(**kw)
        self.read = read

    def __call__(self, script, *args, stdin=None):
        if script == "spark-questions-read.sh":
            self.calls.append((script, args))
            return self.read
        return super().__call__(script, *args, stdin=stdin)


def test_asked_active_counts_every_active_id_in_order(monkeypatch, capsys):
    f = ActiveFake()
    monkeypatch.setattr(m, "_run", f)
    assert m.main(["--goal", "g-1-01", "--asked", "active", "--fired", "sq-002",
                   "--floor", "2026-12-19T10:00:00"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "spark: asked=3 (active) fired=1 increment=ok answers=kept exp-g-1-01"
    assert f.calls[0] == ("spark-questions-read.sh", ("--active", "--brief"))
    assert f.calls[1] == ("spark-questions-increment.sh",
                          ("sq-001", "times_asked", "sq-002", "times_asked", "sq-050", "times_asked",
                           "sq-002", "sparks_generated"))
    res = json.loads(out[1])
    assert res["asked"] == ["sq-001", "sq-002", "sq-050"] and res["asked_from"] == "active"
    assert f.calls[-1][1][2] == '{"asked": ["sq-001", "sq-002", "sq-050"], "fired": ["sq-002"]}'


def test_an_explicit_list_reads_no_active_set(monkeypatch, capsys):
    f = ActiveFake()
    monkeypatch.setattr(m, "_run", f)
    assert m.main(["--goal", "g-1-01", "--asked", "sq-001", "--no-answers"]) == 0
    assert "spark-questions-read.sh" not in [s for s, _ in f.calls]
    assert capsys.readouterr().out.splitlines()[0] == "spark: asked=1 fired=0 increment=ok answers=skipped"


def test_an_unresolved_active_set_writes_nothing_and_never_says_zero(monkeypatch, capsys):
    cases = [((1, "", "spark-questions-read.sh: store_unreadable\n"),
              "active read failed (rc=1): spark-questions-read.sh: store_unreadable"),
             ((3, "", ""), "active read failed (rc=3)"),
             ((0, "Error: x", ""), "active read is not a JSON list"),
             ((0, "[]", ""), "active read named no question"),
             ((0, '[{"category": "a"}]', ""), "active read named no question")]
    for read, why in cases:
        f = ActiveFake(read=read)
        monkeypatch.setattr(m, "_run", f)
        assert m.main(["--goal", "g-1-01", "--asked", "active", "--fired", "sq-001",
                       "--log", "a thing"]) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[0] == (f"spark: asked=unresolved ({why}) fired=1 increment=skipped "
                          "answers=skipped log=skipped")
        assert "asked=0" not in out[0]
        assert [s for s, _ in f.calls] == ["spark-questions-read.sh"] and f.rows == []
        assert json.loads(out[1])["asked"] == "unresolved"


def test_unresolved_without_log_names_no_log():
    r = m.unresolved("g-1-01", [], "active read failed (rc=1)", None)
    assert "log" not in r
    assert m.line(r) == ("spark: asked=unresolved (active read failed (rc=1)) fired=0 "
                         "increment=skipped answers=skipped")


def test_full_spark_passes_active_and_the_routine_path_keeps_its_list():
    text = SKILL.read_text(encoding="utf-8")
    assert text.count("--asked <every id asked>") == 1   # the routine path's subset only
    assert "spark-record.sh --goal {goal.id} --asked active --fired <ids that sparked>" in text
    assert "`asked=unresolved`: re-run, ids typed" in text
    routine = text[text.index('IF outcome_class == "routine_spark":'):text.index("RETURN  # Skip full spark")]
    assert "--asked <every id asked> --fired <ids that sparked> --no-answers" in routine
