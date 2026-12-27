"""Tests for phase-close.py: runners are injected, no checkpoint or diary is written.

The end-to-end run of the digest's own calls against a temp checkpoint and a temp
diary is test_loop_digest_checkpoint_calls.py.
"""
import importlib.util
import json
import re
import subprocess
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "phase-close.py"
spec = importlib.util.spec_from_file_location("phase_close", SCRIPT)
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)

NOW = "2026-12-22T10:00:00"


def cp(rc=0, err="", out=""):
    return subprocess.CompletedProcess([], rc, out, err)


def runner(calls, results=None):
    results = results or {}

    def run(script, *args):
        calls.append((script, args))
        res = results.get(script, cp(out="ok: phase_end\n"))
        if isinstance(res, Exception):
            raise res
        return res
    return run


def test_phase4_stamps_then_marks_with_the_goal():
    calls = []
    res = pc.close("phase-4-execute", "g-1-1", "execute", run=runner(calls), now=NOW)
    assert calls == [
        ("loop-state-save.sh", ("update", "--set", "phase_completed=execute",
                                "--set", f"last_updated={NOW}", "--if-goal", "g-1-1")),
        ("execution-diary.sh", ("phase-end", "phase-4-execute", "--goal", "g-1-1"))]
    assert res["checkpoint"] == "ok" and res["marker"] == "ok"
    assert res["errors"] == [] and res["notes"] == []


def test_phase6_marks_then_stamps_as_the_digest_did():
    calls = []
    res = pc.close("phase-6-spark", "g-1-2", "spark", run=runner(calls), now=NOW)
    assert [c[0] for c in calls] == ["execution-diary.sh", "loop-state-save.sh"]
    assert calls[0][1] == ("phase-end", "phase-6-spark", "--goal", "g-1-2")
    assert "phase_completed=spark" in calls[1][1]
    assert res["checkpoint"] == "ok" and res["marker"] == "ok"


def test_no_checkpoint_writes_the_marker_alone():
    calls = []
    res = pc.close("phase-4-execute", "g-1-3", None, run=runner(calls))
    assert [c[0] for c in calls] == ["execution-diary.sh"]
    assert res["checkpoint"] == "skipped" and res["marker"] == "ok"


def test_a_failed_stamp_still_writes_the_marker_and_is_reported():
    calls = []
    res = pc.close("phase-4-execute", "g-1-4", "execute", run=runner(
        calls, {"loop-state-save.sh": cp(rc=1, err="WARN[loop-state-save:update] bad key")}))
    assert [c[0] for c in calls] == ["loop-state-save.sh", "execution-diary.sh"]
    assert res["checkpoint"] == "failed" and res["marker"] == "ok"
    assert res["errors"] == ["loop-state-save.sh rc=1: WARN[loop-state-save:update] bad key"]


def test_a_failed_marker_still_stamps_and_is_reported():
    calls = []
    res = pc.close("phase-6-spark", "g-1-5", "spark", run=runner(
        calls, {"execution-diary.sh": RuntimeError("diary down")}))
    assert [c[0] for c in calls] == ["execution-diary.sh", "loop-state-save.sh"]
    assert res["marker"] == "failed" and res["checkpoint"] == "ok"
    assert res["errors"] == ["execution-diary.sh rc=None: RuntimeError: diary down"]


def test_a_writer_that_exits_0_without_writing_is_not_called_ok():
    # A checkpoint anchored to another goal is refused with exit 0 (): not a
    # failure, but not "ok" either, and the whole warning reaches the model.
    warn = ("[loop-state-save] WARN: update REFUSED -- checkpoint at /c is anchored to g-9-9 but the "
            "caller named g-1-6. Wrote nothing, returning 0 for fail-open. " + "x" * 400)
    res = pc.close("phase-4-execute", "g-1-6", "execute", run=runner(
        [], {"loop-state-save.sh": cp(err=warn)}))
    assert res["checkpoint"] == "not-written" and res["marker"] == "ok" and res["errors"] == []
    assert res["notes"] == ["loop-state-save.sh: " + warn]
    # A session that does not keep the diary: exit 0 and no "ok:" line.
    res = pc.close("phase-6-spark", "g-1-6", "spark", run=runner(
        [], {"execution-diary.sh": cp()}))
    assert res["marker"] == "not-written" and res["checkpoint"] == "ok" and res["errors"] == []


