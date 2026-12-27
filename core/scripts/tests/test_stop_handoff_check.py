"""test_stop_handoff_check.py — graceful-stop D7 handoff check ().

D7 must not flip agent-mode until THIS stop has written handoff.yaml. The
fast consolidation path's only handoff writer (digest Step 9) sits past the
200-line limit a vessel mind read the digest with, and D7 still printed
"handoff saved" (3/3 vessel graceful endings had no handoff.yaml). A later judged
run (g-391-398) got Step 9 reprinted by the refusal and still left none, so the
check writes the file from one sentence, and a refusal prints that one command.

Lanes:
  1. absent -> rc 1, the one command printed, and a marked handoff without words
  2. fresh (written after the GS-0 stamp) -> rc 0, "Handoff saved"
  3. stale (older than the GS-0 stamp) -> rc 1
  4. --proceed-without-handoff "<why>" -> rc 0, reason printed AND logged
  5. resume: GS-0 re-writes the checkpoint but keeps stop_started_at, so a
     handoff from before the interruption still passes
  6. no checkpoint -> stop-target-mode mtime is the reference (the measured
     vessel run skipped GS-0's write)
  7. no reference at all -> refused, with a re-stamp step
  8. an empty file is not a handoff
  9. --next writes the Mind's words; the printed blank, or nothing, is no words
 10. a handoff the Mind wrote itself is never touched; one that a script wrote is
 11. vessel call shape: MIND_AGENT prefix, MIND_AGENT unset, cwd = repo root
 12. D7 wiring: the check leads the mode flip on the same && chain, and the
     fixed D7 text no longer claims "handoff saved"
 13. leftover checkpoint (g-373-141): an earlier stop missed D7.1, so the new
     stop's GS-0 kept the old stamp; the fresh stop-target-mode is the
     reference and the earlier stop's handoff is refused
 14. resume with stop-target-mode present: the request predates GS-0, so the
     checkpoint stamp still wins and a pre-interruption handoff passes
 15. a non-UTF-8 handoff is refused as invalid, not failed open
 16. --step D4.1: pre-flush wording (no D7 / D7.1 text) and telemetry caller
 17. D4.1 wiring: the early check sits after D4, before D6.62's commit and
     D6.7's flush
 18. each step asks for the words once, then lets the stop go on
 19. the skill's own D4.1 and D7 lines, run in a sandbox: with words, without
     words, and when D4.1 was left out
 20. the kept words are printed back, so what the shell took out of them is seen
 21. an earlier session's handoff that is still here is quoted in the new one
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
REPO = CORE_SCRIPTS.parents[1]
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bash_helpers import BASH  # noqa: E402
import stop_checkpoint as sc  # noqa: E402
import stop_handoff_check as shc  # noqa: E402
from test_graceful_stop_d7_signoff import (  # noqa: E402
    SKILL, _bash, _run_d7, _signed_off, _stopping_agent, workspace,
)

__all__ = ["workspace"]  # the shared copied-core sandbox fixture

HANDOFF = "session_number: 7\nnext_focus: finish g-1\nfirst_action:\n  goal_id: g-1\n"
WORDS = "Learned: the gate's keeper trades for bread. Next: bring bread to the keeper."


@pytest.fixture(autouse=True)
def _a_bound_agent(monkeypatch):
    """The builder that writes the file wants an agent, and every production call has one."""
    monkeypatch.delenv("MIND_AGENT", raising=False)  # first: in a released copy both names are this one
    monkeypatch.setenv("MIND_AGENT", "zz-handoff-tester")


def _doc(session: Path) -> dict:
    return yaml.safe_load((session / "handoff.yaml").read_text(encoding="utf-8"))


def _printed_commands(out: str) -> list:
    return [ln.strip() for ln in out.splitlines() if "stop-handoff-check.sh" in ln and " --next " in ln]


def _stamp_stop(session: Path, seconds_ago: int = 60) -> float:
    """The production GS-0 write, then backdate stop_started_at."""
    rec = sc.write_checkpoint(session, "assistant")
    start = time.time() - seconds_ago
    rec["stop_started_at"] = shc._iso(start)
    (session / sc.CHECKPOINT_NAME).write_text(json.dumps(rec), encoding="utf-8")
    return start


def _run(session: Path, *extra: str, capsys):
    rc = shc.main(["--session-dir", str(session), *extra])
    return rc, capsys.readouterr().out


def test_absent_refuses_with_the_one_command_that_passes(tmp_path, capsys, monkeypatch):
    _stamp_stop(tmp_path)
    # The cwd is pinned beside the session dir so the outside-cwd branch runs wherever the basetemp lives: a
    # basetemp inside the checkout put the session dir under the cwd and printed a relative path.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 1
    assert "STOP NOT FINISHED" in out and "does not exist" in out
    # A session dir outside cwd takes the fallback branch, which prints POSIX too
    # ().
    assert f"{(tmp_path / shc.HANDOFF_NAME).as_posix()} does not exist" in out
    assert _printed_commands(out) == [
        "MIND_AGENT=zz-handoff-tester bash core/scripts/stop-handoff-check.sh "
        f'--next "{shc.NEXT_BLANK}"']
    assert "goal-selector" not in out and "session_number:" not in out, "Step 9 is not reprinted"
    assert "Handoff saved" not in out
    # What the next session finds if nothing more comes: no count, no goal and no words made up.
    doc = _doc(tmp_path)
    assert doc["next_focus"] == shc.NO_WORDS
    assert doc["first_action"]["goal_id"] is None and doc["hypotheses_pending"] is None
    assert doc["session_summary"] == {
        "goals_completed": None, "goals_failed": None, "key_outcomes": [],
        "written_by": "stop-handoff-check", "wordless_at": "D7"}


def test_fresh_handoff_passes(tmp_path, capsys):
    _stamp_stop(tmp_path)
    (tmp_path / "handoff.yaml").write_text(HANDOFF, encoding="utf-8")
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 0
    assert out.startswith("Handoff saved")
    assert "(stop-checkpoint)" in out


def test_stale_handoff_refuses(tmp_path, capsys):
    start = _stamp_stop(tmp_path)
    h = tmp_path / "handoff.yaml"
    h.write_text(HANDOFF, encoding="utf-8")
    os.utime(h, (start - 3600, start - 3600))
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 1
    assert "BEFORE this stop began" in out
    assert len(_printed_commands(out)) == 1
    assert _doc(tmp_path)["next_focus"] == shc.NO_WORDS, "the earlier session's is not passed on"


def test_override_passes_and_logs_reason(tmp_path, capsys, monkeypatch):
    import _gate_log
    calls = []
    monkeypatch.setattr(_gate_log, "log", lambda *a, **k: calls.append((a, k)))
    _stamp_stop(tmp_path)
    why = "consolidation crashed twice; handoff builder unavailable"
    rc, out = _run(tmp_path, "--proceed-without-handoff", why, capsys=capsys)
    assert rc == 0
    assert "Handoff NOT saved" in out and why in out
    assert "Handoff saved" not in out
    assert _doc(tmp_path)["next_focus"] == f"{shc.NO_WORDS} Its reason: {why}"
    (args, kwargs), = calls
    assert args == ("stop-handoff-check", "override")
    assert kwargs["override_reason"] == why
    assert kwargs["trigger_matched"] == "absent"


def test_every_decision_is_logged(tmp_path, capsys, monkeypatch):
    import _gate_log
    calls = []
    monkeypatch.setattr(_gate_log, "log", lambda *a, **k: calls.append(a))
    _stamp_stop(tmp_path)
    _run(tmp_path, capsys=capsys)
    (tmp_path / "handoff.yaml").write_text(HANDOFF, encoding="utf-8")
    _run(tmp_path, capsys=capsys)
    assert calls == [("stop-handoff-check", "block"), ("stop-handoff-check", "pass")]


def test_resume_keeps_the_original_stop_start(tmp_path, capsys):
    _stamp_stop(tmp_path, seconds_ago=600)
    h = tmp_path / "handoff.yaml"
    h.write_text(HANDOFF, encoding="utf-8")
    written = time.time() - 300  # handoff landed before the interruption
    os.utime(h, (written, written))
    rec = sc.write_checkpoint(tmp_path, "assistant")  # --resume re-entry: file is new
    assert rec["resume_count"] == 1
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 0, out


def test_target_mode_is_the_fallback_reference(tmp_path, capsys):
    tm = tmp_path / "stop-target-mode"
    tm.write_text("assistant\n", encoding="utf-8")
    requested = time.time() - 120
    os.utime(tm, (requested, requested))
    h = tmp_path / "handoff.yaml"
    h.write_text(HANDOFF, encoding="utf-8")
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 0 and "(stop-target-mode)" in out
    os.utime(h, (requested - 60, requested - 60))
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 1 and "BEFORE this stop began" in out


def test_no_reference_refuses_with_restamp(tmp_path, capsys):
    (tmp_path / "handoff.yaml").write_text(HANDOFF, encoding="utf-8")
    rc, out = _run(tmp_path, "--agent", "alpha", capsys=capsys)
    assert rc == 1
    assert "cannot be dated" in out
    assert "1. Re-stamp the stop start: MIND_AGENT=alpha" in out
    assert "3. Re-run the D7 command unchanged." in out
    # It may be this stop's own, so words don't replace it before the stop is dated.
    rc, _out = _run(tmp_path, "--next", WORDS, capsys=capsys)
    assert rc == 1 and (tmp_path / "handoff.yaml").read_text(encoding="utf-8") == HANDOFF


def test_empty_handoff_is_not_a_handoff(tmp_path, capsys):
    _stamp_stop(tmp_path)
    (tmp_path / "handoff.yaml").write_text("", encoding="utf-8")
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 1 and "empty or not a YAML mapping" in out


def test_internal_crash_fails_open(tmp_path, capsys, monkeypatch):
    import _gate_log
    calls = []
    monkeypatch.setattr(_gate_log, "log", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(shc, "inspect_handoff",
                        lambda _d: (_ for _ in ()).throw(RuntimeError("boom")))
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 0
    assert out.startswith("Handoff NOT VERIFIED") and "RuntimeError: boom" in out
    assert "Handoff saved" not in out
    # The cause reaches the telemetry row, not only stdout ().
    (args, kwargs), = calls
    assert args == ("stop-handoff-check", "fail_open")
    assert kwargs["gate_error"] == "RuntimeError: boom"


def test_no_agent_fails_open_with_the_cause_on_the_row(capsys, monkeypatch):
    import _gate_log
    calls = []
    monkeypatch.setattr(_gate_log, "log", lambda *a, **k: calls.append((a, k)))
    for var in ("MIND_AGENT", "MIND_AGENT"):
        monkeypatch.delenv(var, raising=False)
    rc = shc.main([])
    out = capsys.readouterr().out
    assert rc == 0 and out.startswith("Handoff NOT VERIFIED")
    (args, kwargs), = calls
    assert args == ("stop-handoff-check", "fail_open")
    assert kwargs["trigger_matched"] == "no-agent"
    assert "no agent resolved" in kwargs["gate_error"]


@pytest.mark.parametrize("step", ["D4.1", "D7"])
def test_words_write_the_handoff(tmp_path, capsys, step):
    _stamp_stop(tmp_path)
    rc, out = _run(tmp_path, "--step", step, "--next", WORDS, capsys=capsys)
    assert rc == 0 and out.startswith("Handoff saved"), out
    doc = _doc(tmp_path)
    assert doc["next_focus"] == WORDS
    assert doc["session_summary"]["written_by"] == "stop-handoff-check"
    assert "wordless_at" not in doc["session_summary"]
    rc, out = _run(tmp_path, capsys=capsys)  # D7 as the skill runs it, without --next
    assert rc == 0 and out.startswith("Handoff saved"), out


@pytest.mark.parametrize("given, kept", [
    (["Learned", "to", "wait.", "Next:", "g-1."], "Learned to wait. Next: g-1."),  # no quotes typed
    ([f"<{WORDS}>"], WORDS),                                                       # brackets left on
    ([f"{shc.NEXT_BLANK} {WORDS}"], WORDS),                                        # blank left before it
    ([shc.NEXT_BLANK], ""), ([], ""), ([""], ""), (["..."], ""), ([f"{shc.NEXT_BLANK}."], ""),
])
def test_what_counts_as_words(tmp_path, capsys, given, kept):
    _stamp_stop(tmp_path)
    rc, out = _run(tmp_path, "--next", *given, capsys=capsys)
    assert rc == (0 if kept else 1), out
    assert _doc(tmp_path)["next_focus"] == (kept or shc.NO_WORDS)


def test_each_step_asks_once_and_never_claims_a_saved_handoff(tmp_path, capsys):
    _stamp_stop(tmp_path)
    rcs = []
    for step in ("D4.1", "D7", "D7"):
        rc, out = _run(tmp_path, "--step", step, capsys=capsys)
        rcs.append(rc)
        assert "Handoff saved" not in out
        assert _doc(tmp_path)["session_summary"]["wordless_at"] == step
    assert rcs == [1, 1, 0]
    assert out.startswith("Handoff without your words")
    assert not _printed_commands(out), "the stop is over with D7: nothing left to type"


def test_a_step_that_asked_still_takes_the_words(tmp_path, capsys):
    _stamp_stop(tmp_path)
    _run(tmp_path, "--step", "D4.1", capsys=capsys)
    rc, out = _run(tmp_path, "--step", "D4.1", capsys=capsys)  # typed again unchanged
    assert rc == 0 and len(_printed_commands(out)) == 1
    rc, out = _run(tmp_path, "--step", "D4.1", "--next", WORDS, capsys=capsys)
    assert rc == 0 and out.startswith("Handoff saved"), out
    doc = _doc(tmp_path)
    assert doc["next_focus"] == WORDS and "wordless_at" not in doc["session_summary"]


def test_words_put_in_by_hand_count(tmp_path, capsys):
    _stamp_stop(tmp_path)
    _run(tmp_path, "--step", "D4.1", capsys=capsys)
    h = tmp_path / "handoff.yaml"
    h.write_text(h.read_text(encoding="utf-8").replace(shc.NO_WORDS, "bring bread to the keeper"),
                 encoding="utf-8")
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 0 and out.startswith("Handoff saved"), out


def test_the_minds_own_handoff_stays_as_it_is(tmp_path, capsys):
    _stamp_stop(tmp_path)
    (tmp_path / "handoff.yaml").write_text(HANDOFF, encoding="utf-8")
    rc, out = _run(tmp_path, "--step", "D4.1", "--next", WORDS, capsys=capsys)
    assert rc == 0 and out.startswith("Handoff saved") and "stays as it is" in out
    assert (tmp_path / "handoff.yaml").read_text(encoding="utf-8") == HANDOFF


def test_the_kept_words_are_printed_back(tmp_path, capsys):
    _stamp_stop(tmp_path)
    for kept in ("The key is , found with . Next: take it.", WORDS):  # the second call mends the first
        rc, out = _run(tmp_path, "--step", "D4.1", "--next", kept, capsys=capsys)
        assert rc == 0 and f" to the next session:\n  {kept}\n" in out
        assert _doc(tmp_path)["next_focus"] == kept


@pytest.mark.parametrize("extra, focus", [([], shc.NO_WORDS), (["--next", WORDS], WORDS)])
def test_an_earlier_handoff_that_is_still_here_is_quoted(tmp_path, capsys, extra, focus):
    """/boot deletes the one that it has read, so its words may have reached nobody yet."""
    start = _stamp_stop(tmp_path)
    h = tmp_path / "handoff.yaml"
    for said, kept in ((HANDOFF, True), (f"next_focus: {shc.NO_WORDS}\n", False), ("next_focus: null\n", False)):
        h.write_text(said, encoding="utf-8")
        os.utime(h, (start - 3600, start - 3600))
        _run(tmp_path, *extra, capsys=capsys)
        doc = _doc(tmp_path)
        quoted = doc["session_summary"]["key_outcomes"]
        assert doc["next_focus"] == focus
        assert len(quoted) == kept
        assert all("from an earlier session, was still here, so perhaps nobody has read it. It said: finish g-1" in q for q in quoted)


@pytest.mark.parametrize("raw, seconds_ago", [("next_focus: bread: {}\n", 0), ("next_focus: {}\n", 3600)])
def test_a_long_handoff_is_quoted_only_so_far(tmp_path, capsys, raw, seconds_ago):
    start = _stamp_stop(tmp_path)
    h = tmp_path / "handoff.yaml"
    h.write_text(raw.format("b" * 9000), encoding="utf-8")
    os.utime(h, (start + 1 - seconds_ago, start + 1 - seconds_ago))
    _run(tmp_path, capsys=capsys)
    (quoted,) = _doc(tmp_path)["session_summary"]["key_outcomes"]
    assert len(quoted.split("It said: ")[1]) == shc.QUOTED_MAX


def test_the_session_number_is_the_worlds(tmp_path, capsys, monkeypatch):
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path)
    (tmp_path / "aspirations-meta.json").write_text('{"session_count": 14}', encoding="utf-8")
    _stamp_stop(tmp_path)
    _run(tmp_path, "--next", WORDS, capsys=capsys)
    assert _doc(tmp_path)["session_number"] == 14


@pytest.mark.parametrize("raw", [b"next_focus: bread: for the keeper\n", b"bread for \xff the keeper"])
def test_an_unreadable_handoff_of_this_stop_is_quoted(tmp_path, capsys, raw):
    start = _stamp_stop(tmp_path)
    h = tmp_path / "handoff.yaml"
    h.write_bytes(raw)
    rc, _out = _run(tmp_path, capsys=capsys)
    assert rc == 1
    (quoted,) = _doc(tmp_path)["session_summary"]["key_outcomes"]
    assert "not readable as YAML" in quoted and "bread" in quoted
    h.write_bytes(raw)
    os.utime(h, (start - 3600, start - 3600))  # an earlier session's: not this stop's words
    _run(tmp_path, capsys=capsys)
    assert _doc(tmp_path)["session_summary"]["key_outcomes"] == []


def test_an_unreadable_handoff_that_nothing_dates_is_quoted_too(tmp_path, capsys):
    (tmp_path / "handoff.yaml").write_text("next_focus: bread: for the keeper\n", encoding="utf-8")
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 1 and "NOT VERIFIED" not in out
    (quoted,) = _doc(tmp_path)["session_summary"]["key_outcomes"]
    assert "It said: next_focus: bread: for the keeper" in quoted


def test_the_count_is_given_only_while_working_memory_has_it(tmp_path):
    assert shc.goals_completed(tmp_path) is None
    wm = tmp_path / "working-memory.yaml"
    wm.write_text(yaml.safe_dump({"slots": {"loop_state": {"goals_completed": 4}}}), encoding="utf-8")
    assert shc.goals_completed(tmp_path) == 4
    wm.write_text(yaml.safe_dump({"slots": {"loop_state": None}}), encoding="utf-8")  # after the reset
    assert shc.goals_completed(tmp_path) is None


def test_a_handoff_that_cannot_be_written_names_the_way_out(tmp_path, capsys, monkeypatch):
    _stamp_stop(tmp_path)
    monkeypatch.setattr(shc, "write_handoff", lambda *_a: "disk full")
    for extra in ([], ["--next", WORDS]):
        rc, out = _run(tmp_path, *extra, capsys=capsys)
        assert rc == 1 and "could not write the handoff: disk full" in out
        assert '--proceed-without-handoff "<why>"' in out and "Handoff saved" not in out
    rc, out = _run(tmp_path, "--step", "D4.1", capsys=capsys)
    assert rc == 1 and "--proceed-without-handoff" not in out and "continue the stop" in out
    rc, out = _run(tmp_path, "--proceed-without-handoff", "disk full", capsys=capsys)
    assert rc == 0 and "could not write one either" in out


def test_words_that_cannot_be_added_are_not_claimed(tmp_path, capsys, monkeypatch):
    _stamp_stop(tmp_path)
    _run(tmp_path, "--next", "first words", capsys=capsys)
    monkeypatch.setattr(shc, "_amend_handoff", lambda *_a: "TimeoutError: locked")
    rc, out = _run(tmp_path, "--next", WORDS, capsys=capsys)
    assert rc == 0 and "could not be added: TimeoutError: locked" in out
    assert "now carries your words" not in out


def test_the_refusal_names_a_section_that_exists(tmp_path, capsys):
    _stamp_stop(tmp_path)
    _rc, out = _run(tmp_path, capsys=capsys)
    assert "Step 9 of core/config/consolidation-housekeeping.md" in out
    step9 = shc.DIGEST.read_text(encoding="utf-8").split("\n## Step 9: Continuation Handoff\n")[1]
    # Whoever reads the long form learns that the short one is enough.
    assert "graceful-stop D4.1 writes a short one from one sentence of yours." in " ".join(step9.split())


def _shell(env_extra: dict) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("MIND_AGENT", "MIND_AGENT")}
    env.update(STORAGE_BACKEND="local", **env_extra)
    return subprocess.run([BASH, "core/scripts/stop-handoff-check.sh"], cwd=REPO,
                          env=env, capture_output=True, text=True, timeout=120)


def test_vessel_call_shape_resolves_mind_agent():
    # A name no box provisions: the check writes into a session dir that is there, or nowhere.
    agent = "zz-handoff-probe-nonexistent"
    assert not (REPO / "agents" / agent).exists()
    proc = _shell({"MIND_AGENT": agent})
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert f"agents/{agent}/session/handoff.yaml does not exist" in proc.stdout
    assert f"MIND_AGENT={agent} bash core/scripts/stop-handoff-check.sh --next" in proc.stdout
    assert "could not write the handoff" in proc.stdout
    assert not (REPO / "agents" / agent).exists()


def test_framework_call_shape_matches_vessel_shape():
    agent = "zz-handoff-probe-nonexistent"
    vessel = _shell({"MIND_AGENT": agent})
    framework = _shell({"MIND_AGENT": agent})
    assert framework.returncode == vessel.returncode == 1
    assert framework.stdout == vessel.stdout


def test_housekeeping_loader_names_step9_line():
    # Nonexistent agent + fresh sid: no read tracker, so the digest path is emitted.
    agent = "zz-handoff-probe-nonexistent"
    proc = subprocess.run(
        [BASH, "core/scripts/load-consolidation-housekeeping.sh"], cwd=REPO,
        env={**os.environ, "MIND_AGENT": agent, "MIND_SID": "zz-loader-probe-sid",
             "STORAGE_BACKEND": "local"},
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    lines = shc.DIGEST.read_text(encoding="utf-8").splitlines()
    step9 = next(i for i, ln in enumerate(lines, 1) if ln.startswith("## Step 9:"))
    path_line, note = proc.stdout.splitlines()
    assert path_line.endswith("consolidation-housekeeping.md")
    assert f"NOTE: {len(lines)} lines." in note
    assert f"is at line {step9}," in note
    assert not (REPO / "agents" / agent).exists()


def test_d7_runs_the_check_before_the_mode_flip():
    skill = (REPO / ".claude/skills/aspirations-graceful-stop/SKILL.md").read_text(
        encoding="utf-8")
    flip = [ln for ln in skill.splitlines()
            if 'session-mode-set.sh "{target_mode}"' in ln and ln.startswith("Bash:")]
    assert len(flip) == 1, flip
    line = flip[0]
    assert line.index("stop-handoff-check.sh") < line.index("session-mode-set.sh")
    assert "stop-handoff-check.sh && " in line
    assert "handoff saved" not in skill


def _leftover_then_new_stop(session: Path) -> None:
    """An earlier stop stamped GS-0 an hour ago and wrote its handoff, then ran
    D7 (which deletes stop-target-mode) but missed D7.1, so its checkpoint
    stayed. A new stop is requested and runs the production GS-0 write."""
    _stamp_stop(session, seconds_ago=3600)
    h = session / "handoff.yaml"
    h.write_text(HANDOFF, encoding="utf-8")
    old = time.time() - 3000
    os.utime(h, (old, old))
    tm = session / "stop-target-mode"
    tm.write_text("assistant\n", encoding="utf-8")
    requested = time.time() - 60
    os.utime(tm, (requested, requested))
    rec = sc.write_checkpoint(session, "assistant")  # the new stop's GS-0
    assert rec["resume_count"] == 1  # indistinguishable from a --resume here


def test_leftover_checkpoint_refuses_the_previous_stops_handoff(tmp_path, capsys):
    _leftover_then_new_stop(tmp_path)
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 1, out
    assert "BEFORE this stop began" in out and "(stop-target-mode)" in out
    (tmp_path / "handoff.yaml").write_text(HANDOFF, encoding="utf-8")  # this stop's own
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 0 and out.startswith("Handoff saved"), out


def test_resume_with_stop_target_mode_still_passes(tmp_path, capsys):
    tm = tmp_path / "stop-target-mode"
    tm.write_text("assistant\n", encoding="utf-8")
    requested = time.time() - 900  # the request predates GS-0
    os.utime(tm, (requested, requested))
    _stamp_stop(tmp_path, seconds_ago=600)
    h = tmp_path / "handoff.yaml"
    h.write_text(HANDOFF, encoding="utf-8")
    written = time.time() - 300  # handoff landed before the interruption
    os.utime(h, (written, written))
    assert sc.write_checkpoint(tmp_path, "assistant")["resume_count"] == 1
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 0 and "(stop-checkpoint)" in out, out


def test_non_utf8_handoff_is_refused_not_failed_open(tmp_path, capsys):
    _stamp_stop(tmp_path)
    (tmp_path / "handoff.yaml").write_bytes(b"session_number: 7\nnext_focus: \xff\xfe\n")
    rc, out = _run(tmp_path, capsys=capsys)
    assert rc == 1, out
    assert "empty or not a YAML mapping" in out
    assert "NOT VERIFIED" not in out


def test_pre_flush_step_wording_and_caller(tmp_path, capsys, monkeypatch):
    import _gate_log
    callers = []
    monkeypatch.setattr(_gate_log, "log", lambda *a, **k: callers.append(k["caller"]))
    _stamp_stop(tmp_path)
    rc, out = _run(tmp_path, "--step", "D4.1", capsys=capsys)
    assert rc == 1
    assert "NO HANDOFF YET" in out and "2. Continue the stop." in out
    assert "D7.1" not in out and "D7 refused" not in out
    (command,) = _printed_commands(out)
    assert "stop-handoff-check.sh --step D4.1 --next" in command
    (tmp_path / "handoff.yaml").write_text(HANDOFF, encoding="utf-8")
    rc, out = _run(tmp_path, "--step", "D4.1", capsys=capsys)
    assert rc == 0 and out.startswith("Handoff saved")
    assert callers == ["aspirations-graceful-stop D4.1"] * 2


def test_d41_runs_the_check_before_the_commit_and_flush():
    skill = (REPO / ".claude/skills/aspirations-graceful-stop/SKILL.md").read_text(
        encoding="utf-8")
    d41 = [ln for ln in skill.splitlines()
           if ln.startswith("Bash:") and "stop-handoff-check.sh --step D4.1" in ln]
    assert len(d41) == 1, d41
    pos = skill.index(d41[0])
    assert "On rc 1: do what it prints." in skill[pos - 300:pos]
    assert skill.index("# D4: Consolidation") < pos < skill.index("# D4.5-D6.8:")
    # D6.62's commit and D6.7's flush run inside the teardown script (2026-12-18).
    assert pos < skill.index("graceful-stop-teardown.sh --agent <agent>")
    teardown = (REPO / "core/scripts/graceful-stop-teardown.sh").read_text(encoding="utf-8")
    assert teardown.index("iteration-commit.sh") < teardown.index("owncloud-flush.sh")


def _d41(agent: str) -> str:
    """The skill's D4.1 command, as a mind types it with the agent filled in."""
    (line,) = [ln for ln in SKILL.read_text(encoding="utf-8").splitlines()
               if ln.startswith("Bash:") and "stop-handoff-check.sh --step D4.1" in ln]
    return line[len("Bash:"):].strip().replace("<agent>", agent)


