"""goal-deferred-outcome-append: the refusal and verification branches ().

The end-to-end behavior against a real daemon is pinned in
mind_api/tests/test_wrapper_goal_deferred_outcome_append.py. This file drives main() with the store
STUBBED, for the branches a healthy daemon cannot be made to reach: a write whose echo disagrees with an
independent read, a write that failed but landed, a read that cannot be made, a gate refusal found inside
the wrapper's noisy output. Every verdict is paired with a control on the same fixture that goes the
other way (guard-1082).

Hermetic: nothing here touches a store or starts a process, except the two argv-contract cases at the
bottom, which fail before any store is reached. Those get a throwaway world and meta, so a box with no
configured world reads the same.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load():
    # goal-deferred-outcome-append.py is hyphenated: load it by path for its symbols.
    spec = importlib.util.spec_from_file_location(
        "goal_deferred_outcome_append", CORE_SCRIPTS / "goal-deferred-outcome-append.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GDA = _load()
WRAPPER = CORE_SCRIPTS / "goal-deferred-outcome-append.sh"

CARRIER = "g-115-90"
FROM = "g-377-07"
TEXT = "the live run reads the withhold line"
ENTRY = {"from_goal": FROM, "outcome_index": 2, "text": TEXT,
         "deferred_at": "2026-11-24T10:00:00", "deferred_by": "alpha"}
OTHER = {**ENTRY, "from_goal": "g-377-12", "outcome_index": 1}
ARGV = [CARRIER, "--from-goal", FROM, "--outcome-index", "2", "--text", TEXT,
        "--deferred-by", "alpha", "--deferred-at", "2026-11-24T10:00:00"]


class _Res:
    """Stand-in for subprocess.CompletedProcess."""

    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


def _reply(entries):
    """What aspirations-update-goal.sh prints on success: the persisted goal."""
    return _Res(stdout=json.dumps({"id": CARRIER, "deferred_outcomes": entries}, indent=2))


def _gate_refusal(*problems):
    body = {"error": "deferred_outcomes_invalid", "gate": "deferred-outcomes-gate", "field": "deferred_outcomes",
            "problems": list(problems), "detail": "deferred_outcomes write refused, nothing landed. " + "; ".join(problems)}
    text = "[runtime] a note a stale daemon prints\n" + json.dumps(body, indent=2) + \
           "\nREFUSED (deferred_outcomes_invalid): " + CARRIER + " deferred_outcomes was NOT changed. Exit code 1.\n"
    return _Res(stderr=text, returncode=1)


def _drive(monkeypatch, capsys, *, write, stored, argv=ARGV):
    """Run main() with the update wrapper answering 'write' and an independent read showing 'stored'
    (a list, or None when the read cannot be made). -> (rc, stdout, stderr, what was sent to the wrapper)."""
    sent = []

    def fake_run(cmd, **kw):
        sent.append((list(cmd), kw.get("input")))
        return write

    monkeypatch.setattr(GDA._gfa, "_run", fake_run)
    monkeypatch.setattr(GDA, "_stored_entries", lambda goal_id, source: stored)
    try:
        rc = GDA.main(argv)
    except SystemExit as exit_:
        rc = exit_.code
    out = capsys.readouterr()
    return rc, out.out, out.err, sent


# --- what is sent -------------------------------------------------------------------------------

def test_the_one_entry_is_sent_as_an_append_on_stdin_and_never_as_a_whole_list(monkeypatch, capsys):
    rc, out, err, sent = _drive(monkeypatch, capsys, write=_reply([ENTRY]), stored=[ENTRY])
    assert rc == 0, err
    (cmd, stdin), = sent
    assert "--value-stdin" in cmd and CARRIER in cmd and "deferred_outcomes" in cmd
    assert cmd[cmd.index("--source") + 1] == "world"
    assert json.loads(stdin) == {"append": ENTRY}, "the whole list must never be written back"


def test_a_source_is_passed_through(monkeypatch, capsys):
    _, _, _, sent = _drive(monkeypatch, capsys, write=_reply([ENTRY]), stored=[ENTRY], argv=[*ARGV, "--source", "agent"])
    assert sent[0][0][sent[0][0].index("--source") + 1] == "agent"


def test_a_malformed_entry_is_refused_before_anything_is_sent(monkeypatch, capsys):
    bad = [CARRIER, "--from-goal", "not-a-goal", "--text", TEXT, "--deferred-by", "alpha"]
    rc, out, err, sent = _drive(monkeypatch, capsys, write=_reply([ENTRY]), stored=[ENTRY], argv=bad)
    assert rc == GDA.RC_VALUE_SHAPE and sent == []
    assert "not a goal id" in err and "nothing was written" in err
    assert _drive(monkeypatch, capsys, write=_reply([ENTRY]), stored=[ENTRY])[0] == 0  # control: the good entry


# --- the carrier's gate refuses --------------------------------------------------------------------

def test_a_gate_refusal_is_rc5_names_the_problems_and_reads_nothing_back(monkeypatch, capsys):
    def never(goal_id, source):
        raise AssertionError("a refused write must not be followed by a confirmation read")

    monkeypatch.setattr(GDA._gfa, "_run", lambda cmd, **kw: _gate_refusal("append: already holds an entry", "append: x"))
    monkeypatch.setattr(GDA, "_stored_entries", never)
    with pytest.raises(SystemExit) as exit_:
        GDA.main(ARGV)
    assert exit_.value.code == GDA.RC_VALUE_SHAPE
    err = json.loads(capsys.readouterr().err)
    assert err["ok"] is False and err["problems"] == ["append: already holds an entry", "append: x"]
    assert "nothing was written" in err["error"]


def test_a_daemon_that_predates_the_append_form_is_named_with_its_remedy(monkeypatch, capsys):
    stale = _gate_refusal("deferred_outcomes must be a list of entry objects, got dict")
    rc, _, err, _ = _drive(monkeypatch, capsys, write=stale, stored=None)
    assert rc == GDA.RC_VALUE_SHAPE and "predates the append form" in err and "mind-api-start.sh --restart" in err
    ordinary = _gate_refusal("append: already holds an entry")  # control: a refusal that is not the stale one
    _, _, err, _ = _drive(monkeypatch, capsys, write=ordinary, stored=None)
    assert "predates" not in err


def test_a_refusal_that_is_not_the_gates_goes_on_to_the_independent_read(monkeypatch, capsys):
    other = _Res(stderr=json.dumps({"error": "field_precondition_failed"}) + "\nREFUSED", returncode=1)
    assert _drive(monkeypatch, capsys, write=other, stored=[])[0] == GDA.RC_WRITE_FAILED
    assert _drive(monkeypatch, capsys, write=other, stored=[ENTRY])[0] == 0  # it landed anyway


# --- verification: the write's echo and an independent read, two signals --------------------------------

def test_both_signals_agree(monkeypatch, capsys):
    rc, out, err, _ = _drive(monkeypatch, capsys, write=_reply([OTHER, ENTRY]), stored=[OTHER, ENTRY])
    reply = json.loads(out)
    assert rc == 0 and reply["confirm_read"] == "agreed" and reply["entry_count"] == 2
    assert reply["ok"] is True and reply["changed"] is True and reply["entry"] == ENTRY


def test_an_independent_read_that_lags_is_reported_not_failed(monkeypatch, capsys):
    rc, out, _, _ = _drive(monkeypatch, capsys, write=_reply([ENTRY]), stored=[])
    assert rc == 0 and json.loads(out)["confirm_read"].startswith("LAGGING")


def test_a_read_that_cannot_be_made_leaves_the_echo_to_decide(monkeypatch, capsys):
    rc, out, _, _ = _drive(monkeypatch, capsys, write=_reply([ENTRY]), stored=None)
    reply = json.loads(out)
    assert rc == 0 and reply["confirm_read"].startswith("unavailable") and reply["entry_count"] == 1


def test_an_echo_that_does_not_show_the_entry_is_overruled_by_the_store(monkeypatch, capsys):
    rc, out, _, _ = _drive(monkeypatch, capsys, write=_reply([]), stored=[ENTRY])
    assert rc == 0 and "did not show the entry" in json.loads(out)["confirm_read"]


@pytest.mark.parametrize("write, stored", [
    (_Res(stdout="no json at all"), None),   # nothing parseable and no read
    (_reply([]), []),                        # neither signal shows the entry
    (_reply([OTHER]), [OTHER]),              # both show a list, neither holds this deferral
])
def test_an_entry_neither_signal_confirms_is_rc7(monkeypatch, capsys, write, stored):
    rc, _, err, _ = _drive(monkeypatch, capsys, write=write, stored=stored)
    assert rc == GDA.RC_VERIFY_FAILED
    assert "Read the carrier" in err and "refused as a repeat" in err
    assert _drive(monkeypatch, capsys, write=_reply([ENTRY]), stored=[ENTRY])[0] == 0  # control: it is confirmed


# --- the wrapper's exit code is not the store of record (rb-2648) -----------------------------------------

def test_a_nonzero_wrapper_over_an_entry_that_landed_is_reported_as_landed(monkeypatch, capsys):
    broken = _Res(stderr="Traceback: the wrapper's own output handling raised", returncode=1)
    rc, out, _, _ = _drive(monkeypatch, capsys, write=broken, stored=[ENTRY])
    assert rc == 0 and json.loads(out)["changed"] is True


@pytest.mark.parametrize("stored", [[], None])
def test_a_nonzero_wrapper_the_store_does_not_show_is_a_failed_write(monkeypatch, capsys, stored):
    broken = _Res(stderr="boom", returncode=1)
    rc, _, err, _ = _drive(monkeypatch, capsys, write=broken, stored=stored)
    assert rc == GDA.RC_WRITE_FAILED and "boom" in err


def test_a_failed_write_shows_the_daemons_error_not_the_path_warnings(monkeypatch, capsys):
    warnings = "".join("[_paths] WARN: " + c * 400 + "\n" for c in "xy")  # each alone fills the cut
    noisy = _Res(stderr=warnings + json.dumps({"error": "goal_not_found"}), returncode=1)
    rc, _, err, _ = _drive(monkeypatch, capsys, write=noisy, stored=[])
    assert rc == GDA.RC_WRITE_FAILED and "goal_not_found" in err and "[_paths] WARN" not in err, err
    assert "[cut]" not in err, err
    long = _Res(stderr="z" * 401, returncode=1)  # a cut is marked, so the reader knows more followed
    assert "z [cut]" in _drive(monkeypatch, capsys, write=long, stored=[])[2]
    only = _Res(stderr="[_paths] WARN: nothing else\n", returncode=1)  # warnings alone are still shown
    assert "nothing else" in _drive(monkeypatch, capsys, write=only, stored=[])[2]


# --- the pure helpers ----------------------------------------------------------------------------------

BODY = {"error": "deferred_outcomes_invalid", "problems": ["append: x", "append: y"], "detail": "d"}


def test_gate_problems_finds_the_body_inside_noisy_wrapper_output():
    noisy = "[runtime] stale\n" + json.dumps(BODY, indent=2) + "\nREFUSED (deferred_outcomes_invalid): g was NOT changed.\n"
    assert GDA.gate_problems(noisy) == ["append: x", "append: y"]
    assert GDA.gate_problems(json.dumps(BODY)) == ["append: x", "append: y"]  # compact, no noise
    goal_first = json.dumps({"id": CARRIER}) + "\n" + json.dumps(BODY)  # an unrelated object ahead of the body
    assert GDA.gate_problems(goal_first) == ["append: x", "append: y"]


def test_gate_problems_falls_back_to_the_detail_and_ignores_every_other_refusal():
    assert GDA.gate_problems(json.dumps({"error": "deferred_outcomes_invalid", "detail": "d"})) == ["d"]
    assert GDA.gate_problems(json.dumps({"error": "field_precondition_failed", "problems": ["p"]})) is None
    assert GDA.gate_problems("REFUSED (goal_not_found): g-1-1") is None
    assert GDA.gate_problems("") is None


def test_held_once_counts_the_deferral_not_the_answer():
    assert GDA.held_once([OTHER, ENTRY], ENTRY) is True
    answered = {**ENTRY, "disposition": "met", "evidence": "e"}  # the carrier's closer got there first
    assert GDA.held_once([answered], ENTRY) is True
    assert GDA.held_once([OTHER], ENTRY) is False and GDA.held_once([], ENTRY) is False
    assert GDA.held_once([ENTRY, dict(ENTRY)], ENTRY) is False, "two copies is not exactly one"
    assert GDA.held_once([{**ENTRY, "outcome_index": 3}], ENTRY) is False
    assert GDA.held_once(None, ENTRY) is False and GDA.held_once("junk", ENTRY) is False
    assert GDA.held_once(["junk", None, ENTRY], ENTRY) is True


def test_text_is_stripped_and_line_endings_normalised(tmp_path):
    f = tmp_path / "g-115-15631-text.txt"
    f.write_bytes("\r\n  first line\r\nsecond line  \r\n\r\n".encode("utf-8"))
    args = SimpleNamespace(text=None, text_file=str(f), text_stdin=False)
    assert GDA._text_from(args) == "first line\nsecond line"
    assert GDA._text_from(SimpleNamespace(text="  inline \n", text_file=None, text_stdin=False)) == "inline"


def test_an_unreadable_text_file_is_a_usage_error(tmp_path):
    args = SimpleNamespace(text=None, text_file=str(tmp_path / "absent.txt"), text_stdin=False)
    with pytest.raises(SystemExit) as exit_:
        GDA._text_from(args)
    assert exit_.value.code == GDA.RC_USAGE


# --- the argv contract, answered before any store is reached ---------------------------------------------

def _wrapper(tmp_path, *args):
    env = os.environ.copy()
    for name in ("world", "meta"):
        (tmp_path / name).mkdir()
    env.update(MIND_WORLD=(tmp_path / "world").as_posix(), MIND_META=(tmp_path / "meta").as_posix())
    proc = subprocess.run([shutil.which("bash") or "bash", WRAPPER.as_posix(), *args],
                          env=env, capture_output=True, text=True, check=False, timeout=120)
    return proc.returncode, proc.stdout + proc.stderr


def test_no_arguments_is_a_usage_error(tmp_path):
    rc, out = _wrapper(tmp_path)
    assert rc == 2 and "required" in out, out


def test_help_names_the_flags(tmp_path):
    rc, out = _wrapper(tmp_path, "--help")
    assert rc == 0 and "--from-goal" in out and "--text-file" in out and "--deferred-by" in out, out