def test_a_warning_beside_a_write_stays_ok_and_is_a_note():
    res = pc.close("phase-4-execute", "g-1-9", "execute", run=runner(
        [], {"loop-state-save.sh": cp(err="WARN: unknown key kept")}))
    assert res["checkpoint"] == "ok" and res["notes"] == ["loop-state-save.sh: WARN: unknown key kept"]


def test_main_exit_codes(monkeypatch, capsys):
    outcome = {"errors": []}
    monkeypatch.setattr(pc, "close", lambda phase, goal, ck: dict(outcome, phase=phase))
    assert pc.main(["--phase", "phase-4-execute", "--goal", "g-1-7", "--checkpoint", "execute"]) == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "phase-4-execute"
    outcome["errors"] = ["execution-diary.sh rc=1: x"]
    assert pc.main(["--phase", "phase-6-spark", "--goal", "g-1-7"]) == 3
    capsys.readouterr()
    # A stamp that does not match the phase would resume the graceful stop wrongly.
    assert pc.main(["--phase", "phase-6-spark", "--goal", "g-1-7", "--checkpoint", "execute"]) == 2
    assert pc.main(["--phase", "phase-5-verify", "--goal", "g-1-7"]) == 2
    assert pc.main(["--phase", "phase-4-execute"]) == 2


def test_the_default_timestamp_is_naive_seconds():
    calls = []
    pc.close("phase-4-execute", "g-1-8", "execute", run=runner(calls))
    stamp = calls[0][1][4]
    assert re.fullmatch(r"last_updated=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", stamp)


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "phase-close.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"', 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/phase-close.py" "$@"'):
        assert line in text


# --close-digest (LLM-reduction item 492): loop digest Phase 4.7's loader rides the
# Phase 4 close, so the model reads the path from this output instead of a call.

def test_close_digest_passes_the_loader_answer_on():
    calls = []
    path = "/repo/core/config/iteration-close-digest.md"
    assert pc.close_digest(run=runner(calls, {"load-iteration-close-digest.sh": cp(out=path + "\n")})) == path
    assert calls == [("load-iteration-close-digest.sh", ())]
    # Exit 0 and nothing printed: the digest is already in this session's context.
    assert pc.close_digest(run=runner([], {"load-iteration-close-digest.sh": cp()})) == ""


def test_a_failed_loader_is_named_failed_never_in_context():
    res = pc.close_digest(run=runner([], {"load-iteration-close-digest.sh": cp(rc=1, err="Traceback\nboom")}))
    assert res == "failed: rc 1: Traceback\nboom"
    res = pc.close_digest(run=runner([], {"load-iteration-close-digest.sh": OSError("no bash")}))
    assert res == "failed: rc None: OSError: no bash"


def test_loader_stderr_beside_an_answer_is_a_note():
    notes = []
    res = pc.close_digest(run=runner([], {"load-iteration-close-digest.sh": cp(out="/p\n", err="WARN x")}),
                          notes=notes)
    assert res == "/p" and notes == ["load-iteration-close-digest.sh: WARN x"]


def test_main_close_digest_adds_the_key_and_never_changes_the_exit(monkeypatch, capsys):
    outcome = {"errors": [], "notes": []}
    monkeypatch.setattr(pc, "close", lambda phase, goal, ck: dict(outcome, phase=phase, notes=[]))
    loader = {"load-iteration-close-digest.sh": cp(rc=2, err="tracker unreadable")}
    monkeypatch.setattr(pc, "_run", runner([], loader))
    argv = ["--phase", "phase-4-execute", "--goal", "g-1-7", "--checkpoint", "execute", "--close-digest"]
    assert pc.main(argv) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["close_digest"] == "failed: rc 2: tracker unreadable" and res["errors"] == []
    outcome["errors"] = ["execution-diary.sh rc=1: x"]
    loader["load-iteration-close-digest.sh"] = cp(out="/d.md\n")
    assert pc.main(argv) == 3
    assert json.loads(capsys.readouterr().out)["close_digest"] == "/d.md"
    # Without the flag the loader is not run and the key is absent.
    assert pc.main(argv[:-1]) == 3
    assert "close_digest" not in json.loads(capsys.readouterr().out)


def test_close_digest_is_refused_with_the_spark_phase(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(pc, "close", lambda *a: ran.append(a) or {"errors": []})
    assert pc.main(["--phase", "phase-6-spark", "--goal", "g-1-7", "--checkpoint", "spark",
                    "--close-digest"]) == 2
    assert ran == [] and "phase-4-execute" in capsys.readouterr().err