def test_the_skills_lines_with_words_need_no_refusal(workspace, tmp_path):
    agent = "zz-handoff-words"
    sess = _stopping_agent(workspace, agent, tmp_path, handoff=False)
    line = _d41(agent)
    assert f'"{shc.NEXT_BLANK}"' in line
    d41 = _bash(workspace, agent, line.replace(shc.NEXT_BLANK, WORDS))
    assert d41.returncode == 0 and d41.stdout.startswith("Handoff saved"), d41.stdout + d41.stderr
    d7 = _run_d7(workspace, agent, "assistant")
    assert d7.returncode == 0 and d7.stdout.startswith("Handoff saved"), d7.stdout + d7.stderr
    assert _signed_off(sess)
    assert _doc(sess)["next_focus"] == WORDS


def test_what_the_shell_took_out_of_the_words_is_seen_and_put_back(workspace, tmp_path):
    agent = "zz-handoff-shell"
    sess = _stopping_agent(workspace, agent, tmp_path, handoff=False)
    said = "The lamp costs $5. Look at it with `look lamp`."
    gap = _bash(workspace, agent, _d41(agent).replace(shc.NEXT_BLANK, said))
    assert "\n  The lamp costs . Look at it with .\n" in gap.stdout, gap.stdout + gap.stderr
    assert "a backslash before each ` and $" in gap.stdout
    whole = _bash(workspace, agent, _d41(agent).replace(shc.NEXT_BLANK, re.sub(r"([`$])", r"\\\1", said)))
    assert f"\n  {said}\n" in whole.stdout, whole.stdout + whole.stderr
    assert _doc(sess)["next_focus"] == said


