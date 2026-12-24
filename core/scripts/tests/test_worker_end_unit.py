#!/usr/bin/env python3
"""Pins for `worker_execute.py end-unit` (2026-12-01).

WHAT BROKE: over 2026-11-28..12-01 the held-progress check took 36 goals from 131k-window worker
Bodies (the most common bad ending of their claims), at a median of 6 compactions and 307 calls a
claim. The Bodies had been told at the 4th compaction to "finish the unit and close it, or hand it
back yourself with a reason naming a command and its output; either way write a note". They wrote
the note and kept working, and the hand-back left the next holder little or nothing: six
hand-back notes held their marker alone. Large-window Bodies end 17% of their claims as a release
with the progress written down; the 131k ones 6%.

THE CONTRACT PINNED HERE: end-unit is that release in one call.
  1. A note too short to say what was done and what is next, or still holding the template's
     `<what you did`, is refused (rc 2) before anything is read or written.
  2. A fresh read must show this session holding the goal in-progress (rc 3 otherwise).
  3. No window routes the goal (2026-12-09): a unit ended with its progress written down
     moved the goal, so a session below large-context leaves it open to every window. Only a
     held-progress hand-back routes to large-context (test_worker_select_walk.py pins that).
  4. The release is the canonical partial-unit close, iteration-close.sh --phase verify
     --status released, with a summary file whose first line names the unit's end and whose
     body is the note; a failure there is rc 1 and leaves the ledger alone.
  5. This box's hand-back ledger then holds the goal, so its walk leaves it out for the
     cooldown (a kind-other release by this box alone keeps it out for one hour).
  6. A run of the goal that this session opened and nobody has ended needs --open-run, the
     words that hand it over (rc 4 otherwise, nothing written); they stand in the first line.
     A board that gives no answer refuses nothing (g-378-17250).

Daemon-safe: no daemon, no store, no board. The store, the field writer, iteration-close and
the board question are stand-ins in tmp_path that record their argv.

Run:
  STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_worker_end_unit.py
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import held_progress  # noqa: E402
import worker_execute as we  # noqa: E402

SID, AGENT, GOAL, BOX = "sid-end-unit-0001", "unitworker", "g-900-31", "box-unit"
NOTE = ("Merged PR 1333 (squash 4f1c2a9e0b7d) and read BUILD RESULT msg-20261129-173534; "
        "outcome 4 remains: run bash scripts/read-back.sh dev and expect 'two residents: ok'.")
RUN = {"goal": GOAL, "post": "msg-20261223-024546-unit-368",
       "why": "no START on the board, but its machine is up"}
HAND_OVER = ("The machine stops itself at 03:45Z. Nothing feeds it yet: start shared/run-7/sender "
             "before 03:05Z. The next holder posts its start and its end.")
REAL_OPEN_RUNS = we.open_runs


def _ago(hours):
    t = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def _script(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def unit(tmp_path, monkeypatch):
    """A worker session that holds GOAL, claimed 5 h ago, with two compactions logged since the
    claim and one before it. The query answers `state["fresh"]`; the field writer and
    iteration-close append their name to `order` and write their argv; iteration-close exits
    `state["close_rc"]` and copies the summary file it was handed."""
    state = {"fresh": [{"id": GOAL, "source": "world", "status": "in-progress",
                        "claimed_at": _ago(5), "claimed_by_sid": SID}], "close_rc": 0,
             "runs": ([], None), "asked": []}
    order = tmp_path / "order"
    fresh = tmp_path / "fresh.json"

    def write_fresh():
        fresh.write_text(json.dumps(state["fresh"]), encoding="utf-8")

    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _script(tmp_path / "q.sh", f"cat '{fresh}'\n"))
    monkeypatch.setattr(we, "_ASPIRATIONS_UPDATE_GOAL", _script(
        tmp_path / "u.sh", f"printf '%s\\n' \"$@\" > '{tmp_path / 'update-args'}'\n"
                           f"cat > '{tmp_path / 'update-stdin'}'\necho update >> '{order}'\n"))
    close_body = (f"printf '%s\\n' \"$@\" > '{tmp_path / 'close-args'}'\n"
                  f"while [ $# -gt 0 ]; do [ \"$1\" = --summary-file ] && cp \"$2\" "
                  f"'{tmp_path / 'summary-seen'}'; shift; done\n"
                  f"echo close >> '{order}'\necho 'refused: a stand-in failure' >&2\n"
                  f"exit $(cat '{tmp_path / 'close-rc'}')\n")
    monkeypatch.setattr(we, "_ITERATION_CLOSE", _script(tmp_path / "c.sh", close_body))
    session = tmp_path / "sessions" / SID
    session.mkdir(parents=True)
    (session / held_progress.COMPACTIONS_FILENAME).write_text(
        "".join(json.dumps({"at": _ago(h)}) + "\n" for h in (6, 3, 1)), encoding="utf-8")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    (tmp_path / "agents" / AGENT / "session").mkdir(parents=True)
    monkeypatch.setattr(we.socket, "gethostname", lambda: BOX)
    monkeypatch.setattr(we, "_small_window_session", lambda: False)
    monkeypatch.setattr(we, "open_runs", lambda gid, sid, agent: (
        state["asked"].append((gid, sid, agent)) or state["runs"]))
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)

    def run(note=NOTE, argv=None, open_run=None):
        write_fresh()
        (tmp_path / "close-rc").write_text(str(state["close_rc"]), encoding="utf-8")
        if argv is not None:
            return we._main(argv)
        return we.end_unit(GOAL, "world", note, SID, AGENT, open_run)

    def ledger():
        return held_progress.handed_back_here(tmp_path / "agents" / AGENT / "session", BOX,
                                              held_progress.now_iso())

    def calls():
        return order.read_text(encoding="utf-8").split() if order.exists() else []

    return {"state": state, "run": run, "ledger": ledger, "calls": calls, "tmp": tmp_path}


@pytest.mark.parametrize("note", ["", "did stuff; next: more", "x" * 119,
                                  "<what you did, naming the paths, shas, PRs and posts that show "
                                  "it; then what is next, each step as a command and its expected "
                                  "output (guard-6678)>"],
                         ids=["empty", "short", "one-under", "template"])
def test_a_note_that_says_nothing_is_refused_before_anything_runs(unit, capsys, note):
    assert unit["run"](note=note) == 2
    assert "refused, nothing written" in capsys.readouterr().err
    assert unit["calls"]() == [] and unit["ledger"]() == set()


@pytest.mark.parametrize("fresh", [
    [{"id": GOAL, "source": "world", "status": "in-progress", "claimed_by_sid": "sid-other"}],
    [{"id": GOAL, "source": "world", "status": "pending", "claimed_by_sid": None}],
    [],
], ids=["another-holder", "released-since", "no-record"])
def test_only_the_session_that_holds_the_goal_can_end_its_unit(unit, capsys, fresh):
    unit["state"]["fresh"] = fresh
    assert unit["run"]() == 3
    assert "does not show this session holding" in capsys.readouterr().err
    assert unit["calls"]() == [] and unit["ledger"]() == set()


def test_the_unit_ends_through_the_released_close_with_the_note_and_the_box_ledger(unit, capsys):
    assert unit["run"]() == 0
    out = capsys.readouterr().out
    argv = (unit["tmp"] / "close-args").read_text(encoding="utf-8").splitlines()
    assert argv[:10] == ["--phase", "verify", "--goal", GOAL, "--status", "released",
                         "--source", "world", "--outcome", "deep"]
    assert argv[10] == "--summary-file"
    head, _, body = (unit["tmp"] / "summary-seen").read_text(encoding="utf-8").partition("\n\n")
    assert head.startswith(we.END_UNIT_REASON_PREFIX + " after 2 compaction(s) and 5.0 h")
    assert "progress written down" in head and "\n" not in head, "the first line is the reason"
    assert body.strip() == NOTE
    assert unit["calls"]() == ["close"], "a large-window session routes nothing"
    assert unit["ledger"]() == {GOAL}, "this box's walk leaves it out for the cooldown"
    assert f"ENDED {GOAL}" in out and "NOT YOURS ANY MORE" in out and "claim-top" in out


def test_a_small_window_session_leaves_the_goal_open_to_every_window(unit, monkeypatch, capsys):
    monkeypatch.setattr(we, "_small_window_session", lambda: True)
    assert unit["run"]() == 0
    assert unit["calls"]() == ["close"], "no requires_capability write before the release"
    assert not (unit["tmp"] / "update-args").exists()
    assert "large-context" not in (unit["tmp"] / "summary-seen").read_text(encoding="utf-8")
    assert "large-context" not in capsys.readouterr().out


def test_a_failed_release_is_rc_1_and_leaves_the_ledger_alone(unit, capsys):
    unit["state"]["close_rc"] = 1
    assert unit["run"]() == 1
    err = capsys.readouterr().err
    assert "release of g-900-31 failed (iteration-close rc=1)" in err
    assert "a stand-in failure" in err, "the cause is shown"
    assert unit["ledger"]() == set()


def test_the_cli_takes_the_note_inline_or_from_a_file(unit, capsys):
    assert unit["run"](argv=["end-unit", GOAL, "--note", NOTE]) == 0
    note_file = unit["tmp"] / "note.txt"
    note_file.write_text(NOTE + "\n", encoding="utf-8")
    assert unit["run"](argv=["end-unit", GOAL, "--source", "world", "--note-file",
                             str(note_file)]) == 0
    assert unit["calls"]() == ["close", "close"]
    assert unit["run"](argv=["end-unit", GOAL, "--note-file", str(unit["tmp"] / "absent")]) == 2
    with pytest.raises(SystemExit):
        we._main(["end-unit", GOAL])  # a note is required


# --- 6: a run of the goal that this session opened and nobody has ended () ---

@pytest.mark.parametrize("text", [
    None, "", "it still runs", "x" * 79,
    "<what still runs and until when; what it still needs from a live session, above all a part "
    "you have not started; where its files and keys are>",
], ids=["none", "empty", "short", "one-under", "template"])
def test_an_open_run_refuses_the_unit_until_its_hand_over_is_said(unit, capsys, text):
    """2026-12-23: a Body ended its unit two minutes after launching its own run. The note said
    the run was going and not that nothing was feeding it, and the run was lost."""
    unit["state"]["runs"] = ([RUN], None)
    assert unit["run"](open_run=text) == 4
    err = capsys.readouterr().err
    assert "refused, nothing written" in err and f"{RUN['post']}: {RUN['why']}" in err
    assert "--open-run" in err and "post its end" in err, "both ways on are named"
    assert unit["calls"]() == [] and unit["ledger"]() == set()
    assert not (unit["tmp"] / "sessions" / SID / "end-unit").exists()


def test_the_hand_over_ends_the_unit_and_stands_in_its_first_line(unit, capsys):
    unit["state"]["runs"] = ([RUN, dict(RUN, post="msg-20261223-024601-unit-371")], None)
    assert unit["run"](open_run="\n" + HAND_OVER.replace(". ", ".\n  ")) == 0
    head, _, body = (unit["tmp"] / "summary-seen").read_text(encoding="utf-8").partition("\n\n")
    assert (f"A RUN OF IT IS STILL OPEN ({RUN['post']}, msg-20261223-024601-unit-371): {HAND_OVER} "
            f"Next holder: start from this note.") in head
    assert "\n" not in head and body.strip() == NOTE
    assert unit["calls"]() == ["close"] and unit["ledger"]() == {GOAL}


def test_eighty_characters_are_enough(unit):
    unit["state"]["runs"] = ([RUN], None)
    assert unit["run"](open_run="x" * 80) == 0


def test_with_no_run_open_the_text_is_kept_and_never_asked_for(unit):
    assert unit["run"]() == 0
    head = (unit["tmp"] / "summary-seen").read_text(encoding="utf-8").partition("\n\n")[0]
    assert "open run" not in head.lower() and "RUN OF IT" not in head
    assert unit["run"](open_run=HAND_OVER) == 0
    head = (unit["tmp"] / "summary-seen").read_text(encoding="utf-8").partition("\n\n")[0]
    assert f"Its holder on an open run: {HAND_OVER} " in head


def test_a_board_that_gives_no_answer_refuses_nothing_and_says_so(unit, capsys):
    unit["state"]["runs"] = (None, "TimeoutExpired")
    assert unit["run"]() == 0
    err = capsys.readouterr().err
    assert "gave no answer" in err and "TimeoutExpired" in err and "only your note" in err
    assert unit["calls"]() == ["close"]


def test_the_board_is_asked_once_and_only_for_a_unit_that_can_end(unit):
    unit["run"](note="too short")
    unit["state"]["fresh"][0]["claimed_by_sid"] = "sid-other"
    unit["run"]()
    assert unit["state"]["asked"] == []
    unit["state"]["fresh"][0]["claimed_by_sid"] = SID
    unit["run"]()
    assert unit["state"]["asked"] == [(GOAL, SID, AGENT)]


def test_the_cli_hands_the_run_over(unit):
    unit["state"]["runs"] = ([RUN], None)
    assert unit["run"](argv=["end-unit", GOAL, "--note", NOTE]) == 4
    assert unit["run"](argv=["end-unit", GOAL, "--note", NOTE, "--open-run", HAND_OVER]) == 0
    assert unit["calls"]() == ["close"]


def _release_helper(tmp_path, monkeypatch, said):
    """A stand-in body-claims-release.py that records its argv and prints `said`."""
    argv = tmp_path / "helper-args"
    helper = tmp_path / "helper.py"
    helper.write_text("import sys\nfrom pathlib import Path\n"
                      f"Path({str(argv)!r}).write_text('\\n'.join(sys.argv[1:]))\n"
                      f"sys.stdout.write({said!r})\nsys.exit(1)\n", encoding="utf-8")
    monkeypatch.setattr(we, "_BODY_CLAIMS_RELEASE", helper)
    return argv


@pytest.mark.parametrize("standing, answer", [
    ({"verdict": "residue", "open_runs": [RUN, dict(RUN, goal="g-900-310"), "not-a-row"]},
     ([RUN], None)),
    ({"verdict": "nothing-held", "open_runs": []}, ([], None)),
    ({"verdict": "error", "stage": "read-back", "open_runs": [RUN]}, ([RUN], None)),
    ({"verdict": "no-slot"}, ([], None)),
    ({"verdict": "residue", "residue": [{"kind": "run", "goal": GOAL}]}, ([], None)),
    ({"verdict": "error", "stage": "timeout"}, (None, "timeout")),
    ({"verdict": "error"}, (None, "error")),
    (None, (None, "AttributeError")),
], ids=["this-goal-only", "none-open", "error-with-rows", "no-slot", "a-slot-without-the-list",
        "timeout", "error", "null"])
def test_open_runs_asks_the_slot_without_posting_and_reads_its_list(
        tmp_path, monkeypatch, standing, answer):
    argv = _release_helper(tmp_path, monkeypatch, json.dumps({"verdict": "x", "standing": standing}))
    assert REAL_OPEN_RUNS(GOAL, SID, AGENT) == answer
    assert argv.read_text(encoding="utf-8").splitlines() == [
        "--agent", AGENT, "--sid", SID, "--standing-only", "--dry-run"], "a question, never a post"


@pytest.mark.parametrize("said, word", [("", "JSONDecodeError"), ("Traceback", "JSONDecodeError"),
                                        ("[]", "TypeError"), ("{}", "KeyError")])
def test_open_runs_never_reads_a_broken_answer_as_no_run(tmp_path, monkeypatch, said, word):
    _release_helper(tmp_path, monkeypatch, said)
    assert REAL_OPEN_RUNS(GOAL, SID, AGENT) == (None, word)