def test_a_blank_left_as_printed_is_asked_once_more_then_the_stop_ends(workspace, tmp_path):
    agent = "zz-handoff-blank"
    sess = _stopping_agent(workspace, agent, tmp_path, handoff=False)
    d41 = _bash(workspace, agent, _d41(agent))
    assert d41.returncode == 1 and "NO HANDOFF YET" in d41.stdout, d41.stdout + d41.stderr
    first = _run_d7(workspace, agent, "assistant")
    assert first.returncode == 1 and not _signed_off(sess), first.stdout + first.stderr
    second = _run_d7(workspace, agent, "assistant")
    assert second.returncode == 0 and _signed_off(sess), second.stdout + second.stderr
    assert second.stdout.startswith("Handoff without your words")
    assert "Handoff saved" not in second.stdout
    assert _doc(sess)["next_focus"] == shc.NO_WORDS


def test_a_stop_that_left_d41_out_passes_with_the_command_d7_prints(workspace, tmp_path):
    agent = "zz-handoff-late"
    sess = _stopping_agent(workspace, agent, tmp_path, handoff=False)
    refused = _run_d7(workspace, agent, "assistant")
    (command,) = _printed_commands(refused.stdout)
    wrote = _bash(workspace, agent, command.replace(shc.NEXT_BLANK, WORDS))
    assert wrote.returncode == 0 and wrote.stdout.startswith("Handoff saved"), wrote.stdout
    again = _run_d7(workspace, agent, "assistant")
    assert again.returncode == 0 and _signed_off(sess), again.stdout + again.stderr
    assert _doc(sess)["next_focus"] == WORDS
